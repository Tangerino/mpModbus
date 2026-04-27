"""Tests for ModbusClient using a fake transport.

The fake transport is just a record-and-replay stub. The client should:
* build the right PDU,
* hand it (and the slave addr) to the transport unchanged,
* parse the body bytes that come back into Python values.
"""

from mpmodbus import ModbusClient
from mpmodbus.transport.base import Transport
from tests._framework import assert_equal, assert_true


class StubTransport(Transport):
    def __init__(self, response_body):
        self.response_body = response_body
        self.calls = []  # list of (slave, pdu, timeout_ms)

    async def send_receive(self, slave_addr, pdu, timeout_ms=None):
        self.calls.append((slave_addr, bytes(pdu), timeout_ms))
        return self.response_body


async def test_read_holding_registers_decodes_body():
    # Body for read response = byte_count + data
    transport = StubTransport(b"\x04\x00\x0A\x01\x02")
    client = ModbusClient(transport, slave_addr=0x11)
    regs = await client.read_holding_registers(0x006B, 2)
    assert_equal(regs, [0x000A, 0x0102])
    slave, pdu, timeout = transport.calls[0]
    assert_equal(slave, 0x11)
    assert_equal(pdu, b"\x03\x00\x6B\x00\x02")


async def test_per_call_slave_overrides_default():
    transport = StubTransport(b"\x02\x00\x05")
    client = ModbusClient(transport, slave_addr=0x11)
    await client.read_input_registers(0, 1, slave_addr=0x77)
    slave, _, _ = transport.calls[0]
    assert_equal(slave, 0x77)


async def test_read_coils_decodes_to_bools():
    # Spec example: read 19 coils returning 0xCD 0x6B 0x05
    transport = StubTransport(b"\x03\xCD\x6B\x05")
    client = ModbusClient(transport)
    bits = await client.read_coils(0, 19)
    assert_equal(len(bits), 19)
    assert_equal(bits[0], True)
    assert_equal(bits[1], False)


async def test_write_single_register_returns_true_on_echo():
    transport = StubTransport(b"\x00\x01\x00\x03")
    client = ModbusClient(transport)
    ok = await client.write_single_register(0x0001, 0x0003)
    assert_true(ok)


async def test_write_single_coil_validates_value_echo():
    transport = StubTransport(b"\x00\xAC\xFF\x00")
    client = ModbusClient(transport)
    assert_true(await client.write_single_coil(0x00AC, True))


async def test_write_multiple_registers_returns_true_on_match():
    transport = StubTransport(b"\x00\x01\x00\x02")
    client = ModbusClient(transport)
    assert_true(await client.write_multiple_registers(0x0001, [0x000A, 0x0102]))


async def test_write_multiple_returns_false_on_mismatch():
    transport = StubTransport(b"\x00\x01\x00\x05")
    client = ModbusClient(transport)
    ok = await client.write_multiple_registers(0x0001, [0x000A, 0x0102])
    assert_equal(ok, False)


async def test_signed_register_round_trip():
    # body: byte_count=2, then 0xFF 0xFF (signed -1)
    transport = StubTransport(b"\x02\xFF\xFF")
    client = ModbusClient(transport)
    regs = await client.read_holding_registers(0, 1, signed=True)
    assert_equal(regs, [-1])


async def test_timeout_passed_through_to_transport():
    transport = StubTransport(b"\x02\x00\x05")
    client = ModbusClient(transport)
    await client.read_holding_registers(0, 1, timeout_ms=1234)
    _, _, timeout = transport.calls[0]
    assert_equal(timeout, 1234)
