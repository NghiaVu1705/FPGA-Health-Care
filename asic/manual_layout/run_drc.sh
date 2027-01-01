#!/usr/bin/env bash
# run_drc.sh — Run Magic DRC and/or KLayout DRC on a human-drawn .mag or .gds cell.
# All reports and intermediate artifacts are written strictly into --out-dir.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=pdk_env.sh
source "${SCRIPT_DIR}/pdk_env.sh"

INPUT=""
CELL=""
OUT_DIR=""
TOOL="both"
MAGIC_STYLE="full"
FAIL_ON_DRC="1"

usage() {
    cat <<EOF
Usage: $0 --input <file.mag|file.gds> --cell <top_cell> --out-dir <dir> [options]

Options:
  --tool magic|klayout|both   DRC engine(s) to run (default: both)
  --magic-style full|fast|routing  Magic DRC rule style (default: full)
  --no-fail                   Exit 0 even when violations are found (still reports FAIL)
  -h, --help                  Show this help
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --input) INPUT="$2"; shift 2 ;;
        --cell) CELL="$2"; shift 2 ;;
        --out-dir) OUT_DIR="$2"; shift 2 ;;
        --tool) TOOL="$2"; shift 2 ;;
        --magic-style) MAGIC_STYLE="$2"; shift 2 ;;
        --no-fail) FAIL_ON_DRC="0"; shift 1 ;;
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
mkdir -p "$OUT_DIR"

