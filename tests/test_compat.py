"""Tests for CPython/MicroPython compatibility helpers."""

import os

from mpmodbus import unix_time
from mpmodbus._compat import _MP_EPOCH_OFFSET, IS_MICROPYTHON
from tests._framework import assert_equal, assert_true


def test_mp_epoch_offset_is_30_years_in_seconds():
    # 30 years of standard 365.25-day years = 946 728 000 s, but the exact
    # delta between 2000-01-01 and 1970-01-01 counts 7 leap days not 7.5:
    # (30 * 365 + 7) * 86400 = 946 684 800.
    assert_equal(_MP_EPOCH_OFFSET, 946_684_800)


def test_unix_time_returns_unix_seconds_on_this_runtime():
    # Test the helper's invariant, NOT a "reasonable-date" range. On an ESP32
    # that hasn't NTP-synced, ``time.time()`` starts at 0 (RTC epoch =
    # 2000-01-01), which would fail any year-2020..2050 range check even
    # though the helper's math is correct.
    import time

    raw = time.time()
    unix = unix_time()
    if IS_MICROPYTHON:
        # MP: unix_time == time.time + 946_684_800, within call-ordering slop.
        diff = int(unix - raw)
        assert_true(abs(diff - _MP_EPOCH_OFFSET) <= 1)
    else:
        # CPython: unix_time == time.time (both are already Unix-epoch).
        assert_true(abs(unix - raw) < 1.0)


def test_no_pep3134_exception_chaining_in_library():
    # MicroPython parses ``raise X from Y`` but emits "exception chaining
    # not supported" at runtime each time the line fires. Ruff's B904 rule
    # would normally guard the OPPOSITE direction, so we keep this static
    # check here. ``mpmodbus/`` MUST be free of ``raise ... from``.
    #
    # AST-based: a regex misses multi-line raises (``)`` and ``from`` on
    # different lines), which is exactly how the original three TCP-open
    # sites were formatted. ``ast`` ships with CPython but not all
    # MicroPython ports; on MP without ast we skip -- developers run the
    # suite on CPython before deploy, which is where this catches drift.
    try:
        import ast
    except ImportError:
        return
    here = os.path.dirname(__file__)
    pkg_root = os.path.join(os.path.dirname(here), "mpmodbus")
    offenders = []
    stack = [pkg_root]
    while stack:
        d = stack.pop()
        for name in os.listdir(d):
            path = d + "/" + name
            try:
                os.listdir(path)
                stack.append(path)
                continue
            except OSError:
                pass
            if not name.endswith(".py"):
                continue
            with open(path) as f:
                tree = ast.parse(f.read(), filename=path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Raise) and node.cause is not None:
                    offenders.append("{}:{}".format(path, node.lineno))
    assert_equal(offenders, [])
