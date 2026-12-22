# Changelog

## Unreleased

- Added `syrebrum_core.providers.nebius.NebiusProvider`, an optional adapter
  for open models hosted on Nebius Token Factory. It is off unless your code
  constructs it with your own key, and it calls only the models you list
  (OpenAI gpt-oss-120b and NVIDIA Nemotron 3 Super by default).

## 0.2.0

- Added `syrebrum-core demo`: an agent asks to delete files in a throwaway
  folder. You see a refusal with no engine, an approval with the teaching
  engine, a refusal for a file that isn't on its list, and the receipts.
- Added a teaching FailStop engine, `python -m syrebrum_core.example_engine`.
  It isn't for production, and Core never uses it on its own: with no engine
  configured, every effect is still denied.
- Added docs/EXTENDING.md (how to build handlers, engines and adapters),
  GOVERNANCE.md and CODE_OF_CONDUCT.md.
- Added a test that fails if anything under `src/` imports outside the
  standard library.
- No change to the FailStop protocol, the receipt format or the Python API.

## 0.1.0

- First public release.
