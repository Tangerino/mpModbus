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

Pre-1.0 but production-tested. The full standard Modbus function set (FC 1/2/3/4 reads, FC 5/6/15/16 writes), TCP and RTU transports, the async client, declarative driver model, topology, Collector, and high-level `mpModbus` controller are all implemented and covered by 298 hermetic tests that run identically on CPython and MicroPython. CI exercises the full matrix on every push: CPython 3.11 / 3.12 / 3.13 plus a from-source MicroPython 1.22 unix-port build.

Hardware-validated on real ESP32: an ION-7650-V2 power meter over both RTU and TCP, and a Waveshare 8I-8O digital-I/O module over RTU. Eighteen example driver JSONs ship in [`config/drivers/`](config/drivers/) — ION, Schneider PM / IEM, Sungrow, Powerlogic, Waveshare — as starting points for related meters.

While the version is `0.x` the public API may still change between minor versions; breaking changes are called out in [`CHANGELOG.md`](CHANGELOG.md).

## Documentation

- **[`docs/userguide.md`](docs/userguide.md)** — full walkthrough: URLs, drivers, topologies, persist policies, aggregations, expressions, the lifecycle API. Start here.
- **[`docs/driver_authoring.md`](docs/driver_authoring.md)** — turning a vendor's Modbus register manual into a driver JSON.
- **[`docs/deploy_on_device.md`](docs/deploy_on_device.md)** — getting the library onto a MicroPython board with `deploy_esp32.sh`, `secrets.py` setup, troubleshooting.
- **[`docs/bundle.md`](docs/bundle.md)** — the single-file `mpmodbus_bundle.py` workflow: build, deploy with `deploy_bundle.sh`, the two filename modes, parity testing.
- **[`docs/test_on_device.md`](docs/test_on_device.md)** — running the test suite on-device, expected timing, common MicroPython-specific failure modes.

## Install

Not on PyPI yet. Clone the repo and install in editable mode:

```sh
git clone https://github.com/Tangerino/mpModbus.git
cd mpModbus
pip install -e .                                    # add ``[dev]`` for ruff + tooling
python -c "import mpmodbus; print(mpmodbus.version_string())"
```

On a MicroPython board, install the `mpmodbus/` package with
[`mip`](https://docs.micropython.org/en/latest/reference/packages.html):

```sh
mpremote mip install github:Tangerino/mpModbus
```

Requires CPython 3.11+ or MicroPython 1.21+. Zero runtime dependencies.

Two example topologies ship in [`config/topologies/`](config/topologies/) (`topology_mac.json` for a CPython laptop bench, `topology_esp32.json` for an ESP32) — copy one as the starting point for the `mpModbus("config/topologies/<name>.json")` call in the [Hello, Modbus](#hello-modbus) snippet.

**Single-file deploy** (alternative for constrained MicroPython targets): `python build_bundle.py` produces `mpmodbus_bundle.py` — the entire library collapsed into one importable file. Push it with `./deploy_bundle.sh`. Same public API, same 298 tests, one `mpremote cp` instead of staging a tree. See [`docs/bundle.md`](docs/bundle.md).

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

## Related projects

- [aiomqttc](https://github.com/Tangerino/aiomqttc) — async MQTT client that also runs on both CPython and MicroPython. Pairs cleanly with `on_persist` if you want to push collected data to an MQTT broker without bringing a second runtime model into the project.

## Acknowledgments

Developed with AI assistance (Claude Code) — used during implementation for refactoring, test scaffolding, documentation passes, and the CPython/MicroPython compatibility work. Architecture, public API design, code review, and the quality bar (lint, 298-test suite, CI matrix) are owned by the maintainer.

## License

MIT — see [`LICENSE`](LICENSE). Use it, fork it, ship it in commercial products, no royalties, no strings. The only ask: keep the copyright notice in derivative source.
