# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

While the version is `0.x` the public API may change between minor versions.
Breaking changes will be called out in this file.

## [Unreleased]

### Added

- `package.json` at the repo root, so the `mpmodbus/` package installs on a
  board with `mpremote mip install github:Tangerino/mpModbus`.
- **Single-file bundle workflow.** `python build_bundle.py` collapses the
  layered `mpmodbus/` package into one `mpmodbus_bundle.py` for constrained
  MicroPython targets — same public API, same 298 tests passing. Companion
  pieces: `deploy_bundle.sh` (uploads the bundle as `:mpmodbus.py` so existing
  `from mpmodbus import ...` works unchanged; mirrors `deploy_esp32.sh`'s
  defaults), `main_bundle.py` (runs `main.py`'s Collector demo against either
  deploy mode), `run_tests_bundle.py` (runs the full suite against the bundle
  via `sys.modules` aliasing). `COPY_TESTS=1 ./deploy_bundle.sh` plus
  `>>> import run_tests_bundle; run_tests_bundle.main()` runs the 298-test
  suite on the device — validated on ESP32. See `docs/bundle.md`.
- Collector now dispatches FC 1 (READ_COILS) and FC 2 (READ_DISCRETE_INPUTS) for
  frame reads. Bits are surfaced as `0` / `1` ints so existing `format: uint16`
  bit maps decode without a special path. Was the bug behind shipped Waveshare
  driver configs raising `NotImplementedError: frame function 2 not supported`
  mid-poll.
- Bus-level transport failures (factory exception, `transport.open()` failure,
  connection lost mid-poll) now transition every device on that bus to
  `CommState.OFFLINE`. Previously the per-device state-change channel went
  silent until the per-device circuit breaker eventually tripped, leaving
  dashboards subscribed only to `on_state_change` unable to tell that an
  unreachable bus had taken its devices down. The bus-level `on_error`
  signal still fires alongside (no behavioural regression for callers that
  already watched the `<bus>` channel).

### Changed

- `docs/driver_authoring.md` — frame function-code reference updated to cover
  FC 1 / 2 (was previously documented as "not yet handled by the Collector").

### Fixed

- Removed proprietary identifiers (`coiote`, `CPFL`, `raspi`) from two shipped
  driver `remark` fields. The field is documentation-only; no runtime change.

## [V0.1.0] - 2026-04-27

Initial public release.

### Added

- **Wire protocol** — encoders / decoders for every standard Modbus function
  code (read coils / discrete inputs / holding & input registers; write
  single & multiple coils & registers), CRC-16 (table-driven), exception
  responses.
- **Transports** — `TCPTransport` (MBAP over `asyncio.open_connection`,
  optional `ping` pre-check, `connect_timeout_ms` ceiling) and `RTUTransport`
  (CRC framing over any pyserial / `machine.UART` duck-type, with frame-
  length-based termination so long responses survive ESP32 IDF FIFO-flush
  gaps).
- **`ModbusClient`** — high-level async API returning Python values.
- **Driver model** — declarative JSON: typed `Format` codes
  (int16/uint16/int32/int32s/float/floats/double/string/bool/expression),
  `Map` with scaling, masking, enums, expressions, virtual (computed)
  registers, `Frame` grouping, optional driver-level `offset` for vendor
  manuals using 1-based register addressing.
- **Topology + Collector** — declarative bus / device tree, async polling
  per device, per-bus reconnect on `ModbusConnectionError`, per-device
  circuit breaker with cooldown sourced from `device.pause_after_error` or
  the Collector's `error_skip_seconds`. Per-poll early exit on first frame
  failure. Bounded shutdown via `asyncio.wait_for(stop(), 3.0)`.
- **Persist pipeline** — once-per-frame `on_persist(device, frame, entries,
  ts)` callback, batch-shaped (one round-trip to your storage backend per
  frame, not one per point). Policies: `never`, `always`, `on_change`,
  `Nm`/`Nh` periodic with wall-clock alignment, expression-driven persist.
  Min/max gate. Per-device deny list.
- **Aggregations** — `current` / `last` / `sum` / `count` / `min` / `max` /
  `avg` / `delta` / `ton` / `toff`.
- **Expression engine** — regex-free hand-rolled rewriter, accepts bare
  identifiers and the legacy `@` prefix, locked-down `__builtins__`.
- **High-level controller (`mpModbus`)** — one-stop async API:
  `await ctx.start() / stop() / restart()`, `ctx.stats()`,
  `await ctx.write_register / write_coil / write_registers / write_coils /
  write(...)`. Synchronous `ctx.run()` shim for trivial deployments.
- **URL-driven transport factory** — `modbus_tcp://host[:port]` and
  `modbus_rtu://...` with all per-bus settings (baud / parity / pins / DE)
  in the URL query string. Topology JSON is the single source of truth.
- **Sample program (`main.py`)** — single file that runs unchanged on
  CPython and MicroPython, picks the right topology by platform, brings
  Wi-Fi up on MicroPython.
- **Hermetic test suite (`run_tests.py`)** — 293 tests, runs on both
  runtimes, no pytest / unittest / third-party deps. Hand-rolled framework.
- **Deploy tooling (`deploy_esp32.sh`)** — slim staging that pushes only
  the drivers referenced by the topology JSONs (not the ~100-driver
  catalog), opt-in `secrets.py` upload, secrets-key linter that catches
  silent typos.
- **Dual-runtime** — works unchanged on CPython 3.11+ and MicroPython 1.21+.
- **Real-hardware validation** — ION-7650-V2 power meter over RTU on
  ESP32-WROVER (MicroPython 1.26).
- **Documentation** — README (overview), `docs/userguide.md` (full
  walkthrough easy → deep), `docs/driver_authoring.md`, `docs/deploy_on_device.md`,
  `docs/test_on_device.md`.
- **License** — MIT.

[Unreleased]: https://github.com/Tangerino/mpModbus/compare/v0.1.0...HEAD
[V0.1.0]: https://github.com/Tangerino/mpModbus/releases/tag/v0.1.0
