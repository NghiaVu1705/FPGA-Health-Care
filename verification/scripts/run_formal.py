"""Execute SBY harnesses, retaining property counts, config, scope and witnesses."""
import argparse
import json
import re
import shutil
from pathlib import Path
from check_properties import counts
from evidence import EvidenceError, nonempty, run_command, sha256, write_json

# Required control-formal inventory from Verification_Plan section 5. A passing
# implemented subset must not silently stand in for absent scheduler/liveness.
COMPLETION_PROPERTIES = {
    "P-ACQ-01": ("acq_queue", "DEPTH4/FRAME2 queue reservation/pop safety, BMC32; final-top assertion is separate"),
    "P-ACQ-02": ("acq_queue", "DEPTH4/FRAME2 ghost order/held-data/accounting, BMC32; target2048 scoreboard is separate"),
    "P-SCH-01": ("scheduler_safety", "Actual biomed_ai_subsystem AUTO-scheduler owner/tag-stability & ready-only RR dispatch safety, FRAME2/FLUSH1/TIMEOUT4 control abstraction, BMC36; full 2048-sample/1024-beat datapath is separate"),
    "P-SCH-02": ("scheduler_safety", "Actual biomed_ai_subsystem mutual-exclusion/tile-isolation & complete-frame/CRC/epoch single-commit safety, FRAME2/FLUSH1/TIMEOUT4 control abstraction, BMC36; full datapath is separate"),
    "P-DDR-01": ("ddr_adapter_dynamic32", "Actual adapter BMC32 digital2/4-tick clock envelope, TIMEOUT16; no analog CDC proof"),
    "P-DDR-02": ("ddr_prefetch_dynamic", "Actual prefetch control BMC64 with BEATS1/ADDR_W15/TIMEOUT4; target 1024-beat simulation is separate"),
    "P-CDC-01": ("cdc_bus_handshake", "Actual mailbox BMC32 independent digital clocks, 23 assertions and 3 covers"),
    "P-DEC-01": ("decision_layer", "Actual metadata decision BMC20, 15 assertions and 3 covers"),
    "P-LIVE-01": ("scheduler_liveness", "Actual biomed_ai_subsystem bounded progress & 3-way RR no-starvation under explicit downstream fairness envelope (FRAME2/FLUSH1/TIMEOUT6, <=1 stall/stage), BMC50; worst-case target-param simulation is separate"),
}

SCHEDULER_INSTRUMENTED = {
    "scheduler_safety": "scheduler_safety_properties.svh",
    "scheduler_liveness": "scheduler_liveness_properties.svh",
}


def completion_property_status(data):
    harnesses = {h["name"]: h for h in data.get("harnesses", [])}
    properties = {}
    for pid, (name, scope) in COMPLETION_PROPERTIES.items():
        h = harnesses.get(name)
        status = "NOT_RUN" if h is None else ("PASS" if h.get("status") == "PASS" and h.get("cover_status", "PASS") == "PASS" else "FAIL")
        properties[pid] = {"status": status, "harness": name, "scope": scope}
    data["completion_properties"] = properties
    missing = [pid for pid, p in properties.items() if p["status"] == "NOT_RUN"]
    data["status"] = "FAIL" if any(p["status"] == "FAIL" for p in properties.values()) else ("BLOCKED" if missing else "PASS")
    data["reason"] = "Missing required control formal: " + ", ".join(missing) if missing else "All declared required bounded scopes executed"
    return data["status"]


def read_status(path):
    text = nonempty(path).read_text().strip()
    if not re.fullmatch(r"(?:PASS|FAIL|UNKNOWN|ERROR|TIMEOUT)(?:\s+\d+(?:\.\d+)?)*", text):
        raise EvidenceError(f"malformed SBY status: {text}")
    return text.split()[0]


