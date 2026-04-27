"""Modbus protocol constants.

Standard function codes, exception codes, and frame-level constants. No
runtime dependencies beyond the standard library.
"""

# --- Standard function codes ---
READ_COILS = 0x01
READ_DISCRETE_INPUTS = 0x02
READ_HOLDING_REGISTERS = 0x03
READ_INPUT_REGISTERS = 0x04
WRITE_SINGLE_COIL = 0x05
WRITE_SINGLE_REGISTER = 0x06
READ_EXCEPTION_STATUS = 0x07
DIAGNOSTICS = 0x08
GET_COM_EVENT_COUNTER = 0x0B
GET_COM_EVENT_LOG = 0x0C
WRITE_MULTIPLE_COILS = 0x0F
WRITE_MULTIPLE_REGISTERS = 0x10
REPORT_SERVER_ID = 0x11
READ_FILE_RECORD = 0x14
WRITE_FILE_RECORD = 0x15
MASK_WRITE_REGISTER = 0x16
READ_WRITE_MULTIPLE_REGISTERS = 0x17
READ_FIFO_QUEUE = 0x18
ENCAPSULATED_INTERFACE = 0x2B

# --- Exception codes (data byte of an exception response) ---
ILLEGAL_FUNCTION = 0x01
ILLEGAL_DATA_ADDRESS = 0x02
ILLEGAL_DATA_VALUE = 0x03
SERVER_DEVICE_FAILURE = 0x04
ACKNOWLEDGE = 0x05
SERVER_DEVICE_BUSY = 0x06
NEGATIVE_ACKNOWLEDGE = 0x07
MEMORY_PARITY_ERROR = 0x08
GATEWAY_PATH_UNAVAILABLE = 0x0A
GATEWAY_TARGET_FAILED = 0x0B

EXCEPTION_NAMES = {
    ILLEGAL_FUNCTION: "Illegal function",
    ILLEGAL_DATA_ADDRESS: "Illegal data address",
    ILLEGAL_DATA_VALUE: "Illegal data value",
    SERVER_DEVICE_FAILURE: "Server device failure",
    ACKNOWLEDGE: "Acknowledge",
    SERVER_DEVICE_BUSY: "Server device busy",
    NEGATIVE_ACKNOWLEDGE: "Negative acknowledge",
    MEMORY_PARITY_ERROR: "Memory parity error",
    GATEWAY_PATH_UNAVAILABLE: "Gateway path unavailable",
    GATEWAY_TARGET_FAILED: "Gateway target device failed to respond",
}

# Exception responses set the high bit on the function code (FC | 0x80).
ERROR_OFFSET = 0x80

# --- Frame layout ---
CRC_LENGTH = 2          # RTU CRC is two bytes appended after the PDU.
MBAP_HDR_LENGTH = 7     # TCP MBAP header: tid(2) + pid(2) + len(2) + uid(1).

# --- Sane upper bounds from the spec ---
MAX_COILS_PER_READ = 0x07D0          # 2000
MAX_DISCRETE_INPUTS_PER_READ = 0x07D0
MAX_REGISTERS_PER_READ = 0x007D      # 125
MAX_REGISTERS_PER_WRITE = 0x007B     # 123
MAX_COILS_PER_WRITE = 0x07B0         # 1968
