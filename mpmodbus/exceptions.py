"""Exception hierarchy for mpmodbus.

Everything raised by transports, the client, or the driver/topology layer
inherits from :class:`ModbusError`. Catch that to handle any Modbus failure.
"""

from . import const as _C


class ModbusError(Exception):
    """Base class for every error raised by this library."""


class ModbusTimeoutError(ModbusError):
    """No response (or incomplete response) within the deadline."""


class ModbusInvalidResponseError(ModbusError):
    """Response was malformed: wrong slave/unit id, function code, length, etc."""


class ModbusCRCError(ModbusInvalidResponseError):
    """CRC validation failed on an RTU response."""


class ModbusConnectionError(ModbusError):
    """The underlying transport connection is closed or broken.

    Raised when a socket read/write fails because the peer has hung up, when
    the OS reports a broken pipe, or otherwise when the transport can't be
    used to talk to the device until the connection is re-established. The
    :class:`mpmodbus.Collector` treats this as a signal to drop and reopen the
    bus transport.
    """


class ModbusExceptionResponse(ModbusError):
    """Slave returned a Modbus exception response (FC | 0x80, exc_code)."""

    def __init__(self, function_code, exception_code, message=None):
        self.function_code = function_code
        self.exception_code = exception_code
        if message is None:
            name = _C.EXCEPTION_NAMES.get(exception_code, "Unknown exception")
            message = "Modbus exception {} ({}) for function {}".format(
                exception_code, name, function_code
            )
        super().__init__(message)
