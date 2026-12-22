# SPDX-FileCopyrightText: 2026 CCD Enterprise & Development LLC
# SPDX-License-Identifier: Apache-2.0
"""A teaching example of a FailStop protocol v1 engine. NOT for production.

It answers "allow" only when a request's (tool, target) pair is listed, exactly,
in a policy file. Everything else is "deny". It exists so you can watch the
allow path work end to end and see what a compatible engine does. Only
`syrebrum-core demo` starts it for you, in a throwaway folder. Everywhere else
every effect is denied until you point Core at an engine yourself.

What an engine has to do:

  1. read one JSON line, with a size cap and a timeout;
  2. rebuild the request and check that the hash matches;
  3. decide;
  4. reply with exactly the six v1 fields, echoing the request hash.

What it deliberately leaves out (a real engine needs all of these): who is
asking (principal, tenant), what the arguments are, human approval ("hold"),
rate limits, its own audit log, and any protection for the policy file. The
match is an exact string comparison, with no patterns and no path handling,
so "/srv/out.txt" and "/srv/./out.txt" are different targets.

Policy file (JSON):

  {"policy_version": "demo-1",
   "allow": [{"tool": "fs.write", "target": "/srv/demo/out.txt"}]}

Run:

  python -m syrebrum_core.example_engine policy.json tcp://127.0.0.1:8765
  syrebrum-core check fs.write /srv/demo/out.txt --failstop tcp://127.0.0.1:8765
"""
from __future__ import annotations

import ipaddress
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

from . import PROTOCOL_VERSION
from .contracts import (
    MAX_DEPTH,
    ContractError,
    check_id,
    is_unicode_text,
    parse_json_object,
)
from .failstop import EffectRequest

MAX_REQUEST_BYTES = 256 * 1024  # args may be 64 KiB of UTF-8; Core sends ASCII with \uXXXX escapes, up to 3x that
MAX_REQUEST_DEPTH = MAX_DEPTH + 2  # the message and request objects wrap args
CONNECTION_TIMEOUT_S = 2.0  # under Core's 5 s, so one stalled client can't use up the next one's wait
LISTED_REASON = "listed in the example allowlist"
UNLISTED_REASON = "not listed in the example allowlist"
_MESSAGE_FIELDS = {"v", "type", "request", "request_hash"}
_REQUEST_FIELDS = {"principal", "tool", "target", "args", "idempotency_key", "tenant", "expires_at"}


class Policy:
    """An exact-match allowlist of (tool, target) pairs."""

    def __init__(self, policy_version: str, pairs: set[tuple[str, str]]) -> None:
        self.policy_version, self.pairs = policy_version, frozenset(pairs)

    @classmethod
    def from_dict(cls, data: dict) -> Policy:
        if not isinstance(data, dict) or set(data) != {"policy_version", "allow"}:
            raise ContractError("policy must have exactly the fields policy_version and allow")
        version, rules = data["policy_version"], data["allow"]
        if not is_unicode_text(version) or not 0 < len(version) <= 64:
            raise ContractError("policy_version must be a string of 1-64 characters")
        if not isinstance(rules, list):
            raise ContractError("allow must be a list")
        pairs = set()
        for rule in rules:
            if not isinstance(rule, dict) or set(rule) != {"tool", "target"}:
                raise ContractError("each allow rule must have exactly the fields tool and target")
            check_id("tool", rule["tool"])
            if not is_unicode_text(rule["target"]) or not 0 < len(rule["target"]) <= 1024:
                raise ContractError("target must be a string of 1-1024 characters")
            pairs.add((rule["tool"], rule["target"]))
        return cls(version, pairs)

    @classmethod
    def load(cls, path: str | Path) -> Policy:
        try:
            text = Path(path).read_text(encoding="utf-8-sig")  # Windows editors may add a byte-order mark
        except UnicodeDecodeError:
            raise ContractError("policy file must be saved as UTF-8") from None
        return cls.from_dict(parse_json_object(text))

    def verdict(self, request: EffectRequest) -> tuple[str, str]:
        if (request.tool, request.target) in self.pairs:
            return "allow", LISTED_REASON
        return "deny", UNLISTED_REASON


def answer(line: bytes, policy: Policy) -> bytes | None:
    """Return the reply for one request line, or None to close without answering.

    Core treats a missing answer as a deny, so None is always the safe choice
    when the request can't be trusted.
    """
    try:
        msg = parse_json_object(line.decode("utf-8"), MAX_REQUEST_DEPTH)
        if set(msg) != _MESSAGE_FIELDS or msg["v"] != PROTOCOL_VERSION or msg["type"] != "decide":
            return None
        fields = msg["request"]
        if not isinstance(fields, dict) or set(fields) != _REQUEST_FIELDS or fields["expires_at"] == 0:
            return None
        request = EffectRequest(**fields)  # validates every field and computes the hash
    except (UnicodeDecodeError, ContractError, TypeError):
        return None
    if msg["request_hash"] != request.request_hash:
        return None  # the hash doesn't describe this request
    if request.expired:
        verdict, reason = "deny", "request expired"
    else:
        verdict, reason = policy.verdict(request)
    reply = {"v": PROTOCOL_VERSION, "verdict": verdict, "reason": reason, "request_hash": request.request_hash,
             "policy_version": policy.policy_version, "approval_id": None}
    return json.dumps(reply).encode("utf-8") + b"\n"


