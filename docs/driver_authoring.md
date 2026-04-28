# Driver-authoring cookbook

How to take a vendor's Modbus manual and produce a driver JSON mpmodbus will run against. Worked through from first principles, using ION7650 as a running example.

## What a driver is

A JSON file under `<project>/drivers/<name>.json` with the shape:

```json
{
  "name": "ION7650",
  "offset": 1,
  "attributes": { "vendor": "...", "model": "..." },
  "frames": [
    {
      "name": "...",
      "function": 3,
      "start_register": 168,
      "register_count": 8,
      "maps": [ ... ]
    }
  ]
}
```

The loader picks this up if `<project>/drivers/ION7650.json` exists **and** its `"name"` field matches a topology's `device.type`. If the file name doesn't match, the loader falls back to a directory scan. Naming your file the same as the internal `name` is the fast path and avoids surprises when multiple files declare the same name.

## Six-step authoring procedure

### 1. Pick your addressing convention and set `offset`

Vendor manuals almost always list registers in their own numbering. You need to know:

* "register 40001" = wire address 0 (4xxxx table, 1-based) → `offset = 1`
* "register 168" (some manuals are 0-based holding registers) → `offset = 0`
* Schneider ION documents measurements at registers like `PM V1 = 168`; ION driver JSONs typically use `"offset": 1` → wire address 167

Inspect the manual, check one or two registers with `main.py --dump-hex`, decide `offset` once for the whole driver. The library applies it **only** to the wire start address; map addresses stay in declaration space.

### 2. Choose the function code per frame

- `3` READ_HOLDING_REGISTERS — the usual choice for measurements / config
- `4` READ_INPUT_REGISTERS — read-only sensor inputs
- `1` READ_COILS — single-bit outputs (e.g. relay state)
- `2` READ_DISCRETE_INPUTS — single-bit inputs (e.g. button / contact state)

For FC 1 / 2, `register_count` is the **bit count** and each bit is decoded into one map. Use `format: uint16` (or `format: bool`) on each map — bits arrive as `0` / `1` ints so the standard decoders work unchanged. See `config/drivers/WAVESHARE-RELAY.json` and `config/drivers/WAVESHARE-8I-8O.json` for shipped examples.

Different frames can use different function codes.

### 3. Group contiguous registers into frames

One frame = one Modbus request. Goal: cover everything you care about in as few frames as possible.

Rules of thumb:

- The ION manual groups measurements in contiguous blocks (e.g. 150–155 for currents, 168–182 for voltages). Match the block with one frame; set `start_register` and `register_count` to cover the whole block.
- Small gaps are OK — the intervening registers are read but just not decoded. Big gaps (> ~30 registers) warrant a separate frame.
- Modbus spec caps reads at 125 registers per request; the library enforces this in `pdu.read_holding_registers`.
- Some meters mix "measurement" and "config" registers in different ranges. One frame per concern keeps driver JSON readable.

Example from `ION-7650-V2.json`:

```json
"frames": [
  { "name": "Config",              "start_register": 4001, "register_count": 4,  ... },
  { "name": "TP-TC",               "start_register": 6001, "register_count": 8,  ... },
  { "name": "Energies",            "start_register": 230,  "register_count": 8,  ... },
  { "name": "Common measurements", "start_register": 150,  "register_count": 76, ... }
]
```

### 4. Pick a format per map

Match the wire encoding exactly. Mis-selecting format is the #2 reason values look wrong (after offset).

| Vendor says…                                  | `format`       | Words |
|-----------------------------------------------|----------------|-------|
| "16-bit unsigned"                             | `uint16`       | 1     |
| "16-bit signed"                               | `int16`        | 1     |
| "32-bit unsigned, big-endian word order"      | `uint32`       | 2     |
| "32-bit signed, little-endian word order"     | `int32s`       | 2     |
| "IEEE-754 single-precision, big-endian words" | `float32`      | 2     |
| "IEEE-754 single-precision, swapped words"    | `float32s`     | 2     |
| "IEEE-754 double"                             | `double`       | 4     |
| "ASCII string, N registers"                   | `string`       | N     |
| "C-string, null-terminated, N registers"      | `string_c`     | N     |
| "Kron proprietary (3210 / 2301 / 0123)"       | `kron_3210` / `kron_2301` / `kron_0123` | 2 |
| "raw register, I'll handle it"                | `native`       | 1 (returns `[value]`) |
| "0/1 flag"                                    | `bool`         | 1     |

If the vendor doesn't specify word order for a 32-bit value, **try both**. Read one register with `main.py --dump-hex`, compare the hex layout against the expected value. If "0x00002EDF" shows up with voltage 119.99 V, the raw register is 11999 → value is at the *second* word → format is word-swapped (`uint32s` or `float32s`).

### 5. Apply scale / precision / mask / enum

```json
{
  "register": 150, "name": "pm_i1",
  "format": "uint16",
  "scale": 0.1,
  "precision": 2,
  "unit_symbol": "A"
}
```

- **`scale`** — multiplicative factor. For "register 168 = voltage × 100", use `scale: 0.01`. Can be an expression: `"value * topo.get('tp', 1) * topo.get('tc', 1)"`.
- **`precision`** — rounds floats to N decimal places. Applied after `post_script`.
- **`mask`** — `"msb..lsb"` string extracts a bit field. `"5..2"` picks bits 5,4,3,2 and shifts them to bit 0.
- **`enum`** — comma-separated list. Value `3` with enum `"A,B,C,D,E"` → `"D (3)"`.
- **`post_script`** — arbitrary expression run on the decoded value; `value` is available. Use for custom per-point corrections.

### 6. Pick `persist` + `agg`

```json
{ "persist": "15m", "agg": "avg" }
```

