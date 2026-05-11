# mpModbus user guide

End-to-end walkthrough of the library. Every example runs on CPython **and** MicroPython 1.21+.

## Contents

The guide is laid out **easy → deep**. The first three sections get you to a working Collector against a real device with the high-level API. Everything after is progressively deeper material you can dip into when the need arises. The two low-level building-block sections at the end (transports, raw frames) exist for the rare case `mpModbus` doesn't fit your shape — most users never need them.

1. [Concepts](#concepts)
2. [Installing and importing](#installing-and-importing)
3. [Quick start with `mpModbus`](#quick-start-with-mpmodbus)
4. [Driver model](#driver-model)
5. [Topology and the Collector](#topology-and-the-collector)
6. [Persist pipeline](#persist-pipeline)
7. [Aggregations](#aggregations)
8. [Expression engine](#expression-engine)
9. [Virtual (computed) registers](#virtual-computed-registers)
10. [Comm state](#comm-state)
11. [Write operations from the Collector](#write-operations-from-the-collector)
12. [Runtime metrics (profile mode)](#runtime-metrics-profile-mode)
13. [MicroPython notes](#micropython-notes)
14. [Low-level: talking to a device directly](#low-level-talking-to-a-device-directly)
15. [Raw frames](#raw-frames)
16. [Testing your own code](#testing-your-own-code)

---

## Concepts

Five layers, each usable on its own:

| Layer       | Modules                                                         | What it does                                                         |
|-------------|-----------------------------------------------------------------|----------------------------------------------------------------------|
| Protocol    | `const`, `exceptions`, `crc`, `pdu`                             | Pure functions: build/parse PDUs, compute CRC, name error codes.     |
| Transport   | `transport.RTUTransport`, `transport.TCPTransport`              | Frame the PDU, do I/O, return the response body.                     |
| Client      | `ModbusClient`                                                  | `read_holding_registers`, `write_single_coil`, …                     |
| Driver+Topo | `Map`, `Frame`, `ModbusDriver`, `Topology`, `Collector`         | Declarative register maps, expressions, polling + persist pipeline.  |
| Controller  | `mpModbus`                                                      | One-stop high-level API: takes a topology JSON, drives lifecycle.    |

Lower layers know nothing about higher ones. The whole stack is `asyncio`-based.

---

## Installing and importing

```sh
git clone <repo-url>
cd mpModbus
python -c "import mpmodbus; print(mpmodbus.version_string())"
# -> V0.1.0
```

Zero runtime dependencies. Requires Python `>=3.11` or MicroPython `1.21+`.

Commonly imported names:

```python
from mpmodbus import (
    ModbusClient,
    RTUTransport, TCPTransport,
    ModbusError, ModbusTimeoutError, ModbusConnectionError,
    ModbusExceptionResponse, ModbusCRCError,
    Format, Map, Frame, ModbusDriver,
    Topology, Bus, Device, DriverRegistry, Collector,
    CommState, comm_state_name,
    load_drivers_for_topology, load_topology_file,
)
```

### Single-file bundle (recommended for MicroPython)

For deploying to a constrained MicroPython board, the easiest path is the **single-file bundle** — the entire `mpmodbus/` package collapsed into one importable `.py` file:

```sh
python build_bundle.py            # writes mpmodbus_bundle.py to the repo root
./deploy_bundle.sh                # rebuilds + pushes to the board as :mpmodbus.py
```

After deploy, `import mpmodbus` on the board resolves to the bundle — your existing `from mpmodbus import ...` code works unchanged. No package tree to stage, no `__init__.py`, no submodule layout to keep in sync. The bundle is built from the layered package and verified against the same 298-test suite. It also makes OTA updates trivial (one file, atomic write, hash-checkable).

The layered package (`mpmodbus/`) is still the canonical source on CPython, for library development, and when you want `import mpmodbus.crc`-style submodule paths.

See [`docs/bundle.md`](bundle.md) for the full story — build internals, deploy environment variables, parity verification, and the two filename modes.

---

## Quick start with `mpModbus`

The `mpModbus` controller is the one entry point you need for the common case. Hand it a topology JSON, call `start()`, and you have a running Collector against every device in the file. Reads, writes, lifecycle, stats — all on one object.

### Three lines

The simplest possible deployment — load the topology, run forever, Ctrl-C to stop:

```python
from mpmodbus import mpModbus

mpModbus("config/topologies/topology.json").run()
```

### A bit more control

```python
import asyncio
from mpmodbus import mpModbus

async def main():
    ctx = mpModbus("config/topologies/topology.json")
    await ctx.start()                              # opens buses, starts polling

    await asyncio.sleep(60)                        # let it gather data

    print(ctx.stats())                             # live runtime counters
    await ctx.write_register("meter-1", 4001, 42)  # queued, runs between polls
    await ctx.restart()                            # reread topology + drivers
    await ctx.stop()

asyncio.run(main())
```

That's the whole API surface for ~80% of use cases.

### Sample-program verbosity (`main.py`)

The `main.py` sample at the repo root reads six `SHOW_*` flags from `secrets.py` so you can tune what the bundled console printers emit without editing the sample. Every flag defaults to `True` (verbose) except `SHOW_RAW_REGISTERS` (verbose debug aid; off by default):

| Flag | Gates |
|---|---|
| `SHOW_READINGS` | per-frame `READ` block with decoded values |
| `SHOW_PERSIST` | per-frame `PERSIST` table of filtered entries |
| `SHOW_EVENTS` | `STATE` lines on `UNKNOWN` / `ONLINE` / `OFFLINE` transitions |
| `SHOW_ERRORS` | `ERR` lines for bus + per-device failures |
| `SHOW_STATS` | buses / devices / frames summary printed on Ctrl-C |
| `SHOW_RAW_REGISTERS` | pre-decode hex dump of every frame read (off by default) |

Setting a flag to `False` silences only the print — the underlying library pipeline keeps running, so accumulators / persist policies / state tracking all stay live and resume normally when you flip the flag back on. The startup banner echoes the active set so you can see at a glance what's enabled (`show: events errors stats`). The deploy script lints `secrets.py` against the canonical name list and warns on typos before pushing to the board. See `secrets_example.py` for the template.

These flags are sample-specific. In your own program, just don't wire the callback you don't want, or gate inside it.

### What's in a topology

A topology JSON describes the buses you have and the devices on each one. The bus URL is the single source of truth for connection details, including GPIO pin assignments for RTU on MicroPython:

```jsonc
[
  {
    "name": "modbus_tcp://192.168.1.10:502",
    "enabled": true,
    "pause_after_error": 10.0,
    "devices": [
      {
        "node": 1, "name": "meter-1", "type": "ION-7650-V2",
        "polling_interval": 5.0, "timeout": 3.0, "retries": 2,
        "vars": {"tp": 100, "tc": 5}
      }
    ]
  }
]
```

`type` is the name of a driver JSON in `config/drivers/<type>.json`. Drivers describe the register map of a device family — see the [driver model](#driver-model) and [`docs/driver_authoring.md`](driver_authoring.md). The `vars` dict is per-device context available to expressions inside the driver (e.g. `tp` × `tc` scale factors).

### Bus URL reference

Every transport detail lives in the URL. No separate config files for "default pins" or "transport factory" — a topology fully describes its wiring.

```
modbus_tcp://host[:port][?response_timeout_ms=5000]

modbus_rtu://<uart_id>?baud=9600&bits=8&parity=N&stopbits=1&tx=20&rx=35&de=4   # MicroPython
modbus_rtu:///dev/ttyUSB0?baud=19200&parity=E                                   # CPython
modbus_rtu://COM3?baud=9600                                                     # Windows
```

| Query key | Default | Notes |
|---|---|---|
| `baud` | 9600 | |
| `bits` | 8 | |
| `parity` | `N` | `N` / `E` / `O` |
| `stopbits` | 1 | |
| `tx` / `rx` | UART peripheral default | MicroPython only; usually required |
| `de` | _none_ | MicroPython only. Manual RS-485 direction-control GPIO; omit for auto-DE transceivers |
| `response_timeout_ms` | 3000 (TCP) / 1000 (RTU) | |

### `mpModbus` API at a glance

| Method | Use |
|---|---|
| `mpModbus(topology_path, **kwargs)` | Build controller, load topology + drivers |
| `await ctx.start()` | Open buses and start polling. Idempotent |
| `await ctx.stop(timeout_s=3.0)` | Bounded clean shutdown |
| `await ctx.restart()` | Stop, reload topology + drivers from disk, start |
| `ctx.stats()` | Snapshot of `Collector.metrics()` |
| `ctx.load_summary()` | `(loaded, failed, unresolved)` from the most recent driver load |
| `ctx.collector` | Underlying `Collector` for advanced uses |
| `ctx.run(duration_s=0)` | Sync shim — blocks in `asyncio.run` until Ctrl-C or duration |
| `await ctx.write_register(device, register, value)` | FC 6 — single holding register |
| `await ctx.write_coil(device, register, value)` | FC 5 — single coil |
| `await ctx.write_registers(device, register, values)` | FC 16 — multiple holding registers |
| `await ctx.write_coils(device, register, values)` | FC 15 — multiple coils |
| `await ctx.write(device, function_code, register, value)` | Generic write |

`device` accepts a name string (looked up in the topology) or a `Device` object directly.

Constructor options (all optional):

| Argument | Default | Effect |
|---|---|---|
| `drivers_dir` | sibling `drivers/` of the topology | Where `<type>.json` driver files live |
| `extra_drivers` | `()` | Extra driver-JSON paths outside `drivers_dir` |
| `on_reading` / `on_persist` / `on_error` / `on_state_change` / `on_event` / `on_raw_registers` | `None` | Forwarded to `Collector`. `on_persist` fires **once per frame** with all the maps that survived the persist filter — see [Persist pipeline](#persist-pipeline) |
| `verbose` | `0` | `1` enables lifecycle EVENT lines |
| `error_threshold` | `5` | Consecutive failures before the breaker trips. `0` disables |
| `error_skip_seconds` | `60.0` | Breaker cooldown when the device's topology entry doesn't override it |
| `transport_factory` | URL-driven default | Replace the built-in factory if you need custom transport setup |

That's enough to be productive. The rest of the guide drills into the pieces — drivers, the topology + collector internals, persist policies, aggregations, expressions — in increasing depth. The two low-level sections at the very end (transports, raw frames) are only there for the rare cases the controller doesn't fit.

---

## Driver model

A **driver** is a declarative description of what a device exposes: one or more **frames** (contiguous register blocks readable in one Modbus request), each containing **maps** (typed register entries).

### `driver.offset` — critical

Drivers declare registers in *their own address space* (usually 1-based from the vendor manual). Modbus on the wire is 0-based. The driver's top-level `offset` field bridges the gap:

```
wire_start = frame.start_register - driver.offset
```

This is applied **only** to the wire read address; decode indices stay in declaration space. Ignoring `offset` is the #1 reason voltages and currents come out as billions. Most Schneider ION driver JSONs, for example, use `"offset": 1`.

### Formats

```python
from mpmodbus import Format, decode_registers

decode_registers(Format.UINT16,  [0x1234])              # 0x1234
decode_registers(Format.INT16,   [0xFFFF])              # -1
decode_registers(Format.UINT32,  [0x1234, 0x5678])      # 0x12345678
decode_registers(Format.UINT32S, [0x5678, 0x1234])      # word-swapped
decode_registers(Format.FLOAT,   [0x3F80, 0x0000])      # 1.0
decode_registers(Format.FLOATS,  [0x0000, 0x3F80])      # swapped float
decode_registers(Format.DOUBLE,  [w0, w1, w2, w3])      # IEEE-754 64-bit
decode_registers(Format.STRING,  [0x4142, 0x4344])      # "ABCD"
decode_registers(Format.STRING_C,[0x4142, 0x4300])      # "ABC" (C-string)
decode_registers(Format.BOOL,    [1])                   # True
decode_registers(Format.NATIVE,  [0x1234])              # [0x1234]  (1-element list)
decode_registers(Format.KRON_0123, [...])               # Kron: same as FLOAT
decode_registers(Format.KRON_2301, [...])               # Kron: same as FLOATS
decode_registers(Format.KRON_3210, [...])               # Kron: byte+word swapped
```

### Maps

| Option         | Effect                                                                                  |
|----------------|-----------------------------------------------------------------------------------------|
| `format`       | `"uint16"`, `"int32s"`, `"float32s"`, … or a `Format.*` constant.                        |
| `scale`        | Multiplicative factor **or** an expression string that can reference other points (`pm_v1`, `@pm_v1` — both forms work) and `topo.get(...)`. See [Expression engine](#expression-engine). |
| `mask`         | `"msb..lsb"` — extract a bit field, shift down to bit 0.                                |
| `precision`    | Float values get `round(value, precision)`.                                             |
| `post_script`  | Expression run over the decoded value; the current value is available as `value`.       |
| `enum`         | Comma-separated list. Numeric values become `"<name> (<index>)"`.                       |
| `minimum`/`maximum` | Out-of-range values are **suppressed from persist** (filtered — not clamped). |
| `unit_symbol`  | Free-form; surfaced to callbacks.                                                       |
| `persist`      | `"never"` / `"always"` / `"on_change"` / `"Nm"` / `"Nh"` / expression.                  |
| `agg`          | `"current"` / `"avg"` / `"max"` / `"min"` / `"sum"` / `"count"` / `"delta"` / `"last"` / `"ton"` / `"toff"`. |

### Pipeline order

Applied in this order:

```
decode -> scale -> mask -> post_script -> precision -> enum
```

### Loading from JSON

```python
import json
from mpmodbus import ModbusDriver

driver = ModbusDriver.from_dict(json.load(open("ION7650.json")))
```

---

## Topology and the Collector

**Topology** = tree of buses, each with its devices. **Collector** = async task that opens each bus, polls each enabled device at its `polling_interval`, decodes, emits callbacks. The [Quick start](#quick-start-with-mpmodbus) covered the basic shape; this section is the full reference.

### Topology JSON shape

```json
[
  {
    "name": "modbus_tcp://192.168.1.10:502",
    "enabled": true,
    "pause_after_error": 10.0,
    "devices": [
      {
        "node": 1, "name": "meter-1", "type": "ION7650",
        "enabled": true, "polling_interval": 1.0,
        "timeout": 3.0, "retries": 3, "pause_after_error": 1.0,
        "vars": {"tp": 1, "tc": 20},
        "deny": []
      }
    ]
  }
]
```

| Bus field | Effect |
|---|---|
| `name` | The bus URL — see the [URL reference](#bus-url-reference) in Quick start |
| `enabled` | `false` keeps the bus in the topology but doesn't open it |
| `pause_after_error` | Reconnect backoff after a `ModbusConnectionError` |
| `devices` | List of devices on this bus |

> Unknown bus / device fields in the JSON are silently ignored — old topology files keep loading without raising. Reach for this guarantee sparingly: typos go unnoticed.

| Device field | Effect |
|---|---|
| `node` | Modbus slave address |
| `name` | Identifier used in callbacks and `ctx.device(name)` lookups |
| `type` | Driver name — looked up in `<drivers_dir>/<type>.json` |
| `enabled` | `false` skips the device in the poll loop |
| `polling_interval` | Seconds between full poll cycles |
| `timeout` | Per-attempt response timeout (seconds) |
| `retries` | Additional attempts on top of the first; `retries=2` → 3 attempts max before the breaker counter ticks once |
| `pause_after_error` | Inter-retry pause **and** breaker cooldown when set; see [Reconnect + circuit breaker](#reconnect--circuit-breaker) |
| `vars` | Per-device dict surfaced as `topo` in expressions (CT/PT ratios, etc.) |
| `deny` | List of point names to suppress from `on_persist` |

### Hand-rolled Collector (advanced)

If you need finer control than `mpModbus` exposes — custom transport factory, multiple Collectors, etc. — the building blocks are still public:

```python
import asyncio
from mpmodbus import (
    Collector, TCPTransport,
    load_drivers_for_topology, load_topology_file,
)

topo = load_topology_file("config/topologies/topology.json")
drivers, loaded, failed, unresolved = load_drivers_for_topology(
    "config/drivers", topo, extra_paths=[],
)

def transport_factory(url):
    # ... your dispatch ...
    scheme, _, rest = url.partition("://")
    host, _, port = rest.partition(":")
    return TCPTransport(host, port=int(port or "502"))

collector = Collector(
    topology=topo,
    transport_factory=transport_factory,
    driver_registry=drivers,
    on_reading=lambda d, f, v: print(d.name, f.name, v),
)

async def main():
    await collector.start()
    await asyncio.sleep(60)
    await collector.stop()

asyncio.run(main())
```

`mpmodbus.app.make_transport_factory()` returns the same URL-driven factory `mpModbus` uses internally — handy if you want it without committing to the high-level controller.

### Callbacks

| Callback | Fires when | Arguments |
|---|---|---|
| `on_reading` | After each successful frame decode | `(device, frame, values_dict)` |
| `on_persist` | Once per frame with every keeper from this cycle | `(device, frame, entries, ts)` where `entries = [(map, value, ts, reason), ...]`. Skipped when `entries` would be empty. |
| `on_error` | Bus-level or device-level fault | `(device, frame, exc)` — either may be `None` |
| `on_state_change` | `CommState` transition | `(device, old_state, new_state)` |
| `on_event` | Lifecycle milestone (`verbose >= level`) | `(level, message_str)` |
| `on_raw_registers` | Before decode, raw 16-bit wire data | `(device, frame, list[int])` |

`on_event` is gated by `verbose`. With `verbose=1` you get one line per: Collector start/stop, bus open/close/backoff, breaker trip, device recovery. Useful for chasing why a board went silent.

### Reconnect + circuit breaker

Two safety nets:

1. **Bus reconnect.** Any `ModbusConnectionError` (peer hung up, socket reset) closes the transport, sleeps `bus.pause_after_error` seconds, asks the factory for a *fresh* transport, and reopens. Bus-level faults are reported via `on_error(None, None, exc)`. The same path catches errors raised by the factory itself, so a typo in a single bus URL doesn't kill the entire Collector task.

   > The `transport_factory` must return a **new** Transport each call. Don't cache.

2. **Per-device circuit breaker.** After `error_threshold` (default 5) consecutive **failed poll cycles** — i.e. all `device.retries + 1` attempts of a frame failed; the breaker counts cycles, not individual wire attempts — the device is parked in `CommState.OFFLINE` for a cooldown period. A single subsequent success resets the breaker and transitions back to `ONLINE`. `ModbusConnectionError` bypasses the breaker (triggers a reconnect instead).

   **Cooldown precedence:**

   | Source | Effect |
   |---|---|
   | `device.pause_after_error` in topology JSON | Wins outright when set, including `0` for "trip but keep polling" |
   | `error_skip_seconds` constructor arg | Default fallback (60 s) |

   ```python
   mpModbus(
       "config/topologies/topology.json",
       error_threshold=5,           # 0 disables the breaker entirely
       error_skip_seconds=60.0,     # fallback when topology doesn't set it
   )
   ```

3. **Per-poll early exit.** When a frame's read attempts all fail (timeout / CRC / exception), the Collector skips the device's *remaining* frames for that cycle. The next `polling_interval` gives it a fresh shot. Stops an offline meter from racking up `n_frames × retries × timeout` of dead time per cycle.

4. **Inter-retry pause.** Within a single frame read, `device.pause_after_error` is also the gap **between retry attempts** (only applied between attempts, never after the last one — so it doesn't pad the error report).

---

## Persist pipeline

The persist pipeline is the **storage-grade feed** — filtered per each map's `persist` policy. It's what you plumb into SQLite / InfluxDB / MQTT.

> For the MQTT case specifically, [aiomqttc](https://github.com/Tangerino/aiomqttc) is async and runs on both CPython and MicroPython, so it slots into an `on_persist` callback without dragging a second runtime model into the project.

```
on_persist(device, frame, entries, ts)
```

Fires **once per frame**, after every map has been evaluated. `entries` is a list of `(map, value, emit_ts, reason)` tuples for every map that fired this cycle — one entry, ten, twenty-three, doesn't matter, it's always the same shape. Cycles where nothing fires skip the call entirely (you never see an empty list).

A frame with 23 measurements that all fire on the same poll triggers `on_persist` **once** with 23 entries, not 23 separate calls. That's the difference between 23 round-trips to your timeseries DB and 1 — usually a 10-50× throughput win.

```python
async def write_batch(device, frame, entries, ts):
    rows = [(device.name, m.name, v, emit_ts, reason)
            for (m, v, emit_ts, reason) in entries]
    # One bulk insert per frame, not per map.
    await db.executemany(
        "INSERT INTO readings(device, point, value, ts, reason) VALUES (?,?,?,?,?)",
        rows,
    )

ctx = mpModbus("config/topologies/topology.json", on_persist=write_batch)
```

If you really want per-point handling (live display, individual MQTT topics), iterate the list yourself in the callback — there's no per-map variant of the API. Single shape, single decision.

| Persist policy | Meaning | `reason` |
|---|---|---|
| `never` / `0` | Never emit. | — |
| `always` | Emit every poll. Accumulator is reset after each emit. | `"always"` |
| `on_change` | First reading emits as `"first"`; subsequent emit only when the value differs. No reset. | `"first"` / `"changed"` |
| `Nm` / `Nh` | Emit at wall-clock-aligned boundaries (14:00, 14:15, …). Accumulator reset after emit. | `"periodic:Nm"` |
| expression | Evaluate expression; result is re-parsed as one of the above. | depends |

### Policies in detail

#### `never` (or `0`)

The map is decoded on every poll (so `on_reading` sees the value and expressions can reference it as `@name`), but **nothing is emitted to storage**. Use this for derived/intermediate points that only exist to feed other expressions (e.g. a scale factor read from the device that's multiplied into another map's value via `post_script`).

#### `always`

Emit once per successful poll. The accumulator is reset immediately after each emit, so an `always + avg` window is exactly one sample — see the [combinations matrix](#combining-persist-and-agg) for the full interaction table.

Use for low-volume / low-cardinality points where you want every poll captured as-is: setpoints, state flags, firmware revision, anything small and slow-changing. **Don't pair with aggregations like `avg`, `sum`, or `delta`** — their reset semantics make those combinations degrade to `current`.

#### `on_change`

- **First read** after startup emits once with `reason="first"` — gives downstream a baseline value.
- **Subsequent reads** emit only when the value differs from the last persisted value, with `reason="changed"`.
- Comparison is *after* scale / mask / post_script / precision / enum. So if `precision: 2` rounds a noisy float to 2 decimals, tiny fluctuations don't fire `changed`.
- **No reset** on emit. Aggregations keep running across change events — a lifetime `avg`, `max`, etc. See the matrix below.

Best for state-like points: boolean flags, operating mode enums, firmware version, communication status. Cheap on storage (emits rarely) and captures every real transition.

#### `Nm` / `Nh` (periodic, wall-clock aligned)

`15m`, `1m`, `1h`, `6h`, etc. The collector snaps to wall-clock boundaries — every device on the bus emits against the same `:00 / :15 / :30 / :45` instant even if their actual reads land 2-3 seconds apart. This is the **jitter correction** that keeps time-series alignment clean across a fleet of devices on a slow RTU bus.

Behavior:
- Accumulator is fed on every read.
- When a read lands at or past the next wall-clock boundary, the accumulator is flushed into `on_persist` with the **boundary timestamp** (not the actual read time).
- Accumulator is reset; next boundary starts fresh.
- If the collector was offline and missed several boundaries (outage), only the **latest passed boundary** is emitted — no firehose-on-reconnect.

Primary use case: energy meters, power aggregates, temperature history — anything you're logging on a regular schedule to a time-series database.

#### Expression

Any string `persist` value that doesn't match one of the fixed names (`never` / `always` / `on_change`) or period syntax (`15m` / `1h`) is compiled as an expression and re-evaluated on **every poll** to decide the effective policy dynamically:

```json
{"persist": "'15m' if pm_op_mode != 5120 else 'never'"}
```

The expression result is re-parsed as a regular policy string. Use for "only log when the device is in a useful operating mode" style logic.

### Jitter correction (periodic policies)

Periodic emits use the **snapped boundary timestamp**, not the actual read time. Scanning many devices on a slow RTU bus takes time; without correction, each device would report slightly drifting timestamps and cross-device alignment would be lost. The collector snaps to exact `N * period_s` boundaries so every device reports `14:15:00` — not `14:15:02.417` / `14:15:04.089` / …

### `min` / `max` filter

Out-of-range values are **suppressed** from `on_persist` (filtered out, not clamped). They're still emitted via `on_reading` so nothing is hidden, they just don't reach storage. The check uses the **aggregated** value (what would be emitted), not the raw latest read — so an `avg` whose running mean falls outside bounds is suppressed the same way a raw out-of-range read would be.

### `device.deny`

List of point names to suppress even when their policy would fire:

```json
{"node": 1, "type": "X", "deny": ["pm_hz", "PM I1 Polarity"]}
```

Useful when a driver you can't (or don't want to) edit declares points you have no interest in persisting, without having to fork the driver.

A common case is a solar inverter driver that covers every supported PV string (say, 8 inputs) being deployed on a site where only 2 or 3 strings are physically wired. The unwired channels read zeros or noise; listing them in `deny` keeps them out of storage without forking the driver, and per-installation tweaks stay in the topology JSON where they belong.

---

## Aggregations

Every successful read feeds the map's accumulator. `on_persist` emits `accumulator.current()` and, for policies that reset (`always` and periodic), calls `accumulator.reset()` afterwards.

| `agg` value | What `current()` returns | Reset behavior |
|---|---|---|
| `current` / `last` / default | latest value | no-op (keeps latest) |
| `sum` | running sum of numeric values in the current window | zeros on reset |
| `count` | number of `add()` calls in the current window | zeros on reset |
| `max` / `min` | running extremum in the current window | re-scans from next add |
| `avg` | `sum / count` of numeric values in the current window | zeros on reset |
| `delta` | `last - initial` (first value of window) | `initial := last` on reset (continuous across windows) |
| `ton` | cumulative seconds the value was truthy in the current window | zeros on reset |
| `toff` | cumulative seconds the value was falsy in the current window | zeros on reset |

### Per-aggregation detail

#### `current` / `last` (default)

The accumulator just remembers the latest value. `reset()` is a no-op — it deliberately preserves the last value so `on_change` comparisons still work after an emit. Use for points that don't have a natural aggregation story: snapshots, status flags, version strings, enum-translated states.

#### `sum`

Cumulates numeric values within the window. Non-numeric reads (strings, None) don't contribute. On periodic persist, emits the total and starts the next window from zero. Use for additive quantities that make physical sense to sum over a window — pulse counters, packet counts, error counts since last report.

> Note: for a device register that's *already* a monotonically increasing counter (e.g. a kWh total), use `delta` instead — summing a counter would produce meaningless numbers.

#### `count`

Number of times `add()` was called in the window. Increments on every read regardless of value type. Useful as a sanity check ("was this point actually read N times in the last 15 minutes?") — mostly operational, not measurement.

#### `max` / `min`

Running peak within the window. Non-numeric reads are ignored. `max` on a voltage gives the highest recorded over the period (useful for peak-detection alarms); `min` on a current gives the lowest. On reset, the next read sets the new extreme.

#### `avg`

Arithmetic mean of numeric values in the window: `sum / count`. On periodic persist, this is the classic "average power over 15 minutes." If no numeric reads have landed yet, falls back to the raw last value.

#### `delta`

Emits `last_seen - initial_seen` — the net change over the window. On reset, the accumulator copies the last value into `initial`, so the next window's delta is `(new_last - previous_last)` with **no gap at the reset boundary**.

Use for monotonically-increasing counters where you want per-window consumption: `"kwh_index"` as `delta + 15m` gives kWh consumed in each 15-minute slot. The absolute counter value doesn't survive the windowing; only the increments do.

### `ton` / `toff` — elapsed-time counters (PLC-style)

These two are the least obvious and deserve dedicated treatment. They're commonly used in PLC and SCADA-world monitoring — run-hour meters, downtime counters, alarm-active-time totals.

#### What they are (and aren't)

In a PLC, **TON** (Timer On Delay) and **TOF** (Timer Off Delay) are ladder-logic function blocks with a *preset time*: the output asserts only after the input has been true/false for that preset duration. **This library's `ton` / `toff` are not those**. They are pure **elapsed-time accumulators** — they count the total real-world seconds during which the polled value has been truthy (`ton`) or falsy (`toff`) since the last reset. There is no preset and no output state: the accumulator just reports "how many seconds" on demand.

If you've used Rockwell, Siemens S7, or Codesys PLCs: think of this more like an **ETM** (Elapsed Time Meter) or **run-hour counter**, not the `TON`/`TOF` blocks you wire into logic.

#### How the math works

On every `add(value, ts)`:

- If `value` is **truthy**:
  - If the internal timer is unset (first truthy read, or a falsy-to-truthy transition), prime it with `ts`.
  - Otherwise, add `(ts - last_truthy_ts)` to the `ton` counter.
  - Save `ts` as the new `last_truthy_ts`.
- If `value` is **falsy**:
  - Unset the timer. (The next truthy read re-primes without charging the gap.)

`toff` is the mirror image with the truthy/falsy roles swapped.

Key consequence: **the interval spanning a transition is not charged to either counter**. If at t=10s the value was truthy and at t=15s it reads falsy, those 5 seconds in between are not added to `ton` (we don't know where in the interval the transition happened) and not added to `toff` either (the last read before 15s was truthy). For short poll intervals this bias is negligible; for long poll intervals it can under-count real run-time by up to one interval per transition.

#### Poll interval = accuracy ceiling

`ton` / `toff` can only be as precise as your polling rate. At `polling_interval=1.0` seconds you get ~1-second resolution; at `polling_interval=0.1` you get ~100-millisecond resolution. Pulses shorter than the poll interval may be missed entirely (if the value goes true and then false between two polls, neither the rising nor falling edge is observed). Size `polling_interval` to the shortest real event you want to capture.

#### What counts as "truthy"?

The standard Python definition: non-zero numbers, non-empty strings, `True`, non-empty collections. For a digital input read as `bool` or `uint16`, zero is falsy and anything else is truthy — so for a Modbus coil or flag register, this does what you'd expect.

If your driver's `format` produces a string via `enum` translation (e.g. `"Running (1)"`), Python treats that string as truthy regardless of the underlying value. For TON/TOFF on enum-backed points, use the raw numeric format (skip the `enum` field) so the aggregation sees the integer and can judge truthiness correctly.

#### Recommended policies

| Goal                                        | `agg`  | `persist` | What a persisted sample means |
|---------------------------------------------|--------|-----------|-------------------------------|
| Hourly run-time of a pump                   | `ton`  | `1h`      | Seconds the pump was running during that hour (0 – 3600) |
| Daily total downtime                        | `toff` | `1h` × 24 logged as hourly, or `1h` with downstream summing | Seconds the machine was stopped per hour |
| Running lifetime run-hours (never reset)    | `ton`  | `on_change` | Total cumulative seconds since collector start, emitted whenever it grows |
| Per-15-min alarm-active time                | `ton`  | `15m`     | Seconds the alarm was active in that quarter-hour |

Combinations that are **degenerate** (don't produce what you'd expect):

- `ton` + `always` — resets every poll, so each emit is near-zero. Useless.
- `ton` + `never` — the accumulator runs but the value is never stored. Only useful if another expression references it (rare).

#### Example — pump run-hour counter

```json
{
  "register": 4100,
  "name": "pump_running",
  "format": "uint16",
  "agg": "ton",
  "persist": "1h",
  "unit_symbol": "s"
}
```

Every poll, the pump's on/off state is read. The accumulator adds elapsed seconds whenever the pump is running. At every wall-clock hour boundary, `on_persist` fires with "seconds running during that hour" as an integer 0–3600, and the counter resets for the next hour.

To get **cumulative lifetime run-hours** instead, change `persist` to `on_change` (or the device's own run-hour register if it exposes one):

```json
{
  "register": 4100,
  "name": "pump_running",
  "format": "uint16",
  "agg": "ton",
  "persist": "on_change"
}
```

Now every poll where the pump is running, the counter grows; `on_change` fires every time the count changes (effectively every poll while running). `reset` never happens because `on_change` doesn't reset. You get a monotonically increasing lifetime total — but remember this counter **only counts runtime observed since the collector started**; a collector restart resets it to zero.

#### Example — downtime tracking

```json
{
  "register": 4101,
  "name": "machine_running",
  "format": "uint16",
  "agg": "toff",
  "persist": "15m",
  "unit_symbol": "s"
}
```

Per 15-minute window, you get "seconds the machine was stopped." Sum across a shift and you have an OEE-grade downtime metric. The `persist="15m"` makes the boundaries align with standard reporting intervals.

### Combining `persist` and `agg`

Different policy × aggregation combinations behave differently because of the reset semantics. Rule of thumb: aggregations that need a window (`sum`, `avg`, `max`, `min`, `count`, `delta`, `ton`, `toff`) only make sense with a persist policy that **defines** a window — i.e. periodic (`Nm`/`Nh`) or `on_change`.

| persist ↓ / agg → | `current`           | `sum`/`avg`/`max`/`min`/`count`          | `delta`                                 | `ton` / `toff`                                 |
|-------------------|---------------------|------------------------------------------|-----------------------------------------|------------------------------------------------|
| `never`           | no emit             | no emit                                  | no emit                                 | no emit                                        |
| `always`          | every poll, latest  | degenerates to `current` (reset each poll) | always `0` (reset each poll)          | always ≈ `0` (reset each poll, poor use)       |
| `on_change`       | every time value changes, latest | **running lifetime** aggregate (no reset), emit when it ticks | running lifetime net change since start | **running lifetime** counter, emit when it ticks |
| `Nm` / `Nh`       | latest at each boundary | aggregate **within** each window (reset at boundary) | per-window net change, continuous across boundaries | per-window truthy/falsy seconds (reset at boundary) |

Primary recommendations:

- For **instantaneous state** (modes, flags, setpoints): `agg=current` + `persist=on_change` or `always`.
- For **energy / power windows** (kW avg, kWh delta): `agg=avg/sum/delta` + `persist=15m` or `1h`.
- For **peak / trough detection**: `agg=max`/`min` + `persist=15m` or longer.
- For **runtime meters / downtime / alarm time**: `agg=ton`/`toff` + `persist=1h` (periodic) for per-window seconds, or `on_change` for lifetime totals.

---

## Expression engine

Driver JSON uses Python-flavored conditional expressions. They're pre-compiled once at driver load and evaluated with a locked-down globals dict.

### Referencing point values: bare names (preferred) and the legacy `@` prefix

Two equivalent forms resolve to the same variable lookup:

```text
pm_op_mode           # bare name   -- preferred style
@pm_op_mode          # @-prefixed  -- legacy style, kept for back-compat
```

Both forms lowercase at compile time, so `PM_OP_Mode`, `pm_op_mode`, `@PM_OP_Mode`, and `@pm_op_mode` all resolve from the same key in the variables dict. Missing names return `None` rather than raising `NameError` — the expression typically fails silently downstream (`None * 2` → `TypeError` → caught, value unchanged). This is defensive evaluation: a bad expression in one map never aborts the rest of the frame.

> **`@` is obsolete.** It's still supported so legacy driver JSON keeps working, but **new expressions should use bare names**. The `@` form may be removed in a future release. All examples in this guide use bare names going forward.

### Reserved names (not treated as variable lookups)

The following identifiers are kept as themselves, never rewritten to a variable lookup:

- Python constants / keywords: `True`, `False`, `None`, `and`, `or`, `not`, `in`, `is`, `if`, `else`, `elif`, `for`, `while`, `lambda`
- Whitelisted helpers: `abs`, `round`, `min`, `max`, `int`, `float`, `str`, `bool`, `len`, `sum`
- Context locals (supplied at eval time, see table below): `value`, `topo`

Names after a `.` (e.g. `topo.get`, `"abc".upper`) are never rewritten — attribute access works normally. String literals are left untouched: `'never'` stays the literal string `"never"`, even though `never` alone would be a variable lookup.

### Available context locals

```text
value                the current value being transformed (scale / post_script only)
topo.get("tp", 1)    per-device variable dict with default
```

### Where expressions are used

| Field | Context available | Fires |
|---|---|---|
| `scale`       | `value`, variables, `topo` | Each decode |
| `post_script` | `value`, variables, `topo` | Each decode |
| `persist`     | variables, `topo`          | Each poll |
| `register`    | variables, `topo`          | Each decode (virtual maps only) |
| `disabled` (frame) | variables, `topo`     | Each poll |

### Examples

```json
{"scale":       "value * topo.get('tp', 1) * topo.get('tc', 1)"}
{"post_script": "value + 1"}
{"persist":     "'15m' if pm_op_mode != 5120 else 'never'"}
{"disabled":    "1 if kwh_index > 0 else 0"}
```

Equivalent legacy forms (still supported, not recommended for new drivers):

```json
{"persist":  "'15m' if @pm_op_mode != 5120 else 'never'"}
{"disabled": "1 if @kwh_index > 0 else 0"}
```

### Ordering

Within a single frame, maps are processed in declaration order. A map's expression can reference the values of maps **earlier in the same frame** (or in any frame processed before it on the current poll). References to later maps resolve to `None` — the expression typically fails silently and the value is kept unchanged.

```json
{
  "frames": [{
    "name": "f", "function": 3, "start_register": 0, "register_count": 2,
    "maps": [
      {"register": 0, "name": "factor", "format": "uint16"},
      {"register": 1, "name": "scaled", "format": "uint16",
       "scale": "value * factor"}
    ]
  }]
}
```

### Safety

`__builtins__` is replaced with an empty dict so `__import__`, `open`, `exec`, arbitrary attribute access, etc. are unreachable. A small whitelist (`abs`, `round`, `min`, `max`, `int`, `float`, `str`, `bool`, `len`, `sum`) is available. Driver JSON is trusted input; treat this as defense-in-depth, not a sandbox for hostile sources.

### Hand-calling the engine

```python
from mpmodbus.expression import compile_expression, eval_expression

code = compile_expression("value * topo.get('tp', 1)")
eval_expression(code, variables={"pm_hz": 49.9},
                extras={"value": 220, "topo": {"tp": 100}})
# -> 22000
```

---

## Virtual (computed) registers

Maps whose `register` is a string expression don't read from the wire — their value is the result of evaluating the expression. Pipeline (scale / post_script / precision / enum) applies as normal.

```json
{
  "register": "topo.get('ke', 1)",
  "format": "native",
  "scale": 10,
  "post_script": "value + 1",
  "persist": "always",
  "name": "derived_ke"
}
```

With `topo.ke = 44`, output = 44 × 10 + 1 = 441.

Non-int, non-expression strings (e.g. `"foo"`) are silently skipped.

---

## Comm state

Every device is tracked in one of three `CommState` values:

* `CommState.UNKNOWN` — initial, before any poll completes
* `CommState.ONLINE`  — last poll succeeded
* `CommState.OFFLINE` — either the per-device circuit breaker tripped *or* the device's bus failed to open / lost its connection (the bus is down, so every device on it is unreachable)

Transitions fire `on_state_change(device, old, new)`:

```python
from mpmodbus import comm_state_name

def on_state_change(device, old, new):
    print("{}: {} -> {}".format(device.name, comm_state_name(old), comm_state_name(new)))
```

A device can go `UNKNOWN -> ONLINE`, `UNKNOWN -> OFFLINE` (bus never opened), `ONLINE -> OFFLINE` (breaker trip *or* connection lost), `OFFLINE -> ONLINE` (on recovery). No callback fires for self-transitions, so a bus that keeps failing to reopen produces exactly one `OFFLINE` event per device, not one per attempt.

---

## Write operations from the Collector

Writes are queued and drained by the Collector between poll rounds on the matching bus. They share the transport with reads, so no locking or concurrent-access concerns.

### Via `mpModbus` (high-level)

The recommended path. Identify the target device by name (string) or by `Device` object — both work:

```python
ctx = mpModbus("config/topologies/topology.json")
await ctx.start()

# Single holding register (FC 6)
ok = await ctx.write_register("meter-1", 4001, 42)

# Single coil (FC 5)
ok = await ctx.write_coil("meter-1", 100, True)

# Multiple holding registers (FC 16)
ok = await ctx.write_registers("meter-1", 4001, [1, 2, 3])

# Multiple coils (FC 15)
ok = await ctx.write_coils("meter-1", 100, [True, False, True])

# Generic form when you want the FC explicit
ok = await ctx.write("meter-1", function_code=6, register=4001, value=42)
```

Each method returns a coroutine; `await` it to get `True` / `False` (per the underlying `ModbusClient` op) or raise the bus / device exception. Pass `timeout_ms=N` to override the device's default for that one write.

`ctx.device(name)` is the lookup helper — `KeyError` if no device by that name exists in the loaded topology.

### Via the raw Collector (advanced)

If you wired your own `Collector` instead of using `mpModbus`, the API is `submit_write(device, function_code, register, value, timeout_ms=None)`:

```python
device = topo.buses[0].devices[0]
ok = await collector.submit_write(device, function_code=6,
                                  register=0x10, value=0x1234)
```

Supported function codes for both APIs: `5`, `6`, `15`, `16`.

On `stop()`, any queued-but-not-yet-executed writes fail their awaiter with `ModbusConnectionError("collector stopped")`.

---

## Runtime metrics (profile mode)

`Collector.metrics()` returns a live counter dict. Check it periodically or print on shutdown:

```python
import json, asyncio
async def show():
    while True:
        await asyncio.sleep(30)
        print(json.dumps(collector.metrics(), indent=2))
```

Structure:

```json
{
  "buses": {
    "tcp://meter:502": { "opens": 5, "open_failures": 0, "reconnects": 2 }
  },
  "devices": {
    "meter-1": {
      "polls": 1204, "successes": 1200, "errors": 4,
      "last_duration_ms": 38, "state_transitions": 3
    }
  },
  "frames": {
    "meter-1.Common measurements": {
      "reads": 1200, "read_errors": 0, "decode_errors": 0,
      "last_read_ms": 35, "total_read_ms": 42013
    }
  },
  "writes": { "submitted": 12, "ok": 11, "failed": 1 }
}
```

The dict is the live source of truth — copy it if you need a stable snapshot.

---

## MicroPython notes

For step-by-step operational guides see:

- **[`bundle.md`](bundle.md)** — the single-file `mpmodbus_bundle.py` artifact: one `mpremote cp` to deploy, OTA-friendly, parity-verified against the layered package. **The recommended starting point** for MicroPython deploys.
- **[`deploy_on_device.md`](deploy_on_device.md)** — getting the layered package onto a board via `deploy_esp32.sh` or manual `mpremote`, `secrets.py` setup, troubleshooting.
- **[`test_on_device.md`](test_on_device.md)** — running the 284-test suite on-device, expected timing, reading the output, common MicroPython-specific failure modes and their fixes.



### Subset used by the library

* `asyncio` (required — every I/O call is `async def`)
* `struct.pack`/`unpack` with standard format chars
* Built-in collections only — no `dataclasses`, no `typing` at runtime, no `enum`, no `inspect`, no `pathlib`, no `f-strings` in library code
* `time.ticks_ms` / `time.ticks_diff` on MicroPython, polyfilled via `time.monotonic` on CPython
* `compile()` / `eval()` / `re` for the expression engine

### Epoch: MicroPython is 2000-01-01, CPython is 1970-01-01

**On CPython** `time.time()` returns seconds since the Unix epoch (1970-01-01 UTC). **On MicroPython** (ESP32 / RP2 / STM32 / …) `time.time()` returns seconds since **2000-01-01 UTC** — an offset of exactly 946 684 800 s.

Implications:

- **Wall-clock alignment still works.** The boundary-snap math is modulo-based; the MP-epoch offset divides cleanly into any sensible `period_s`, so `:00 / :15 / :30 / :45` still snap correctly.
- **`time.localtime(ts)` still prints the right `HH:MM:SS`**, because each runtime's `localtime` interprets its input per its own epoch.
- **Cross-runtime interop is where it bites**: a raw `ts` stored from ESP32 and read by a CPython tool looks 30 years off.

The library provides `mpmodbus.unix_time` — a clock helper that normalizes to Unix epoch on both runtimes:

```python
from mpmodbus import Collector, unix_time

collector = Collector(
    ...,
    clock=unix_time,   # on_persist ts is Unix-epoch seconds, portable
)
```

The *default* clock is still `time.time` (runtime-native) so the built-in `time.localtime(ts)` display pattern works unchanged. Pass `clock=unix_time` when you need portable timestamps (SQLite, MQTT, InfluxDB…). If you do, remember that `time.localtime(unix_ts)` on MicroPython will misinterpret Unix-epoch input — convert for display with `time.localtime(int(ts) - 946_684_800)` on MP, or use a cross-runtime datetime library.

### ESP32 gotcha: `socket.connect` blocks

On ESP32/MicroPython, `socket.connect()` to a dead host can block for many seconds. `TCPTransport` accepts a `ping=` callable to fail fast:

```python
from uping import ping as uping

async def do_ping(host, timeout_ms):
    return await uping(host=host, timeout=timeout_ms, count=1)

transport = TCPTransport(host, port=502, ping=do_ping, ping_timeout_ms=1500)
```

The ping runs **before** `asyncio.open_connection` and raises `ModbusConnectionError` on failure. On CPython leave `ping=None` — asyncio's own connect timeout is reliable.

### RTU TX-frame cache

Enabled by default (`cache_tx_frames=True`). Caches `(slave, pdu) -> framed_with_crc` so polling loops skip CRC recomputation. Disable via constructor kwarg if memory is tighter than CPU on your target.

TCP has no equivalent cache because the MBAP header carries a per-request transaction id and rebuilding it is already cheap — see the TCP section above for the full explanation.

### Lazy driver loader

`load_drivers_for_topology` opens exactly one file per needed driver when filenames match, falling back to a single directory scan otherwise. See [the loader section in `__init__.py`](#installing-and-importing) for the API.

### What *can* run

* All 13 layers (protocol / transport / client / driver / topology / expressions / aggregation / persist / metrics / write-queue / reconnect / circuit-breaker / state machine) work under MicroPython 1.21+.
* The full hermetic test suite (`python run_tests.py`) is written to the MicroPython subset and has never failed on CPython; running under MicroPython once against your deployment board is recommended.

---

## Low-level: talking to a device directly

> **You can skip this section if you're using `mpModbus`.** It's here for the cases where the controller doesn't fit — one-shot scripts, custom transport setup, building a Modbus server.

### TCP

```python
import asyncio
from mpmodbus import ModbusClient, TCPTransport

async def main():
    transport = TCPTransport("192.168.1.10", port=502, response_timeout_ms=3000)
    await transport.open()
    try:
        client = ModbusClient(transport, slave_addr=1)
        regs = await client.read_holding_registers(100, 10)
        print(regs)
    finally:
        await transport.close()

asyncio.run(main())
```

Optional `ping=...` for ESP32 (see [MicroPython notes](#micropython-notes)).

### RTU

`RTUTransport(serial)` accepts anything that duck-types a serial port:

* `read(n) -> bytes`
* `write(data) -> int`
* `any() -> int` *or* `in_waiting` (int property)

Both **pyserial** (CPython) and **`machine.UART`** (MicroPython) satisfy it.

```python
# CPython + pyserial
import serial
from mpmodbus import RTUTransport, ModbusClient

port = serial.Serial("/dev/ttyUSB0", baudrate=9600, bytesize=8,
                     parity="N", stopbits=1, timeout=0)
transport = RTUTransport(port, response_timeout_ms=1000)
client = ModbusClient(transport, slave_addr=1)
```

```python
# MicroPython
from machine import UART
from mpmodbus import RTUTransport, ModbusClient

# rxbuf + timeout_char are critical on ESP32 -- a long Modbus response
# (>= ~120 bytes) gets stuck in the hardware FIFO without them.
uart = UART(1, baudrate=9600, bits=8, parity=None, stop=1,
            tx=20, rx=35, rxbuf=256, timeout_char=10)
transport = RTUTransport(uart, response_timeout_ms=1000)
client = ModbusClient(transport, slave_addr=1)
```

`RTUTransport` reads each response with **frame-length-based termination**: as soon as enough bytes have arrived to know the protocol-prescribed total length (function code + byte count for read responses; fixed 8 for write echoes; fixed 5 for exception responses), it returns. The inter-byte timeout is only the fallback for malformed responses. This means long responses with intra-frame FIFO-flush gaps (typical ESP32 IDF behaviour with stock `rxfifo_full_thresh`) decode correctly without setup-specific tuning.

RTU caches pre-built TX frames by `(slave_addr, pdu)` so repeated polls skip CRC recomputation. Pass `cache_tx_frames=False` to `RTUTransport` to disable.

> **TCP has no equivalent cache — by design.** RTU framing is `slave + pdu + CRC-16`, where the CRC is a pure-Python loop (expensive) and the output is *identical* for the same `(slave, pdu)` — ideal for caching. TCP framing is `MBAP + pdu`, and the MBAP header carries a **transaction id that increments on every send** (used to match responses to requests). Every TCP frame is therefore different even for repeated polls, so there's nothing to cache.

### Reads and writes

```python
# Reads
coils = await client.read_coils(0, 16)                        # -> list[bool]
inputs = await client.read_discrete_inputs(0, 16)             # -> list[bool]
hregs = await client.read_holding_registers(0, 10)            # -> list[int]
hregs_s = await client.read_holding_registers(0, 10, signed=True)
iregs = await client.read_input_registers(0, 10)

# Writes -- return True on the slave's echo back.
await client.write_single_coil(5, True)
await client.write_single_register(5, 42)
await client.write_multiple_coils(0, [True, False, True])
await client.write_multiple_registers(0, [1, 2, 3])
```

Common kwargs on every method: `slave_addr` (override), `timeout_ms` (override), `signed` (register reads/writes).

### Error hierarchy

```
ModbusError
├── ModbusTimeoutError              no/incomplete response within deadline
├── ModbusInvalidResponseError      malformed response (wrong id, fc, length…)
│   └── ModbusCRCError              RTU CRC mismatch
├── ModbusConnectionError           socket/port closed or broken
└── ModbusExceptionResponse         slave returned a Modbus exception
```

`ModbusConnectionError` is the only one that signals the transport itself is dead — the Collector watches for it specifically and reopens the bus.

---

## Raw frames

Pure synchronous helpers when you drive your own transport or build a server response:

```python
from mpmodbus import pdu, crc16

p = pdu.read_holding_registers(100, 10)            # -> bytes
rtu_frame = bytes((1,)) + p + crc16(bytes((1,)) + p)

body = b"\x14\x00\x0a..."                           # byte_count + data
values = pdu.parse_registers_response(body[1:])

# Server-side
pdu.encode_read_registers_response(0x03, [10, 20, 30])
pdu.encode_exception_response(0x03, 0x02)           # FC|0x80, exc_code
```

---

## Testing your own code

The library's own tests use a hand-rolled framework at `tests/_framework.py` — no pytest, no unittest. You can use the same helpers in your code or use any framework you prefer.

Useful fakes from `tests/_helpers.py`:

* `FakeSerial` — duck-types a serial port. `feed_response(data)` queues bytes for the next `write()`; `seed_input(data)` places bytes "already in the buffer".
* `FakeReader` / `FakeWriter` — duck-type `asyncio.open_connection` streams. Attach manually: `t._reader = ...; t._writer = ...`.
* `make_rtu_response(slave, fc, body)` / `make_rtu_exception(slave, fc, exc)` — well-formed RTU frames with correct CRC.
* `make_mbap_response(tid, unit_id, pdu)` — well-formed MBAP frame.

### Testing the Collector

Inject a `_FakeClock` for deterministic timestamps:

```python
class FakeClock:
    def __init__(self, t=0.0): self.t = float(t)
    def __call__(self): return self.t
    def advance(self, s): self.t += s

collector = Collector(..., clock=FakeClock(1000.0))
```

Combined with a stub transport this makes every persist-pipeline behavior fully deterministic — wall-clock alignment, jitter correction, window boundaries, change detection.

### Running the suite

```sh
python run_tests.py           # CPython
micropython run_tests.py      # MicroPython (cwd must be the repo root)
ruff check                    # style/lint
```

A **functional test against real hardware** lives at `scripts/functional_meter_test.py` — connects to the topology, reads every frame once, prints raw hex + decoded values, sanity-checks against physical ranges. Exit code 0 iff everything passes.
