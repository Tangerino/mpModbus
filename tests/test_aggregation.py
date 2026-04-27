"""Direct unit tests for aggregation accumulators."""

from mpmodbus.aggregation import make_accumulator
from mpmodbus.driver import Aggregation
from tests._framework import assert_equal


# Helper: feed a list of values at increasing timestamps.
def _feed(acc, values, start_ts=0.0, step=1.0):
    ts = start_ts
    for v in values:
        acc.add(v, ts)
        ts += step


# ---------------------------------------------------------------------------
# CURRENT / LAST / default
# ---------------------------------------------------------------------------

def test_current_returns_latest_value():
    acc = make_accumulator(Aggregation.CURRENT)
    _feed(acc, [1, 2, 3])
    assert_equal(acc.current(), 3)


def test_last_is_alias_for_current():
    acc = make_accumulator(Aggregation.LAST)
    _feed(acc, ["a", "b"])
    assert_equal(acc.current(), "b")


def test_current_reset_is_noop_keeps_last():
    # Resetting CURRENT must not lose history -- on_change comparisons rely
    # on the latest value being still visible after a reset.
    acc = make_accumulator(Aggregation.CURRENT)
    _feed(acc, [7])
    acc.reset()
    assert_equal(acc.current(), 7)


# ---------------------------------------------------------------------------
# SUM
# ---------------------------------------------------------------------------

def test_sum_accumulates_numeric_values():
    acc = make_accumulator(Aggregation.SUM)
    _feed(acc, [1, 2, 3, 4])
    assert_equal(acc.current(), 10)


def test_sum_reset_restarts_from_zero():
    acc = make_accumulator(Aggregation.SUM)
    _feed(acc, [10, 20])
    acc.reset()
    _feed(acc, [5])
    assert_equal(acc.current(), 5)


def test_sum_ignores_non_numeric_but_keeps_last_for_empty_window():
    acc = make_accumulator(Aggregation.SUM)
    _feed(acc, ["hello"])
    # No numeric values fed -> current() falls back to the last raw value.
    assert_equal(acc.current(), "hello")


# ---------------------------------------------------------------------------
# COUNT
# ---------------------------------------------------------------------------

def test_count_increments_with_every_add():
    acc = make_accumulator(Aggregation.COUNT)
    _feed(acc, [1, "x", None, 2.5])
    assert_equal(acc.current(), 4)


def test_count_reset_restarts_from_zero():
    acc = make_accumulator(Aggregation.COUNT)
    _feed(acc, [1, 2, 3])
    acc.reset()
    assert_equal(acc.current(), 0)


# ---------------------------------------------------------------------------
# MAX / MIN
# ---------------------------------------------------------------------------

def test_max_tracks_highest_numeric():
    acc = make_accumulator(Aggregation.MAX)
    _feed(acc, [3, 7, 2, 9, 5])
    assert_equal(acc.current(), 9)


def test_min_tracks_lowest_numeric():
    acc = make_accumulator(Aggregation.MIN)
    _feed(acc, [3, 7, 2, 9, 5])
    assert_equal(acc.current(), 2)


def test_max_reset_rescans_next_window():
    acc = make_accumulator(Aggregation.MAX)
    _feed(acc, [1, 10, 3])
    assert_equal(acc.current(), 10)
    acc.reset()
    _feed(acc, [5, 4])
    assert_equal(acc.current(), 5)


def test_min_handles_negative_values():
    acc = make_accumulator(Aggregation.MIN)
    _feed(acc, [-5, -10, 0, -3])
    assert_equal(acc.current(), -10)


# ---------------------------------------------------------------------------
# AVG
# ---------------------------------------------------------------------------

def test_avg_divides_sum_by_count():
    acc = make_accumulator(Aggregation.AVG)
    _feed(acc, [10, 20, 30])
    assert_equal(acc.current(), 20.0)


