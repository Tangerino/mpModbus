"""Tests for the topology data model and Collector polling loop."""

from mpmodbus.driver import Frame, Map, ModbusDriver
from mpmodbus.exceptions import ModbusConnectionError, ModbusTimeoutError
from mpmodbus.topology import (
    Collector,
    CommState,
    Device,
    DriverRegistry,
    Topology,
    comm_state_name,
)
from mpmodbus.transport.base import Transport
from tests._framework import assert_equal, assert_raises, assert_true

# --- static model ------------------------------------------------------------


def test_topology_from_list():
    topo = Topology.from_list(
        [
            {
                "name": "modbus_rtu://port2",
                "enabled": True,
                "pause_after_error": 30.0,
                # Legacy / unknown keys are tolerated -- silently ignored so old
                # topology JSONs keep loading without raising.
                "ping_timeout": 1.5,
                "devices": [
                    {"node": 1, "name": "meter1", "type": "ION", "polling_interval": 0.5},
                    {"node": 2, "name": "meter2", "type": "ION", "enabled": False},
                ],
            },
        ]
    )
    assert_equal(len(topo.buses), 1)
    bus = topo.buses[0]
    assert_equal(bus.url, "modbus_rtu://port2")
    assert_equal(len(bus.devices), 2)
    assert_equal(bus.devices[0].node, 1)
    assert_equal(bus.devices[0].polling_interval, 0.5)
    assert_equal(bus.devices[1].enabled, False)
    # ``ping_timeout`` doesn't exist on Bus anymore.
    assert_true(not hasattr(bus, "ping_timeout"))


def test_topology_from_json():
    text = (
        '[{"name": "tcp://127.0.0.1:502", "devices": '
        '[{"node": 5, "type": "X", "polling_interval": 1.0}]}]'
    )
    topo = Topology.from_json(text)
    assert_equal(len(topo.buses), 1)
    assert_equal(topo.buses[0].devices[0].node, 5)


def test_driver_registry_lookup():
    reg = DriverRegistry()
    drv = ModbusDriver(name="ION")
    reg.register(drv)
    assert_true("ION" in reg)
    assert_equal(reg.get("ION"), drv)
    assert_equal(reg.get("nope"), None)


# --- Collector with stub transports/drivers ----------------------------------


class _StubTransport(Transport):
    """Transport that returns a fixed register block per call."""

    def __init__(self, response_pdu):
        self.response_pdu = response_pdu
        self.send_count = 0
        self.opened = False
        self.closed = False

    async def open(self):
        self.opened = True

    async def close(self):
        self.closed = True

    async def send_receive(self, slave_addr, pdu, timeout_ms=None):
        self.send_count += 1
        return self.response_pdu


def _make_topology():
    return Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d1",
                        "type": "ION",
                        "polling_interval": 0.05,
                        "timeout": 1.0,
                        "retries": 1,
                    },
                ],
            }
        ]
    )


def _make_registry():
    drv = ModbusDriver(
        name="ION",
        frames=[
            Frame(
                name="block",
                function=3,
                start_register=0,
                register_count=2,
                maps=[
                    Map(register=0, format="uint16", name="v"),
                    Map(register=1, format="int16", name="i"),
                ],
            )
        ],
    )
    reg = DriverRegistry()
    reg.register(drv)
    return reg


async def test_collector_polls_device_and_decodes():
    import asyncio

    topo = _make_topology()
    reg = _make_registry()
    # response body: byte_count=4, then 0x000A 0xFFFF (uint16=10, int16=-1)
    transport = _StubTransport(b"\x04\x00\x0a\xff\xff")

    readings = []
    errors = []

    def on_reading(device, frame, values):
        readings.append((device.name, frame.name, values))

    def on_error(device, frame, exc):
        errors.append((device, frame, exc))

    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_reading=on_reading,
        on_error=on_error,
        tick_ms=10,
    )

    await collector.start()
    # Let it complete a couple of poll cycles.
    await asyncio.sleep(0.2)
    await collector.stop()

    assert_true(transport.opened)
    assert_true(transport.closed)
    assert_equal(errors, [])
    assert_true(len(readings) >= 1)
    name, frame_name, values = readings[0]
    assert_equal(name, "d1")
    assert_equal(frame_name, "block")
    assert_equal(values, {"v": 10, "i": -1})


async def test_collector_reports_missing_driver_via_on_error():
    import asyncio

    topo = _make_topology()
    # No driver registered for "ION"
    reg = DriverRegistry()
    transport = _StubTransport(b"\x04\x00\x0a\xff\xff")

    errors = []

    def on_error(device, frame, exc):
        errors.append((device, frame, exc))

    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_error=on_error,
        tick_ms=10,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()
    assert_true(len(errors) >= 1)
    assert_true(isinstance(errors[0][2], ValueError))


async def test_collector_skips_disabled_devices():
    import asyncio

    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "off",
                        "type": "ION",
                        "polling_interval": 0.01,
                        "enabled": False,
                    },
                ],
            }
        ]
    )
    reg = _make_registry()
    transport = _StubTransport(b"\x04\x00\x0a\xff\xff")
    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_reading=lambda d, f, v: readings.append(v),
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()
    assert_equal(readings, [])
    assert_equal(transport.send_count, 0)


async def test_collector_polls_multiple_buses_concurrently():
    """Two enabled buses, each with one enabled device -- both must be
    polled. Regression: real-world topologies routinely mix RTU and TCP
    buses; if the bus loop only ever drove the first one, the rest of the
    fleet would be silently invisible.
    """
    import asyncio

    topo = Topology.from_list(
        [
            {
                "name": "tcp://bus1",
                "devices": [
                    {
                        "node": 1,
                        "name": "d-on-bus-1",
                        "type": "ION",
                        "polling_interval": 0.01,
                        "enabled": True,
                    }
                ],
            },
            {
                "name": "tcp://bus2",
                "devices": [
                    {
                        "node": 1,
                        "name": "d-on-bus-2",
                        "type": "ION",
                        "polling_interval": 0.01,
                        "enabled": True,
                    }
                ],
            },
        ]
    )
    reg = _make_registry()
    transports = {
        "tcp://bus1": _StubTransport(b"\x04\x00\x0a\xff\xff"),
        "tcp://bus2": _StubTransport(b"\x04\x00\x0b\xff\xff"),
    }
    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transports[url],
        driver_registry=reg,
        on_reading=lambda d, f, v: readings.append(d.name),
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.2)
    await collector.stop()

    seen = set(readings)
    assert_true("d-on-bus-1" in seen, "bus 1 device never polled: " + str(seen))
    assert_true("d-on-bus-2" in seen, "bus 2 device never polled: " + str(seen))
    assert_true(transports["tcp://bus1"].send_count > 0)
    assert_true(transports["tcp://bus2"].send_count > 0)


