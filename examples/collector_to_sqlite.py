"""Topology collector -> SQLite.

Loads the project topology, runs the Collector, and writes every ``on_persist``
event to a SQLite table. Shows the recommended pattern for wiring the
storage-grade feed to a real database.

Usage:
    python examples/collector_to_sqlite.py [--db readings.db] [--duration 300]

The table schema is intentionally minimal:

    CREATE TABLE readings (
        ts     REAL,        -- Unix timestamp (snapped for periodic policies)
        device TEXT,
        frame  TEXT,
        point  TEXT,
        value  TEXT,        -- stringified so ints/floats/strings all fit
        reason TEXT,
        unit   TEXT
    );

Replace SQLite with whatever you like -- InfluxDB, Postgres, MQTT publisher,
etc. The seam is the one-line ``on_persist`` callback.
"""

import argparse
import asyncio
import os
import sqlite3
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
DEFAULT_TOPOLOGY = os.path.join(DEFAULT_PROJECT, "topologies", "topology.json")
DEFAULT_DB = os.path.join(_HERE, "readings.db")


SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    ts     REAL NOT NULL,
    device TEXT NOT NULL,
    frame  TEXT NOT NULL,
    point  TEXT NOT NULL,
    value  TEXT NOT NULL,
    reason TEXT NOT NULL,
    unit   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS readings_device_ts ON readings(device, ts);
CREATE INDEX IF NOT EXISTS readings_point_ts  ON readings(point, ts);
"""


def make_on_persist(db):
    def on_persist(device, frame, map_, value, ts, reason):
        # Keep the callback small -- the library expects it to return quickly.
        # For high-throughput scenarios, buffer in memory and flush in batches
        # rather than committing per row as we do here.
        db.execute(
            "INSERT INTO readings (ts, device, frame, point, value, reason, unit)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (ts, device.name, frame.name, map_.name, str(value),
             reason, map_.unit_symbol or ""),
        )
        db.commit()
    return on_persist


def on_error(device, frame, exc):
    who = device.name if device is not None else "<bus>"
    what = frame.name if frame is not None else "-"
    print("ERR  {}  {}  {}: {}".format(who, what, type(exc).__name__, exc))


def on_state_change(device, old, new):
    print("STATE {} {} -> {}".format(
        device.name, comm_state_name(old), comm_state_name(new)))


def parse_bus_url(url, default_port=502):
    scheme, _, rest = url.partition("://")
    hostport, _, _ = rest.partition("/")
    if ":" in hostport:
        host, _, port = hostport.partition(":")
        return scheme, host, int(port)
    return scheme, hostport, default_port


def make_transport_factory():
    def factory(url):
        scheme, host, port = parse_bus_url(url)
        if scheme != "modbus_tcp":
            raise ValueError("this example only handles modbus_tcp://")
        return TCPTransport(host, port=port, response_timeout_ms=3000)
    return factory


async def run(topology, drivers, db, duration_s):
    collector = Collector(
        topology=topology,
        transport_factory=make_transport_factory(),
        driver_registry=drivers,
        on_persist=make_on_persist(db),
        on_error=on_error,
        on_state_change=on_state_change,
    )
    await collector.start()
    try:
        if duration_s > 0:
            await asyncio.sleep(duration_s)
        else:
            while True:
                await asyncio.sleep(3600)
    finally:
        await collector.stop()


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--project", default=DEFAULT_PROJECT)
    p.add_argument("--topology", default=None)
    p.add_argument("--db", default=DEFAULT_DB)
    p.add_argument("--duration", type=float, default=0.0,
                   help="seconds; 0 means run until Ctrl+C")
    args = p.parse_args()

    topology_path = args.topology or os.path.join(
        args.project, "topologies", "topology.json")
    drivers_dir = os.path.join(args.project, "drivers")

    topology = load_topology_file(topology_path)
    drivers, _, failed, unresolved = load_drivers_for_topology(
        drivers_dir, topology
    )
    for path, exc in failed:
        print("driver load failed: {}: {}".format(path, exc))
    if unresolved:
        print("no driver for types: {}".format(", ".join(unresolved)))

    db = sqlite3.connect(args.db)
    db.executescript(SCHEMA)
    print("writing to {}".format(args.db))

    try:
        asyncio.run(run(topology, drivers, db, args.duration))
    except KeyboardInterrupt:
        print("\ninterrupted")
    finally:
        # A small summary pulled back out of SQLite to show what got written.
        row = db.execute(
            "SELECT COUNT(*), MIN(ts), MAX(ts) FROM readings"
        ).fetchone()
        n, tmin, tmax = row
        print("{} rows written; first ts={} last ts={}".format(n, tmin, tmax))
        db.close()


if __name__ == "__main__":
    main()