def listen(address: str) -> socket.socket:
    """Open a listening socket on a local address only: unix:/path or tcp://LOOPBACK:PORT."""
    if any(ord(c) < 33 or ord(c) == 127 for c in address):
        raise ContractError("address can't contain spaces or control characters")  # Core's client refuses them too
    if address.startswith("unix:") and hasattr(socket, "AF_UNIX"):
        path = address[5:]
        if not path or os.path.lexists(path):
            raise ContractError("unix: address needs a socket path that doesn't exist yet")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)  # the socket is created owner-only
        try:
            sock.bind(path)
        except OSError:
            sock.close()
            raise
        finally:
            os.umask(old)
    elif address.startswith("tcp://"):
        host, _, port = address[6:].rpartition(":")
        host = host.strip("[]")
        try:
            if "%" in host or not ipaddress.ip_address(host).is_loopback or not 0 <= int(port) < 65536:
                raise ValueError
        except ValueError:
            raise ContractError("TCP address must be a loopback IP and port") from None
        sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "posix":  # lets you stop and restart on the same port; on Windows it would allow port sharing
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, int(port)))
        except OSError:
            sock.close()
            raise
    else:
        raise ContractError("address must start with unix: or tcp://")
    sock.listen(8)
    return sock


def _handle(conn: socket.socket, policy: Policy) -> None:
    deadline = time.monotonic() + CONNECTION_TIMEOUT_S
    buf = b""
    while b"\n" not in buf:
        left = deadline - time.monotonic()
        if left <= 0:
            return
        conn.settimeout(left)
        chunk = conn.recv(4096)
        if not chunk:
            return
        buf += chunk
        if len(buf.split(b"\n", 1)[0]) > MAX_REQUEST_BYTES:
            return
    reply = answer(buf.split(b"\n", 1)[0], policy)
    left = deadline - time.monotonic()
    if reply is not None and left > 0:
        conn.settimeout(left)
        conn.sendall(reply)


def serve(sock: socket.socket, policy: Policy, stop: threading.Event | None = None) -> None:
    """Answer one request per connection until stop is set. One connection at a time."""
    sock.settimeout(0.2)
    while stop is None or not stop.is_set():
        try:
            conn, _ = sock.accept()
        except TimeoutError:
            continue
        except OSError:
            return
        with conn:
            try:
                _handle(conn, policy)
            except OSError:
                pass  # a broken or slow connection gets no answer, which Core reads as deny


def _address_of(sock: socket.socket, asked: str) -> str:
    """The address to give Core. Differs from what was asked for when the port was 0 (pick a free one)."""
    if not asked.startswith("tcp://"):
        return asked
    host, port = sock.getsockname()[:2]
    return f"tcp://[{host}]:{port}" if ":" in host else f"tcp://{host}:{port}"


def _in_private_folder(path: str) -> bool:
    """True if only this user can create, rename or delete files next to path."""
    try:
        st = os.stat(os.path.dirname(path) or ".")
    except OSError:
        return False
    return st.st_uid == os.getuid() and not st.st_mode & 0o022


def _file_id(path: str) -> tuple[int, int] | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return st.st_dev, st.st_ino


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m syrebrum_core.example_engine POLICY.json unix:/path | tcp://127.0.0.1:PORT", file=sys.stderr)
        return 2
    try:
        policy = Policy.load(args[0])
        sock = listen(args[1])
    except (OSError, ContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    socket_path = args[1][5:] if args[1].startswith("unix:") else None
    # Clean up the socket file only where nobody else can swap it for their own.
    created = _file_id(socket_path) if socket_path and _in_private_folder(socket_path) else None
    print(f"example engine (not for production) on {_address_of(sock, args[1])}: {len(policy.pairs)} allowed pair(s), "
          f"policy {policy.policy_version}", file=sys.stderr)
    try:
        with sock:
            serve(sock, policy)
    except KeyboardInterrupt:
        pass
    finally:
        if socket_path and not created:
            print(f"left {socket_path} in place because other users can write to its folder; delete it yourself",
                  file=sys.stderr)
        elif socket_path and _file_id(socket_path) == created:  # still ours, not a replacement
            try:
                os.unlink(socket_path)
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
