# Single-file bundle

`mpmodbus_bundle.py` is a generated artifact that collapses the entire `mpmodbus/` package into one importable `.py` file. Drop it on a MicroPython board (or any host) and you have the full library — no directories, no `__init__.py`, no submodules to keep in sync.

The layered package is still the canonical source. The bundle is built from it and behaves identically — verified by running the same 298-test suite against both.

## When to use which

| Use the **layered package** (`mpmodbus/`) when… | Use the **bundle** (`mpmodbus_bundle.py`) when… |
|---|---|
| You're developing the library itself | You're deploying to a constrained MicroPython board |
| You want `import mpmodbus.crc` (submodule paths) | You want one `mpremote cp` instead of staging a tree |
| You're running the test suite from source | You're vendoring mpmodbus into another project |
| You care about the per-layer import boundary | You don't, and one file is just simpler |
| You wire up updates by reflashing or pushing a tree | You ship **OTA updates** — one file, atomic write, easy hash/version check, no partial-tree-on-flash failure mode |

You can ship both: `deploy_bundle.sh` removes any pre-existing `:mpmodbus/` package directory before uploading the bundle, so the two never shadow each other.

## Build

```sh
python build_bundle.py
```

That's it. Output is `mpmodbus_bundle.py` in the repo root (~150 KB, ~4200 lines). Rerun any time the layered package changes — the bundle is a derived artifact, not a hand-edited file.

The bundler:

1. Walks `mpmodbus/` in dependency order.
2. Strips relative imports (`from .driver import Aggregation`) — symbols are inlined into the bundle's flat namespace.
3. Rewrites namespace-style imports (`from . import const as C`) to `C = sys.modules[__name__]`, so the source's `C.READ_HOLDING_REGISTERS` resolves cleanly against the bundle module.
4. Re-exports `const` and `pdu` as sub-namespace attributes so existing `from mpmodbus import const` style imports keep working.

No `exec`, no string-encoded source, no MicroPython-incompatible syntax. The output is plain Python you can read.

## Verify the bundle has parity with the package

Three escalating levels — pick the one that matches how confident you need to be.

### Host run (fastest, every change)

```sh
python run_tests_bundle.py          # CPython
micropython run_tests_bundle.py     # MicroPython unix port (cwd must be repo root)
```

Runs the existing 298-test suite against the bundle by aliasing every dotted submodule path (`mpmodbus.crc`, `mpmodbus.transport.base`, …) to the flat bundle module in `sys.modules`. CPython finishes in ~2 s. If any test fails, the bundle has drifted — rerun `python build_bundle.py` and re-test.

### Smoke check (one-liner)

```sh
python -c "import mpmodbus_bundle as m; print(m.__version__, len(m.__all__), 'symbols')"
```

Confirms the bundle file imports cleanly on its own (no `mpmodbus/` package on the path).

### On-device run (the real signal)

```sh
COPY_TESTS=1 ./deploy_bundle.sh
```

Then at the ESP32 REPL:

```python
>>> import run_tests_bundle
>>> run_tests_bundle.main()
```

Streams all 298 tests against the on-board bundle. Takes ~20–40 s on an ESP32 (240 MHz, no SPIRAM) — most of that is the persist / topology tests doing real async sleeps. The strongest signal that the bundle works on actual silicon, since it catches anything the unix-port host run can't (float32 quantisation, `ticks_*` wraparound, IDF UART quirks). **Validated: 298/298 passing on ESP32.**

## Deploy

```sh
./deploy_bundle.sh
```

Mirrors `deploy_esp32.sh`'s contract: all remote-side options ON by default, override per run.

