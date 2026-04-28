"""Tests for CPython/MicroPython compatibility helpers."""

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
