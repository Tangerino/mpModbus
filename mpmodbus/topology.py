"""Topology: the "super power" layer.

A topology describes a tree of *buses* (physical or virtual transports), each
hosting one or more *devices*, each driven by a *driver*. The :class:`Collector`
turns that static description into running async tasks that periodically poll
each device, dispatch reads to the right transport, and emit decoded values via
a callback. This is the "dynamic data collection" piece referenced in CLAUDE.md.

Transports are not constructed by the topology itself; instead the caller
supplies a ``transport_factory(bus_url) -> Transport`` so the topology stays
testable and decoupled from concrete I/O.

The collector is built to keep running through real-world failures:

* If the bus transport can't be opened (or dies mid-poll), the bus task pauses
  for ``bus.pause_after_error`` seconds, asks the factory for a fresh
  transport, and reopens.
* If a device returns errors repeatedly, a per-device circuit breaker stops
  polling it for ``error_skip_seconds`` so the bus isn't hammered. A single
  successful read resets the breaker.
"""

from ._compat import sleep_ms, ticks_diff, ticks_ms
from .aggregation import make_accumulator
from .client import ModbusClient
from .driver import Persist
from .exceptions import ModbusConnectionError
from .expression import eval_expression

# Note: earlier revisions used an ``asyncio.Future``-like shim for
# ``submit_write``. That broke on some MicroPython asyncio ports which
# expect awaitables to be iterable (``yield from``-compatible). We now use
# a plain ``asyncio.Event`` carried in the request dict, and return a real
# coroutine (see ``_await_request``). Works natively on both CPython and
# MicroPython 1.21+.

# ---------------------------------------------------------------------------
# Static data model
# ---------------------------------------------------------------------------


class Device:
    """A single Modbus slave reachable on its bus.

    ``retries`` is the number of *additional* attempts on top of the first; a
    device with ``retries=2`` makes up to 3 attempts per frame read.
    """

    def __init__(
        self,
        node: int,
        name=None,
        type=None,
        enabled: bool = True,
        polling_interval: float = 1.0,
        timeout: float = 3.0,
        retries: int = 0,
        pause: float = 0.0,
        pause_after_error=None,
        attributes=None,
        verbose: bool = False,
        token=None,
        retry_strategy=None,
        vars=None,
        deny=None,
    ):
        self.node = node
        self.name = name
        self.type = type  # driver name, looked up at runtime
        self.enabled = bool(enabled)
        self.polling_interval = float(polling_interval)
        self.timeout = float(timeout)
        self.retries = int(retries)
        self.pause = float(pause)
        # ``None`` means "use the Collector default" (``error_skip_seconds``
        # for breaker cooldown). An explicit number wins -- including ``0``
        # which lets a device opt into "no breaker pause", retrying every
        # poll cycle as soon as the breaker trips.
        self.pause_after_error = float(pause_after_error) if pause_after_error is not None else None
        self.attributes = attributes
        self.verbose = bool(verbose)
        self.token = token
        self.retry_strategy = retry_strategy
        # Per-device variables surfaced as ``topo`` in expressions (CT ratio,
        # transformer ratio, etc.). Keys are lowercased at lookup time.
        self.vars = dict(vars or {})
        # Names suppressed from on_persist even when their policy would fire.
        self.deny = list(deny or [])

    def __repr__(self) -> str:
        return "Device(node={} name={!r} type={})".format(self.node, self.name, self.type)

    @classmethod
    def from_dict(cls, d: dict):
        return cls(
            node=d.get("node"),
            name=d.get("name"),
            type=d.get("type"),
            enabled=d.get("enabled", True),
            polling_interval=d.get("polling_interval", 1.0),
            timeout=d.get("timeout", 3.0),
            retries=d.get("retries", 0),
            pause=d.get("pause", 0.0),
            pause_after_error=d.get("pause_after_error"),
            attributes=d.get("attributes"),
            verbose=d.get("verbose", False),
            token=d.get("token"),
            retry_strategy=d.get("retry_strategy"),
            vars=d.get("vars"),
            deny=d.get("deny"),
        )


class Bus:
    def __init__(
        self,
        url: str,
        name=None,
        devices=None,
        enabled: bool = True,
        pause_after_error: float = 60.0,
    ):
        self.url = url
        self.name = name or url
        self.devices = list(devices or [])
        self.enabled = bool(enabled)
        self.pause_after_error = float(pause_after_error)

    def __repr__(self) -> str:
        return "Bus({} {} devices)".format(self.name, len(self.devices))

    @classmethod
    def from_dict(cls, d: dict):
        # Unknown JSON keys are silently ignored -- ``ping_timeout`` was a
        # legacy field that never wired through to anything; existing
        # topology JSONs that still set it work unchanged.
        return cls(
            url=d.get("name") or d.get("url"),
            name=d.get("name"),
            devices=[Device.from_dict(x) for x in (d.get("devices") or [])],
            enabled=d.get("enabled", True),
            pause_after_error=d.get("pause_after_error", 60.0),
        )


