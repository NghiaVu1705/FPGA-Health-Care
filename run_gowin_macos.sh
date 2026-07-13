#!/bin/sh
# Launch the reproducible Gowin flow with the library paths required by the
# macOS application bundle. Override GOWIN_APP for a non-default install.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
GOWIN_APP=${GOWIN_APP:-/Applications/GowinIDE.app}
IDE="$GOWIN_APP/Contents/Resources/Gowin_EDA/IDE"

if [ ! -x "$IDE/bin/gw_sh" ]; then
    echo "ERROR: Gowin gw_sh not found at $IDE/bin/gw_sh" >&2
    exit 127
fi

export DYLD_FRAMEWORK_PATH="$IDE/lib${DYLD_FRAMEWORK_PATH:+:$DYLD_FRAMEWORK_PATH}"
export DYLD_LIBRARY_PATH="$IDE/lib${DYLD_LIBRARY_PATH:+:$DYLD_LIBRARY_PATH}"
export PATH="$IDE/bin:$PATH"

exec "$IDE/bin/gw_sh" "$ROOT/run_gowin.tcl"
