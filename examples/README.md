# Examples

Small focused programs that show individual features of the library. Run each from the repo root.

| File                       | Shows                                                    |
|----------------------------|----------------------------------------------------------|
| `quickstart_tcp.py`        | One-shot TCP read with no topology or driver.            |
| `quickstart_rtu.py`        | Same, over serial (pyserial on CPython).                 |
| `collector_to_sqlite.py`   | Full collector -> SQLite pipeline using your topology.   |
| `write_command.py`         | Submit a ``write_single_register`` through the collector.|

For an end-to-end runner with CLI flags for everything (hex dump, quiet mode, multiple drivers), use `main.py` at the repo root. For a diagnostic against real hardware, use `scripts/functional_meter_test.py`.

See `docs/userguide.md` for the full feature walkthrough and `docs/driver_authoring.md` for building a driver from a vendor manual.
