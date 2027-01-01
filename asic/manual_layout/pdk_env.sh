#!/usr/bin/env bash
# pdk_env.sh — Auto-detect SKY130A manual-layout verification toolchain & PDK assets.
# Policy: 100% HUMAN MANUAL LAYOUT VERIFICATION ONLY (DRC / LVS / ERC / PEX).
#         NO auto-floorplan, placement, CTS, routing, or auto-GDS generation.
#
# Usage:
#   source asic/manual_layout/pdk_env.sh
#   bash asic/manual_layout/pdk_env.sh --check
#   bash asic/manual_layout/pdk_env.sh --print-json

LAYOUT_FLOW_POLICY="HUMAN_MANUAL_ONLY_NO_AUTO_LAYOUT"
export LAYOUT_FLOW_POLICY

# --- Tool discovery (env overrides respected) ---
_detect_bin() {
    local current="$1"
    shift
    if [ -n "$current" ] && [ -x "$current" ]; then
        printf '%s' "$current"
        return 0
    fi
    local candidate
    for candidate in "$@"; do
        if [ -x "$candidate" ]; then
            printf '%s' "$candidate"
            return 0
        fi
    done
    local name
    for candidate in "$@"; do
        name="$(basename "$candidate")"
        if command -v "$name" >/dev/null 2>&1; then
            command -v "$name"
            return 0
        fi
    done
    return 1
}

OPENROAD_ROOT="${OPENROAD_ROOT:-${HOME}/Documents/OpenROAD}"

MAGIC_BIN="$(_detect_bin "${MAGIC_BIN:-}" \
    "${OPENROAD_ROOT}/tools/install/magic/bin/magic" \
    "${HOME}/.local/bin/magic" \
    "/opt/homebrew/bin/magic" \
    "/usr/local/bin/magic" || true)"

NETGEN_BIN="$(_detect_bin "${NETGEN_BIN:-}" \
    "${HOME}/.local/bin/netgen" \
    "${OPENROAD_ROOT}/tools/install/netgen/bin/netgen" \
    "/opt/homebrew/bin/netgen" \
    "/usr/local/bin/netgen" || true)"

# Prefer native KLayout app binary (full Ruby DRC DSL engine) over Python API wrapper.
KLAYOUT_MODE="missing"
if [ -n "${KLAYOUT_BIN:-}" ] && [ -x "${KLAYOUT_BIN}" ]; then
    KLAYOUT_BIN="${KLAYOUT_BIN}"
    if head -n 5 "$KLAYOUT_BIN" 2>/dev/null | grep -q "klayout.db Python API"; then
        KLAYOUT_MODE="python_wrapper"
    else
        KLAYOUT_MODE="native"
    fi
elif [ -x "/Applications/klayout.app/Contents/MacOS/klayout" ]; then
    KLAYOUT_BIN="/Applications/klayout.app/Contents/MacOS/klayout"
    KLAYOUT_MODE="native"
elif [ -x "${OPENROAD_ROOT}/Sky130_Workspace/bin/klayout" ]; then
    KLAYOUT_BIN="${OPENROAD_ROOT}/Sky130_Workspace/bin/klayout"
    KLAYOUT_MODE="python_wrapper"
elif [ -x "${HOME}/.local/bin/klayout" ]; then
    KLAYOUT_BIN="${HOME}/.local/bin/klayout"
    if head -n 5 "$KLAYOUT_BIN" 2>/dev/null | grep -q "klayout.db Python API"; then
        KLAYOUT_MODE="python_wrapper"
    else
        KLAYOUT_MODE="native"
    fi
elif command -v klayout >/dev/null 2>&1; then
    KLAYOUT_BIN="$(command -v klayout)"
    if head -n 5 "$KLAYOUT_BIN" 2>/dev/null | grep -q "klayout.db Python API"; then
        KLAYOUT_MODE="python_wrapper"
    else
        KLAYOUT_MODE="native"
    fi
