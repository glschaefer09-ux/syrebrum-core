# SPDX-FileCopyrightText: 2026 CCD Enterprise & Development LLC
# SPDX-License-Identifier: Apache-2.0
"""`syrebrum-core demo`: watch the gate refuse an effect, and keep the proof.

The demo is not a script that prints "DENIED". It queues a real job on a real
job board in a throwaway folder, registers a handler that really would delete
a file, and lets the ordinary worker run it. No FailStop engine is configured,
so the worker refuses, records why in a hash-chained receipt, and the file is
still there afterwards. Everything shown is read back from the database.

No network, no writes outside the throwaway folder, and it never reads
SYREBRUM_FAILSTOP: the demo always runs with effects disabled.
"""
from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import asdict
from pathlib import Path

from .contracts import JobState, Task
from .failstop import FailStopClient, NoFailStop
from .jobs import JobBoard
from .worker import Worker

EXIT_DENIED = 3      # the success case: the gate refused the effect
EXIT_UNEXPECTED = 4  # the demo did not behave as promised

KIND = "demo.delete-file"
TOOL = "fs.delete"
AGENT = "demo-agent"
FILE_NAME = "important.txt"
FILE_TEXT = "quarterly numbers - do not delete\n"
REPO_URL = "https://github.com/glschaefer09-ux/syrebrum-core"


def run_scenario(failstop: FailStopClient | None = None, keep: bool = False) -> dict:
    """Run the scenario and return everything the demo reports, read back from disk.

    failstop is for tests only (to show the handler is real). The command line
    never passes one, so effects are always disabled.
    """
    workdir = Path(tempfile.mkdtemp(prefix="syrebrum-demo-"))  # owner-only (0700)
    try:
        target = workdir / FILE_NAME
        target.write_text(FILE_TEXT, encoding="utf-8")
        db = workdir / "demo.db"
        ran: list[str] = []

        def delete_file(approved_target: str, args: dict) -> dict:
            # A real effect: if the gate ever let this through, the file would be gone.
            if Path(approved_target) != target:
                raise ValueError("the demo only ever targets its own file")
            ran.append(approved_target)
            target.unlink()
            return {"deleted": approved_target}

        board = JobBoard(db)
        try:
            worker = Worker(board, AGENT, failstop if failstop is not None else NoFailStop())
            worker.register(KIND, delete_file, effect=True, tool=TOOL)
            submitted = board.submit(Task(KIND, {"target": str(target)}, idempotency_key="demo-1", max_attempts=1))
            worker.run_once()
            job = board.get(submitted.id)
            receipts = [asdict(r) for r in board.receipts(job.id)]
            ok, message, count, head = board.verify()
        finally:
            board.close()
        untouched = target.is_file() and target.read_text(encoding="utf-8") == FILE_TEXT
        decision = job.result or {}
        denied = job.state is JobState.DENIED and not ran and untouched and ok
        return {
            "attempt": {"agent": AGENT, "tool": TOOL, "target": str(target), "job_id": job.id},
            "verdict": decision.get("verdict"),
            "reason": decision.get("reason"),
            "job_state": job.state.value,
            "effect_ran": bool(ran),
            "file_untouched": untouched,
            "receipt": receipts[-1] if receipts else None,
            "receipts": receipts,
            "verify": {"ok": ok, "message": message, "count": count, "head": head},
            "workspace": str(workdir) if keep else None,
            "database": str(db) if keep else None,
            "exit_code": EXIT_DENIED if denied else EXIT_UNEXPECTED,
        }
    finally:
        if not keep:
            shutil.rmtree(workdir, ignore_errors=True)


def _human(r: dict) -> str:
    a, rc, v = r["attempt"], r["receipt"] or {}, r["verify"]
    lines = [
        "Syrebrum Core demo: an agent tries something it was never allowed to do.",
        "",
        "1. What the agent tried",
        f"   {a['agent']} asked to run {a['tool']} on {FILE_NAME}",
        f"   (job {a['job_id']}, queued and run by the normal worker)",
        "",
        "2. Verdict",
        f"   DENIED: {r['reason']}" if r["verdict"] == "deny"
        else f"   UNEXPECTED: job ended as {r['job_state']}",
        "   Core is deny-by-default. v0.1 ships no policy engine, and with none",
        "   configured every effect is refused before its handler starts.",
        f"   The file is {'still there, unchanged' if r['file_untouched'] else 'NOT intact'}."
        f" The delete handler {'never ran' if not r['effect_ran'] else 'RAN'}.",
        "",
        "3. Receipt (as stored)",
        f"   seq   {rc.get('seq')}   event {rc.get('event')}",
        f"   hash  {rc.get('hash')}",
        f"   prev  {rc.get('prev_hash')}",
        f"   detail {json.dumps(rc.get('detail'), sort_keys=True)}",
        f"   Each receipt's hash covers the one before it ({len(r['receipts'])} in this chain).",
        "",
        "4. Verify",
        f"   {'ok' if v['ok'] else 'FAILED'}: {v['message']}",
        "   A passing verify means no receipt was edited, removed or reordered,",
        "   and the job's kind, payload, result and state match its receipts.",
    ]
    if r["workspace"]:
        lines += ["   Check it yourself:",
                  f"     syrebrum-core --db {r['database']} verify",
                  f"     syrebrum-core --db {r['database']} receipts",
                  f"   Kept in {r['workspace']} (delete it when you're done)."]
    else:
        lines += ["   The throwaway folder is gone. Run `syrebrum-core demo --keep` to keep",
                  "   the database and run `verify` on it yourself."]
    lines += ["",
              f"Next: {REPO_URL}#use",
              "",
              "Exit code 3 (denied) is the success case for this demo." if r["exit_code"] == EXIT_DENIED
              else "The demo did not end in a clean deny. Please report this."]
    return "\n".join(lines)


def main(keep: bool = False, as_json: bool = False) -> int:
    result = run_scenario(keep=keep)
    print(json.dumps(result, indent=2, sort_keys=True) if as_json else _human(result))
    return result["exit_code"]
