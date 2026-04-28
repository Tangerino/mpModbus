"""Shared test helpers — fakes for the Modbus transport layer.

None of these touch real hardware or sockets. They let us exercise the
client/transport/topology code with deterministic byte-level inputs.
"""

import struct

from mpmodbus.crc import crc16

# ---------------------------------------------------------------------------
# Fake serial port (duck-types pyserial / machine.UART)
# ---------------------------------------------------------------------------


class FakeSerial:
    """In-memory serial.

    * ``feed_response(data)`` -- queue bytes to appear in the RX buffer right
      after the *next* write (the common case for request/response testing).
    * ``seed_input(data)``    -- place bytes in the RX buffer **now**, before
      any write (use this to simulate stale leftover bytes).
    * ``tx``                  -- list of bytes, one per ``write()``.
    """

    def __init__(self):
        self._rx = bytearray()
        self._after_write = []  # responses delivered FIFO on subsequent writes
        self.tx = []

    # injection
    def feed_response(self, data):
        self._after_write.append(bytes(data))

    def seed_input(self, data):
        self._rx.extend(data)

    # serial duck-type
    def any(self):
        return len(self._rx)

    @property
    def in_waiting(self):
        return len(self._rx)

    def read(self, n):
        chunk = bytes(self._rx[:n])
        # MicroPython's bytearray doesn't support slice deletion (``del buf[:n]``);
        # rebuild instead so this fake works on both runtimes.
        self._rx = bytearray(self._rx[n:])
        return chunk

    def write(self, data):
        self.tx.append(bytes(data))
        if self._after_write:
            self._rx.extend(self._after_write.pop(0))
        return len(data)


def make_rtu_response(slave_addr, function_code, body):
    """Wrap ``body`` in slave addr + FC + CRC for RTU testing."""
    head = bytes((slave_addr, function_code)) + bytes(body)
    return head + crc16(head)


def make_rtu_exception(slave_addr, function_code, exception_code):
    head = bytes((slave_addr, function_code | 0x80, exception_code))
    return head + crc16(head)


# ---------------------------------------------------------------------------
# Fake asyncio streams (for the TCP transport)
# ---------------------------------------------------------------------------


class FakeReader:
    def __init__(self):
        self._buf = bytearray()

    def feed(self, data):
        self._buf.extend(data)

    async def read(self, n):
        if not self._buf:
            # In real asyncio.StreamReader.read returns when data arrives or EOF.
            # For tests, a single chunk-at-a-time pattern is enough; if empty
            # signal EOF so callers raise the right error.
            return b""
        chunk = bytes(self._buf[:n])
        # MicroPython's bytearray doesn't support slice deletion -- rebuild.
        self._buf = bytearray(self._buf[n:])
        return chunk


class FakeWriter:
    def __init__(self):
        self.buf = bytearray()
        self.closed = False

    def write(self, data):
        self.buf.extend(data)

    async def drain(self):
        return None

    def close(self):
        self.closed = True

    async def wait_closed(self):
        return None


def make_mbap_response(tid, unit_id, pdu):
    """Build an MBAP frame around ``pdu``."""
    header = struct.pack(">HHHB", tid, 0, len(pdu) + 1, unit_id)
    return header + bytes(pdu)