async def test_disabled_device_skipped_but_enabled_sibling_on_same_bus_polled():
    """A bus carrying both an enabled and a disabled device must poll only
    the enabled one. The disabled one occupies space in the JSON but
    consumes no airtime."""
    import asyncio

    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "muted",
                        "type": "ION",
                        "polling_interval": 0.01,
                        "enabled": False,
                    },
                    {
                        "node": 2,
                        "name": "live",
                        "type": "ION",
                        "polling_interval": 0.01,
                        "enabled": True,
                    },
                ],
            }
        ]
    )
    reg = _make_registry()
    transport = _StubTransport(b"\x04\x00\x0a\xff\xff")
    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_reading=lambda d, f, v: readings.append(d.name),
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.15)
    await collector.stop()

    assert_true(len(readings) > 0)
    # Every reading is for ``live`` -- ``muted`` never appears.
    for name in readings:
        assert_equal(name, "live")
    assert_true("muted" not in set(readings))


async def test_collector_polls_second_bus_when_first_bus_has_only_disabled_devices():
    """Direct reproduction of a user-reported topology shape: bus 1 has
    a single ``enabled: false`` device, bus 2 has a single ``enabled:
    true`` device. Bug would be: only bus 1 runs (idle, no polling) while
    bus 2 is starved.
    """
    import asyncio

    topo = Topology.from_list(
        [
            {
                "name": "tcp://bus1",
                "devices": [
                    {
                        "node": 3,
                        "name": "off-on-bus-1",
                        "type": "ION",
                        "polling_interval": 0.01,
                        "enabled": False,
                    }
                ],
            },
            {
                "name": "tcp://bus2",
                "devices": [
                    {
                        "node": 3,
                        "name": "live-on-bus-2",
                        "type": "ION",
                        "polling_interval": 0.01,
                        "enabled": True,
                    }
                ],
            },
        ]
    )
    reg = _make_registry()
    transports = {
        "tcp://bus1": _StubTransport(b"\x04\x00\x0a\xff\xff"),
        "tcp://bus2": _StubTransport(b"\x04\x00\x0b\xff\xff"),
    }
    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transports[url],
        driver_registry=reg,
        on_reading=lambda d, f, v: readings.append(d.name),
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.2)
    await collector.stop()

    seen = set(readings)
    # The disabled device on bus 1 must NOT show up.
    assert_true("off-on-bus-1" not in seen, "disabled device polled: " + str(seen))
    # The enabled device on bus 2 MUST show up.
    assert_true(
        "live-on-bus-2" in seen, "second bus never polled despite enabled device: " + str(seen)
    )
    # Bus 1's transport may or may not have opened (factory is called once),
    # but no Modbus traffic should have hit it.
    assert_equal(transports["tcp://bus1"].send_count, 0)
    assert_true(transports["tcp://bus2"].send_count > 0)


async def test_disabled_bus_is_not_started_at_all():
    """A bus with ``enabled: false`` at the bus level must produce no task
    -- the transport factory is never even called for it."""
    import asyncio

    topo = Topology.from_list(
        [
            {
                "name": "tcp://bus-off",
                "enabled": False,
                "devices": [
                    {
                        "node": 1,
                        "name": "would-poll",
                        "type": "ION",
                        "polling_interval": 0.01,
                        "enabled": True,
                    }
                ],
            },
            {
                "name": "tcp://bus-on",
                "enabled": True,
                "devices": [
                    {
                        "node": 2,
                        "name": "should-poll",
                        "type": "ION",
                        "polling_interval": 0.01,
                        "enabled": True,
                    }
                ],
            },
        ]
    )
    reg = _make_registry()

    factory_calls = []

    def factory(url):
        factory_calls.append(url)
        return _StubTransport(b"\x04\x00\x0a\xff\xff")

    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=factory,
        driver_registry=reg,
        on_reading=lambda d, f, v: readings.append(d.name),
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.15)
    await collector.stop()

    # Factory was called only for the enabled bus.
    assert_true(
        "tcp://bus-off" not in factory_calls,
        "disabled bus had transport built: " + str(factory_calls),
    )
    assert_true("tcp://bus-on" in factory_calls)
    # Only the enabled bus's device was polled.
    assert_true("would-poll" not in set(readings))
    assert_true("should-poll" in set(readings))


# ---------------------------------------------------------------------------
# Device API: delay was removed
# ---------------------------------------------------------------------------


def test_device_init_rejects_delay_kwarg():
    # The `delay` field was intentionally removed from the API.
    assert_raises(TypeError, Device, 1, delay=0.5)


def test_device_from_dict_ignores_legacy_delay_field():
    # Old topology JSON files in the wild may still include `delay`. The
    # parser must not crash; the value is just ignored.
    d = Device.from_dict({"node": 1, "delay": 0.5})
    assert_equal(d.node, 1)
    assert_true(not hasattr(d, "delay"))


def test_device_retries_default_is_zero_meaning_one_attempt():
    d = Device(node=1)
    assert_equal(d.retries, 0)


def test_device_retry_strategy_round_trip():
    d = Device.from_dict({"node": 1, "retry_strategy": "pause*retry"})
    assert_equal(d.retry_strategy, "pause*retry")


# ---------------------------------------------------------------------------
# Reconnection
# ---------------------------------------------------------------------------


class _OpenFailsTransport(Transport):
    """Always raises on open(); used to simulate a bus that won't connect."""

    async def open(self):
        raise OSError("simulated open failure")

    async def close(self):
        pass

    async def send_receive(self, slave_addr, pdu, timeout_ms=None):
        raise AssertionError("should never be called")


def _bus_for(devices):
    return Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "pause_after_error": 0.05,  # short backoff so the test is fast
                "devices": devices,
            }
        ]
    )


