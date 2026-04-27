"""Tests for the high-level :class:`mpModbus` controller and the
URL-driven transport factory."""


from mpmodbus import mpModbus
from mpmodbus.app import (
    _make_tcp_transport,
    _parse_bus_url,
    _parse_query,
    make_transport_factory,
)
from mpmodbus.transport import TCPTransport
from tests._framework import assert_equal, assert_raises, assert_true

# ---------------------------------------------------------------------------
# URL parsing
# ---------------------------------------------------------------------------

def test_parse_query_empty_returns_empty_dict():
    assert_equal(_parse_query(""), {})


def test_parse_query_single_pair():
    assert_equal(_parse_query("baud=9600"), {"baud": "9600"})


def test_parse_query_multiple_pairs():
    q = _parse_query("baud=9600&bits=8&parity=N")
    assert_equal(q["baud"], "9600")
    assert_equal(q["bits"], "8")
    assert_equal(q["parity"], "N")


def test_parse_query_skips_empty_segments():
    q = _parse_query("&baud=9600&&bits=8&")
    assert_equal(q, {"baud": "9600", "bits": "8"})


def test_parse_bus_url_tcp():
    scheme, body, q = _parse_bus_url("modbus_tcp://10.0.0.5:1502")
    assert_equal(scheme, "modbus_tcp")
    assert_equal(body, "10.0.0.5:1502")
    assert_equal(q, {})


def test_parse_bus_url_rtu_with_query():
    scheme, body, q = _parse_bus_url(
        "modbus_rtu://2?baud=9600&tx=20&rx=35"
    )
    assert_equal(scheme, "modbus_rtu")
    assert_equal(body, "2")
    assert_equal(q, {"baud": "9600", "tx": "20", "rx": "35"})


def test_parse_bus_url_rtu_device_path_with_query():
    scheme, body, q = _parse_bus_url(
        "modbus_rtu:///dev/ttyUSB0?baud=19200&parity=E"
    )
    # Leading slash is preserved -- ``_make_rtu_*`` decides how to use it.
    assert_equal(scheme, "modbus_rtu")
    assert_equal(body, "/dev/ttyUSB0")
    assert_equal(q["baud"], "19200")
    assert_equal(q["parity"], "E")


def test_parse_bus_url_missing_scheme_raises():
    with assert_raises(ValueError):
        _parse_bus_url("just-a-string")


# ---------------------------------------------------------------------------
# TCP factory branch
# ---------------------------------------------------------------------------

def test_make_tcp_transport_default_port():
    t = _make_tcp_transport("host.example", {})
    assert_true(isinstance(t, TCPTransport))
    assert_equal(t.host, "host.example")
    assert_equal(t.port, 502)


def test_make_tcp_transport_explicit_port():
    t = _make_tcp_transport("host.example:1502", {})
    assert_equal(t.port, 1502)


def test_make_tcp_transport_rejects_empty_host():
    with assert_raises(ValueError):
        _make_tcp_transport("", {})


def test_make_tcp_transport_response_timeout_query_param():
    t = _make_tcp_transport("h", {"response_timeout_ms": "7500"})
    assert_equal(t.response_timeout_ms, 7500)


def test_make_transport_factory_dispatches_to_tcp():
    f = make_transport_factory()
    t = f("modbus_tcp://10.0.0.5:1502")
    assert_true(isinstance(t, TCPTransport))


def test_make_transport_factory_rejects_unknown_scheme():
    f = make_transport_factory()
    with assert_raises(ValueError):
        f("modbus_zigbee://whatever")


# ---------------------------------------------------------------------------
# mpModbus lifecycle (TCP only -- RTU needs pyserial / machine.UART)
# ---------------------------------------------------------------------------

# A tiny topology + driver pair we can write to a temp file and load.
_TOPO_JSON = """[
  {
    "name": "modbus_tcp://1.2.3.4:502",
    "enabled": false,
    "devices": [
      {"node": 1, "name": "d1", "type": "TINY",
       "polling_interval": 0.05, "timeout": 1.0, "retries": 0}
    ]
  }
]
"""

_DRIVER_JSON = """{
  "name": "TINY",
  "offset": 0,
  "frames": [
    {"name": "f", "function": 3, "start_register": 0, "register_count": 1,
     "maps": [{"register": 0, "format": "uint16", "name": "v"}]}
  ]
}
"""


def _mkdtemp():
    """Cross-runtime temp-directory creator.

    CPython has ``tempfile.mkdtemp``. MicroPython has neither ``tempfile``
    nor ``shutil`` -- fall back to a uniquely-named directory in the CWD,
    cleaned up by :func:`_rmtree`.
    """
    try:
        import tempfile
        return tempfile.mkdtemp()
    except ImportError:
        import os
        import time
        try:
            stamp = time.ticks_ms()
        except AttributeError:
            stamp = int(time.time() * 1000)
        path = "_test_tmp_{}".format(stamp)
        os.mkdir(path)
        return path


