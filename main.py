"""mpModbus sample program.

Drives the high-level :class:`mpModbus` controller against a topology JSON.
Works unchanged on CPython and MicroPython -- the only platform-specific
bits are:

* Bringing up Wi-Fi on MicroPython before the Collector starts (CPython
  is assumed already on a network).
* Picking which topology JSON to load -- the sample uses
  ``config/topologies/topology_esp32.json`` on MicroPython and
  ``config/topologies/topology_mac.json`` on CPython.

Run on CPython::

    python main.py

Run on MicroPython (after deploying with ``deploy_esp32.sh``)::

    >>> import main
    >>> main.run()

Stop with ``Ctrl-C`` -- the controller's bounded shutdown returns the
REPL/process within 3 s even if a transport is mid-read.

Want a different topology? Edit ``TOPOLOGY_*`` below or call ``mpModbus``
directly from your own script -- this file is the simplest possible demo,
not a configuration UI.
"""

import sys
import time

from mpmodbus import comm_state_name, mpModbus

IS_MICROPYTHON = sys.implementation.name == "micropython"

# Per-platform topology pick. Keep both files in ``config/topologies/`` and
# the sample loads the right one automatically -- no CLI arg, no secrets
# knob, no environment variable. Edit these two constants if you want to
# point at a different topology file.
TOPOLOGY_MICROPYTHON = "config/topologies/topology_esp32.json"
TOPOLOGY_CPYTHON = "config/topologies/topology_mac.json"


# ---------------------------------------------------------------------------
# SHOW_* verbosity flags loaded from secrets.py
# ---------------------------------------------------------------------------
#
# Each flag is read with ``getattr(secrets, NAME, True)`` so missing fields
# (or no ``secrets.py`` at all) preserve the historical "everything on"
# behaviour. Set a flag to ``False`` in ``secrets.py`` to silence the
# corresponding console output -- the underlying library pipeline keeps
# running (accumulators, state tracking, etc.), only the printer is gated.
#
#   SHOW_READINGS      -- per-frame "READ" block with decoded values
#   SHOW_PERSIST       -- per-frame "PERSIST" table of filtered entries
#   SHOW_EVENTS        -- "STATE" lines on device OFFLINE/ONLINE transitions
#   SHOW_ERRORS        -- "ERR" lines for bus + per-device failures
#   SHOW_STATS         -- the buses/devices/frames summary printed on shutdown
#   SHOW_RAW_REGISTERS -- pre-decode hex dump of every frame read (debug aid)
_SHOW_NAMES = ("READINGS", "PERSIST", "EVENTS", "ERRORS", "STATS", "RAW_REGISTERS")


def _load_show_flags() -> dict:
    try:
        import secrets as _s
    except ImportError:
        _s = None
    # SHOW_RAW_REGISTERS defaults False -- this is a verbose debug aid that
    # can drown the console on a 40-register frame, so opt-in only. The rest
    # default True to preserve the historical "everything on" behaviour.
    defaults = {"RAW_REGISTERS": False}
    flags = {}
    for name in _SHOW_NAMES:
        default = defaults.get(name, True)
        flags[name] = bool(getattr(_s, "SHOW_" + name, default)) if _s is not None else default
    return flags


SHOW = _load_show_flags()


# ---------------------------------------------------------------------------
# Print callbacks (identical on both platforms)
# ---------------------------------------------------------------------------


def _fmt_time(ts=None) -> str:
    """``HH:MM:SS`` from a unix timestamp (defaults to now). ``strftime``
    isn't on every MicroPython port, so format the tuple by hand."""
    t = time.localtime(int(ts)) if ts is not None else time.localtime()
    return "{:02d}:{:02d}:{:02d}".format(t[3], t[4], t[5])


def _now() -> str:
    return _fmt_time()


def _fmt(v) -> str:
    if isinstance(v, float):
        return "{:.3f}".format(v)
    return str(v)


# Column widths for the PERSIST table. Tuned for typical industrial-meter
# point names (rarely > 20 chars), 16-bit / 32-bit register values, and
# the small set of reasons (`first` / `changed` / `always` / `periodic:Nm`).
_COL_TS, _COL_NAME, _COL_VALUE, _COL_UNIT = 8, 22, 14, 5


def on_reading(device, frame, values: dict) -> None:
    if not SHOW["READINGS"]:
        return
    print("[{}] READ    {}  {}".format(_now(), device.name, frame.name))
    keys = list(values.keys())
    keys.sort()
    for k in keys:
        print("    {:<20} {}".format(k, _fmt(values[k])))