async def test_collector_reconnects_after_open_failure():
    import asyncio

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "d1",
                "type": "ION",
                "polling_interval": 0.05,
                "timeout": 1.0,
                "retries": 0,
            },
        ]
    )
    reg = _make_registry()

    # First two opens fail; the third (and onwards) succeed.
    factory_calls = [0]
    transports = []

    def factory(url):
        factory_calls[0] += 1
        if factory_calls[0] <= 2:
            t = _OpenFailsTransport()
        else:
            t = _StubTransport(b"\x04\x00\x0a\xff\xff")
        transports.append(t)
        return t

    open_errors = []
    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=factory,
        driver_registry=reg,
        on_reading=lambda d, f, v: readings.append(v),
        on_error=lambda d, f, e: open_errors.append(e) if d is None else None,
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.4)
    await collector.stop()

    # Two failed opens, then a working transport.
    assert_true(factory_calls[0] >= 3)
    assert_equal(len(open_errors), 2)
    assert_true(len(readings) >= 1)


async def test_on_event_silent_when_verbose_zero():
    """Default ``verbose=0`` means the on_event hook never fires."""
    import asyncio

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "d",
                "type": "ION",
                "polling_interval": 0.05,
                "timeout": 0.5,
                "retries": 0,
            },
        ]
    )
    reg = _make_registry()
    transport = _StubTransport(b"\x04\x00\x0a\xff\xff")
    events = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_event=lambda level, msg: events.append((level, msg)),
        # verbose defaults to 0 -- nothing should reach the hook.
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    assert_equal(events, [])


async def test_on_event_emits_lifecycle_at_verbose_one():
    """``verbose=1`` surfaces start, bus open, breaker, recovery, stop."""
    import asyncio

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "flap",
                "type": "ION",
                "polling_interval": 0.01,
                "timeout": 0.05,
                "retries": 0,
                "pause_after_error": 0.05,
            },
        ]
    )
    reg = _make_registry()
    # Fail twice (enough to trip a threshold-of-2 breaker), then succeed.
    transport = _RecoveringTransport(b"\x04\x00\x0a\xff\xff", fail_first=2)
    events = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_event=lambda level, msg: events.append((level, msg)),
        verbose=1,
        tick_ms=5,
        error_threshold=2,  # trip after 2 failures
    )
    await collector.start()
    await asyncio.sleep(0.5)
    await collector.stop()

    msgs = [m for _, m in events]
    blob = "\n".join(msgs)
    # Lifecycle headlines:
    assert_true(any("Collector starting" in m for m in msgs), blob)
    assert_true(any("opening transport" in m for m in msgs), blob)
    assert_true(any("open ok" in m for m in msgs), blob)
    assert_true(any("breaker tripped" in m for m in msgs), blob)
    assert_true(any("recovered, ONLINE" in m for m in msgs), blob)
    assert_true(any("Collector stopping" in m for m in msgs), blob)
    # Every emission carries level 1.
    assert_true(all(level == 1 for level, _ in events), blob)


async def test_on_event_callback_exception_does_not_crash_collector():
    """A buggy hook is best-effort: it must not poison the bus loop."""
    import asyncio

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "d",
                "type": "ION",
                "polling_interval": 0.05,
                "timeout": 0.5,
                "retries": 0,
            },
        ]
    )
    reg = _make_registry()
    transport = _StubTransport(b"\x04\x00\x0a\xff\xff")

    def boom(level, msg):
        raise RuntimeError("hook is broken")

    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_reading=lambda d, f, v: readings.append(v),
        on_event=boom,
        verbose=1,
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.15)
    await collector.stop()

    # The hook raised on every event, but the collector still polled.
    assert_true(len(readings) >= 1)


async def test_collector_handles_transport_factory_exception():
    """A bad bus URL must not kill the Collector task.

    Regression: before the fix, a ``transport_factory`` that raised was
    propagated out of ``_run_bus`` as an unhandled task exception. Now the
    error flows through ``on_error`` and the bus backs off + retries.
    """
    import asyncio

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "d1",
                "type": "ION",
                "polling_interval": 0.05,
                "timeout": 1.0,
                "retries": 0,
            },
        ]
    )
    reg = _make_registry()

    factory_calls = [0]

    def factory(url):
        factory_calls[0] += 1
        if factory_calls[0] <= 2:
            raise ValueError("bad URL: " + url)
        return _StubTransport(b"\x04\x00\x0a\xff\xff")

    errors = []
    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=factory,
        driver_registry=reg,
        on_reading=lambda d, f, v: readings.append(v),
        on_error=lambda d, f, e: errors.append(e) if d is None else None,
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.4)
    await collector.stop()

    # Factory raised twice, then succeeded; both failures surfaced via on_error.
    assert_true(factory_calls[0] >= 3)
    assert_equal(len(errors), 2)
    assert_true(all(isinstance(e, ValueError) for e in errors))
    # Metrics bumped ``open_failures`` -- the existing bucket, reused for
    # pre-open factory errors to keep the user-visible surface simple.
    stats = collector.metrics()["buses"]["tcp://stub"]
    assert_true(stats["open_failures"] >= 2)
    assert_true(len(readings) >= 1)


async def test_bus_open_failure_marks_devices_offline():
    """Every device on a bus that fails to open must transition to OFFLINE.

    Regression: before the fix, a device whose bus never opened stayed in
    UNKNOWN forever -- no state-change event fired and operators couldn't
    tell from on_state_change alone that the device was unreachable. The
    bus-level on_error fires for the transport failure, but the per-device
    state-change channel must also signal it.
    """
    import asyncio

    topo = _bus_for(
        [
            {"node": 1, "name": "d1", "type": "ION", "polling_interval": 0.05, "timeout": 1.0},
            {"node": 2, "name": "d2", "type": "ION", "polling_interval": 0.05, "timeout": 1.0},
        ]
    )
    reg = _make_registry()

    def factory(url):
        raise ValueError("bus is down: " + url)

    transitions = []
    collector = Collector(
        topology=topo,
        transport_factory=factory,
        driver_registry=reg,
        on_state_change=lambda d, old, new: transitions.append((d.name, old, new)),
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.2)
    await collector.stop()

    # Both devices got exactly one UNKNOWN -> OFFLINE transition. Repeat
    # bus-open failures don't re-fire (transition_state is a no-op when
    # state is already OFFLINE) so no flapping.
    transitioned = {name for name, _o, _n in transitions}
    assert_equal(transitioned, {"d1", "d2"})
    for _name, old, new in transitions:
        assert_equal(old, CommState.UNKNOWN)
        assert_equal(new, CommState.OFFLINE)


