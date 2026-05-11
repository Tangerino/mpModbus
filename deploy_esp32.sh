#!/usr/bin/env bash
# Deploy mpmodbus to a MicroPython board via mpremote.
#
# Edit SERIAL below, or override per run:
#     SERIAL=/dev/cu.usbserial-1340 ./deploy_esp32.sh
#
# What gets copied (defaults):
#     mpmodbus/                                     library code
#     tests/                                        hermetic test framework
#     run_tests.py                                  ── ENTRY: hermetic tests
#     main.py                                       ── ENTRY: sample program
#     config/topologies/*.json                      if COPY_CONFIG=1 (default)
#     config/drivers/<type>.json    only those referenced by a topology
#     secrets.py                                    if COPY_SECRETS=1 (default 0)
#
# Two entry points sit at the board root after deploy. They have one job
# each so the boundary is obvious:
#
#     >>> import main; main.run()              # the sample program
#                                              #   - brings up Wi-Fi from secrets.py
#                                              #   - loads config/topologies/topology_esp32.json
#                                              #   - starts the Collector via mpModbus
#
#     >>> import run_tests; run_tests.main()   # the hermetic test suite
#                                              #   - no Wi-Fi, no secrets, no topology
#                                              #   - just runs the tests/ modules
#
# The local ``config/drivers/`` folder contains ~100 JSON files (catalog of
# every supported meter / inverter). We never copy it wholesale to the
# board -- instead we read the ``"type"`` fields from the topology JSONs
# and push only the matching driver files. Keeps the deploy fast and the
# board's flash budget sane.
#
# Run from the repository root. If the configured port is missing or busy,
# the script lists the available devices and lets you pick one interactively.

set -euo pipefail

# ── Config ─────────────────────────────────────────────────────────────────
# Serial port of the attached board. Common patterns:
#   macOS:    /dev/cu.usbserial-0001   or   /dev/cu.wchusbserial-XXXX
#             /dev/tty.usbserial-0001  (dial-in node — also accepted)
#   Linux:    /dev/ttyUSB0             or   /dev/ttyACM0
#   Windows:  COM3, COM4, ...
#
# Leave SERIAL empty to be prompted every run. With multiple USB-serial
# adapters plugged in (a common bench setup), an implicit default risks
# flashing the wrong device — the prompt forces a deliberate choice.
SERIAL="${SERIAL:-}"

# Whether to upload the ``config/`` folder (drivers + topologies) to the
# board. The Collector needs it on-device; tests don't. Override per run:
#     COPY_CONFIG=0 ./deploy_esp32.sh
COPY_CONFIG="${COPY_CONFIG:-1}"

# Whether to upload the local ``secrets.py`` (Wi-Fi creds + TOPOLOGY pick).
# Off by default -- auto-pushing credentials is a footgun. Opt in with:
#     COPY_SECRETS=1 ./deploy_esp32.sh
COPY_SECRETS="${COPY_SECRETS:-1}"
# ───────────────────────────────────────────────────────────────────────────


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# Echo each plausible serial device that currently exists on this host.
# Uses globbing + -e guard so unmatched patterns don't appear literally.
# macOS exposes USB-serial adapters under both /dev/cu.* (callout, non-
# blocking — preferred for flashing) AND /dev/tty.* (dial-in, blocks on
# open until DCD asserts). Some users / udev rules surface only the tty.*
# node, so we list both. tty patterns are narrowed to USB-ish prefixes to
# avoid pulling in /dev/tty.Bluetooth-Incoming-Port and friends.
list_ports() {
    local dev
    for dev in /dev/cu.* \
               /dev/tty.usb* /dev/tty.wchusbserial* /dev/tty.SLAB_USBtoUART* \
               /dev/ttyUSB* /dev/ttyACM*; do
        [[ -e "$dev" ]] || continue
        echo "$dev"
    done
}