class Topology:
    def __init__(self, buses=None):
        self.buses = list(buses or [])

    def __repr__(self) -> str:
        return "Topology({} buses)".format(len(self.buses))

    @classmethod
    def from_list(cls, items):
        return cls(buses=[Bus.from_dict(b) for b in items])

    @classmethod
    def from_json(cls, text: str):
        import json

        return cls.from_list(json.loads(text))


# ---------------------------------------------------------------------------
# Driver registry
# ---------------------------------------------------------------------------


class DriverRegistry:
    def __init__(self):
        self._drivers = {}

    def register(self, driver) -> None:
        self._drivers[driver.name] = driver

    def get(self, name: str):
        return self._drivers.get(name)

    def __contains__(self, name):
        return name in self._drivers


# ---------------------------------------------------------------------------
# Polling
# ---------------------------------------------------------------------------


class CommState:
    """Communication states for a device.

    * ``UNKNOWN`` -- never polled yet (initial state).
    * ``ONLINE``  -- last poll succeeded.
    * ``OFFLINE`` -- circuit breaker tripped; device is parked for
      ``error_skip_seconds``.
    """

    UNKNOWN = 0
    ONLINE = 1
    OFFLINE = 2


_COMM_STATE_NAMES = {
    CommState.UNKNOWN: "UNKNOWN",
    CommState.ONLINE: "ONLINE",
    CommState.OFFLINE: "OFFLINE",
}


def comm_state_name(code):
    return _COMM_STATE_NAMES.get(code, "STATE({})".format(code))


class _MapRuntime:
    """Per-map runtime state used by the persist pipeline.

    ``last_persisted_value`` / ``has_persisted`` drive ON_CHANGE.
    ``next_window_end_ts`` drives periodic (``Nm``/``Nh``) policies; it is a
    wall-clock boundary in seconds (snapped to a multiple of the period) and
    None until the first poll initializes it.
    ``accumulator`` is the aggregation accumulator chosen by the map's ``agg``
    code; fed on every read, used as the emitted value on persist.
    """

    __slots__ = ("last_persisted_value", "has_persisted", "next_window_end_ts", "accumulator")

    def __init__(self, map_):
        self.last_persisted_value = None
        self.has_persisted = False
        self.next_window_end_ts = None
        self.accumulator = make_accumulator(map_.agg)


class _DeviceRuntime:
    """Per-device state: last-read values (for expression evaluation) and the
    map-level runtime states keyed by ``Map.name``."""

    __slots__ = ("vars", "maps")

    def __init__(self):
        self.vars = {}
        self.maps = {}

    def map_runtime(self, map_):
        rt = self.maps.get(map_.name)
        if rt is None:
            rt = _MapRuntime(map_)
            self.maps[map_.name] = rt
        return rt


class _DeviceState:
    """Per-device runtime state carried across poll cycles."""

    __slots__ = (
        "device",
        "next_due_ms",
        "consecutive_errors",
        "skip_until_ms",
        "runtime",
        "comm_state",
    )

    def __init__(self, device):
        self.device = device
        self.next_due_ms = ticks_ms()
        self.consecutive_errors = 0
        self.skip_until_ms = 0
        self.runtime = _DeviceRuntime()
        self.comm_state = CommState.UNKNOWN