def test_avg_reset_starts_fresh():
    acc = make_accumulator(Aggregation.AVG)
    _feed(acc, [10, 20])
    acc.reset()
    _feed(acc, [100])
    assert_equal(acc.current(), 100.0)


def test_avg_returns_last_when_no_numeric_yet():
    acc = make_accumulator(Aggregation.AVG)
    _feed(acc, ["x"])
    assert_equal(acc.current(), "x")


# ---------------------------------------------------------------------------
# DELTA
# ---------------------------------------------------------------------------

def test_delta_is_last_minus_initial():
    acc = make_accumulator(Aggregation.DELTA)
    _feed(acc, [100, 110, 115, 125])
    assert_equal(acc.current(), 25)


def test_delta_on_first_read_is_zero():
    acc = make_accumulator(Aggregation.DELTA)
    _feed(acc, [50])
    assert_equal(acc.current(), 0)


def test_delta_reset_carries_last_as_new_initial():
    # After persist, initial_value adopts the last-seen value. The next
    # window's delta is (new_last - prev_last) -- per-window delta without
    # gaps across reset boundaries.
    acc = make_accumulator(Aggregation.DELTA)
    _feed(acc, [100, 110])      # window 1: delta = 10
    assert_equal(acc.current(), 10)
    acc.reset()
    _feed(acc, [115])           # window 2: delta = 115 - 110 = 5
    assert_equal(acc.current(), 5)


def test_delta_non_numeric_returns_none():
    acc = make_accumulator(Aggregation.DELTA)
    _feed(acc, ["a", "b"])
    assert_equal(acc.current(), None)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def test_factory_returns_current_for_expression_agg():
    acc = make_accumulator(Aggregation.EXPRESSION)
    _feed(acc, [42])
    assert_equal(acc.current(), 42)


# ---------------------------------------------------------------------------
# TON / TOFF
# ---------------------------------------------------------------------------

def test_ton_accumulates_seconds_while_truthy():
    acc = make_accumulator(Aggregation.TON)
    # First truthy read primes the timer -> elapsed=0 on first add.
    acc.add(True, 100.0)
    assert_equal(acc.current(), 0)
    # 5 seconds later, still truthy -> +5s.
    acc.add(True, 105.0)
    assert_equal(acc.current(), 5)
    # 3 seconds later, still truthy -> +3s total 8s.
    acc.add(True, 108.0)
    assert_equal(acc.current(), 8)


def test_ton_ignores_falsy_intervals():
    acc = make_accumulator(Aggregation.TON)
    acc.add(True, 100.0)     # primes timer, elapsed 0
    acc.add(True, 110.0)     # +10s -> 10
    acc.add(False, 120.0)    # falsy -> no change to ton
    acc.add(False, 130.0)    # still falsy
    acc.add(True, 140.0)     # timer was reset while falsy -> re-prime, +0
    acc.add(True, 150.0)     # +10s total 20
    assert_equal(acc.current(), 20)


def test_ton_reset_clears_counter():
    acc = make_accumulator(Aggregation.TON)
    acc.add(True, 100.0)
    acc.add(True, 110.0)
    assert_equal(acc.current(), 10)
    acc.reset()
    assert_equal(acc.current(), 0)
    acc.add(True, 200.0)     # re-primes
    acc.add(True, 205.0)
    assert_equal(acc.current(), 5)


def test_toff_accumulates_seconds_while_falsy():
    acc = make_accumulator(Aggregation.TOFF)
    acc.add(False, 0.0)
    acc.add(False, 7.0)
    assert_equal(acc.current(), 7)


def test_toff_ignores_truthy_intervals():
    acc = make_accumulator(Aggregation.TOFF)
    acc.add(False, 0.0)
    acc.add(False, 5.0)      # +5s
    acc.add(True, 10.0)      # truthy -> no change
    acc.add(True, 15.0)      # still truthy
    acc.add(False, 20.0)     # re-prime timer while falsy
    acc.add(False, 25.0)     # +5s total 10
    assert_equal(acc.current(), 10)
