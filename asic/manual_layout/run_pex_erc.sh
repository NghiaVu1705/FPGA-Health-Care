#!/usr/bin/env bash
# run_pex_erc.sh — Run Magic R+C parasitic extraction + basic ERC (shorts, floating wells/taps).
# All .ext/.sim/.nodes/.res.ext/.spice/.json/.log outputs stay strictly inside --out-dir.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=pdk_env.sh
source "${SCRIPT_DIR}/pdk_env.sh"

INPUT=""
CELL=""
OUT_DIR=""
CTHRESH="0.01"
RTHRESH="10"
PWR_NET="VPWR"
GND_NET="VGND"

usage() {
    cat <<EOF
Usage: $0 --input <file.mag|file.gds> --cell <top_cell> --out-dir <dir> [options]

Options:
  --cthresh <fF>     Parasitic cap threshold (default: 0.01)
  --rthresh <ohm>    Parasitic res threshold (default: 10)
  --pwr-net <name>   Power supply net label for ERC short check (default: VPWR)
  --gnd-net <name>   Ground net label for ERC short check (default: VGND)
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --input) INPUT="$2"; shift 2 ;;
        --cell) CELL="$2"; shift 2 ;;
        --out-dir) OUT_DIR="$2"; shift 2 ;;
        --cthresh) CTHRESH="$2"; shift 2 ;;
        --rthresh) RTHRESH="$2"; shift 2 ;;
        --pwr-net) PWR_NET="$2"; shift 2 ;;
        --gnd-net) GND_NET="$2"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "ERROR: unknown argument: $1" >&2; usage; exit 1 ;;
    esac
done

if [ -z "$INPUT" ] || [ -z "$CELL" ] || [ -z "$OUT_DIR" ]; then
    echo "ERROR: --input, --cell, and --out-dir are required." >&2
    usage
    exit 1
fi

INPUT="$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$INPUT")"
OUT_DIR="$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$OUT_DIR")"
[ -f "$INPUT" ] || { echo "ERROR: input file not found: $INPUT" >&2; exit 1; }
[ -n "$MAGIC_BIN" ] || { echo "ERROR: magic not found" >&2; exit 1; }
[ -n "$MAGIC_RC" ] || { echo "ERROR: sky130A.magicrc not found" >&2; exit 1; }
mkdir -p "$OUT_DIR"

PEX_LOG="${OUT_DIR}/${CELL}_pex_erc.log"
PEX_SPICE="${OUT_DIR}/${CELL}_pex.spice"
PEX_JSON="${OUT_DIR}/${CELL}_pex_erc.json"

(
    cd "$OUT_DIR"
    INPUT_FILE="$INPUT" CELL_NAME="$CELL" OUT_DIR="$OUT_DIR" \
    CTHRESH="$CTHRESH" RTHRESH="$RTHRESH" PWR_NET="$PWR_NET" GND_NET="$GND_NET" \
        "$MAGIC_BIN" -noconsole -dnull -rcfile "$MAGIC_RC" \
        "${SCRIPT_DIR}/run_pex_erc.tcl"
) >"$PEX_LOG" 2>&1

python3 - "$PEX_SPICE" "$PEX_LOG" "$PEX_JSON" "$CELL" "$PWR_NET" "$GND_NET" "$CTHRESH" "$RTHRESH" <<'PY'
import json, os, re, sys
pex_spice, pex_log, out_json, cell, pwr_net, gnd_net, cthresh, rthresh = sys.argv[1:9]

spice_text = ""
if os.path.isfile(pex_spice):
    with open(pex_spice, "r", encoding="utf-8", errors="ignore") as fh:
        spice_text = fh.read()
log_text = ""
if os.path.isfile(pex_log):
    with open(pex_log, "r", encoding="utf-8", errors="ignore") as fh:
        log_text = fh.read()

devices = []
caps = []
ress = []
floating_well_warnings = []
pwr_gnd_short = False

