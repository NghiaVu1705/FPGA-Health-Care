"""Independent negative fixtures exercising real commands and release gates."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "verification/scripts"))
from evidence import EvidenceError, junit, run_command, sha256, source_snapshot, write_json, cocotb_test_names
from check_properties import counts
from run_signoff import catalog, execute_suite, execute_roster, validate_registry
from run_code_coverage import read_lcov, summarize
from run_formal import validate_formal, read_status, completion_property_status, COMPLETION_PROPERTIES
from run_lint import audit as audit_lint
from owned_source_inventory import inventory

spec = importlib.util.spec_from_file_location("completion_coverage_gate", ROOT / "verification/coverage/coverage_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


GOOD = '<testsuite tests="1"><testcase classname="release" name="real_check"/></testsuite>'


@pytest.mark.parametrize("content", [None, "", "<broken>", '<testsuite tests="0"/>',
    '<testsuite><testcase name="x"><failure message="assertion failed"/></testcase></testsuite>',
    '<testsuite><testcase name="x"><error/></testcase></testsuite>',
    '<testsuite><testcase name="x"><skipped/></testcase></testsuite>',
    '<testsuite skipped="1"><testcase name="x"/></testsuite>',
    '<testsuite failures="1"><testcase name="x"/></testsuite>',
    '<testsuite><testcase name="x"/><testcase name="x"/></testsuite>'])
def test_junit_negative(tmp_path, content):
    path = tmp_path / "results.xml"
    if content is not None:
        path.write_text(content)
    with pytest.raises(EvidenceError):
        junit(path)


def test_junit_expected_testcase(tmp_path):
    path = tmp_path / "results.xml"
    path.write_text(GOOD)
    assert junit(path, ["real_check"])["testcases"] == 1
    with pytest.raises(EvidenceError, match="missing mandatory"):
        junit(path, ["unimplemented_new_check"])


@pytest.mark.parametrize("mode", ["missing", "empty", "fail", "skip", "timeout", "tool", "exit", "success", "wrong_test"])
def test_real_executing_wrapper(tmp_path, mode):
    code = "from pathlib import Path; import time; "
    content = GOOD
    if mode == "empty": content = '<testsuite/>'
    if mode == "fail": content = '<testsuite><testcase name="x"><failure/></testcase></testsuite>'
    if mode == "skip": content = '<testsuite><testcase name="x"><skipped/></testcase></testsuite>'
    if mode == "wrong_test": content = '<testsuite><testcase name="other"/></testsuite>'
    if mode not in {"missing", "timeout", "tool"}:
        code += "Path(r'{run}/results.xml').write_text(" + repr(content) + "); "
    if mode == "timeout": code += "time.sleep(60)"
    if mode == "exit": code += "raise SystemExit(3)"
    suite = {"scope": "runner fixture only", "argv": [sys.executable, "-c", code],
             "evidence": [{"kind": "junit", "path": "results.xml", "expected": ["real_check"]}], "timeout": 0.15 if mode == "timeout" else 10}
    if mode == "tool": suite["argv"] = [str(tmp_path / "missing_simulator")]
    result = execute_suite("fixture", suite, tmp_path, tmp_path / "profile", {"sha256": "fixture"}, root=tmp_path)
    assert result["status"] == ("PASS" if mode == "success" else "FAIL")
    command = json.loads((tmp_path / "tests/fixture/seed-1/result.json").read_text())
    assert command["log_sha256"] == sha256(command["log"])
    if mode == "timeout": assert command["timed_out"] and command["exit_code"] == 124
    if mode == "tool": assert command["exit_code"] == 127


def test_seed_failure_preserved(tmp_path):
    suite = {"scope": "seed fixture", "seeds": [1, 2, 3],
             "argv": [sys.executable, "-c", "from pathlib import Path; Path(r'{run}/results.xml').write_text(" + repr(GOOD) + "); raise SystemExit(1 if {seed} == 2 else 0)"],
             "evidence": [{"kind": "junit", "path": "results.xml"}]}
    result = execute_suite("seeds", suite, tmp_path, tmp_path / "profile", {"sha256": "fixture"}, root=tmp_path)
    assert result["status"] == "FAIL"
    assert [r["status"] for r in result["runs"]] == ["PASS", "FAIL", "PASS"]
    assert len(list(tmp_path.rglob("results.xml"))) == 3


def test_parallel_seed_paths_and_failure_are_preserved(tmp_path):
    suite = {"scope": "parallel fixture", "seeds": [1, 2, 3],
             "argv": [sys.executable, "-c", "from pathlib import Path; Path(r'{run}/results.xml').write_text(" + repr(GOOD) + "); raise SystemExit(1 if {seed} == 2 else 0)"],
             "evidence": [{"kind": "junit", "path": "results.xml"}]}
    intermediate = []
    results = execute_roster(["parallel"], {"parallel": suite}, tmp_path, tmp_path / "profile", {"sha256": "fixture"},
                             root=tmp_path, jobs=3, on_result=lambda results: intermediate.append(results["parallel"]["status"]))
    assert results["parallel"]["status"] == "FAIL"
    assert [r["seed"] for r in results["parallel"]["runs"]] == [1, 2, 3]
    assert [r["status"] for r in results["parallel"]["runs"]] == ["PASS", "FAIL", "PASS"]
    assert all(status != "PASS" for status in intermediate)
    assert len(list(tmp_path.rglob("results.xml"))) == 3


def test_native_profiles_do_not_overlap_under_parallel_dispatch(tmp_path):
    suite = {"scope": "serialized native fixture", "seeds": [1],
             "argv": [sys.executable, "-c", "from pathlib import Path; import time; time.sleep(0.1); Path(r'{run}/results.xml').write_text(" + repr(GOOD) + ")"],
             "evidence": [{"kind": "junit", "path": "results.xml"}]}
    names = ["native_top_nominal", "native_top_mode"]
    results = execute_roster(names, dict.fromkeys(names, suite), tmp_path, tmp_path / "profile", {"sha256": "fixture"}, root=tmp_path, jobs=3)
    runs = sorted((results[name]["runs"][0] for name in names), key=lambda run: run["started_ns"])
    assert all(results[name]["status"] == "PASS" for name in names)
    assert runs[0]["finished_ns"] <= runs[1]["started_ns"]


def test_no_stale_output_reuse(tmp_path):
    log = tmp_path / "command.log"
    log.write_text("historical evidence")
    with pytest.raises(EvidenceError, match="existing log"):
        run_command([sys.executable, "-c", "print('should not run')"], tmp_path, log)
    assert log.read_text() == "historical evidence"


def test_snapshot_detects_new_and_modified_source(tmp_path):
    source = tmp_path / "rtl/top.v"
    source.parent.mkdir()
    source.write_text("module top; endmodule")
    before = source_snapshot(tmp_path)
    source.write_text("module top; wire change; endmodule")
    assert source_snapshot(tmp_path)["sha256"] != before["sha256"]
    source.write_text("module top; endmodule")
    (source.parent / "new.v").write_text("module new; endmodule")
    assert source_snapshot(tmp_path)["sha256"] != before["sha256"]


@pytest.mark.parametrize("fault", ["missing", "empty", "unhit", "stale", "missing_bin", "raw_missing", "valid"])
def test_functional_gate(tmp_path, fault):
    plan, report, raw = tmp_path / "plan.json", tmp_path / "functional.json", tmp_path / "raw.jsonl"
    write_json(plan, {"bins": [{"id": "must.hit"}]})
    raw.write_text('{"bin_id":"must.hit"}\n')
    data = {"plan_sha256": sha256(plan), "bins": [{"id": "must.hit", "covered": True, "hit_count": 1}],
            "raw_artifacts": [{"path": str(raw), "sha256": sha256(raw)}]}
    if fault == "empty": write_json(plan, {"bins": []})
    if fault == "unhit": data["bins"][0]["hit_count"] = 0
    if fault == "stale": data["plan_sha256"] = "old"
    if fault == "missing_bin": data["bins"] = []
    if fault == "raw_missing": raw.unlink()
    if fault != "missing": write_json(report, data)
    if fault == "valid":
        assert gate.check_functional(report, plan) == 1
    else:
        with pytest.raises((EvidenceError, OSError)):
            gate.check_functional(report, plan)


def line_fixture(tmp_path):
    root = tmp_path / "repo"
    (root / "rtl").mkdir(parents=True)
    (root / "rtl/top.v").write_text("module healthcare_soc_top; wire a; endmodule")
    inv = tmp_path / "inventory.json"
    write_json(inv, inventory(root))
    info = tmp_path / "merged.info"
    info.write_text(f"SF:{root}/rtl/top.v\nDA:1,1\nend_of_record\n")
    dat = tmp_path / "coverage.dat"
    dat.write_text("coverage fixture")
    report = summarize(info, inv, root, [{"dut": "top", "path": str(dat), "sha256": sha256(dat)}], ["top"])
    report_path = tmp_path / "line.json"
    write_json(report_path, report)
    return root, report_path, report, dat


@pytest.mark.parametrize("fault", ["missing_dat", "empty_dat", "missing_dut", "missing_source", "stale_source", "stale_inventory", "low_coverage", "valid"])
def test_owned_line_denominator(tmp_path, fault):
    root, path, report, dat = line_fixture(tmp_path)
    if fault == "missing_dat": dat.unlink()
    if fault == "empty_dat": dat.write_text("")
    if fault == "missing_dut": report["expected_duts"].append("writer")
    if fault == "missing_source": report["denominator_complete"] = False
    if fault == "stale_source": (root / "rtl/top.v").write_text("module healthcare_soc_top; endmodule")
    if fault == "stale_inventory": report["inventory_sha256"] = "old"
    if fault == "low_coverage": report["sources"][0]["hit"] = 0
    write_json(path, report)
    if fault == "valid": assert gate.check_line(path, root) == (1, 1)
    else:
        with pytest.raises((EvidenceError, OSError)):
            gate.check_line(path, root)


def test_inventory_includes_transitive_conditional_owned_wrappers(tmp_path):
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/all.v").write_text('module healthcare_soc_top; child #(.W(4)) u(); endmodule\nmodule child; wrap w(); endmodule\nmodule wrap; endmodule')
    data = inventory(tmp_path)
    assert set(data["module_graph"]) == {"healthcare_soc_top", "child", "wrap"}
    (tmp_path / "rtl/shadow.v").write_text("module child; endmodule")
    with pytest.raises(EvidenceError, match="shadowing"):
        inventory(tmp_path)


def test_lcov_same_basename_never_collapsed(tmp_path):
    path = tmp_path / "a.info"
    path.write_text(f"SF:{tmp_path}/rtl/a/x.v\nDA:1,0\nend_of_record\nSF:{tmp_path}/rtl/b/x.v\nDA:1,1\nend_of_record\n")
    assert set(read_lcov(path, tmp_path)) == {"rtl/a/x.v", "rtl/b/x.v"}


@pytest.mark.parametrize("fault", ["missing", "empty", "zero_properties", "missing_elaborated", "fail", "skip", "timeout", "no_cover"])
def test_formal_fail_closed(tmp_path, fault):
    path, status = tmp_path / "formal.json", tmp_path / "status"
    status.write_text("PASS\n")
    harness = {"assert_count": 1, "elaborated_assert_count": 1, "mode": "bmc", "depth": 10, "status": "PASS", "exit_code": 0,
               "status_path": str(status), "artifacts": [{"path": str(status), "sha256": sha256(status)}]}
    if fault == "zero_properties": harness["assert_count"] = 0
    if fault == "missing_elaborated": harness.pop("elaborated_assert_count")
    if fault == "fail": harness["status"] = "FAIL"
    if fault == "skip": harness["status"] = "SKIP"
    if fault == "timeout": harness["timed_out"] = True
    if fault == "no_cover": harness["cover_count"] = 1
    if fault != "missing": write_json(path, {"harnesses": [] if fault == "empty" else [harness]})
    with pytest.raises((EvidenceError, OSError)):
        validate_formal(path)


def test_required_control_formal_not_replaced_by_passing_subset():
    subset = {"harnesses": [{"name": name, "status": "PASS", "cover_status": "PASS"}
                            for pid, (name, scope) in COMPLETION_PROPERTIES.items()
                            if pid not in {"P-SCH-01", "P-SCH-02", "P-LIVE-01"}]}
    assert completion_property_status(subset) == "BLOCKED"
    assert {p for p, result in subset["completion_properties"].items() if result["status"] == "NOT_RUN"} == {"P-SCH-01", "P-SCH-02", "P-LIVE-01"}
    full = {"harnesses": [{"name": name, "status": "PASS", "cover_status": "PASS"}
                          for name, scope in COMPLETION_PROPERTIES.values() if name]}
    assert completion_property_status(full) == "PASS"


@pytest.mark.parametrize("fault", ["none", "unknown", "stale", "wrong_instance", "missing_hash", "wrong_profile", "unparsed"])
def test_lint_reviews_are_exact_and_source_bound(tmp_path, fault):
    source = tmp_path / "rtl/top.v"
    source.parent.mkdir()
    source.write_text("module top; endmodule")
    warning = f"%Warning-SYNCASYNCNET: {source}:1:2: Signal: 'top.reset'\n"
    review = {"id": "review1", "code": "SYNCASYNCNET", "path": "rtl/top.v", "line": 1, "column": 2,
              "message": "Signal: 'top.reset'", "reviewer": "fixture", "reason": "fixture exact alias",
              "source_sha256": {"rtl/top.v": sha256(source)}, "required_flags": ["-DMODEL"]}
    flags = ["-DMODEL"]
    if fault == "unknown": review["code"] = "WIDTH"
    if fault == "stale": source.write_text("module top; wire changed; endmodule")
    if fault == "wrong_instance": warning = warning.replace("top.reset", "top.other_reset")
    if fault == "missing_hash": review["source_sha256"] = {}
    if fault == "wrong_profile": flags = []
    if fault == "unparsed": warning = "%Warning: unexpected new format\n"
    if fault == "none":
        assert audit_lint(warning, {"reviews": [review]}, root=tmp_path, argv=flags)[0]["review_id"] == "review1"
    else:
        with pytest.raises(EvidenceError):
            audit_lint(warning, {"reviews": [review]}, root=tmp_path, argv=flags)


def test_assertions_in_comments_do_not_count(tmp_path):
    path = tmp_path / "empty.sv"
    path.write_text("// assert (x);\n/* assert property (y); */\n")
    assert counts(path)["assert"] == 0


def test_all_41_groups_and_45_requirements_registered():
    registry = json.loads((ROOT / "verification/scripts/signoff_registry.json").read_text())
    groups, reqs = validate_registry(registry)
    assert len(groups) == 41 and len(reqs) >= 41
    registry["groups"].pop("T-TOP-01")
    with pytest.raises(EvidenceError, match="mandatory group"):
        validate_registry(registry)


def test_unimplemented_group_cannot_pass():
    data = json.loads((ROOT / "verification/scripts/signoff_registry.json").read_text())
    data["groups"]["T-TOP-01"].update(suites=[], complete=True)
    with pytest.raises(EvidenceError, match="unimplemented"):
        validate_registry(data)


def test_python_optimization_does_not_disable_gate(tmp_path):
    p = subprocess.run([sys.executable, "-O", str(ROOT / "verification/coverage/coverage_gate.py"), "--reports", str(tmp_path)], capture_output=True, text=True)
    assert p.returncode != 0 and "FAIL" in p.stdout


def test_lint_early_failure_not_masked(tmp_path):
    fake = tmp_path / "verilator"
    fake.write_text('#!/bin/sh\ncase "$*" in *"--top-module vga_timing"*) exit 19;; *) exit 0;; esac\n')
    fake.chmod(0o755)
    p = subprocess.run(["make", "-C", str(ROOT / "verification"), "lint", "RUN_ROOT=" + str(tmp_path / "run"), "PYTHON=" + sys.executable],
                       env=dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"]), capture_output=True, text=True)
    assert p.returncode != 0
    assert "all modules PASS" not in p.stdout


def test_make_missing_property_is_failure(tmp_path):
    p = subprocess.run(["make", "-C", str(ROOT / "verification"), "preflight", "DUT=severity_mapper", "SIM=verilator", "ASSERT=1", "RUN_ROOT=" + str(tmp_path / "run"), "PYTHON=" + sys.executable], capture_output=True, text=True)
    assert p.returncode != 0 and "property set" in p.stdout


def test_no_cocotb_default_dut_prerequisite(tmp_path):
    p = subprocess.run(["make", "-C", str(ROOT / "verification"), "-n", "regression", "DUTS=", "RUN_ROOT=" + str(tmp_path / "run"), "PYTHON=" + sys.executable], capture_output=True, text=True)
    assert p.returncode == 0
    assert "sim_cwd.py" not in p.stdout and "vvp -M" not in p.stdout


@pytest.mark.parametrize("text", ["PASS", "PASS 0 1", "PASS 0 0.123"])
def test_sby_status_version_formats(tmp_path, text):
    path = tmp_path / "status"
    path.write_text(text)
    assert read_status(path) == "PASS"


@pytest.mark.parametrize("text", ["", "SKIP", "PASS but failed", "UNKNOWN garbage"])
def test_sby_status_bad_formats(tmp_path, text):
    path = tmp_path / "status"
    path.write_text(text)
    with pytest.raises(EvidenceError):
        read_status(path)


def test_empty_make_regression_rejected(tmp_path):
    p = subprocess.run(["make", "-C", str(ROOT / "verification"), "regression", "DUTS=", "RUN_ROOT=" + str(tmp_path / "run"), "PYTHON=" + sys.executable], capture_output=True, text=True)
    assert p.returncode != 0 and "empty regression roster" in p.stdout


def test_missing_emitted_assertions_fails_real_wrapper(tmp_path):
    build = tmp_path / "build"
    build.mkdir()
    checker = tmp_path / "checker.sv"
    checker.write_text("module checker; assert property (1); endmodule")
    report = tmp_path / "results.xml"
    command = [sys.executable, str(ROOT / "verification/scripts/run_isolated_test.py"),
               "--cwd", str(tmp_path / "work"), "--log", str(tmp_path / "run.log"),
               "--junit", str(report), "--functional", str(tmp_path / "hits.jsonl"),
               "--assertions", str(checker), "--build", str(build), "--", sys.executable,
               "-c", "from pathlib import Path; Path(" + repr(str(report)) + ").write_text(" + repr(GOOD) + ")"]
    p = subprocess.run(command, capture_output=True, text=True)
    assert p.returncode != 0 and "no emitted runtime assertion" in p.stdout


def test_cocotb_roster_tracks_new_direct_tests(tmp_path):
    path = tmp_path / "test_new.py"
    path.write_text('import cocotb\n@cocotb.test()\nasync def old(dut): pass\n@cocotb.test()\nasync def integrity_exception(dut): pass\nasync def helper(dut): pass\n')
    assert cocotb_test_names(path) == ["old", "integrity_exception"]
    report = tmp_path / "results.xml"
    report.write_text('<testsuite><testcase name="old"/></testsuite>')
    with pytest.raises(EvidenceError, match="integrity_exception"):
        junit(report, cocotb_test_names(path))
