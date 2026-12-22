# SPDX-FileCopyrightText: 2026 CCD Enterprise & Development LLC
# SPDX-License-Identifier: Apache-2.0
import ast
import json
import os
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

from syrebrum_core import cli, demo, example_engine
from syrebrum_core.jobs import GENESIS, JobBoard, _receipt_hash


@pytest.fixture(autouse=True)
def _private_tmp(tmp_path, monkeypatch):
    """Throwaway folders land in the test's own owner-only folder."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path


def _json(capsys, *args):
    code = cli.main(["demo", "--json", *args])
    return code, json.loads(capsys.readouterr().out)


def test_demo_shows_a_refusal_an_approval_and_a_refusal_in_order(capsys):
    assert cli.main(["demo"]) == 0
    out = capsys.readouterr().out
    order = [out.index(s) for s in (
        "1. No policy engine", "REFUSED: no FailStop engine is configured", "draft.txt is still there, unchanged",
        "2. Engine running", "APPROVED: listed", "draft.txt is gone",
        "3. Engine running", "REFUSED: not listed", "important.txt is still there, unchanged",
        "Receipts: ok", "teaching example, not for production")]
    assert order == sorted(order)


def test_demo_leaves_nothing_behind(capsys, _private_tmp):
    code, r = _json(capsys)
    assert code == 0 and r["workspace"] is None and r["database"] is None
    assert list(_private_tmp.iterdir()) == []


def test_demo_json_has_real_verdicts_and_a_real_receipt_chain(capsys):
    code, r = _json(capsys)
    assert code == r["exit_code"] == 0
    refused, approved, unlisted = r["steps"]
    assert refused["target"] == approved["target"] != unlisted["target"]  # same request, only the engine changed
    kept = "still there, unchanged"
    assert [(s["verdict"], s["job_state"], s["effect_ran"], s["file_state"]) for s in r["steps"]] == [
        ("deny", "denied", False, kept), ("allow", "succeeded", True, "gone"), ("deny", "denied", False, kept)]
    assert approved["policy_version"] == "demo-1" and r["policy"]["allow"] == [
        {"tool": "fs.delete", "target": approved["target"]}]
    assert [x["event"] for x in approved["receipts"]] == ["submitted", "leased", "effect_authorized", "succeeded"]
    assert approved["decision_receipt"]["event"] == "effect_authorized"
    prev = GENESIS
    for x in (x for s in r["steps"] for x in s["receipts"]):  # recompute the chain from what was printed
        assert x["prev_hash"] == prev
        detail = json.dumps(x["detail"], sort_keys=True, separators=(",", ":"))
        assert x["hash"] == _receipt_hash(x["job_id"], x["event"], detail, x["at"], prev)
        prev = x["hash"]
    assert r["verify"]["ok"] is True and r["verify"]["head"] == prev


def test_keep_leaves_the_real_files_policy_and_receipts(capsys):
    code, r = _json(capsys, "--keep")
    assert code == 0
    ws = Path(r["workspace"])
    assert not (ws / demo.LISTED).exists()
    assert (ws / demo.UNLISTED).read_bytes() == demo.FILES[demo.UNLISTED]
    assert example_engine.Policy.load(ws / "policy.json").pairs == {(demo.TOOL, str(ws / demo.LISTED))}
    board = JobBoard(r["database"], readonly=True)
    try:
        stored = board.receipts()
    finally:
        board.close()
    assert [(s.seq, s.hash, s.prev_hash, s.detail) for s in stored] == [
        (x["seq"], x["hash"], x["prev_hash"], x["detail"]) for step in r["steps"] for x in step["receipts"]]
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


def test_demo_only_talks_to_loopback(capsys, monkeypatch):
    seen = []

    class Watched(socket.socket):
        def connect(self, address):
            seen.append(address)
            super().connect(address)

        def bind(self, address):
            seen.append(address)
            super().bind(address)
    monkeypatch.setattr(socket, "socket", Watched)
    assert cli.main(["demo"]) == 0
    assert len(seen) == 3 and {a[0] for a in seen} == {"127.0.0.1"}


def test_demo_ignores_a_configured_engine_and_db(capsys, monkeypatch, _private_tmp):
    monkeypatch.setenv("SYREBRUM_FAILSTOP", "tcp://127.0.0.1:1")
    monkeypatch.setenv("SYREBRUM_HOME", str(_private_tmp / "home"))
    code = cli.main(["--db", str(_private_tmp / "other.db"), "demo", "--json"])
    r = json.loads(capsys.readouterr().out)
    assert code == 0 and r["steps"][0]["reason"].startswith("no FailStop engine is configured")
    assert not (_private_tmp / "home").exists() and not (_private_tmp / "other.db").exists()


@pytest.mark.parametrize("stuck", [("allow", example_engine.LISTED_REASON), ("deny", example_engine.UNLISTED_REASON)])
def test_demo_reports_an_engine_that_misbehaves(capsys, monkeypatch, stuck):
    """An engine that says the same thing to everything makes the demo fail, so a pass means something."""
    monkeypatch.setattr(example_engine.Policy, "verdict", lambda self, request: stuck)
    assert cli.main(["demo"]) == 4
    out = capsys.readouterr().out
    assert out.count("THIS IS NOT WHAT SHOULD HAVE HAPPENED") == 1 and "Please report this" in out


def test_an_engine_that_dies_before_step_3_does_not_pass(capsys, monkeypatch):
    """Core denies when the engine goes quiet. That is right, but it isn't the refusal the demo promises."""
    real = example_engine.answer
    monkeypatch.setattr(example_engine, "answer",
                        lambda line, policy: None if demo.UNLISTED.encode() in line else real(line, policy))
    code, r = _json(capsys)
    assert code == 4 and [s["as_promised"] for s in r["steps"]] == [True, True, False]
    assert r["steps"][2]["verdict"] == "deny" and r["steps"][2]["file_state"] == "still there, unchanged"


