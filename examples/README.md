# Examples

Small focused programs that show individual features of the library. Run each from the repo root.

| File                       | Shows                                                    |
|----------------------------|----------------------------------------------------------|
| `quickstart_tcp.py`        | One-shot TCP read with no topology or driver.            |
| `quickstart_rtu.py`        | Same, over serial (pyserial on CPython).                 |
| `collector_to_sqlite.py`   | Topology -> mpModbus -> bulk INSERT to SQLite, one ``executemany`` per frame. |
| `write_command.py`         | One-shot ``ctx.write_register(...)`` against a running controller. |

For the simplest cross-platform sample (CPython + MicroPython, picks the topology by platform, prints READ / PERSIST / STATE), see `main.py` at the repo root. For a diagnostic run against real hardware, see `scripts/functional_meter_test.py`.

See `docs/userguide.md` for the full feature walkthrough and `docs/driver_authoring.md` for building a driver from a vendor manual.
