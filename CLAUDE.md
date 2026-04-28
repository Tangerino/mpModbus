# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

This file is the project's deep architectural handbook. The framing is in second person because it's also what Claude Code reads when working on this repo, but the content is meant for any contributor — human or otherwise.

## What this project is

`mpmodbus` is a Modbus library with "super powers" — first-class support for **topologies**, **drivers**, and **dynamic behavior on data collections** (not just the bare Modbus wire protocol). 


## Hard constraints (non-negotiable)

- **Dual runtime: CPython and MicroPython.** Every module must import and run under both. `asyncio` is a **required** dependency — the consuming application is asyncio-based and this library must stay compatible (stick to the MicroPython-supported subset: `create_task`, `sleep`, `sleep_ms`, `Event`, `Lock`, `StreamReader`/`StreamWriter`, `gather` via polyfill if needed). Avoid CPython-only stdlib such as `typing` at runtime, `dataclasses`, `logging.config`, `concurrent.futures`, threading primitives, etc. — guard or shim them when unavoidable (e.g. `try/except ImportError`, `sys.implementation.name` checks). **Do not use `raise X from Y`** (PEP 3134 exception chaining): MicroPython parses the syntax but emits `Warning: exception chaining not supported` at runtime each time the line fires. If the cause is informative, fold it into the message via `format(exc)`; otherwise just re-raise the new exception unchained.
- **Do not modify any external prior-art project.** Any code referenced at `~/projetos/` outside this repo is read-only study material. Integration changes happen in those projects, not here.
- **Reusability first.** Public API must be importable and usable standalone; no hidden dependencies on external paths, config layout, or singletons.
- **Open-source ready.** No proprietary identifiers, customer names, internal project codenames, or secrets in code, tests, or fixtures.

## Repository state

```
mpmodbus/
  __init__.py        # public re-exports
  _compat.py         # CPython/MicroPython shim: ticks_ms, ticks_diff, sleep_ms
  const.py           # function/exception codes, frame constants, spec limits
  exceptions.py      # ModbusError hierarchy
  crc.py             # RTU CRC-16 (table-driven, pure Python)
  pdu.py             # PDU encoders + response decoders (pure functions)
  client.py          # ModbusClient — high-level async API
  transport/
    base.py          # abstract Transport
    rtu.py           # RTU over any serial-like duck (pyserial/UART)
    tcp.py           # MBAP over asyncio streams
  driver.py          # Format/Persist/Aggregation, Map, Frame, ModbusDriver, decode_registers
  topology.py        # Bus, Device, Topology, DriverRegistry, Collector
  app.py             # mpModbus controller + URL-driven transport factory
tests/               # in-house framework + tests for every layer (284 tests)
run_tests.py         # explicit test entry point
main.py              # Cross-platform sample (CPython + MicroPython); thin shim over mpModbus
deploy_esp32.sh      # mpremote-based deploy with slim config staging + secrets lint
secrets_example.py   # template for on-board secrets.py
```

## Reference material (read-only)

A prior-art Modbus implementation may be available on the developer's machine under a sibling project path (outside this repo). Typical files of interest, if present:

- protocol constants (function codes, exception codes, register-type enums)
- RTU CRC-16
- request/response encoders/decoders per function code
- serial RTU transport
- TCP client / server
- driver abstraction used by the topology layer
- example device-specific drivers
- topology JSON examples (real-world shapes to support)

When pulling ideas from prior art, **re-type and re-structure** rather than straight-copy: pre-existing code carries app-specific coupling that must not leak into this library.

## Architecture

Five layers, loosely coupled — each importable on its own. A constrained MicroPython device can use just `crc` + `pdu` + a transport + `client` without dragging in driver/topology code.

