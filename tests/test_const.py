from mpmodbus import const as C
from tests._framework import assert_equal, assert_in, assert_true


def test_function_codes_have_known_values():
    assert_equal(C.READ_COILS, 0x01)
    assert_equal(C.READ_DISCRETE_INPUTS, 0x02)
    assert_equal(C.READ_HOLDING_REGISTERS, 0x03)
    assert_equal(C.READ_INPUT_REGISTERS, 0x04)
    assert_equal(C.WRITE_SINGLE_COIL, 0x05)
    assert_equal(C.WRITE_SINGLE_REGISTER, 0x06)
    assert_equal(C.WRITE_MULTIPLE_COILS, 0x0F)
    assert_equal(C.WRITE_MULTIPLE_REGISTERS, 0x10)


def test_error_offset_is_high_bit():
    assert_equal(C.ERROR_OFFSET, 0x80)


def test_exception_codes_are_unique():
    codes = [
        C.ILLEGAL_FUNCTION,
        C.ILLEGAL_DATA_ADDRESS,
        C.ILLEGAL_DATA_VALUE,
        C.SERVER_DEVICE_FAILURE,
        C.ACKNOWLEDGE,
        C.SERVER_DEVICE_BUSY,
        C.MEMORY_PARITY_ERROR,
        C.GATEWAY_PATH_UNAVAILABLE,
        C.GATEWAY_TARGET_FAILED,
    ]
    assert_equal(len(codes), len(set(codes)))


def test_exception_names_cover_common_codes():
    assert_in(C.ILLEGAL_FUNCTION, C.EXCEPTION_NAMES)
    assert_in(C.ILLEGAL_DATA_ADDRESS, C.EXCEPTION_NAMES)
    assert_in(C.ILLEGAL_DATA_VALUE, C.EXCEPTION_NAMES)


def test_frame_constants():
    assert_equal(C.CRC_LENGTH, 2)
    assert_equal(C.MBAP_HDR_LENGTH, 7)


def test_max_quantities_match_spec():
    assert_equal(C.MAX_REGISTERS_PER_READ, 125)
    assert_equal(C.MAX_REGISTERS_PER_WRITE, 123)
    assert_equal(C.MAX_COILS_PER_READ, 2000)
    assert_equal(C.MAX_COILS_PER_WRITE, 1968)
    assert_true(C.MAX_REGISTERS_PER_WRITE < C.MAX_REGISTERS_PER_READ)