# Return 0 if something has the given port open, non-zero otherwise.
# Uses lsof when available; otherwise conservatively reports "not busy"
# (mpremote itself will then surface any open failure).
is_port_busy() {
    local port="$1"
    if command -v lsof >/dev/null 2>&1; then
        lsof -t -- "$port" >/dev/null 2>&1
        return $?
    fi
    return 1
}

# Interactive picker. Echoes the chosen device to stdout; returns non-zero
# if the user quits. All prompts / info go to stderr so the caller can
# capture the choice with ``$(...)``.
pick_port() {
    local -a ports=()
    while IFS= read -r p; do ports+=("$p"); done < <(list_ports)

    if (( ${#ports[@]} == 0 )); then
        echo "No serial devices found. Plug in the board and retry." >&2
        return 1
    fi

    {
        echo
        echo "Available serial devices:"
        local i=1
        for p in "${ports[@]}"; do
            local tag=""
            if is_port_busy "$p"; then
                tag="  [BUSY]"
            fi
            printf "  %d) %s%s\n" "$i" "$p" "$tag"
            i=$((i + 1))
        done
        echo "  c) enter a custom path"
        echo "  q) quit"
        echo
    } >&2

    while true; do
        local choice
        read -r -p "Pick a device [1-${#ports[@]} / c / q]: " choice
        case "$choice" in
            q|Q|quit|exit)
                return 1
                ;;
            c|C|custom)
                local custom
                read -r -p "Enter device path: " custom
                if [[ -n "$custom" ]]; then
                    echo "$custom"
                    return 0
                fi
                echo "(empty input)" >&2
                ;;
            ''|*[!0-9]*)
                echo "Invalid selection: $choice" >&2
                ;;
            *)
                if (( choice >= 1 && choice <= ${#ports[@]} )); then
                    echo "${ports[$((choice - 1))]}"
                    return 0
                fi
                echo "Out of range: $choice" >&2
                ;;
        esac
    done
}

# Loop: while SERIAL is missing or busy, print why and invoke the picker.
# Updates the global SERIAL variable with the user's choice.
resolve_serial() {
    while true; do
        if [[ -z "$SERIAL" ]]; then
            : # no preference set — fall through to picker without an error
        elif [[ ! -e "$SERIAL" && "$SERIAL" != COM* ]]; then
            echo "Serial port '$SERIAL' does not exist." >&2
        elif is_port_busy "$SERIAL"; then
            echo "Serial port '$SERIAL' is BUSY (another process has it open)." >&2
            if command -v lsof >/dev/null 2>&1; then
                echo "Holders:" >&2
                lsof -- "$SERIAL" 2>/dev/null | tail -n +2 | awk '{print "  "$1" (pid "$2")"}' >&2
            fi
        else
            return 0
        fi

        local new
        if ! new=$(pick_port); then
            echo "Aborted." >&2
            exit 1
        fi
        SERIAL="$new"
        echo "→ Using $SERIAL" >&2
    done
}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

# Preflight: mpremote available?
if ! command -v mpremote >/dev/null 2>&1; then
    echo "ERROR: mpremote is not installed." >&2
    echo "       pip install mpremote" >&2
    exit 1
fi

# Preflight: running from the repo root?
for f in mpmodbus tests run_tests.py main.py; do
    if [[ ! -e "$f" ]]; then
        echo "ERROR: '$f' not found in the current directory." >&2
        echo "       Run this script from the mpModbus repository root." >&2
        exit 1
    fi
done

# Validate / interactively pick the serial port.
resolve_serial

# Strip local CPython bytecode / OS junk so it doesn't land on the board.
# Only scans the folders we're about to upload.
echo "→ Cleaning local __pycache__ / .DS_Store before copy..."
find mpmodbus tests -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
find mpmodbus tests -type f -name ".DS_Store" -delete 2>/dev/null || true

# Staging area for the slim config/ subset that actually gets uploaded.
# Lives in the repo root (not /tmp) so the path you see mpremote copy from
# is recognisable: ``./.deploy_stage/config``, not a cryptic /var/folders/...
STAGE_ROOT=".deploy_stage"

# Build a slim copy of ``config/`` under ``$STAGE_ROOT/config`` containing
# every topology file and ONLY the drivers referenced by those topologies.
# Echoes the path of the staged ``config/`` dir to stdout; all chatter goes
# to stderr.
stage_slim_config() {
    local stage_dir="$STAGE_ROOT/config"
    rm -rf "$STAGE_ROOT"
    mkdir -p "$stage_dir/topologies" "$stage_dir/drivers"

    # Topologies are small -- push them all so the on-board ``main.py`` can
    # pick the right one for its platform (and you can switch between them
    # by editing main.py without redeploying drivers).
    local topo_count=0
    shopt -s nullglob
    for t in config/topologies/*.json; do
        cp "$t" "$stage_dir/topologies/"
        topo_count=$((topo_count + 1))
    done
    shopt -u nullglob

    # Extract referenced driver type names from every topology. Topology JSON
    # is always a list-of-buses at the top level in this repo; a single-bus
    # dict is tolerated for safety. Uses python3 (ships on every macOS /
    # mainstream Linux) -- no jq dependency.
    local needed
    needed=$(python3 - <<'PY'
import glob, json
seen = set()
for path in glob.glob("config/topologies/*.json"):
    try:
        with open(path) as f:
            data = json.load(f)
    except Exception:
        continue
    buses = data if isinstance(data, list) else [data]
    for bus in buses:
        if not isinstance(bus, dict):
            continue
        for dev in bus.get("devices") or []:
            t = (dev or {}).get("type")
            if t:
                seen.add(t)
for t in sorted(seen):
    print(t)
PY
    )

    local copied=0 missing=0
    for drv in $needed; do
        local src="config/drivers/${drv}.json"
        if [[ -f "$src" ]]; then
            cp "$src" "$stage_dir/drivers/"
            copied=$((copied + 1))
        else
            echo "WARN: topology references '$drv' but config/drivers/${drv}.json is missing" >&2
            missing=$((missing + 1))
        fi
    done

    {
        echo "→ Staged $stage_dir/  ($topo_count topology file(s), $copied driver(s)${missing:+, $missing missing})"
        echo "    topologies: $(ls "$stage_dir/topologies" | tr '\n' ' ')"
        echo "    drivers:    $(ls "$stage_dir/drivers" | tr '\n' ' ')"
    } >&2
    echo "$stage_dir"
}

stage_path=""
if [[ "$COPY_CONFIG" == "1" ]]; then
    if [[ -d config ]]; then
        stage_path=$(stage_slim_config)
        # Clean up the staging dir when the script exits, no matter how.
        trap 'rm -rf "$STAGE_ROOT"' EXIT
    else
        echo "WARN: COPY_CONFIG=1 but ./config does not exist; skipping." >&2
    fi
fi

# Catch silent typos in secrets.py BEFORE we push it. The runner reads every
# attribute via ``getattr(secrets, NAME, default)``, so a misspelling
# ("QUITE = True") is silently ignored -- the runner just uses the default
# and the user wonders why the setting "didn't take". This lint walks the
# top-level uppercase names in the file and flags anything not in the known
# set. WARN only -- the deploy still proceeds.
lint_secrets() {
    [[ -f secrets.py ]] || return 0
    python3 - <<'PY'
import ast, sys

KNOWN = {
    # Wi-Fi
    "WIFI_SSID", "WIFI_PASSWORD",
    # NTP / clock
    "SYNC_NTP", "NTP_HOST",
    # Sample-program verbosity (main.py)
    "SHOW_READINGS", "SHOW_PERSIST", "SHOW_EVENTS", "SHOW_ERRORS", "SHOW_STATS",
    "SHOW_RAW_REGISTERS",
}

# Closest-match suggestion. ASCII-only Levenshtein -- good enough to catch
# QUITE -> QUIET, NTP_HOSTS -> NTP_HOST, etc.
def _dist(a, b):
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            cur.append(min(cur[-1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1]

with open("secrets.py") as f:
    tree = ast.parse(f.read(), "secrets.py")

names = []
for node in tree.body:
    if isinstance(node, ast.Assign):
        for tgt in node.targets:
            if isinstance(tgt, ast.Name) and tgt.id.isupper():
                names.append(tgt.id)
    elif isinstance(node, ast.AnnAssign):
        if isinstance(node.target, ast.Name) and node.target.id.isupper():
            names.append(node.target.id)

unknown = [n for n in names if n not in KNOWN]
if unknown:
    print("WARN: secrets.py has names main.py won't read:", file=sys.stderr)
    for n in unknown:
        ranked = sorted(KNOWN, key=lambda k: _dist(n, k))
        suggestion = ranked[0] if ranked and _dist(n, ranked[0]) <= 3 else None
        if suggestion:
            print("        {}    (did you mean {}?)".format(n, suggestion),
                  file=sys.stderr)
        else:
            print("        {}".format(n), file=sys.stderr)
    print("      Misspelled names are silently ignored at runtime.",
          file=sys.stderr)
PY
}

if [[ "$COPY_SECRETS" == "1" ]]; then
    lint_secrets
fi

echo "→ Target: $SERIAL"
summary="mpmodbus/, tests/, run_tests.py, main.py"
[[ -n "$stage_path"                        ]] && summary+=", config/ (slim)"
[[ "$COPY_SECRETS" == "1" && -f secrets.py ]] && summary+=", secrets.py"
echo "→ Copying $summary ..."

# All operations in a single mpremote session (``+`` separator) so the serial
# port is only opened once -- much faster than one connect per file. Build
# the command as an array so optional items can be appended conditionally.
mpremote_args=(connect "$SERIAL" cp -r mpmodbus : + cp -r tests :)
if [[ -n "$stage_path" ]]; then
    mpremote_args+=(+ cp -r "$stage_path" :)
fi
mpremote_args+=(+ cp run_tests.py : + cp main.py :)
if [[ "$COPY_SECRETS" == "1" ]]; then
    if [[ -f secrets.py ]]; then
        mpremote_args+=(+ cp secrets.py :)
    else
        echo "WARN: COPY_SECRETS=1 but ./secrets.py does not exist; skipping." >&2
    fi
fi
mpremote_args+=(+ ls /)

mpremote "${mpremote_args[@]}"

echo
echo "✓ Deploy complete."
echo
echo "Notes:"
if [[ -z "$stage_path" ]]; then
    echo "  - config/ was NOT copied (set COPY_CONFIG=1 and ensure ./config exists"
    echo "    to run the on-device Collector)."
else
    echo "  - config/ copied as a slim set: every topology file, but only the"
    echo "    drivers referenced by a topology (config/drivers/ has ~100 JSONs;"
    echo "    wholesale copy would overrun the board's flash)."
    echo "  - Add a new topology? Re-run this script so its drivers get pushed."
fi
if [[ "$COPY_SECRETS" != "1" || ! -f secrets.py ]]; then
    echo "  - secrets.py was NOT copied. Create it on the board from"
    echo "    secrets_example.py, or re-run with COPY_SECRETS=1 to push your"
    echo "    local copy (Wi-Fi creds: handle with care, do not commit)."
else
    echo "  - secrets.py copied from the local repo."
fi
echo
echo "→ Entering REPL on $SERIAL. Press Ctrl-] to exit."
echo "  Once at the >>> prompt, run:"
echo "      >>> import main; main.run()              # sample (Wi-Fi + Collector)"
echo "      >>> import run_tests; run_tests.main()   # hermetic test suite"
echo

# Hand the terminal over to mpremote's REPL. ``exec`` replaces the shell so
# Ctrl-] drops you straight back to the host prompt (no trailing script
# epilogue after you disconnect).
exec mpremote connect "$SERIAL" repl
