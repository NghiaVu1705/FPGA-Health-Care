"""Make run_test implementation: preserve old evidence and inspect real JUnit."""
import argparse
import os
import shutil
import re
from pathlib import Path
from evidence import EvidenceError, junit, nonempty, run_command, sha256, write_json, cocotb_test_names
from check_properties import counts


def main():
    parser = argparse.ArgumentParser()
    for name in ("cwd", "log", "junit", "functional"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--coverage", type=Path)
    parser.add_argument("--sources", nargs="*", type=Path, default=[])
    parser.add_argument("--filelist", type=Path)
    parser.add_argument("--module", default="")
    parser.add_argument("--assertions", type=Path)
    parser.add_argument("--build", type=Path)
    parser.add_argument("--timeout", type=float, default=7200)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    paths = [args.log, args.junit, args.functional] + ([args.coverage] if args.coverage else [])
    for p in paths:
        if p.exists():
            raise EvidenceError(f"existing evidence; use a fresh RUN_ROOT: {p}")
        p.parent.mkdir(parents=True, exist_ok=True)
    args.cwd.mkdir(parents=True, exist_ok=True)
    root = Path(__file__).resolve().parents[1]
    input_paths = list(args.sources) + ([args.filelist] if args.filelist else [])
    expected_tests = []
    for module in args.module.split(","):
        module_path = root / (module.replace(".", "/") + ".py")
        if module and module_path.exists():
            input_paths.append(module_path)
            expected_tests.extend(cocotb_test_names(module_path))
    input_hashes = {str(p.resolve()): sha256(nonempty(p)) for p in input_paths}
    roms = {}
    # Simulation models resolve ../rtl/roms/... and owned RTL resolves ../roms/...
    # from the simulator cwd (<run>/work). Copy canonical ROMs into both sibling
    # paths inside this run directory; never point at mutable workspace ROMs.
    for pattern in ("*.hex", "*.mem"):
        for source in (root.parent / "rtl").rglob(pattern):
            rel_rtl = source.relative_to(root.parent / "rtl")
            target = args.cwd.parent / "rtl" / rel_rtl
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            if rel_rtl.parts and rel_rtl.parts[0] == "roms":
                sib_target = args.cwd.parent / rel_rtl
                sib_target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, sib_target)
            roms[str(source)] = sha256(source)
    result = run_command(args.command[1:] if args.command[0] == "--" else args.command,
                         root, args.log, args.timeout)
    result.update(seed=os.environ.get("COCOTB_RANDOM_SEED"), roms=roms, source_inputs=input_hashes,
                  expected_testcases=expected_tests)
    try:
        if result["exit_code"]:
            result["failure_kind"] = "testcase" if args.junit.exists() else "build_or_tool"
            raise EvidenceError(f"simulator/build exited {result['exit_code']}")
        result["junit"] = junit(args.junit, expected_tests)
        if args.assertions:
            emitted = 0
            for cpp in args.build.glob("*.cpp"):
                emitted += sum("Assertion failed" in line and args.assertions.name in line for line in cpp.read_text(errors="replace").splitlines())
            result["assertions"] = {"file": str(args.assertions), "source_sha256": sha256(args.assertions),
                                    "declared": counts(args.assertions), "emitted_checks": emitted,
                                    "scope": "Verilator --assert compiled runtime checks; covers tracked separately"}
            if emitted == 0:
                raise EvidenceError("no emitted runtime assertion checks for requested SVA file")
        if any(not Path(p).exists() or sha256(p) != digest for p, digest in input_hashes.items()):
            raise EvidenceError("source/filelist/test changed during simulation")
        if args.coverage:
            nonempty(args.coverage)
            result["coverage_sha256"] = sha256(args.coverage)
        result["status"] = "PASS"
    except (EvidenceError, OSError) as exc:
        result.update(status="FAIL", reason=str(exc))
    write_json(args.log.with_suffix(".json"), result)
    print(f"{result['status']}: {args.log}")
    if result.get("reason"):
        print(result["reason"])
        print(args.log.read_text()[-5000:])
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (EvidenceError, OSError) as exc:
        print(f"FAIL: {exc}")
        raise SystemExit(1)
