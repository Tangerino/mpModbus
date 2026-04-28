"""Lazy topology-driven driver loader.

On a resource-constrained MicroPython device, parsing every ``*.json`` in a
drivers folder is wasteful when the topology only references a handful of
types. This module loads only those drivers.

Strategy:

1. Walk the topology, collect the set of ``device.type`` values we need.
2. Fast path -- for each needed type, try ``<drivers_dir>/<type>.json``. If
   the file exists **and** its ``"name"`` field matches the type, parse it
   fully and register.
3. Scan fallback -- for anything still unresolved, iterate the drivers
   directory once. For each candidate we run ``json.load`` (cheap) but only
   build a full :class:`ModbusDriver` when the inner ``"name"`` matches a
   needed type. Non-matches are dropped on the floor, so their register
   maps are never materialized.

The hot case -- filenames that match driver names -- opens exactly one file
per needed driver.
"""

import json

from .driver import ModbusDriver
from .topology import DriverRegistry, Topology


def _list_json_files(drivers_dir, listdir, isfile, path_join):
    for name in sorted(listdir(drivers_dir)):
        if not name.lower().endswith(".json"):
            continue
        full = path_join(drivers_dir, name)
        if isfile(full):
            yield full


def _read_json(path: str):
    with open(path) as f:
        return json.load(f)


def topology_device_types(topology) -> set:
    """Return the set of ``device.type`` values referenced by ``topology``."""
    out = set()
    for bus in topology.buses:
        for dev in bus.devices:
            if dev.type:
                out.add(dev.type)
    return out


def load_drivers_for_topology(
    drivers_dir: str,
    topology,
    extra_paths=(),
    *,
    listdir=None,
    isfile=None,
    path_join=None,
    isdir=None,
) -> tuple:
    """Load only the drivers referenced by ``topology`` plus any ``extra_paths``.

    Parameters
    ----------
    drivers_dir : str
        Directory containing driver JSON files.
    topology : Topology
        Topology whose device types drive the loading.
    extra_paths : iterable of str, optional
        Explicit driver files to load in addition (always loaded, override
        anything found by the scan).

    The ``listdir`` / ``isfile`` / ``path_join`` / ``isdir`` kwargs let callers
    inject alternative filesystem primitives -- useful in tests and on
    MicroPython where ``os.path.isfile`` may not exist. Defaults use the
    ``os`` module.

    Returns
    -------
    (registry, loaded, failed, unresolved)
        * ``registry``  -- populated :class:`DriverRegistry`.
        * ``loaded``    -- list of ``(path, driver)`` pairs in load order.
        * ``failed``    -- list of ``(path, exception)`` pairs for files that
          matched a needed type but could not be built into a ``ModbusDriver``.
        * ``unresolved`` -- sorted list of topology device types we did not
          find a driver for.
    """
    if listdir is None or isfile is None or path_join is None or isdir is None:
        import os

        # ``os.path`` is absent on MicroPython. Access via ``getattr`` and
        # fall back to pure-string helpers so the loader works on both.
        os_path = getattr(os, "path", None)
        if listdir is None:
            listdir = os.listdir
        if isfile is None:
            isfile = lambda p: _os_isfile(p)  # noqa: E731
        if path_join is None:
            if os_path is not None and hasattr(os_path, "join"):
                path_join = os_path.join
            else:
                path_join = _simple_path_join
        if isdir is None:
            isdir = lambda p: _os_isdir(p)  # noqa: E731

    required = topology_device_types(topology)
    loaded = []
    failed = []
    still_needed = set(required)

    if isdir(drivers_dir):
        _fast_path(drivers_dir, still_needed, loaded, failed, isfile=isfile, path_join=path_join)
        if still_needed:
            # Skip any path we already opened (success or failure) so the scan
            # doesn't re-attempt a file that just failed its build.
            already = {p for p, _ in loaded} | {p for p, _ in failed}
            _scan_fallback(
                drivers_dir,
                still_needed,
                already,
                loaded,
                failed,
                listdir=listdir,
                isfile=isfile,
                path_join=path_join,
            )

    for path in extra_paths:
        try:
            driver = ModbusDriver.from_dict(_read_json(path))
        except Exception as exc:
            failed.append((path, exc))
            continue
        loaded.append((path, driver))

    registry = DriverRegistry()
    for _, drv in loaded:
        registry.register(drv)

    return registry, loaded, failed, sorted(still_needed)


def _fast_path(drivers_dir, still_needed, loaded, failed, isfile, path_join):
    """Try ``<drivers_dir>/<type>.json`` for each needed type."""
    for type_name in sorted(still_needed):
        path = path_join(drivers_dir, type_name + ".json")
        if not isfile(path):
            continue
        try:
            data = _read_json(path)
        except Exception:
            continue  # malformed -- fall through to scan
        if data.get("name") != type_name:
            continue  # filename matches but internal name doesn't
        try:
            driver = ModbusDriver.from_dict(data)
        except Exception as exc:
            failed.append((path, exc))
            continue
        loaded.append((path, driver))
    # Mutate still_needed outside the loop to keep semantics clear.
    for _path, drv in loaded:
        still_needed.discard(drv.name)


def _scan_fallback(
    drivers_dir, still_needed, already_loaded_paths, loaded, failed, listdir, isfile, path_join
):
    """One pass through ``drivers_dir``: parse JSON, build only matches."""
    for path in _list_json_files(drivers_dir, listdir, isfile, path_join):
        if not still_needed:
            return
        if path in already_loaded_paths:
            continue
        try:
            data = _read_json(path)
        except Exception:
            continue
        driver_name = data.get("name")
        if driver_name not in still_needed:
            # Drop the dict; no Map/Frame objects were allocated for this file.
            continue
        try:
            driver = ModbusDriver.from_dict(data)
        except Exception as exc:
            failed.append((path, exc))
            still_needed.discard(driver_name)
            continue
        loaded.append((path, driver))
        still_needed.discard(driver_name)


def _simple_path_join(a: str, b: str) -> str:
    """Minimal ``os.path.join`` replacement for MicroPython builds that
    don't ship ``os.path``. Handles trailing slashes and absolute ``b``.
    """
    if not a:
        return b
    if b.startswith("/"):
        return b
    if a.endswith("/"):
        return a + b
    return a + "/" + b


# MicroPython's ``os`` module doesn't ship an ``os.path`` submodule. Access
# via ``getattr`` and fall back to ``os.stat`` mode bits when the direct
# helpers are missing.
def _os_isfile(path: str) -> bool:
    try:
        import os

        os_path = getattr(os, "path", None)
        if os_path is not None and hasattr(os_path, "isfile"):
            return os_path.isfile(path)
        mode = os.stat(path)[0]
        return (mode & 0x8000) != 0  # S_IFREG
    except OSError:
        return False


def _os_isdir(path: str) -> bool:
    try:
        import os

        os_path = getattr(os, "path", None)
        if os_path is not None and hasattr(os_path, "isdir"):
            return os_path.isdir(path)
        mode = os.stat(path)[0]
        return (mode & 0x4000) != 0  # S_IFDIR
    except OSError:
        return False


def load_topology_file(path: str):
    """Read a topology JSON file and return a :class:`Topology`."""
    with open(path) as f:
        return Topology.from_json(f.read())
