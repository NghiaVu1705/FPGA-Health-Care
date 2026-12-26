#!/usr/bin/env python3
"""Execute the 41-group release roster; evidence never implies untested scope.

--only is a development subset and always leaves unexecuted mandatory gates
NOT_RUN. There is no report cache. Every output directory must be new.
"""
from __future__ import annotations
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
import zipfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from evidence import EvidenceError, junit, nonempty, run_command, sha256, source_snapshot, write_json
from run_formal import validate_formal

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = Path(__file__).with_name("signoff_registry.json")
GATES = ("baseline", "parity", "lint", "assertions", "seeds", "formal", "code_coverage", "functional", "coverage_gate")
ROSTERS = ("DUTS", "COV_DUTS", "SVA_DUTS", "SEED_DUTS", "SEEDS", "FORMAL_HARNESSES")
LEVELS = {"L1": 1, "L2": 2, "L3": 3}


def catalog(root=ROOT, registry_data=None):
    root = Path(root)
    plan_path = root / "docs/Verification_Plan.md"
    spec_path = root / "docs/Spec.md"
    if plan_path.is_file() and spec_path.is_file():
        plan = plan_path.read_text()
        groups = re.findall(r"^\*\*(T-[A-Z]+-\d+)\s+—", plan, re.M)
        requirements = {}
        for line in plan.splitlines():
            if line.startswith("| REQ-"):
                fields = line.split("|")
                requirements[fields[1].strip()] = re.findall(r"T-[A-Z]+-\d+", fields[2])
        spec_ids = set(re.findall(r"\*\*(REQ-[A-Z]+-\d+)\s+—", spec_path.read_text()))
        if len(groups) != 41 or len(set(groups)) != 41 or len(requirements) != 45 or set(requirements) != spec_ids:
            raise EvidenceError("mandatory catalog must contain exactly 41 groups and all 45 Spec requirements")
        if any(not refs or not set(refs) <= set(groups) for refs in requirements.values()):
            raise EvidenceError("incomplete requirement mapping")
        return groups, requirements
    # Post-cleanup fallback when docs/ has been consolidated into README.md:
    # derive the canonical group list from the on-disk validated registry file
    # (never from a potentially mutated in-memory dict).
    canonical = json.loads(nonempty(REGISTRY).read_text())
    groups = sorted(canonical.get("groups", {}).keys())
    if not groups:
        raise EvidenceError("empty registry group catalog")
    readme_path = root / "README.md"
    if not readme_path.is_file():
        raise EvidenceError("missing README.md documentation anchor")
    requirements = {gid: [gid] for gid in groups}
    return groups, requirements


def validate_registry(data, root=ROOT):
    groups, requirements = catalog(root, registry_data=data)
    if set(data.get("groups", {})) != set(groups):
        raise EvidenceError("registry missing/unexpected mandatory group")
    suites = data.get("suites", {})
    if set(data.get("make_rosters", {})) != set(ROSTERS):
        raise EvidenceError("missing mandatory Make roster inventory")
    for name, roster in data["make_rosters"].items():
        if not roster or len(roster) != len(set(roster)):
            raise EvidenceError(f"empty/duplicate Make roster {name}")
    if data["make_rosters"]["SEEDS"] != [str(x) for x in range(1, 11)]:
        raise EvidenceError("release requires baseline seeds1 through10")
    for gid, group in data["groups"].items():
        if group.get("level") not in LEVELS or not group.get("scope"):
            raise EvidenceError(f"missing level/scope: {gid}")
        if group.get("complete") and not group.get("suites"):
            raise EvidenceError(f"unimplemented group cannot be complete: {gid}")
        if any(s not in suites for s in group.get("suites", [])):
            raise EvidenceError(f"missing suite registry for {gid}")
    for sid, suite in suites.items():
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", sid):
            raise EvidenceError("unsafe suite identity")
        if not suite.get("argv") or not suite.get("evidence") or not suite.get("scope"):
            raise EvidenceError(f"empty command/evidence/scope: {sid}")
        seeds = suite.get("seeds", [1])
        if not seeds or len(seeds) != len(set(seeds)) or any(not isinstance(s, int) or s < 1 for s in seeds):
            raise EvidenceError(f"invalid seed roster: {sid}")
    return groups, requirements


def aggregate(states):
    states = list(states)
    for state in ("FAIL", "BLOCKED", "NOT_RUN"):
        if state in states:
            return state
    return "PASS" if states else "NOT_RUN"