def validate_formal(report):
    data = json.loads(nonempty(report).read_text())
    if not data.get("harnesses"):
        raise EvidenceError("empty formal property/harness set")
    for h in data["harnesses"]:
        if h.get("assert_count", 0) <= 0 or h.get("elaborated_assert_count", 0) <= 0:
            raise EvidenceError("empty elaborated formal assertion set")
        if h.get("mode") not in {"bmc", "prove"} or h.get("depth", 0) <= 0:
            raise EvidenceError("missing formal mode/depth")
        if h.get("status") != "PASS" or h.get("exit_code") != 0 or h.get("timed_out"):
            raise EvidenceError("failed/timed-out formal harness")
        if read_status(h["status_path"]) != "PASS":
            raise EvidenceError("SBY status is not PASS")
        for a in h.get("artifacts", []) + h.get("inputs", []):
            if sha256(nonempty(a["path"])) != a["sha256"]:
                raise EvidenceError("stale formal artifact")
        if not h.get("artifacts"):
            raise EvidenceError("missing formal artifacts")
        if h.get("cover_count", 0) and h.get("cover_status") != "PASS":
            raise EvidenceError("missing/failed formal reachability covers")
    return data


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--harnesses", nargs="+", required=True)
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--completion", action="store_true", help="Require the entire mandatory control-formal inventory")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1] / "formal"
    args.out.mkdir(parents=True, exist_ok=False)
    report = {"scope": "bounded checks only unless a harness explicitly uses prove; digital CDC model does not model metastability", "harnesses": []}
    for tool in ("sby", "yosys", "yosys-smtbmc", "z3"):
        if not shutil.which(tool):
            report.update(status="BLOCKED", reason=f"missing tool {tool}")
            write_json(args.out / "formal.json", report)
            raise EvidenceError(report["reason"])
    for name in args.harnesses:
        cfg = root / f"{name}.sby"
        harness = root / f"{name}_formal.sv"
        text = nonempty(cfg).read_text()
        count = counts(nonempty(harness))
        extra_inputs = []
        if name == "cdc_bus_handshake":
            # Instrument a run-local copy; DUT body is byte-for-byte unchanged
            # except insertion of owned checker statements before endmodule.
            source = root.parents[1] / "rtl/common/cdc_bus_handshake.v"
            checker = root / "cdc_bus_handshake_properties.svh"
            raw = source.read_text()
            if raw.count("endmodule") != 1:
                raise EvidenceError("CDC instrumentation requires exactly one module")
            local_source = args.out / "cdc_instrumented.v"
            local_source.write_text(raw.replace("endmodule", checker.read_text() + "\nendmodule"))
            before, files = text.split("[files]", 1)
            resolved = []
            for line in files.splitlines():
                if not line.strip() or line.startswith("#"):
                    continue
                if line.strip().endswith("/cdc_bus_handshake.v"):
                    resolved.append("cdc_bus_handshake.v " + str(local_source))
                else:
                    resolved.append(str((root / line.strip()).resolve()))
            text = before + "[files]\n" + "\n".join(resolved) + "\n"
            cfg = args.out / "cdc_instrumented.sby"
            cfg.write_text(text)
            count = {key: count[key] + counts(checker)[key] for key in count}
            write_json(args.out / "cdc_instrumentation.json", {"source": str(source), "source_sha256": sha256(source),
                "checker": str(checker), "checker_sha256": sha256(checker), "instrumented_sha256": sha256(local_source),
                "transformation": "insert checker immediately before sole endmodule; original DUT statements unchanged"})
            extra_inputs = [{"path": str(source.resolve()), "sha256": sha256(source)},
                            {"path": str(checker.resolve()), "sha256": sha256(checker)}]
        elif name in SCHEDULER_INSTRUMENTED:
            # Instrument a run-local copy of real biomed_ai_subsystem.v:
            # apply explicit FRAME_SAMPLES=2 control abstraction (replacing only
            # the 3 hardcoded 12'd2048/12'd2047 sample_count literals) and insert
            # owned protocol properties immediately before the sole endmodule.
            source = root.parents[1] / "rtl/soc/biomed_ai_subsystem.v"
            checker = root / SCHEDULER_INSTRUMENTED[name]
            raw = source.read_text()
            for needle in ("endmodule", "sample_count < 12'd2048", "sample_count == 12'd2048", "sample_count == 12'd2047"):
                if raw.count(needle) != 1:
                    raise EvidenceError(f"Scheduler instrumentation expected exactly 1 '{needle}' in {source}")
            transformed = (
                raw.replace("sample_count < 12'd2048", "sample_count < 12'd2")
                   .replace("sample_count == 12'd2048", "sample_count == 12'd2")
                   .replace("sample_count == 12'd2047", "sample_count == 12'd1")
                   .replace("endmodule", checker.read_text() + "\nendmodule")
            )
            local_source = args.out / f"{name}_dut_instrumented.v"
            local_source.write_text(transformed)
            before, files = text.split("[files]", 1)
            resolved = []
            for line in files.splitlines():
                if not line.strip() or line.startswith("#"):
                    continue
                if line.strip().endswith("/biomed_ai_subsystem.v"):
                    resolved.append("biomed_ai_subsystem.v " + str(local_source.resolve()))
                else:
                    resolved.append(str((root / line.strip()).resolve()))
            text = before + "[files]\n" + "\n".join(resolved) + "\n"
            cfg = args.out / f"{name}_instrumented.sby"
            cfg.write_text(text)
            count = {key: count[key] + counts(checker)[key] for key in count}
            write_json(args.out / f"{name}_instrumentation.json", {
                "source": str(source), "source_sha256": sha256(source),
                "checker": str(checker), "checker_sha256": sha256(checker),
                "instrumented_sha256": sha256(local_source),
                "transformation": "FRAME_SAMPLES=2 control abstraction (replace sole sample_count < 12'd2048 -> < 12'd2, == 12'd2048 -> == 12'd2, == 12'd2047 -> == 12'd1) and insert owned checker immediately before sole endmodule; all other RTL statements unchanged",
            })
            extra_inputs = [{"path": str(source.resolve()), "sha256": sha256(source)},
                            {"path": str(checker.resolve()), "sha256": sha256(checker)}]
        mode = re.search(r"^mode\s+(\w+)", text, re.M)
        depth = re.search(r"^depth\s+(\d+)", text, re.M)
        if not mode or not depth or not count["assert"]:
            raise EvidenceError(f"empty property/mode/depth: {name}")
        run_dir = args.out / name
        result = run_command(["sby", "-d", str(run_dir), str(cfg)], root, args.out / f"{name}.log", args.timeout)
        status_path = run_dir / "status"
        status = read_status(status_path) if status_path.exists() else "MISSING"
        il = run_dir / "model/design.il"
        # Yosys versions use either $assert cells or $check with FLAVOR assert.
        il_text = il.read_text() if il.exists() else ""
        actual = len(re.findall(r"cell\s+\$assert\b", il_text)) + len(re.findall(r'parameter\s+\\FLAVOR\s+"assert"', il_text))
        h = dict(result, name=name, mode=mode[1], depth=int(depth[1]), status=status,
                 status_path=str(status_path), assert_count=count["assert"],
                 assume_count=count["assume"], cover_count=count["cover"], elaborated_assert_count=actual,
                 multiclock=bool(re.search(r"^multiclock\s+on", text, re.M)),
                 assumptions="See copied harness: all assume expressions are retained verbatim.",
                 artifacts=[])
        h["inputs"] = []
        for line in text.split("[files]", 1)[1].splitlines():
            if line.strip() and not line.startswith("#"):
                source_path = (root / line.split()[-1]).resolve()
                h["inputs"].append({"path": str(source_path), "sha256": sha256(source_path)})
        h["inputs"].append({"path": str(cfg.resolve()), "sha256": sha256(cfg)})
        if extra_inputs:
            h["inputs"] += extra_inputs
        report["harnesses"].append(h)
        if count["cover"]:
            cover_cfg = args.out / f"{name}_cover.sby"
            # Absolute source paths preserve [files] semantics outside formal/.
            cover_text = re.sub(r"^mode\s+\w+", "mode cover", text, flags=re.M)
            cover_text = re.sub(r"^abc\s+\w+.*$", "smtbmc z3", cover_text, flags=re.M)
            # aigsmt configures ABC witness conversion, not the SMT cover engine.
            cover_text = re.sub(r"^aigsmt\s+.*(?:\n|$)", "", cover_text, flags=re.M)
            before, files = cover_text.split("[files]", 1)
            resolved = []
            for line in files.splitlines():
                if not line.strip() or line.startswith("#"):
                    continue
                words = line.split()
                resolved.append((words[0] + " " if len(words) == 2 else "") + str((root / words[-1]).resolve()))
            cover_cfg.write_text(before + "[files]\n" + "\n".join(resolved) + "\n")
            cover_dir = args.out / f"{name}_cover"
            cresult = run_command(["sby", "-d", str(cover_dir), str(cover_cfg)], root, args.out / f"{name}_cover.log", args.timeout)
            h["cover_result"] = cresult
            h["cover_status"] = read_status(cover_dir / "status") if (cover_dir / "status").exists() and cresult["exit_code"] == 0 else "FAIL"
        for path in sorted(args.out.rglob("*")):
            if path.is_file() and (name in str(path.relative_to(args.out))) and path.name != "formal.json" and not path.name.endswith(("-wal", "-shm")):
                h["artifacts"].append({"path": str(path.resolve()), "sha256": sha256(path)})
        write_json(args.out / "formal.json", report)
    validate_formal(args.out / "formal.json")
    if args.completion:
        status = completion_property_status(report)
        write_json(args.out / "formal.json", report)
        if status != "PASS":
            print(f"{status}: {report['reason']}; implemented proofs retain their bounded results")
            return 1
    print(f"PASS bounded formal: {args.out / 'formal.json'}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (EvidenceError, OSError, ValueError) as exc:
        print(f"FAIL: {exc}")
        raise SystemExit(1)
