"""Evaluate actual static PLL parameters and SDC ratios; no analog/STA claim."""
import argparse
from fractions import Fraction
import re
from pathlib import Path
import xml.etree.ElementTree as ET
from evidence import EvidenceError, nonempty, sha256, write_json


def evaluate(root):
    root = Path(root)
    path = root / "rtl/ip/pll/TMDS_PLL_60HZ_mod.v"
    text = nonempty(path).read_text()
    wrapper_path = root / "rtl/ip/pll/TMDS_PLL_60HZ.v"
    wrapper = re.sub(r"/\*.*?\*/|//[^\n]*", "", nonempty(wrapper_path).read_text(), flags=re.S)
    def number(key):
        found = re.findall(r"defparam PLL_inst\." + key + r'\s*=\s*"?([0-9.]+)', text)
        if len(found) != 1:
            raise EvidenceError("unsupported PLL parameter: " + key)
        return Fraction(found[0])
    if not re.search(r'defparam PLL_inst\.CLKOUT0_EN\s*=\s*"TRUE"\s*;', text):
        raise EvidenceError("serial PLL output is not enabled")
    pfd = number("FCLKIN") / number("IDIV_SEL")
    vco = pfd * number("FBDIV_SEL") * (number("MDIV_SEL") + number("MDIV_FRAC_SEL") / 8)
    serial = vco / (number("ODIV0_SEL") + number("ODIV0_FRAC_SEL") / 8)
    divider = re.search(r'CLKDIV\s*#\s*\(\s*\.DIV_MODE\("5"\)\s*\)\s*u_div5\s*\((.*?)\);', wrapper, re.S)
    native_div5 = divider is not None
    if "CLKDIV" in wrapper and not native_div5:
        raise EvidenceError("unreviewed native pixel divider topology")
    if native_div5:
        connections = re.sub(r"\s+", "", divider[1])
        if not all(x in connections for x in ['.HCLKIN(clkout0)', '.CLKOUT(clkout1)', '.RESETN(~pll_rst)', ".CALIB(1'b0)"]):
            raise EvidenceError("unreviewed CLKDIV clock/reset wiring")
        if not re.search(r'defparam PLL_inst\.CLKOUT1_EN\s*=\s*"FALSE"\s*;', text):
            raise EvidenceError("unused PLL CLKOUT1 must be explicitly disabled")
        if not re.search(r'PLL_INIT\s*#\s*\(\s*\.CLK_PERIOD\(20\),\s*\.MULTI_FAC\(37\)\s*\)', wrapper):
            raise EvidenceError("unreviewed generated calibration-bin parameters")
    pixel = serial / 5 if native_div5 else vco / number("ODIV1_SEL")
    error = (pixel / Fraction("74.25") - 1) * 100
    sdc = root / "fpga/constraints/tang_mega_138k_pro.sdc"
    sdc_text = nonempty(sdc).read_text()
    reference = re.findall(r"^create_clock -name clk -period ([0-9.]+).*\[get_ports \{clk\}\]", sdc_text, re.M)
    if len(reference) != 1 or Fraction(reference[0]) != 20 or number("FCLKIN") != 50:
        raise EvidenceError("system reference must remain 50 MHz in source and SDC")
    matches = []
    waveform_valid = not native_div5
    for name, actual in (("clk_pixel", pixel), ("clk_tmds_5x", serial)):
        lines = re.findall(r"^create_generated_clock -name " + name + r"\s+.*$", sdc_text, re.M)
        if name == "clk_pixel" and native_div5 and len(lines) == 0:
            # Auto-derived native CLKDIV /5 clock (preserves PLL->HCLK->CLKDIV latency in Gowin STA).
            waveform_valid = True
            matches.append(True)
            continue
        if len(lines) != 1:
            raise EvidenceError("missing generated clock " + name)
        if name == "clk_pixel" and native_div5:
            edges = re.search(r"-edges\s+\{\s*(\d+)\s+(\d+)\s+(\d+)\s*\}", lines[0])
            waveform_valid = bool(edges and tuple(map(int, edges.groups())) == (1, 7, 11))
            matches.append(waveform_valid and "-source [get_pins {u_tmds_pll/u_pll/PLL_inst/CLKOUT0}]" in lines[0]
                           and "[get_pins {u_tmds_pll/u_div5/CLKOUT}]" in lines[0])
            continue
        divide = re.search(r"-divide_by\s+(\d+)", lines[0])
        multiply = re.search(r"-multiply_by\s+(\d+)", lines[0])
        if not divide or not multiply:
            raise EvidenceError("unsupported generated clock ratio")
        matches.append(number("FCLKIN") * Fraction(int(multiply[1]), int(divide[1])) == actual)
    checks = {"configured_frequency_within_spec": abs(error) <= Fraction("0.1"),
              "configured_pixel_serial_exact_5_to_1": serial == 5 * pixel,
              "generated_clocks_match_actual_source": all(matches),
              "configured_pfd_vco_in_declared_limits": 19 <= pfd <= Fraction("81.25") and 650 <= vco <= 1300,
              "configured_clock_topology_and_waveform": waveform_valid}
    return {"scope": "Actual static PLL/optional native CLKDIV source/configuration arithmetic; digital/vendor/STA/monitor tests remain separate",
            "topology": "fractional PLL CLKOUT0 plus native CLKDIV5" if native_div5 else "PLL CLKOUT0 and CLKOUT1",
            "pixel_high_duty_percent": 60 if native_div5 else 50,
            "source_sha256": {str(p.relative_to(root)): sha256(p) for p in (path, wrapper_path, sdc)},
            "pixel_mhz": float(pixel), "serial_mhz": float(serial), "pfd_mhz": float(pfd), "vco_mhz": float(vco),
            "frame_hz": float(pixel * 1000000 / (1650 * 750)), "frequency_error_percent": float(error),
            "required_tolerance_percent": 0.1, "checks": checks, "status": "PASS" if all(checks.values()) else "FAIL"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    result = evaluate(args.root.resolve())
    suite = ET.Element("testsuite", name="completion_clock_profile", tests=str(len(result["checks"])), failures=str(sum(not x for x in result["checks"].values())))
    for name, passed in result["checks"].items():
        case = ET.SubElement(suite, "testcase", classname="completion_clock_profile", name=name)
        if not passed:
            ET.SubElement(case, "failure", message=f"actual source configuration violates declared requirement: {result}")
    ET.ElementTree(suite).write(args.out / "results.xml", encoding="utf-8", xml_declaration=True)
    write_json(args.out / "clock_profile.json", result)
    print(f"{result['status']}: actual pixel={result['pixel_mhz']} MHz, frame={result['frame_hz']} Hz, error={result['frequency_error_percent']}%; see {args.out}")
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
