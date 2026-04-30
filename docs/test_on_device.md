# Running the test suite on a MicroPython device

How to run the 284-test hermetic suite on a real board, interpret the output, and diagnose any failures.

## Prerequisites

- Library and tests already deployed to the board — see `docs/deploy_on_device.md`.

## Run the whole suite

`run_tests.py` is a single-purpose entry point: no Wi-Fi, no secrets, no Collector — just the hermetic test framework iterating every module in `MODULES`. Same code on CPython and MicroPython.

```sh
mpremote connect /dev/cu.usbserial-1340 repl
```

```python
>>> import run_tests
>>> run_tests.main()
```

Or non-interactively:

```sh
mpremote connect /dev/cu.usbserial-1340 run run_tests.py
```

### Against the bundle

The same suite can be run against the single-file `mpmodbus_bundle.py` instead of the layered package — see [`docs/bundle.md`](bundle.md). Deploy with the test files included:

```sh
COPY_TESTS=1 ./deploy_bundle.sh
```

Then at the REPL:

```python
>>> import run_tests_bundle
>>> run_tests_bundle.main()
```

`run_tests_bundle` aliases every dotted submodule path (`mpmodbus.crc`, `mpmodbus.transport.base`, …) to the flat bundle module before invoking the same test runner, so existing tests resolve unchanged. All 298 tests passing here is the strongest signal the bundle has parity with the layered package on the actual silicon. Validated on ESP32.

What you'll see:

1. Each test module prints a `pass` / `FAIL` / `ERROR` line per test.
2. A summary at the end:
   ```
   ----------------------------------------
   284 passed, 0 failed
   ```
3. The return value of `run_tests.main()` is the exit code (`0` = all green).

## Expected timing

On an ESP32 (240 MHz, no SPIRAM) the full suite runs in roughly **20–40 seconds** — most of that is the persist / topology tests that do real async sleeps. CPython for comparison is about **2 seconds**.

Slow tests individually:

| Test                                                                 | Approx. duration |
|----------------------------------------------------------------------|------------------|
| `test_always_persist_with_avg_resets_between_emits`                  | ~0.6 s            |
| `test_periodic_*` (periodic emit tests use fake clock + real sleeps) | ~0.3 s each       |
| `test_circuit_breaker_*`, `test_collector_reconnects_*`              | ~0.3 s each       |
| Everything else                                                      | <0.02 s            |

## Reading the output

Example tail of a clean run:

```
tests.test_persist
  pass tests.test_persist.test_always_persist_with_avg_resets_between_emits
  pass tests.test_persist.test_expression_persist_error_reported_via_on_error
  ...
  pass tests.test_persist.test_persist_never_emits_nothing
----------------------------------------
284 passed, 0 failed
```

Each prefix means:

- `pass` — test completed successfully.
- `FAIL` — `AssertionError` raised (a library-level `assert_*` helper).
- `ERROR` — any other exception (`TypeError`, `AttributeError`, etc.) escaped.

`FAIL` means "the code worked but produced the wrong answer." `ERROR` means "the code didn't even finish." Both appear in the failure summary at the end:

```
failures:
   tests.test_foo.test_bar - AssertionError: expected 42, got 41
   tests.test_baz.test_qux - TypeError: ...
```

## Running just one test module

Both `run_tests` and its modules are importable at the REPL. To run, say, only `test_compat`:

```python
>>> from tests import _framework, test_compat
>>> _framework.run_modules([test_compat])
```

Returns `0` if all tests in that module pass, `1` otherwise.

## Running one test function

```python
>>> from tests import test_crc
>>> test_crc.test_known_vector_read_holding_registers()   # raises on failure
```

No output on success; an exception with a descriptive message on failure.

## Common failures and what they mean

The hermetic suite is designed to run unchanged on both CPython and MicroPython. A failure *specifically on MicroPython* is almost always one of these categories:

### `'bytearray' object doesn't support item deletion`

MicroPython's `bytearray` doesn't support slice deletion (`del buf[:n]`). The test fakes in `tests/_helpers.py` rebuild via reassignment instead. If you see this, make sure you've deployed the latest `tests/_helpers.py`.

### `NameError: name 'TimeoutError' isn't defined`