| Goal                                                            | `persist`  | `agg`    |
|-----------------------------------------------------------------|------------|----------|
| Log the latest value every poll                                 | `always`   | `current`|
| Log every change in status                                      | `on_change`| `current`|
| 15-minute average for a power meter                             | `15m`      | `avg`    |
| 15-minute peak                                                  | `15m`      | `max`    |
| Hourly incremental energy (kWh delta)                           | `1h`       | `delta`  |
| Derived (referenced only by expressions, never stored)          | `never`    | `current`|
| Generator run-time tracker                                      | `1h`       | `ton`    |

`persist` can also be an expression: `"'15m' if pm_op_mode != 5120 else 'never'"` — useful for "only log when the device is running." Bare names are the preferred style; the older `@name` form (e.g. `@pm_op_mode`) is still accepted for back-compat but may be removed in a future release. See the [Expression engine](userguide.md#expression-engine) section of the user guide.

Use `minimum` / `maximum` on the map to suppress obviously bad readings from going downstream. For example, `{"minimum": 0.1, "maximum": 65}` on a frequency map keeps corrupted zeros out of the persisted history without hiding them from `on_reading`.

## Worked example — a fresh power meter

Imagine the manual says:

* Modbus TCP, 0-based register addressing → `"offset": 0`
* Register 0: U1 (phase-neutral voltage, int16, scale 0.1, units V)
* Register 1: I1 (current, int16, scale 0.001, units A)
* Register 2..3: P (active power, float32, word-swapped, units kW)
* Register 4..5: E (energy counter, uint32, big-endian, units kWh)

```json
{
  "name": "FreshMeter",
  "offset": 0,
  "attributes": { "vendor": "FreshCo", "model": "FM-1" },
  "frames": [
    {
      "name": "instant",
      "function": 3,
      "start_register": 0,
      "register_count": 6,
      "maps": [
        { "register": 0, "name": "v1", "format": "int16",
          "scale": 0.1, "precision": 2, "unit_symbol": "V",
          "persist": "on_change", "agg": "current" },
        { "register": 1, "name": "i1", "format": "int16",
          "scale": 0.001, "precision": 3, "unit_symbol": "A",
          "persist": "on_change", "agg": "current" },
        { "register": 2, "name": "p",  "format": "float32s",
          "precision": 3, "unit_symbol": "kW",
          "persist": "15m", "agg": "avg" },
        { "register": 4, "name": "e",  "format": "uint32",
          "unit_symbol": "kWh",
          "persist": "15m", "agg": "delta" }
      ]
    }
  ]
}
```

Test it against the real meter:

```sh
python main.py --driver path/to/FreshMeter.json --dump-hex --duration 30
# or
python scripts/functional_meter_test.py
```

If the power reads as `1.0469e-10`, the float word order is wrong → switch between `float32` and `float32s`. If the voltage reads as `11999`, the scale is wrong → divide by 100 (`scale: 0.01`).

## Debugging checklist

When a map is wrong, work in this order:

1. **Is `offset` right?** Read one known register (e.g. firmware revision at a known address), check that you get the documented value. If everything is shifted by one, fix `offset`.
2. **Is the format right?** Use `--dump-hex` to see the raw hex. Compare to the expected value bit-by-bit. Try both word orderings if the vendor didn't specify.
3. **Is `scale` right?** Your decoded value should be the vendor-documented "engineering unit." For ION7650 voltages, raw=11999 with scale 0.01 gives 119.99 V.
4. **Is `register_count` covering everything?** If a frame reports only some of its maps, the frame probably ends before the later registers.
5. **Is the point's `persist` actually firing?** Run with `--dump-hex` to see every read, then check what made it to the `PERSIST` line.

## Loading drivers

When you drop a driver JSON into `<project>/drivers/`, the Collector picks it up automatically if the topology references it by name. For drivers outside the project folder pass them explicitly:

```python
drivers, *_ = load_drivers_for_topology(
    "config/drivers", topology,
    extra_paths=["/shared/FreshMeter.json"],
)
```

Explicit `extra_paths` always load and override any auto-found driver of the same name.

## What the collector does with your driver

Per poll:

```
for frame in driver.frames:
    if frame.is_disabled(at_vars, topo):
        continue
    registers = transport.send_receive(...)     # wire read
    values = frame.decode(registers, at_vars, topo)
    on_reading(device, frame, values)
    for m in frame.maps:
        accumulator.add(values[m.name], ts)      # aggregation
        if persist_policy_fires:
            on_persist(device, frame, m, accumulator.current(), ts, reason)
            if policy in (ALWAYS, periodic):
                accumulator.reset()
```

Understanding this order explains everything else in the library.

## Gotchas

- **Case-insensitive identifier lookups** — `pm_v1`, `PM_V1`, `@pm_v1`, and `@PM_V1` all resolve to the same variable. The `@` prefix is a legacy form kept for back-compat; prefer bare names.
- **Scale is applied *before* mask** — in the pipeline order scale → mask → post_script → precision → enum.
- **`always + avg` degenerates to `always + current`** — the reset after every emit makes the window size exactly 1 sample.
- **`persist: "1m"` ≠ "one minute from startup"** — it's "aligned to wall-clock minute boundaries." First emit may be as little as a few seconds after startup if the collector starts near a boundary.
- **Virtual registers don't read the wire** — a map with a string `register` evaluates its expression against the variables dict and `topo`. The frame still issues the wire read for its real maps; the virtual one just rides along in the same frame's `on_reading` dict.
- **`Frame.disabled` expression is re-evaluated every poll** — a common trick like `"1 if kwh_index > 0 else 0"` on a backup frame makes it skip itself once a primary frame has populated the referenced value.