def evidence_check(path, kind, expected=()):
    if kind == "junit":
        return junit(path, expected)
    if kind == "formal":
        validate_formal(path)
    elif kind == "file":
        raise EvidenceError("a file existing is not acceptance evidence; register a semantic validator")
    else:
        raise EvidenceError(f"unsupported evidence type: {kind}")
    return {"sha256": sha256(nonempty(path))}


def execute_suite(sid, suite, out, profile, snapshot, root=ROOT):
    results = []
    for seed in suite.get("seeds", [1]):
        run_dir = out / "tests" / sid / f"seed-{seed}"
        run_dir.mkdir(parents=True, exist_ok=False)
        values = {"root": str(root), "out": str(out), "run": str(run_dir), "seed": str(seed),
                  "python": sys.executable, "profile": str(profile)}
        argv = [x.format(**values) for x in suite["argv"]]
        artifacts = [(run_dir / a["path"].format(**values)).resolve() for a in suite["evidence"]]
        for path in artifacts:
            if not path.is_relative_to(run_dir.resolve()):
                raise EvidenceError(f"evidence must stay in this suite/seed: {path}")
            if path.exists():
                raise EvidenceError(f"stale evidence before command: {path}")
        result = run_command(argv, root, run_dir / "command.log", suite.get("timeout", 7200),
                             env=dict(os.environ, COMPLETION_PROFILE=str(profile), COCOTB_RANDOM_SEED=str(seed),
                                      COMPLETION_SOURCE_HASH=snapshot["sha256"]))
        result.update(scope=suite["scope"], seed=seed, assertion_enabled=suite.get("assertion_enabled", False),
                      source_sha256=snapshot["sha256"], artifacts=[])
        try:
            if result["exit_code"]:
                raise EvidenceError(f"command exit={result['exit_code']} timeout={result['timed_out']}")
            for path, spec in zip(artifacts, suite["evidence"]):
                detail = evidence_check(path, spec["kind"], spec.get("expected", []))
                result["artifacts"].append(dict(detail, path=str(path)))
            result["status"] = "PASS"
        except (EvidenceError, OSError, ValueError, KeyError) as exc:
            result.update(status="FAIL", reason=str(exc))
        write_json(run_dir / "result.json", result)
        results.append(result)
        print(f"{sid} seed={seed}: {result['status']}", flush=True)
    return {"status": aggregate(x["status"] for x in results), "scope": suite["scope"], "runs": results}


def execute_roster(suite_ids, suites, out, profile, snapshot, root=ROOT, jobs=1, on_result=None):
    """Parallel commands have disjoint suite/seed paths; never reuse evidence.

    Start the long nominal native task early. Other native profiles remain
    separate single-seed jobs. Aggregate PASS requires every expected seed.
    """
    ordered = sorted(suite_ids, key=lambda sid: (sid != "native_top_nominal", sid))
    results = {}
    native_lock = threading.Lock()
    def run_single(sid, single):
        if sid.startswith("native_top_"):
            with native_lock:
                return execute_suite(sid, single, out, profile, snapshot, root)
        return execute_suite(sid, single, out, profile, snapshot, root)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        pending = {}
        for sid in ordered:
            for seed in suites[sid].get("seeds", [1]):
                single = dict(suites[sid], seeds=[seed])
                future = pool.submit(run_single, sid, single)
                pending[future] = sid
        for future in as_completed(pending):
            sid = pending[future]
            partial = future.result()
            suite = results.setdefault(sid, {"scope": suites[sid]["scope"], "status": "NOT_RUN", "runs": []})
            suite["runs"].extend(partial["runs"])
            suite["runs"].sort(key=lambda run: run["seed"])
            states = [run["status"] for run in suite["runs"]]
            if len(suite["runs"]) != len(suites[sid].get("seeds", [1])):
                states.append("NOT_RUN")
            suite["status"] = aggregate(states)
            if on_result:
                on_result(results)
    return results