def on_persist(device, frame, entries: list, ts: float) -> None:
    """Called once per frame with all maps that fired this cycle.

    ``entries`` is a list of ``(map, value, emit_ts, reason)`` tuples --
    pass it straight to a bulk-INSERT, an MQTT publish with a JSON array
    payload, or whatever your storage layer prefers (one round-trip per
    frame, not one per point).

    ``ts`` is the cycle's persist timestamp -- captured by the Collector
    at the start of the persist pipeline, so it's the canonical label for
    the whole batch. Each entry also carries its OWN ``emit_ts`` which
    can differ from ``ts`` for periodic policies: those snap to the most
    recent wall-clock boundary (07:03:00, not the actual read time
    07:03:14), so the per-row column is storage-grade.
    """
    if not SHOW["PERSIST"]:
        return
    n = len(entries)
    # Use the cycle's ``ts`` for the header so the line groups with the
    # per-entry ``emit_ts`` rows below it (they were all decided in the
    # same persist pass).
    print(
        "[{}] PERSIST {}  {}  ({} entr{})".format(
            _fmt_time(ts),
            device.name,
            frame.name,
            n,
            "y" if n == 1 else "ies",
        )
    )
    # Build the row format string from the column-width constants. ``%`` is
    # used here only to splice ints into a format spec; everything else in
    # the codebase uses ``.format()`` (broader MicroPython compatibility).
    fmt = "    {:<%d}  {:<%d}  {:>%d}  {:<%d}  {}" % (  # noqa: UP031
        _COL_TS,
        _COL_NAME,
        _COL_VALUE,
        _COL_UNIT,
    )
    print(fmt.format("time", "name", "value", "unit", "reason"))
    print(
        fmt.format(
            "-" * _COL_TS,
            "-" * _COL_NAME,
            "-" * _COL_VALUE,
            "-" * _COL_UNIT,
            "-" * 12,
        )
    )
    for m, value, emit_ts, reason in entries:
        print(
            fmt.format(
                _fmt_time(emit_ts),
                m.name,
                _fmt(value),
                m.unit_symbol or "",
                reason,
            )
        )


def on_raw_registers(device, frame, registers) -> None:
    """Pre-decode hex dump. Fires once per successful frame read, BEFORE
    the driver maps each register to a typed value -- handy for
    debugging a vendor manual mismatch (wrong word order, off-by-one
    register, etc.) without changing the topology."""
    if not SHOW["RAW_REGISTERS"]:
        return
    n = len(registers)
    print(
        "[{}] RAW     {}  {}  ({} reg{})".format(
            _now(), device.name, frame.name, n, "" if n == 1 else "s"
        )
    )
    # 8 regs per row, hex words. Offset column is the index within the
    # frame (not the wire address) -- the frame name + offset is enough
    # to map back to the driver JSON without forcing the printer to know
    # about driver.offset.
    for i in range(0, n, 8):
        chunk = registers[i : i + 8]
        words = " ".join("{:04x}".format(w & 0xFFFF) for w in chunk)
        print("    {:04x}: {}".format(i, words))


def on_state_change(device, old: int, new: int) -> None:
    if not SHOW["EVENTS"]:
        return
    print(
        "[{}] STATE   {}  {} -> {}".format(
            _now(),
            device.name,
            comm_state_name(old),
            comm_state_name(new),
        )
    )


def on_error(device, frame, exc) -> None:
    """Surface bus + device errors. Bus-level errors carry ``device=None``
    (e.g. transport open failed, connection lost mid-poll) and are the
    user's only way to learn that an unreachable host or a crossed UART
    is silently keeping a bus offline -- so we always print them. Per-
    device errors (poll timeouts, CRC, decode) flow through the same
    path; on a misbehaving meter you'll see one ERR per failed cycle,
    which is informative enough to debug without flooding the console."""
    if not SHOW["ERRORS"]:
        return
    who = device.name if device is not None else "<bus>"
    what = frame.name if frame is not None else "-"
    print(
        "[{}] ERR     {}  {}  {}: {}".format(
            _now(),
            who,
            what,
            type(exc).__name__,
            exc,
        )
    )


# ---------------------------------------------------------------------------
# MicroPython-only network bootstrap
# ---------------------------------------------------------------------------


