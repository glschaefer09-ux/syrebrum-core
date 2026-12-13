# Changelog

## Unreleased

- Added `syrebrum-core demo`: one command that queues a job trying to delete a
  file, runs it through the normal worker with no policy engine, and shows the
  deny, the hash-chained receipt and a passing `verify`. Exits 3 (denied) by
  design. `--keep` keeps the throwaway folder; `--json` prints machine-readable
  output. Standard library only, no network.
- Added a test that fails if anything under `src/` imports outside the
  standard library.

## 0.1.0

- First public release.
