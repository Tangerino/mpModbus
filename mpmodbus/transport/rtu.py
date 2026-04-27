"""Modbus RTU transport (serial).

The transport is hardware-agnostic: it talks to any object that looks like a
serial port. The duck-typed interface is:

* ``write(data) -> int | None``  -- synchronous byte write.
* ``read(n)    -> bytes``        -- synchronous read of *up to* ``n`` bytes.
* either ``any() -> int``  *or*  ``in_waiting`` (int property) -- bytes ready.

Both ``pyserial`` (CPython) and ``machine.UART`` (MicroPython) satisfy this.
"""

from .. import const as C
from .._compat import sleep_ms, ticks_diff, ticks_ms
from ..crc import crc16
from ..exceptions import (
    ModbusCRCError,
    ModbusExceptionResponse,
    ModbusInvalidResponseError,
    ModbusTimeoutError,
)
from .base import Transport


def _expected_frame_length(buf, request_fc: int):
    """How many bytes a complete RTU response should occupy, or ``None``
    if the buffer hasn't seen enough yet to decide.

    Layout: ``slave(1) + fc(1) + body(variable) + CRC(2)``. The body length
    depends on the function code in the *response*:

    * Read FCs (1, 2, 3, 4): body = 1 (byte-count) + N data bytes, where
      N is the byte-count value -- so we need at least 3 bytes of buffer.
    * Write echo (5, 6, 15, 16): body = 4 (echo of address + value/qty),
      total frame is always 8.
    * Exception response (rec_fc == request_fc | 0x80): body = 1 (exception
      code), total = 5.

    Falls back to ``None`` for unknown FCs so the caller defers to the
    inter-byte-gap fallback rather than truncating an unfamiliar reply.
    """
    if len(buf) < 2:
        return None
    rec_fc = buf[1]
    # An exception response has the high bit set on the request FC.
    if rec_fc == (request_fc | 0x80):
        return 5
    if rec_fc != request_fc:
        # Some other byte: let the validator surface the mismatch later.
        return None
    if rec_fc in (1, 2, 3, 4):
        if len(buf) < 3:
            return None
        return 3 + buf[2] + 2
    if rec_fc in (5, 6, 15, 16):
        return 8
    return None