async def test_bus_transport_open_failure_marks_devices_offline():
    """Same as the factory-failure case but the failure is in transport.open()."""
    import asyncio

    topo = _bus_for(
        [
            {"node": 1, "name": "d1", "type": "ION", "polling_interval": 0.05, "timeout": 1.0},
        ]
    )
    reg = _make_registry()

    class _OpenFails(Transport):
        async def open(self):
            raise ConnectionRefusedError("nope")

        async def close(self):
            pass

        async def send_receive(self, slave_addr, pdu, timeout_ms=None):
            return b""

    transitions = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: _OpenFails(),
        driver_registry=reg,
        on_state_change=lambda d, old, new: transitions.append((d.name, old, new)),
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.2)
    await collector.stop()

    assert_true(len(transitions) >= 1)
    name, old, new = transitions[0]
    assert_equal(name, "d1")
    assert_equal(old, CommState.UNKNOWN)
    assert_equal(new, CommState.OFFLINE)


class _DiesAfterTransport(Transport):
    """Works for ``ok_calls`` calls, then raises ModbusConnectionError forever."""

    def __init__(self, response_pdu, ok_calls):
        self.response_pdu = response_pdu
        self.ok_calls = ok_calls
        self.send_count = 0
        self.close_count = 0

    async def open(self):
        pass

    async def close(self):
        self.close_count += 1

    async def send_receive(self, slave_addr, pdu, timeout_ms=None):
        self.send_count += 1
        if self.send_count > self.ok_calls:
            raise ModbusConnectionError("simulated peer hangup")
        return self.response_pdu


async def test_collector_reconnects_after_connection_lost_mid_poll():
    import asyncio

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "d1",
                "type": "ION",
                "polling_interval": 0.05,
                "timeout": 1.0,
                "retries": 0,
            },
        ]
    )
    reg = _make_registry()

    transports = []

    def factory(url):
        # First transport handles a couple of polls then "dies"; later
        # transports succeed normally.
        first = not transports
        t = _DiesAfterTransport(
            b"\x04\x00\x0a\xff\xff",
            ok_calls=2 if first else 999,
        )
        transports.append(t)
        return t

    bus_errors = []
    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=factory,
        driver_registry=reg,
        on_reading=lambda d, f, v: readings.append(v),
        on_error=lambda d, f, e: bus_errors.append(e) if d is None else None,
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.4)
    await collector.stop()

    assert_true(len(transports) >= 2)  # at least one reconnect happened
    assert_true(transports[0].close_count >= 1)
    # The bus loop reported the connection-level fault.
    assert_true(any(isinstance(e, ModbusConnectionError) for e in bus_errors))
    # And after the reconnect the collector resumed producing readings.
    assert_true(len(readings) >= 3)


# ---------------------------------------------------------------------------
# Circuit breaker
# ---------------------------------------------------------------------------


class _AlwaysTimeoutTransport(Transport):
    def __init__(self):
        self.send_count = 0

    async def open(self):
        pass

    async def close(self):
        pass

    async def send_receive(self, slave_addr, pdu, timeout_ms=None):
        self.send_count += 1
        raise ModbusTimeoutError("no response")


async def test_circuit_breaker_trips_after_threshold_and_holds_device():
    import asyncio

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "broken",
                "type": "ION",
                "polling_interval": 0.01,
                "timeout": 0.05,
                "retries": 0,
            },
        ]
    )
    reg = _make_registry()
    transport = _AlwaysTimeoutTransport()

    errors = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_error=lambda d, f, e: errors.append(e),
        tick_ms=5,
        error_threshold=3,
        error_skip_seconds=10.0,  # long, so we observe the freeze
    )
    await collector.start()
    await asyncio.sleep(0.3)
    await collector.stop()

    # Before the breaker trips: exactly `error_threshold` failed sends.
    # After it trips, polling for that device is suspended for 10s, well
    # past the 0.3s test window. So total sends should equal threshold.
    assert_equal(transport.send_count, 3)
    assert_equal(len(errors), 3)


async def test_breaker_cooldown_uses_device_pause_after_error_zero_means_immediate():
    """``device.pause_after_error: 0`` ⇒ breaker trips but cooldown is zero.

    The collector still transitions the device to OFFLINE after
    ``error_threshold`` consecutive failures, but it doesn't park the
    device for ``error_skip_seconds`` -- the very next poll cycle tries
    again. This is how a bench test with ``polling_interval=0.001`` keeps
    hammering even after the threshold is crossed.
    """
    import asyncio

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "broken",
                "type": "ION",
                "polling_interval": 0.01,
                "timeout": 0.02,
                "retries": 0,
                "pause_after_error": 0,
            },  # explicit 0 -> override Collector default
        ]
    )
    reg = _make_registry()
    transport = _AlwaysTimeoutTransport()

    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        tick_ms=5,
        error_threshold=3,
        error_skip_seconds=10.0,  # would freeze for 10s if it were obeyed
    )
    await collector.start()
    await asyncio.sleep(0.2)
    await collector.stop()

    # Without the device override, send_count would equal error_threshold (3).
    # With pause_after_error=0, the breaker trips but the cooldown is zero,
    # so polling resumes every cycle -- many more than 3 sends in 0.2s.
    assert_true(
        transport.send_count > 5, "expected continuous polling, got {}".format(transport.send_count)
    )


async def test_breaker_cooldown_uses_device_pause_after_error_when_set():
    """A non-zero ``device.pause_after_error`` overrides ``error_skip_seconds``.

    Cooldown lives in the topology, not in collector construction.
    """
    import asyncio

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "broken",
                "type": "ION",
                "polling_interval": 0.01,
                "timeout": 0.02,
                "retries": 0,
                "pause_after_error": 10.0,
            },  # long enough to exceed test window
        ]
    )
    reg = _make_registry()
    transport = _AlwaysTimeoutTransport()

    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        tick_ms=5,
        error_threshold=3,
        error_skip_seconds=0.05,  # would unfreeze fast if it were obeyed
    )
    await collector.start()
    await asyncio.sleep(0.3)
    await collector.stop()

    # With device.pause_after_error=10 winning over error_skip_seconds=0.05,
    # the breaker freezes for the whole 0.3s window: exactly threshold sends.
    assert_equal(transport.send_count, 3)


class _RecoveringTransport(Transport):
    """Fails ``fail_first`` times then succeeds forever."""

    def __init__(self, response_pdu, fail_first):
        self.response_pdu = response_pdu
        self.fail_first = fail_first
        self.send_count = 0

    async def open(self):
        pass

    async def close(self):
        pass

    async def send_receive(self, slave_addr, pdu, timeout_ms=None):
        self.send_count += 1
        if self.send_count <= self.fail_first:
            raise ModbusTimeoutError("transient")
        return self.response_pdu


