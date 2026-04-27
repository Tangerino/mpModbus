from mpmodbus.exceptions import (
    ModbusCRCError,
    ModbusError,
    ModbusExceptionResponse,
    ModbusInvalidResponseError,
    ModbusTimeoutError,
)
from tests._framework import assert_equal, assert_in, assert_true


def test_hierarchy():
    assert_true(issubclass(ModbusTimeoutError, ModbusError))
    assert_true(issubclass(ModbusInvalidResponseError, ModbusError))
    assert_true(issubclass(ModbusCRCError, ModbusInvalidResponseError))
    assert_true(issubclass(ModbusExceptionResponse, ModbusError))


def test_exception_response_carries_codes():
    exc = ModbusExceptionResponse(function_code=0x03, exception_code=0x02)
    assert_equal(exc.function_code, 0x03)
    assert_equal(exc.exception_code, 0x02)


def test_exception_response_default_message_describes_codes():
    exc = ModbusExceptionResponse(0x03, 0x02)
    msg = str(exc)
    assert_in("Illegal data address", msg)
    assert_in("function 3", msg)


def test_exception_response_unknown_code_still_renders():
    exc = ModbusExceptionResponse(0x03, 0xFE)
    msg = str(exc)
    assert_in("Unknown", msg)


def test_exception_response_custom_message():
    exc = ModbusExceptionResponse(0x03, 0x02, message="boom")
    assert_equal(str(exc), "boom")
