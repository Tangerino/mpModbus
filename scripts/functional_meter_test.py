"""Functional test against a real Modbus TCP meter.

Connects to every bus/device in ``config/topologies/topology.json`` (or the
path you pass with ``--topology``), does one read of every enabled frame in
each device's driver, and reports:

    * the raw wire address that was read (to prove driver offset handling)
    * the raw 16-bit register values
    * the decoded values
    * a few sanity checks against expected physical ranges for the named
      points the script recognises (voltages, currents, frequency, power)

Unlike the hermetic ``tests/`` suite, this script touches the network. Don't
run it from CI. Run it during a configuration change or when investigating a
values-look-wrong report.

Usage:
    python scripts/functional_meter_test.py
    python scripts/functional_meter_test.py --duration 10    # normal collector
    python scripts/functional_meter_test.py --topology other.json

Exit code is 0 iff every enabled device returned at least one successful
frame read and every point within sanity range.
"""

import argparse
import asyncio
import os
import sys

# Allow running as ``python scripts/functional_meter_test.py`` from the repo
# root by adding the repo root to sys.path. Standard trick; no package magic.
HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from mpmodbus import (  # noqa: E402
    ModbusClient,
    TCPTransport,
    load_drivers_for_topology,
    load_topology_file,
)
from mpmodbus.exceptions import ModbusError  # noqa: E402

DEFAULT_PROJECT_DIR = os.path.join(REPO_ROOT, "config")
DEFAULT_TCP_PORT = 502


# Lightweight per-point sanity ranges. Extend as new point names appear in
# your topologies. Anything not listed here is simply not range-checked.
SANITY_RANGES = {
    # line-to-neutral: 60..280 V covers 120V/208V/230V/240V installs
    "pm_v1": (60, 280),
    "pm_v2": (60, 280),
    "pm_v3": (60, 280),
    # line-to-line: 100..500 V
    "pm_v12": (100, 500),
    "pm_v23": (100, 500),
    "pm_v31": (100, 500),
    "pm_v_ll": (100, 500),
    # currents in amps, per-phase up to 10 kA (industrial)
    "pm_i1": (0, 10_000),
    "pm_i2": (0, 10_000),
    "pm_i3": (0, 10_000),
    "pm_i": (0, 10_000),
    # frequency 45..65 Hz
    "pm_hz": (45, 65),
}


def parse_bus_url(url):
    scheme, sep, rest = url.partition("://")
    if not sep:
        raise ValueError("bad bus url: {}".format(url))
    hostport, _, _ = rest.partition("/")
    if scheme == "modbus_tcp":
        if ":" in hostport:
            host, _, port = hostport.partition(":")
            return scheme, host, int(port)
        return scheme, hostport, DEFAULT_TCP_PORT
    raise ValueError("unsupported bus scheme: {}".format(scheme))


async def read_frame_raw(client, device, frame, driver):
    wire_start = frame.start_register - driver.offset
    if frame.function == 3:
        return await client.read_holding_registers(
            wire_start,
            frame.register_count,
            slave_addr=device.node,
            timeout_ms=int(device.timeout * 1000),
        )
    if frame.function == 4:
        return await client.read_input_registers(
            wire_start,
            frame.register_count,
            slave_addr=device.node,
            timeout_ms=int(device.timeout * 1000),
        )
    raise NotImplementedError("function {} not supported".format(frame.function))


def check_ranges(values):
    """Return a list of ``(name, value, low, high)`` for out-of-range points."""
    failures = []
    for name, v in values.items():
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            continue
        rng = SANITY_RANGES.get(name)
        if rng is None:
            continue
        low, high = rng
        if v < low or v > high:
            failures.append((name, v, low, high))
    return failures


def print_hex(registers, frame_start):
    for row_start in range(0, len(registers), 8):
        chunk = registers[row_start : row_start + 8]
        hex_words = " ".join("{:04X}".format(w & 0xFFFF) for w in chunk)
        declared = frame_start + row_start
        print("    [decl {:>5}]  {}".format(declared, hex_words))


