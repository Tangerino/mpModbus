"""Aggregation accumulators for the Collector persist pipeline.

One instance is kept per polled point on ``_MapRuntime.accumulator``. Every
successful read calls :meth:`add`; the Collector calls :meth:`current` to
obtain the value to emit, and :meth:`reset` after each emit **when the
persist policy says to**.

Reset semantics:

* ``always`` and periodic ``Nm``/``Nh`` -> emit, then **reset**
* ``on_change`` -> emit when the aggregate differs from the last emitted,
  **do not reset** (accumulators keep running across change events)
* ``never`` -> no emit, no reset

Non-numeric values (e.g. enum-translated strings, bools) are skipped by
numeric aggregations silently -- the accumulator keeps the raw latest value
on ``_last`` so :meth:`current` can return *something* rather than raise.
Declaring ``agg=avg`` on an enum map still runs without crashing; it just
won't give a meaningful average.
"""

from .driver import Aggregation


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


class _Current:
    """Emit the latest value. Default / LAST / anything not specialized."""

    __slots__ = ("_last",)

    def __init__(self):
        self._last = None

    def add(self, value, ts):
        self._last = value

    def current(self):
        return self._last

    def reset(self):
        # Keep the last value so on_change comparisons remain meaningful.
        pass


class _Sum:
    __slots__ = ("_sum", "_last", "_has_numeric")

    def __init__(self):
        self._sum = 0
        self._last = None
        self._has_numeric = False

    def add(self, value, ts):
        if _is_number(value):
            self._sum += value
            self._has_numeric = True
        self._last = value

    def current(self):
        return self._sum if self._has_numeric else self._last

    def reset(self):
        self._sum = 0
        self._has_numeric = False


class _Count:
    __slots__ = ("_n", "_last")

    def __init__(self):
        self._n = 0
        self._last = None

    def add(self, value, ts):
        self._n += 1
        self._last = value

    def current(self):
        return self._n

    def reset(self):
        self._n = 0


class _Max:
    __slots__ = ("_max", "_last")

    def __init__(self):
        self._max = None
        self._last = None

    def add(self, value, ts):
        if _is_number(value):
            if self._max is None or value > self._max:
                self._max = value
        self._last = value

    def current(self):
        return self._max if self._max is not None else self._last

    def reset(self):
        self._max = None


class _Min:
    __slots__ = ("_min", "_last")

    def __init__(self):
        self._min = None
        self._last = None

    def add(self, value, ts):
        if _is_number(value):
            if self._min is None or value < self._min:
                self._min = value
        self._last = value

    def current(self):
        return self._min if self._min is not None else self._last

    def reset(self):
        self._min = None


class _Avg:
    __slots__ = ("_sum", "_n", "_last")

    def __init__(self):
        self._sum = 0.0
        self._n = 0
        self._last = None

    def add(self, value, ts):
        if _is_number(value):
            self._sum += value
            self._n += 1
        self._last = value

    def current(self):
        if self._n == 0:
            return self._last
        return self._sum / self._n

    def reset(self):
        self._sum = 0.0
        self._n = 0


class _Delta:
    """``last - initial`` across the current window.

    On :meth:`reset` the ``initial`` slot adopts the last-seen value, so the
    next window's delta is continuous with the previous one (no gap between
    windows). This makes delta aggregation suitable for consumption meters
    where each window reports the *incremental* amount since the last
    persisted reading.
    """

    __slots__ = ("_initial", "_last")

    def __init__(self):
        self._initial = None
        self._last = None

    def add(self, value, ts):
        if self._initial is None:
            self._initial = value
        self._last = value

    def current(self):
        if _is_number(self._initial) and _is_number(self._last):
            return self._last - self._initial
        return None

    def reset(self):
        self._initial = self._last


class _TimeOn:
    """Cumulative seconds during which the value was truthy.

    Tracks a per-state timer: on each read where ``value`` is truthy, add
    the elapsed milliseconds since the previous truthy read. Falsy reads
    leave the timer unset so the next truthy read re-primes without
    charging the (falsy) gap. :meth:`current` returns the accumulated time
    in **seconds** (integer floor).

    Inter-read intervals spanning a true->false transition are not
    attributed to either side -- only the current state's timer advances.
    For short poll intervals this bias is negligible; for long ones,
    up-stream sampling should be increased.
    """

    __slots__ = ("_timer_ms", "_ms", "_last")

    def __init__(self):
        self._timer_ms = None
        self._ms = 0
        self._last = None

    def add(self, value, ts):
        self._last = value
        if value:
            now_ms = int(ts * 1000)
            if self._timer_ms is not None:
                elapsed = now_ms - self._timer_ms
                if elapsed > 0:
                    self._ms += elapsed
            self._timer_ms = now_ms
        else:
            # Leaving the truthy state -- unset so we don't charge the gap.
            self._timer_ms = None

    def current(self):
        return self._ms // 1000

    def reset(self):
        self._timer_ms = None
        self._ms = 0


class _TimeOff:
    """Cumulative seconds during which the value was falsy. Mirrors _TimeOn."""

    __slots__ = ("_timer_ms", "_ms", "_last")

    def __init__(self):
        self._timer_ms = None
        self._ms = 0
        self._last = None

    def add(self, value, ts):
        self._last = value
        if not value:
            now_ms = int(ts * 1000)
            if self._timer_ms is not None:
                elapsed = now_ms - self._timer_ms
                if elapsed > 0:
                    self._ms += elapsed
            self._timer_ms = now_ms
        else:
            self._timer_ms = None

    def current(self):
        return self._ms // 1000

    def reset(self):
        self._timer_ms = None
        self._ms = 0


def make_accumulator(agg_code):
    """Return a fresh accumulator for the given :class:`Aggregation` code."""
    if agg_code == Aggregation.SUM:
        return _Sum()
    if agg_code == Aggregation.COUNT:
        return _Count()
    if agg_code == Aggregation.MAX:
        return _Max()
    if agg_code == Aggregation.MIN:
        return _Min()
    if agg_code == Aggregation.AVG:
        return _Avg()
    if agg_code == Aggregation.DELTA:
        return _Delta()
    if agg_code == Aggregation.TON:
        return _TimeOn()
    if agg_code == Aggregation.TOFF:
        return _TimeOff()
    # CURRENT, LAST, EXPRESSION -> emit latest value unchanged.
    return _Current()
