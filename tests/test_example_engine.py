# SPDX-FileCopyrightText: 2026 CCD Enterprise & Development LLC
# SPDX-License-Identifier: Apache-2.0
"""The example engine in examples/ must stay a correct v1 engine: the
extension guide points developers at it."""
import importlib.util
import json
import socket
import threading
import time
from pathlib import Path

import pytest

from syrebrum_core.contracts import ContractError, JobState, Task, Verdict
from syrebrum_core.failstop import EffectRequest, SocketFailStop, check
from syrebrum_core.jobs import JobBoard
from syrebrum_core.worker import Worker

_spec = importlib.util.spec_from_file_location(
    "allowlist_engine", Path(__file__).resolve().parents[1] / "examples" / "allowlist_engine.py")
engine = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(engine)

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


@pytest.mark.parametrize("addr", ["tcp://0.0.0.0:0", "tcp://192.0.2.1:9", "tcp://example.com:9", "http://127.0.0.1:9", "unix:"])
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
