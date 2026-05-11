"""High-level controller for the Collector.

The :class:`mpModbus` class wraps the topology / driver loading + transport
factory + Collector lifecycle into a single object so callers don't have
to wire those pieces by hand. The transport factory understands::

    modbus_tcp://host[:port]
    modbus_rtu://<uart_id>?baud=..&bits=..&parity=..&stopbits=..&tx=..&rx=..&de=..   # MicroPython
    modbus_rtu://<device-path>?baud=..&bits=..&parity=..&stopbits=..                  # CPython (pyserial)

**The bus URL is the single source of truth for pin assignment.** Every
pin (TX, RX, DE) lives in the URL query string -- there is intentionally
no fallback / override path elsewhere, so a topology JSON tells you
exactly what wiring it expects without having to consult ``secrets.py``
or constructor kwargs.

API surface (typical use, async-native, works on both runtimes)::

    import asyncio
    from mpmodbus import mpModbus

    async def main():
        ctx = mpModbus("config/topologies/topology_esp32.json")
        await ctx.start()
        await asyncio.sleep(10)
        print(ctx.stats())
        await ctx.restart()           # rereads topology + drivers
        await ctx.stop()

    asyncio.run(main())

For the simpler "just run forever until Ctrl-C" pattern, ``.run()`` is a
synchronous blocking shim that wraps ``asyncio.run`` itself::

    mpModbus("topology.json").run()
"""

import sys

from .loader import load_drivers_for_topology, load_topology_file
from .topology import Collector
from .transport import RTUTransport, TCPTransport

# ---------------------------------------------------------------------------
# URL parsing (regex-free; runs identically on CPython + MicroPython)
# ---------------------------------------------------------------------------


def _parse_query(qs: str) -> dict:
    """Hand-rolled ``a=1&b=2`` parser. MicroPython has no ``urllib.parse``."""
    out = {}
    if not qs:
        return out
    for pair in qs.split("&"):
        if not pair:
            continue
        k, _, v = pair.partition("=")
        out[k] = v
    return out


def _parse_bus_url(url: str) -> tuple:
    """Split ``modbus_*://body[?query]`` into ``(scheme, body, query_dict)``.

    Underscores in the scheme prevent us from leaning on urllib.parse, even
    on CPython -- this keeps the helper portable.
    """
    scheme, sep, rest = url.partition("://")
    if not sep or not scheme:
        raise ValueError("bus url missing scheme: " + url)
    body, _, query = rest.partition("?")
    return scheme, body, _parse_query(query)


# ---------------------------------------------------------------------------
# RS-485 direction-control wrapper (MicroPython only)
# ---------------------------------------------------------------------------


