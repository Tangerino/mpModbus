# Contributing to mpModbus

Thanks for considering a contribution. mpModbus is small and opinionated;
keeping it that way is part of the value, so this doc is mostly about the
constraints that make a patch likely to land.

## Before you start

For anything bigger than a typo, **open an issue first**. The most
helpful issue describes:

- the use case (what real device or workflow you're trying to support),
- what's not currently possible without changing the library,
- the rough shape of the change you have in mind.

That conversation usually saves both of us from going down a path that
won't merge.

## Dev setup

Clone, install dev deps, run the bar:

```sh
git clone https://github.com/Tangerino/mpModbus.git
cd mpModbus
python -m venv .venv && source .venv/bin/activate
pip install -e .[dev]

ruff check .
ruff format --check .
python run_tests.py
```

All three must pass. CI runs the same three commands plus the test suite
under MicroPython 1.22 (built from source, cached) -- see
`.github/workflows/ci.yml`.

To have those three checks run automatically on every `git push`, enable
the repo's pre-push hook (one-time, per clone):

```sh
git config core.hooksPath .githooks
```

The hook lives in `.githooks/pre-push` (tracked in the repo). Bypass with
`git push --no-verify` if you ever need to.

To run the suite under MicroPython locally (recommended for any change
that touches `mpmodbus/`), build the unix port once:

```sh
git clone --branch v1.22.0 --depth 1 \
  https://github.com/micropython/micropython.git ~/micropython
make -C ~/micropython/mpy-cross
make -C ~/micropython/ports/unix submodules
make -C ~/micropython/ports/unix
~/micropython/ports/unix/build-standard/micropython run_tests.py
```

## Hard constraints

- **Dual-runtime: CPython 3.11+ and MicroPython 1.21+.** Every module in
  `mpmodbus/` must import and run under both. `asyncio` is required and
  available on both. CPython-only stdlib (`typing`, `dataclasses`,
  `pathlib`, `inspect`, `tempfile`, `shutil`, `concurrent.futures`, etc.)
  must not appear at runtime in library code. Guard imports or shim them.
- **No third-party runtime deps.** The lib must drop onto a board's flash
  with no package manager. Dev-only deps (`ruff`) live under
  `[project.optional-dependencies].dev`.
- **No pytest / unittest / mocks.** Tests use the hand-rolled framework in
  `tests/_framework.py` and the fakes in `tests/_helpers.py`. Do not
  introduce decorators, fixtures, or test-discovery magic.
- **Public API must be importable standalone.** Don't rely on hidden
  config singletons, sibling project paths, or filesystem layout.

## Code style

- **Lint**: `ruff check .` must be clean. Config lives in `pyproject.toml`.
  The `ARG` ruleset is enabled — declared-but-unread function arguments
  are flagged. Per-file ignores are allowed for justified cases (see the
  existing entries for `tests/*` and `mpmodbus/aggregation.py`).
- **Format**: `ruff format` (the config in `pyproject.toml`).
- **Type annotations**: built-in types only (`int`, `float`, `str`, `bool`,
  `bytes`, `bytearray`, `list`, `dict`, `tuple`, `set`, `None`, plus local
  class names defined in the same module). Do not import from `typing` —
  that module doesn't exist on MicroPython. For `Optional[X]` /
  `Callable[...]` / `Union[X, Y]` shapes, leave the annotation off rather
  than reach for `typing`. Forward references use the string form
  (`def stop(self) -> "mpModbus":`); no `from __future__ import
  annotations` (MicroPython doesn't recognise it).
- **`.format()` over f-strings** in library code. f-strings work on
  current MicroPython but the older `from machine import ...` constraint
  ports don't support every modern feature; sticking to `.format()`
  keeps the surface narrow.
- **No comments narrating what code does** — naming should carry that.
  Comments explain *why* (a constraint, an invariant, a workaround for a
  specific bug).

## Tests

- A test is any module-level function whose name starts with `test_`.
  Both `def` and `async def` work; the runner detects coroutines and
  dispatches via `asyncio.run`.
- **Test discovery is explicit.** Add new test modules to the `MODULES`
  list in `run_tests.py`. MicroPython's `os` / `importlib` don't give us
  reliable directory walking.
- Cross-runtime fixture helpers live in `tests/_helpers.py` (transport /
  stream fakes), `tests/test_app.py` (`_mkdtemp` / `_rmtree` for
  `tempfile`/`shutil`-free temp directories), and `tests/test_persist.py`
  (`_flatten` adapter for the batched `on_persist` callback).
- **Time-sensitive tests on MicroPython are flakier than on CPython.**
  Assert against invariants ("breaker tripped" / "at least one read")
  rather than exact event counts in fixed windows. See
  `docs/test_on_device.md` for the patterns that work.

## Pull requests

- One logical change per PR. Refactors that aren't strictly needed for
  the change can usually be dropped or split.
- Update `CHANGELOG.md` under the `## [Unreleased]` section. Group your
  entry under one of `Added` / `Changed` / `Deprecated` / `Removed` /
  `Fixed` / `Security`.
- Update the relevant doc(s) -- `docs/userguide.md` for behavioural
  changes, `docs/driver_authoring.md` for driver-JSON schema changes,
  `docs/deploy_on_device.md` / `docs/test_on_device.md` for on-device
  workflow changes.
- Tests for the new behaviour, please. Regression tests for bug fixes.

## Releasing

CI exercises the hermetic suite under CPython 3.11/3.12/3.13 and the
**MicroPython unix port** (same VM, same stdlib subset, no real
hardware). That covers ~95% of MicroPython-specific bugs but cannot
exercise ESP32-only behaviour (UART hardware FIFO, RS-485 wiring,
Wi-Fi, RAM pressure). Before tagging a release:

1. CI green on `main`.
2. **Manual on-device verification**: deploy to a real ESP32 with
   `./deploy_esp32.sh`, run `import run_tests; run_tests.main()` -- all
   tests must pass on-board. Then run `import main; main.run()` against
   the actual meter and confirm one full poll cycle of the topology
   (READ + PERSIST + STATE transitions to ONLINE).
3. `CHANGELOG.md` cleaned up: `## [Unreleased]` block becomes the new
   version section, dated.
4. `git tag -a vX.Y.Z -m "vX.Y.Z"` and `git push origin vX.Y.Z`.

If you don't have ESP32 hardware, that's fine -- flag it on the PR and
the maintainer will run step 2 before tagging.

## License

By contributing, you agree your contribution is licensed under the MIT
License (the project license -- see `LICENSE`).
