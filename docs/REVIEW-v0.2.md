# Review: Syrebrum Core v0.2.0

v0.2.0 adds the `demo` command, a teaching engine and developer documents. The
job runner, the FailStop protocol and the receipts are unchanged since v0.1.0,
which has its own [review](REVIEW-v0.1.md).

The code was reviewed at commit `d9f92f0`. After it, one commit, `4bad633`,
added two lines to `.github/dependabot.yml` to fix the Semgrep finding
below. Every other later commit before the release changes documents only.

## Reviewers

Two AI models from different companies read the new code: OpenAI GPT-6.2 Astra
and Google Gemini 4 Neon. **They read the source and did not run it.** Each
wrote its first findings without seeing the other's; before its fifth round,
GPT-6.2 Astra was given a summary of what had been fixed for Gemini. Both
first said not to ship. The fixes went back to them, and on `d9f92f0`, the
fifth round for GPT-6.2 Astra and the second for Gemini 4 Neon, both reported
no open High or Medium finding. A third model, Gemini 4 Hydrogen, read an
earlier commit once. Its two findings are fixed, and it wasn't asked to look
again.

They read the engine, the demo, the README and the FailStop client.
GPT-6.2 Astra also read the tests for the engine and the demo. In a last
round both read the command line, docs/EXTENDING.md, the changelog, the CI
workflow and an earlier version of this record, and reported no High or Medium finding there. Both
made their final yes depend on a clean Semgrep result. They then read the
Dependabot change in `4bad633` and had no High or Medium finding.
GOVERNANCE.md and CODE_OF_CONDUCT.md weren't reviewed. None of the three
models found a way to get an allow for a (tool, target) pair that isn't
listed.

## Findings and fixes

| Severity | Finding | Fix | Test |
|---|---|---|---|
| Medium | The demo passed if the engine died before the last step, because Core denies then too | Each step must end with the expected verdict and the expected reason | `test_an_engine_that_dies_before_step_3_does_not_pass` |
| Medium | The engine didn't answer the largest or the most deeply nested requests Core can send | Limits raised to fit what Core sends | `test_the_largest_args_core_accepts_get_an_answer`, `test_the_deepest_args_core_accepts_get_an_answer` |
| Medium | A line could pass the size limit by part of one read, and a reply could go out after the deadline | Length checked after every read; no reply after the deadline | `test_oversized_line_gets_no_answer` (the deadline has no test of its own) |
| Medium | On exit the engine could delete a socket file that something else had put in its place; a later message advised deleting a file that might not be the engine's | It never deletes a socket file and never advises it | `test_unix_socket_file_is_never_deleted_for_you` |
| Medium | Changing the process umask wasn't safe with threads, and Windows ignores it | A lock around the change; `unix:` is refused on Windows | `test_unix_address_is_refused_where_the_file_would_not_be_private` (the lock has no test) |
| Medium | A fix made during the review could crash or hang the demo if its file was replaced by a folder or a pipe | The file is checked first and read only if it is a regular file, then compared byte for byte. Another program running as you could still swap it between the two steps; the reviewer accepted that for a private throwaway folder | `test_file_state_is_byte_exact_and_never_blocks` |
| Medium | The README's Python example failed in folders other users can write to, and submitted a different job than it registered | It uses an in-memory board and shows a denied write | run by hand |
| Medium | `demo --keep` printed a `python` command that many systems don't have | It prints the Python that has Core installed | `test_keep_prints_commands_that_work_here` |
| Medium | The demo's text promised more about the network and the disk than it controls | Text narrowed | `test_demo_only_talks_to_loopback` |
| Low | A changed file was reported as gone; a failed cleanup was silent; port 0 and addresses with spaces were printed as if usable; README links were dead on PyPI | Fixed | `tests/test_demo.py`, `tests/test_example_engine.py` |

Our own testing also found that the engine couldn't restart on the same port
for about a minute (`test_engine_can_restart_on_the_same_port`), and that a
policy file saved by some Windows tools gave a confusing error
(`test_policy_saved_by_windows_tools`).

## Scan results

Run on 2026-12-22 (UTC) on commit `4bad633`.

| Check | Tool | Result |
|---|---|---|
| Static analysis | Semgrep 1.186.0, the rule packs listed in the v0.1 review | 0 findings; 372 rules, 47 files. 8 files under `tests/` were not scanned, because Semgrep skips them by default |
| Python security lint | Bandit 1.9.4 on `src` and `examples` | 0 findings |
| Lint | Ruff 0.17.6 in CI (incl. flake8-bandit and bugbear rules) | 0 findings |
| Secrets | Gitleaks 8.21.2 (files, and the git history of every branch) | 0 leaks |
| Dependencies | pip-audit 2.10.1 | no known vulnerabilities; Core has no runtime dependencies |
| Licensing | REUSE 6.3.0 | compliant |
| CI workflow | zizmor 1.32.0, offline mode | 0 findings; 7 suggestions that only its pedantic mode shows (missing names and comments, no concurrency limit on `ci`) |

Semgrep first ran on commit `f9546e3` and had one Medium finding
(`dependabot-missing-cooldown`): the Dependabot settings for the build actions
set no waiting period for new versions. They now wait seven days, which leaves
time for a bad release to be caught. Security updates are not delayed. The
result in the table is from the scan after that fix.

## Tests

309 tests passed in GitHub Actions on Linux (Python 3.10 to 3.14), macOS and
Windows (3.13). The built package was installed in clean environments on
Linux with Python 3.10, 3.13 and 3.14, and `syrebrum-core demo` refused,
approved and refused as documented.

## Limits of this review

AI reviewers and scanners find many problems but not all of them, and no
person outside the project has reviewed this release. Read
[THREAT_MODEL.md](THREAT_MODEL.md) for what Core doesn't defend against. The
example engine is for teaching and doesn't protect anything. Report anything
we missed privately as described in [SECURITY.md](../SECURITY.md).
