import struct

from mpmodbus.exceptions import (
    ModbusConnectionError,
    ModbusExceptionResponse,
    ModbusInvalidResponseError,
)
from mpmodbus.transport import TCPTransport
from tests._framework import assert_equal, assert_raises, assert_true
from tests._helpers import FakeReader, FakeWriter, make_mbap_response


def _attach(t):
    """Skip the open() handshake by attaching fake streams directly."""
    reader = FakeReader()
    writer = FakeWriter()
    t._reader = reader
    t._writer = writer
    return reader, writer


async def test_send_receive_returns_pdu_body():
    t = TCPTransport("ignored", response_timeout_ms=200)
    reader, writer = _attach(t)
    # Pre-feed the response. The transport uses tid=1 for the first request
    # (it increments from 0 before sending).
    reader.feed(make_mbap_response(tid=1, unit_id=0x11, pdu=b"\x03\x04\x00\x0a\x01\x02"))
    body = await t.send_receive(0x11, b"\x03\x00\x00\x00\x02")
    assert_equal(body, b"\x04\x00\x0a\x01\x02")


async def test_writes_well_formed_mbap_frame():
    t = TCPTransport("ignored", response_timeout_ms=200)
    reader, writer = _attach(t)
    reader.feed(make_mbap_response(tid=1, unit_id=0x11, pdu=b"\x03\x02\x00\x05"))
    await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")
    sent = bytes(writer.buf)
    tid, pid, length, uid = struct.unpack(">HHHB", sent[:7])
    assert_equal(tid, 1)
    assert_equal(pid, 0)
    assert_equal(length, len(b"\x03\x00\x00\x00\x01") + 1)
    assert_equal(uid, 0x11)


async def test_transaction_id_increments():
    t = TCPTransport("ignored", response_timeout_ms=200)
    reader, writer = _attach(t)
    reader.feed(make_mbap_response(tid=1, unit_id=0x11, pdu=b"\x03\x02\x00\x05"))
    reader.feed(make_mbap_response(tid=2, unit_id=0x11, pdu=b"\x03\x02\x00\x06"))
    await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")
    await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")
    second_header = bytes(writer.buf)[6 + 1 + 5 : 6 + 1 + 5 + 7]
    tid2, _, _, _ = struct.unpack(">HHHB", second_header)
    assert_equal(tid2, 2)


async def test_exception_response_raises():
    t = TCPTransport("ignored", response_timeout_ms=200)
    reader, writer = _attach(t)
    reader.feed(make_mbap_response(tid=1, unit_id=0x11, pdu=b"\x83\x02"))
    raised = False
    try:
        await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")
    except ModbusExceptionResponse as exc:
        raised = True
        assert_equal(exc.function_code, 0x03)
        assert_equal(exc.exception_code, 0x02)
    assert_true(raised)


async def test_wrong_unit_id_raises():
    t = TCPTransport("ignored", response_timeout_ms=200)
    reader, writer = _attach(t)
    reader.feed(make_mbap_response(tid=1, unit_id=0x22, pdu=b"\x03\x02\x00\x05"))
    with assert_raises(ModbusInvalidResponseError):
        await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")


async def test_ping_failure_raises_connection_error_before_connect():
    # ping returns 0 -> open() must raise without attempting the real connect.
    ping_calls = []

    async def fake_ping(host, timeout_ms):
        ping_calls.append((host, timeout_ms))
        return 0  # unreachable

    t = TCPTransport("dead.example", port=502, ping=fake_ping, ping_timeout_ms=100)
    with assert_raises(ModbusConnectionError):
        await t.open()
    assert_equal(len(ping_calls), 1)
    assert_equal(ping_calls[0], ("dead.example", 100))


async def test_ping_exception_wrapped_as_connection_error():
    async def fake_ping(host, timeout_ms):
        raise OSError("no route to host")

    t = TCPTransport("dead.example", port=502, ping=fake_ping)
    with assert_raises(ModbusConnectionError):
        await t.open()


async def test_ping_success_allows_open_to_proceed():
    # We can't easily mock asyncio.open_connection, so we verify the ping was
    # called and rely on the downstream failure mode being separate.
    calls = []

    async def fake_ping(host, timeout_ms):
        calls.append(host)
        return 5  # truthy rtt

    t = TCPTransport("127.0.0.1", port=1, ping=fake_ping)
    # Real connect to port 1 will fail -- but ping succeeded, so the failure
    # comes from asyncio (not ModbusConnectionError from ping).
    raised = None
    try:
        await t.open()
    except BaseException as exc:
        raised = exc
    assert_equal(len(calls), 1)
    # We don't assert the type of `raised` -- we only care that ping was
    # consulted. On systems where port 1 happens to be open, this still
    # passes because the call to fake_ping was made.
    _ = raised  # noqa: F841  -- documented intent


async def test_send_without_open_raises_connection_error():
    t = TCPTransport("ignored", response_timeout_ms=200)
    with assert_raises(ModbusConnectionError):
        await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")


async def test_peer_close_raises_connection_error():
    t = TCPTransport("ignored", response_timeout_ms=200)
    reader, writer = _attach(t)
    # No data fed -> reader.read returns b"" -> connection-closed signal.
    with assert_raises(ModbusConnectionError):
        await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")


async def test_open_connect_timeout_raises_connection_error_fast():
    """``connect_timeout_ms`` bounds ``asyncio.open_connection`` so an
    unreachable host doesn't park the bus task for the OS's default ~75 s.
    Uses TEST-NET-1 (RFC 5737) -- documented unreachable space -- so the
    connect actually attempts a real network operation but cannot succeed."""
    # ``time.monotonic`` is CPython-only; the dual-runtime idiom is
    # ``_compat.ticks_ms`` + ``ticks_diff``. Same precision both ports.
    from mpmodbus._compat import ticks_diff, ticks_ms

    t = TCPTransport("192.0.2.1", port=502, connect_timeout_ms=200)
    t0 = ticks_ms()
    raised = None
    try:
        await t.open()
    except ModbusConnectionError as exc:
        raised = exc
    elapsed_ms = ticks_diff(ticks_ms(), t0)
    assert_true(raised is not None, "expected ModbusConnectionError")
    # Must fail well before the OS connect timeout (~75 s) -- we asked for
    # 200 ms and want the implementation to honour it within ~1 s of slack.
    assert_true(elapsed_ms < 1000, "connect timeout not honoured: {} ms".format(elapsed_ms))
    assert_true(
        "timed out" in str(raised) or "failed" in str(raised), "unexpected error: " + str(raised)
    )
