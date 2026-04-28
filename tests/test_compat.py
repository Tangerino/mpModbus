"""Tests for CPython/MicroPython compatibility helpers."""

import os
import re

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
    here = os.path.dirname(__file__)
    pkg_root = os.path.join(os.path.dirname(here), "mpmodbus")
    pattern = re.compile(r"\braise\s+[A-Za-z_]\w*\s*\([^)]*\)\s+from\s+\S")
    offenders = []
    # MicroPython's ``os.walk`` is missing on some ports -- iterate by hand.
    stack = [pkg_root]
    while stack:
        d = stack.pop()
        for name in os.listdir(d):
            path = d + "/" + name
            try:
                # Cheap "is this a directory" probe that works on both ports.
                os.listdir(path)
                stack.append(path)
                continue
            except OSError:
                pass
            if not name.endswith(".py"):
                continue
            with open(path) as f:
                for i, line in enumerate(f, 1):
                    if pattern.search(line):
                        offenders.append("{}:{}".format(path, i))
    assert_equal(offenders, [])