async def test_circuit_breaker_resets_on_success():
    import asyncio

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "flap",
                "type": "ION",
                "polling_interval": 0.01,
                "timeout": 0.05,
                "retries": 0,
            },
        ]
    )
    reg = _make_registry()
    # Fail twice, then succeed. Threshold is 5 so the breaker never trips.
    transport = _RecoveringTransport(b"\x04\x00\x0a\xff\xff", fail_first=2)

    readings = []
    errors = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_reading=lambda d, f, v: readings.append(v),
        on_error=lambda d, f, e: errors.append(e),
        tick_ms=5,
        error_threshold=5,
    )
    await collector.start()
    await asyncio.sleep(0.2)
    await collector.stop()

    assert_equal(len(errors), 2)  # exactly the 2 transient failures
    assert_true(len(readings) >= 1)  # then success(es)


# ---------------------------------------------------------------------------
# Retries semantics
# ---------------------------------------------------------------------------


class _CountingTimeoutTransport(Transport):
    def __init__(self):
        self.send_count = 0

    async def open(self):
        pass

    async def close(self):
        pass

    async def send_receive(self, slave_addr, pdu, timeout_ms=None):
        self.send_count += 1
        raise ModbusTimeoutError("nope")


class _RecordingTransport(Transport):
    """Returns ``response_pdu`` on every call, and records each
    ``(wire_start, quantity)`` that the client asked for (extracted from the
    outbound PDU). Lets us assert the collector applied the driver offset.
    """

    def __init__(self, response_pdu):
        self.response_pdu = response_pdu
        self.reads = []  # list of (wire_start, quantity)

    async def open(self):
        pass

    async def close(self):
        pass

    async def send_receive(self, slave_addr, pdu, timeout_ms=None):
        # PDU for FC3/FC4 is: fc(1) + start(2) + qty(2)
        if len(pdu) >= 5 and pdu[0] in (3, 4):
            wire_start = (pdu[1] << 8) | pdu[2]
            qty = (pdu[3] << 8) | pdu[4]
            self.reads.append((wire_start, qty))
        return self.response_pdu


async def test_driver_offset_shifts_wire_read_but_not_decode_index():
    import asyncio

    # Driver declares frame start 150 with offset 1. Map "v" is at declaration
    # register 168 (idx=18 within the frame). We expect:
    #   * the collector to read wire starting at 149,
    #   * the decode to still slice at idx 18.
    drv = ModbusDriver(
        name="OFFSETTED",
        offset=1,
        frames=[
            Frame(
                name="f",
                function=3,
                start_register=150,
                register_count=20,
                maps=[Map(register=168, format="uint16", name="v")],
            )
        ],
    )
    reg = DriverRegistry()
    reg.register(drv)

    # Build a response whose 20 registers are [0, 1, 2, ..., 19]. decode at
    # idx 18 should therefore yield 18.
    import struct

    body = struct.pack(">B" + "H" * 20, 40, *range(20))
    transport = _RecordingTransport(response_pdu=body)

    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d1",
                        "type": "OFFSETTED",
                        "polling_interval": 10.0,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )

    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_reading=lambda d, f, values: readings.append(values),
        tick_ms=5,
        error_threshold=0,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    assert_true(len(transport.reads) >= 1)
    wire_start, qty = transport.reads[0]
    assert_equal(wire_start, 149)  # 150 - 1 offset
    assert_equal(qty, 20)
    # And decode picked the right slot -- idx = 168 - 150 = 18 -> value 18.
    assert_true(len(readings) >= 1)
    assert_equal(readings[0], {"v": 18})


async def test_driver_offset_zero_reads_at_declared_start():
    import asyncio

    drv = ModbusDriver(
        name="NOOFFSET",
        offset=0,
        frames=[
            Frame(
                name="f",
                function=3,
                start_register=100,
                register_count=2,
                maps=[Map(register=100, format="uint16", name="v")],
            )
        ],
    )
    reg = DriverRegistry()
    reg.register(drv)
    import struct

    body = struct.pack(">BHH", 4, 0x0042, 0)
    transport = _RecordingTransport(response_pdu=body)

    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "NOOFFSET",
                        "polling_interval": 10.0,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )
    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_reading=lambda d, f, values: readings.append(values),
        tick_ms=5,
        error_threshold=0,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    wire_start, _ = transport.reads[0]
    assert_equal(wire_start, 100)
    assert_equal(readings[0], {"v": 0x0042})


async def test_fc1_read_coils_dispatches_and_returns_ints():
    # FC 1 frames go through ``read_coils`` and surface as 0/1 ints so
    # ``format: uint16`` bit maps decode without a special path. This is
    # the WAVESHARE-RELAY shape -- one bool per coil, one map per bit.
    import asyncio

    drv = ModbusDriver(
        name="COILS",
        offset=0,
        frames=[
            Frame(
                name="relays",
                function=1,
                start_register=0,
                register_count=4,
                maps=[
                    Map(register=0, format="uint16", name="r0"),
                    Map(register=1, format="uint16", name="r1"),
                    Map(register=2, format="uint16", name="r2"),
                    Map(register=3, format="uint16", name="r3"),
                ],
            )
        ],
    )
    reg = DriverRegistry()
    reg.register(drv)

    # 4 coils with bits [1, 0, 1, 1] -> 0b00001101 -> 0x0D, byte_count = 1.
    transport = _RecordingTransport(response_pdu=bytes([1, 0x0D]))

    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "COILS",
                        "polling_interval": 10.0,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )
    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_reading=lambda d, f, values: readings.append(values),
        tick_ms=5,
        error_threshold=0,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    assert_true(len(readings) >= 1)
    assert_equal(readings[0], {"r0": 1, "r1": 0, "r2": 1, "r3": 1})


async def test_fc2_read_discrete_inputs_dispatches_and_returns_ints():
    # FC 2 mirrors FC 1. Regression guard for the WAVESHARE-8I-8O "Inputs"
    # frame -- shipped configs use function 2 and must round-trip as 0/1.
    import asyncio

    drv = ModbusDriver(
        name="DI",
        offset=0,
        frames=[
            Frame(
                name="inputs",
                function=2,
                start_register=0,
                register_count=2,
                maps=[
                    Map(register=0, format="uint16", name="i0"),
                    Map(register=1, format="uint16", name="i1"),
                ],
            )
        ],
    )
    reg = DriverRegistry()
    reg.register(drv)

    # 2 inputs with bits [0, 1] -> 0b00000010 -> 0x02, byte_count = 1.
    transport = _RecordingTransport(response_pdu=bytes([1, 0x02]))

    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "DI",
                        "polling_interval": 10.0,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )
    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_reading=lambda d, f, values: readings.append(values),
        tick_ms=5,
        error_threshold=0,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    assert_true(len(readings) >= 1)
    assert_equal(readings[0], {"i0": 0, "i1": 1})


