"""Topology collector -> SQLite.

Loads the project topology, runs the high-level :class:`mpModbus`
controller, and bulk-writes every persist batch to a SQLite table. This
is the recommended pattern for wiring the storage-grade feed to a real
database -- one ``executemany`` per frame, not one ``execute`` per
point.

Usage::

    python examples/collector_to_sqlite.py [--db readings.db] [--duration 300]

Schema (intentionally minimal)::

    CREATE TABLE readings (
        ts     REAL,        -- Unix timestamp (snapped for periodic policies)
        device TEXT,
        frame  TEXT,
        point  TEXT,
        value  TEXT,        -- stringified so ints / floats / strings all fit
        reason TEXT,
        unit   TEXT
    );

Replace SQLite with whatever you like -- InfluxDB, Postgres, MQTT publisher,
etc. The seam is the one-function ``on_persist`` callback.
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

from mpmodbus import comm_state_name, mpModbus  # noqa: E402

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
    """Return an ``on_persist`` callback that bulk-inserts the cycle's
    keepers into SQLite.

    The library calls ``on_persist(device, frame, entries, ts)`` ONCE per
    frame, after every map has been evaluated. ``entries`` is a list of
    ``(map, value, emit_ts, reason)`` tuples for every map that fired
    this cycle (one or more). One ``executemany`` per call ⇒ one DB
    round-trip per frame, regardless of how many points the frame holds.
    For a 23-point frame that's a 23× win over the per-point shape.
    """

    def on_persist(device, frame, entries, _ts):
        # ``_ts`` (cycle timestamp) is unused here -- each row carries its own
        # ``emit_ts`` from the entries tuple, which is what we actually store.
        rows = [
            (
                emit_ts,
                device.name,
                frame.name,
                m.name,
                str(value),
                reason,
                m.unit_symbol or "",
            )
            for (m, value, emit_ts, reason) in entries
        ]
        db.executemany(
            "INSERT INTO readings (ts, device, frame, point, value, reason, unit)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        db.commit()

    return on_persist


def on_error(device, frame, exc):
    who = device.name if device is not None else "<bus>"
    what = frame.name if frame is not None else "-"
    print("ERR  {}  {}  {}: {}".format(who, what, type(exc).__name__, exc))


def on_state_change(device, old, new):
    print("STATE {} {} -> {}".format(device.name, comm_state_name(old), comm_state_name(new)))


async def run(topology_path, drivers_dir, db, duration_s):
    ctx = mpModbus(
        topology_path,
        drivers_dir=drivers_dir,
        on_persist=make_on_persist(db),
        on_error=on_error,
        on_state_change=on_state_change,
    )
    loaded, failed, unresolved = ctx.load_summary()
    for path, exc in failed:
        print("driver load failed: {}: {}".format(path, exc))
    if unresolved:
        print("no driver for types: {}".format(", ".join(unresolved)))
    print("loaded {} driver(s)".format(len(loaded)))

    await ctx.start()
    try:
        if duration_s > 0:
            await asyncio.sleep(duration_s)
        else:
            while True:
                await asyncio.sleep(3600)
    finally:
        await ctx.stop()


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--project", default=DEFAULT_PROJECT)
    p.add_argument("--topology", default=None)
    p.add_argument("--db", default=DEFAULT_DB)
    p.add_argument("--duration", type=float, default=0.0, help="seconds; 0 means run until Ctrl+C")
    args = p.parse_args()

    topology_path = args.topology or os.path.join(args.project, "topologies", "topology.json")
    drivers_dir = os.path.join(args.project, "drivers")

    db = sqlite3.connect(args.db)
    db.executescript(SCHEMA)
    print("writing to {}".format(args.db))

    try:
        asyncio.run(run(topology_path, drivers_dir, db, args.duration))
    except KeyboardInterrupt:
        print("\ninterrupted")
    finally:
        # Small summary pulled back out of SQLite to show what got written.
        row = db.execute("SELECT COUNT(*), MIN(ts), MAX(ts) FROM readings").fetchone()
        n, tmin, tmax = row
        print("{} rows written; first ts={} last ts={}".format(n, tmin, tmax))
        db.close()


if __name__ == "__main__":
    main()
