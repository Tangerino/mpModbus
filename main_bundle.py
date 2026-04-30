"""Bundle-aware entry point — runs the same demo as ``main.py``.

Behaviour is identical to ``main.py``: brings up Wi-Fi on MicroPython,
loads the per-platform topology JSON, runs the Collector with the full
callback set (READ / PERSIST / STATE / ERR / RAW_REGISTERS), and prints
the session summary on Ctrl-C.

The only difference is the import shim below: it tolerates either deploy
mode of ``deploy_bundle.sh``::

    deploy_bundle.sh                    # bundle lands as :mpmodbus.py
    KEEP_NAME=1 deploy_bundle.sh        # bundle lands as :mpmodbus_bundle.py

In the second case ``main.py`` would normally fail to import (it does
``from mpmodbus import ...``), so we register the bundle under the name
``mpmodbus`` in ``sys.modules`` *before* importing ``main``.

Run on CPython::

    python main_bundle.py

Run on MicroPython::

    >>> import main_bundle
    >>> main_bundle.run()
"""

import sys

try:
    # Default deploy: bundle is on the board as :mpmodbus.py, so the
    # layered import works as if the package were present.
    import mpmodbus  # noqa: F401
except ImportError:
    # KEEP_NAME=1 deploy: bundle is on the board as :mpmodbus_bundle.py.
    # Alias it under ``mpmodbus`` so ``main.py``'s ``from mpmodbus import
    # ...`` resolves against the bundle module.
    import mpmodbus_bundle as _bundle

    sys.modules["mpmodbus"] = _bundle

import main  # noqa: E402


def run():
    """Entry point — delegates to ``main.run()`` so behaviour stays in lockstep."""
    main.run()


if __name__ == "__main__":
    run()