async def test_driver_offset_producing_negative_wire_start_reported_via_on_error():
    import asyncio

    drv = ModbusDriver(
        name="BADOFFSET",
        offset=200,  # greater than start_register -> negative wire start
        frames=[
            Frame(
                name="f",
                function=3,
                start_register=100,
                register_count=2,
                maps=[Map(register=100, format="uint16", name="v")],
            )
        ],
    )
    reg = DriverRegistry()
    reg.register(drv)
    import struct

    body = struct.pack(">BHH", 4, 0, 0)
    transport = _RecordingTransport(response_pdu=body)
    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "BADOFFSET",
                        "polling_interval": 10.0,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )
    errors = []
    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_reading=lambda d, f, values: readings.append(values),
        on_error=lambda d, f, exc: errors.append(exc),
        tick_ms=5,
        error_threshold=0,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    # No wire read should have happened, and an error should be surfaced.
    assert_equal(transport.reads, [])
    assert_equal(readings, [])
    assert_true(any(isinstance(e, ValueError) for e in errors))


async def test_collector_feeds_device_vars_as_topo_to_expressions():
    import asyncio

    # Map with scale expression referencing topo.get('tp', 1).
    drv = ModbusDriver(
        name="D",
        offset=0,
        frames=[
            Frame(
                name="f",
                function=3,
                start_register=0,
                register_count=1,
                maps=[
                    Map(register=0, format="uint16", name="raw", scale="value * topo.get('tp', 1)")
                ],
            )
        ],
    )
    reg = DriverRegistry()
    reg.register(drv)
    import struct

    body = struct.pack(">BH", 2, 10)  # byte_count + one register value 10
    transport = _RecordingTransport(response_pdu=body)

    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "D",
                        "polling_interval": 10.0,
                        "timeout": 1.0,
                        "retries": 0,
                        "vars": {"tp": 7},
                    }
                ],
            }
        ]
    )

    readings = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_reading=lambda d, f, values: readings.append(values),
        tick_ms=5,
        error_threshold=0,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    # scale = value(10) * topo.tp(7) = 70
    assert_true(len(readings) >= 1)
    assert_equal(readings[0], {"raw": 70})


async def test_collector_skips_frame_when_disabled_expression_becomes_truthy():
    import asyncio

    # First frame populates kwh_index; second frame's disabled expression
    # skips itself once that value is non-zero.
    drv = ModbusDriver(
        name="D",
        offset=0,
        frames=[
            Frame(
                name="primary",
                function=3,
                start_register=0,
                register_count=1,
                maps=[Map(register=0, format="uint16", name="kwh_index")],
            ),
            Frame(
                name="backup",
                function=3,
                start_register=10,
                register_count=1,
                maps=[Map(register=10, format="uint16", name="kwh_index")],
                disabled="1 if @kwh_index > 0 else 0",
            ),
        ],
    )
    reg = DriverRegistry()
    reg.register(drv)
    import struct

    # Primary returns 42 (non-zero kwh_index). Backup should never be polled.
    transport = _RecordingTransport(response_pdu=struct.pack(">BH", 2, 42))

    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "D",
                        "polling_interval": 10.0,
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
        tick_ms=5,
        error_threshold=0,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    # Exactly one wire read (primary). Backup was skipped because the
    # expression evaluated truthy after the primary populated kwh_index.
    assert_equal(len(transport.reads), 1)
    assert_equal(transport.reads[0][0], 0)  # wire_start = primary's 0


async def test_device_deny_list_suppresses_persist():
    import asyncio

    drv = ModbusDriver(
        name="D",
        offset=0,
        frames=[
            Frame(
                name="f",
                function=3,
                start_register=0,
                register_count=2,
                maps=[
                    Map(register=0, format="uint16", name="keep", persist="always"),
                    Map(register=1, format="uint16", name="drop", persist="always"),
                ],
            )
        ],
    )
    reg = DriverRegistry()
    reg.register(drv)
    import struct

    transport = _RecordingTransport(
        response_pdu=struct.pack(">BHH", 4, 111, 222),
    )
    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "D",
                        "polling_interval": 10.0,
                        "timeout": 1.0,
                        "retries": 0,
                        "deny": ["drop"],
                    }
                ],
            }
        ]
    )
    persisted = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_persist=lambda d, f, entries, ts: [
            persisted.append((m.name, v)) for (m, v, _ts, _r) in entries
        ],
        tick_ms=5,
        error_threshold=0,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    names = [n for n, _ in persisted]
    assert_true("keep" in names)
    assert_true("drop" not in names)


async def test_metrics_record_polls_frames_and_writes():
    import asyncio

    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "ION",
                        "polling_interval": 0.01,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )
    reg = _make_registry()
    transport = _StubTransport(b"\x04\x00\x0a\xff\xff")
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    m = collector.metrics()
    # Bus counters: at least 1 open, no open failures.
    bus = m["buses"]["tcp://stub"]
    assert_true(bus["opens"] >= 1)
    assert_equal(bus["open_failures"], 0)
    # Device counters: some polls and successes, no errors.
    dev = m["devices"]["d"]
    assert_true(dev["polls"] >= 1)
    assert_true(dev["successes"] >= 1)
    assert_equal(dev["errors"], 0)
    # State transitions: UNKNOWN -> ONLINE = 1.
    assert_equal(dev["state_transitions"], 1)
    # Frame counters: at least one read of "block".
    fr = m["frames"]["d.block"]
    assert_true(fr["reads"] >= 1)
    # Writes: none submitted in this test.
    assert_equal(m["writes"]["submitted"], 0)


async def test_metrics_records_write_ok_and_failed():
    import asyncio

    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "ION",
                        "polling_interval": 0.1,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )
    reg = _make_registry()
    transport = _WriteRecordingTransport()
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        tick_ms=5,
    )
    await collector.start()
    device = topo.buses[0].devices[0]
    ok_fut = collector.submit_write(device, 6, 0x10, 42)
    await asyncio.wait_for(ok_fut, timeout=1.0)
    # Unsupported FC triggers the failed path.
    bad_fut = collector.submit_write(device, 99, 0, 0)
    try:
        await asyncio.wait_for(bad_fut, timeout=1.0)
    except Exception:
        pass
    await collector.stop()

    m = collector.metrics()["writes"]
    assert_equal(m["submitted"], 2)
    assert_equal(m["ok"], 1)
    assert_equal(m["failed"], 1)


