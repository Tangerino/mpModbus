"""High-level async Modbus client.

A :class:`ModbusClient` wraps any :class:`mpmodbus.transport.Transport` and
exposes the standard Modbus operations as async methods that return Python
values (lists of bools/ints, booleans for write-acks).
"""

from . import pdu as PDU


class ModbusClient:
    def __init__(self, transport, slave_addr: int = 1):
        self.transport = transport
        self.slave_addr = int(slave_addr)

    async def open(self) -> None:
        await self.transport.open()

    async def close(self) -> None:
        await self.transport.close()

    # -- read --------------------------------------------------------------

    async def read_coils(
        self, address: int, quantity: int, slave_addr=None, timeout_ms=None
    ) -> list:
        body = await self._exchange(PDU.read_coils(address, quantity), slave_addr, timeout_ms)
        return PDU.parse_bits_response(body[1:], quantity)

    async def read_discrete_inputs(
        self,
        address: int,
        quantity: int,
        slave_addr=None,
        timeout_ms=None,
    ) -> list:
        body = await self._exchange(
            PDU.read_discrete_inputs(address, quantity), slave_addr, timeout_ms
        )
        return PDU.parse_bits_response(body[1:], quantity)

    async def read_holding_registers(
        self,
        address: int,
        quantity: int,
        signed: bool = False,
        slave_addr=None,
        timeout_ms=None,
    ) -> list:
        body = await self._exchange(
            PDU.read_holding_registers(address, quantity), slave_addr, timeout_ms
        )
        return PDU.parse_registers_response(body[1:], signed=signed)

    async def read_input_registers(
        self,
        address: int,
        quantity: int,
        signed: bool = False,
        slave_addr=None,
        timeout_ms=None,
    ) -> list:
        body = await self._exchange(
            PDU.read_input_registers(address, quantity), slave_addr, timeout_ms
        )
        return PDU.parse_registers_response(body[1:], signed=signed)

    # -- write -------------------------------------------------------------

    async def write_single_coil(
        self,
        address: int,
        value,
        slave_addr=None,
        timeout_ms=None,
    ) -> bool:
        body = await self._exchange(PDU.write_single_coil(address, value), slave_addr, timeout_ms)
        echo_addr, echo_val = PDU.parse_write_single_response(body)
        expected_val = 0xFF00 if value else 0x0000
        return echo_addr == address and echo_val == expected_val

    async def write_single_register(
        self,
        address: int,
        value: int,
        signed: bool = False,
        slave_addr=None,
        timeout_ms=None,
    ) -> bool:
        body = await self._exchange(
            PDU.write_single_register(address, value, signed=signed),
            slave_addr,
            timeout_ms,
        )
        echo_addr, echo_val = PDU.parse_write_single_response(body)
        expected_val = value & 0xFFFF
        return echo_addr == address and echo_val == expected_val

    async def write_multiple_coils(
        self,
        address: int,
        values,
        slave_addr=None,
        timeout_ms=None,
    ) -> bool:
        body = await self._exchange(
            PDU.write_multiple_coils(address, values), slave_addr, timeout_ms
        )
        echo_addr, echo_qty = PDU.parse_write_multiple_response(body)
        return echo_addr == address and echo_qty == len(values)

    async def write_multiple_registers(
        self,
        address: int,
        values,
        signed: bool = False,
        slave_addr=None,
        timeout_ms=None,
    ) -> bool:
        if isinstance(values, int):
            values = [values]
        body = await self._exchange(
            PDU.write_multiple_registers(address, values, signed=signed),
            slave_addr,
            timeout_ms,
        )
        echo_addr, echo_qty = PDU.parse_write_multiple_response(body)
        return echo_addr == address and echo_qty == len(values)

    # -- internal ----------------------------------------------------------

    async def _exchange(self, pdu, slave_addr, timeout_ms) -> bytes:
        slave = self.slave_addr if slave_addr is None else slave_addr
        return await self.transport.send_receive(slave, pdu, timeout_ms=timeout_ms)
