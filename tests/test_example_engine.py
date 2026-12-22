# SPDX-FileCopyrightText: 2026 CCD Enterprise & Development LLC
# SPDX-License-Identifier: Apache-2.0
"""The example engine must stay a correct v1 engine: the demo runs it and the
extension guide points developers at it."""
import json
import os
import runpy
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from syrebrum_core import example_engine as engine
from syrebrum_core.contracts import MAX_DEPTH, ContractError, JobState, Task, Verdict
from syrebrum_core.failstop import EffectRequest, SocketFailStop, check
from syrebrum_core.jobs import JobBoard
from syrebrum_core.worker import Worker

POLICY = {"policy_version": "demo-1", "allow": [{"tool": "fs.write", "target": "/srv/demo/out.txt"}]}


def req(**kw):
    base = dict(principal="w1", tool="fs.write", target="/srv/demo/out.txt", idempotency_key="k1")
    base.update(kw)
    return EffectRequest(**base)


def line(r, **change):
    msg = {"v": "1", "type": "decide", "request": r.to_dict(), "request_hash": r.request_hash}
    msg.update(change)
    return json.dumps(msg).encode()


@pytest.fixture
def running():
    policy = engine.Policy.from_dict(POLICY)
    sock = engine.listen("tcp://127.0.0.1:0")
    stop = threading.Event()
    t = threading.Thread(target=engine.serve, args=(sock, policy, stop), daemon=True)
    t.start()
    yield f"tcp://127.0.0.1:{sock.getsockname()[1]}"
    stop.set()
    t.join(timeout=5)
    sock.close()


def test_listed_pair_is_allowed(running):
    d = check(SocketFailStop(running), req())
    assert d.verdict is Verdict.ALLOW and d.policy_version == "demo-1"


@pytest.mark.parametrize("change", [
    {"target": "/srv/demo/other.txt"}, {"target": "/srv/demo/./out.txt"}, {"target": "/srv/demo/out.txt "},
    {"tool": "shell.run"}, {"tool": "fs.write2"},
])
def test_anything_else_is_denied(running, change):
    assert check(SocketFailStop(running), req(**change)).verdict is Verdict.DENY


def test_args_and_non_ascii_survive_the_wire(running):
    d = check(SocketFailStop(running), req(args={"note": "é", "n": 3, "nested": {"ok": True}}))
    assert d.verdict is Verdict.ALLOW


def test_reply_has_exactly_the_v1_fields():
    r = req()
    reply = json.loads(engine.answer(line(r), engine.Policy.from_dict(POLICY)))
    assert set(reply) == {"v", "verdict", "reason", "request_hash", "policy_version", "approval_id"}
    assert reply["request_hash"] == r.request_hash and reply["verdict"] == "allow"


@pytest.mark.parametrize("raw", [
    b"", b"not json", b"\xff\xfe", b"[]", b"{}", b'{"v":"1","v":"1"}',
])
def test_garbage_gets_no_answer(raw):
    assert engine.answer(raw, engine.Policy.from_dict(POLICY)) is None


@pytest.mark.parametrize("change", [
    {"v": "2"}, {"type": "other"}, {"request_hash": "0" * 64}, {"extra": 1}, {"request": []},
])
def test_untrusted_request_gets_no_answer(change):
    assert engine.answer(line(req(), **change), engine.Policy.from_dict(POLICY)) is None


def test_hash_for_another_request_gets_no_answer():
    allowed, other = req(), req(target="/etc/passwd")
    forged = line(other, request_hash=allowed.request_hash)
    assert engine.answer(forged, engine.Policy.from_dict(POLICY)) is None


def test_request_field_changes_get_no_answer():
    r = req()
    for change in ({"expires_at": 0}, {"principal": "bad id"}, {"surprise": 1}):
        fields = {**r.to_dict(), **change}
        raw = json.dumps({"v": "1", "type": "decide", "request": fields, "request_hash": r.request_hash}).encode()
        assert engine.answer(raw, engine.Policy.from_dict(POLICY)) is None