else
    KLAYOUT_BIN=""
fi

# --- PDK discovery: compiled Volare sky130A + open_pdks source tree ---
if [ -z "${PDK_ROOT:-}" ]; then
    if [ -d "${HOME}/.volare/sky130A" ]; then
        PDK_ROOT="${HOME}/.volare"
    elif [ -d "${OPENROAD_ROOT}/open_pdks/sky130A" ]; then
        PDK_ROOT="${OPENROAD_ROOT}/open_pdks"
    elif [ -d "${OPENROAD_ROOT}/open_pdks/sky130" ]; then
        PDK_ROOT="${OPENROAD_ROOT}/open_pdks"
    else
        PDK_ROOT=""
    fi
fi

PDK="${PDK:-sky130A}"
PDK_TECH_ROOT=""
if [ -n "$PDK_ROOT" ] && [ -d "${PDK_ROOT}/${PDK}/libs.tech" ]; then
    PDK_TECH_ROOT="${PDK_ROOT}/${PDK}/libs.tech"
fi

OPEN_PDKS_SKY130_SRC="${OPEN_PDKS_SKY130_SRC:-${OPENROAD_ROOT}/open_pdks/sky130}"
if [ ! -d "$OPEN_PDKS_SKY130_SRC" ]; then
    OPEN_PDKS_SKY130_SRC=""
fi

_first_file() {
    local f
    for f in "$@"; do
        if [ -n "$f" ] && [ -f "$f" ]; then
            printf '%s' "$f"
            return 0
        fi
    done
    return 1
}

MAGIC_TECH="$(_first_file \
    "${MAGIC_TECH:-}" \
    "${PDK_TECH_ROOT:+${PDK_TECH_ROOT}/magic/${PDK}.tech}" \
    "${OPEN_PDKS_SKY130_SRC:+${OPEN_PDKS_SKY130_SRC}/magic/sky130.tech}" || true)"

MAGIC_RC="$(_first_file \
    "${MAGIC_RC:-}" \
    "${PDK_TECH_ROOT:+${PDK_TECH_ROOT}/magic/${PDK}.magicrc}" \
    "${OPEN_PDKS_SKY130_SRC:+${OPEN_PDKS_SKY130_SRC}/magic/sky130.magicrc}" || true)"

NETGEN_SETUP="$(_first_file \
    "${NETGEN_SETUP:-}" \
    "${PDK_TECH_ROOT:+${PDK_TECH_ROOT}/netgen/${PDK}_setup.tcl}" \
    "${OPEN_PDKS_SKY130_SRC:+${OPEN_PDKS_SKY130_SRC}/netgen/sky130_setup.tcl}" || true)"

KLAYOUT_DRC="$(_first_file \
    "${KLAYOUT_DRC:-}" \
    "${PDK_TECH_ROOT:+${PDK_TECH_ROOT}/klayout/drc/${PDK}_mr.drc}" \
    "${OPEN_PDKS_SKY130_SRC:+${OPEN_PDKS_SKY130_SRC}/klayout/sky130.lydrc}" || true)"

KLAYOUT_LYT="$(_first_file \
    "${KLAYOUT_LYT:-}" \
    "${PDK_TECH_ROOT:+${PDK_TECH_ROOT}/klayout/tech/${PDK}.lyt}" \
    "${OPEN_PDKS_SKY130_SRC:+${OPEN_PDKS_SKY130_SRC}/klayout/sky130.lyt}" || true)"

KLAYOUT_LYP="$(_first_file \
    "${KLAYOUT_LYP:-}" \
    "${PDK_TECH_ROOT:+${PDK_TECH_ROOT}/klayout/tech/${PDK}.lyp}" \
    "${OPEN_PDKS_SKY130_SRC:+${OPEN_PDKS_SKY130_SRC}/klayout/sky130.lyp}" || true)"

