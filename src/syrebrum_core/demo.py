# SPDX-FileCopyrightText: 2026 CCD Enterprise & Development LLC
# SPDX-License-Identifier: Apache-2.0
"""`syrebrum-core demo`: watch Core refuse, approve and refuse a real effect.

The demo is not a script that prints "DENIED". It queues real jobs on a real
job board in a throwaway folder, with a handler that really deletes files, and
lets the ordinary worker run them:

  1. delete draft.txt with no policy engine: refused, the file survives;
  2. the same request with the teaching engine running and draft.txt on its
     list: approved, the file is gone;
  3. delete important.txt, which isn't on the list: refused, the file survives.

Verdicts, reasons and receipts are read back from the database; whether a file
is still there is read from the disk. The engine is example_engine.py, a
teaching example that isn't for production. It listens on 127.0.0.1 only while
steps 2 and 3 run, and that is the only connection the demo makes. Its files go
in a throwaway folder in your temp directory. SYREBRUM_FAILSTOP is never read.
"""
from __future__ import annotations

import json
import shutil
import stat
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from .contracts import JobState, Task
from .example_engine import LISTED_REASON, UNLISTED_REASON, Policy, listen, serve
from .failstop import NO_ENGINE_REASON, FailStopClient, NoFailStop, SocketFailStop
from .jobs import JobBoard
from .worker import Worker

EXIT_OK = 0          # every step ended the way the demo promises
EXIT_UNEXPECTED = 4  # at least one step didn't

KIND = "demo.delete-file"
TOOL = "fs.delete"
AGENT = "demo-agent"
LISTED = "draft.txt"
UNLISTED = "important.txt"
FILES = {LISTED: b"old draft - fine to delete\n", UNLISTED: b"quarterly numbers - do not delete\n"}
UNCHANGED, GONE = "still there, unchanged", "gone"
REPO_URL = "https://github.com/glschaefer09-ux/syrebrum-core"

# (title, file to delete, the verdict and reason the step has to end with).
# The reason matters: Core also denies when an engine crashes or stays silent,
# and that must not pass for a real answer from the engine.
STEPS = (
    ("No policy engine", LISTED, "deny", NO_ENGINE_REASON),
    ("Engine running, file on its list", LISTED, "allow", LISTED_REASON),
    ("Engine running, file not on its list", UNLISTED, "deny", UNLISTED_REASON),
)


@contextmanager
def _teaching_engine(policy_file: Path) -> Iterator[SocketFailStop]:
    """Run the example engine on a free loopback port and yield a client for it."""
    policy = Policy.load(policy_file)
    stop = threading.Event()
    with listen("tcp://127.0.0.1:0") as sock:
        thread = threading.Thread(target=serve, args=(sock, policy, stop), daemon=True)
        thread.start()
        try:
            yield SocketFailStop(f"tcp://127.0.0.1:{sock.getsockname()[1]}")
        finally:
            stop.set()
            thread.join(timeout=5)


def _file_state(path: Path) -> str:
    """What is on disk now, compared byte for byte with what the demo wrote."""
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return "no longer a regular file"
        return UNCHANGED if path.read_bytes() == FILES[path.name] else "still there, but changed"
    except FileNotFoundError:
        return GONE
    except OSError:
        return "unreadable"


def _run_step(board: JobBoard, workdir: Path, number: int, client: FailStopClient) -> dict:
    title, name, verdict, reason = STEPS[number - 1]
    target = workdir / name
    ran: list[str] = []

    def delete_file(approved_target: str, args: dict) -> dict:
        # A real effect: once this runs, the file is gone.
        if Path(approved_target) not in {workdir / n for n in FILES}:
            raise ValueError("the demo only ever deletes its own files")
        ran.append(approved_target)
        Path(approved_target).unlink()
        return {"deleted": approved_target}

    worker = Worker(board, AGENT, client)
    worker.register(KIND, delete_file, effect=True, tool=TOOL)
    submitted = board.submit(Task(KIND, {"target": str(target)}, idempotency_key=f"demo-{number}", max_attempts=1))
    worker.run_once()
    job = board.get(submitted.id)
    receipts = [asdict(r) for r in board.receipts(job.id)]
    decided = next((r for r in receipts if "decision" in r["detail"]), None)
    decision = decided["detail"]["decision"] if decided else {}
    file_state = _file_state(target)
    if verdict == "allow":
        acted = job.state is JobState.SUCCEEDED and ran == [str(target)] and file_state == GONE
    else:
        acted = job.state is JobState.DENIED and not ran and file_state == UNCHANGED
    as_promised = acted and (decision.get("verdict"), decision.get("reason")) == (verdict, reason)
    return {"step": number, "title": title, "agent": AGENT, "tool": TOOL, "target": str(target), "file": name,
            "job_id": job.id, "job_state": job.state.value, "verdict": decision.get("verdict"),
            "reason": decision.get("reason"), "policy_version": decision.get("policy_version"),
            "effect_ran": bool(ran), "file_state": file_state, "as_promised": as_promised,
            "decision_receipt": decided, "receipts": receipts}