| Env var | Default | What it does |
|---|---|---|
| `SERIAL` | `/dev/cu.usbserial-1340` | Board serial port. If missing/busy, falls back to an interactive picker. |
| `KEEP_NAME` | `0` | When `0`, bundle uploads as `:mpmodbus.py` (the drop-in name). When `1`, keeps the source filename `:mpmodbus_bundle.py`. |
| `CLEAN_PKG` | `1` | `rm -r :mpmodbus` on the board first, so a stale package directory can't shadow the bundle. |
| `COPY_MAIN` | `1` | Push `main.py` and `main_bundle.py` (the runnable demos at board root). |
| `COPY_CONFIG` | `1` | Push slim `config/` — every topology + only the drivers a topology references. |
| `COPY_SECRETS` | `1` | Push `secrets.py`. Lints the file first for typos in known names (`QUITE` → `QUIET`, etc.). |
| `COPY_TESTS` | `0` | Push `tests/` + `run_tests_bundle.py`. Opt in for the strongest signal: full 298-test suite running against the bundle on the actual silicon (`>>> import run_tests_bundle; run_tests_bundle.main()`). Off by default to keep deploy small. |

The script always rebuilds the bundle from source before uploading, so you can't deploy a stale artifact by accident.

## The two filename modes

`deploy_bundle.sh` lands the bundle on the board under one of two names:

```
:mpmodbus.py              # default          KEEP_NAME=0
:mpmodbus_bundle.py       # explicit form    KEEP_NAME=1
```

**`:mpmodbus.py`** is the drop-in for the layered package. Existing user code that does `from mpmodbus import ...` works unchanged. This is the right default for "I just want my code to run."

**`:mpmodbus_bundle.py`** is for when you want to keep the bundle alongside the layered package (rare, but useful when bisecting a discrepancy between them). Import as `import mpmodbus_bundle as mpmodbus` to use it.

## `main_bundle.py` — the entry point that works in both modes

`main_bundle.py` is a tiny shim (~50 lines) that runs the same demo as `main.py` — Wi-Fi bring-up, Collector loop, READ/PERSIST/STATE/ERR/RAW lines, the Ctrl-C session summary — but tolerates either deploy mode:

```python
try:
    import mpmodbus            # default deploy: bundle is :mpmodbus.py
except ImportError:
    import mpmodbus_bundle as _bundle
    sys.modules["mpmodbus"] = _bundle   # KEEP_NAME=1 deploy

import main
```

By aliasing the bundle into `sys.modules['mpmodbus']` *before* importing `main`, the existing `from mpmodbus import comm_state_name, mpModbus` inside `main.py` resolves against the bundle. Behaviour stays identical to `main.py` — no copy/paste, no drift.

At the REPL after deploy:

```python
>>> import main; main.run()                      # full Collector demo (assumes :mpmodbus.py)
>>> import main_bundle; main_bundle.run()        # same demo, both deploy modes
>>> import mpmodbus; print(mpmodbus.__version__) # confirm bundle loaded
```

## Caveats

- **Flat module, no submodules.** `from mpmodbus_bundle.crc import crc16` won't work — there is no `crc` submodule. Use `from mpmodbus_bundle import crc16` instead. (The `:mpmodbus.py` deploy doesn't help here either; submodule paths only resolve against the layered package.)
- **`pdu` and `const` are aliases of the bundle module itself.** `from mpmodbus_bundle import const; const.READ_HOLDING_REGISTERS` works, but `const` is the bundle module, so `const.ModbusClient` would *also* resolve. This is a leak, not a correctness issue — the public API surface in `__all__` is unchanged.
- **Rebuild is on you.** Edits to `mpmodbus/` don't update `mpmodbus_bundle.py` automatically. `deploy_bundle.sh` rebuilds before pushing, so the device deploy path is safe. Local imports of the bundle file aren't — re-run `python build_bundle.py` if you've been editing the package.
- **Generated file, ignored by ruff.** `pyproject.toml` excludes `mpmodbus_bundle.py` from the lint sweep — concatenated source legitimately has duplicated `import sys` / `import struct` lines and out-of-order import blocks. The source package is still under the full lint bar.
