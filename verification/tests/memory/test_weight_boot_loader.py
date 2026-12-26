"""Current ROM -> accepted DDR writes -> readback, under the strict system profile."""
import binascii
import os
import random
import struct
from collections import deque
from pathlib import Path

import cocotb
from cocotb.triggers import Timer
from coverage.functional_coverage import cover

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _image_and_records():
    # The active boot ROM is authoritative; artifacts/weights is historical.
    image = bytes(int(word, 16) for word in
                  (PROJECT_ROOT / "rtl/roms/biomed_weights.hex").read_text().split())
    assert len(image) == 8192
    magic, version, count, table_end, length, _, reserved = struct.unpack_from("<8sHHIII40s", image)
    assert magic == b"BMEDWGT1" and version == 3
    assert 1 <= count <= 8 and table_end == 64 + count * 64
    assert table_end <= length <= len(image) and reserved == bytes(40)
    records = []
    for index in range(count):
        name, kind, flags, offset, address, size, crc, tail = struct.unpack_from(
            "<16sHHIIII28s", image, 64 + index * 64)
        assert flags == 0 and tail == bytes(28)
        assert offset % 256 == 0 and address % 32 == 0 and size > 0
        assert table_end <= offset < offset + size <= length
        assert binascii.crc32(image[offset:offset + size]) == crc
        records.append(dict(name=name.rstrip(b"\0").decode(), kind=kind,
                            offset=offset, address=address, size=size, crc=crc))
    models = {r["name"]: (r["address"], r["size"]) for r in records if r["kind"] == 1}
    assert models == {"eeg_cnn": (0, 2048), "ecg_cnn": (0x1000, 2048), "emg_cnn": (0x2000, 2048)}
    assert max(r["offset"] + r["size"] for r in records) == length
    return image, records, length


async def _cycle(dut, **values):
    # Drive before the edge. Sample the values present at acceptance, not the
    # new registered enables produced by that same edge.
    for name, value in values.items():
        getattr(dut, name).value = value
    await Timer(5, unit="ns")
    names = ("flash_ready", "ddr_cmd", "ddr_cmd_en", "ddr_addr", "ddr_wr_data",
             "ddr_wr_data_en", "ddr_wr_data_end", "ddr_wr_data_mask", "busy",
             "done", "error", "crc_error", "header_valid", "entry_valid",
             "entry_count_out", "image_len_out", "entry_kind_out",
             "entry_flash_offset_out", "entry_ddr_addr_out", "entry_size_out",
             "entry_crc32_out", "entries_loaded", "model_crc_valid",
             "eeg_model_crc", "ecg_model_crc", "emg_model_crc")
    before = {name: int(getattr(dut, name).value) for name in names}
    dut.sys_clk.value = 1
    await Timer(5, unit="ns")
    dut.sys_clk.value = 0
    await Timer(1, unit="ns")
    return before


async def _reset(dut):
    dut.sys_clk.value = 0
    await _cycle(dut, rst_n=0, start=0, flash_data=0, flash_valid=0,
                 ddr_cmd_ready=0, ddr_wr_data_rdy=0, ddr_rd_data=0,
                 ddr_rd_data_valid=0, ddr_rd_data_end=0)
    for _ in range(4):
        await _cycle(dut)
    for _ in range(3):
        await _cycle(dut, rst_n=1)


