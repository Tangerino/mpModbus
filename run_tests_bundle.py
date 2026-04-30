"""Run the existing test suite against the bundle.

Aliases every dotted submodule path (mpmodbus.crc, mpmodbus.transport.base,
...) to the flat bundle module in sys.modules, so the existing tests resolve
unchanged. Use this to verify the bundle has parity with the layered package.

    python run_tests_bundle.py
    micropython run_tests_bundle.py

Tolerates both deploy modes: bundle as ``mpmodbus_bundle.py`` (KEEP_NAME=1)
or as ``mpmodbus.py`` (default deploy). On the host you'll typically have
``mpmodbus_bundle.py`` next to the layered package; on the board after
``COPY_TESTS=1 ./deploy_bundle.sh`` the bundle is at ``:mpmodbus.py``.
"""

import sys

# Pick whichever filename the bundle landed under. Drop any cached
# ``mpmodbus`` first so we don't accidentally bind the layered-package
# version on hosts where both are importable.
for key in [k for k in list(sys.modules) if k == "mpmodbus" or k.startswith("mpmodbus.")]:
    del sys.modules[key]

try:
    import mpmodbus_bundle
except ImportError:
    # Default deploy: bundle is on the board as ``mpmodbus.py``. Importing
    # ``mpmodbus`` here loads the bundle (since the layered package was
    # cleared above and isn't on the board).
    import mpmodbus as mpmodbus_bundle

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

# Re-clear ``mpmodbus`` (the import above may have re-cached it) and route
# every submodule path tests use to the bundle module.
for key in [k for k in list(sys.modules) if k == "mpmodbus" or k.startswith("mpmodbus.")]:
    del sys.modules[key]

sys.modules["mpmodbus"] = mpmodbus_bundle
for sub in _SUBMODULES:
    sys.modules["mpmodbus." + sub] = mpmodbus_bundle

import run_tests  # noqa: E402


def main():
    """Run the suite. Returns the exit code (0 == all passed)."""
    return run_tests.main()


if __name__ == "__main__":
    sys.exit(main())
