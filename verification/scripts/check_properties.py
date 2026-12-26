"""Reject empty assertion sets (including properties present only in comments)."""
import re
import sys
from pathlib import Path


def counts(path):
    code = Path(path).read_text()
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", code, flags=re.S)
    return {kind: len(re.findall(r"\b" + kind + r"\s*(?:property\s*)?\(", code))
            for kind in ("assert", "assume", "cover")}


if __name__ == "__main__":
    result = counts(sys.argv[1])
    print(result)
    raise SystemExit(0 if result["assert"] > 0 else 1)