class _WriteRecordingTransport(Transport):
    """Records every write operation and returns a canned OK echo."""

    def __init__(self):
        self.writes = []
        self.reads = []

    async def open(self):
        pass

    async def close(self):
        pass

    async def send_receive(self, slave_addr, pdu, timeout_ms=None):
        fc = pdu[0]
        if fc in (3, 4):
            # Pretend holding-register read: byte_count=2, one register value
            import struct

            self.reads.append((slave_addr, bytes(pdu)))
            return struct.pack(">BH", 2, 0x0042)
        # Write: echo the address + value/qty unchanged.
        self.writes.append((slave_addr, bytes(pdu)))
        if fc == 5:  # write_single_coil
            return bytes(pdu[1:5])
        if fc == 6:  # write_single_register
            return bytes(pdu[1:5])
        if fc == 15:  # write_multiple_coils
            return bytes(pdu[1:5])
        if fc == 16:  # write_multiple_registers
            return bytes(pdu[1:5])
        raise NotImplementedError(fc)


async def test_submit_write_executes_between_polls_and_resolves_future():
    import asyncio

    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "pause_after_error": 0.05,
                "devices": [
                    {
                        "node": 7,
                        "name": "d",
                        "type": "ION",
                        "polling_interval": 0.05,
                        "timeout": 1.0,
                        "retries": 0,
                    },
                ],
            }
        ]
    )
    reg = _make_registry()
    transport = _WriteRecordingTransport()

    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        tick_ms=5,
    )
    await collector.start()
    device = topo.buses[0].devices[0]
    # Submit a write_single_register.
    fut = collector.submit_write(device, function_code=6, register=0x10, value=0x1234)
    result = await asyncio.wait_for(fut, timeout=1.0)
    await collector.stop()

    assert_equal(result, True)
    # Wire frame was emitted exactly once with slave=7 and fc=6.
    assert_true(len(transport.writes) == 1)
    slave, pdu = transport.writes[0]
    assert_equal(slave, 7)
    assert_equal(pdu[0], 6)


async def test_submit_write_rejects_unknown_device():
    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "ION",
                        "polling_interval": 1.0,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )
    reg = _make_registry()
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: _WriteRecordingTransport(),
        driver_registry=reg,
        tick_ms=5,
    )
    await collector.start()
    stranger = Device(node=99, name="not-in-topology", type="ION")
    raised = False
    try:
        collector.submit_write(stranger, 6, 0, 0)
    except ValueError:
        raised = True
    await collector.stop()
    assert_true(raised)


async def test_submit_write_supports_all_four_write_function_codes():
    import asyncio

    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "ION",
                        "polling_interval": 0.05,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )
    reg = _make_registry()
    transport = _WriteRecordingTransport()
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        tick_ms=5,
    )
    await collector.start()
    device = topo.buses[0].devices[0]

    futs = [
        collector.submit_write(device, 5, 10, True),
        collector.submit_write(device, 6, 11, 42),
        collector.submit_write(device, 15, 12, [True, False, True]),
        collector.submit_write(device, 16, 13, [100, 200]),
    ]
    results = await asyncio.gather(*futs)
    await collector.stop()

    assert_equal(results, [True, True, True, True])
    fcs = [pdu[0] for _, pdu in transport.writes]
    assert_true(5 in fcs and 6 in fcs and 15 in fcs and 16 in fcs)


def test_comm_state_constants_have_expected_values():
    assert_equal(CommState.UNKNOWN, 0)
    assert_equal(CommState.ONLINE, 1)
    assert_equal(CommState.OFFLINE, 2)
    assert_equal(comm_state_name(CommState.ONLINE), "ONLINE")
    assert_equal(comm_state_name(CommState.OFFLINE), "OFFLINE")
    assert_equal(comm_state_name(99), "STATE(99)")


async def test_on_state_change_fires_unknown_to_online_on_first_success():
    import asyncio

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "d",
                "type": "ION",
                "polling_interval": 0.01,
                "timeout": 1.0,
                "retries": 0,
            },
        ]
    )
    reg = _make_registry()
    transport = _StubTransport(b"\x04\x00\x0a\xff\xff")

    events = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_state_change=lambda d, old, new: events.append((d.name, old, new)),
        tick_ms=5,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    # First transition should be UNKNOWN -> ONLINE.
    assert_true(len(events) >= 1)
    name, old, new = events[0]
    assert_equal(name, "d")
    assert_equal(old, CommState.UNKNOWN)
    assert_equal(new, CommState.ONLINE)
    # Subsequent successful polls must NOT re-fire (already ONLINE).
    assert_equal(len(events), 1)


async def test_on_state_change_fires_online_to_offline_after_threshold():
    import asyncio

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "d",
                "type": "ION",
                "polling_interval": 0.01,
                "timeout": 0.05,
                "retries": 0,
            },
        ]
    )
    reg = _make_registry()
    transport = _AlwaysTimeoutTransport()

    events = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_state_change=lambda d, old, new: events.append((old, new)),
        tick_ms=5,
        error_threshold=3,
        error_skip_seconds=10.0,
    )
    await collector.start()
    await asyncio.sleep(0.3)
    await collector.stop()

    # UNKNOWN -> OFFLINE after 3 consecutive timeouts (no ONLINE in between
    # because every poll failed from the start).
    assert_true(any(new == CommState.OFFLINE for _, new in events))
    # The OFFLINE transition happens exactly once per trip.
    offline_transitions = [e for e in events if e[1] == CommState.OFFLINE]
    assert_equal(len(offline_transitions), 1)


async def test_on_state_change_fires_offline_to_online_on_recovery():
    import asyncio

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "d",
                "type": "ION",
                "polling_interval": 0.01,
                "timeout": 0.05,
                "retries": 0,
            },
        ]
    )
    reg = _make_registry()
    # Fail first 4 attempts then succeed forever. Threshold=3 -> OFFLINE after
    # 3 failures. Circuit breaker skip is 0.05s so it retries quickly; 4th
    # attempt fails (not quite enough fails to hit threshold twice cleanly),
    # then all subsequent attempts succeed -> ONLINE.
    transport = _RecoveringTransport(b"\x04\x00\x0a\xff\xff", fail_first=4)

    events = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_state_change=lambda d, old, new: events.append((old, new)),
        tick_ms=5,
        error_threshold=3,
        error_skip_seconds=0.05,
    )
    await collector.start()
    await asyncio.sleep(0.3)
    await collector.stop()

    new_states = [new for _, new in events]
    # Expect at least OFFLINE and ONLINE to appear in sequence.
    assert_true(CommState.OFFLINE in new_states)
    assert_true(CommState.ONLINE in new_states)
    # ONLINE comes after OFFLINE somewhere in the sequence.
    assert_true(new_states.index(CommState.ONLINE) > new_states.index(CommState.OFFLINE))


