from mpmodbus.exceptions import (
    ModbusCRCError,
    ModbusExceptionResponse,
    ModbusInvalidResponseError,
    ModbusTimeoutError,
)
from mpmodbus.transport import RTUTransport
from tests._framework import assert_equal, assert_raises, assert_true
from tests._helpers import FakeSerial, make_rtu_exception, make_rtu_response


def _transport(serial):
    return RTUTransport(serial, response_timeout_ms=200, inter_byte_timeout_ms=5)


async def test_send_receive_returns_pdu_body():
    serial = FakeSerial()
    # Read holding registers response: byte_count=4, two regs.
    serial.feed_response(make_rtu_response(0x11, 0x03, b"\x04\x00\x0A\x01\x02"))
    t = _transport(serial)
    body = await t.send_receive(0x11, b"\x03\x00\x00\x00\x02")
    assert_equal(body, b"\x04\x00\x0A\x01\x02")


class _ChunkedSerial:
    """FakeSerial-like, but exposes only a fixed-size window per ``any()``.

    Models the ESP32 IDF behaviour: stock ``rxfifo_full_thresh`` flushes
    the hardware FIFO in chunks of ~120 bytes during continuous reception,
    leaving the remainder hidden until ``timeout_char`` of post-stream
    silence elapses. Used to verify ``RTUTransport`` stitches the chunks
    together via frame-length termination instead of giving up on the
    inter-byte gap.

    The response is queued via ``queue_response`` and only becomes visible
    after the next ``write()`` -- mirrors how ``FakeSerial.feed_response``
    works, so ``_flush_input`` doesn't accidentally consume the bytes.
    """

    def __init__(self, chunk_size, gap_polls):
        self._rx = bytearray()
        self._pending = None
        self._chunk = chunk_size
        self._gap_polls = gap_polls
        self._polls_since_chunk = 0
        self._exposed = 0
        self._seen_a_chunk = False
        self.tx = []

    def queue_response(self, data):
        self._pending = bytes(data)

    def any(self):
        if self._exposed == 0 and len(self._rx) > 0:
            if not self._seen_a_chunk:
                self._exposed = min(self._chunk, len(self._rx))
                self._polls_since_chunk = 0
            else:
                self._polls_since_chunk += 1
                if self._polls_since_chunk >= self._gap_polls:
                    self._exposed = min(self._chunk, len(self._rx))
                    self._polls_since_chunk = 0
        return self._exposed

    def read(self, n):
        n = min(n, self._exposed)
        chunk = bytes(self._rx[:n])
        self._rx = bytearray(self._rx[n:])
        self._exposed -= n
        if self._exposed == 0 and len(self._rx) > 0:
            self._seen_a_chunk = True
        return chunk

    def write(self, data):
        self.tx.append(bytes(data))
        if self._pending is not None:
            self._rx.extend(self._pending)
            self._pending = None
            self._seen_a_chunk = False
            self._exposed = 0
            self._polls_since_chunk = 0
        return len(data)


async def test_long_response_arriving_in_chunks_is_stitched_via_frame_length():
    """ESP32 IDF flushes long responses in pieces.

    Without frame-length-based termination, the inter-byte timeout fires
    between chunks and we'd CRC a truncated frame. With it, we keep
    reading until the byte-count-derived total length is satisfied.
    """
    # 76 holding registers -> 152 data bytes + 1 byte_count + 2 hdr + 2 CRC = 157
    payload = bytes((152,)) + bytes(range(152))
    response = make_rtu_response(0x03, 0x03, payload)
    assert_equal(len(response), 157)

    # Expose first 120 bytes, then make ``any()`` return 0 for many polls
    # before the remaining 37 bytes become visible. The inter-byte timeout
    # (5 ms) would trip during the gap and truncate the frame in the old
    # code path. Use a longer ``response_timeout_ms`` here than the file
    # default so MicroPython's coarse asyncio scheduling tick (typically
    # 10 ms per ``sleep_ms(2)`` round-up) doesn't run out the hard deadline.
    serial = _ChunkedSerial(chunk_size=120, gap_polls=15)
    serial.queue_response(response)
    t = RTUTransport(serial, response_timeout_ms=2000, inter_byte_timeout_ms=5)
    body = await t.send_receive(0x03, b"\x03\x00\x00\x00\x4C")
    # body is the bytes between FC and CRC -- byte_count + 152 data bytes.
    assert_equal(len(body), 153)
    assert_equal(body[0], 152)
    assert_equal(body[1:], bytes(range(152)))