def setup_network_micropython() -> None:
    """Bring Wi-Fi up from ``secrets.py`` and (optionally) sync NTP.

    Both steps are best-effort: missing ``secrets.py``, missing
    ``WIFI_SSID``, or NTP failure all just log and proceed. Useful when
    the topology is RTU-only -- the device works fine without a network.
    """
    try:
        import secrets
    except ImportError:
        print("note: no secrets.py; skipping Wi-Fi")
        return

    ssid = getattr(secrets, "WIFI_SSID", None)
    if not ssid:
        print("note: secrets.WIFI_SSID not set; skipping Wi-Fi")
    else:
        import network

        wlan = network.WLAN(network.STA_IF)
        wlan.active(True)
        if not wlan.isconnected():
            print("wifi: connecting to", ssid)
            wlan.connect(ssid, getattr(secrets, "WIFI_PASSWORD", "") or "")
            deadline = time.ticks_add(time.ticks_ms(), 30_000)
            while not wlan.isconnected():
                if time.ticks_diff(deadline, time.ticks_ms()) <= 0:
                    print("wifi: timed out -- proceeding without network")
                    return
                time.sleep_ms(200)
        print("wifi: IP =", wlan.ifconfig()[0])

    if getattr(secrets, "SYNC_NTP", True):
        try:
            import ntptime

            host = getattr(secrets, "NTP_HOST", None)
            if host:
                ntptime.host = host
            ntptime.settime()
            t = time.localtime()
            print(
                "ntp: {:04d}-{:02d}-{:02d} {:02d}:{:02d}:{:02d} UTC".format(
                    t[0], t[1], t[2], t[3], t[4], t[5]
                )
            )
        except Exception as exc:
            print("ntp: skipped (", exc, ")")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _print_summary(ctx) -> None:
    """Compact runtime-stats dump for the post-Ctrl-C / end-of-duration
    path. Reads ``ctx.stats()`` (see ``Collector.metrics()`` for the shape)
    and prints buses / devices / frames / writes, skipping empty sections.
    """
    s = ctx.stats()
    print()
    print("=" * 60)
    print("session summary")
    print("=" * 60)

    buses = s.get("buses") or {}
    if buses:
        print("buses:")
        for url, b in buses.items():
            print(
                "  {:<40} opens={} fails={} reconns={}".format(
                    url, b.get("opens", 0), b.get("open_failures", 0), b.get("reconnects", 0)
                )
            )

    devices = s.get("devices") or {}
    if devices:
        print("devices:")
        for name, d in devices.items():
            print(
                "  {:<28} polls={} ok={} err={} states={}".format(
                    name,
                    d.get("polls", 0),
                    d.get("successes", 0),
                    d.get("errors", 0),
                    d.get("state_transitions", 0),
                )
            )

    frames = s.get("frames") or {}
    if frames:
        print("frames:")
        for key, f in frames.items():
            reads = f.get("reads", 0)
            avg = (f.get("total_read_ms", 0) // reads) if reads else 0
            print(
                "  {:<32} reads={} rerr={} derr={} avg={}ms".format(
                    key,
                    reads,
                    f.get("read_errors", 0),
                    f.get("decode_errors", 0),
                    avg,
                )
            )

    w = s.get("writes") or {}
    if w.get("submitted", 0) or w.get("ok", 0) or w.get("failed", 0):
        print(
            "writes: submitted={} ok={} failed={}".format(
                w.get("submitted", 0), w.get("ok", 0), w.get("failed", 0)
            )
        )


def run() -> None:
    if IS_MICROPYTHON:
        setup_network_micropython()

    topo = TOPOLOGY_MICROPYTHON if IS_MICROPYTHON else TOPOLOGY_CPYTHON
    active = " ".join(k.lower() for k in _SHOW_NAMES if SHOW[k])
    print()
    print("=" * 60)
    print("mpModbus sample -- topology:", topo)
    print("show:", active or "(silent)")
    print("=" * 60)

    ctx = mpModbus(
        topo,
        on_reading=on_reading,
        on_persist=on_persist,
        on_state_change=on_state_change,
        on_error=on_error,
        on_raw_registers=on_raw_registers,
    )
    # Blocks until Ctrl-C; the controller's bounded shutdown takes care
    # of closing transports cleanly. Once it returns we print a summary
    # so the operator can see what happened during the session before
    # falling back to the shell / REPL.
    try:
        ctx.run()
    finally:
        if SHOW["STATS"]:
            _print_summary(ctx)


if __name__ == "__main__":
    run()
