"""Modbus TCP transport (MBAP-framed PDU over a stream).

Uses ``asyncio.open_connection`` which is supported on both CPython and
MicroPython 1.21+.
"""

import struct

from .. import const as C
from ..exceptions import (
    ModbusConnectionError,
    ModbusExceptionResponse,
    ModbusInvalidResponseError,
    ModbusTimeoutError,
)
from .base import Transport


class TCPTransport(Transport):
    def __init__(
        self,
        host: str,
        port: int = 502,
        response_timeout_ms: int = 3000,
        connect_timeout_ms: int = 5000,
        ping=None,
        ping_timeout_ms: int = 1500,
    ):
        """
        Parameters
        ----------
        connect_timeout_ms : int
            Hard ceiling on ``asyncio.open_connection``. Without this, an
            unreachable host parks the bus task for the OS's default TCP
            connect timeout (~75 s on macOS / Linux), making the
            Collector look hung even though it's just waiting on the
            kernel. 5 s is plenty for a same-LAN device. Set 0 to
            disable.
        ping : async callable, optional
            ``await ping(host, timeout_ms) -> rtt_ms`` or 0/None/False on
            failure. When provided, :meth:`open` calls it **before**
            ``asyncio.open_connection``. This is the recommended escape
            hatch for MicroPython/ESP32 where ``socket.connect`` can block
            for many seconds on a dead host -- ping fails fast with a
            controllable timeout. Leave as ``None`` on CPython, where
            ``connect_timeout_ms`` already gives you fast-fail.
        ping_timeout_ms : int
            Timeout passed to ``ping``. Default 1500 ms.
        """
        self.host = host
        self.port = port
        self.response_timeout_ms = response_timeout_ms
        self.connect_timeout_ms = int(connect_timeout_ms)
        self._ping = ping
        self.ping_timeout_ms = int(ping_timeout_ms)
        self._reader = None
        self._writer = None
        self._tid = 0

    async def open(self) -> None:
        if self._reader is not None and self._writer is not None:
            return
        if self._ping is not None:
            try:
                rtt = await self._ping(self.host, self.ping_timeout_ms)
            except Exception as exc:
                # No ``from exc`` -- MicroPython warns on PEP 3134 chaining;
                # the cause's text is already folded into the message below.
                raise ModbusConnectionError(
                    "ping {} raised {}: {}".format(self.host, type(exc).__name__, exc)
                )
            if not rtt:
                raise ModbusConnectionError("ping {} failed (host unreachable)".format(self.host))
        import asyncio

        try:
            if self.connect_timeout_ms > 0:
                # ``wait_for`` cancels ``open_connection`` on timeout, which
                # in turn closes the half-open kernel socket -- no leaks.
                self._reader, self._writer = await asyncio.wait_for(
                    asyncio.open_connection(self.host, self.port),
                    self.connect_timeout_ms / 1000.0,
                )
            else:
                self._reader, self._writer = await asyncio.open_connection(self.host, self.port)
        except asyncio.TimeoutError:
            raise ModbusConnectionError(
                "connect to {}:{} timed out after {} ms".format(
                    self.host, self.port, self.connect_timeout_ms
                )
            )
        except OSError as exc:
            # Refused / unreachable / DNS failure / etc. -- surface as a
            # connection error so the bus loop reconnect path picks it up.
            # Cause type + message are folded in via ``format(exc)``.
            raise ModbusConnectionError(
                "connect to {}:{} failed: {}: {}".format(
                    self.host, self.port, type(exc).__name__, exc
                )
            )

    async def close(self) -> None:
        w = self._writer
        self._writer = None
        self._reader = None
        if w is None:
            return
        try:
            w.close()
        except Exception:
            pass
        wait_closed = getattr(w, "wait_closed", None)
        if wait_closed is not None:
            try:
                res = wait_closed()
                if res is not None:
                    await res
            except Exception:
                pass

    async def send_receive(self, slave_addr: int, pdu, timeout_ms=None) -> bytes:
        if self._writer is None or self._reader is None:
            raise ModbusConnectionError("transport not open")
        if timeout_ms is None:
            timeout_ms = self.response_timeout_ms
        import asyncio

        # ``asyncio.TimeoutError`` is the portable name (MicroPython's asyncio
        # does not expose a builtin ``TimeoutError``; CPython 3.11+ aliases
        # the two). Catch the asyncio one directly so both runtimes work.
        try:
            return await asyncio.wait_for(
                self._send_receive(slave_addr, pdu),
                timeout_ms / 1000.0,
            )
        except asyncio.TimeoutError:
            # No ``raise ... from`` -- MicroPython warns on PEP 3134
            # chaining at runtime ("exception chaining not supported").
            raise ModbusTimeoutError("no response from unit {}".format(slave_addr))

    async def _send_receive(self, slave_addr, pdu):
        self._tid = (self._tid + 1) & 0xFFFF
        mbap = struct.pack(">HHHB", self._tid, 0, len(pdu) + 1, slave_addr & 0xFF)
        try:
            self._writer.write(mbap + bytes(pdu))
            drain = getattr(self._writer, "drain", None)
            if drain is not None:
                res = drain()
                if res is not None:
                    await res
        except OSError as e:
            # ``format(e)`` keeps the original errno text; no ``from e`` so
            # MicroPython doesn't emit "exception chaining not supported".
            raise ModbusConnectionError("write failed: {}".format(e))

        header = await self._read_exactly(C.MBAP_HDR_LENGTH)
        rec_tid, rec_pid, rec_len, rec_uid = struct.unpack(">HHHB", header)
        if rec_pid != 0:
            raise ModbusInvalidResponseError("invalid protocol id {}".format(rec_pid))
        if rec_uid != (slave_addr & 0xFF):
            raise ModbusInvalidResponseError(
                "wrong unit id: got {} expected {}".format(rec_uid, slave_addr)
            )
        if rec_len < 2:
            raise ModbusInvalidResponseError("declared length too small: {}".format(rec_len))
        body = await self._read_exactly(rec_len - 1)
        rec_fc = body[0]
        if rec_fc == (pdu[0] | C.ERROR_OFFSET):
            if len(body) < 2:
                raise ModbusInvalidResponseError("truncated exception response")
            raise ModbusExceptionResponse(pdu[0], body[1])
        if rec_fc != pdu[0]:
            raise ModbusInvalidResponseError(
                "function code mismatch: got {} expected {}".format(rec_fc, pdu[0])
            )
        return bytes(body[1:])

    async def _read_exactly(self, n):
        buf = bytearray()
        while len(buf) < n:
            try:
                chunk = await self._reader.read(n - len(buf))
            except OSError as e:
                # See ``_send_receive`` -- same MicroPython warning avoidance.
                raise ModbusConnectionError("read failed: {}".format(e))
            if not chunk:
                raise ModbusConnectionError("connection closed by peer")
            buf.extend(chunk)
        return bytes(buf)