MicroPython's asyncio doesn't ship a builtin `TimeoutError` (CPython 3.11+ aliases it from `asyncio.TimeoutError`). Must use `except asyncio.TimeoutError:` explicitly. See `mpmodbus/transport/tcp.py`.

### `'module' object has no attribute 'path'`

MicroPython's `os` module has no `.path` submodule. Access it via `getattr(os, "path", None)` with a fallback. See `mpmodbus/loader.py`.

### `'_FutureShim' object isn't iterable`

MicroPython's asyncio expects awaitables to be iterable (for `yield from`). The library now returns plain coroutines for `submit_write` rather than custom awaitables; see `topology.py` history.

### `expected NameError, raised AttributeError`

MicroPython's empty-`__builtins__` sandboxing is weaker than CPython's. Tests that assert a specific exception class from a restricted `eval` accept any exception now. See `tests/test_expression.py`.

### `AssertionError` with a float comparison

ESP32 MicroPython may default to 32-bit IEEE-754 floats (single precision). Any computation involving timestamps > 2²⁴ (about 16.7 million) will lose precision. Use integer seconds or smaller test values.

In production, `_next_wall_clock_boundary` and the periodic `next_window_end_ts` are kept as `int` end-to-end so the boundary math is exact regardless of timestamp magnitude. The regression test `test_next_boundary_keeps_precision_at_modern_unix_timestamps` exercises a 2026-ish timestamp deliberately to catch any reintroduction of `float()` on this code path.

### `ImportError: no module named 'tempfile'` / `'shutil'`

These stdlib modules don't ship in MicroPython. The test files use small wrapper helpers — `_mkdtemp()` and `_rmtree()` in `tests/test_app.py` — that fall through to `tempfile`/`shutil` on CPython and to `os.mkdir` + a manual `os.listdir`/`os.remove` walk on MicroPython. If you copy a test from a CPython project, swap any `tempfile.mkdtemp()` / `shutil.rmtree(...)` calls for these helpers.

### `expected len >= N, got M` where M < N

MicroPython asyncio is slower than CPython. Timing-sensitive tests that rely on "roughly K poll cycles in T seconds" need wider sleep windows on-device. If you see this, the test needs to relax its lower bound or extend its `asyncio.sleep`.

## Timing notes for adding your own tests

Write tests to invariants, not to specific event counts:

```python
# Fragile on ESP32 -- too-tight scheduling window:
assert_true(len(events) >= 10)

# Resilient -- checks the invariant we actually care about:
assert_true(len(events) >= 1)
max_v = max(events)
assert_true(max_v <= 30.0)   # doesn't drift upward
```

Use a `_FakeClock` (from `tests/test_persist.py`) when you need deterministic timestamps. Don't rely on `time.time()` directly — its epoch differs between runtimes (CPython is 1970-01-01, MicroPython is 2000-01-01; see the userguide "Epoch" section).

## If a test fails on the board but passes on CPython

1. **Confirm the deploy is current** — `./deploy_esp32.sh` does a clean recopy. Stale `.mpy` or old `.py` in subdirectories can mask fixes.
2. **Soft-reset the REPL** (Ctrl-D inside `mpremote repl`) to clear any cached Python state between runs.
3. **Reproduce the minimal failure.** Import just the failing module and call just the failing test function at the REPL — you get a full traceback instead of the framework's one-line summary.
4. **Check MicroPython build quirks.** Different ports may handle float precision, bytearray ops, or asyncio differently. Port-specific bugs tend to fall into the "common failures" categories above.

If none of that explains it, capture the full REPL output and open an issue with:

- Device + MicroPython build (`import sys; sys.implementation`)
- Full traceback from the failing test
- Whether the same test passes on CPython (`python run_tests.py`)

## Re-running after a code change

The mpmodbus source on the host is decoupled from what's on the board. After editing:

```sh
./deploy_esp32.sh   # clean recopy + opens REPL
>>> import run_tests
>>> run_tests.main()
```

Inside `mpremote repl`, **Ctrl-D** performs a soft reset — clears module cache without power-cycling. Use this between test runs to pick up a re-copied `.py` if you didn't restart the REPL.

## Next

To run the Collector against real hardware on-device, edit `config/topologies/topology_esp32.json` so the bus URL matches your wiring (UART id, GPIO pins, baud rate), then import the sample:

```python
>>> import main
>>> main.run()
```

See `docs/userguide.md` for the full Collector / topology / driver story.