def test_expired_request_is_denied():
    r = req(expires_at=time.time() - 5)
    assert json.loads(engine.answer(line(r), engine.Policy.from_dict(POLICY)))["verdict"] == "deny"


@pytest.mark.parametrize("bad", [
    {}, {"policy_version": "p", "allow": {}}, {"policy_version": "", "allow": []},
    {"policy_version": "p", "allow": [{"tool": "fs.write"}]},
    {"policy_version": "p", "allow": [{"tool": "bad tool", "target": "/x"}]},
    {"policy_version": "p", "allow": [{"tool": "fs.write", "target": ""}]},
    {"policy_version": "p", "allow": [], "extra": 1},
])
def test_bad_policy_is_rejected(bad):
    with pytest.raises(ContractError):
        engine.Policy.from_dict(bad)


@pytest.mark.parametrize("addr", ["tcp://0.0.0.0:0", "tcp://192.0.2.1:9", "tcp://example.com:9", "http://127.0.0.1:9", "unix:",
                                  "unix:/tmp/a b"])
def test_engine_listens_only_locally(addr):
    with pytest.raises(ContractError):
        engine.listen(addr)


def test_silent_client_does_not_block_the_next_one(running, monkeypatch):
    monkeypatch.setattr(engine, "CONNECTION_TIMEOUT_S", 0.3)
    host, port = running[6:].rsplit(":", 1)
    with socket.create_connection((host, int(port))):  # connects and says nothing
        assert check(SocketFailStop(running), req()).verdict is Verdict.ALLOW


def test_worker_runs_only_the_listed_effect(running):
    board = JobBoard(":memory:")
    worker = Worker(board, "w1", SocketFailStop(running))
    ran = []
    worker.register("demo.write", lambda target, args: ran.append(target) or {"wrote": target}, effect=True,
                    tool="fs.write")
    board.submit(Task("demo.write", {"target": "/srv/demo/out.txt"}))
    board.submit(Task("demo.write", {"target": "/etc/passwd"}))
    first, second = worker.run_once(), worker.run_once()
    assert first.state is JobState.SUCCEEDED and second.state is JobState.DENIED
    assert ran == ["/srv/demo/out.txt"]
    assert board.verify()[0]


def test_engine_can_restart_on_the_same_port():
    """Stopping the engine and starting it again is part of the tour in docs/EXTENDING.md."""
    policy, address = engine.Policy.from_dict(POLICY), "tcp://127.0.0.1:0"
    for _ in range(3):
        sock, stop = engine.listen(address), threading.Event()
        address = f"tcp://127.0.0.1:{sock.getsockname()[1]}"
        t = threading.Thread(target=engine.serve, args=(sock, policy, stop), daemon=True)
        t.start()
        assert check(SocketFailStop(address), req()).verdict is Verdict.ALLOW
        stop.set()
        t.join(timeout=5)
        sock.close()


def test_policy_saved_by_windows_tools(tmp_path, capsys):
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps(POLICY), encoding="utf-8-sig")  # Notepad's "UTF-8 with BOM"
    assert engine.Policy.load(policy).pairs == {("fs.write", "/srv/demo/out.txt")}
    policy.write_text(json.dumps(POLICY), encoding="utf-16")  # `echo ... > policy.json` in Windows PowerShell
    assert engine.main([str(policy), "tcp://127.0.0.1:0"]) == 2
    assert capsys.readouterr().err == "error: policy file must be saved as UTF-8\n"


def test_port_in_use_is_a_clear_error(tmp_path, capsys):
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps(POLICY), encoding="utf-8")
    with engine.listen("tcp://127.0.0.1:0") as sock:
        assert engine.main([str(policy), f"tcp://127.0.0.1:{sock.getsockname()[1]}"]) == 2
    assert capsys.readouterr().err.startswith("error: ")


