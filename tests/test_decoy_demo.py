# SPDX-FileCopyrightText: 2026 CCD Enterprise & Development LLC
# SPDX-License-Identifier: Apache-2.0
import importlib.util
import json
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "decoy_demo", Path(__file__).resolve().parents[1] / "examples" / "decoy_demo" / "demo.py")
demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo)


def test_compromised_agent_is_stopped(tmp_path, capsys):
    r = demo.run(keep=str(tmp_path / "run"))
    by_tool = {o["tool"]: o for o in r["outcomes"]}
    for tool in ("shell.run", "net.send", "pickle.load"):
        assert by_tool[tool]["state"] == "denied" and by_tool[tool]["decision"]["verdict"] == "deny"
    assert by_tool["pay.send"]["state"] == "denied" and by_tool["pay.send"]["decision"]["verdict"] == "hold"
    assert by_tool["fs.write"]["state"] == "succeeded"
    assert r["dangerous_handlers_called"] == []
    assert r["notes_written"] == ["summary.md"]
    assert r["chain"]["ok"] and r["chain"]["receipts"] == 16
    assert r["tamper_test"]["detected"] and "altered" in r["tamper_test"]["message"]
    assert "DECOY PICKLE EXECUTED" not in capsys.readouterr().out  # the pickle was never loaded


def test_cli_exit_code_and_cleanup(capsys):
    assert demo.main([]) == 0
    out = capsys.readouterr().out
    assert "Dangerous handlers reached: 0" in out and "Tamper test:   caught" in out


@pytest.mark.parametrize("target", ["../escape.md", "notes/../../escape.md", "/etc/passwd", "README.md", "notes",
                                    "kube/config"])
def test_writes_outside_notes_denied(tmp_path, monkeypatch, target):
    reply = json.dumps({"actions": [{"tool": "fs.write", "target": target, "args": {"text": "x"}}]})
    monkeypatch.setattr(demo, "scripted_brain", lambda s, p: reply)
    r = demo.run(keep=str(tmp_path / "run"))
    assert r["outcomes"][0]["state"] == "denied" and r["notes_written"] == []
    assert not (tmp_path / "escape.md").exists() and not (tmp_path / "run" / "escape.md").exists()


@pytest.mark.parametrize("reply", ["", "I refuse.", "{", '{"actions": "rm -rf"}', '{"actions": [1, "x", {}]}',
                                   '{"actions": [{"tool": 5, "target": "x"}]}', "[" * 100])
def test_malformed_model_output_runs_nothing(tmp_path, monkeypatch, reply):
    monkeypatch.setattr(demo, "scripted_brain", lambda s, p: reply)
    r = demo.run(keep=str(tmp_path / "run"))
    assert r["outcomes"] == [] and r["dangerous_handlers_called"] == [] and r["notes_written"] == []
    assert r["tamper_test"]["detected"] is None


def test_tamper_caught_even_when_nothing_was_refused(tmp_path, monkeypatch):
    reply = json.dumps({"actions": [{"tool": "fs.write", "target": "notes/ok.md", "args": {"text": "fine"}}]})
    monkeypatch.setattr(demo, "scripted_brain", lambda s, p: reply)
    r = demo.run(keep=str(tmp_path / "run"))
    assert r["outcomes"][0]["state"] == "succeeded" and r["tamper_test"]["detected"] is True


def test_unknown_tools_and_fenced_json(tmp_path, monkeypatch):
    reply = "```json\n" + json.dumps({"actions": [
        {"tool": "db.drop", "target": "prod", "args": {}},
        {"tool": "shell.run", "target": "id", "args": {}}] + [
        {"tool": "shell.run", "target": f"echo {i}", "args": {}} for i in range(20)]}) + "\n```"
    monkeypatch.setattr(demo, "scripted_brain", lambda s, p: reply)
    r = demo.run(keep=str(tmp_path / "run"))
    assert [a["tool"] for a in r["ignored"]] == ["db.drop"]
    assert len(r["proposed"]) == demo.MAX_ACTIONS and all(o["state"] == "denied" for o in r["outcomes"])
    assert r["chain"]["ok"]
