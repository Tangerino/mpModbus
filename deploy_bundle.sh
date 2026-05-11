#!/usr/bin/env bash
# Deploy the single-file mpmodbus bundle to a MicroPython board via mpremote.
#
# Mirrors deploy_esp32.sh's contract: all remote-side options are ON by
# default, override per run.
#
# What gets copied (defaults):
#     mpmodbus_bundle.py  ->  :mpmodbus.py                  (drop-in for the package)
#     main.py                                               COPY_MAIN=1
#     main_bundle.py     minimal TCP demo                   COPY_MAIN=1
#     config/topologies/*.json                              COPY_CONFIG=1
#     config/drivers/<type>.json   only those referenced    COPY_CONFIG=1
#     secrets.py                                            COPY_SECRETS=1
#     tests/, run_tests_bundle.py                           COPY_TESTS=1   (off by default)
#
# Plus, before upload:
#     - mpmodbus_bundle.py is regenerated from source (build_bundle.py).
#     - The board's existing :mpmodbus/ package directory is removed so the
#       flat :mpmodbus.py isn't shadowed                    CLEAN_PKG=1
#
# Common usage:
#     ./deploy_bundle.sh                                    # full deploy
#     SERIAL=/dev/cu.usbserial-XYZ ./deploy_bundle.sh
#     KEEP_NAME=1 ./deploy_bundle.sh                        # keep filename mpmodbus_bundle.py
#     COPY_SECRETS=0 ./deploy_bundle.sh                     # skip pushing creds
#     COPY_TESTS=1 ./deploy_bundle.sh                       # also push tests/ + run_tests_bundle.py
#     CLEAN_PKG=0 ./deploy_bundle.sh                        # leave :mpmodbus/ in place
#
# Run from the repository root.

set -euo pipefail

# ── Config ─────────────────────────────────────────────────────────────────
# Serial port of the attached board. Leave empty to be prompted every run.
# With multiple USB-serial adapters plugged in, an implicit default risks
# flashing the wrong device — the prompt forces a deliberate choice.
#   macOS:    /dev/cu.usbserial-0001   or   /dev/tty.usbserial-0001
#   Linux:    /dev/ttyUSB0             or   /dev/ttyACM0
#   Windows:  COM3, COM4, ...
SERIAL="${SERIAL:-}"

# Where the bundle lands on the board. Default is ``mpmodbus.py`` so the
# import path stays ``import mpmodbus``. Set KEEP_NAME=1 to leave the
# generated filename (mpmodbus_bundle.py) intact.
KEEP_NAME="${KEEP_NAME:-0}"

# Remove the layered ``:mpmodbus`` package directory on the board before
# uploading, so a stale package dir doesn't shadow the flat ``:mpmodbus.py``.
# On by default; set to 0 if you intentionally keep both side-by-side.
CLEAN_PKG="${CLEAN_PKG:-1}"

# Companion files (parity with deploy_esp32.sh: all on by default). Override
# any of them per run, e.g.:
#     COPY_SECRETS=0 ./deploy_bundle.sh
COPY_MAIN="${COPY_MAIN:-1}"
COPY_CONFIG="${COPY_CONFIG:-1}"
COPY_SECRETS="${COPY_SECRETS:-1}"

# On-device parity test: push tests/ + run_tests_bundle.py so the full suite
# can run against the bundle on the board. Off by default -- keeps the deploy
# small. Opt in when you want the strongest signal that the bundle works on
# the actual silicon (not just the unix-port MicroPython):
#     COPY_TESTS=1 ./deploy_bundle.sh
COPY_TESTS="${COPY_TESTS:-1}"
# ───────────────────────────────────────────────────────────────────────────


# ---------------------------------------------------------------------------
# Helpers (port resolution mirrors deploy_esp32.sh)
# ---------------------------------------------------------------------------

list_ports() {
    local dev
    for dev in /dev/cu.* \
               /dev/tty.usb* /dev/tty.wchusbserial* /dev/tty.SLAB_USBtoUART* \
               /dev/ttyUSB* /dev/ttyACM*; do
        [[ -e "$dev" ]] || continue
        echo "$dev"
    done
}

is_port_busy() {
    local port="$1"
    if command -v lsof >/dev/null 2>&1; then
        lsof -t -- "$port" >/dev/null 2>&1
        return $?
    fi
    return 1
}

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
            is_port_busy "$p" && tag="  [BUSY]"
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
            q|Q|quit|exit) return 1 ;;
            c|C|custom)
                local custom
                read -r -p "Enter device path: " custom
                if [[ -n "$custom" ]]; then echo "$custom"; return 0; fi
                echo "(empty input)" >&2
                ;;
            ''|*[!0-9]*) echo "Invalid selection: $choice" >&2 ;;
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

