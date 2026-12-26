"""Ensure repo root is on sys.path so bare `pytest verification/hil/tests` resolves `verification.hil`."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
