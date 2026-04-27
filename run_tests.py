"""Test runner for CPython and MicroPython.

Add new test modules to the ``MODULES`` list below. We list them explicitly
instead of scanning the filesystem because MicroPython's ``os``/``importlib``
surface is too limited for reliable discovery.

Run:
    python run_tests.py          # CPython
    micropython run_tests.py     # MicroPython (cwd must be the repo root)
"""

import sys

from tests import (
    _framework,
    test_aggregation,
    test_app,
    test_client,
    test_compat,
    test_const,
    test_crc,
    test_driver,
    test_exceptions,
    test_expression,
    test_loader,
    test_pdu,
    test_persist,
    test_topology,
    test_transport_rtu,
    test_transport_tcp,
    test_version,
)

MODULES = [
    test_version,
    test_compat,
    test_const,
    test_exceptions,
    test_crc,
    test_pdu,
    test_client,
    test_transport_rtu,
    test_transport_tcp,
    test_driver,
    test_topology,
    test_loader,
    test_expression,
    test_aggregation,
    test_persist,
    test_app,
]


def main():
    return _framework.run_modules(MODULES)


if __name__ == "__main__":
    sys.exit(main())
