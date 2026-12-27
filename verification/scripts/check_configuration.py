"""Source/filelist/ROM preflight. No synthesis, vendor or board verification."""
import argparse
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from evidence import EvidenceError, nonempty, sha256, write_json
from owned_source_inventory import inventory

ROOT = Path(__file__).resolve().parents[2]


def native_model_profiles(top, smoke):
    """The explicit behavioral-model branch must not inherit physical units."""
    branches = re.findall(r"`ifdef USE_GOWIN_IP_STUBS\s+(.*?)`else\s+(.*?)`endif", top, re.S)
    parameter_branches = [(sim, physical) for sim, physical in branches
                          if "parameter integer DDR_NATIVE_ADDR_UNIT_BYTES" in sim]
    if len(parameter_branches) != 1 or "-DUSE_GOWIN_IP_STUBS" not in smoke:
        raise EvidenceError("missing explicit byte-model parameter selection")
    sim, physical = parameter_branches[0]
    for branch, unit, simulation in [(sim, 1, 1), (physical, 4, 0)]:
        for name, value in [("DDR_NATIVE_ADDR_UNIT_BYTES", unit), ("DDR_SIMULATION_ONLY", simulation)]:
            values = re.findall(r"parameter integer " + name + r"\s*=\s*(\d+)\s*,", branch)
            if values != [str(value)]:
                raise EvidenceError("native model/physical parameter mismatch: " + name)
    if not any(re.search(r"\bDDR3MI\s+u_ddr3\b", sim) and
               re.search(r"\bDDR3_Memory_Interface_Top\s+u_ddr3\b", physical)
               for sim, physical in branches):
        raise EvidenceError("native parameter branch does not match selected memory implementation")
    return {"simulation": {"selection": "USE_GOWIN_IP_STUBS", "unit_bytes": 1, "simulation_only": 1},
            "physical": {"selection": "no simulation macro", "unit_bytes": 4, "simulation_only": 0,
                         "module": "DDR3_Memory_Interface_Top"},
            "scope": "Source binding only; simulation does not verify vendor DDR or board operation"}


def code(text):
    return re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.S)


def strict_words(path, width, depth):
    tokens = nonempty(path).read_text().split()
    if len(tokens) != depth or any(not re.fullmatch(r"[0-9a-fA-F]+", t) or int(t, 16) >= 2**width for t in tokens):
        raise EvidenceError(f"ROM depth/width/hex mismatch: {path}; expected {depth}x{width}")
    return [int(t, 16) for t in tokens]


