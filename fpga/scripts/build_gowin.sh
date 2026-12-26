#!/bin/sh
# Launch the reproducible Gowin flow with the library paths required by the
# macOS application bundle. Override GOWIN_APP for a non-default install.
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
DEFAULT_ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/../.." && pwd -P)
ROOT=${ROOT:-$DEFAULT_ROOT}
ROOT=$(CDPATH= cd -- "$ROOT" && pwd -P)
GOWIN_BUILD_ROOT=${GOWIN_BUILD_ROOT:-"$ROOT/output/gowin_$(date -u +%Y%m%dT%H%M%SZ)_$$"}
GOWIN_RUN_STAGE=${GOWIN_RUN_STAGE:-prepare}
GOWIN_APP=${GOWIN_APP:-/Applications/GowinIDE.app}
IDE="$GOWIN_APP/Contents/Resources/Gowin_EDA/IDE"
GOWIN_IDE_DIR="$IDE"
export ROOT GOWIN_BUILD_ROOT GOWIN_RUN_STAGE GOWIN_IDE_DIR

if [ ! -x "$IDE/bin/gw_sh" ]; then
    echo "ERROR: Gowin gw_sh not found at $IDE/bin/gw_sh" >&2
    exit 127
fi

export DYLD_FRAMEWORK_PATH="$IDE/lib${DYLD_FRAMEWORK_PATH:+:$DYLD_FRAMEWORK_PATH}"
export DYLD_LIBRARY_PATH="$IDE/lib${DYLD_LIBRARY_PATH:+:$DYLD_LIBRARY_PATH}"
export PATH="$IDE/bin:$PATH"

case "$GOWIN_RUN_STAGE" in
    prepare|syn|all) ;;
    *) echo "ERROR: GOWIN_RUN_STAGE must be prepare, syn, or all" >&2; exit 2 ;;
esac

exec "$IDE/bin/gw_sh" "$ROOT/fpga/scripts/build_gowin.tcl"
