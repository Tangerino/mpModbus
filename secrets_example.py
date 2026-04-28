"""Template for the on-board ``secrets.py``.

Copy this file to ``secrets.py`` on the MicroPython board and fill in your
credentials. ``secrets.py`` **must not** be committed to version control --
add it to ``.gitignore`` if you track this project in git.

The two on-board entry points read these names via ``getattr`` with
defaults, so extra fields are silently ignored and missing ones fall back
to sensible values:

    >>> import main; main.run()         # the sample program
    >>> import run_tests; run_tests.main()   # the hermetic test suite
"""

# --- Wi-Fi -----------------------------------------------------------------

WIFI_SSID = "your-ssid"
WIFI_PASSWORD = "your-password"

# --- Optional: NTP clock sync ----------------------------------------------

# Sync the board's RTC from NTP as soon as Wi-Fi comes up. Strongly
# recommended: without this, MicroPython's RTC starts at 2000-01-01 on every
# boot and timestamps in READ/PERSIST lines reflect seconds-since-boot
# (``01:54:16`` means "1h54m uptime") rather than real wall-clock time.
SYNC_NTP = True

# Optional: override the default NTP host. Leave None to use whatever
# ``ntptime`` uses by default (usually ``pool.ntp.org``).
NTP_HOST = None  # e.g. "a.ntp.br"

# --- Sample-program verbosity ----------------------------------------------
#
# Each flag gates one printer in ``main.py``. Defaults to True (current
# behaviour) when the field is missing; set False to silence that output
# without disabling the underlying library work (accumulators, state
# tracking, etc. keep running -- only the console line is suppressed).
#
# SHOW_READINGS      = True    # per-frame "READ" block with decoded values
# SHOW_PERSIST       = True    # per-frame "PERSIST" table of filtered entries
# SHOW_EVENTS        = True    # "STATE" lines on device OFFLINE/ONLINE transitions
# SHOW_ERRORS        = True    # "ERR" lines for bus + per-device failures
# SHOW_STATS         = True    # buses/devices/frames summary printed on shutdown
# SHOW_RAW_REGISTERS = False   # pre-decode hex dump of every frame read (verbose)

# --- Topology choice -------------------------------------------------------
#
# The sample ``main.py`` picks the topology automatically based on
# platform: ``config/topologies/topology_esp32.json`` on MicroPython,
# ``config/topologies/topology_mac.json`` on CPython. Edit the
# ``TOPOLOGY_*`` constants at the top of ``main.py`` to point elsewhere,
# or write your own script using ``mpModbus(...)`` directly for full
# programmatic control.

# --- Modbus RTU pin assignment ---------------------------------------------
#
# Pins live in the bus URL inside the topology JSON, not in this file. The
# topology is the single source of truth -- a glance at the URL tells you
# exactly which UART id and GPIOs a bus expects::
#
#     "name": "modbus_rtu://1?baud=9600&bits=8&parity=N&stopbits=1&tx=20&rx=35"
#
# Add ``&de=<gpio>`` for plain RS-485 transceivers (MAX485 / SP3485 /
# XY-485) that need DE/~RE driven manually -- omit it for auto-DE modules
# (MAX13487E, etc.). All pin numbers are MCU GPIOs.
