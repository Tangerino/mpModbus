"""Modbus PDU encoders and response decoders.

Each ``build_*`` function returns the bytes of a request PDU (function code
plus payload, no slave id, no CRC, no MBAP header). Each ``parse_*`` function
takes the body of a response PDU (everything after the function code byte and
before any framing trailer such as CRC) and returns the decoded value.

These are pure functions: no I/O, no globals, MicroPython-safe.
"""

import struct

from . import const as C

# ---------------------------------------------------------------------------
# Request encoders
# ---------------------------------------------------------------------------

def read_coils(starting_address, quantity):
    if not (1 <= quantity <= C.MAX_COILS_PER_READ):
        raise ValueError("read_coils quantity out of range")
    return struct.pack(">BHH", C.READ_COILS, starting_address, quantity)


def read_discrete_inputs(starting_address, quantity):
    if not (1 <= quantity <= C.MAX_DISCRETE_INPUTS_PER_READ):
        raise ValueError("read_discrete_inputs quantity out of range")
    return struct.pack(">BHH", C.READ_DISCRETE_INPUTS, starting_address, quantity)


def read_holding_registers(starting_address, quantity):
    if not (1 <= quantity <= C.MAX_REGISTERS_PER_READ):
        raise ValueError("read_holding_registers quantity out of range")
    return struct.pack(">BHH", C.READ_HOLDING_REGISTERS, starting_address, quantity)


def read_input_registers(starting_address, quantity):
    if not (1 <= quantity <= C.MAX_REGISTERS_PER_READ):
        raise ValueError("read_input_registers quantity out of range")
    return struct.pack(">BHH", C.READ_INPUT_REGISTERS, starting_address, quantity)


def write_single_coil(address, value):
    coil_value = 0xFF00 if value else 0x0000
    return struct.pack(">BHH", C.WRITE_SINGLE_COIL, address, coil_value)


def write_single_register(address, value, signed=False):
    fmt = "h" if signed else "H"
    return struct.pack(">BH" + fmt, C.WRITE_SINGLE_REGISTER, address, value)


def write_multiple_coils(starting_address, values):
    quantity = len(values)
    if not (1 <= quantity <= C.MAX_COILS_PER_WRITE):
        raise ValueError("write_multiple_coils quantity out of range")
    n_bytes = (quantity + 7) // 8
    packed = bytearray(n_bytes)
    for i, v in enumerate(values):
        if v:
            packed[i >> 3] |= 1 << (i & 7)
    header = struct.pack(
        ">BHHB", C.WRITE_MULTIPLE_COILS, starting_address, quantity, n_bytes
    )
    return header + bytes(packed)


def write_multiple_registers(starting_address, values, signed=False):
    if isinstance(values, int):
        values = [values]
    quantity = len(values)
    if not (1 <= quantity <= C.MAX_REGISTERS_PER_WRITE):
        raise ValueError("write_multiple_registers quantity out of range")
    fmt = ("h" if signed else "H") * quantity
    return struct.pack(
        ">BHHB" + fmt,
        C.WRITE_MULTIPLE_REGISTERS,
        starting_address,
        quantity,
        quantity * 2,
        *values,
    )


# ---------------------------------------------------------------------------
# Response decoders
# ---------------------------------------------------------------------------

def parse_bits_response(body, quantity):
    """Decode the data portion of READ_COILS / READ_DISCRETE_INPUTS.

    ``body`` is the response after the byte-count byte (data only).
    """
    bits = []
    for byte in body:
        for n in range(8):
            bits.append(bool(byte & (1 << n)))
    return bits[:quantity]


def parse_registers_response(body, signed=False):
    """Decode the data portion of READ_HOLDING_REGISTERS / READ_INPUT_REGISTERS.

    ``body`` is the response after the byte-count byte (data only).
    """
    if len(body) % 2:
        raise ValueError("register response has odd byte count")
    quantity = len(body) // 2
    if quantity == 0:
        return []
    fmt = ">" + (("h" if signed else "H") * quantity)
    return list(struct.unpack(fmt, bytes(body)))


def parse_write_single_response(body):
    """Returns (address, raw_value) from a WRITE_SINGLE_* echo."""
    if len(body) != 4:
        raise ValueError("write-single response must be 4 bytes")
    return struct.unpack(">HH", bytes(body))


def parse_write_multiple_response(body):
    """Returns (address, quantity) from a WRITE_MULTIPLE_* echo."""
    if len(body) != 4:
        raise ValueError("write-multiple response must be 4 bytes")
    return struct.unpack(">HH", bytes(body))


# ---------------------------------------------------------------------------
# Server-side helpers (for building responses, e.g. in the TCP server)
# ---------------------------------------------------------------------------

def encode_exception_response(function_code, exception_code):
    """Build the PDU for a Modbus exception response."""
    return struct.pack(">BB", function_code | C.ERROR_OFFSET, exception_code)


def encode_read_bits_response(function_code, values):
    n_bytes = (len(values) + 7) // 8
    packed = bytearray(n_bytes)
    for i, v in enumerate(values):
        if v:
            packed[i >> 3] |= 1 << (i & 7)
    return struct.pack(">BB", function_code, n_bytes) + bytes(packed)


def encode_read_registers_response(function_code, values, signed=False):
    quantity = len(values)
    fmt = ("h" if signed else "H") * quantity
    return struct.pack(">BB" + fmt, function_code, quantity * 2, *values)
