# Deploying mpmodbus to a MicroPython device

Step-by-step guide for getting the library onto an ESP32 (or other MicroPython board) and having it ready to run the test suite and the Collector.

## Prerequisites

- **A board with MicroPython 1.21+ flashed.** ESP32 is the reference target; Raspberry Pi Pico W and ESP8266 work with the same workflow (MicroPython 1.21+). If your board has older firmware, flash a current build first — see the [MicroPython downloads page](https://micropython.org/download/) for your chip.
- **`mpremote` on the host:**
  ```sh
  pip install mpremote
  ```
- **A serial cable that exposes the board's REPL.** The host should see a `/dev/cu.usbserial-*` (macOS), `/dev/ttyUSB*`/`/dev/ttyACM*` (Linux) or `COMn` (Windows) device when the board is plugged in.

## File layout on the board

After a successful deploy the board's filesystem looks like this:

```
/
├── main.py                  cross-platform sample -- Wi-Fi (MP only) +
│                            mpModbus controller against the topology JSON.
│                            MicroPython auto-runs ``main.py`` at boot, so a
│                            board with this file boots straight into the
│                            Collector.
├── run_tests.py             hermetic test suite driver
├── secrets.py               your Wi-Fi credentials (you create this, once)
├── mpmodbus/                the library package
│   ├── __init__.py
│   ├── aggregation.py
│   ├── client.py
│   ├── const.py
│   ├── crc.py
│   ├── driver.py
│   ├── exceptions.py
│   ├── expression.py
│   ├── loader.py
│   ├── pdu.py
│   ├── topology.py
│   ├── version.py
│   ├── _compat.py
│   └── transport/
│       ├── __init__.py
│       ├── base.py
│       ├── rtu.py
│       └── tcp.py
├── tests/                   the hermetic test suite (all 284 tests)
│   ├── __init__.py
│   ├── _framework.py
│   ├── _helpers.py
│   ├── test_aggregation.py
│   ├── test_client.py
│   ├── test_compat.py
│   ├── test_const.py
│   ├── test_crc.py
│   ├── test_driver.py
│   ├── test_exceptions.py
│   ├── test_expression.py
│   ├── test_loader.py
│   ├── test_pdu.py
│   ├── test_persist.py
│   ├── test_topology.py
│   ├── test_transport_rtu.py
│   ├── test_transport_tcp.py
│   └── test_version.py
└── config/                  OPTIONAL -- only needed for the Collector
    ├── drivers/*.json
    └── topologies/topology.json
```

## First-time deploy

From the repository root:

### 1. Set the serial port

Edit the `SERIAL` variable at the top of `deploy_esp32.sh`, or pass it as an environment variable per run:

```sh
SERIAL=/dev/cu.usbserial-1340 ./deploy_esp32.sh
```

If the port is missing or busy, the script lists the available devices and lets you pick one interactively.

### 2. Create `secrets.py` on the board

`secrets.py` holds Wi-Fi credentials and runtime knobs. The deploy script doesn't push it by default (auto-pushing credentials is a footgun). Two options:

```sh
# Option A: prepare secrets.py locally and push it on next deploy.
cp secrets_example.py secrets.py     # then edit
COPY_SECRETS=1 ./deploy_esp32.sh

# Option B: copy directly to the board, once.
mpremote connect /dev/cu.usbserial-1340 cp secrets.py :secrets.py
```

A minimal `secrets.py`:

```python
WIFI_SSID = "your-ssid"
WIFI_PASSWORD = "your-password"
SYNC_NTP = True                  # sync RTC from NTP after Wi-Fi comes up
```

That's the entire surface. The sample `main.py` picks the topology automatically based on platform — `config/topologies/topology_esp32.json` on MicroPython, `config/topologies/topology_mac.json` on CPython. Edit the `TOPOLOGY_*` constants at the top of `main.py` if you want to point at a different file.

> **Pin numbers do NOT live in `secrets.py`.** Pin assignment lives in the bus URL inside the topology JSON — that's the single source of truth for wiring. See [the URL reference in the user guide](./userguide.md#bus-url-reference).

The deploy script lints your `secrets.py` for misspelled keys before pushing — `QUITE = True` (typo) will produce a warning instead of being silently ignored at runtime.

### 3. Run the deploy script

```sh
./deploy_esp32.sh
```

What happens:

1. Preflight: `mpremote` is installed, you're in the repo root, the serial port is present and not busy.
2. Local `__pycache__` / `.DS_Store` cleanup so nothing garbage lands on the board.
3. **Slim staging of `config/`**: every `topologies/*.json` plus only the `drivers/<type>.json` files referenced by any topology. The catalog of ~100 driver JSONs in `config/drivers/` is never copied wholesale — staging lives at `./.deploy_stage/config/` and is wiped on exit.
4. **Secrets lint** (when `COPY_SECRETS=1`): `secrets.py` is parsed and any unknown top-level uppercase names are flagged with closest-match suggestions.
5. One `mpremote connect … + cp …` session uploads `mpmodbus/`, `tests/`, the staged `config/`, `run_tests.py`, `main.py`, and (when `COPY_SECRETS=1`) `secrets.py`.
6. `ls /` confirms the final filesystem state.
7. The script `exec`s into the REPL so you drop straight to the `>>>` prompt. Press **Ctrl-]** to exit.

