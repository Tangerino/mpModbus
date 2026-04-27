"""Abstract Modbus transport.

A transport hides framing concerns (RTU CRC, TCP MBAP) from the high-level
client. Subclasses implement :meth:`send_receive` which:

* builds the wire frame around the supplied PDU,
* writes it to the underlying medium,
* reads and validates the response,
* and returns the response *body* — the bytes after the function code and
  before any framing trailer.

Exception responses are surfaced as :class:`mpmodbus.exceptions.ModbusExceptionResponse`.
Timeouts as :class:`mpmodbus.exceptions.ModbusTimeoutError`. Other framing
problems as :class:`mpmodbus.exceptions.ModbusInvalidResponseError`.
"""


class Transport:
    async def open(self) -> None:
        """Initialize the underlying medium. Idempotent. Default no-op."""
        return None

    async def close(self) -> None:
        """Release the underlying medium. Idempotent. Default no-op."""
        return None

    async def send_receive(self, slave_addr: int, pdu, timeout_ms=None) -> bytes:
        raise NotImplementedError
