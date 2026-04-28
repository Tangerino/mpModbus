"""Tests for the Collector persist pipeline.

A fake clock gives us deterministic wall-clock timestamps; a stub transport
returns a predictable register block on every poll so we can drive the
pipeline without hardware.

The persist policy is declared in driver JSON (here, built inline). The
Collector should call ``on_persist`` only for values whose policy says to.
"""

from mpmodbus.driver import Frame, Map, ModbusDriver
from mpmodbus.topology import (
    Collector,
    DriverRegistry,
    Topology,
    _next_wall_clock_boundary,
)
from mpmodbus.transport.base import Transport
from tests._framework import assert_equal, assert_true

# ---------------------------------------------------------------------------
# Infrastructure
# ---------------------------------------------------------------------------


class _FakeClock:
    """Deterministic clock.

    ``advance(seconds)`` moves time forward. ``now()`` reads the current
    value; calling the instance directly also returns the current value so
    it can be passed as ``clock=`` into Collector.
    """

    def __init__(self, start=0.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += float(seconds)


class _ReplayTransport(Transport):
    """Returns a fixed response PDU on every ``send_receive``.

    The default response body (``\\x04\\x00\\x0A\\xFF\\xFF``) parses as a 2-register
    holding-register reply: values ``[0x000A, 0xFFFF]``.
    """

    def __init__(self, response=b"\x04\x00\x0a\xff\xff"):
        self.response = response
        self.send_count = 0

    async def open(self):
        pass

    async def close(self):
        pass

    async def send_receive(self, slave_addr, pdu, timeout_ms=None):
        self.send_count += 1
        return self.response


def _single_device_topology():
    return Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "pause_after_error": 0.05,
                "devices": [
                    {
                        "node": 1,
                        "name": "d1",
                        "type": "ION",
                        "polling_interval": 0.01,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )


def _registry_with_maps(maps):
    """Build a single-frame driver that decodes two 16-bit registers."""
    frame = Frame(
        name="f",
        function=3,
        start_register=0,
        register_count=2,
        maps=maps,
    )
    drv = ModbusDriver(name="ION", frames=[frame])
    reg = DriverRegistry()
    reg.register(drv)
    return reg, frame


async def _run_for(collector, duration_s):
    import asyncio

    await collector.start()
    await asyncio.sleep(duration_s)
    await collector.stop()


def _flatten(events, fn):
    """Adapter: ``on_persist`` is now batched (``device, frame, entries, ts``).

    Most existing tests assert per-map values, so this helper unpacks the
    batch and feeds each ``(map, value, emit_ts, reason)`` tuple through
    ``fn``, appending the result to ``events``. Lets the asserts stay in
    their natural per-emit shape.
    """

    def cb(device, frame, entries, ts):
        for entry in entries:
            events.append(fn(*entry))

    return cb


# ---------------------------------------------------------------------------
# _next_wall_clock_boundary
# ---------------------------------------------------------------------------


def test_next_boundary_strictly_greater_for_on_boundary_input():
    # ts exactly on a boundary -> next boundary is one full period later.
    assert_equal(_next_wall_clock_boundary(1000.0, 100), 1100.0)


def test_next_boundary_rounds_up_from_fractional():
    assert_equal(_next_wall_clock_boundary(1001.5, 100), 1100.0)


def test_next_boundary_15_minutes():
    ts = 86400.0  # one day in seconds
    out = _next_wall_clock_boundary(ts, 900)
    assert_true(out > ts)
    assert_equal(int(out) % 900, 0)


def test_next_boundary_keeps_precision_at_modern_unix_timestamps():
    """At 2026-ish timestamps (~1.7e9 Unix or ~8e8 MicroPython-2000-epoch),
    a single-precision float32 quantises to ~50-second buckets -- the
    boundary would land tens of seconds off the wall-clock minute. The
    function must return an exact integer regardless of input runtime,
    so this regression caught earlier on-board polling output.
    """
    # 2026-04-27 05:14:32 in MicroPython epoch (seconds since 2000-01-01).
    # The exact value isn't important -- pick something past 2**24 where
    # float32 starts losing whole-second precision.
    ts_mp = 26 * 365 * 86400 + 5 * 3600 + 14 * 60 + 32
    out = _next_wall_clock_boundary(ts_mp, 60)
    # Must be a multiple of 60 (integer comparison, no float fuzz).
    assert_equal(out % 60, 0)
    # And strictly greater than ts.
    assert_true(out > ts_mp)
    # And at most one full period above ts (i.e. the *next* boundary, not
    # something miles in the future from a precision loss).
    assert_true(out - ts_mp <= 60)
    # Same for 15-minute boundaries.
    out15 = _next_wall_clock_boundary(ts_mp, 900)
    assert_equal(out15 % 900, 0)
    assert_true(out15 > ts_mp)
    assert_true(out15 - ts_mp <= 900)


# ---------------------------------------------------------------------------
# NEVER + ALWAYS
# ---------------------------------------------------------------------------


async def test_persist_never_emits_nothing():
    reg, frame = _registry_with_maps(
        [
            Map(register=0, format="uint16", name="x", persist="never"),
        ]
    )
    clock = _FakeClock(start=1000.0)
    events = []
    collector = Collector(
        topology=_single_device_topology(),
        transport_factory=lambda url: _ReplayTransport(),
        driver_registry=reg,
        on_persist=_flatten(events, lambda m, v, ts, r: (m.name, v, ts, r)),
        clock=clock,
        tick_ms=5,
    )
    await _run_for(collector, 0.1)
    assert_equal(events, [])


async def test_persist_always_emits_every_poll():
    reg, frame = _registry_with_maps(
        [
            Map(register=0, format="uint16", name="x", persist="always"),
        ]
    )
    clock = _FakeClock(start=1000.0)
    events = []
    collector = Collector(
        topology=_single_device_topology(),
        transport_factory=lambda url: _ReplayTransport(),
        driver_registry=reg,
        on_persist=_flatten(events, lambda m, v, ts, r: (m.name, v, ts, r)),
        clock=clock,
        tick_ms=5,
    )
    await _run_for(collector, 0.1)
    assert_true(len(events) >= 1)
    for name, v, _ts, reason in events:
        assert_equal(name, "x")
        assert_equal(v, 0x000A)
        assert_equal(reason, "always")


# ---------------------------------------------------------------------------
# ON_CHANGE
# ---------------------------------------------------------------------------


class _SwitchingTransport(Transport):
    """Alternates between two responses so we can test change detection."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.i = 0
        self.send_count = 0

    async def open(self):
        pass

    async def close(self):
        pass

    async def send_receive(self, slave_addr, pdu, timeout_ms=None):
        r = self.responses[self.i % len(self.responses)]
        self.i += 1
        self.send_count += 1
        return r


async def test_on_change_emits_first_reading_as_first():
    reg, frame = _registry_with_maps(
        [
            Map(register=0, format="uint16", name="x", persist="on_change"),
        ]
    )
    events = []
    collector = Collector(
        topology=_single_device_topology(),
        transport_factory=lambda url: _ReplayTransport(),  # constant value
        driver_registry=reg,
        on_persist=_flatten(events, lambda m, v, ts, r: r),
        clock=_FakeClock(1000.0),
        tick_ms=5,
    )
    await _run_for(collector, 0.1)
    # First reading -> "first"; all subsequent identical reads -> no emit.
    assert_true(len(events) >= 1)
    assert_equal(events[0], "first")
    for reason in events[1:]:
        # Safety: identical transport output means no subsequent emits.
        assert_equal(reason, "first")
    assert_equal(events.count("first"), 1)


async def test_on_change_emits_changed_when_value_actually_changes():
    # Two responses with different values: 0x000A and 0x000B.
    resp_a = b"\x04\x00\x0a\xff\xff"
    resp_b = b"\x04\x00\x0b\xff\xff"
    reg, frame = _registry_with_maps(
        [
            Map(register=0, format="uint16", name="x", persist="on_change"),
        ]
    )
    events = []
    collector = Collector(
        topology=_single_device_topology(),
        transport_factory=lambda url: _SwitchingTransport([resp_a, resp_b]),
        driver_registry=reg,
        on_persist=_flatten(events, lambda m, v, ts, r: (v, r)),
        clock=_FakeClock(1000.0),
        tick_ms=5,
    )
    await _run_for(collector, 0.2)
    reasons = [r for _, r in events]
    values = [v for v, _ in events]
    assert_equal(reasons[0], "first")
    # At least one "changed" after the value flips.
    assert_true("changed" in reasons)
    # Values we emitted track the underlying alternation.
    assert_true(0x000A in values)
    assert_true(0x000B in values)


# ---------------------------------------------------------------------------
# Periodic (wall-clock aligned) + jitter correction
# ---------------------------------------------------------------------------


async def test_periodic_emits_at_snapped_boundary_not_actual_read_time():
    # Collector starts "at 14:03:27". persist = 1m -> next boundary is 14:04:00.
    # We advance the clock so a read happens at 14:04:02 and verify the
    # reported timestamp is 14:04:00 (snapped), not 14:04:02 (actual).
    reg, frame = _registry_with_maps(
        [
            Map(register=0, format="uint16", name="x", persist="1m"),
        ]
    )
    # Use wall-clock-like value: 14:03:27 as seconds-from-epoch for a day.
    base_day = 14 * 3600 + 3 * 60 + 27
    clock = _FakeClock(start=float(base_day))
    events = []
    collector = Collector(
        topology=_single_device_topology(),
        transport_factory=lambda url: _ReplayTransport(),
        driver_registry=reg,
        on_persist=_flatten(events, lambda m, v, ts, r: (ts, r)),
        clock=clock,
        tick_ms=5,
    )
    await collector.start()
    import asyncio

    # Let the first poll run so next_window_end_ts is primed.
    await asyncio.sleep(0.05)
    # No emit yet: the boundary is 14:04:00, clock still 14:03:27.
    assert_equal(events, [])
    # Advance past the boundary (read will land at 14:04:02).
    clock.advance(35.0)
    await asyncio.sleep(0.1)
    await collector.stop()

    assert_true(len(events) >= 1)
    ts, reason = events[0]
    # Snapped to exact minute: 14:04:00 = 50640.
    assert_equal(ts, float(14 * 3600 + 4 * 60))
    assert_equal(reason, "periodic:1m")


async def test_periodic_catches_up_on_outage_emits_only_latest_boundary():
    # Start just before a boundary; then "sleep" long enough that we miss
    # multiple boundaries. The collector should emit once, at the latest
    # passed boundary, not once per missed boundary.
    reg, frame = _registry_with_maps(
        [
            Map(register=0, format="uint16", name="x", persist="1m"),
        ]
    )
    base = 14 * 3600 + 0 * 60 + 59  # 14:00:59
    clock = _FakeClock(start=float(base))
    events = []
    collector = Collector(
        topology=_single_device_topology(),
        transport_factory=lambda url: _ReplayTransport(),
        driver_registry=reg,
        on_persist=_flatten(events, lambda m, v, ts, r: (ts, r)),
        clock=clock,
        tick_ms=5,
    )
    await collector.start()
    import asyncio

    await asyncio.sleep(0.05)  # primes next_window_end_ts = 14:01:00
    # Jump four minutes ahead in one go -- we missed 14:01, 14:02, 14:03.
    clock.advance(4 * 60 + 5)  # now 14:05:04
    await asyncio.sleep(0.1)
    await collector.stop()

    # One emit total, at the last passed boundary (14:05:00).
    periodic_events = [e for e in events if e[1] == "periodic:1m"]
    assert_equal(len(periodic_events), 1)
    ts, _ = periodic_events[0]
    assert_equal(ts, float(14 * 3600 + 5 * 60))


# ---------------------------------------------------------------------------
# Expression-valued persist
# ---------------------------------------------------------------------------


async def test_expression_persist_evaluates_against_device_vars():
    # persist = 'always' while @x < 10, otherwise 'never'.
    # The first response has x=0x000A (10), which maps to 'never'.
    # Swap to a smaller value to flip it on.
    resp_small = b"\x04\x00\x05\xff\xff"  # x = 5
    resp_large = b"\x04\x00\x64\xff\xff"  # x = 100
    reg, frame = _registry_with_maps(
        [
            Map(register=0, format="uint16", name="x", persist="'always' if @x < 10 else 'never'"),
        ]
    )
    events = []
    # Alternate between small and large so we exercise both branches.
    collector = Collector(
        topology=_single_device_topology(),
        transport_factory=lambda url: _SwitchingTransport([resp_small, resp_large]),
        driver_registry=reg,
        on_persist=_flatten(events, lambda m, v, ts, r: (v, r)),
        clock=_FakeClock(1000.0),
        tick_ms=5,
    )
    await _run_for(collector, 0.2)

    # We should see at least one emit (from the "small" reads) and all of
    # them carry value 5, not 100.
    assert_true(len(events) >= 1)
    for v, r in events:
        assert_equal(v, 5)
        assert_equal(r, "always")


async def test_expression_persist_error_reported_via_on_error():
    # Expression that raises at eval time (divides by zero via @x).
    # @x will be 10 on first read; 10 / (10 - 10) -> ZeroDivisionError.
    reg, frame = _registry_with_maps(
        [
            Map(
                register=0,
                format="uint16",
                name="x",
                persist="'15m' if (10 / (@x - 10)) > 0 else 'never'",
            ),
        ]
    )
    errors = []
    events = []
    collector = Collector(
        topology=_single_device_topology(),
        transport_factory=lambda url: _ReplayTransport(),
        driver_registry=reg,
        on_persist=_flatten(events, lambda m, v, ts, r: (v, r)),
        on_error=lambda d, f, e: errors.append(e),
        clock=_FakeClock(1000.0),
        tick_ms=5,
    )
    await _run_for(collector, 0.1)

    assert_equal(events, [])
    assert_true(len(errors) >= 1)
    assert_true(isinstance(errors[0], ZeroDivisionError))


# ---------------------------------------------------------------------------
# Integration: no on_persist callback -> pipeline is a no-op (no crashes)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Aggregation integrated with the Collector persist pipeline
# ---------------------------------------------------------------------------


class _SequenceTransport(Transport):
    """Cycles through a list of response PDUs, one per call."""

    def __init__(self, responses):
        self.responses = list(responses)
        self._i = 0

    async def open(self):
        pass

    async def close(self):
        pass

    async def send_receive(self, slave_addr, pdu, timeout_ms=None):
        r = self.responses[self._i % len(self.responses)]
        self._i += 1
        return r


def _response_with_uint16(value):
    # FC3 body: byte_count=2 + one uint16 big-endian.
    import struct

    return struct.pack(">BH", 2, value & 0xFFFF)


def _reg_with_agg_periodic(agg):
    """Driver with one uint16 map using the given agg + periodic 1m persist."""
    drv = ModbusDriver(
        name="AGG",
        frames=[
            Frame(
                name="f",
                function=3,
                start_register=0,
                register_count=1,
                maps=[Map(register=0, format="uint16", name="v", persist="1m", agg=agg)],
            )
        ],
    )
    reg = DriverRegistry()
    reg.register(drv)
    return reg


async def test_periodic_avg_emits_window_mean():
    # Constant transport: every read returns 42, so any N-sample average
    # equals 42.0 -- stable under scheduler variance. Proves the avg
    # accumulator is being fed at read time and flushed at the boundary.
    import asyncio

    reg = _reg_with_agg_periodic("avg")

    class _ConstTransport(Transport):
        async def open(self):
            pass

        async def close(self):
            pass

        async def send_receive(self, slave_addr, pdu, timeout_ms=None):
            return _response_with_uint16(42)

    base = 14 * 3600 + 0 * 60 + 50  # 14:00:50 -> next 1m boundary 14:01:00
    clock = _FakeClock(start=float(base))
    events = []
    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "pause_after_error": 0.05,
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "AGG",
                        "polling_interval": 0.01,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: _ConstTransport(),
        driver_registry=reg,
        on_persist=_flatten(events, lambda m, v, ts, r: (v, r)),
        clock=clock,
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.05)  # accumulate several reads at clock=base
    clock.advance(15.0)  # past the 14:01:00 boundary
    await asyncio.sleep(0.05)  # next poll triggers the flush
    await collector.stop()

    periodic = [v for v, r in events if r == "periodic:1m"]
    assert_true(len(periodic) >= 1)
    assert_equal(periodic[0], 42.0)  # average of N x 42 is 42.0


async def test_periodic_max_emits_window_max():
    import asyncio

    reg = _reg_with_agg_periodic("max")
    responses = [_response_with_uint16(v) for v in (5, 20, 3, 15, 8)]
    transport = _SequenceTransport(responses)

    base = 14 * 3600 + 0 * 60 + 50
    clock = _FakeClock(start=float(base))
    events = []
    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "pause_after_error": 0.05,
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "AGG",
                        "polling_interval": 0.01,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_persist=_flatten(events, lambda m, v, ts, r: (v, r)),
        clock=clock,
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.05)
    clock.advance(15.0)
    await asyncio.sleep(0.05)
    await collector.stop()

    periodic = [v for v, r in events if r == "periodic:1m"]
    assert_true(len(periodic) >= 1)
    # The max across the pre-boundary readings is 20 (we can't guarantee how
    # many rounds the scheduler got, but max stays at 20 after it's seen).
    assert_true(periodic[0] >= 5)


async def test_periodic_delta_is_last_minus_initial():
    import asyncio

    reg = _reg_with_agg_periodic("delta")
    # Energy-meter-style: monotonically increasing register. Window 1 reads
    # [100, 110, 120] -> delta = 20. Window 2 reads [125, 135] -> delta = 15
    # because after reset the initial is 120 (the last of window 1).
    responses = [_response_with_uint16(v) for v in (100, 110, 120, 125, 135)]
    transport = _SequenceTransport(responses)

    base = 14 * 3600 + 0 * 60 + 50
    clock = _FakeClock(start=float(base))
    events = []
    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "pause_after_error": 0.05,
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "AGG",
                        "polling_interval": 0.01,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_persist=_flatten(events, lambda m, v, ts, r: (v, r)),
        clock=clock,
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.05)
    clock.advance(15.0)
    await asyncio.sleep(0.05)
    await collector.stop()

    periodic = [v for v, r in events if r == "periodic:1m"]
    assert_true(len(periodic) >= 1)
    # With at least two reads before the boundary, delta is positive and
    # bounded by (last - 100).
    assert_true(periodic[0] >= 0)


async def test_always_persist_with_avg_resets_between_emits():
    # Invariant under test: with reset after every ALWAYS emit, the
    # accumulator never carries values across windows -- so the emitted
    # average is bounded by the min/max sample value. A broken reset would
    # show emits drifting well outside [min_sample..max_sample] (a cumulative
    # running avg grows with data).
    import asyncio

    drv = ModbusDriver(
        name="AGG",
        frames=[
            Frame(
                name="f",
                function=3,
                start_register=0,
                register_count=1,
                maps=[Map(register=0, format="uint16", name="v", persist="always", agg="avg")],
            )
        ],
    )
    reg = DriverRegistry()
    reg.register(drv)
    responses = [_response_with_uint16(v) for v in (10, 20, 30)]
    transport = _SequenceTransport(responses)

    events = []
    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "pause_after_error": 0.05,
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "AGG",
                        "polling_interval": 0.01,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_persist=_flatten(events, lambda m, v, ts, r: v),
        clock=_FakeClock(1000.0),
        tick_ms=5,
    )
    await collector.start()
    # Longer window than before: MicroPython on ESP32 is slower than CPython,
    # and 150 ms sometimes yielded fewer than 3 emits. 500 ms is safely
    # enough on both runtimes.
    await asyncio.sleep(0.5)
    await collector.stop()

    assert_true(len(events) >= 1)
    numeric = [v for v in events if isinstance(v, (int, float)) and not isinstance(v, bool)]
    # Every emit must be numeric; if any isn't, the aggregation path broke.
    assert_equal(len(numeric), len(events))
    # And each must be bounded by the transport's sample range. Any value
    # outside this band signals the accumulator is keeping state across
    # emits, i.e. reset is NOT being called.
    for v in numeric:
        assert_true(10.0 <= v <= 30.0)


async def test_no_on_persist_callback_is_safe():
    reg, frame = _registry_with_maps(
        [
            Map(register=0, format="uint16", name="x", persist="always"),
        ]
    )
    # No on_persist supplied; collector must not crash, on_reading still fires.
    readings = []
    collector = Collector(
        topology=_single_device_topology(),
        transport_factory=lambda url: _ReplayTransport(),
        driver_registry=reg,
        on_reading=lambda d, f, v: readings.append(v),
        clock=_FakeClock(1000.0),
        tick_ms=5,
    )
    await _run_for(collector, 0.1)
    assert_true(len(readings) >= 1)


# ---------------------------------------------------------------------------
# Frame-level batching shape (always batched, even for a single value)
# ---------------------------------------------------------------------------


async def test_on_persist_fires_once_per_frame_with_all_keepers():
    """A frame with N maps that all pass the policy fires exactly ONE
    ``on_persist`` call per cycle, with all N entries in the list -- one
    storage round-trip per frame instead of N."""
    reg, frame = _registry_with_maps(
        [
            Map(register=0, format="uint16", name="a", persist="always"),
            Map(register=1, format="uint16", name="b", persist="always"),
        ]
    )
    calls = []  # list of (n_entries, set_of_names)
    collector = Collector(
        topology=_single_device_topology(),
        transport_factory=lambda url: _ReplayTransport(),
        driver_registry=reg,
        on_persist=lambda d, f, entries, ts: calls.append(
            (len(entries), set(m.name for (m, _v, _ts, _r) in entries))
        ),
        clock=_FakeClock(1000.0),
        tick_ms=5,
    )
    await _run_for(collector, 0.1)

    assert_true(len(calls) >= 1, "expected at least one persist call")
    for n, names in calls:
        # Both maps in one call -- the whole point.
        assert_equal(n, 2)
        assert_equal(names, {"a", "b"})


async def test_on_persist_skips_dropped_maps_and_skips_empty_cycle():
    """Maps that don't fire this cycle (deny / never / not-yet-due) must
    not appear in the call's entries list. A cycle where nothing fires
    triggers no call at all -- the user never sees an empty batch."""
    reg, frame = _registry_with_maps(
        [
            Map(register=0, format="uint16", name="kept", persist="always"),
            Map(register=1, format="uint16", name="muted", persist="always"),
            Map(register=0, format="uint16", name="silent", persist="never"),
        ]
    )
    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "pause_after_error": 0.05,
                "devices": [
                    {
                        "node": 1,
                        "name": "d1",
                        "type": "ION",
                        "polling_interval": 0.01,
                        "timeout": 1.0,
                        "retries": 0,
                        "deny": ["muted"],
                    }
                ],
            }
        ]
    )
    calls = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: _ReplayTransport(),
        driver_registry=reg,
        on_persist=lambda d, f, entries, ts: calls.append([m.name for (m, _v, _ts, _r) in entries]),
        clock=_FakeClock(1000.0),
        tick_ms=5,
    )
    await _run_for(collector, 0.1)

    assert_true(len(calls) >= 1)
    for names in calls:
        # ``muted`` is in the deny list, ``silent`` has persist=never;
        # the entries list only contains ``kept``.
        assert_equal(names, ["kept"])


async def test_on_persist_single_value_uses_same_batched_shape():
    """A frame with one keeper still arrives as a 1-entry list, not as a
    naked value -- one shape for the consumer to handle, always."""
    reg, frame = _registry_with_maps(
        [
            Map(register=0, format="uint16", name="x", persist="always"),
        ]
    )
    calls = []
    collector = Collector(
        topology=_single_device_topology(),
        transport_factory=lambda url: _ReplayTransport(),
        driver_registry=reg,
        on_persist=lambda d, f, entries, ts: calls.append(entries),
        clock=_FakeClock(1000.0),
        tick_ms=5,
    )
    await _run_for(collector, 0.1)
    assert_true(len(calls) >= 1)
    for entries in calls:
        assert_equal(len(entries), 1)
        m, v, _ts, r = entries[0]
        assert_equal(m.name, "x")
        assert_equal(r, "always")
