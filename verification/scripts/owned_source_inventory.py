"""Conservative transitive deployment-top source inventory, including branches.

Unencrypted reachable wrappers remain owned; encrypted modules are explicit
vendor boundaries. This syntax guard is not vendor elaboration evidence.
"""
import argparse
import re
from pathlib import Path
from evidence import EvidenceError, sha256, write_json


VENDOR_IP_PATHS = frozenset({
    "rtl/ip/ae350/riscv_ae350_top.v",
    "rtl/ip/ae350/riscv_ae350_soc.v",
    "rtl/ip/ae350/gw_itcm.v",
    "rtl/ip/ae350/gw_dtcm.v",
})


def inventory(root, top="healthcare_soc_top"):
    root = Path(root).resolve()
    modules = {}
    paths = sorted((root / "rtl").rglob("*.v")) + sorted((root / "rtl").rglob("*.sv"))
    for path in paths:
        rel_path = str(path.relative_to(root))
        raw = path.read_text(errors="replace")
        code = re.sub(r"/\*.*?\*/|//[^\n]*", lambda m: "\n" * m[0].count("\n"), raw, flags=re.S)
        encrypted = "pragma protect" in raw or "`protect" in raw
        vendor_ip = encrypted or rel_path in VENDOR_IP_PATHS or rel_path.startswith("rtl/ip/")
        for match in re.finditer(r"\bmodule\s+(\w+)\b(.*?)(?:\bendmodule\b|\Z)", code, re.S):
            name, body = match.groups()
            if name in modules:
                raise EvidenceError(f"source shadowing: {name}: {path} and {modules[name]['path']}")
            modules[name] = {"path": rel_path, "body": body, "encrypted": encrypted,
                             "vendor_ip": vendor_ip,
                             "start_line": code[:match.start()].count("\n") + 1,
                             "end_line": code[:match.end()].count("\n") + 1}
    if top not in modules:
        raise EvidenceError(f"missing deployment top {top}")
    visited, pending, edges, files, boundaries = set(), [top], {}, {}, []
    while pending:
        name = pending.pop()
        if name in visited:
            continue
        visited.add(name)
        entry = modules[name]
        if entry["vendor_ip"]:
            reason = "encrypted vendor IP" if entry["encrypted"] else "vendor IP (Gowin stock wrapper)"
            boundaries.append({"module": name, "path": entry["path"], "reason": reason})
            continue
        item = files.setdefault(entry["path"], {"path": entry["path"], "modules": [], "module_ranges": [], "sha256": sha256(root / entry["path"])})
        item["modules"].append(name)
        item["module_ranges"].append({"name": name, "start_line": entry["start_line"], "end_line": entry["end_line"]})
        children = [candidate for candidate in modules if re.search(
            r"\b" + re.escape(candidate) + r"\s*(?:#\s*\(.*?\)\s*)?\w+\s*\(", entry["body"], re.S)]
        edges[name] = sorted(children)
        pending.extend(children)
    return {"schema_version": 1, "top": top,
            "scope": "owned synthesizable sources reachable from top; conservative union of conditional branches",
            "method": "named-module syntax graph; retain unencrypted wrappers; every listed source requires coverage",
            "owned_sources": sorted(files.values(), key=lambda x: x["path"]),
            "module_graph": edges, "vendor_boundaries": boundaries,
            "inventory_sources_sha256": {str(p.relative_to(root)): sha256(p) for p in paths}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data = inventory(args.root)
    write_json(args.out, data)
    print(f"{len(data['owned_sources'])} owned sources; {len(data['module_graph'])} reachable modules: {args.out}")