class RTUTransport(Transport):
    def __init__(
        self,
        serial,
        response_timeout_ms: int = 1000,
        inter_byte_timeout_ms: int = 20,
        cache_tx_frames: bool = True,
    ):
        self.serial = serial
        self.response_timeout_ms = response_timeout_ms
        self.inter_byte_timeout_ms = inter_byte_timeout_ms
        # Cache pre-built TX frames keyed by (slave_addr, pdu_bytes). Polling
        # loops hit the same (slave, read-holding-registers N M) pattern over
        # and over; the CRC-16 computation is the expensive part. On ESP32
        # this saves meaningful cycles per poll. Set to False to disable.
        self._cache_tx = bool(cache_tx_frames)
        self._tx_cache = {} if self._cache_tx else None

    # -- helpers -----------------------------------------------------------

    def _bytes_available(self) -> int:
        s = self.serial
        if hasattr(s, "any"):
            return s.any()
        if hasattr(s, "in_waiting"):
            return s.in_waiting
        return 0

    async def _flush_input(self) -> None:
        while True:
            n = self._bytes_available()
            if n == 0:
                return
            self.serial.read(n)
            await sleep_ms(0)

    async def _read_response(self, timeout_ms: int, expected_fc=None) -> bytes:
        """Read a Modbus RTU frame from the wire.

        Termination strategy, in priority order:

        1. **Frame length** -- once enough bytes have arrived to determine
           the total response length (function code + byte-count for read
           replies; fixed 8 bytes for write echoes; 5 bytes for exception
           responses), we return immediately. This is the only reliable
           signal on ports where the IDF flushes the hardware FIFO in
           chunks (ESP32 with stock ``rxfifo_full_thresh``) -- a long
           response can have an intra-frame gap of 30-60 ms while the
           remaining bytes wait for the post-stream timeout, which would
           otherwise trip our inter-byte fallback.

        2. **Inter-byte gap** -- safety net for cases where the function
           code is unknown to us (defensive) or the response is malformed
           (so byte-count is bogus). Returns whatever's been collected so
           far; the validator above will reject it cleanly.

        3. **Hard timeout** -- the response_timeout_ms ceiling. Cuts the
           wait if the slave never responds at all.
        """
        deadline = ticks_ms() + timeout_ms
        last_byte_at = None
        buf = bytearray()
        while ticks_diff(deadline, ticks_ms()) > 0:
            n = self._bytes_available()
            if n:
                chunk = self.serial.read(n)
                if chunk:
                    buf.extend(chunk)
                    last_byte_at = ticks_ms()
                    # Fast exit when we know the protocol-prescribed length.
                    if expected_fc is not None:
                        elen = _expected_frame_length(buf, expected_fc)
                        if elen is not None and len(buf) >= elen:
                            return bytes(buf[:elen])
            else:
                # Inter-byte timeout is only the *fallback* signal. Once we
                # know the protocol-prescribed length (because we've parsed
                # enough header bytes) we wait for the full frame or the
                # hard deadline -- otherwise a chunked IDF FIFO flush would
                # trip this timer between the first and second chunks of a
                # long response and we'd return a truncated frame.
                length_known = (
                    expected_fc is not None
                    and _expected_frame_length(buf, expected_fc) is not None
                )
                if (
                    not length_known
                    and last_byte_at is not None
                    and ticks_diff(ticks_ms(), last_byte_at)
                    >= self.inter_byte_timeout_ms
                ):
                    return bytes(buf)
                await sleep_ms(2)
        return bytes(buf)

    # -- public ------------------------------------------------------------

    async def send_receive(self, slave_addr: int, pdu, timeout_ms=None) -> bytes:
        if timeout_ms is None:
            timeout_ms = self.response_timeout_ms
        pdu_bytes = bytes(pdu)
        frame = self._build_frame(slave_addr, pdu_bytes)
        await self._flush_input()
        self.serial.write(frame)
        # Pass the expected FC so ``_read_response`` can return as soon as
        # the frame is complete instead of waiting for inter-byte silence.
        response = await self._read_response(timeout_ms, expected_fc=pdu_bytes[0])
        return self._validate(response, slave_addr, pdu_bytes[0])

    def _build_frame(self, slave_addr: int, pdu_bytes: bytes) -> bytes:
        """Return the on-wire frame for ``(slave_addr, pdu_bytes)``.

        The frame is ``slave + pdu + CRC16(slave + pdu)``. CRC is cached per
        (slave, pdu) pair to avoid recomputation on repeated polls.
        """
        slave_byte = slave_addr & 0xFF
        if self._tx_cache is not None:
            key = (slave_byte, pdu_bytes)
            cached = self._tx_cache.get(key)
            if cached is not None:
                return cached
            head = bytes((slave_byte,)) + pdu_bytes
            frame = head + crc16(head)
            self._tx_cache[key] = frame
            return frame
        head = bytes((slave_byte,)) + pdu_bytes
        return head + crc16(head)

    # -- validation --------------------------------------------------------

    def _validate(self, response: bytes, slave_addr: int, function_code: int) -> bytes:
        if not response:
            raise ModbusTimeoutError("no response from slave {}".format(slave_addr))
        if len(response) < 4:
            raise ModbusInvalidResponseError(
                "response too short ({} bytes)".format(len(response))
            )
        # CRC over everything except the trailing two bytes.
        recv_crc = response[-C.CRC_LENGTH:]
        calc_crc = crc16(response[:-C.CRC_LENGTH])
        if recv_crc != calc_crc:
            raise ModbusCRCError("CRC mismatch")
        if response[0] != slave_addr:
            raise ModbusInvalidResponseError(
                "wrong slave address: got {} expected {}".format(
                    response[0], slave_addr
                )
            )
        rec_fc = response[1]
        if rec_fc == (function_code | C.ERROR_OFFSET):
            if len(response) < 5:
                raise ModbusInvalidResponseError("truncated exception response")
            raise ModbusExceptionResponse(function_code, response[2])
        if rec_fc != function_code:
            raise ModbusInvalidResponseError(
                "function code mismatch: got {} expected {}".format(
                    rec_fc, function_code
                )
            )
        # Body = response between FC and CRC.
        return bytes(response[2:-C.CRC_LENGTH])