def configuration(root=ROOT):
    root = Path(root).resolve()
    owned = inventory(root)
    tcl = nonempty(root / "fpga/scripts/build_gowin.tcl").read_text()
    block = re.search(r"set RTL_FILES \[list (.*?)\n\]", tcl, re.S)
    if not block or "set_option -top_module healthcare_soc_top" not in tcl:
        raise EvidenceError("unrecognized deployment Tcl top/filelist")
    tcl_rtl = {"rtl/" + x for x in re.findall(r"\$RTL/([^\s\\]+\.v)", block[1])}
    project = ET.parse(nonempty(root / "fpga/healthcare_soc.gprj")).getroot()
    enabled = [(root / "fpga" / x.get("path")).resolve() for x in project.iter("File") if x.get("enable") == "1"]
    if len(enabled) != len(set(enabled)):
        raise EvidenceError("duplicate enabled project source")
    if {str(p.relative_to(root)) for p in enabled} != tcl_rtl | {"fpga/constraints/tang_mega_138k_pro.cst", "fpga/constraints/tang_mega_138k_pro.sdc"}:
        raise EvidenceError("stale/mixed Tcl and GPRJ deployment filelists")
    device = project.find("Device")
    if device is None or "FPG676" not in device.get("pn", ""):
        raise EvidenceError("continuous demo target requires declared Pro Dock FPG676 package")
    if "rtl/ip/ddr3/ddr3_memory_interface.v" not in tcl_rtl:
        raise EvidenceError("Pro Dock vendor DDR source missing from deployment")
    required_ae350 = {
        "rtl/ip/ae350/riscv_ae350_top.v",
        "rtl/ip/ae350/riscv_ae350_soc.v",
        "rtl/ip/ae350/gw_itcm.v",
        "rtl/ip/ae350/gw_dtcm.v",
    }
    if not required_ae350 <= tcl_rtl:
        raise EvidenceError("Bundled Gowin AE350 IP sources missing from deployment")
    for path in enabled:
        nonempty(path)
    if not {x["path"] for x in owned["owned_sources"]} <= tcl_rtl:
        raise EvidenceError("deployment filelist omits a reachable owned source")
    reachable_ip = {x["path"] for x in owned["vendor_boundaries"] if x["path"].startswith("rtl/ip/")}
    if not reachable_ip <= tcl_rtl:
        raise EvidenceError("deployment filelist omits a reachable Gowin vendor IP source")
    smoke = nonempty(root / "verification/filelists/healthcare_soc_smoke.mk").read_text()
    smoke_rtl = {"rtl/" + x for x in re.findall(r"\$\(RTL_ROOT\)/([^\s]+\.v)", smoke)}
    required_sim = {x["path"] for x in owned["owned_sources"] if not x["path"].startswith("rtl/ip/")}
    if not required_sim <= smoke_rtl or "TOPLEVEL := healthcare_soc_top" not in smoke:
        raise EvidenceError("simulation filelist omits owned top source")
    core = code(nonempty(root / "rtl/soc/biomed_ai_subsystem.v").read_text())
    top = code(nonempty(root / "rtl/top/healthcare_soc_top.v").read_text())
    wgt_cache = code(nonempty(root / "rtl/memory/weight_cache.v").read_text())
    prefetcher = code(nonempty(root / "rtl/memory/ddr3_weight_prefetcher.v").read_text())
    native_profiles = native_model_profiles(top, smoke)
    if (not re.search(r"parameter integer NUM_CLASSES\s*=\s*6\s*,", core) or
            not re.search(r"biomed_ai_subsystem\s*#\(\s*\.EXTENDED_CONTRACT\s*\(\s*1(?:'b1)?\s*\)", top)):
        raise EvidenceError("unreviewed target six-class/default parameter binding")
    # BioTF-MinGRU v5 architectural contract checks:
    #   - BMEDWGT1 v5 (80 KB = 81,920 B boot ROM, 26,624 B compact CNN tiles)
    #   - 32 KB dual-access weight cache & 832-beat DDR3 prefetcher
    #   - 0x8000..0xFFFF APB3 weight window, OOD CSRs 0x0224/0x0228,
    #     co-processor CSRs 0x0230..0x0260, and RO raw buffer window 0x4000..0x5FFF
    #   - Honest clinical severity parameters (EEG/EMG=8'hFF, ECG=8'd1)
    if (not re.search(r"WEIGHT_IMAGE_BYTES\s*=\s*81920\b", top) or
            not re.search(r"\.EXPECTED_VERSION\s*\(\s*5\s*\)", top) or
            not re.search(r"\.CNN_TILE_BYTES\s*\(\s*26624\s*\)", top)):
        raise EvidenceError("BMEDWGT1 v5 / 80 KB boot ROM parameter mismatch in healthcare_soc_top.v")
    if (not re.search(r"ddr3_weight_prefetcher\s*#\(\s*\.BEATS\s*\(\s*832\s*\)\s*,\s*\.ADDR_W\s*\(\s*15\s*\)", core) or
            not re.search(r"parameter integer BEATS\s*=\s*832\b", prefetcher) or
            not re.search(r"parameter integer ADDR_W\s*=\s*15\b", prefetcher)):
        raise EvidenceError("26,624 B / 832-beat DDR3 prefetcher parameter mismatch")
    if (not re.search(r"input\s+wire\s+\[14:0\]\s+wr_addr\b", wgt_cache) or
            not re.search(r"input\s+wire\s+\[12:0\]\s+apb_addr\b", wgt_cache) or
            not re.search(r"\.DEPTH\s*\(\s*4096\s*\)", wgt_cache)):
        raise EvidenceError("32 KB weight_cache geometry mismatch")
    if (not re.search(r"apb_is_wgt_win\s*=\s*apb_off\[15\]", core) or
            not re.search(r"apb_is_raw_win\s*=\s*\(apb_off\[15:13\]\s*==\s*3'b010\)", core) or
            not re.search(r"16'h0224\s*:\s*csr_rd_mux\s*=\s*\{last_raw_mav_r\s*,\s*last_spec_ac_q4_r\}", core) or
            not re.search(r"16'h0228\s*:\s*csr_rd_mux\s*=\s*\{12'd0\s*,\s*last_margin_r\s*,\s*last_rail_cnt_r\}", core) or
            not re.search(r"16'h0230\s*:\s*csr_rd_mux\s*=\s*last_fc1_r\[\s*31:\s*0\]", core) or
            not re.search(r"16'h025C\s*:\s*csr_rd_mux\s*=\s*last_fc1_r\[\s*383:\s*352\]", core) or
            not re.search(r"16'h0260\s*:\s*csr_rd_mux\s*=\s*\{24'd0\s*,\s*last_tile_mode_r\}", core)):
        raise EvidenceError("APB3 0x8000..0xFFFF weight window, 0x4000..0x5FFF raw window, or OOD/FC1/tile_mode CSR (0x0224..0x0260) mismatch")
    if (not re.search(r"parameter\s+\[7:0\]\s+EEG_CRITICAL_CLASS\s*=\s*8'hFF\b", core) or
            not re.search(r"parameter\s+\[7:0\]\s+ECG_CRITICAL_CLASS\s*=\s*8'd1\b", core) or
            not re.search(r"parameter\s+\[7:0\]\s+EMG_CRITICAL_CLASS\s*=\s*8'hFF\b", core)):
        raise EvidenceError("honest clinical severity parameter mismatch (EEG=8'hFF, ECG=8'd1, EMG=8'hFF)")
    proc_cfg_path = root / "fpga/impl/healthcare_soc_process_config.json"
    proc_cfg = json.loads(nonempty(proc_cfg_path).read_text(encoding="utf-8"))
    if (proc_cfg.get("TopModule") != "healthcare_soc_top" or
            proc_cfg.get("Verilog_Standard") != "Vlg_Std_2001" or
            "../rtl/ip/ae350" not in (proc_cfg.get("IncludePath") or []) or
            not proc_cfg.get("Convert_SDP32_36_to_SDP16_18") or
            not proc_cfg.get("Run_Timing_Driven") or
            not proc_cfg.get("Correct_Hold_Violation")):
        raise EvidenceError("Gowin healthcare_soc_process_config.json drifted from deployment build profile")
    # Bind every owned readmemh call to the reviewed target instances. New calls
    # or a changed parameterization fail until width/depth/path is reviewed.
    calls = {}
    for item in owned["owned_sources"]:
        text = code((root / item["path"]).read_text(errors="replace"))
        count = len(re.findall(r"\$readmemh\s*\(", text))
        if count:
            calls[item["path"]] = count
    if calls != {"rtl/top/healthcare_soc_top.v": 2, "rtl/display/text_renderer.v": 1}:
        raise EvidenceError("unreviewed owned readmemh inventory")
    if set(re.findall(r'\.INIT_FILE\s*\(\s*"([^"]+)"\s*\)', top)) != {"../roms/biomed_weights.hex", "../roms/replay_eeg.hex", "../roms/replay_ecg.hex", "../roms/replay_emg.hex"}:
        raise EvidenceError("unreviewed target ROM instance")
    if not re.search(r"REPLAY_ROM_DEPTH\s*=\s*N_REPLAY_CASES\s*\*\s*FRAME_SAMPLES", top) or not re.search(r"N_REPLAY_CASES\s*=\s*3", top) or not re.search(r"FRAME_SAMPLES\s*=\s*2048", top):
        raise EvidenceError("unreviewed replay ROM dimensions")
    roms = []
    definitions = [("biomed_weights.hex", "rtl/roms", 8, 81920), ("font8x16.hex", "rtl/roms", 8, 1520)]
    definitions += [(f"replay_{name}.hex", "rtl/roms", 16, 6144) for name in ("eeg", "ecg", "emg")]
    for name, folder, width, depth in definitions:
        source = root / folder / name
        strict_words(source, width, depth)
        roms.append({"file": name, "width": width, "depth": depth, "ordering": "one hexadecimal word per address; increasing address order",
                     "copies": {str(source.relative_to(root)): sha256(source)},
                     "resolution": "Canonical single copy in rtl/roms/; Gowin source-file-relative ../roms/; simulation stages exact bytes into fresh work sibling ../roms/"})
    models = code(nonempty(root / "verification/models/gowin_ip_models.v").read_text())
    model_paths = re.findall(r'\$readmemh\("([^"]+)"', models)
    if len(model_paths) != 5:
        raise EvidenceError("unreviewed model readmemh inventory")
    for rel in model_paths:
        path = (root / "verification" / rel).resolve()
        width, depth = (32, 32) if "twiddle" in rel else ((8, 64) if "hamming" in rel else (8, 26624))
        strict_words(path, width, depth)
        roms.append({"file": str(path.relative_to(root)), "width": width, "depth": depth, "sha256": sha256(path),
                     "resolution": "simulation RUN_DIR/rtl snapshot from original ../rtl/roms path"})
    inputs = [root / "fpga/scripts/build_gowin.tcl", root / "fpga/scripts/build_gowin.sh", root / "fpga/healthcare_soc.gprj", proc_cfg_path, root / "verification/filelists/healthcare_soc_smoke.mk"] + enabled
    return {"status": "PASS", "scope": "L1 source/prebuild consistency only; package/IP/PLL/STA and memory inference remain unverified", "top": "healthcare_soc_top", "classes": 6,
            "declared_device": project.find("Device").attrib, "device_status": "UNVERIFIED", "native_profiles": native_profiles,
            "readmemh_calls": calls, "roms": roms, "owned_inventory": owned,
            "source_sha256": {str(p.relative_to(root)): sha256(p) for p in inputs}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    try:
        result = configuration(args.root)
        if args.out:
            if args.out.exists():
                raise EvidenceError("configuration output already exists")
            write_json(args.out, result)
        print(f"PASS configuration: {len(result['owned_inventory']['owned_sources'])} owned sources; {len(result['roms'])} ROM definitions")
    except (EvidenceError, OSError, ValueError, ET.ParseError) as exc:
        print(f"FAIL configuration: {exc}")
        raise SystemExit(1)
