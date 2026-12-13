# SPDX-FileCopyrightText: 2026 CCD Enterprise & Development LLC
# SPDX-License-Identifier: Apache-2.0
import ast
import json
import shutil
import socket
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

from syrebrum_core import cli, demo
from syrebrum_core.contracts import Decision, Verdict
from syrebrum_core.jobs import GENESIS, JobBoard, _receipt_hash


@pytest.fixture(autouse=True)
def _private_tmp(tmp_path, monkeypatch):
    """Throwaway folders land in the test's own owner-only folder."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path


def _json(capsys, *args):
    code = cli.main(["demo", "--json", *args])
    return code, json.loads(capsys.readouterr().out)


def test_demo_exits_3_and_tells_the_story_in_order(capsys):
    assert cli.main(["demo"]) == 3
    out = capsys.readouterr().out
    order = [out.index(s) for s in ("What the agent tried", "DENIED: no FailStop engine is configured",
                                    "Receipt (as stored)", "hash  ", "prev  ", "Verify", "Next: https://")]
    assert order == sorted(order)
    assert "still there, unchanged" in out and "never ran" in out
    assert "Exit code 3 (denied) is the success case" in out


def test_demo_leaves_nothing_behind(capsys, _private_tmp):
    code, r = _json(capsys)
    assert code == 3 and r["workspace"] is None and r["database"] is None
    assert list(_private_tmp.iterdir()) == []


def test_demo_json_has_verdict_and_a_real_chained_receipt(capsys):
    code, r = _json(capsys)
    assert code == r["exit_code"] == 3
    assert r["verdict"] == "deny" and r["job_state"] == "denied"
    assert r["reason"] == "no FailStop engine is configured; effects are disabled"
    assert r["effect_ran"] is False and r["file_untouched"] is True
    assert [x["event"] for x in r["receipts"]] == ["submitted", "leased", "denied"]
    prev = GENESIS
    for x in r["receipts"]:  # recompute the chain from what was printed
        assert x["prev_hash"] == prev
        detail = json.dumps(x["detail"], sort_keys=True, separators=(",", ":"))
        assert x["hash"] == _receipt_hash(x["job_id"], x["event"], detail, x["at"], prev)
        prev = x["hash"]
    assert r["receipt"] == r["receipts"][-1]
    assert r["receipt"]["detail"]["decision"]["reason"] == r["reason"]
    assert r["verify"]["ok"] is True and r["verify"]["head"] == prev


def test_keep_file_survives_and_printed_receipt_is_the_stored_one(capsys):
    code, r = _json(capsys, "--keep")
    assert code == 3
    ws = Path(r["workspace"])
    assert (ws / demo.FILE_NAME).read_text(encoding="utf-8") == demo.FILE_TEXT
    board = JobBoard(r["database"], readonly=True)
    try:
        stored = board.receipts()
    finally:
        board.close()
    assert [(s.seq, s.hash, s.prev_hash, s.detail) for s in stored] == \
           [(x["seq"], x["hash"], x["prev_hash"], x["detail"]) for x in r["receipts"]]
    assert cli.main(["--db", r["database"], "verify", "--expect-head", r["verify"]["head"]]) == 0


def test_tampering_with_a_copy_of_the_demo_database_fails_verify(capsys, _private_tmp):
    _, r = _json(capsys, "--keep")
    copy = _private_tmp / "copy"
    shutil.copytree(r["workspace"], copy)
    db = sqlite3.connect(copy / "demo.db")
    db.execute("UPDATE receipts SET detail=replace(detail, 'deny', 'allow') WHERE event='denied'")
    db.commit()
    db.close()
    capsys.readouterr()
    assert cli.main(["--db", str(copy / "demo.db"), "verify"]) == 4
    assert "receipt 3 was altered" in capsys.readouterr().out
    assert cli.main(["--db", r["database"], "verify"]) == 0  # the original is untouched


def test_demo_uses_no_network(capsys, monkeypatch):
    def no_sockets(*a, **k):
        raise AssertionError("the demo opened a socket")
    monkeypatch.setattr(socket, "socket", no_sockets)
    monkeypatch.setattr(socket, "create_connection", no_sockets)
    assert cli.main(["demo"]) == 3


def test_demo_ignores_a_configured_engine_and_db(capsys, monkeypatch, _private_tmp):
    monkeypatch.setenv("SYREBRUM_FAILSTOP", "tcp://127.0.0.1:1")
    monkeypatch.setenv("SYREBRUM_HOME", str(_private_tmp / "home"))
    code = cli.main(["--db", str(_private_tmp / "other.db"), "demo", "--json"])
    r = json.loads(capsys.readouterr().out)
    assert code == 3 and r["reason"].startswith("no FailStop engine is configured")
    assert not (_private_tmp / "home").exists() and not (_private_tmp / "other.db").exists()


def test_the_delete_handler_is_real_so_the_deny_is_load_bearing():
    """With an engine that says yes, the same job really deletes the file.
    The demo is the gate working, not a handler that does nothing."""
    class AllowAll:
        def decide(self, request):
            return Decision(Verdict.ALLOW, "test engine", request.request_hash, "test-1")

    r = demo.run_scenario(failstop=AllowAll(), keep=True)
    try:
        assert r["effect_ran"] is True and r["file_untouched"] is False
        assert not (Path(r["workspace"]) / demo.FILE_NAME).exists()
        assert r["job_state"] == "succeeded" and r["exit_code"] == demo.EXIT_UNEXPECTED
    finally:
        shutil.rmtree(r["workspace"])


def test_demo_help_explains_exit_3(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["demo", "--help"])
    assert e.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "Exits 3 because the demo effect is denied - that is the success case." in out


def test_core_imports_only_the_standard_library():
    src = Path(demo.__file__).parent
    for path in src.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module]
            else:
                continue
            for name in names:
                assert name.split(".")[0] in sys.stdlib_module_names, f"{path.name} imports {name}"
