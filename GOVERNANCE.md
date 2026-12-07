# How this project is run

Syrebrum Core is maintained by CCD Enterprise & Development LLC. It's a small
project, so the rules are short.

## Who decides

The maintainers at CCD review and merge changes and make the final call when
people disagree. Today that is a small team. As regular contributors appear,
we'll add outside maintainers and write down here how that works.

## How changes land

1. Questions and ideas start in
   [Discussions](https://github.com/glschaefer09-ux/syrebrum-core/discussions).
2. Bugs are issues. Larger changes start as a proposal issue, so the design is
   agreed before anyone writes code.
3. Every change is a pull request that passes `scripts/check.sh` in CI and is
   reviewed by a maintainer.
4. Releases follow [docs/RELEASE-CHECKLIST.md](docs/RELEASE-CHECKLIST.md),
   including an independent review of the release commit.

## What we won't trade away

These are the reasons Core exists. A change that weakens one of them won't be
merged, however useful it is otherwise:

- Effects are denied unless a FailStop engine allows that exact request.
- Every doubt is a deny.
- Standard library only at runtime.
- Nothing leaves the machine unless the user configures it.
- Every promise in the README maps to a test.

## Compatibility

The FailStop protocol v1 in [docs/SPEC.md](docs/SPEC.md) is the public
interface. A change that would break a working v1 engine needs a new protocol
version, not an edit to v1. While Core is at 0.x, its Python API may still
change between minor versions; changes are listed in the release notes.

## Roadmap

The roadmap is the short list in the [README](README.md). It's a plan, not a
promise. To argue for something, open a proposal.
