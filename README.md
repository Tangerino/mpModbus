<img src="assets/avatars/bus-topology.svg" alt="mpModbus logo" width="96" align="left">

# mpModbus

[![CI](https://github.com/Tangerino/mpModbus/actions/workflows/ci.yml/badge.svg)](https://github.com/Tangerino/mpModbus/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![MicroPython 1.21+](https://img.shields.io/badge/micropython-1.21+-blue.svg)](https://micropython.org/)

<br clear="left">

**A Modbus library that runs unchanged on CPython and MicroPython — and treats production data collection as a first-class concern.**

Most Modbus libraries hand you the wire protocol and call it done. `mpModbus` keeps the protocol clean, then layers on the things real deployments end up writing themselves: typed driver definitions, multi-device polling, circuit breakers, persist policies, aggregations, expressions, and a single high-level controller you can hand a topology JSON and walk away.

The same code runs on a server, a laptop dev box, and an ESP32 in the field.

## Why mpModbus

- **One codebase, two runtimes.** Pure-Python, zero runtime dependencies, validated on CPython 3.11+ and MicroPython 1.21+. No conditional branches in user code.
- **Declarative drivers.** Vendor register maps live in JSON — formats, scaling, masks, word-orderings, enums, virtual (computed) registers. Add a new meter without touching Python.
- **Production-grade Collector.** Per-bus reconnect, per-device circuit breaker, bounded shutdown, structured lifecycle events. Built for the long-running case, not the one-shot read.
- **Persist + aggregation pipeline.** Decide *what* to store, not just *how* to read. `on_change`, `15m` periodic with wall-clock alignment, PLC-style `ton`/`toff` run-time counters, expression-driven persist.
- **Async from the ground up.** `asyncio`-native — concurrent buses, no threads, no callback hell, works the same on both runtimes.
- **Honest about embedded constraints.** ESP32 IDF FIFO quirks, RS-485 DE/RE, `machine.UART` kwargs ladder — handled where the library can, documented clearly where it can't.

## Hello, Modbus

Hand the controller a topology JSON. That's the deployment.

```python
import asyncio
from mpmodbus import mpModbus

async def main():
    ctx = mpModbus("config/topologies/topology.json")
    await ctx.start()

    # Reads happen automatically per the topology's polling schedule.
    # Writes go through the same bus, queued between polls:
    await ctx.write_register("meter-1", 4001, 42)

    await asyncio.sleep(60)
    print(ctx.stats())              # live runtime counters
    await ctx.stop()

asyncio.run(main())
```

The bus URL inside the topology is the single source of truth for connection details — including GPIO pins for RS-485 on MicroPython:

```jsonc
"name": "modbus_tcp://192.168.1.10:502"
"name": "modbus_rtu://1?baud=9600&parity=N&stopbits=1&tx=20&rx=35&de=4"   // ESP32
"name": "modbus_rtu:///dev/ttyUSB0?baud=19200&parity=E"                    // CPython
```

## Status

Early but real. The wire protocol, transports, client, driver model, topology, collector, and high-level controller are implemented and covered by a hermetic test suite that runs unchanged on CPython and MicroPython. Validated against an ION-7650-V2 power meter over RTU on real ESP32 hardware.

## Documentation

- **[`docs/userguide.md`](docs/userguide.md)** — full walkthrough: URLs, drivers, topologies, persist policies, aggregations, expressions, the lifecycle API. Start here.
- **[`docs/driver_authoring.md`](docs/driver_authoring.md)** — turning a vendor's Modbus register manual into a driver JSON.
- **[`docs/deploy_on_device.md`](docs/deploy_on_device.md)** — getting the library onto a MicroPython board with `deploy_esp32.sh`, `secrets.py` setup, troubleshooting.
- **[`docs/test_on_device.md`](docs/test_on_device.md)** — running the test suite on-device, expected timing, common MicroPython-specific failure modes.

## Install

Clone the repo and add it to your `PYTHONPATH`:

```sh
git clone <repo-url>
cd mpModbus
python -c "import mpmodbus; print(mpmodbus.version_string())"
```

Requires CPython 3.11+ or MicroPython 1.21+. Zero runtime dependencies.

## Tests

```sh
python run_tests.py          # CPython
micropython run_tests.py     # MicroPython
```

Hand-rolled framework, no pytest, no third-party deps, runs identically on both runtimes. See `tests/_framework.py`.

## Lint

```sh
pip install -e .[dev]        # one-time, installs ruff
ruff check .                 # the lint bar
ruff check --fix .           # auto-fix the easy ones
```

Configured in `pyproject.toml`. The `ARG` ruleset is enabled — declared-but-unread function arguments are flagged. Type annotations stick to built-in types only (no `typing` imports, since that module doesn't exist on MicroPython).

## License

MIT — see [`LICENSE`](LICENSE). Use it, fork it, ship it in commercial products, no royalties, no strings. The only ask: keep the copyright notice in derivative source.
