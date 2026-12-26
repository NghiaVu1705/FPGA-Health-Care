"""Shared fail-closed evidence primitives. No cached report is trusted implicitly."""
from __future__ import annotations

import hashlib
import ast
import json
import os
import signal
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path


class EvidenceError(ValueError):
    pass


def cocotb_test_names(path):
    """Expected direct cocotb / pyuvm testcase roster from the frozen test source AST."""
    names = []
    for node in ast.parse(Path(path).read_text()).body:
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            for decorator in node.decorator_list:
                target = decorator.func if isinstance(decorator, ast.Call) else decorator
                if isinstance(target, ast.Attribute) and target.attr == "test" and isinstance(target.value, ast.Name) and target.value.id == "cocotb":
                    names.append(node.name)
        elif isinstance(node, ast.ClassDef):
            for decorator in node.decorator_list:
                target = decorator.func if isinstance(decorator, ast.Call) else decorator
                if isinstance(target, ast.Attribute) and target.attr == "test" and isinstance(target.value, ast.Name) and target.value.id == "pyuvm":
                    names.append(node.name)
    return names


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def nonempty(path):
    path = Path(path)
    if not path.is_file() or not path.stat().st_size:
        raise EvidenceError(f"missing/empty artifact: {path}")
    return path


def junit(path, expected=()):
    path = nonempty(path)
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise EvidenceError(f"malformed JUnit: {path}: {exc}") from exc
    cases = list(root.iter("testcase"))
    if not cases:
        raise EvidenceError(f"empty JUnit suite: {path}")
    bad = list(root.iter("failure")) + list(root.iter("error")) + list(root.iter("skipped"))
    for suite in list(root.iter("testsuite")) + list(root.iter("testsuites")):
        for field in ("failures", "errors", "skipped", "disabled"):
            try:
                if int(suite.get(field, "0")):
                    raise EvidenceError(f"JUnit {field}: {path}")
            except ValueError as exc:
                raise EvidenceError(f"invalid JUnit count {field}: {path}") from exc
    if bad:
        raise EvidenceError(f"JUnit failure/error/skip: {path}")
    names = [f"{c.get('classname', '')}::{c.get('name', '')}" for c in cases]
    if any(not c.get("name") for c in cases) or len(set(names)) != len(names):
        raise EvidenceError(f"missing/duplicate testcase identity: {path}")
    for item in expected:
        if not any(n == item or n.endswith("::" + item) for n in names):
            raise EvidenceError(f"missing mandatory testcase {item}: {path}")
    return {"testcases": len(cases), "names": names, "sha256": sha256(path)}


def run_command(argv, cwd, log, timeout=600, env=None):
    """Real subprocess, process-group timeout, preserved transcript and exit status."""
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.exists():
        raise EvidenceError(f"refusing to replace existing log: {log}")
    result = {"argv": list(argv), "cwd": str(cwd), "started_ns": time.time_ns(),
              "timeout_seconds": timeout, "timed_out": False}
    with log.open("x") as handle:
        handle.write("COMMAND " + json.dumps(list(argv)) + "\n")
        handle.flush()
        try:
            proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=handle,
                                    stderr=subprocess.STDOUT, start_new_session=True)
            try:
                result["exit_code"] = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                result.update(exit_code=124, timed_out=True)
                handle.write("\nFAIL: subprocess timeout\n")
        except OSError as exc:
            result.update(exit_code=127, error=str(exc))
            handle.write(f"FAIL: missing/unexecutable tool: {exc}\n")
    result.update(finished_ns=time.time_ns(), log=str(log), log_sha256=sha256(log))
    return result


def source_snapshot(root):
    root = Path(root)
    suffixes = {".v", ".sv", ".vh", ".svh", ".hex", ".mem", ".mi", ".ipc", ".npy", ".npz", ".csv", ".py", ".mk", ".sby", ".cpp", ".cc", ".c", ".h", ".hpp", ".ino", ".bin",
                ".json", ".tcl", ".sh", ".sdc", ".cst", ".gprj", ".txt", ".md"}
    files = set()
    for folder in ("rtl", "fpga", "firmware", "ml", "verification"):
        target = root / folder
        if not target.exists():
            continue
        for p in target.rglob("*"):
            rel = p.relative_to(root)
            if any(x in {"reports", "build", "logs", "waves", ".venv", "__pycache__", ".git", "scratch", "review_evidence", "archive"} for x in rel.parts):
                continue
            if p.is_file() and (p.suffix in suffixes or p.name == "Makefile"):
                files.add(p)
    for p in root.glob("*"):
        if p.is_file() and (p.suffix in {".tcl", ".sh"} or p.name == "README.md"):
            files.add(p)
    hashes = {str(p.relative_to(root)): sha256(p) for p in sorted(files)}
    if not hashes:
        raise EvidenceError("empty source snapshot")
    digest = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    return {"sha256": digest, "files": hashes}