async def probe_bus(bus, drivers):
    """Probe every device on a single bus. Returns (passes, fails) count."""
    scheme, host, port = parse_bus_url(bus.url)
    if scheme != "modbus_tcp":
        print("  [SKIP] unsupported scheme: {}".format(scheme))
        return (0, 0)

    passes, fails = 0, 0
    transport = TCPTransport(host, port=port, response_timeout_ms=5000)
    try:
        await transport.open()
    except Exception as exc:
        print(
            "  [FAIL] could not open transport to {}:{}  -- {}: {}".format(
                host,
                port,
                type(exc).__name__,
                exc,
            )
        )
        return (0, 1)

    client = ModbusClient(transport)
    try:
        for device in bus.devices:
            if not device.enabled:
                continue
            driver = drivers.get(device.type)
            if driver is None:
                print("  [SKIP] device {!r} type {!r}: no driver".format(device.name, device.type))
                fails += 1
                continue
            print(
                "  device {} (node={} type={} driver.offset={})".format(
                    device.name, device.node, device.type, driver.offset
                )
            )
            for frame in driver.frames:
                if frame.disabled:
                    continue
                wire_start = frame.start_register - driver.offset
                print(
                    "    frame {!r}  fn={} decl_start={} wire_start={} count={}".format(
                        frame.name,
                        frame.function,
                        frame.start_register,
                        wire_start,
                        frame.register_count,
                    )
                )
                try:
                    registers = await read_frame_raw(client, device, frame, driver)
                except ModbusError as exc:
                    print("      [FAIL] {}: {}".format(type(exc).__name__, exc))
                    fails += 1
                    continue
                except Exception as exc:
                    print("      [FAIL] unexpected {}: {}".format(type(exc).__name__, exc))
                    fails += 1
                    continue

                print_hex(registers, frame.start_register)
                try:
                    values = frame.decode(registers)
                except Exception as exc:
                    print("      [FAIL] decode: {}: {}".format(type(exc).__name__, exc))
                    fails += 1
                    continue

                for name in sorted(values):
                    v = values[name]
                    line = "      {:<22} = {}".format(name, v)
                    rng = SANITY_RANGES.get(name)
                    if rng and isinstance(v, (int, float)) and not isinstance(v, bool):
                        low, high = rng
                        ok = low <= v <= high
                        line += "  {} expected {}..{}".format(
                            "[OK]" if ok else "[OUT-OF-RANGE]",
                            low,
                            high,
                        )
                    print(line)

                bad = check_ranges(values)
                if bad:
                    for name, v, low, high in bad:
                        print("      [WARN] {} = {} outside {}..{}".format(name, v, low, high))
                    fails += 1
                else:
                    passes += 1
    finally:
        try:
            await transport.close()
        except Exception:
            pass
    return (passes, fails)


async def run(topology, drivers):
    total_p, total_f = 0, 0
    for bus in topology.buses:
        if not bus.enabled:
            continue
        print("bus: {}".format(bus.url))
        p, f = await probe_bus(bus, drivers)
        total_p += p
        total_f += f
        print()
    return total_p, total_f


def main():
    parser = argparse.ArgumentParser(description="Real-meter functional test")
    parser.add_argument(
        "--project",
        default=DEFAULT_PROJECT_DIR,
        help="project folder (default: ./config)",
    )
    parser.add_argument(
        "--topology",
        default=None,
        help="topology JSON path (default: <project>/topologies/topology.json)",
    )
    parser.add_argument(
        "--driver",
        action="append",
        default=[],
        help="additional driver path (repeatable)",
    )
    args = parser.parse_args()

    project_dir = os.path.abspath(args.project)
    drivers_dir = os.path.join(project_dir, "drivers")
    topology_path = args.topology or os.path.join(project_dir, "topologies", "topology.json")

    print("project:  {}".format(project_dir))
    print("topology: {}".format(topology_path))
    print()

    topology = load_topology_file(topology_path)
    drivers, _, failed, unresolved = load_drivers_for_topology(drivers_dir, topology, args.driver)
    if unresolved:
        print("warning: no driver for types: {}".format(", ".join(unresolved)))
    if failed:
        for path, exc in failed:
            print("warning: failed to load {}: {}".format(path, exc))
    print()

    passes, fails = asyncio.run(run(topology, drivers))

    print("=" * 60)
    print("frames passing sanity: {}   failing: {}".format(passes, fails))
    sys.exit(0 if fails == 0 and passes > 0 else 1)


if __name__ == "__main__":
    main()