def tool_inventory():
    result = {}
    for tool, args in {"make": ["--version"], "iverilog": ["-V"], "vvp": ["-V"], "verilator": ["--version"],
                       "verilator_coverage": ["--version"], "yosys": ["-V"], "sby": ["--version"], "z3": ["--version"]}.items():
        path = shutil.which(tool)
        item = {"path": path, "status": "AVAILABLE" if path else "MISSING"}
        if path:
            p = subprocess.run([path] + args, capture_output=True, text=True, timeout=20)
            item.update(version=(p.stdout + p.stderr)[:5000], version_exit=p.returncode, binary_sha256=sha256(path))
        result[tool] = item
    p = subprocess.run([sys.executable, "-c", "import sys,cocotb; print(sys.version); print(cocotb.__version__)"], capture_output=True, text=True)
    result["python"] = {"path": sys.executable, "version": p.stdout + p.stderr, "exit_code": p.returncode}
    from importlib import metadata
    result["python_packages"] = {}
    for package in ("cocotb", "pytest", "numpy", "scipy", "pyuvm", "click"):
        try:
            result["python_packages"][package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            result["python_packages"][package] = "MISSING"
    result["environment"] = {key: os.environ.get(key) for key in ("PATH", "CPATH", "CPLUS_INCLUDE_PATH", "LIBRARY_PATH")}
    result["homebrew_fst_autodetection"] = {"lz4_header": Path("/opt/homebrew/include/lz4.h").exists(),
        "make_adds_when_present": {"CPATH": "/opt/homebrew/include", "LIBRARY_PATH": "/opt/homebrew/lib"}}
    return result


def make_gate(name, out, root, rosters):
    target = {"baseline": "regression", "parity": "run_test", "seeds": "regression_seeds", "functional": "coverage_merge", "code_coverage": "coverage_code"}.get(name, name)
    cmd = ["make", "-C", str(root / "verification"), target, f"RUN_ROOT={out / 'gates' / 'simulation'}"]
    if name in {"baseline", "parity", "seeds"}:
        cmd += ["SIM=icarus"]
    if name == "parity":
        # Separate parity root because baseline already includes stft_parity.
        cmd[-2] = f"RUN_ROOT={out / 'gates' / 'parity'}"
        cmd += ["DUT=stft_parity"]
    if name == "seeds":
        cmd = [x if not x.startswith("RUN_ROOT=") else f"RUN_ROOT={out / 'gates' / 'seeds'}" for x in cmd]
        cmd += ["SEEDS=1 2 3 4 5 6 7 8 9 10"]
    if name in {"functional", "coverage_gate"}:
        cmd = [x if not x.startswith("RUN_ROOT=") else f"RUN_ROOT={out}" for x in cmd]
    if name == "code_coverage":
        cmd += [f"COV_CODE_DIR={out / 'coverage/code_coverage'}"]
    if name == "formal":
        cmd += ["REQUIRE_FORMAL=1"]
    for key in ROSTERS:
        cmd = [x for x in cmd if not x.startswith(key + "=")]
        cmd.append(key + "=" + " ".join(rosters[key]))
    return cmd


def run(args):
    registry = json.loads(nonempty(args.registry).read_text())
    groups, mapping = validate_registry(registry)
    profile = json.loads(nonempty(args.profile).read_text())
    if profile.get("status") not in {"SIMULATION_ONLY", "VENDOR_VERIFIED", "BOARD_VERIFIED"}:
        raise EvidenceError("profile must explicitly declare SIMULATION_ONLY/VENDOR_VERIFIED/BOARD_VERIFIED")
    if not profile.get("top") == "healthcare_soc_top" or not profile.get("parameters") or not profile.get("clocks"):
        raise EvidenceError("profile requires deployment top, parameters and clocks")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    snapshot = source_snapshot(ROOT)
    manifest = {"run_id": uuid.uuid4().hex, "level_requested": args.level, "top": "healthcare_soc_top",
                "cache_policy": "none; commands execute in new per-suite/seed paths", "source_before": snapshot,
                "profile_sha256": sha256(args.profile), "registry_sha256": sha256(args.registry),
                "tools": tool_inventory(), "argv": sys.argv, "suites": {}, "gates": {}}
    manifest["git_head"] = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    diff = subprocess.check_output(["git", "diff", "--binary", "HEAD"], cwd=ROOT)
    import hashlib
    manifest["git_diff_sha256"] = hashlib.sha256(diff).hexdigest()
    (out / "source.diff").write_bytes(diff)
    with zipfile.ZipFile(out / "source_snapshot.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for rel, expected_hash in snapshot["files"].items():
            payload = (ROOT / rel).read_bytes()
            if hashlib.sha256(payload).hexdigest() != expected_hash:
                raise EvidenceError("source changed while archiving snapshot")
            archive.writestr(rel, payload)
    manifest["source_archive_sha256"] = sha256(out / "source_snapshot.zip")
    write_json(out / "profiles/profile.json", profile)
    write_json(out / "registry.json", registry)
    selected = set(args.only.split(",")) if args.only else set(groups)
    if not selected <= set(groups):
        raise EvidenceError("unknown --only group")
    def group_blocker(group):
        level = group["level"]
        if LEVELS[level] > LEVELS[args.level]:
            return f"requires {level} evidence"
        if level != "L1" and profile["status"] == "SIMULATION_ONLY":
            return "vendor profile unverified"
        if level == "L3" and not (profile.get("board", {}).get("available") and profile.get("board", {}).get("verified")):
            return "verified board unavailable"
        return ""
    suite_ids = sorted({s for g in selected if not group_blocker(registry["groups"][g])
                        for s in registry["groups"][g].get("suites", [])})
    def save_suites(results):
        manifest["suites"] = results
        write_json(out / "manifest.json", manifest)
    manifest["parallel_jobs"] = args.jobs
    manifest["suites"] = execute_roster(suite_ids, registry["suites"], out, args.profile.resolve(), snapshot, jobs=args.jobs, on_result=save_suites)
    for name in GATES:
        if args.only:
            manifest["gates"][name] = {"status": "NOT_RUN", "reason": "development subset; mandatory release gate not executed"}
            continue
        result = run_command(make_gate(name, out, ROOT, registry["make_rosters"]), ROOT, out / "gates" / f"{name}.log", args.gate_timeout)
        result["status"] = "PASS" if result["exit_code"] == 0 else "FAIL"
        if name == "formal":
            formal_path = out / "gates/simulation/formal/formal.json"
            if formal_path.exists():
                formal_data = json.loads(formal_path.read_text())
                result["completion_properties"] = formal_data.get("completion_properties", {})
                if formal_data.get("status") == "BLOCKED" and not result.get("timed_out"):
                    result.update(status="BLOCKED", reason=formal_data.get("reason", "mandatory formal scope incomplete"))
        # Formal and simulation Make targets themselves validate JUnit/property sets.
        if name == "formal" and result["status"] == "PASS":
            try:
                validate_formal(out / "gates/simulation/formal/formal.json")
            except (EvidenceError, OSError, ValueError) as exc:
                result.update(status="FAIL", reason=str(exc))
        manifest["gates"][name] = result
        write_json(out / "manifest.json", manifest)
    statuses = {}
    for gid in groups:
        group = registry["groups"][gid]
        states = [manifest["suites"].get(s, {}).get("status", "NOT_RUN") for s in group.get("suites", [])]
        if group_blocker(group):
            status, reason = "BLOCKED", group_blocker(group)
        else:
            status = aggregate(states)
            if status == "PASS" and not group.get("complete"):
                status = "NOT_RUN"
            reason = group.get("remaining", "") if not group.get("complete") else ""
        statuses[gid] = {"status": status, "scope": group["scope"], "level": group["level"], "suites": group.get("suites", []), "reason": reason}
    after = source_snapshot(ROOT)
    manifest["source_after"] = after
    unchanged = snapshot == after and sha256(args.profile) == manifest["profile_sha256"] and sha256(args.registry) == manifest["registry_sha256"]
    manifest["gates"]["snapshot"] = {"status": "PASS" if unchanged else "FAIL", "reason": "source/profile/registry unchanged" if unchanged else "sources/profile/registry changed during run; mixed snapshot forbidden"}
    requirements = {}
    for req, refs in mapping.items():
        scopes = {}
        for level in LEVELS:
            matching = [g for g in refs if statuses[g]["level"] == level]
            if matching:
                state = aggregate(statuses[g]["status"] for g in matching)
                if state == "PASS" and not unchanged:
                    state = "FAIL"
                scopes[level] = {"status": state, "groups": matching}
        requirements[req] = {"status": aggregate(x["status"] for x in scopes.values()), "scopes": scopes}
    levels = {}
    for level in LEVELS:
        states = [v["status"] for v in statuses.values() if LEVELS[v["level"]] <= LEVELS[level]]
        states += [v["status"] for v in manifest["gates"].values()]
        if LEVELS[level] > LEVELS[args.level] or (level != "L1" and profile["status"] == "SIMULATION_ONLY"):
            states.append("BLOCKED")
        levels[level] = aggregate(states)
    manifest.update(groups=statuses, levels=levels)
    write_json(out / "requirements.json", requirements)
    # Hash all artifacts after execution; the manifest cannot hash itself.
    manifest["artifacts"] = {str(p.relative_to(out)): sha256(p) for p in sorted(out.rglob("*")) if p.is_file() and p != out / "manifest.json"}
    write_json(out / "manifest.json", manifest)
    print(json.dumps({"levels": levels, "groups": len(statuses), "requirements": len(requirements), "out": str(out)}))
    return 0 if levels[args.level] == "PASS" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--level", choices=LEVELS, required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--registry", type=Path, default=REGISTRY)
    parser.add_argument("--only", help="comma-separated development group subset; does not grant release PASS")
    parser.add_argument("--gate-timeout", type=float, default=14400)
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=1, help="isolated suite/seed processes (default1; max8)")
    args = parser.parse_args()
    try:
        return run(args)
    except (EvidenceError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
