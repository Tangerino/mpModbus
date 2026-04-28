"""Submit a write to a running Collector.

Starts the high-level :class:`mpModbus` controller, waits for the target
device to come online, submits a single ``write_single_register`` (FC 6),
prints the result, and shuts down.

Usage::

    python examples/write_command.py --device NAME --register N --value V

The device name must exist in the project topology. ``--register`` is the
wire address (the value the Collector actually puts on the wire); ``--value``
is a 16-bit int.
"""

import argparse
import asyncio
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_HERE)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from mpmodbus import comm_state_name, mpModbus  # noqa: E402

DEFAULT_PROJECT = os.path.join(_REPO_ROOT, "config")


async def wait_for_online(ctx, device_name, timeout_s=15.0):
    """Poll ``ctx.stats()`` until the device reports a successful read."""
    for _ in range(int(timeout_s * 10)):
        dev = ctx.stats()["devices"].get(device_name)
        if dev and dev["successes"] > 0:
            return True
        await asyncio.sleep(0.1)
    return False


async def main(args):
    topology_path = args.topology or os.path.join(args.project, "topologies", "topology.json")
    drivers_dir = os.path.join(args.project, "drivers")

    ctx = mpModbus(
        topology_path,
        drivers_dir=drivers_dir,
        on_state_change=lambda d, old, new: print(
            "STATE {} {} -> {}".format(d.name, comm_state_name(old), comm_state_name(new))
        ),
        on_error=lambda d, _f, e: print(
            "ERR  {}  {}: {}".format(d.name if d is not None else "<bus>", type(e).__name__, e)
        ),
    )
    loaded, failed, unresolved = ctx.load_summary()
    for path, exc in failed:
        print("driver load failed: {}: {}".format(path, exc))
    if unresolved:
        print("no driver for types: {}".format(", ".join(unresolved)))

    # ``ctx.device(name)`` raises KeyError if the name isn't in the topology;
    # surface that as a clean exit with a useful message.
    try:
        ctx.device(args.device)
    except KeyError:
        print("device {!r} not found in topology".format(args.device))
        sys.exit(1)

    await ctx.start()
    try:
        print("waiting for {} to come online...".format(args.device))
        if not await wait_for_online(ctx, args.device, timeout_s=15.0):
            print("device did not come online in time")
            return

        print(
            "write_register: device={} reg={} value={}".format(
                args.device, args.register, args.value
            )
        )
        try:
            ok = await ctx.write_register(
                args.device,
                args.register,
                args.value,
                timeout_ms=3000,
            )
            print("write result: {}".format("OK" if ok else "REJECTED"))
        except Exception as exc:
            print("write failed: {}: {}".format(type(exc).__name__, exc))
    finally:
        await ctx.stop()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--project", default=DEFAULT_PROJECT)
    p.add_argument("--topology", default=None)
    p.add_argument("--device", required=True, help="device name as spelled in the topology JSON")
    p.add_argument(
        "--register", type=int, required=True, help="holding register address (wire addressing)"
    )
    p.add_argument("--value", type=int, required=True, help="value to write (0..65535)")
    args = p.parse_args()
    asyncio.run(main(args))