SKY130_STDCELL_DIR=""
if [ -n "$PDK_ROOT" ] && [ -d "${PDK_ROOT}/${PDK}/libs.ref/sky130_fd_sc_hd" ]; then
    SKY130_STDCELL_DIR="${PDK_ROOT}/${PDK}/libs.ref/sky130_fd_sc_hd"
fi

# Note: open_pdks/sky130 is the uncompiled template/source tree (uses #ifdef macros),
# while Volare sky130A is the compiled PDK consumed by Magic, Netgen, and KLayout.
PDK_VARIANT_SOURCE="unknown"
if [ -n "$PDK_TECH_ROOT" ]; then
    PDK_VARIANT_SOURCE="volare_compiled_sky130A"
elif [ -n "$OPEN_PDKS_SKY130_SRC" ]; then
    PDK_VARIANT_SOURCE="open_pdks_source_only"
fi

export OPENROAD_ROOT MAGIC_BIN NETGEN_BIN KLAYOUT_BIN KLAYOUT_MODE
export PDK_ROOT PDK PDK_TECH_ROOT OPEN_PDKS_SKY130_SRC PDK_VARIANT_SOURCE
export MAGIC_TECH MAGIC_RC NETGEN_SETUP KLAYOUT_DRC KLAYOUT_LYT KLAYOUT_LYP
export SKY130_STDCELL_DIR

_pdk_env_main() {
    local mode="${1:---check}"
    if [ "$mode" = "--print-json" ]; then
        python3 - <<'PY'
import json, os
keys = [
    "LAYOUT_FLOW_POLICY",
    "MAGIC_BIN",
    "NETGEN_BIN",
    "KLAYOUT_BIN",
    "KLAYOUT_MODE",
    "PDK_ROOT",
    "PDK",
    "PDK_TECH_ROOT",
    "OPEN_PDKS_SKY130_SRC",
    "PDK_VARIANT_SOURCE",
    "MAGIC_TECH",
    "MAGIC_RC",
    "NETGEN_SETUP",
    "KLAYOUT_DRC",
    "KLAYOUT_LYT",
    "KLAYOUT_LYP",
    "SKY130_STDCELL_DIR",
]
print(json.dumps({k: os.environ.get(k, "") for k in keys}, indent=2))
PY
        return 0
    fi

    echo "LAYOUT_FLOW_POLICY=${LAYOUT_FLOW_POLICY}"
    echo "PDK_VARIANT_SOURCE=${PDK_VARIANT_SOURCE}"
    echo "PDK_ROOT=${PDK_ROOT}"
    echo "PDK_TECH_ROOT=${PDK_TECH_ROOT}"
    echo "OPEN_PDKS_SKY130_SRC=${OPEN_PDKS_SKY130_SRC}"
    echo "MAGIC_BIN=${MAGIC_BIN}"
    echo "MAGIC_TECH=${MAGIC_TECH}"
    echo "MAGIC_RC=${MAGIC_RC}"
    echo "NETGEN_BIN=${NETGEN_BIN}"
    echo "NETGEN_SETUP=${NETGEN_SETUP}"
    echo "KLAYOUT_BIN=${KLAYOUT_BIN} (mode=${KLAYOUT_MODE})"
    echo "KLAYOUT_DRC=${KLAYOUT_DRC}"
    echo "KLAYOUT_LYT=${KLAYOUT_LYT}"
    echo "KLAYOUT_LYP=${KLAYOUT_LYP}"
    echo "SKY130_STDCELL_DIR=${SKY130_STDCELL_DIR}"

    local missing=0
    local var
    for var in MAGIC_BIN NETGEN_BIN KLAYOUT_BIN MAGIC_TECH MAGIC_RC NETGEN_SETUP KLAYOUT_DRC; do
        if [ -z "${!var:-}" ]; then
            echo "ERROR: missing required tool/file: ${var}" >&2
            missing=1
        fi
    done
    return "$missing"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    _pdk_env_main "${1:---check}"
fi