### 4. Verify from the REPL

```python
>>> import main
>>> main.run()
```

You should see Wi-Fi connect, NTP sync (if enabled), then the Collector start against `config/topologies/topology_esp32.json` — `READ` / `PERSIST` / `STATE` lines as the buses come online. To run the test suite instead, `>>> import run_tests; run_tests.main()`.

To stop: **Ctrl-C**. The runner's bounded shutdown gives transports up to 3 s to close cleanly, then returns to the `>>>` prompt.

## Subsequent deploys (after code changes)

```sh
./deploy_esp32.sh
```

Same workflow. The script always does a clean copy of `mpmodbus/`, `tests/`, `run_tests.py`, `main.py`, plus the slim `config/` staging. Use environment-variable overrides per run:

| Variable | Default | Effect |
|---|---|---|
| `SERIAL` | the value at the top of the script | Override the serial-port path |
| `COPY_CONFIG` | `1` | `0` skips the `config/` staging entirely (test-only boots) |
| `COPY_SECRETS` | `0` | `1` pushes the local `secrets.py` (with the lint step) |

## Manual mpremote deploy (alternative)

If you can't or don't want to use the script:

```sh
SERIAL=/dev/cu.usbserial-1340
mpremote connect $SERIAL cp -r mpmodbus : + cp -r tests : + cp run_tests.py : + cp main.py :
mpremote connect $SERIAL ls /
mpremote connect $SERIAL repl
```

The `+` separator chains commands in one serial session (much faster than one `connect` per file).

## Autostarting on boot

MicroPython runs `main.py` automatically after `boot.py`. The deploy script already pushes the sample as `:main.py`, so every boot/reset: Wi-Fi → mpModbus controller → polling, no REPL interaction required. To disable autostart:

```sh
mpremote connect $SERIAL rm :main.py
```

To run the test suite separately (boot or REPL):

```sh
mpremote connect $SERIAL run run_tests.py
```

## Troubleshooting

### `ImportError: no module named 'run_tests'`

MicroPython's import search path is port-specific. If `import run_tests` fails after deploy:

- Confirm `run_tests.py` actually exists on the board: `mpremote connect $SERIAL ls /`
- Soft-reset the REPL (Ctrl-D inside `mpremote repl`) to clear any cached failed import.

### Board shows `/dev/cu.*` but `mpremote connect` times out

Another process has the port open. Common offenders: Thonny, Arduino IDE, `screen`, a previous `mpremote repl` that didn't exit cleanly. Close them or:

```sh
lsof /dev/cu.usbserial-1340   # shows PID of the holder on macOS/Linux
```

The `deploy_esp32.sh` preflight does this automatically and labels busy ports `[BUSY]` in the picker.

### Stale bytecode

MicroPython emits `.mpy` only if you run `mpy-cross` yourself. Normal deploys don't leave stale bytecode behind. If you do see weird behavior after an update:

```sh
# Wipe the module from the board and re-copy.
mpremote connect $SERIAL rm -r :mpmodbus
./deploy_esp32.sh
```

### Out-of-memory during import

The full library + tests uses non-trivial RAM. On memory-tight boards (ESP8266, some ESP32 builds without SPIRAM):

1. Use MicroPython with SPIRAM enabled if available (ESP32 with PSRAM modules).
2. Pre-compile selected modules with `mpy-cross` and deploy `.mpy` files instead of `.py` — smaller parse cost at import time.
3. Skip `tests/` on the deployed board once you've validated; only `mpmodbus/` is needed at runtime.

## What the deploy script does NOT copy by default

Deliberately left alone:

- **`secrets.py`** — contains Wi-Fi credentials. Pushed only with `COPY_SECRETS=1`.
- **`config/drivers/*.json` not referenced by any topology** — the catalog has ~100 vendor drivers; the slim staging picks only the ones any topology in `config/topologies/` actually needs.
- **`boot.py`** — if you've customized MicroPython's `boot.py` (NTP sync, GPIO init, etc.), the script won't touch it.
- **Firmware** — MicroPython itself lives in flash, not the user filesystem. Reflash with `esptool.py` or equivalent.

## Next

Once the deploy is verified, move on to `docs/test_on_device.md` to run the test suite and interpret the output.