class _DEControlledUART:
    """Wrap a ``machine.UART`` so RS-485 DE/~RE direction is driven manually.

    MAX485 / SP3485 / XY-485 transceivers need DE held HIGH while sending and
    LOW while listening. ESP32 MicroPython doesn't expose IDF's RS-485 auto-DE
    through ``machine.UART``, so we toggle the pin in Python around ``write()``
    and block until the last stop bit has actually cleared the shift register
    before lowering DE -- otherwise the trailing CRC byte gets clipped.
    """

    def __init__(self, uart, de_pin, baudrate: int, bits: int = 8, stopbits: int = 1):
        import time as _time

        self._time = _time
        self._uart = uart
        self._de = de_pin
        bits_per_byte = 1 + bits + stopbits
        self._post_byte_us = max(1, (1_000_000 * bits_per_byte) // baudrate)
        self._post_tx_us = self._post_byte_us + 200
        try:
            self._de.value(0)
        except Exception:
            pass

    def _wait_tx_done(self, n_bytes: int) -> None:
        flush = getattr(self._uart, "flush", None)
        if callable(flush):
            try:
                flush()
                return
            except Exception:
                pass
        txdone = getattr(self._uart, "txdone", None)
        if callable(txdone):
            try:
                budget_us = n_bytes * self._post_byte_us + 1000
                t = self._time.ticks_us()
                while not txdone():
                    if self._time.ticks_diff(self._time.ticks_us(), t) > budget_us:
                        break
                return
            except Exception:
                pass
        self._time.sleep_us(n_bytes * self._post_byte_us)

    def write(self, data):
        self._de.value(1)
        try:
            n = self._uart.write(data)
            self._wait_tx_done(len(data))
            self._time.sleep_us(self._post_tx_us)
        finally:
            self._de.value(0)
        return n

    def read(self, n: int):
        return self._uart.read(n)

    def any(self) -> int:
        return self._uart.any()


# ---------------------------------------------------------------------------
# Per-platform transport construction
# ---------------------------------------------------------------------------

_MP_PARITY = {"N": None, "E": 0, "O": 1}


def _make_tcp_transport(body: str, query: dict):
    hostport, _, _ = body.partition("/")
    if ":" in hostport:
        host, _, port = hostport.partition(":")
        port = int(port)
    else:
        host, port = hostport, 502
    if not host:
        raise ValueError("modbus_tcp: missing host in URL")
    timeout_ms = int(query.get("response_timeout_ms", "3000"))
    connect_timeout_ms = int(query.get("connect_timeout_ms", "5000"))
    return TCPTransport(
        host,
        port=port,
        response_timeout_ms=timeout_ms,
        connect_timeout_ms=connect_timeout_ms,
    )


def _make_rtu_micropython(body: str, query: dict):
    """``modbus_rtu://<uart_id>?...`` on MicroPython.

    All pin assignments come from the URL query string -- ``tx=``, ``rx=``,
    optional ``de=``. Omitting them falls through to the IDF UART driver's
    default pin map for the chosen peripheral, which matches almost no
    real ESP32 carrier board, so in practice you'll always specify them.
    """
    from machine import UART, Pin

    uart_id_str = body.lstrip("/")
    if not uart_id_str:
        raise ValueError("modbus_rtu: missing UART id in URL")
    try:
        uart_id = int(uart_id_str)
    except ValueError:
        # No ``from None`` -- MicroPython warns on PEP 3134 chaining markers
        # in either direction. Our re-raised message is self-explanatory.
        raise ValueError(
            "modbus_rtu: expected integer UART id, got '"
            + uart_id_str
            + "'. On MicroPython the URL is modbus_rtu://<uart_id>?..., not a "
            "device path."
        )

    baud = int(query.get("baud", "9600"))
    bits = int(query.get("bits", "8"))
    parity_s = query.get("parity", "N").upper()
    if parity_s not in _MP_PARITY:
        raise ValueError("modbus_rtu: parity must be N/E/O, got " + parity_s)
    parity = _MP_PARITY[parity_s]
    stopbits = int(query.get("stopbits", "1"))

    tx = int(query["tx"]) if "tx" in query else None
    rx = int(query["rx"]) if "rx" in query else None
    de = int(query["de"]) if "de" in query else None

    kwargs = {"baudrate": baud, "bits": bits, "parity": parity, "stop": stopbits}
    if tx is not None:
        kwargs["tx"] = tx
    if rx is not None:
        kwargs["rx"] = rx

    # IDF FIFO-flush ladder. Vanilla MicroPython rarely accepts
    # ``rxfifo_full_thresh`` -- ``timeout_char`` alone is enough at typical
    # Modbus baud rates. Try richest to poorest, take the first that opens.
    layers = (
        {"rxbuf": 256, "rxfifo_full_thresh": 1, "timeout_char": 10},
        {"rxbuf": 256, "timeout_char": 10},
        {"rxbuf": 256},
        {},
    )
    uart = None
    for extra in layers:
        attempt = dict(kwargs)
        attempt.update(extra)
        try:
            uart = UART(uart_id, **attempt)
            break
        except (TypeError, ValueError):
            continue
    if uart is None:
        uart = UART(uart_id, **kwargs)

    if de is not None:
        de_pin = Pin(de, Pin.OUT, value=0)
        uart = _DEControlledUART(uart, de_pin, baud, bits=bits, stopbits=stopbits)

    return RTUTransport(uart, response_timeout_ms=1000)


def _make_rtu_cpython(body: str, query: dict):
    """``modbus_rtu:///dev/ttyXXX?...`` on CPython, via pyserial."""
    try:
        import serial
    except ImportError:
        # No ``from exc`` -- the message is already self-explanatory and
        # MicroPython warns on PEP 3134 chaining (this function is CPython-
        # only but the policy is consistent across the codebase).
        raise RuntimeError("modbus_rtu:// on CPython requires pyserial -- `pip install pyserial`")

    port = body
    if not port:
        raise ValueError("modbus_rtu: missing serial port in URL")
    baud = int(query.get("baud", "9600"))
    bits = int(query.get("bits", "8"))
    parity = query.get("parity", "N").upper()
    if parity not in ("N", "E", "O"):
        raise ValueError("modbus_rtu: parity must be N/E/O, got " + parity)
    stopbits = int(query.get("stopbits", "1"))

    ser = serial.Serial(
        port=port,
        baudrate=baud,
        bytesize=bits,
        parity=parity,
        stopbits=stopbits,
        timeout=0,
    )
    return RTUTransport(ser, response_timeout_ms=1000)


def _is_micropython() -> bool:
    return getattr(sys, "implementation", None) and sys.implementation.name == "micropython"


def make_transport_factory():
    """Build a ``transport_factory(url)`` that dispatches by scheme + platform.

    Public so callers wiring their own Collector can reuse the URL parser
    instead of writing it themselves. Every transport detail -- including
    pin numbers on MicroPython -- is read from the URL query string.
    """

    def factory(url):
        scheme, body, query = _parse_bus_url(url)
        if scheme == "modbus_tcp":
            return _make_tcp_transport(body, query)
        if scheme == "modbus_rtu":
            if _is_micropython():
                return _make_rtu_micropython(body, query)
            return _make_rtu_cpython(body, query)
        raise ValueError("unsupported bus scheme: " + scheme)

    return factory


# ---------------------------------------------------------------------------
# High-level controller
# ---------------------------------------------------------------------------


class mpModbus:
    """Lifecycle controller for the Collector + topology + driver registry.

    Lazily holds a :class:`Collector` rebuilt on construction and on each
    :meth:`restart`. The async lifecycle methods (``start`` / ``stop`` /
    ``restart``) work on both CPython and MicroPython from inside an
    asyncio program; :meth:`run` is a synchronous blocking shim for the
    common "start and run forever" case.

    Parameters
    ----------
    topology_path:
        Path to the topology JSON file.
    drivers_dir:
        Folder with ``<type>.json`` drivers. Defaults to a ``drivers/``
        sibling of the topology file (e.g. ``config/drivers``).
    extra_drivers:
        Iterable of explicit driver-JSON paths to include even if the
        topology doesn't reference their type. Useful for ad-hoc additions.
    on_reading / on_persist / on_error / on_state_change / on_event:
        Forwarded to :class:`Collector`. ``None`` = no callback.
        ``on_persist(device, frame, entries, ts)`` is always batched --
        ``entries`` is a list of ``(map, value, ts, reason)`` tuples for
        every map that fired this cycle (one or more). Skipped when the
        list would be empty.
    verbose:
        Lifecycle EVENT verbosity. 0 = silent, 1 = bus open / close /
        breaker / recovery.
    error_threshold / error_skip_seconds:
        Circuit-breaker tuning; per-device ``pause_after_error`` in the
        topology overrides ``error_skip_seconds`` when set.
    transport_factory:
        Override the built-in URL-driven factory.
    """

    def __init__(
        self,
        topology_path: str,
        drivers_dir=None,
        extra_drivers=(),
        on_reading=None,
        on_persist=None,
        on_error=None,
        on_raw_registers=None,
        on_state_change=None,
        on_event=None,
        verbose: int = 0,
        error_threshold: int = 5,
        error_skip_seconds: float = 60.0,
        transport_factory=None,
    ):
        self.topology_path = topology_path
        self.drivers_dir = drivers_dir or self._default_drivers_dir(topology_path)
        self.extra_drivers = list(extra_drivers)
        self._cb = {
            "on_reading": on_reading,
            "on_persist": on_persist,
            "on_error": on_error,
            "on_raw_registers": on_raw_registers,
            "on_state_change": on_state_change,
            "on_event": on_event,
        }
        self._verbose = int(verbose)
        self._error_threshold = int(error_threshold)
        self._error_skip_seconds = float(error_skip_seconds)
        self._transport_factory = transport_factory or make_transport_factory()
        # Last topology / driver load summary -- exposed via :meth:`load_summary`.
        self.topology = None
        self.drivers = None
        self.loaded = []
        self.failed = []
        self.unresolved = []
        self._collector = None
        self._running = False
        self._build()

    @staticmethod
    def _default_drivers_dir(topology_path: str) -> str:
        """Sibling ``drivers/`` folder of the topology file, if any.

        ``config/topologies/foo.json`` -> ``config/drivers``.
        """
        # Avoid os.path -- not all MicroPython ports have it.
        sep = "/" if "/" in topology_path else ("\\" if "\\" in topology_path else "")
        if not sep:
            return "drivers"
        head, _, _ = topology_path.rpartition(sep)
        # ``head`` is e.g. ``config/topologies``. Replace last component.
        parent, _, _ = head.rpartition(sep)
        return (parent + sep + "drivers") if parent else "drivers"

    def _build(self) -> None:
        """Reload topology + drivers + Collector. Safe to call any time the
        Collector isn't actively polling."""
        self.topology = load_topology_file(self.topology_path)
        self.drivers, self.loaded, self.failed, self.unresolved = load_drivers_for_topology(
            self.drivers_dir, self.topology, self.extra_drivers
        )
        self._collector = Collector(
            topology=self.topology,
            transport_factory=self._transport_factory,
            driver_registry=self.drivers,
            verbose=self._verbose,
            error_threshold=self._error_threshold,
            error_skip_seconds=self._error_skip_seconds,
            **self._cb,
        )

    # -- introspection ------------------------------------------------------

    def stats(self) -> dict:
        """Snapshot of the Collector's runtime metrics dict.

        Same shape as ``Collector.metrics()`` (live dict, callers wanting a
        stable copy should ``dict(...)``).
        """
        return self._collector.metrics()

    def load_summary(self) -> tuple:
        """``(loaded, failed, unresolved)`` from the most recent driver load.

        Useful at startup to surface "topology references unknown driver"
        without forcing the caller to subscribe to ``on_error``.
        """
        return self.loaded, self.failed, self.unresolved

    @property
    def collector(self):
        """The underlying :class:`Collector` -- exposed for advanced uses
        beyond what :meth:`write` / :meth:`write_register` etc. cover."""
        return self._collector

    @property
    def running(self) -> bool:
        return self._running

    def device(self, name_or_obj):
        """Resolve a topology device by ``name`` (str) or pass-through if
        already a :class:`Device` instance.

        Raises ``KeyError`` when ``name_or_obj`` is a string that doesn't
        match any device in the loaded topology. Call after construction --
        no need to wait for :meth:`start`.
        """
        if not isinstance(name_or_obj, str):
            return name_or_obj
        for bus in self.topology.buses:
            for d in bus.devices:
                if d.name == name_or_obj:
                    return d
        raise KeyError("no device named {!r} in topology".format(name_or_obj))

    # -- writes -------------------------------------------------------------
    #
    # All four standard Modbus write function codes are exposed through both
    # the generic :meth:`write` and the named convenience methods. Writes are
    # queued by the Collector and drained between poll rounds on the device's
    # bus -- they share the transport with reads, no concurrent access.
    #
    # Every write method returns a coroutine that resolves with the
    # ``ModbusClient`` op's return (``True`` / ``False``) or raises the
    # underlying exception. ``device`` accepts a name string OR a
    # :class:`Device` object.
    #
    # Examples::
    #
    #     await ctx.write_register("meter-1", 4001, 42)
    #     await ctx.write_coil("meter-1", 100, True)
    #     await ctx.write_registers("meter-1", 4001, [1, 2, 3])
    #     await ctx.write_coils("meter-1", 100, [True, False, True])
    #     # Or generic, when you want the FC explicit:
    #     await ctx.write("meter-1", function_code=6, register=4001, value=42)

    def write(self, device, function_code: int, register: int, value, timeout_ms=None):
        """Queue a write. Returns a coroutine -- ``await`` it to get the
        result. Raises ``RuntimeError`` if called before :meth:`start`."""
        return self._collector.submit_write(
            self.device(device),
            function_code,
            register,
            value,
            timeout_ms=timeout_ms,
        )

    def write_coil(self, device, register: int, value, timeout_ms=None):
        """Function code 5 -- write a single coil. ``value`` is truthy/falsy."""
        return self.write(device, 5, register, bool(value), timeout_ms=timeout_ms)

    def write_register(self, device, register: int, value: int, timeout_ms=None):
        """Function code 6 -- write a single holding register (16-bit)."""
        return self.write(device, 6, register, int(value), timeout_ms=timeout_ms)

    def write_coils(self, device, register: int, values, timeout_ms=None):
        """Function code 15 -- write multiple coils starting at ``register``.

        ``values`` is a sequence of truthy/falsy values, one per coil.
        """
        return self.write(device, 15, register, [bool(v) for v in values], timeout_ms=timeout_ms)

    def write_registers(self, device, register: int, values, timeout_ms=None):
        """Function code 16 -- write multiple holding registers starting at
        ``register``. ``values`` is a sequence of 16-bit ints."""
        return self.write(device, 16, register, [int(v) for v in values], timeout_ms=timeout_ms)

    # -- async lifecycle ----------------------------------------------------

    async def start(self) -> "mpModbus":
        """Start polling. Idempotent: subsequent calls return ``self`` without
        starting a second time."""
        if self._running:
            return self
        await self._collector.start()
        self._running = True
        return self

    async def stop(self, timeout_s: float = 3.0) -> "mpModbus":
        """Stop polling, bounded by ``timeout_s``. Safe to call when not
        running.

        Reuses the same bounded-shutdown trick the runners use so a wedged
        socket / UART read can't freeze the caller.
        """
        if not self._running:
            return self
        import asyncio

        try:
            await asyncio.wait_for(self._collector.stop(), timeout_s)
        except (asyncio.TimeoutError, TimeoutError):
            pass
        self._running = False
        return self

    async def restart(self, timeout_s: float = 3.0) -> "mpModbus":
        """Stop, reload topology + drivers from disk, start again.

        This is the "I edited the topology JSON and want to apply the
        change" entry point -- fast and doesn't require a board reset.
        """
        await self.stop(timeout_s=timeout_s)
        self._build()
        await self.start()
        return self

    # -- synchronous shim for the common case -------------------------------

    def run(self, duration_s: float = 0) -> "mpModbus":
        """Block in ``asyncio.run`` until ``duration_s`` elapses (0 = forever)
        or KeyboardInterrupt fires.

        For programmatic start/stop/restart from a script, use the async
        methods directly inside your own ``asyncio.run(...)`` -- this shim
        exists so trivial deployments can keep ``mpModbus(p).run()``.
        """
        import asyncio

        async def _go():
            await self.start()
            try:
                if duration_s > 0:
                    await asyncio.sleep(duration_s)
                else:
                    while True:
                        await asyncio.sleep(3600)
            finally:
                await self.stop()

        try:
            asyncio.run(_go())
        except KeyboardInterrupt:
            pass
        return self