def _rmtree(path):
    """Cross-runtime recursive ``rm -rf`` of a directory tree.

    Uses ``shutil.rmtree`` on CPython; on MicroPython walks the tree by
    hand using ``os.listdir`` (succeeds on dirs, raises ``OSError`` on
    files -- that's our type test, since ``os.path`` is also missing on
    some MP ports).
    """
    try:
        import shutil
        shutil.rmtree(path, ignore_errors=True)
        return
    except ImportError:
        pass
    import os
    try:
        for entry in os.listdir(path):
            full = path + "/" + entry
            try:
                os.listdir(full)        # raises if it's a file
                _rmtree(full)
            except OSError:
                try:
                    os.remove(full)
                except OSError:
                    pass
        os.rmdir(path)
    except OSError:
        pass


def _write_fixture(tmpdir):
    """Write a topology + drivers/ tree into ``tmpdir`` and return the
    topology path. Uses plain file writes so this works on MicroPython too."""
    import os
    drivers = tmpdir + "/drivers"
    topologies = tmpdir + "/topologies"
    try:
        os.mkdir(drivers)
    except OSError:
        pass
    try:
        os.mkdir(topologies)
    except OSError:
        pass
    topo_path = topologies + "/t.json"
    with open(drivers + "/TINY.json", "w") as f:
        f.write(_DRIVER_JSON)
    with open(topo_path, "w") as f:
        f.write(_TOPO_JSON)
    return topo_path


async def test_mpmodbus_loads_topology_and_drivers_on_construction():
    tmp = _mkdtemp()
    try:
        topo = _write_fixture(tmp)
        ctx = mpModbus(topo)
        loaded, failed, unresolved = ctx.load_summary()
        assert_equal(len(loaded), 1)
        assert_equal(len(failed), 0)
        assert_equal(unresolved, [])
        assert_equal(len(ctx.topology.buses), 1)
    finally:
        _rmtree(tmp)


async def test_mpmodbus_default_drivers_dir_is_sibling_of_topology():
    """``config/topologies/foo.json`` -> ``config/drivers``."""
    tmp = _mkdtemp()
    try:
        topo = _write_fixture(tmp)
        ctx = mpModbus(topo)
        assert_true(ctx.drivers_dir.endswith("drivers"))
        assert_true("topologies" not in ctx.drivers_dir)
    finally:
        _rmtree(tmp)


async def test_mpmodbus_start_stop_lifecycle():
    """``start`` flips the running flag; ``stop`` clears it."""
    tmp = _mkdtemp()
    try:
        topo = _write_fixture(tmp)
        ctx = mpModbus(topo)  # bus is enabled=False, so no transport opens
        assert_equal(ctx.running, False)
        await ctx.start()
        assert_equal(ctx.running, True)
        await ctx.stop()
        assert_equal(ctx.running, False)
        # Idempotent.
        await ctx.start()
        await ctx.start()
        assert_equal(ctx.running, True)
        await ctx.stop()
        await ctx.stop()
        assert_equal(ctx.running, False)
    finally:
        _rmtree(tmp)


async def test_mpmodbus_restart_rebuilds_collector():
    """``restart`` reloads topology + drivers and replaces the Collector."""
    tmp = _mkdtemp()
    try:
        topo = _write_fixture(tmp)
        ctx = mpModbus(topo)
        await ctx.start()
        c1 = ctx.collector
        await ctx.restart()
        c2 = ctx.collector
        assert_true(c1 is not c2,
                    "expected restart() to build a new Collector instance")
        await ctx.stop()
    finally:
        _rmtree(tmp)


async def test_mpmodbus_stats_returns_metrics_shape():
    tmp = _mkdtemp()
    try:
        topo = _write_fixture(tmp)
        ctx = mpModbus(topo)
        s = ctx.stats()
        # Same shape as Collector.metrics().
        assert_true("buses" in s)
        assert_true("devices" in s)
        assert_true("frames" in s)
        assert_true("writes" in s)
    finally:
        _rmtree(tmp)


def test_mpmodbus_device_lookup_by_name():
    """``ctx.device(name)`` resolves to the matching topology Device."""
    tmp = _mkdtemp()
    try:
        topo = _write_fixture(tmp)
        ctx = mpModbus(topo)
        d = ctx.device("d1")
        assert_equal(d.name, "d1")
        assert_equal(d.node, 1)
        # Pass-through when the caller already has the Device object.
        assert_true(ctx.device(d) is d)
    finally:
        _rmtree(tmp)


def test_mpmodbus_device_lookup_unknown_name_raises():
    tmp = _mkdtemp()
    try:
        topo = _write_fixture(tmp)
        ctx = mpModbus(topo)
        with assert_raises(KeyError):
            ctx.device("not-in-topology")
    finally:
        _rmtree(tmp)


def test_mpmodbus_write_before_start_raises():
    """Writes must be queued after ``start()`` -- before that the bus has
    no queue, so attempting to ``write`` raises a clear RuntimeError when
    the returned coroutine is awaited."""
    tmp = _mkdtemp()
    try:
        topo = _write_fixture(tmp)
        ctx = mpModbus(topo)
        # ``submit_write`` (and therefore ``write``) raises eagerly when the
        # collector hasn't been started.
        with assert_raises(RuntimeError):
            ctx.write_register("d1", 4001, 42)
    finally:
        _rmtree(tmp)
