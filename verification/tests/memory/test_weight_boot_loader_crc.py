"""CRC rejection and successful readback for the active strict system image."""
import cocotb
from coverage.functional_coverage import cover
from tests.memory.test_weight_boot_loader import (
    _check_success, _cycle, _image_and_records, _run_image,
)


@cocotb.test()
async def test_weight_boot_loader_raises_crc_error_on_corrupt_payload(dut):
    """A single changed payload bit must produce CRC error before readback/RUN."""
    clean, records, length = _image_and_records()
    image = bytearray(clean)
    first = records[0]
    assert first["kind"] == 1 and first["size"] == 32768
    image[first["offset"]] ^= 0x80
    result = await _run_image(dut, image, records, length)
    status = result["status"]
    assert status["error"] and status["crc_error"] and not status["done"]
    assert not status["model_crc_valid"] and status["entries_loaded"] == 0
    assert result["header_seen"] and len(result["entry_events"]) == len(records)
    assert result["pointer"] == first["offset"] + first["size"]
    assert result["writes"] == list(range(first["address"], first["address"] + 32768, 32))
    assert result["data_accepts"] == 1024 and not result["reads"]
    expected = {first["address"] + i: image[first["offset"] + i] for i in range(32768)}
    assert result["memory"] == expected, "CRC must check the bytes actually accepted for storage"
    for _ in range(8):
        held = await _cycle(dut, start=1, flash_valid=1, ddr_cmd_ready=1,
                            ddr_wr_data_rdy=1, ddr_rd_data_valid=0, ddr_rd_data_end=0)
        assert held["error"] and held["crc_error"]
        assert not any(held[key] for key in ("done", "model_crc_valid", "ddr_cmd_en", "ddr_wr_data_en"))
    cover("weight_image.crc_fail")


@cocotb.test()
async def test_weight_boot_loader_crc_pass_path(dut):
    """All payload CRCs and all three storage readbacks must pass before DONE."""
    image, records, length = _image_and_records()
    result = await _run_image(dut, image, records, length)
    _check_success(result, image, records, length)
    cover("weight_image.crc_pass")