EXT="$(printf '%s' "${INPUT##*.}" | tr '[:upper:]' '[:lower:]')"
EXIT_CODE=0

if [ "$TOOL" = "magic" ] || [ "$TOOL" = "both" ]; then
    [ -n "$MAGIC_BIN" ] || { echo "ERROR: magic not found" >&2; exit 1; }
    [ -n "$MAGIC_RC" ] || { echo "ERROR: sky130A.magicrc not found" >&2; exit 1; }
    MAGIC_LOG="${OUT_DIR}/${CELL}_magic_drc.log"
    if ! (
        cd "$OUT_DIR"
        INPUT_FILE="$INPUT" CELL_NAME="$CELL" OUT_DIR="$OUT_DIR" \
        MAGIC_STYLE="$MAGIC_STYLE" FAIL_ON_DRC="$FAIL_ON_DRC" \
            "$MAGIC_BIN" -noconsole -dnull -rcfile "$MAGIC_RC" \
            "${SCRIPT_DIR}/run_magic_drc.tcl"
    ) >"$MAGIC_LOG" 2>&1; then
        rc=$?
        echo "Magic DRC exited with status $rc (see $MAGIC_LOG)" >&2
        EXIT_CODE=$rc
    fi
fi

if [ "$TOOL" = "klayout" ] || [ "$TOOL" = "both" ]; then
    [ -n "$KLAYOUT_BIN" ] || { echo "ERROR: klayout not found" >&2; exit 1; }
    [ -n "$KLAYOUT_DRC" ] || { echo "ERROR: sky130A KLayout DRC deck not found" >&2; exit 1; }

    GDS_INPUT="$INPUT"
    if [ "$EXT" != "gds" ] && [ "$EXT" != "gds2" ]; then
        # Export GDS into OUT_DIR using Magic (pure format conversion, NOT auto-layout).
        GDS_INPUT="${OUT_DIR}/${CELL}_for_klayout.gds"
        CONV_TCL="${OUT_DIR}/${CELL}_export_gds.tcl"
        cat >"$CONV_TCL" <<EOF
drc off
load {$INPUT}
gds noduplicates yes
gds write {$GDS_INPUT}
quit -noprompt
EOF
        (cd "$OUT_DIR" && "$MAGIC_BIN" -noconsole -dnull -rcfile "$MAGIC_RC" "$CONV_TCL") \
            >"${OUT_DIR}/${CELL}_gds_export.log" 2>&1
    fi

    KL_RPT="${OUT_DIR}/${CELL}_klayout_drc.lyrdb"
    KL_LOG="${OUT_DIR}/${CELL}_klayout_drc.log"
    KL_JSON="${OUT_DIR}/${CELL}_klayout_drc.json"

    if [ "$KLAYOUT_MODE" = "native" ]; then
        DECK_TO_RUN="$KLAYOUT_DRC"
        # Volare's sky130A_mr.drc is XML (<klayout-macro>) with a .drc suffix;
        # native KLayout expects .lydrc for XML DRC macro files.
        if head -n 1 "$KLAYOUT_DRC" 2>/dev/null | grep -q '^<?xml' && [ "${KLAYOUT_DRC##*.}" != "lydrc" ]; then
            DECK_TO_RUN="${OUT_DIR}/$(basename "${KLAYOUT_DRC%.*}").lydrc"
            cp "$KLAYOUT_DRC" "$DECK_TO_RUN"
        fi
        if ! "$KLAYOUT_BIN" -zz \
            -rd "input=${GDS_INPUT}" \
            -rd "report=${KL_RPT}" \
            -r "$DECK_TO_RUN" >"$KL_LOG" 2>&1; then
            echo "ERROR: KLayout DRC failed (see $KL_LOG)" >&2
            EXIT_CODE=3
        else
            python3 - "$KL_RPT" "$KL_JSON" "$GDS_INPUT" "$CELL" "$KLAYOUT_DRC" "$FAIL_ON_DRC" <<'PY' || EXIT_CODE=$?
import json, os, sys, xml.etree.ElementTree as ET
rpt, out_json, gds, cell, deck, fail_on_drc = sys.argv[1:7]
with open(deck, "r", encoding="utf-8", errors="ignore") as fh:
    deck_txt = fh.read()
feol_on = "FEOL    = true" in deck_txt or "FEOL = true" in deck_txt
beol_on = "BEOL    = true" in deck_txt or "BEOL = true" in deck_txt
offgrid_on = "OFFGRID = true" in deck_txt or "OFFGRID = true" in deck_txt

total = 0
categories = []
if os.path.isfile(rpt):
    tree = ET.parse(rpt)
    root = tree.getroot()
    items = root.findall(".//item")
    total = len(items)
    counts = {}
    for item in items:
        cat = item.findtext("category") or "unknown"
        counts[cat] = counts.get(cat, 0) + 1
    categories = [{"rule": k, "count": v} for k, v in sorted(counts.items())]

payload = {
    "tool": "klayout_native",
    "input_file": gds,
    "cell_name": cell,
    "drc_deck": deck,
    "report_file": rpt,
    "feol_included": feol_on,
    "beol_included": beol_on,
    "offgrid_included": offgrid_on,
    "total_violations": total,
    "status": "PASS" if total == 0 else "FAIL",
    "rules": categories,
}
with open(out_json, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, indent=2)
print(f"KLAYOUT_DRC_TOTAL={total}")
print(f"KLAYOUT_DRC_JSON={out_json}")
if fail_on_drc == "1" and total > 0:
    sys.exit(2)
PY
        fi
    else
        # Honest fallback: Sky130_Workspace/bin/klayout is a Python API wrapper and cannot parse XML Ruby .drc decks.
        python3 - "$KL_JSON" "$GDS_INPUT" "$CELL" "$KLAYOUT_DRC" "$KLAYOUT_MODE" <<'PY'
import json, sys
out_json, gds, cell, deck, mode = sys.argv[1:6]
with open(out_json, "w", encoding="utf-8") as fh:
    json.dump({
        "tool": f"klayout_{mode}",
        "input_file": gds,
        "cell_name": cell,
        "drc_deck": deck,
        "status": "SKIPPED_PYTHON_WRAPPER_NO_RUBY_DRC",
        "total_violations": None,
        "note": "Install native KLayout binary (e.g. /Applications/klayout.app/Contents/MacOS/klayout) to execute sky130A_mr.drc.",
    }, fh, indent=2)
print(f"KLAYOUT_DRC_JSON={out_json}")
PY
    fi
fi

exit "$EXIT_CODE"
