"""Tests for the lazy topology-driven driver loader.

These tests never touch the real filesystem -- they inject in-memory
``listdir`` / ``isfile`` / ``isdir`` / ``path_join`` primitives plus a fake
``open`` that reads from a dict. That keeps them fast and portable.
"""

import builtins
import io
import json

from mpmodbus import Topology
from mpmodbus.loader import load_drivers_for_topology, topology_device_types
from tests._framework import assert_equal, assert_in, assert_true

# ---------------------------------------------------------------------------
# In-memory filesystem shim
# ---------------------------------------------------------------------------


class _FakeFS:
    """Maps absolute-ish paths to file contents; supports directory listings."""

    def __init__(self, files):
        # files: {"drivers/": [...filename...], "drivers/X.json": "{...}", ...}
        self.files = dict(files)
        # listdir returns keys that are recorded explicitly as directory children.
        self.dirs = {k for k in files if k.endswith("/")}

    def listdir(self, path):
        key = path if path.endswith("/") else path + "/"
        if key not in self.files:
            raise OSError(2, "no such dir", path)
        return list(self.files[key])

    def isfile(self, path):
        return path in self.files and not path.endswith("/")

    def isdir(self, path):
        key = path if path.endswith("/") else path + "/"
        return key in self.files

    def path_join(self, a, b):
        if a.endswith("/"):
            return a + b
        return a + "/" + b

    def open(self, path, mode="r", *args, **kwargs):
        if path not in self.files:
            raise FileNotFoundError(path)
        return io.StringIO(self.files[path])


def _install_open(fs, monkeypatches):
    """Swap out ``builtins.open`` for the duration of the test and record the
    original so we can restore it via the provided list.
    """
    original = builtins.open
    monkeypatches.append(("open", original))
    builtins.open = fs.open


def _restore(monkeypatches):
    for name, orig in monkeypatches:
        if name == "open":
            builtins.open = orig


# ---------------------------------------------------------------------------
# Topology helper
# ---------------------------------------------------------------------------


def _topology(device_types):
    return Topology.from_list(
        [
            {
                "name": "tcp://stub",
                "devices": [
                    {"node": i + 1, "name": "d{}".format(i), "type": t, "polling_interval": 1.0}
                    for i, t in enumerate(device_types)
                ],
            }
        ]
    )


def _driver_json(name, frames=None):
    return json.dumps(
        {
            "name": name,
            "frames": frames or [],
        }
    )


# ---------------------------------------------------------------------------
# Basic helpers
# ---------------------------------------------------------------------------


def test_topology_device_types_returns_set_of_types():
    topo = _topology(["A", "B", "A"])  # duplicates collapse
    assert_equal(topology_device_types(topo), {"A", "B"})


# ---------------------------------------------------------------------------
# Fast path
# ---------------------------------------------------------------------------


def test_fast_path_loads_only_the_matching_file():
    fs = _FakeFS(
        {
            "/drv/": ["A.json", "B.json", "UNRELATED.json"],
            "/drv/A.json": _driver_json("A"),
            "/drv/B.json": _driver_json("B"),
            "/drv/UNRELATED.json": _driver_json("UNRELATED"),
        }
    )
    monkey = []
    _install_open(fs, monkey)
    try:
        registry, loaded, failed, unresolved = load_drivers_for_topology(
            "/drv",
            _topology(["A"]),
            listdir=fs.listdir,
            isfile=fs.isfile,
            isdir=fs.isdir,
            path_join=fs.path_join,
        )
    finally:
        _restore(monkey)

    assert_equal([drv.name for _, drv in loaded], ["A"])
    assert_equal(failed, [])
    assert_equal(unresolved, [])
    assert_true("A" in registry)
    assert_true("B" not in registry)


def test_fast_path_skips_file_whose_internal_name_mismatches():
    # File is named "A.json" but declares name "something_else". The fast
    # path must skip it and let the scan find the real match.
    fs = _FakeFS(
        {
            "/drv/": ["A.json", "real-A.json"],
            "/drv/A.json": _driver_json("something_else"),
            "/drv/real-A.json": _driver_json("A"),
        }
    )
    monkey = []
    _install_open(fs, monkey)
    try:
        registry, loaded, failed, unresolved = load_drivers_for_topology(
            "/drv",
            _topology(["A"]),
            listdir=fs.listdir,
            isfile=fs.isfile,
            isdir=fs.isdir,
            path_join=fs.path_join,
        )
    finally:
        _restore(monkey)

    assert_equal(len(loaded), 1)
    assert_equal(loaded[0][0], "/drv/real-A.json")
    assert_equal(unresolved, [])


# ---------------------------------------------------------------------------
# Scan fallback
# ---------------------------------------------------------------------------


def test_scan_finds_driver_when_filename_does_not_match():
    fs = _FakeFS(
        {
            "/drv/": ["TANG.json", "OTHER.json"],
            "/drv/TANG.json": _driver_json("CONEXTRL"),
            "/drv/OTHER.json": _driver_json("OTHER"),
        }
    )
    monkey = []
    _install_open(fs, monkey)
    try:
        registry, loaded, failed, unresolved = load_drivers_for_topology(
            "/drv",
            _topology(["CONEXTRL"]),
            listdir=fs.listdir,
            isfile=fs.isfile,
            isdir=fs.isdir,
            path_join=fs.path_join,
        )
    finally:
        _restore(monkey)

    assert_equal([drv.name for _, drv in loaded], ["CONEXTRL"])
    assert_equal(loaded[0][0], "/drv/TANG.json")