1. **Protocol / codec** (`const.py`, `exceptions.py`, `crc.py`, `pdu.py`) — pure functions, no I/O. Builds and parses PDUs. Easy to test exhaustively.
2. **Transport** (`transport/`) — frames the PDU for the wire (RTU CRC, TCP MBAP), does I/O, returns the PDU **body** (everything after the function-code byte, before any framing trailer). Surfaces errors as `ModbusExceptionResponse` / `ModbusTimeoutError` / `ModbusInvalidResponseError` / `ModbusCRCError`. RTU uses **frame-length-based termination** (parses the function code + byte-count to know exactly when the frame is complete) — robust against ESP32 IDF FIFO-flush gaps.
3. **Client** (`client.py`) — `ModbusClient` wraps any `Transport` and exposes the standard read/write operations as `async` methods returning Python values.
4. **Driver + Topology** (`driver.py`, `topology.py`) — the differentiator. `ModbusDriver` declares register maps (`Format`, `Map`, `Frame`) and decodes raw register words into typed values. `Topology` describes buses + devices; `Collector` runs the dynamic data-collection loop, polling each device on its own interval through the right transport.
5. **Controller** (`app.py`) — `mpModbus` is the one-stop high-level API: takes a topology JSON path, wires the transport factory + driver registry + Collector, exposes lifecycle methods (`start` / `stop` / `restart`), runtime stats (`stats()`), and write convenience methods (`write_register` / `write_coil` / `write_registers` / `write_coils` / `write`). The transport factory parses the bus URL — including TX/RX/DE pin numbers as query parameters on MicroPython — so the topology JSON is the single source of truth for connection details.

### Transport injection

Transports take their I/O dependency by parameter — no implicit hardware:
- `RTUTransport(serial, ...)` accepts any object with `read(n)` / `write(data)` / `any() | in_waiting` (pyserial *and* `machine.UART` both satisfy this).
- `TCPTransport(host, port)` uses `asyncio.open_connection`, supported on both runtimes.
- `Collector` takes a `transport_factory(bus_url) -> Transport`, so topology code never names a concrete transport.
- `mpModbus` provides a built-in URL-driven factory (`make_transport_factory()` in `app.py`) that handles TCP + RTU on both runtimes; supply a custom `transport_factory=` to override.

This layering is what makes the entire stack testable without hardware — see `tests/_helpers.py` for the fakes (`FakeSerial`, `FakeReader`/`FakeWriter`).

### Important behavioral notes
- **Body convention**: `Transport.send_receive()` returns the PDU body — the bytes between the function-code byte and the framing trailer. For *read* responses the first byte of that body is the byte count; the client slices `body[1:]` before decoding. For *write* echo responses the body is the 4-byte address+value/quantity echo.
- **Format codes** in `driver.Format` cover the common conventions (`int16`, `uint16`, `int32`, `int32s` swapped-word, `float`, `floats` swapped-word, `double`, `string`, `bool`, `expression`, etc.) and `parse_format` accepts common aliases so driver JSON written in several styles loads unchanged via `Topology.from_json()`.
- **Pin assignment lives in the bus URL only**, e.g. `modbus_rtu://1?baud=9600&tx=20&rx=35&de=4`. There is no `default_pins` constructor kwarg or `secrets.RTU_*_PIN` fallback — by design, so a topology fully describes its wiring without consulting any other file.
- **`on_persist` is always batched**. Signature is `on_persist(device, frame, entries, ts)` where `entries` is a list of `(map, value, emit_ts, reason)` tuples for every map that fired this cycle (one or more). Skipped entirely when the list would be empty. There is no per-map persist hook; consumers iterate the list themselves.
- **Breaker cooldown precedence**: `device.pause_after_error` from the topology JSON wins when set (including `0` to opt out of the pause), otherwise the Collector's `error_skip_seconds` is used. Setting `pause_after_error: 0` lets a bench test keep polling even after the breaker trips OFFLINE.
- **Per-poll early exit**: when one frame fails after all retries, the Collector skips the device's remaining frames for that cycle. The next `polling_interval` gives it a fresh shot. Stops an offline meter from racking up `n_frames × retries × timeout` of dead time.
- **Bounded shutdown**: `mpModbus.stop()` wraps `Collector.stop()` in `asyncio.wait_for(..., 3.0)` so a wedged transport can't freeze the caller.
- **Float32 precision on MicroPython**. ESP32 MicroPython uses single-precision floats by default. At modern Unix-style timestamps (~1.7e9 on Unix epoch, ~8e8 on the MP-2000 epoch) a float32 quantises to ~50-second buckets, which corrupts wall-clock-aligned boundary math. **Keep timestamp arithmetic in `int`** — `_next_wall_clock_boundary` returns `int`, the periodic `next_window_end_ts` is stored as `int`, and `_emit_persist` does int-only arithmetic from there. Don't reintroduce `float()` casts on timestamps.

## Commands

Python `>=3.11` project, managed via `pyproject.toml`. Two entry points:

```
python main.py               # the cross-platform sample (Wi-Fi on MP, Collector against the topology)
python run_tests.py          # the hermetic test suite
```

Both run unchanged under MicroPython 1.21+ once deployed via `deploy_esp32.sh`.

