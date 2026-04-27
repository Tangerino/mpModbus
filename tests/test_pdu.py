from mpmodbus import pdu as P
from tests._framework import assert_equal, assert_raises, assert_true

# --- Request encoders --------------------------------------------------------

def test_read_coils_encodes_correctly():
    assert_equal(P.read_coils(0x0013, 0x0013), bytes((0x01, 0x00, 0x13, 0x00, 0x13)))


def test_read_holding_registers_encodes_correctly():
    assert_equal(
        P.read_holding_registers(0x006B, 0x0003),
        bytes((0x03, 0x00, 0x6B, 0x00, 0x03)),
    )


def test_read_input_registers_encodes_correctly():
    assert_equal(
        P.read_input_registers(0x0008, 0x0001),
        bytes((0x04, 0x00, 0x08, 0x00, 0x01)),
    )


def test_write_single_coil_on():
    assert_equal(
        P.write_single_coil(0x00AC, True),
        bytes((0x05, 0x00, 0xAC, 0xFF, 0x00)),
    )


def test_write_single_coil_off():
    assert_equal(
        P.write_single_coil(0x00AC, False),
        bytes((0x05, 0x00, 0xAC, 0x00, 0x00)),
    )


def test_write_single_register_unsigned():
    assert_equal(
        P.write_single_register(0x0001, 0x0003),
        bytes((0x06, 0x00, 0x01, 0x00, 0x03)),
    )


def test_write_single_register_signed_negative():
    out = P.write_single_register(0x0001, -1, signed=True)
    assert_equal(out, bytes((0x06, 0x00, 0x01, 0xFF, 0xFF)))


def test_write_multiple_coils_packs_bits_lsb_first():
    # 10 coils starting at 0x0013, bits = CD 01 (per spec example).
    values = [True, False, True, True, False, False, True, True,
              True, False]
    out = P.write_multiple_coils(0x0013, values)
    expected = bytes((0x0F, 0x00, 0x13, 0x00, 0x0A, 0x02, 0xCD, 0x01))
    assert_equal(out, expected)


def test_write_multiple_registers():
    out = P.write_multiple_registers(0x0001, [0x000A, 0x0102])
    expected = bytes((0x10, 0x00, 0x01, 0x00, 0x02, 0x04, 0x00, 0x0A, 0x01, 0x02))
    assert_equal(out, expected)


def test_write_multiple_registers_accepts_int():
    out = P.write_multiple_registers(0x0001, 5)
    expected = bytes((0x10, 0x00, 0x01, 0x00, 0x01, 0x02, 0x00, 0x05))
    assert_equal(out, expected)


def test_request_encoders_reject_out_of_range():
    assert_raises(ValueError, P.read_coils, 0, 0)
    assert_raises(ValueError, P.read_holding_registers, 0, 200)
    assert_raises(ValueError, P.write_multiple_registers, 0, [0] * 200)


# --- Response decoders -------------------------------------------------------

def test_parse_bits_response_unpacks_lsb_first():
    # one byte 0xCD = 11001101 -> [True,False,True,True,False,False,True,True]
    bits = P.parse_bits_response(b"\xCD", 8)
    assert_equal(
        bits,
        [True, False, True, True, False, False, True, True],
    )


def test_parse_bits_response_truncates_to_quantity():
    bits = P.parse_bits_response(b"\xFF", 3)
    assert_equal(bits, [True, True, True])


def test_parse_registers_response_unsigned():
    # two registers: 0x000A 0x0102
    regs = P.parse_registers_response(b"\x00\x0A\x01\x02")
    assert_equal(regs, [0x000A, 0x0102])


def test_parse_registers_response_signed():
    regs = P.parse_registers_response(b"\xFF\xFF", signed=True)
    assert_equal(regs, [-1])


def test_parse_registers_response_rejects_odd_length():
    assert_raises(ValueError, P.parse_registers_response, b"\x01")


def test_parse_write_single_response():
    addr, val = P.parse_write_single_response(b"\x00\xAC\xFF\x00")
    assert_equal(addr, 0x00AC)
    assert_equal(val, 0xFF00)


def test_parse_write_multiple_response():
    addr, qty = P.parse_write_multiple_response(b"\x00\x13\x00\x0A")
    assert_equal(addr, 0x0013)
    assert_equal(qty, 0x000A)


def test_encode_exception_response():
    out = P.encode_exception_response(0x03, 0x02)
    assert_equal(out, bytes((0x83, 0x02)))


def test_encode_read_registers_response_round_trip():
    encoded = P.encode_read_registers_response(0x03, [0x000A, 0x0102])
    # encoded: FC=03, byte_count=04, then 4 bytes
    assert_equal(encoded[0], 0x03)
    assert_equal(encoded[1], 4)
    decoded = P.parse_registers_response(encoded[2:])
    assert_equal(decoded, [0x000A, 0x0102])


def test_encode_read_bits_response_round_trip():
    values = [True, False, True, True, False, False, True, True, True, False]
    encoded = P.encode_read_bits_response(0x01, values)
    assert_equal(encoded[0], 0x01)
    assert_equal(encoded[1], 2)
    decoded = P.parse_bits_response(encoded[2:], len(values))
    assert_equal(decoded, values)


def test_pack_unpack_round_trip_signed_register():
    pdu = P.write_single_register(0x0010, -2000, signed=True)
    # Pull out the value bytes and decode as signed
    body = pdu[3:5]
    val = P.parse_registers_response(body, signed=True)[0]
    assert_equal(val, -2000)


def test_assert_quantity_truthy_check():
    # write_multiple_coils with one True/one False should yield 1-byte payload
    out = P.write_multiple_coils(0, [True, False])
    assert_true(out[5] == 1)  # n_bytes
    assert_equal(out[6], 0b00000001)