def test_file_state_is_byte_exact_and_never_blocks(tmp_path):
    path = tmp_path / demo.UNLISTED
    assert demo._file_state(path) == demo.GONE
    path.write_bytes(demo.FILES[demo.UNLISTED])
    assert demo._file_state(path) == demo.UNCHANGED
    path.write_bytes(demo.FILES[demo.UNLISTED].replace(b"\n", b"\r\n"))
    assert demo._file_state(path) == "still there, but changed"
    path.unlink()
    path.mkdir()
    assert demo._file_state(path) == "no longer a regular file"
    if hasattr(os, "mkfifo"):
        path.rmdir()
        os.mkfifo(path)  # reading this would wait forever
        assert demo._file_state(path) == "no longer a regular file"


def test_a_folder_that_cannot_be_removed_is_reported(capsys, monkeypatch, _private_tmp):
    monkeypatch.setattr(demo.shutil, "rmtree", lambda *a, **k: None)
    assert cli.main(["demo", "--json"]) == 0
    out, err = capsys.readouterr()
    json.loads(out)  # stdout stays clean JSON
    assert str(next(_private_tmp.iterdir())) in err


def test_demo_help_explains_the_exit_codes(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["demo", "--help"])
    assert e.value.code == 0
    assert "Exits 0 when every step ended as promised" in " ".join(capsys.readouterr().out.split())


def test_nothing_but_the_demo_uses_the_example_engine():
    """Core must never fall back to the teaching engine."""
    src = Path(demo.__file__).parent
    users = {p.name for p in src.rglob("*.py") if "example_engine" in p.read_text(encoding="utf-8")}
    assert users == {"demo.py", "example_engine.py"}


def test_keep_prints_commands_that_work_here(capsys):
    """Many systems have no `python` command, or one that doesn't have Core installed."""
    assert cli.main(["demo", "--keep"]) == 0
    assert f"{sys.executable} -m syrebrum_core.example_engine" in capsys.readouterr().out.replace('"', "")


def test_readme_links_work_on_pypi_and_point_at_real_files():
    root = Path(__file__).resolve().parents[1]
    links = re.findall(r"\]\(([^)]+)\)", (root / "README.md").read_text(encoding="utf-8"))
    assert links and all(link.startswith("https://") for link in links)  # relative links are dead on PyPI
    ours = [link.split("/blob/main/")[1] for link in links if "/blob/main/" in link]
    assert len(ours) > 10 and [f for f in ours if not (root / f).is_file()] == []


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
