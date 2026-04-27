from mpmodbus.crc import append_crc, crc16, validate
from tests._framework import assert_equal, assert_false, assert_true


# Known good vectors. The classic test vector for "01 03 00 00 00 0A" is C5 CD
# (little-endian as transmitted): see Modbus over Serial Line specification.
def test_known_vector_read_holding_registers():
    frame = bytes((0x01, 0x03, 0x00, 0x00, 0x00, 0x0A))
    assert_equal(crc16(frame), bytes((0xC5, 0xCD)))


def test_known_vector_single_byte_zero():
    # CRC of a single 0x00 byte computes to 0x40BF.
    # Modbus transmits low byte first -> bytes(0xBF, 0x40).
    assert_equal(crc16(b"\x00"), bytes((0xBF, 0x40)))


def test_crc_returns_two_bytes():
    out = crc16(b"\x01\x02\x03")
    assert_equal(len(out), 2)
    assert_true(isinstance(out, bytes))


def test_validate_round_trip():
    body = bytes((0x11, 0x03, 0x00, 0x6B, 0x00, 0x03))
    framed = append_crc(body)
    assert_true(validate(framed))


def test_validate_rejects_corruption():
    body = bytes((0x11, 0x03, 0x00, 0x6B, 0x00, 0x03))
    framed = bytearray(append_crc(body))
    framed[0] ^= 0xFF  # corrupt
    assert_false(validate(bytes(framed)))


def test_validate_rejects_short_frames():
    assert_false(validate(b""))
    assert_false(validate(b"\x01\x02\x03"))


def test_append_crc_extends_by_two():
    body = b"\x01\x03"
    out = append_crc(body)
    assert_equal(len(out), len(body) + 2)
    assert_equal(out[: len(body)], body)


def test_crc_handles_bytearray_input():
    # CRC should work over bytearrays as well as bytes.
    ba = bytearray((0x01, 0x03, 0x00, 0x00, 0x00, 0x0A))
    assert_equal(crc16(ba), bytes((0xC5, 0xCD)))