def _next_wall_clock_boundary(ts, period_s: int) -> int:
    """Return the smallest multiple of ``period_s`` strictly greater than ``ts``.

    Wall-clock aligned so devices polled at different offsets still report
    against the same boundary (14:15:00, 14:30:00, …). Input ``ts`` may be
    fractional; the returned boundary is always an **integer**.

    Returning ``int`` (not ``float``) is critical on MicroPython: at 2026's
    timestamp magnitude (~8e8 since the MP epoch) a single-precision float
    quantises to ~50-second buckets, so a ``float`` boundary lands tens of
    seconds away from the actual wall-clock minute. Integer arithmetic on
    MP is arbitrary-precision (or at least 32-bit, which holds these
    timestamps exactly), so the result lands on the nail.
    """
    period = int(period_s)
    return (int(ts) // period + 1) * period


class Collector:
    """Drives polling for a topology.

    Parameters
    ----------
    topology : Topology
    transport_factory : callable
        ``transport_factory(bus_url) -> Transport``. Called once per bus on
        startup and again whenever the bus needs to reconnect, so the factory
        must return a *fresh* transport each time (don't cache and return the
        same object).
    driver_registry : DriverRegistry
    on_reading : callable, optional
        ``on_reading(device, frame, values_dict)`` after each successful read.
        Unfiltered: fires every poll for every decoded frame. Useful for live
        dashboards and debugging.
    on_raw_registers : callable, optional
        ``on_raw_registers(device, frame, registers)`` fires **before**
        decoding with the raw 16-bit register list as returned by the
        transport. Useful for wire-level debugging (see ``main.py --dump-hex``).
    on_persist : callable, optional
        ``on_persist(device, frame, map, value, ts, reason)`` -- the
        **storage-grade** feed. Filtered by each ``Map.persist`` policy: only
        fires for values that should actually be written out. ``ts`` is a
        Unix timestamp in seconds (from ``clock``), **snapped** to the exact
        period boundary for periodic policies so multiple devices polled at
        different offsets report against the same instant. ``reason`` is a
        short string like ``"always"`` / ``"first"`` / ``"changed"`` /
        ``"periodic:15m"``.
    on_error : callable, optional
        ``on_error(device, frame, exception)``. ``device`` and ``frame`` may be
        ``None`` for bus-level faults (e.g. transport open failure).
    on_state_change : callable, optional
        ``on_state_change(device, old_state, new_state)`` fires when a
        device's :class:`CommState` transitions (UNKNOWN -> ONLINE on the
        first success, ONLINE -> OFFLINE when the circuit breaker trips,
        OFFLINE -> ONLINE when a subsequent poll succeeds). Useful for UI
        banners, alerting, and "offline since" timestamps.
    clock : callable, optional
        ``() -> float`` returning Unix seconds. Defaults to ``time.time``.
        Inject in tests to drive deterministic timestamps.
    tick_ms : int
        How often the scheduler wakes up to look for due devices.
    error_threshold : int
        Number of consecutive failed reads on a single device before its
        circuit breaker trips and the device is parked for
        ``error_skip_seconds``. Set to ``0`` to disable the breaker.
    error_skip_seconds : float
        How long the circuit breaker holds a device out of rotation. After the
        cool-down the device is polled again; a single success resets the
        breaker, otherwise it trips immediately on the next failure.
    """

    def __init__(
        self,
        topology,
        transport_factory,
        driver_registry,
        on_reading=None,
        on_persist=None,
        on_error=None,
        on_raw_registers=None,
        on_state_change=None,
        on_event=None,
        verbose: int = 0,
        clock=None,
        tick_ms: int = 20,
        error_threshold: int = 5,
        error_skip_seconds: float = 60.0,
    ):
        self.topology = topology
        self.transport_factory = transport_factory
        self.driver_registry = driver_registry
        self.on_reading = on_reading
        # ``on_persist(device, frame, entries, ts)`` -- fires once per frame
        # after the persist pipeline has decided which maps survive this
        # cycle. ``entries`` is a list of ``(map, value, ts, reason)`` tuples
        # carrying every map that fired (one or more). Skipped entirely when
        # the batch is empty, so a frame where nothing's due triggers no
        # call at all.
        #
        # The batched shape is the only persist shape -- N=1 looks the same
        # as N=23 to the consumer. This matches how storage backends actually
        # ingest data (one INSERT / publish / POST per frame, not per point).
        self.on_persist = on_persist
        self.on_error = on_error
        self.on_raw_registers = on_raw_registers
        self.on_state_change = on_state_change
        # Lifecycle hook. Signature: ``on_event(level, message)`` where
        # ``level`` is the importance (1 = headline events: bus open / close,
        # breaker trip; 2 = noisier internal milestones). The hook only fires
        # when ``verbose >= level`` so a quiet default Collector incurs zero
        # cost and zero output even if a callback is wired up.
        self.on_event = on_event
        self.verbose = int(verbose)
        if clock is None:
            import time

            clock = time.time
        self._clock = clock
        self.tick_ms = tick_ms
        self.error_threshold = int(error_threshold)
        self.error_skip_seconds = float(error_skip_seconds)
        self._tasks = []
        self._stop = False
        # Per-bus pending-write queues. Keys are bus URLs; values are plain
        # Python lists (append/pop(0) in one asyncio task, so no locking
        # needed). ``submit_write`` appends; ``_run_bus`` drains between
        # device polls.
        self._bus_writes = {}
        # Runtime counters exposed via :meth:`metrics`. Live dict -- callers
        # that want a stable snapshot should deep-copy it.
        self._metrics = {
            "buses": {},  # url -> {opens, open_failures, reconnects}
            "devices": {},  # name -> {polls, successes, errors, last_ms,
            #          state_transitions}
            "frames": {},  # "device.frame" -> {reads, read_errors,
            #   decode_errors, total_read_ms, last_read_ms}
            "writes": {"submitted": 0, "ok": 0, "failed": 0},
        }

    def metrics(self) -> dict:
        """Return the live runtime-counter dict.

        Structure::

            {
                "buses":    { url: {opens, open_failures, reconnects} },
                "devices":  { name: {polls, successes, errors,
                                    last_duration_ms, state_transitions} },
                "frames":   { "device.frame": {reads, read_errors,
                                    decode_errors, last_read_ms,
                                    total_read_ms} },
                "writes":   {submitted, ok, failed},
            }

        The dict is updated in place on every poll. Callers that need a
        stable snapshot (e.g. for logging) should copy it.
        """
        return self._metrics

    def _bus_stats(self, url: str) -> dict:
        s = self._metrics["buses"].get(url)
        if s is None:
            s = {"opens": 0, "open_failures": 0, "reconnects": 0}
            self._metrics["buses"][url] = s
        return s

    def _device_stats(self, name: str) -> dict:
        s = self._metrics["devices"].get(name)
        if s is None:
            s = {
                "polls": 0,
                "successes": 0,
                "errors": 0,
                "last_duration_ms": 0,
                "state_transitions": 0,
            }
            self._metrics["devices"][name] = s
        return s

    def _frame_stats(self, device_name: str, frame_name: str) -> dict:
        key = "{}.{}".format(device_name, frame_name)
        s = self._metrics["frames"].get(key)
        if s is None:
            s = {
                "reads": 0,
                "read_errors": 0,
                "decode_errors": 0,
                "last_read_ms": 0,
                "total_read_ms": 0,
            }
            self._metrics["frames"][key] = s
        return s

    def _emit(self, level: int, message: str) -> None:
        """Fire ``on_event`` if ``verbose >= level``.

        Defensive: a misbehaving callback must never take the bus loop down.
        Callers don't pre-check ``self.verbose`` so the formatting cost only
        happens when the message will actually be delivered.
        """
        if level > self.verbose or self.on_event is None:
            return
        try:
            self.on_event(level, message)
        except Exception:
            pass

    async def start(self) -> None:
        import asyncio

        self._stop = False
        enabled_buses = [b for b in self.topology.buses if b.enabled]
        total_devices = sum(len([d for d in b.devices if d.enabled]) for b in enabled_buses)
        self._emit(
            1,
            "Collector starting: {} bus(es), {} device(s)".format(
                len(enabled_buses), total_devices
            ),
        )
        for bus in enabled_buses:
            self._bus_writes.setdefault(bus.url, [])
            task = asyncio.create_task(self._run_bus(bus))
            self._tasks.append(task)

    async def stop(self) -> None:
        self._emit(1, "Collector stopping")
        self._stop = True
        for t in self._tasks:
            try:
                await t
            except BaseException:
                pass
        self._tasks = []
        # Cancel any writes that never got dispatched.
        for queue in self._bus_writes.values():
            while queue:
                req = queue.pop(0)
                if not req["_done"]:
                    req["_done"] = True
                    req["_exception"] = ModbusConnectionError("collector stopped")
                    req["_event"].set()
        self._bus_writes = {}

    # ---- public write API --------------------------------------------------

    def submit_write(self, device, function_code: int, register: int, value, timeout_ms=None):
        """Queue a write operation against ``device`` to be executed between
        polls on that device's bus.

        Returns an ``asyncio.Future`` that resolves with ``True`` / ``False``
        (per the corresponding :class:`ModbusClient` method's return) or
        raises the underlying exception. Standard function codes supported:

        * ``5`` write_single_coil
        * ``6`` write_single_register
        * ``15`` write_multiple_coils
        * ``16`` write_multiple_registers

        For multiple-* ops, ``value`` is the list of values; for single-* ops
        it's the scalar value.

        Must be called after :meth:`start` (otherwise the bus has no queue).
        """
        import asyncio

        bus = self._find_bus_for_device(device)
        if bus is None:
            raise ValueError(
                "device {!r} is not part of this topology".format(getattr(device, "name", device))
            )
        queue = self._bus_writes.get(bus.url)
        if queue is None:
            raise RuntimeError("collector is not running; call start() first")
        # Event + result slots carried *in the request dict* -- no Future-like
        # object involved. The coroutine returned below awaits the Event and
        # reads the stored result/exception. This works natively on both
        # CPython asyncio and MicroPython asyncio.
        request = {
            "device": device,
            "function_code": int(function_code),
            "register": int(register),
            "value": value,
            "timeout_ms": timeout_ms,
            "_event": asyncio.Event(),
            "_result": None,
            "_exception": None,
            "_done": False,
        }
        queue.append(request)
        self._metrics["writes"]["submitted"] += 1
        return self._await_request(request)

    async def _await_request(self, request):
        await request["_event"].wait()
        if request["_exception"] is not None:
            raise request["_exception"]
        return request["_result"]

    def _find_bus_for_device(self, device):
        for bus in self.topology.buses:
            for d in bus.devices:
                if d is device:
                    return bus
        return None

    async def _drain_writes(self, client, bus):
        queue = self._bus_writes.get(bus.url)
        if not queue:
            return
        # Take a snapshot so new appends during execution land in the next
        # tick rather than starving the poll loop.
        pending, queue[:] = queue[:], []
        for req in pending:
            await self._execute_write(client, req)

    async def _execute_write(self, client, req):
        fc = req["function_code"]
        device = req["device"]
        register = req["register"]
        value = req["value"]
        timeout_ms = req["timeout_ms"]
        try:
            if fc == 5:
                result = await client.write_single_coil(
                    register, value, slave_addr=device.node, timeout_ms=timeout_ms
                )
            elif fc == 6:
                result = await client.write_single_register(
                    register, value, slave_addr=device.node, timeout_ms=timeout_ms
                )
            elif fc == 15:
                result = await client.write_multiple_coils(
                    register, value, slave_addr=device.node, timeout_ms=timeout_ms
                )
            elif fc == 16:
                result = await client.write_multiple_registers(
                    register, value, slave_addr=device.node, timeout_ms=timeout_ms
                )
            else:
                raise NotImplementedError("write function code {} not supported".format(fc))
            if not req["_done"]:
                req["_done"] = True
                req["_result"] = result
                req["_event"].set()
            self._metrics["writes"]["ok"] += 1
        except Exception as exc:
            if not req["_done"]:
                req["_done"] = True
                req["_exception"] = exc
                req["_event"].set()
            self._metrics["writes"]["failed"] += 1
            if self.on_error is not None:
                self.on_error(device, None, exc)

    # ---- bus loop with reconnection -----------------------------------------

    async def _run_bus(self, bus):
        """Outer loop: open transport, poll devices, reopen on connection loss."""
        states = [_DeviceState(d) for d in bus.devices if d.enabled]
        device_summary = (
            ", ".join("{}@{}".format(d.name or "?", d.node) for d in bus.devices if d.enabled)
            or "<no devices>"
        )
        self._emit(
            1, "bus {}: starting ({} device(s): {})".format(bus.url, len(states), device_summary)
        )
        backoff_ms = 0
        while not self._stop:
            if backoff_ms:
                self._emit(
                    1,
                    "bus {}: backing off {:.1f}s before retry".format(bus.url, backoff_ms / 1000.0),
                )
                await self._sleep_interruptible(backoff_ms)
                if self._stop:
                    return
                backoff_ms = 0

            bus_stats = self._bus_stats(bus.url)
            # The factory can itself fail (bad URL, missing driver, unsupported
            # platform). Treat that as a non-fatal "bus can't open" event so a
            # typo in one bus URL doesn't silently kill the whole Collector
            # task with "Task exception wasn't retrieved".
            self._emit(1, "bus {}: opening transport".format(bus.url))
            try:
                transport = self.transport_factory(bus.url)
            except Exception as e:
                bus_stats["open_failures"] += 1
                self._emit(1, "bus {}: factory failed: {}: {}".format(bus.url, type(e).__name__, e))
                if self.on_error is not None:
                    self.on_error(None, None, e)
                # Bus is down -> every device on it is unreachable. Move
                # them to OFFLINE so dashboards / on_state_change consumers
                # get a single transition event per device, not silence
                # until the breaker eventually trips. _transition_state is
                # a no-op when the device is already OFFLINE.
                self._mark_bus_devices_offline(states)
                backoff_ms = int(bus.pause_after_error * 1000)
                continue
            bus_stats["opens"] += 1
            try:
                await transport.open()
            except Exception as e:
                bus_stats["open_failures"] += 1
                self._emit(1, "bus {}: open failed: {}: {}".format(bus.url, type(e).__name__, e))
                if self.on_error is not None:
                    self.on_error(None, None, e)
                self._mark_bus_devices_offline(states)
                backoff_ms = int(bus.pause_after_error * 1000)
                continue
            self._emit(1, "bus {}: open ok".format(bus.url))

            client = ModbusClient(transport)
            connection_lost = None
            try:
                connection_lost = await self._poll_loop(client, states, bus)
            finally:
                try:
                    await transport.close()
                except Exception:
                    pass
                self._emit(1, "bus {}: closed".format(bus.url))

            if connection_lost is not None and not self._stop:
                self._bus_stats(bus.url)["reconnects"] += 1
                self._emit(
                    1,
                    "bus {}: connection lost ({}: {}); will reconnect".format(
                        bus.url, type(connection_lost).__name__, connection_lost
                    ),
                )
                if self.on_error is not None:
                    self.on_error(None, None, connection_lost)
                # Same rationale as the open-failure paths above: the bus
                # just dropped underneath us, so every device on it is
                # unreachable until the next successful poll restores ONLINE.
                self._mark_bus_devices_offline(states)
                backoff_ms = int(bus.pause_after_error * 1000)

    def _mark_bus_devices_offline(self, states):
        """Transition every device on a bus to OFFLINE.

        Used when the bus itself can't be opened or has just dropped --
        the per-device circuit breaker can't have fired yet (it only
        increments on per-poll failures), but the operator's mental
        model is "bus is down therefore the devices are unreachable".
        Without this, devices stuck in UNKNOWN at startup never emit a
        state-change event when their bus refuses to open.
        """
        for st in states:
            self._transition_state(st, CommState.OFFLINE)

    async def _sleep_interruptible(self, ms: int) -> None:
        """Sleep in tick-sized chunks so stop() takes effect promptly."""
        remaining = ms
        while remaining > 0 and not self._stop:
            step = self.tick_ms if remaining > self.tick_ms else remaining
            await sleep_ms(step)
            remaining -= step

    # ---- inner poll loop ----------------------------------------------------

    async def _poll_loop(self, client, states, bus):
        """Poll until stop() is set or a connection-level fault occurs.

        Returns ``None`` if stopped cleanly, or the :class:`ModbusConnectionError`
        instance that triggered the bus reopen.
        """
        while not self._stop:
            now = ticks_ms()
            for st in states:
                if self._stop:
                    return None
                # Skip devices in circuit-breaker cool-down.
                if st.skip_until_ms and ticks_diff(st.skip_until_ms, now) > 0:
                    continue
                if ticks_diff(st.next_due_ms, now) > 0:
                    continue
                try:
                    await self._poll_device(client, st)
                except ModbusConnectionError as exc:
                    return exc
                # Schedule next attempt regardless of success; the cool-down
                # (if any) is enforced via skip_until_ms above.
                st.next_due_ms = ticks_ms() + int(st.device.polling_interval * 1000)
                if st.device.pause:
                    await sleep_ms(int(st.device.pause * 1000))
            # Drain any queued writes between poll rounds. Writes share the
            # transport with the poll loop, so we run them sequentially here.
            try:
                await self._drain_writes(client, bus)
            except ModbusConnectionError as exc:
                return exc
            await sleep_ms(self.tick_ms)
        return None

    async def _poll_device(self, client, state):
        """Poll every frame of a device's driver. Updates breaker state.

        Lets :class:`ModbusConnectionError` propagate so the bus loop can
        reconnect.
        """
        device = state.device
        driver = self.driver_registry.get(device.type)
        if driver is None:
            self._record_error(
                state, None, ValueError("no driver registered for type {!r}".format(device.type))
            )
            return

        # Expression context for this poll cycle. ``vars`` is mutated as each
        # frame decodes, so later frames / expressions can reference earlier
        # points via @name (lowercased). ``topo`` is the per-device variable
        # dict from the topology JSON, also lowercased.
        at_vars = state.runtime.vars
        topo = {k.lower(): v for k, v in (device.vars or {}).items()}

        device_stats = self._device_stats(device.name)
        device_stats["polls"] += 1
        poll_start_ms = ticks_ms()

        any_failure = False
        for frame in driver.frames:
            if frame.is_disabled(at_vars=at_vars, topo=topo):
                continue
            frame_stats = self._frame_stats(device.name, frame.name)
            read_start_ms = ticks_ms()
            registers = await self._read_frame(client, state, frame, driver)
            read_elapsed = ticks_diff(ticks_ms(), read_start_ms)
            if registers is None:
                any_failure = True
                frame_stats["read_errors"] += 1
                # If one frame fails after all retries, treat the device as
                # unreachable for this cycle -- polling the rest just stacks
                # 12+ s of timeouts onto an already-confirmed-offline meter.
                # The next polling_interval gives it a fresh chance.
                break
            frame_stats["reads"] += 1
            frame_stats["last_read_ms"] = read_elapsed
            frame_stats["total_read_ms"] += max(0, read_elapsed)
            if self.on_raw_registers is not None:
                self.on_raw_registers(device, frame, registers)
            try:
                values = frame.decode(registers, at_vars=at_vars, topo=topo)
            except Exception as e:
                any_failure = True
                frame_stats["decode_errors"] += 1
                self._record_error(state, frame, e)
                continue
            if self.on_reading is not None:
                self.on_reading(device, frame, values)
            if self.on_persist is not None:
                # Accumulators (and therefore aggregations) live inside the
                # persist pipeline -- they only run when ``on_persist`` is
                # wired.
                self._process_persist(state, frame, values, topo)

        device_stats["last_duration_ms"] = ticks_diff(ticks_ms(), poll_start_ms)
        if any_failure:
            device_stats["errors"] += 1
        else:
            device_stats["successes"] += 1
            state.consecutive_errors = 0
            state.skip_until_ms = 0
            recovered = state.comm_state == CommState.OFFLINE
            self._transition_state(state, CommState.ONLINE)
            if recovered:
                self._emit(1, "device {}: recovered, ONLINE".format(state.device.name))

    # ---- persist pipeline --------------------------------------------------

    def _process_persist(self, state, frame, values, topo):
        """Walk the frame's maps, evaluate the persist policy, emit keepers.

        Every successful read feeds each map's aggregation accumulator; the
        persist policy then decides whether to emit the accumulated value and
        whether to reset the accumulator (only ALWAYS and periodic reset; see
        :func:`_emit_persist`).

        Calls ``on_persist(device, frame, entries, ts)`` ONCE per frame,
        where ``entries`` is the list of ``(map, value, ts, reason)`` tuples
        that survived the persist filter. The list is non-empty when the
        callback fires; cycles where nothing's due simply skip the call.
        """
        runtime = state.runtime
        ts = self._clock()
        deny = set(state.device.deny or [])
        device = state.device
        entries = []
        for m in frame.maps:
            # Virtual maps (string register with a compiled expression) are
            # decoded into ``values`` just like real ones, so we accept both.
            # Plain strings without a compiled form are skipped -- they never
            # produce a value.
            if not isinstance(m.register, int) and m.register_expr is None:
                continue
            if m.name not in values:
                continue
            # Feed the accumulator regardless of policy -- aggregation is
            # read-time work, persist is emit-time.
            map_rt = runtime.map_runtime(m)
            map_rt.accumulator.add(values[m.name], ts)

            if m.name in deny:
                continue

            # Min/max gate checks the *aggregated* value (what would
            # actually be emitted), not the raw latest read.
            agg_value = map_rt.accumulator.current()
            if isinstance(agg_value, (int, float)) and not isinstance(agg_value, bool):
                if m.minimum is not None and agg_value < m.minimum:
                    continue
                if m.maximum is not None and agg_value > m.maximum:
                    continue
            try:
                policy = self._resolve_persist(m, runtime.vars, topo)
            except Exception as exc:
                if self.on_error is not None:
                    self.on_error(state.device, frame, exc)
                continue
            emit = self._emit_persist(state, m, ts, policy)
            if emit is None:
                continue
            emit_value, emit_ts, reason = emit
            entries.append((m, emit_value, emit_ts, reason))

        if entries:
            self.on_persist(device, frame, entries, ts)

    def _resolve_persist(self, map_, variables, topo):
        """Return the effective persist code for ``map_``.

        Evaluates an expression-valued persist if one was pre-compiled, then
        re-parses the result through :func:`parse_persist` to normalize.
        """
        if map_.persist_expr is None:
            return map_.persist
        raw = eval_expression(
            map_.persist_expr,
            variables,
            extras={"topo": topo or {}},
        )
        if isinstance(raw, int):
            return raw
        if isinstance(raw, str):
            from .driver import parse_persist

            return parse_persist(raw)
        return Persist.NEVER

    def _emit_persist(self, state, map_, ts, policy):
        """Apply ``policy`` and return the emit, or ``None`` to skip.

        Returns ``(value, emit_ts, reason)`` when this map should fire this
        cycle. Side effects (accumulator reset, last-persisted bookkeeping,
        next-window scheduling) still happen here -- only the dispatch
        moved out to :meth:`_process_persist` so it can build a batch.
        """
        # Expression with no compiled form -> treat as NEVER.
        if policy == Persist.EXPRESSION:
            return None
        if policy == Persist.NEVER or policy == 0:
            return None
        map_rt = state.runtime.map_runtime(map_)
        value = map_rt.accumulator.current()

        if policy == Persist.ALWAYS:
            map_rt.accumulator.reset()
            return value, ts, "always"

        if policy == Persist.ON_CHANGE:
            # Map.decode already applied precision rounding; direct comparison
            # honours the map's declared precision. We deliberately do NOT
            # reset the accumulator on an on_change emit -- running aggregates
            # (avg, max, delta, ...) keep accumulating across change events.
            if not map_rt.has_persisted:
                map_rt.has_persisted = True
                map_rt.last_persisted_value = value
                return value, ts, "first"
            if value != map_rt.last_persisted_value:
                map_rt.last_persisted_value = value
                return value, ts, "changed"
            return None

        if isinstance(policy, int) and policy > 0:
            period_s = policy * 60
            if map_rt.next_window_end_ts is None:
                # First time we see this map: schedule its first emit at the
                # next wall-clock boundary strictly after ``ts``.
                map_rt.next_window_end_ts = _next_wall_clock_boundary(ts, period_s)
                return None
            if ts < map_rt.next_window_end_ts:
                return None
            # Catch up: advance the schedule to the latest boundary that
            # has already passed, emit for that one (ignoring any earlier
            # ones we missed -- typical after an outage), and prime the next.
            while map_rt.next_window_end_ts + period_s <= ts:
                map_rt.next_window_end_ts += period_s
            emitted_boundary = map_rt.next_window_end_ts
            map_rt.next_window_end_ts = emitted_boundary + period_s
            map_rt.accumulator.reset()
            return value, emitted_boundary, "periodic:{}m".format(policy)

        # Unknown or not-yet-supported policy (TON/TOFF/RESET/...): skip.
        return None

    async def _read_frame(self, client, state, frame, driver):
        """Read one frame, retrying per ``device.retries``.

        The wire start register is ``frame.start_register - driver.offset``;
        ``driver.offset`` bridges the gap between the driver's declaration
        space (typically 1-based register numbers from a vendor manual) and
        the Modbus wire address space (0-based). ``Frame.decode`` slices the
        result using ``map.register - frame.start_register``, i.e. purely in
        declaration space, so this offset never leaks past the transport.

        Returns the register list on success, or ``None`` if every attempt
        failed without a connection-level fault. Re-raises
        :class:`ModbusConnectionError` immediately -- retrying against a dead
        socket is pointless and the bus loop needs to know.
        """
        device = state.device
        wire_start = frame.start_register - driver.offset
        if wire_start < 0:
            self._record_error(
                state,
                frame,
                ValueError(
                    "frame {!r}: start_register {} minus driver offset {} is negative".format(
                        frame.name, frame.start_register, driver.offset
                    )
                ),
            )
            return None
        attempts = 1 + max(0, device.retries)
        timeout_ms = int(device.timeout * 1000)
        last_exc = None
        for i in range(attempts):
            try:
                if frame.function == 3:
                    return await client.read_holding_registers(
                        wire_start,
                        frame.register_count,
                        slave_addr=device.node,
                        timeout_ms=timeout_ms,
                    )
                if frame.function == 4:
                    return await client.read_input_registers(
                        wire_start,
                        frame.register_count,
                        slave_addr=device.node,
                        timeout_ms=timeout_ms,
                    )
                # FC 1/2 return one bool per coil/input. Cast each to a 0/1
                # int so ``decode_registers`` can treat it as a uint16 word
                # (the natural shape for ``format: uint16`` bit maps).
                if frame.function == 1:
                    bits = await client.read_coils(
                        wire_start,
                        frame.register_count,
                        slave_addr=device.node,
                        timeout_ms=timeout_ms,
                    )
                    return [1 if b else 0 for b in bits]
                if frame.function == 2:
                    bits = await client.read_discrete_inputs(
                        wire_start,
                        frame.register_count,
                        slave_addr=device.node,
                        timeout_ms=timeout_ms,
                    )
                    return [1 if b else 0 for b in bits]
                raise NotImplementedError("frame function {} not supported".format(frame.function))
            except ModbusConnectionError:
                raise
            except Exception as e:
                last_exc = e
                # Pause is the inter-retry gap, not a trailing penalty -- skip
                # it after the last attempt or it just delays the error report.
                if device.pause_after_error and i < attempts - 1:
                    await sleep_ms(int(device.pause_after_error * 1000))
        if last_exc is not None:
            self._record_error(state, frame, last_exc)
        return None

    # ---- breaker bookkeeping ------------------------------------------------

    def _record_error(self, state, frame, exc):
        if state is not None:
            state.consecutive_errors += 1
            if self.error_threshold > 0 and state.consecutive_errors >= self.error_threshold:
                # The breaker cooldown is per-device when the topology sets
                # ``device.pause_after_error``; otherwise the Collector-wide
                # ``error_skip_seconds`` is used. A device that explicitly
                # sets ``pause_after_error: 0`` opts out of any cooldown,
                # which is exactly what a "keep hammering" bench test wants.
                pae = state.device.pause_after_error
                cooldown_s = pae if pae is not None else self.error_skip_seconds
                state.skip_until_ms = ticks_ms() + int(cooldown_s * 1000)
                first_trip = state.comm_state != CommState.OFFLINE
                self._transition_state(state, CommState.OFFLINE)
                if first_trip:
                    self._emit(
                        1,
                        "device {}: breaker tripped after {} errors, cooldown {:.1f}s".format(
                            state.device.name, state.consecutive_errors, cooldown_s
                        ),
                    )
        if self.on_error is not None:
            device = state.device if state is not None else None
            self.on_error(device, frame, exc)

    def _transition_state(self, state, new_state):
        """Move ``state`` to ``new_state``; fire the callback on a real
        transition. No-op if already in the requested state."""
        if state.comm_state == new_state:
            return
        old_state = state.comm_state
        state.comm_state = new_state
        self._device_stats(state.device.name)["state_transitions"] += 1
        if self.on_state_change is not None:
            self.on_state_change(state.device, old_state, new_state)