**Run the lint** (dev dependency, install with `pip install -e .[dev]`):

```
ruff check .                 # lint (all green is the bar before declaring work done)
ruff check --fix .           # auto-fix the trivial cases
ruff format .                # apply formatting
```

**Run tests**:

```
python run_tests.py          # CPython
micropython run_tests.py     # MicroPython (cwd must be the repo root)
```

There is **no pytest, no unittest, no third-party test deps**. We use a hand-rolled framework at `tests/_framework.py` that runs unchanged on both runtimes — see "Tests" below. Do not introduce pytest, mocks, fixtures-with-decorators, etc.

## Code quality

- **Ruff is the only lint.** `pyproject.toml` selects `E F W I B UP ARG`. The `ARG` ruleset catches "param declared but never read" — the trap that sits behind every Modbus callback signature. Run `ruff check .` before declaring work complete.
- **Per-file ignores** live in `[tool.ruff.lint.per-file-ignores]`:
  - `tests/*` — test fakes implement abstract Transport methods to satisfy the contract; not every method uses every param.
  - `mpmodbus/aggregation.py` — `Accumulator.add(self, value, ts)` is a uniform polymorphic API; `ton`/`toff` need `ts`, the others don't, but the signature can't drop the param.
- **Type annotations: built-in types only.** MicroPython 1.21+ parses annotations as syntax (stored in `__annotations__`, not enforced at runtime), so they're free at runtime. But `typing` doesn't exist on MP, so `Optional[X]`, `Callable[...]`, `Union[X, Y]`, `Self`, etc. would crash on import. Stick to:
  - `int`, `float`, `str`, `bool`, `bytes`, `bytearray`, `list`, `dict`, `tuple`, `set`, `None`
  - Local class names defined in the same module (`Frame`, `Device`, ...).
  - For optional/callable/polymorphic params, **leave the annotation off** rather than reach for `typing`.
- **Forward references**: `def stop(self) -> "mpModbus":` — quote the class name when annotating a method that returns its own class. Inside the class body the name isn't bound yet, so a bare `mpModbus` annotation `NameError`s at module-load on CPython. The string form defers resolution and works on both runtimes.
- **No `from __future__ import annotations`** — MicroPython doesn't recognise `__future__`. Forward refs use the string form (above), not the deferred-everything path.
- **`UP032` (f-strings) and `UP041` (asyncio.TimeoutError alias)** are intentionally ignored — both modernisations break MicroPython compatibility.

## Tests

- A test is any module-level function whose name begins with `test_`.
- `async def test_...` works — the runner detects coroutines (`type(obj).__name__ in ("coroutine", "generator")`) and dispatches via `asyncio.run`. Requires MicroPython 1.21+.
- Assertions live in `tests/_framework.py`: `assert_equal`, `assert_not_equal`, `assert_true`, `assert_false`, `assert_is`, `assert_is_none`, `assert_in`, `assert_raises` (function form **and** context-manager form). All raise the built-in `AssertionError`, so plain `assert ...` also works.
- **Test discovery is explicit, not filesystem-based.** Add new test modules to the `MODULES` list in `run_tests.py`. MicroPython's `os`/`importlib` don't give us reliable directory walking.
- When adding framework features, keep the MicroPython floor in mind: no `inspect`, no `typing` at runtime, no `pathlib`, no f-string `=` debug syntax, no `dataclasses`, no `unittest.mock`.
- **Cross-runtime fixture helpers**:
  - `tests/test_app.py` defines `_mkdtemp()` / `_rmtree()` because MicroPython lacks `tempfile` / `shutil`. CPython falls through to the stdlib; MP uses a CWD-local directory cleaned up by walking the tree with `os.listdir`/`os.remove`.
  - `tests/test_persist.py` defines `_flatten(events, fn)` — adapter that turns the batched `on_persist(device, frame, entries, ts)` callback into per-entry append calls so existing per-map tests stay readable.
- **Float-precision regression test**: `test_next_boundary_keeps_precision_at_modern_unix_timestamps` in `tests/test_persist.py` exercises a 2026-ish timestamp specifically to catch float32 quantisation bugs (see "Float32 precision on MicroPython" in behavioural notes).

## Modes (from global instructions)

This repo benefits from **Architect Mode** for anything touching the driver/topology layer or the CPython/MicroPython compatibility boundary — these have high regression risk and cross-cut multiple files. Small fixes to a single transport or codec function are fine in Rapid Coding Mode.