for ln in spice_text.splitlines():
    s = ln.strip()
    if not s or s.startswith("*"):
        continue
    if s.startswith("X"):
        parts = s.split()
        if len(parts) >= 6:
            devices.append(s)
            bulk = parts[4]
            if bulk.lower() in ("err", "error", "floating", "vdd?", "gnd?"):
                floating_well_warnings.append(f"suspicious_bulk:{parts[0]}:{bulk}")
            # Check PFET/NFET bulk connection sanity against expected rails
            model = parts[5]
            if "pfet" in model and bulk == gnd_net:
                floating_well_warnings.append(f"pfet_bulk_tied_to_gnd:{parts[0]}")
            if "nfet" in model and bulk == pwr_net:
                floating_well_warnings.append(f"nfet_bulk_tied_to_pwr:{parts[0]}")
    elif s.startswith("C"):
        caps.append(s)
    elif s.startswith("R"):
        ress.append(s)

# Check .ext / log for node merge shorts or unconnected substrate/well errors
for ln in log_text.splitlines():
    low = ln.lower()
    if "shorted" in low or (pwr_net.lower() in low and gnd_net.lower() in low and "merge" in low):
        pwr_gnd_short = True
    if "floating" in low and ("well" in low or "substrate" in low or "sub" in low):
        floating_well_warnings.append(ln.strip())

# Check extracted node names inside subckt for rail merge alias (e.g. "pwr" replaced by "gnd")
subckt_lines = [ln.strip() for ln in spice_text.splitlines() if ln.strip().lower().startswith(".subckt")]
if subckt_lines:
    ports = subckt_lines[0].split()[2:]
    if pwr_net in ports and gnd_net in ports and pwr_net == gnd_net:
        pwr_gnd_short = True

# Sum approximate total extracted capacitance (fF) if present in spice lines
total_cap_ff = 0.0
for c_ln in caps:
    toks = c_ln.split()
    if len(toks) >= 4:
        val_tok = toks[3]
        m = re.match(r"^([0-9.eE+-]+)([a-zA-Z]*)$", val_tok)
        if m:
            num = float(m.group(1))
            unit = m.group(2).lower()
            scale = {"f": 1.0, "ff": 1.0, "p": 1e3, "pf": 1e3, "n": 1e6, "nf": 1e6, "a": 1e-3, "af": 1e-3, "": 1e15}.get(unit, 1.0)
            total_cap_ff += num * scale

# Check if any devices have substrate/well nodes disconnected from rails (basic heuristic)
erc_errors = []
if not os.path.isfile(pex_spice):
    erc_errors.append("missing_pex_spice_output")
if pwr_gnd_short:
    erc_errors.append(f"short_detected:{pwr_net}<->{gnd_net}")
if len(devices) == 0:
    erc_errors.append("no_mos_devices_extracted")
erc_errors.extend(floating_well_warnings)

status = "PASS" if len(erc_errors) == 0 else "FAIL"
payload = {
    "tool": "magic_pex_erc",
    "cell_name": cell,
    "pex_spice": pex_spice,
    "cthresh_ff": float(cthresh),
    "rthresh_ohm": float(rthresh),
    "pwr_net": pwr_net,
    "gnd_net": gnd_net,
    "extracted_device_count": len(devices),
    "extracted_cap_count": len(caps),
    "extracted_res_count": len(ress),
    "total_cap_ff_approx": round(total_cap_ff, 4),
    "pwr_gnd_short": pwr_gnd_short,
    "erc_errors": erc_errors,
    "status": status,
}
with open(out_json, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, indent=2)

print(f"PEX_DEVICES={len(devices)}")
print(f"PEX_CAPS={len(caps)}")
print(f"PEX_RESS={len(ress)}")
print(f"PEX_TOTAL_CAP_FF={payload['total_cap_ff_approx']}")
print(f"ERC_STATUS={status}")
print(f"PEX_ERC_JSON={out_json}")
sys.exit(0 if status == "PASS" else 2)
PY
