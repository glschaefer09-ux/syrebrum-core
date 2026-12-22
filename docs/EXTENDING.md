# Building on Syrebrum Core

Core has three places where your code plugs in. Each one is small on purpose,
and none of them needs a change to Core itself.

| You want to | Build | Interface |
|---|---|---|
| Make Core do a new kind of work | an effect handler | `Worker.register()` |
| Decide what Core is allowed to do | a FailStop engine | [FailStop protocol v1](SPEC.md) |
| Use a different local model | a model adapter | see `src/syrebrum_core/providers/ollama.py` |
| Use a hosted open model | `NebiusProvider`, with your own key | see `src/syrebrum_core/providers/nebius.py` |

Anything you build against these interfaces is yours, under any license
([COMMERCIAL.md](../COMMERCIAL.md)). Naming rules are in
[TRADEMARKS.md](../TRADEMARKS.md): "works with Syrebrum Core" and "implements
the FailStop protocol v1" are fine when true.

## Ten-minute tour: see an allow happen

Out of the box every effect is denied, because no policy engine is running.
The package includes a small **teaching** engine so you can watch the allow
path work. It isn't a reference engine and isn't for production; its docstring
lists what it leaves out.

```
pip install syrebrum-core
syrebrum-core demo
```

That shows a refusal, an approval and another refusal in one go. To run the
engine yourself, carry on.

Write a policy file, `policy.json`:

```json
{"policy_version": "demo-1",
 "allow": [{"tool": "fs.write", "target": "/srv/demo/out.txt"}]}
```

Start the engine in one terminal:

```
python -m syrebrum_core.example_engine policy.json tcp://127.0.0.1:8765
```

Ask it from another:

```
syrebrum-core check fs.write /srv/demo/out.txt --failstop tcp://127.0.0.1:8765
syrebrum-core check fs.write /etc/hosts --failstop tcp://127.0.0.1:8765
```

The first is allowed (exit code 0). The second is denied (exit code 3). Stop
the engine and both are denied: no engine means no effects.

## 1. Effect handlers

A handler is a function. A read-only handler gets the job payload. An effect
handler gets exactly the target and args the engine approved, and nothing else.

```python
from syrebrum_core.contracts import Task
from syrebrum_core.failstop import SocketFailStop
from syrebrum_core.jobs import JobBoard
from syrebrum_core.worker import Worker

board = JobBoard(":memory:")   # or a file in a folder only you can write to
worker = Worker(board, "my-worker", SocketFailStop("tcp://127.0.0.1:8765"))

def write_note(target: str, args: dict) -> dict:
    ...  # do the work for `target`
    return {"written": target}

worker.register("notes.write", write_note, effect=True, tool="fs.write")
board.submit(Task("notes.write", {"target": "/srv/demo/out.txt", "args": {}}))
worker.run()
```

Rules that keep a handler safe to run:

- **Mark every handler that changes anything as `effect=True`.** A handler
  registered without it is never checked. This is the one thing Core can't
  verify for you.
- **Use only `target` and `args`.** Don't read extra instructions from the
  environment, a file or the network: the engine didn't approve those.
- **Be idempotent.** Delivery is at-least-once. If a worker crashes after the
  effect but before recording it, the job runs again with a new approval.
- **Return a dict** of plain JSON. It's stored in the receipt.
- **Pick a clear tool name.** The engine's policy is written against it
  (`fs.write`, `shell.run`, `mail.send`). Reuse an existing name when your
  handler does the same kind of thing.

## 2. FailStop engines

An engine answers one question: may this exact effect happen? You can write
one in any language. The whole protocol is in [SPEC.md](SPEC.md); the short
version of what an engine must do:

1. Listen on a Unix socket or a loopback TCP port. Core refuses to connect to
   anything else.
2. Read one line of JSON. Cap its size and time out slow clients.
3. Recompute `request_hash` from the request (canonical JSON, then SHA-256)
   and refuse to answer if it doesn't match. SPEC.md has test vectors.
4. Decide `allow`, `hold` or `deny`.
5. Reply within 5 seconds with exactly six fields, echoing the hash.

Core treats every doubt as a deny, so when your engine isn't sure, the safe
moves are to answer `deny` or to close the connection.

[`example_engine.py`](../src/syrebrum_core/example_engine.py) does these
five steps in about 150 lines, and
[`tests/test_example_engine.py`](../tests/test_example_engine.py) shows how to
test an engine against Core's real client. Things a real engine needs that the
example leaves out: rules about who is asking and with what arguments, human
approval, rate limits, its own audit log, and protection for its policy.

In Python you can also pass an object with a `decide(request)` method straight
to `Worker`. Its answer is validated like a wire reply, but it runs inside
your process and can't be timed out, so use a socket for any engine you don't
fully trust.

## 3. Model adapters

Core's local adapter talks to an Ollama server. It's the pattern to copy:
loopback only unless the user opts in, no proxy use, no redirects, a size cap
on replies and a call budget. A new adapter that keeps those properties, with
tests for each, is welcome. One that needs a new runtime dependency should
start as a Discussion first, because standard library only is a promise.

## Sharing what you built

- **Show it:** post in
  [Discussions](https://github.com/glschaefer09-ux/syrebrum-core/discussions)
  under Show and tell.
- **Propose a change to Core:** open a proposal issue first for anything that
  touches the protocol, a deny path or the receipt format.
- **Contribute:** see [CONTRIBUTING.md](../CONTRIBUTING.md). Every change to a
  behaviour needs a test, especially every deny path.