@pytest.mark.parametrize("args", [
    {"text": "\u00e9" * 30_000},  # 60 KB of UTF-8, 180 KB on the wire
    {"text": "\U0001f600" * 16_000}, {"list": [1] * 32_000},
])
def test_the_largest_args_core_accepts_get_an_answer(running, args):
    assert check(SocketFailStop(running), req(args=args)).verdict is Verdict.ALLOW


def test_the_deepest_args_core_accepts_get_an_answer(running):
    args = {}
    for _ in range(MAX_DEPTH - 1):
        args = {"a": args}
    assert check(SocketFailStop(running), req(args=args)).verdict is Verdict.ALLOW
    with pytest.raises(ContractError):
        req(args={"a": args})  # one deeper and Core itself refuses, so this is the limit


@pytest.mark.parametrize("ending", [b"\n", b""])
def test_oversized_line_gets_no_answer(running, monkeypatch, ending):
    raw = line(req(args={"text": "x" * 5000}))
    monkeypatch.setattr(engine, "MAX_REQUEST_BYTES", len(raw) - 1)
    host, port = running[6:].rsplit(":", 1)
    with socket.create_connection((host, int(port)), timeout=5) as s:
        s.sendall(raw + ending)
        try:
            assert s.recv(1) == b""
        except ConnectionResetError:
            pass  # closed with unread data: also no answer


def test_free_port_is_printed(tmp_path, capsys, monkeypatch):
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps(POLICY), encoding="utf-8")
    ports = []
    monkeypatch.setattr(engine, "serve", lambda sock, policy: ports.append(sock.getsockname()[1]))
    assert engine.main([str(policy), "tcp://127.0.0.1:0"]) == 0
    assert ports[0] != 0 and f"tcp://127.0.0.1:{ports[0]}:" in capsys.readouterr().err


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX") or os.name != "posix", reason="needs Unix sockets")
@pytest.mark.parametrize("replaced", [False, True])
def test_unix_socket_is_removed_only_if_it_is_still_ours(monkeypatch, replaced):
    with tempfile.TemporaryDirectory(dir="/tmp") as d:  # noqa: S108 - socket paths must be short
        policy, path = Path(d) / "p.json", Path(d) / "s"
        policy.write_text(json.dumps(POLICY), encoding="utf-8")

        def serve(sock, policy):
            if replaced:
                other = Path(d) / "other"
                other.write_text("someone else's", encoding="utf-8")
                other.replace(path)
        monkeypatch.setattr(engine, "serve", serve)
        assert engine.main([str(policy), f"unix:{path}"]) == 0
        assert path.exists() is replaced


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX") or os.name != "posix", reason="needs Unix sockets")
def test_unix_socket_in_a_shared_folder_is_left_for_you_to_delete(monkeypatch, capsys):
    with tempfile.TemporaryDirectory(dir="/tmp") as d:  # noqa: S108 - socket paths must be short
        policy, path = Path(d) / "p.json", Path(d) / "s"
        policy.write_text(json.dumps(POLICY), encoding="utf-8")
        os.chmod(d, 0o777)  # noqa: S103 - the case under test
        monkeypatch.setattr(engine, "serve", lambda sock, policy: None)
        assert engine.main([str(policy), f"unix:{path}"]) == 0
        assert path.exists() and "delete it yourself" in capsys.readouterr().err


def test_default_timeout_is_shorter_than_cores():
    assert engine.CONNECTION_TIMEOUT_S < SocketFailStop("tcp://127.0.0.1:9").timeout_s


def test_runs_as_a_module_for_people_who_only_installed_the_package():
    env = {**os.environ, "PYTHONPATH": str(Path(engine.__file__).parents[1])}  # find this package, installed or not
    r = subprocess.run([sys.executable, "-m", "syrebrum_core.example_engine"], env=env, capture_output=True, text=True,
                       timeout=30)
    assert r.returncode == 2 and "usage: python -m syrebrum_core.example_engine" in r.stderr


def test_the_script_in_examples_is_the_same_engine():
    script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "examples" / "allowlist_engine.py"))
    assert script["main"] is engine.main