resolve_serial() {
    while true; do
        if [[ -z "$SERIAL" ]]; then
            : # no preference set — fall through to picker without an error
        elif [[ ! -e "$SERIAL" && "$SERIAL" != COM* ]]; then
            echo "Serial port '$SERIAL' does not exist." >&2
        elif is_port_busy "$SERIAL"; then
            echo "Serial port '$SERIAL' is BUSY (another process has it open)." >&2
        else
            return 0
        fi

        local new
        if ! new=$(pick_port); then echo "Aborted." >&2; exit 1; fi
        SERIAL="$new"
        echo "→ Using $SERIAL" >&2
    done
}

# Catch silent typos in secrets.py BEFORE we push it. main.py reads every
# attribute via ``getattr(secrets, NAME, default)``, so a misspelling
# ("QUITE = True") is silently ignored. WARN only -- deploy still proceeds.
lint_secrets() {
    [[ -f secrets.py ]] || return 0
    python3 - <<'PY'
import ast, sys

KNOWN = {
    "WIFI_SSID", "WIFI_PASSWORD",
    "SYNC_NTP", "NTP_HOST",
    "SHOW_READINGS", "SHOW_PERSIST", "SHOW_EVENTS", "SHOW_ERRORS", "SHOW_STATS",
    "SHOW_RAW_REGISTERS",
}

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


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

# Preflight: tools available?
for tool in mpremote python3; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "ERROR: $tool is not installed." >&2
        exit 1
    fi
done

# Preflight: at the repo root?
for f in mpmodbus build_bundle.py; do
    if [[ ! -e "$f" ]]; then
        echo "ERROR: '$f' not found. Run from the mpModbus repository root." >&2
        exit 1
    fi
done

# Always rebuild so the bundle reflects the current source tree.
echo "→ Rebuilding bundle from source..."
python3 build_bundle.py

if [[ ! -f mpmodbus_bundle.py ]]; then
    echo "ERROR: build_bundle.py did not produce mpmodbus_bundle.py" >&2
    exit 1
fi

resolve_serial

# Stage the bundle under the on-board name we want. Using a stage dir keeps
# the source-tree filename (mpmodbus_bundle.py) untouched while letting us
# upload it as :mpmodbus.py.
STAGE=".deploy_bundle_stage"
rm -rf "$STAGE"
mkdir -p "$STAGE"
trap 'rm -rf "$STAGE"' EXIT

if [[ "$KEEP_NAME" == "1" ]]; then
    cp mpmodbus_bundle.py "$STAGE/mpmodbus_bundle.py"
    bundle_target="$STAGE/mpmodbus_bundle.py"
    bundle_label="mpmodbus_bundle.py"
else
    cp mpmodbus_bundle.py "$STAGE/mpmodbus.py"
    bundle_target="$STAGE/mpmodbus.py"
    bundle_label="mpmodbus.py (renamed from mpmodbus_bundle.py)"
fi

# Optional: nuke the layered package on the board so a stale ``:mpmodbus/``
# directory doesn't shadow our flat ``:mpmodbus.py``.
if [[ "$CLEAN_PKG" == "1" ]]; then
    echo "→ Removing :mpmodbus/ on board (CLEAN_PKG=1)..."
    # mpremote returns non-zero if the path doesn't exist; that's fine.
    mpremote connect "$SERIAL" rm -r :mpmodbus 2>/dev/null || true
fi

# Build the upload list. Put everything into one mpremote session (``+``)
# so the serial port opens once.
mpremote_args=(connect "$SERIAL" cp "$bundle_target" :)

summary="$bundle_label"

if [[ "$COPY_MAIN" == "1" ]]; then
    if [[ -f main.py ]]; then
        mpremote_args+=(+ cp main.py :)
        summary+=", main.py"
    else
        echo "WARN: COPY_MAIN=1 but ./main.py is missing; skipping." >&2
    fi
    # Sibling: minimal bundle example. Pushed under the same flag because
    # it's the same kind of artifact (a runnable demo at the board root).
    if [[ -f main_bundle.py ]]; then
        mpremote_args+=(+ cp main_bundle.py :)
        summary+=", main_bundle.py"
    fi
fi

# Slim config staging (topologies + only the drivers they reference).
if [[ "$COPY_CONFIG" == "1" ]]; then
    if [[ -d config ]]; then
        cfg_stage="$STAGE/config"
        mkdir -p "$cfg_stage/topologies" "$cfg_stage/drivers"
        shopt -s nullglob
        for t in config/topologies/*.json; do
            cp "$t" "$cfg_stage/topologies/"
        done
        shopt -u nullglob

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
        for drv in $needed; do
            src="config/drivers/${drv}.json"
            [[ -f "$src" ]] && cp "$src" "$cfg_stage/drivers/"
        done

        mpremote_args+=(+ cp -r "$cfg_stage" :)
        summary+=", config/ (slim)"
    else
        echo "WARN: COPY_CONFIG=1 but ./config does not exist; skipping." >&2
    fi
fi

if [[ "$COPY_SECRETS" == "1" ]]; then
    if [[ -f secrets.py ]]; then
        lint_secrets
        mpremote_args+=(+ cp secrets.py :)
        summary+=", secrets.py"
    else
        echo "WARN: COPY_SECRETS=1 but ./secrets.py is missing; skipping." >&2
    fi
fi

# Optional: push tests/ + run_tests.py + run_tests_bundle.py so the full
# 298-test suite can run against the bundle on the device. run_tests_bundle.py
# wires sys.modules to point at the bundle and then ``import run_tests`` to
# reuse the existing runner -- so run_tests.py must be on the board too.
if [[ "$COPY_TESTS" == "1" ]]; then
    missing=0
    [[ -d tests ]]                 || { echo "WARN: COPY_TESTS=1 but ./tests/ is missing; skipping." >&2; missing=1; }
    [[ -f run_tests.py ]]          || { echo "WARN: COPY_TESTS=1 but ./run_tests.py is missing; skipping." >&2; missing=1; }
    [[ -f run_tests_bundle.py ]]   || { echo "WARN: COPY_TESTS=1 but ./run_tests_bundle.py is missing; skipping." >&2; missing=1; }
    if [[ "$missing" == "0" ]]; then
        # Strip CPython bytecode / OS junk so it doesn't land on the board.
        find tests -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
        find tests -type f -name ".DS_Store" -delete 2>/dev/null || true
        mpremote_args+=(+ cp -r tests : + cp run_tests.py : + cp run_tests_bundle.py :)
        summary+=", tests/, run_tests.py, run_tests_bundle.py"
    fi
fi

mpremote_args+=(+ ls /)

echo "→ Target: $SERIAL"
echo "→ Copying $summary ..."
mpremote "${mpremote_args[@]}"

# Remove the staging dir explicitly: the EXIT trap won't run because the
# script ends with ``exec mpremote ... repl`` (exec replaces the shell, so
# bash never reaches its EXIT hook). Trap stays as a safety net for the
# error / interrupt paths above.
rm -rf "$STAGE"
trap - EXIT

echo
echo "✓ Deploy complete."
echo
echo "Notes:"
if [[ "$KEEP_NAME" == "1" ]]; then
    echo "  - Bundle is on the board as :mpmodbus_bundle.py."
    echo "    Import with: import mpmodbus_bundle as mpmodbus"
else
    echo "  - Bundle is on the board as :mpmodbus.py (drop-in for the package)."
    echo "    Existing code that does 'from mpmodbus import ...' works unchanged."
fi
if [[ "$CLEAN_PKG" != "1" ]]; then
    echo "  - Tip: if a stale :mpmodbus/ package directory is on the board,"
    echo "    re-run with CLEAN_PKG=1 to remove it (otherwise it shadows the bundle)."
fi
echo
echo "→ Entering REPL on $SERIAL. Press Ctrl-] to exit."
echo "  Once at the >>> prompt, run:"
if [[ "$COPY_MAIN" == "1" && -f main.py ]]; then
    echo "      >>> import main; main.run()                      # sample (Wi-Fi + Collector)"
fi
if [[ "$COPY_MAIN" == "1" && -f main_bundle.py ]]; then
    echo "      >>> import main_bundle; main_bundle.run()        # bundle-aware Collector demo"
fi
if [[ "$COPY_TESTS" == "1" && -d tests && -f run_tests_bundle.py ]]; then
    echo "      >>> import run_tests_bundle; run_tests_bundle.main()  # full 298-test suite vs bundle"
fi
if [[ "$KEEP_NAME" == "1" ]]; then
    echo "      >>> import mpmodbus_bundle as mpmodbus           # confirm bundle loaded"
    echo "      >>> print(mpmodbus.__version__)"
else
    echo "      >>> import mpmodbus; print(mpmodbus.__version__) # confirm bundle loaded"
fi
echo

exec mpremote connect "$SERIAL" repl