def test_scan_does_not_build_drivers_for_non_matching_files():
    # The scan must parse candidate JSON but only build ModbusDriver objects
    # for matching names -- that's the whole memory-savings point. We verify
    # this by checking that the file with a broken `from_dict` payload (an
    # unknown format) is happily skipped without surfacing as "failed",
    # because its name isn't one we need.
    fs = _FakeFS(
        {
            "/drv/": ["TANG.json", "BROKEN.json"],
            "/drv/TANG.json": _driver_json("CONEXTRL"),
            "/drv/BROKEN.json": json.dumps(
                {
                    "name": "BROKEN",
                    "frames": [
                        {
                            "name": "f",
                            "function": 3,
                            "start_register": 0,
                            "register_count": 1,
                            "maps": [
                                {"register": 0, "format": "this-format-does-not-exist", "name": "x"}
                            ],
                        }
                    ],
                }
            ),
        }
    )
    monkey = []
    _install_open(fs, monkey)
    try:
        registry, loaded, failed, unresolved = load_drivers_for_topology(
            "/drv",
            _topology(["CONEXTRL"]),
            listdir=fs.listdir,
            isfile=fs.isfile,
            isdir=fs.isdir,
            path_join=fs.path_join,
        )
    finally:
        _restore(monkey)

    assert_equal([drv.name for _, drv in loaded], ["CONEXTRL"])
    # BROKEN.json had an unknown format but we never built a ModbusDriver
    # from it, so it's not in failed.
    assert_equal(failed, [])


# ---------------------------------------------------------------------------
# Unresolved types
# ---------------------------------------------------------------------------


def test_unresolved_lists_missing_types_sorted():
    fs = _FakeFS(
        {
            "/drv/": ["A.json"],
            "/drv/A.json": _driver_json("A"),
        }
    )
    monkey = []
    _install_open(fs, monkey)
    try:
        registry, loaded, failed, unresolved = load_drivers_for_topology(
            "/drv",
            _topology(["A", "Z", "M"]),
            listdir=fs.listdir,
            isfile=fs.isfile,
            isdir=fs.isdir,
            path_join=fs.path_join,
        )
    finally:
        _restore(monkey)

    assert_equal(unresolved, ["M", "Z"])


# ---------------------------------------------------------------------------
# Extras and failure reporting
# ---------------------------------------------------------------------------


def test_extra_paths_are_always_loaded():
    fs = _FakeFS(
        {
            "/drv/": ["A.json"],
            "/drv/A.json": _driver_json("A"),
            "/extra/custom.json": _driver_json("CUSTOM"),
        }
    )
    monkey = []
    _install_open(fs, monkey)
    try:
        registry, loaded, failed, unresolved = load_drivers_for_topology(
            "/drv",
            _topology(["A"]),
            extra_paths=["/extra/custom.json"],
            listdir=fs.listdir,
            isfile=fs.isfile,
            isdir=fs.isdir,
            path_join=fs.path_join,
        )
    finally:
        _restore(monkey)

    names = [drv.name for _, drv in loaded]
    assert_in("A", names)
    assert_in("CUSTOM", names)


def test_simple_path_join_behaves_like_os_path_join():
    # Independent regression guard for the MicroPython fallback used when
    # ``os.path`` is not available. Must handle trailing-slash / absolute-b /
    # empty-a correctly.
    from mpmodbus.loader import _simple_path_join

    assert_equal(_simple_path_join("a", "b"), "a/b")
    assert_equal(_simple_path_join("a/", "b"), "a/b")
    assert_equal(_simple_path_join("a", "/b"), "/b")  # absolute right side
    assert_equal(_simple_path_join("", "b"), "b")
    assert_equal(_simple_path_join("/root", "child"), "/root/child")
    assert_equal(_simple_path_join("/root/", "child"), "/root/child")


def test_failed_build_of_matching_driver_is_reported():
    fs = _FakeFS(
        {
            "/drv/": ["A.json"],
            "/drv/A.json": json.dumps(
                {
                    "name": "A",
                    "frames": [
                        {
                            "name": "f",
                            "function": 3,
                            "start_register": 0,
                            "register_count": 1,
                            "maps": [{"register": 0, "format": "bogus-format", "name": "x"}],
                        }
                    ],
                }
            ),
        }
    )
    monkey = []
    _install_open(fs, monkey)
    try:
        registry, loaded, failed, unresolved = load_drivers_for_topology(
            "/drv",
            _topology(["A"]),
            listdir=fs.listdir,
            isfile=fs.isfile,
            isdir=fs.isdir,
            path_join=fs.path_join,
        )
    finally:
        _restore(monkey)

    assert_equal(loaded, [])
    assert_equal(len(failed), 1)
    assert_equal(failed[0][0], "/drv/A.json")
    assert_true(isinstance(failed[0][1], Exception))
