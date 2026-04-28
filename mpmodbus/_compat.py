"""CPython / MicroPython compatibility shim.

Exports:
    IS_MICROPYTHON  -- runtime detection.
    ticks_ms()      -- monotonic millisecond counter (int).
    ticks_diff(a, b) -- a - b, MicroPython-style wraparound-safe.
    sleep_ms(ms)    -- async sleep (millisecond granularity).
    unix_time()     -- wall-clock seconds since 1970-01-01 UTC on both runtimes.
"""

import sys

IS_MICROPYTHON = sys.implementation.name == "micropython"


if IS_MICROPYTHON:
    from time import ticks_diff, ticks_ms  # noqa: F401
else:
    import time as _time

    def ticks_ms():
        return int(_time.monotonic() * 1000)

    def ticks_diff(a, b):
        return a - b


async def sleep_ms(ms):
    import asyncio

    if ms <= 0:
        await asyncio.sleep(0)
    else:
        await asyncio.sleep(ms / 1000)


# MicroPython ports (ESP32, RP2, STM32, ...) use an epoch of 2000-01-01 UTC.
# The delta to the Unix epoch (1970-01-01 UTC) is exactly 30 years = 946 684 800 s.
_MP_EPOCH_OFFSET = 946_684_800


def unix_time():
    """Return seconds since the **Unix epoch** (1970-01-01 UTC), as a float.

    MicroPython's ``time.time()`` typically returns seconds since 2000-01-01,
    which means stamps stored from an MP board and a CPython process don't
    compare directly. This helper normalizes to Unix epoch so the output is
    portable across runtimes -- useful for databases, MQTT payloads, and any
    downstream system that expects Unix time.

    Pass this as ``Collector(clock=unix_time)`` when you want portable
    timestamps. The *default* collector clock is ``time.time`` (runtime-native
    epoch) because ``time.localtime(ts)`` on each runtime naturally works
    with native stamps for display.
    """
    import time

    t = time.time()
    if IS_MICROPYTHON:
        return t + _MP_EPOCH_OFFSET
    return t
