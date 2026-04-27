"""Minimal quickstart: connect to a Modbus TCP device and read a register block.

No topology, no driver -- just the client layer. Useful for first contact
with a new device when you haven't written a driver JSON yet.

Usage:
    python examples/quickstart_tcp.py <host> [port] [slave_addr] [start_reg] [count]

Example:
    python examples/quickstart_tcp.py 192.168.1.10 502 1 100 10
"""

import asyncio

# Make the library importable when running the file directly from the repo.
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_HERE)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from mpmodbus import ModbusClient, TCPTransport  # noqa: E402


async def main(host, port, slave_addr, start, count):
    transport = TCPTransport(host, port=port, response_timeout_ms=3000)
    await transport.open()
    try:
        client = ModbusClient(transport, slave_addr=slave_addr)
        regs = await client.read_holding_registers(start, count)
        for i, v in enumerate(regs):
            print("  [{:>5}]  0x{:04X}  {:>6}".format(start + i, v, v))
    finally:
        await transport.close()


if __name__ == "__main__":
    argv = sys.argv[1:]
    if not argv:
        print(__doc__)
        sys.exit(1)
    host = argv[0]
    port = int(argv[1]) if len(argv) > 1 else 502
    slave = int(argv[2]) if len(argv) > 2 else 1
    start = int(argv[3]) if len(argv) > 3 else 0
    count = int(argv[4]) if len(argv) > 4 else 10
    asyncio.run(main(host, port, slave, start, count))