async def test_map_min_max_filter_suppresses_out_of_range_persist():
    import asyncio

    drv = ModbusDriver(
        name="D",
        offset=0,
        frames=[
            Frame(
                name="f",
                function=3,
                start_register=0,
                register_count=1,
                maps=[
                    Map(
                        register=0,
                        format="uint16",
                        name="v",
                        persist="always",
                        minimum=50,
                        maximum=100,
                    )
                ],
            )
        ],
    )
    reg = DriverRegistry()
    reg.register(drv)
    import struct

    # Value 10 is below minimum -> should be suppressed.
    transport = _RecordingTransport(response_pdu=struct.pack(">BH", 2, 10))
    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "D",
                        "polling_interval": 10.0,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )
    persisted = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_persist=lambda d, f, entries, ts: [persisted.append(v) for (m, v, _ts, _r) in entries],
        tick_ms=5,
        error_threshold=0,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    assert_equal(persisted, [])


async def test_on_raw_registers_fires_before_decode_with_full_list():
    import asyncio

    drv = ModbusDriver(
        name="RAW",
        offset=0,
        frames=[
            Frame(
                name="f",
                function=3,
                start_register=0,
                register_count=3,
                maps=[Map(register=0, format="uint16", name="v")],
            )
        ],
    )
    reg = DriverRegistry()
    reg.register(drv)
    import struct

    body = struct.pack(">BHHH", 6, 0x1111, 0x2222, 0x3333)
    transport = _RecordingTransport(response_pdu=body)
    topo = Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {
                        "node": 1,
                        "name": "d",
                        "type": "RAW",
                        "polling_interval": 10.0,
                        "timeout": 1.0,
                        "retries": 0,
                    }
                ],
            }
        ]
    )
    raw_events = []
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        on_raw_registers=lambda d, f, regs: raw_events.append(list(regs)),
        tick_ms=5,
        error_threshold=0,
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    assert_true(len(raw_events) >= 1)
    assert_equal(raw_events[0], [0x1111, 0x2222, 0x3333])


async def test_retries_n_means_n_plus_one_attempts():
    import asyncio

    # device.retries=2 -> 3 attempts per frame read.
    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "d",
                "type": "ION",
                "polling_interval": 10.0,  # only one poll cycle in test window
                "timeout": 0.05,
                "retries": 2,
                "pause_after_error": 0.0,
            },
        ]
    )
    reg = _make_registry()
    transport = _CountingTimeoutTransport()
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        tick_ms=5,
        error_threshold=0,  # disable breaker so it doesn't interfere
    )
    await collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    assert_equal(transport.send_count, 3)


async def test_pause_after_error_skipped_after_last_attempt():
    """``pause_after_error`` is the inter-retry gap, not a trailing penalty.

    Regression: previously the pause was applied even after the final
    attempt, padding every device timeout with one extra ``pause_after_error``
    of dead time before the error was reported. With timeout=20ms,
    pause=80ms, retries=2 (3 attempts):

        before fix: 3*20 + 3*80 = 300ms
        after  fix: 3*20 + 2*80 = 220ms

    Assert under the old upper bound to catch the regression.
    """
    import asyncio

    from mpmodbus._compat import ticks_diff, ticks_ms

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "d",
                "type": "ION",
                "polling_interval": 10.0,  # only one poll cycle in window
                "timeout": 0.02,
                "retries": 2,
                "pause_after_error": 0.08,
            },
        ]
    )
    reg = _make_registry()
    transport = _CountingTimeoutTransport()
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        tick_ms=5,
        error_threshold=0,
    )
    await collector.start()
    # ``time.monotonic()`` doesn't exist on MicroPython; the dual-runtime
    # idiom is ``ticks_ms`` + ``ticks_diff``. Same precision, both ports.
    t0 = ticks_ms()
    # Generous window -- we just need the device's first poll to finish.
    while transport.send_count < 3 and ticks_diff(ticks_ms(), t0) < 1000:
        await asyncio.sleep(0.01)
    elapsed = ticks_diff(ticks_ms(), t0) / 1000.0
    await collector.stop()

    assert_equal(transport.send_count, 3)
    # 220 ms is the new ceiling; 300 ms was the old bug. Use 280 ms as a
    # tolerant cutoff that still rejects the regression.
    assert_true(elapsed < 0.28, "expected <0.28s, got {:.3f}s".format(elapsed))


def _make_two_frame_registry():
    """Driver with two frames; lets us assert frame-skip-on-failure."""
    drv = ModbusDriver(
        name="ION",
        frames=[
            Frame(
                name="A",
                function=3,
                start_register=0,
                register_count=2,
                maps=[Map(register=0, format="uint16", name="v")],
            ),
            Frame(
                name="B",
                function=3,
                start_register=10,
                register_count=2,
                maps=[Map(register=10, format="uint16", name="w")],
            ),
        ],
    )
    reg = DriverRegistry()
    reg.register(drv)
    return reg


async def test_failed_frame_skips_remaining_frames_for_this_cycle():
    """A read failure aborts the rest of the device's frames for the cycle.

    The collector treats one frame's all-retries-exhausted failure as a
    signal that the device is unreachable: poll the rest of its frames in
    the next cycle, not now. Otherwise an offline meter racks up
    ``n_frames * retries * timeout`` of dead time per poll.
    """
    import asyncio

    topo = _bus_for(
        [
            {
                "node": 1,
                "name": "d",
                "type": "ION",
                "polling_interval": 10.0,
                "timeout": 0.02,
                "retries": 1,
                "pause_after_error": 0.0,
            },
        ]
    )
    reg = _make_two_frame_registry()
    transport = _CountingTimeoutTransport()
    collector = Collector(
        topology=topo,
        transport_factory=lambda url: transport,
        driver_registry=reg,
        tick_ms=5,
        error_threshold=0,
    )
    await collector.start()
    await asyncio.sleep(0.2)
    await collector.stop()

    # retries=1 -> 2 attempts on frame A, then we bail and never touch frame B.
    # Pre-fix this would be 2 frames * 2 attempts = 4.
    assert_equal(transport.send_count, 2)