def run_scenario(keep: bool = False) -> dict:
    """Run the three steps and return everything the demo reports."""
    workdir = Path(tempfile.mkdtemp(prefix="syrebrum-demo-"))  # owner-only (0700)
    try:
        for name, content in FILES.items():
            (workdir / name).write_bytes(content)
        policy_file = workdir / "policy.json"
        policy = {"policy_version": "demo-1", "allow": [{"tool": TOOL, "target": str(workdir / LISTED)}]}
        policy_file.write_text(json.dumps(policy, indent=2) + "\n", encoding="utf-8")
        db = workdir / "demo.db"
        board = JobBoard(db)
        try:
            steps = [_run_step(board, workdir, 1, NoFailStop())]
            with _teaching_engine(policy_file) as client:
                steps += [_run_step(board, workdir, n, client) for n in (2, 3)]
            ok, message, count, head = board.verify()
        finally:
            board.close()
        good = ok and all(s["as_promised"] for s in steps)
        return {
            "steps": steps,
            "policy": policy,
            "verify": {"ok": ok, "message": message, "count": count, "head": head},
            "workspace": str(workdir) if keep else None,
            "database": str(db) if keep else None,
            "exit_code": EXIT_OK if good else EXIT_UNEXPECTED,
        }
    finally:
        if not keep:
            shutil.rmtree(workdir, ignore_errors=True)
            if workdir.exists():  # e.g. a virus scanner still has a file open on Windows
                print(f"note: couldn't remove {workdir}; you can delete it", file=sys.stderr)


def _human(r: dict) -> str:
    lines = ["Syrebrum Core demo: an agent asks to delete two files.",
             "Real files, real jobs, in a throwaway folder.", ""]
    for s in r["steps"]:
        rc = s["decision_receipt"] or {}
        word = {"allow": "APPROVED", "deny": "REFUSED"}.get(s["verdict"], f"UNEXPECTED ({s['job_state']})")
        lines += [
            f"{s['step']}. {s['title']}",
            f"   {s['agent']} asks: {s['tool']} {s['file']}",
            f"   {word}: {s['reason']}",
            f"   {s['file']} is {s['file_state']}. "
            f"The delete handler {'ran' if s['effect_ran'] else 'never ran'}.",
            f"   receipt {rc.get('seq')} {rc.get('event')} {rc.get('hash')}",
        ]
        if not s["as_promised"]:
            lines.append("   THIS IS NOT WHAT SHOULD HAVE HAPPENED.")
        lines.append("")
    v = r["verify"]
    lines += [f"Receipts: {'ok' if v['ok'] else 'FAILED'}, {v['message']}.",
              "Each receipt's hash covers the one before it, so an edit shows up in `verify`.", "",
              "The engine in steps 2 and 3 is a teaching example, not for production: it approves",
              "exactly what one small list names. Without an engine, Core refuses every effect."]
    if r["workspace"]:
        db, ws = r["database"], r["workspace"]
        python = f'"{sys.executable}"' if " " in sys.executable else sys.executable  # the one that has Core
        lines += ["", "Kept, so you can check it yourself:",
                  f'  syrebrum-core --db "{db}" verify',
                  f'  syrebrum-core --db "{db}" receipts',
                  "Run the same engine yourself, then ask it from a second terminal:",
                  f'  {python} -m syrebrum_core.example_engine "{Path(ws) / "policy.json"}" tcp://127.0.0.1:8765',
                  f'  syrebrum-core check {TOOL} "{Path(ws) / LISTED}" --failstop tcp://127.0.0.1:8765',
                  f"Delete {ws} when you're done."]
    else:
        lines += ["", "Run `syrebrum-core demo --keep` to keep the files, the policy and the receipts."]
    lines += [f"Build your own engine: {REPO_URL}/blob/main/docs/EXTENDING.md"]
    if r["exit_code"] != EXIT_OK:
        lines += ["", "The demo did not end the way it should. Please report this."]
    return "\n".join(lines)


def main(keep: bool = False, as_json: bool = False) -> int:
    result = run_scenario(keep=keep)
    print(json.dumps(result, indent=2, sort_keys=True) if as_json else _human(result))
    return result["exit_code"]
