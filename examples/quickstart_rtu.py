"""RTU quickstart using pyserial on CPython.

Reads holding registers from a single slave over a serial line. Run this on
a machine with a USB/RS-485 adapter attached.

Usage:
    python examples/quickstart_rtu.py <port> <baudrate> <slave> <start> <count>

Example (Linux):
    python examples/quickstart_rtu.py /dev/ttyUSB0 9600 1 150 10

Example (macOS):
    python examples/quickstart_rtu.py /dev/cu.usbserial-XXXX 9600 1 150 10

Example (Windows):
    python examples/quickstart_rtu.py COM3 9600 1 150 10

Requires: pip install pyserial
"""

import asyncio
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_HERE)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

try:
    import serial  # pyserial
except ImportError:
    sys.stderr.write("pyserial required: pip install pyserial\n")
    sys.exit(2)

from mpmodbus import ModbusClient, RTUTransport  # noqa: E402


async def main(port, baudrate, slave, start, count):
    # Non-blocking pyserial: timeout=0 means "never wait inside serial.read";
    # the RTUTransport polls via the inter-byte gap heuristic.
    ser = serial.Serial(
        port,
        baudrate=baudrate,
        bytesize=8,
        parity="N",
        stopbits=1,
        timeout=0,
        write_timeout=1,
    )
    try:
        transport = RTUTransport(
            ser,
            response_timeout_ms=1000,
            inter_byte_timeout_ms=20,
        )
        client = ModbusClient(transport, slave_addr=slave)
        regs = await client.read_holding_registers(start, count)
        for i, v in enumerate(regs):
            print("  [{:>5}]  0x{:04X}  {:>6}".format(start + i, v, v))
    finally:
        ser.close()


if __name__ == "__main__":
    if len(sys.argv) < 6:
        print(__doc__)
        sys.exit(1)
    port = sys.argv[1]
    baudrate = int(sys.argv[2])
    slave = int(sys.argv[3])
    start = int(sys.argv[4])
    count = int(sys.argv[5])
    asyncio.run(main(port, baudrate, slave, start, count))
