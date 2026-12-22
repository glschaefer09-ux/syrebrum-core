# Syrebrum Core

A small, local job runner that **refuses to run any effect (a write, command
or send) unless a policy engine says yes.** Core's own bookkeeping, its job
database, is the only thing it writes without asking. Python standard library
only, no runtime dependencies, nothing leaves your machine by default.

Status: v0.2.0. Apache-2.0. Maintained by
[CCD Enterprise & Development LLC](https://www.syrebrum.com/core/).

## What it does (and what the tests prove)

| Promise | Proven by |
|---|---|
| Effects (writes, commands, sends) are **denied** when no FailStop engine is configured | `tests/test_worker.py`, `tests/test_failstop.py` |
| A missing, slow, silent, malformed (including invalid Unicode or deep nesting), incomplete, wrong-version, or wrong-request answer is **denied** | `tests/test_failstop.py`, `test_malformed_allow_never_runs_handler` |
| An allow is bound to one exact request by a SHA-256 hash; it can't be reused for another | `test_hash_binds_every_field`, `test_socket_engine_cannot_forge_hash_for_other_request` |
| The policy socket is local only (Unix socket or loopback TCP) | `test_bad_addresses_rejected` |
| An effect handler gets exactly the target and args that were approved, and doesn't start if the job was cancelled or its lease lost before the final pre-effect check | `tests/test_worker.py`, `test_cancel_during_policy_wait_stops_effect` |
| Each approval is recorded in a receipt before the effect starts (proof of approval, not of execution) | `test_approval_recorded_before_effect_even_if_handler_fails` |
| Jobs are leased; a crashed worker's job is retried after its lease expires; a worker whose lease was taken over can't finish it | `tests/test_jobs.py` |
| Parallel threads and processes never hold a current lease on the same job | `test_concurrent_threads_never_double_claim`, `test_concurrent_processes_never_double_claim` |
| Every state change writes a hash-chained receipt; `verify` checks the chain and each job's kind, payload, result and state against its receipts; a saved head detects removed history up to that point | `test_tampering_detected`, `test_verify_detects_payload_and_result_edits`, `test_verify_detects_kind_change_and_removed_job`, `test_head_detects_truncation` |
| The local model adapter talks only to loopback addresses (127.0.0.1, ::1, localhost) unless you opt in, ignores proxies, never follows redirects, and has a call budget | `tests/test_providers_cli.py` |
| The optional Nebius adapter is off unless your code constructs it with a key. It accepts only Nebius's own address (or loopback) and the models on its list, never follows redirects, keeps the key out of errors and `repr`, and has a call budget | `tests/test_nebius_provider.py` |
| The example engine allows only exactly listed (tool, target) pairs, listens only locally, and gives no answer to a request it can't verify | `tests/test_example_engine.py` |
| `syrebrum-core demo` runs real delete jobs through the normal worker: refused with no engine, approved when listed, refused when not; the printed receipts are the stored ones and it talks only to 127.0.0.1 | `tests/test_demo.py` |
| Core never falls back to the example engine: only `demo` uses it | `test_nothing_but_the_demo_uses_the_example_engine` |
| The inventory is read-only, runs no programs, makes no network calls and replaces the host name with a pseudonymous hash | `test_inventory_runs_no_programs_and_no_network` |

367 tests, offline (they use loopback sockets), Python 3.10 to 3.14. CI runs
Linux on 3.10 to 3.14 and Windows and macOS on 3.13.

## Install

```
pip install syrebrum-core
```

## See it refuse and approve (one command)

```
syrebrum-core demo
```

An agent asks to delete files in a throwaway folder. Its jobs go through the
normal job board and worker. Trimmed output of a real run:

```
1. No policy engine
   demo-agent asks: fs.delete draft.txt
   REFUSED: no FailStop engine is configured; effects are disabled
   draft.txt is still there, unchanged. The delete handler never ran.

2. Engine running, file on its list
   demo-agent asks: fs.delete draft.txt
   APPROVED: listed in the example allowlist
   draft.txt is gone. The delete handler ran.

3. Engine running, file not on its list
   demo-agent asks: fs.delete important.txt
   REFUSED: not listed in the example allowlist
   important.txt is still there, unchanged. The delete handler never ran.

Receipts: ok, 10 receipts and 3 jobs verified.
```

Step 1 is how Core behaves when you install it: with no engine, every effect is
refused. Steps 2 and 3 run a small **teaching** engine that approves exactly
what one list names. It isn't for production, and only this command starts it.
The demo exits 0 when every step ended as shown and 4 when one didn't.

`syrebrum-core demo --keep` keeps the files, the policy and the receipts, and
prints the commands to run the same engine yourself. `--json` gives
machine-readable output. The only connection the demo makes is to 127.0.0.1,
its files go in a throwaway folder in your temp directory, and `--db` and
`SYREBRUM_FAILSTOP` are ignored.

## Use

```
syrebrum-core submit core.inventory
syrebrum-core work
syrebrum-core list
syrebrum-core verify
syrebrum-core check fs.write /etc/hosts
```

Exit codes: 0 ok, 2 bad input or unusable database, 3 denied, 4 verification failed.
`list`, `receipts` and `verify` open the database read-only.

`check` exits with code 3 (denied) until you point it at a FailStop engine
with `--failstop unix:/path/to.sock` or `SYREBRUM_FAILSTOP`. Data lives in
`~/.syrebrum/core.db` (override with `SYREBRUM_HOME` or `--db`).

Save the `head` value printed by `verify`. Later, run
`syrebrum-core verify --expect-head <value>` to detect if anyone deleted
recent history.

### In Python

```python
from syrebrum_core.jobs import JobBoard
from syrebrum_core.contracts import Task
from syrebrum_core.worker import Worker

board = JobBoard(":memory:")   # or a file in a folder only you can write to
board.submit(Task("files.write", {"target": "out.txt", "args": {"text": "hello"}}))

def my_writer(target: str, args: dict) -> dict:   # gets exactly what FailStop approved
    with open(target, "w", encoding="utf-8") as f:
        f.write(args["text"])
    return {"written": target}

w = Worker(board, "my-worker")          # no FailStop engine => effects disabled
w.register("files.write", my_writer, effect=True, tool="fs.write")
job = w.run_once()
print(job.state.value, job.result["reason"])
# denied no FailStop engine is configured; effects are disabled
```

## Documents

- [docs/SPEC.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/docs/SPEC.md): the FailStop protocol v1, so anyone can build a compatible engine
- [docs/EXTENDING.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/docs/EXTENDING.md): how to build handlers, engines and adapters on Core, with a ten-minute tour
- [src/syrebrum_core/example_engine.py](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/src/syrebrum_core/example_engine.py): a teaching example of a v1 engine (not a reference engine, not for production)
- [docs/THREAT_MODEL.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/docs/THREAT_MODEL.md): what Core defends against and what it doesn't
- [docs/DATA.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/docs/DATA.md): what is stored and what is sent (nothing, by default)
- [docs/PROVENANCE.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/docs/PROVENANCE.md): where the code came from and how it's licensed
- [docs/REVIEW-v0.1.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/docs/REVIEW-v0.1.md): independent review and scan results for v0.1
- [docs/REVIEW-v0.2.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/docs/REVIEW-v0.2.md): the same for what v0.2 adds
- [CHANGELOG.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/CHANGELOG.md): what changed, release by release
- [SECURITY.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/SECURITY.md), [SUPPORT.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/SUPPORT.md), [CONTRIBUTING.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/CONTRIBUTING.md),
  [GOVERNANCE.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/GOVERNANCE.md), [CODE_OF_CONDUCT.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/CODE_OF_CONDUCT.md)

## Roadmap (not in v0.2)

These are plans, not features. Nothing below exists yet:
multi-machine workers over an authenticated channel, more local model adapters,
signed receipts, and a reference FailStop engine.

## License

Apache-2.0, copyright 2026 CCD Enterprise & Development LLC. See
[LICENSE](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/LICENSE) and [NOTICE](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/NOTICE). The license doesn't cover the Syrebrum
or FailStop names; see [TRADEMARKS.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/TRADEMARKS.md). Commercial products are
described in [COMMERCIAL.md](https://github.com/glschaefer09-ux/syrebrum-core/blob/main/COMMERCIAL.md).
