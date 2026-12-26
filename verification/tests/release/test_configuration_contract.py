"""Actual deployment/ROM audit and destructive-input fixtures in private copies."""
import shutil
import sys
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "verification/scripts"))
from check_configuration import configuration
from evidence import EvidenceError, write_json


def test_actual_transitive_configuration_and_roms(tmp_path):
    result = configuration(ROOT)
    assert result["top"] == "healthcare_soc_top" and result["classes"] == 6
    assert len(result["roms"]) == 10
    write_json(tmp_path / "configuration.json", result)


@pytest.mark.parametrize("fault", ["missing_source", "mixed_gprj", "mixed_simulation", "shadow", "missing_rom", "empty_rom", "short_rom", "long_rom", "wide_rom", "malformed_rom", "new_readmemh", "wrong_classes"])
def test_configuration_rejects_changed_inputs_before_build(tmp_path, fault):
    project = tmp_path / "source"
    for folder in ("rtl", "fpga"):
        shutil.copytree(ROOT / folder, project / folder)
    for rel in ("verification/filelists/healthcare_soc_smoke.mk", "verification/models/gowin_ip_models.v"):
        dst = project / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, dst)
    rom = project / "rtl/roms/font8x16.hex"
    if fault == "missing_source": (project / "rtl/common/frame_sample_queue.v").unlink()
    if fault == "mixed_gprj":
        p = project / "fpga/healthcare_soc.gprj"
        p.write_text(p.read_text().replace('frame_sample_queue.v" type="file.verilog" enable="1"', 'frame_sample_queue.v" type="file.verilog" enable="0"'))
    if fault == "mixed_simulation":
        p = project / "verification/filelists/healthcare_soc_smoke.mk"
        p.write_text("\n".join(x for x in p.read_text().splitlines() if "frame_sample_queue.v" not in x))
    if fault == "shadow": (project / "rtl/shadow.v").write_text("module healthcare_soc_top; endmodule")
    if fault == "missing_rom": rom.unlink()
    if fault == "empty_rom": rom.write_text("")
    if fault == "short_rom": rom.write_text("00\n" * 1519)
    if fault == "long_rom": rom.write_text("00\n" * 1521)
    if fault == "wide_rom": rom.write_text("100\n" + "00\n" * 1519)
    if fault == "malformed_rom": rom.write_text("xz\n" + "00\n" * 1519)
    if fault == "new_readmemh":
        p = project / "rtl/common/reset_sync.v"
        p.write_text(p.read_text().replace("endmodule", 'initial $readmemh("new.hex", scratch); endmodule'))
    if fault == "wrong_classes":
        p = project / "rtl/soc/biomed_ai_subsystem.v"
        p.write_text(p.read_text().replace("NUM_CLASSES       = 6", "NUM_CLASSES       = 3"))
        p.write_text(p.read_text().replace("NUM_CLASSES           = 6", "NUM_CLASSES           = 3"))
    with pytest.raises((EvidenceError, OSError)):
        configuration(project)
