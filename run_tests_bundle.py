"""Run the existing test suite against mpmodbus_bundle.py.

Aliases every dotted submodule path (mpmodbus.crc, mpmodbus.transport.base,
...) to the flat bundle module in sys.modules, so the existing tests resolve
unchanged. Use this to verify the bundle has parity with the layered package.

    python run_tests_bundle.py
    micropython run_tests_bundle.py
"""

import sys

import mpmodbus_bundle

_SUBMODULES = [
    "_compat",
    "version",
    "const",
    "exceptions",
    "crc",
    "expression",
    "pdu",
    "driver",
    "aggregation",
    "client",
    "topology",
    "loader",
    "app",
    "transport",
    "transport.base",
    "transport.rtu",
    "transport.tcp",
]

# Hide the layered package so tests cannot accidentally import from it.
for key in [k for k in list(sys.modules) if k == "mpmodbus" or k.startswith("mpmodbus.")]:
    del sys.modules[key]

sys.modules["mpmodbus"] = mpmodbus_bundle
for sub in _SUBMODULES:
    sys.modules["mpmodbus." + sub] = mpmodbus_bundle

import run_tests  # noqa: E402

if __name__ == "__main__":
    sys.exit(run_tests.main())
