#!/usr/bin/env bash
# run_lvs.sh — Netgen LVS comparing Magic-extracted SPICE vs schematic SPICE/Verilog netlist.
# All extracted netlists, logs, and LVS reports stay strictly inside --out-dir.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=pdk_env.sh
source "${SCRIPT_DIR}/pdk_env.sh"

LAYOUT=""
SCHEMATIC=""
CELL=""
SCHEM_CELL=""
OUT_DIR=""

usage() {
    cat <<EOF
Usage: $0 --layout <file.mag|file.gds> --schematic <file.spice|file.v> --cell <top_cell> --out-dir <dir> [--schem-cell <name>]
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --layout) LAYOUT="$2"; shift 2 ;;
        --schematic) SCHEMATIC="$2"; shift 2 ;;
        --cell) CELL="$2"; shift 2 ;;
        --schem-cell) SCHEM_CELL="$2"; shift 2 ;;
        --out-dir) OUT_DIR="$2"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "ERROR: unknown argument: $1" >&2; usage; exit 1 ;;
    esac
done

if [ -z "$LAYOUT" ] || [ -z "$SCHEMATIC" ] || [ -z "$CELL" ] || [ -z "$OUT_DIR" ]; then
    echo "ERROR: --layout, --schematic, --cell, and --out-dir are required." >&2
    usage
    exit 1
fi
[ -z "$SCHEM_CELL" ] && SCHEM_CELL="$CELL"

LAYOUT="$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$LAYOUT")"
SCHEMATIC="$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$SCHEMATIC")"
OUT_DIR="$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$OUT_DIR")"

[ -f "$LAYOUT" ] || { echo "ERROR: layout file not found: $LAYOUT" >&2; exit 1; }
[ -f "$SCHEMATIC" ] || { echo "ERROR: schematic file not found: $SCHEMATIC" >&2; exit 1; }
[ -n "$MAGIC_BIN" ] || { echo "ERROR: magic not found" >&2; exit 1; }
[ -n "$NETGEN_BIN" ] || { echo "ERROR: netgen not found" >&2; exit 1; }
[ -n "$NETGEN_SETUP" ] || { echo "ERROR: sky130A_setup.tcl not found" >&2; exit 1; }
mkdir -p "$OUT_DIR"

EXT="$(printf '%s' "${LAYOUT##*.}" | tr '[:upper:]' '[:lower:]')"
EXTRACTED_SPICE="${OUT_DIR}/${CELL}_extracted.spice"
EXTRACT_TCL="${OUT_DIR}/${CELL}_lvs_extract.tcl"
EXTRACT_LOG="${OUT_DIR}/${CELL}_lvs_extract.log"
LVS_RPT="${OUT_DIR}/${CELL}_lvs.rpt"
LVS_LOG="${OUT_DIR}/${CELL}_netgen.log"
LVS_JSON="${OUT_DIR}/${CELL}_lvs_summary.json"

if [ "$EXT" = "gds" ] || [ "$EXT" = "gds2" ]; then
    LOAD_CMD="gds readonly true
gds rescale false
gds read {$LAYOUT}
load {$CELL}"
else
    LOAD_CMD="load {$LAYOUT}"
fi

cat >"$EXTRACT_TCL" <<EOF
drc off
${LOAD_CMD}
select top cell
extract all
ext2spice lvs
ext2spice scale off
ext2spice -o {$EXTRACTED_SPICE}
quit -noprompt
EOF

(cd "$OUT_DIR" && "$MAGIC_BIN" -noconsole -dnull -rcfile "$MAGIC_RC" "$EXTRACT_TCL") >"$EXTRACT_LOG" 2>&1

if [ ! -f "$EXTRACTED_SPICE" ]; then
    echo "ERROR: Magic failed to write extracted netlist: $EXTRACTED_SPICE (see $EXTRACT_LOG)" >&2
    exit 2
fi

(
    cd "$OUT_DIR"
    "$NETGEN_BIN" -batch lvs \
        "${EXTRACTED_SPICE} ${CELL}" \
        "${SCHEMATIC} ${SCHEM_CELL}" \
        "$NETGEN_SETUP" \
        "$LVS_RPT"
) >"$LVS_LOG" 2>&1 || true

python3 - "$LVS_RPT" "$LVS_JSON" "$LAYOUT" "$SCHEMATIC" "$CELL" "$SCHEM_CELL" "$EXTRACTED_SPICE" "$NETGEN_SETUP" <<'PY'
import json, os, sys
rpt, out_json, layout, schem, cell, schem_cell, extracted, setup_tcl = sys.argv[1:9]
text = ""
if os.path.isfile(rpt):
    with open(rpt, "r", encoding="utf-8", errors="ignore") as fh:
        text = fh.read()

final_match = "Circuits match uniquely." in text
non_unique = ("Circuits match with" in text) or ("not uniquely" in text.lower())
mismatch = ("Netlists do not match." in text) or ("Circuits do not match" in text) or ("match failed" in text.lower())
pin_mismatch = "Pin matching failed" in text or "Property errors were found" in text

if final_match and not mismatch:
    status = "PASS_MATCH_UNIQUE"
    rc = 0
elif non_unique and not mismatch:
    status = "WARN_MATCH_NON_UNIQUE"
    rc = 0
elif os.path.isfile(rpt):
    status = "FAIL_MISMATCH"
    rc = 2
else:
    status = "ERROR_NO_REPORT"
    rc = 3

key_lines = [
    ln.strip() for ln in text.splitlines()
    if any(tok in ln for tok in (
        "Circuits match", "Netlists do not match", "Final result", "Property errors",
        "Device classes", "Pin matching", "Result:"
    ))
]

with open(out_json, "w", encoding="utf-8") as fh:
    json.dump({
        "tool": "netgen",
        "setup_tcl": setup_tcl,
        "layout_file": layout,
        "extracted_spice": extracted,
        "schematic_file": schem,
        "layout_cell": cell,
        "schematic_cell": schem_cell,
        "report_file": rpt,
        "status": status,
        "pin_or_property_warning": pin_mismatch,
        "key_lines": key_lines,
    }, fh, indent=2)

print(f"NETGEN_LVS_STATUS={status}")
print(f"NETGEN_LVS_JSON={out_json}")
sys.exit(rc)
PY