async def _run_image(dut, image, records, image_length):
    await _reset(dut)
    await _cycle(dut, start=1)
    rng = random.Random(int(os.getenv("COCOTB_RANDOM_SEED", "1")))
    pointer = 0
    commands, data = deque(), deque()
    memory, writes, reads, entry_events = {}, [], [], []
    pending = None
    header_seen = False
    partial_beats = data_accepts = 0
    held_command = held_data = None
    for cycle in range(120000):
        command_ready = int(cycle % 5 != 0)
        data_ready = int(cycle % 7 not in (1, 3))
        response_valid = pending is not None and pending[0] == cycle
        before = await _cycle(
            dut, start=0, flash_valid=pointer < len(image),
            flash_data=image[pointer] if pointer < len(image) else 0,
            ddr_cmd_ready=command_ready, ddr_wr_data_rdy=data_ready,
            ddr_rd_data_valid=response_valid, ddr_rd_data_end=response_valid,
            ddr_rd_data=pending[1] if response_valid else 0)
        if response_valid:
            pending = None
        if before["flash_ready"] and pointer < len(image):
            pointer += 1
        if before["header_valid"]:
            assert not header_seen
            assert before["entry_count_out"] == len(records)
            assert before["image_len_out"] == image_length
            header_seen = True
        if before["entry_valid"]:
            entry_events.append(tuple(before[name] for name in
                ("entry_kind_out", "entry_flash_offset_out", "entry_ddr_addr_out",
                 "entry_size_out", "entry_crc32_out")))
        command = (before["ddr_cmd"], before["ddr_addr"])
        payload = (before["ddr_wr_data"], before["ddr_wr_data_mask"], before["ddr_wr_data_end"])
        if held_command is not None:
            assert before["ddr_cmd_en"] and command == held_command
        if held_data is not None:
            assert before["ddr_wr_data_en"] and payload == held_data
        held_command = command if before["ddr_cmd_en"] and not command_ready else None
        held_data = payload if before["ddr_wr_data_en"] and not data_ready else None
        if before["ddr_cmd_en"] and command_ready:
            opcode, address = command
            if opcode == 0:
                commands.append(address)
            else:
                assert opcode == 1 and pending is None and not commands and not data
                reads.append(address)
                response = bytes(memory.get(address + lane, 0xD7) for lane in range(32))
                pending = (cycle + rng.randrange(1, 6), int.from_bytes(response, "little"))
        if before["ddr_wr_data_en"] and data_ready:
            assert before["ddr_wr_data_end"] == 1
            data.append(payload)
            data_accepts += 1
        while commands and data:
            address = commands.popleft()
            word, mask, _ = data.popleft()
            writes.append(address)
            partial_beats += int(mask != 0)
            for lane in range(32):
                if not ((mask >> lane) & 1):
                    assert address + lane not in memory, "duplicate accepted byte write"
                    memory[address + lane] = (word >> (8 * lane)) & 255
        if not before["done"] or before["error"]:
            assert not before["model_crc_valid"]
        if before["done"] or before["error"]:
            assert not commands and not data and pending is None
            return dict(status=before, memory=memory, writes=writes, reads=reads,
                        pointer=pointer, header_seen=header_seen, entry_events=entry_events,
                        partial_beats=partial_beats, data_accepts=data_accepts)
    raise AssertionError("loader did not terminate within 120000 unit cycles")


def _check_success(result, image, records, image_length):
    status = result["status"]
    assert status["done"] and not status["error"] and not status["crc_error"]
    assert status["model_crc_valid"] and status["entries_loaded"] == len(records)
    assert result["header_seen"] and result["pointer"] == image_length
    expected = {r["address"] + i: image[r["offset"] + i]
                for r in records for i in range(r["size"])}
    assert result["memory"] == expected, "payload or masked guard byte mismatch"
    expected_writes = [address for r in records for address in
                       range(r["address"], r["address"] + r["size"], 32)]
    expected_reads = [address for r in records if r["kind"] == 1 for address in
                      range(r["address"], r["address"] + 2048, 32)]
    assert result["writes"] == expected_writes
    assert result["data_accepts"] == len(expected_writes)
    assert result["reads"] == expected_reads and len(expected_reads) == 192
    assert result["entry_events"] == [tuple(r[key] for key in
            ("kind", "offset", "address", "size", "crc")) for r in records]
    for r in records:
        if r["kind"] == 1:
            name = r["name"][:3] + "_model_crc"
            assert status[name] == binascii.crc32(image[r["offset"]:r["offset"] + 2048]) == r["crc"]


@cocotb.test()
async def test_weight_boot_loader_copies_flash_image_to_ddr(dut):
    """Copy the active strict image and verify all three tiles through DDR readback."""
    image, records, length = _image_and_records()
    result = await _run_image(dut, image, records, length)
    _check_success(result, image, records, length)
    for bin_id in ("weight_image.header_parse", "weight_image.entry_table_parse",
                   "weight_image.copy_to_ddr", "weight_image.payload_alignment",
                   "flash_loader.copy_to_ddr", "ddr3_adapter.write_burst"):
        cover(bin_id)
    assert result["partial_beats"] > 0, "active image must exercise masked final beats"
    cover("ddr3_adapter.write_partial_burst", accepted_partial_beats=result["partial_beats"])
