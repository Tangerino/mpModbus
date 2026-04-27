"""Submit a write to a running Collector.

This example starts the Collector in one task, waits for a device to come
online, submits a ``write_single_register`` via ``collector.submit_write``,
prints the result, and shuts down.

Usage:
    python examples/write_command.py [--device NAME] [--register N] [--value V]

The device name must exist in the project topology. Register and value are
both integers.
"""

import argparse
import asyncio
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_HERE)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from mpmodbus import (  # noqa: E402
    Collector,
    TCPTransport,
    comm_state_name,
    load_drivers_for_topology,
    load_topology_file,
)

DEFAULT_PROJECT = os.path.join(_REPO_ROOT, "config")


def make_transport_factory():
    def factory(url):
        scheme, _, rest = url.partition("://")
        hostport, _, _ = rest.partition("/")
        if ":" in hostport:
            host, _, port = hostport.partition(":")
            return TCPTransport(host, port=int(port), response_timeout_ms=3000)
        return TCPTransport(hostport, port=502, response_timeout_ms=3000)
    return factory


def find_device(topology, name):
    for bus in topology.buses:
        for device in bus.devices:
            if device.name == name:
                return device
    return None


async def wait_for_online(collector, device, timeout_s=10.0):
    """Poll the metrics dict until the device reports ONLINE."""
    for _ in range(int(timeout_s * 10)):
        dev = collector.metrics()["devices"].get(device.name)
        if dev and dev["successes"] > 0:
            return True
        await asyncio.sleep(0.1)
    return False


async def main(args):
    topology = load_topology_file(
        args.topology or os.path.join(args.project, "topologies", "topology.json")
    )
    drivers_dir = os.path.join(args.project, "drivers")
    drivers, _, failed, unresolved = load_drivers_for_topology(
        drivers_dir, topology
    )
    for path, exc in failed:
        print("driver load failed: {}: {}".format(path, exc))
    if unresolved:
        print("no driver for types: {}".format(", ".join(unresolved)))

    device = find_device(topology, args.device)
    if device is None:
        print("device {!r} not found in topology".format(args.device))
        sys.exit(1)

    collector = Collector(
        topology=topology,
        transport_factory=make_transport_factory(),
        driver_registry=drivers,
        on_state_change=lambda d, old, new: print("STATE {} {} -> {}".format(
            d.name, comm_state_name(old), comm_state_name(new))),
    )

    await collector.start()
    try:
        print("waiting for {} to come online...".format(device.name))
        if not await wait_for_online(collector, device, timeout_s=15.0):
            print("device did not come online in time")
            return

        print("submitting write_single_register: reg={} value={}".format(
            args.register, args.value))
        future = collector.submit_write(
            device, function_code=6, register=args.register, value=args.value,
            timeout_ms=3000,
        )
        try:
            result = await asyncio.wait_for(future, timeout=10.0)
            print("write result: {}".format(result))
        except Exception as exc:
            print("write failed: {}: {}".format(type(exc).__name__, exc))
    finally:
        await collector.stop()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--project", default=DEFAULT_PROJECT)
    p.add_argument("--topology", default=None)
    p.add_argument("--device", required=True,
                   help="device name as spelled in the topology JSON")
    p.add_argument("--register", type=int, required=True,
                   help="holding register address (wire addressing)")
    p.add_argument("--value", type=int, required=True,
                   help="value to write (0..65535)")
    args = p.parse_args()
    asyncio.run(main(args))