async def test_tx_frame_includes_slave_and_crc():
    serial = FakeSerial()
    serial.feed_response(make_rtu_response(0x11, 0x03, b"\x02\x00\x05"))
    t = _transport(serial)
    await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")
    sent = serial.tx[0]
    # slave + pdu + crc
    assert_equal(sent[0], 0x11)
    assert_equal(sent[1], 0x03)
    assert_equal(len(sent), 8)


async def test_crc_error_raises():
    serial = FakeSerial()
    bad = bytearray(make_rtu_response(0x11, 0x03, b"\x02\x00\x05"))
    bad[-1] ^= 0xFF  # corrupt CRC
    serial.feed_response(bytes(bad))
    t = _transport(serial)
    with assert_raises(ModbusCRCError):
        await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")


async def test_exception_response_raises_with_codes():
    serial = FakeSerial()
    serial.feed_response(make_rtu_exception(0x11, 0x03, 0x02))
    t = _transport(serial)
    raised = False
    try:
        await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")
    except ModbusExceptionResponse as exc:
        raised = True
        assert_equal(exc.function_code, 0x03)
        assert_equal(exc.exception_code, 0x02)
    assert_true(raised)


async def test_wrong_slave_raises():
    serial = FakeSerial()
    serial.feed_response(make_rtu_response(0x22, 0x03, b"\x02\x00\x05"))
    t = _transport(serial)
    with assert_raises(ModbusInvalidResponseError):
        await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")


async def test_no_response_raises_timeout():
    serial = FakeSerial()
    t = _transport(serial)
    with assert_raises(ModbusTimeoutError):
        await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")


async def test_tx_frame_cache_reuses_prebuilt_frame():
    # Two identical calls -> the second uses the cached frame; bytes on wire
    # are exactly equal.
    serial = FakeSerial()
    serial.feed_response(make_rtu_response(0x11, 0x03, b"\x02\x00\x05"))
    serial.feed_response(make_rtu_response(0x11, 0x03, b"\x02\x00\x05"))
    t = _transport(serial)
    pdu = b"\x03\x00\x00\x00\x01"
    await t.send_receive(0x11, pdu)
    await t.send_receive(0x11, pdu)
    assert_equal(len(serial.tx), 2)
    assert_equal(serial.tx[0], serial.tx[1])
    # Cache holds exactly one entry for the (slave, pdu) key.
    assert_equal(len(t._tx_cache), 1)


async def test_tx_frame_cache_distinguishes_different_pdus():
    serial = FakeSerial()
    for _ in range(2):
        serial.feed_response(make_rtu_response(0x11, 0x03, b"\x02\x00\x05"))
    t = _transport(serial)
    await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")
    await t.send_receive(0x11, b"\x03\x00\x00\x00\x02")
    assert_equal(len(t._tx_cache), 2)


async def test_tx_frame_cache_can_be_disabled():
    serial = FakeSerial()
    serial.feed_response(make_rtu_response(0x11, 0x03, b"\x02\x00\x05"))
    t = RTUTransport(serial, response_timeout_ms=200, inter_byte_timeout_ms=5,
                     cache_tx_frames=False)
    await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")
    assert_equal(t._tx_cache, None)


async def test_flushes_pending_input_before_send():
    serial = FakeSerial()
    # Stale bytes already sitting in the input buffer when send_receive is called
    serial.seed_input(b"\xDE\xAD\xBE\xEF")
    # Real response that should be returned
    serial.feed_response(make_rtu_response(0x11, 0x03, b"\x02\x00\x05"))
    t = _transport(serial)
    body = await t.send_receive(0x11, b"\x03\x00\x00\x00\x01")
    assert_equal(body, b"\x02\x00\x05")
