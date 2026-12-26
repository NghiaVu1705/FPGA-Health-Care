#!/usr/bin/env bash
# Fresh release evidence only; caller supplies --level, --profile and --out.
# The previous destructive cleanup/report parser has intentionally been removed.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "${PYTHON:-python3}" "$SCRIPT_DIR/run_signoff.py" "$@"
