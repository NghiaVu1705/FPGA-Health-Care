"""Compatibility harness at direct sample ports with behavioral byte-address DDR.
Not final-top serial/DDR-UI/freshness signoff; trained expected classes unchanged.
"""
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, FallingEdge, First, Timer

from coverage.functional_coverage import cover


PROJECT_ROOT = Path(__file__).resolve().parents[3]
WEIGHT_IMAGE = PROJECT_ROOT / "rtl/roms/biomed_weights.hex"
WEIGHT_HEX = {
    0: PROJECT_ROOT / "rtl/roms/eeg/cnn_weights.hex",
    1: PROJECT_ROOT / "rtl/roms/ecg/cnn_weights.hex",
    2: PROJECT_ROOT / "rtl/roms/emg/cnn_weights.hex",
}
WEIGHT_BASE = {0: 0, 1: 0x10000, 2: 0x20000}
REPLAY_HEX = {
    0: PROJECT_ROOT / "rtl/roms/replay_eeg.hex",
    1: PROJECT_ROOT / "rtl/roms/replay_ecg.hex",
    2: PROJECT_ROOT / "rtl/roms/replay_emg.hex",
}
# The replay hex concatenates 3 case windows (0=Normal, 1=Abnormal, 2=Critical).
# Window 2: EEG c3=STAGE N3 (Normal), ECG c1=AFIB AFL (Critical), EMG c5=HND CLOS (Normal).
REPLAY_WINDOW = 2
EXPECTED_CLASS = {
    0: 3,  # EEG: Stage N3 (Sleep staging -> honest Normal)
    1: 1,  # ECG: Atrial Fibrillation / Flutter (250 Hz AFIB AFL -> Critical)
    2: 5,  # EMG: Hand Close (4-ch GRABMyo gesture -> honest Normal)
}


def _read_i16_hex(path: Path, window: int = 0) -> list[int]:
    values = []
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line:
            continue
        word = int(line, 16) & 0xFFFF
        values.append(word - 0x10000 if word & 0x8000 else word)
    assert len(values) % 2048 == 0 and len(values) >= 2048 * (window + 1), (
        f"{path} has {len(values)} samples (need window {window})"
    )
    return values[window * 2048:(window + 1) * 2048]


def _read_weight_hex(path: Path) -> list[int]:
    values = [int(line.strip(), 16) & 0xFF for line in path.read_text().splitlines() if line.strip()]
    assert len(values) == 26624, f"{path} has {len(values)} bytes (expected 26624)"
    return values


async def _reset(dut):
    dut.rst_n.value = 0
    dut.boot_start.value = 0
    dut.flash_data.value = 0
    dut.flash_valid.value = 0
    dut.eeg_sample.value = 0
    dut.eeg_valid.value = 0
    dut.ecg_sample.value = 0
    dut.ecg_valid.value = 0
    dut.emg_sample.value = 0
    dut.emg_valid.value = 0
    dut.spo2_raw.value = 94
    dut.temp_raw.value = 74
    dut.vitals_updated.value = 0
    dut.eeg_frame_ready.value = dut.ecg_frame_ready.value = dut.emg_frame_ready.value = 0
    for _ in range(8):
        await RisingEdge(dut.sys_clk)
    await FallingEdge(dut.sys_clk)
    dut.rst_n.value = 1
    for _ in range(4):
        await RisingEdge(dut.sys_clk)


async def _boot_weights(dut):
    # Use the same current source ROM as finaltop, not the historical auxiliary
    # artifact binary whose twiddle payload was only32 instead of128bytes.
    rom = bytes(int(line,16) for line in WEIGHT_IMAGE.read_text().split())
    assert rom[:8] == b"BMEDWGT1"
    image_len = int.from_bytes(rom[16:20], "little")
    assert 64 <= image_len <= len(rom)
    image = rom[:image_len]

    await FallingEdge(dut.sys_clk)
    dut.boot_start.value = 1
    await FallingEdge(dut.sys_clk)
    dut.boot_start.value = 0
    idx = 0
    # Set before rising, count acceptance at rising before NBA, then advance
    # only on the next falling edge. No valid/data races with the loader.
    for cycles in range(300000):
        dut.flash_data.value = image[idx] if idx < len(image) else 0
        dut.flash_valid.value = int(idx < len(image))
        await RisingEdge(dut.sys_clk)
        accepted = idx < len(image) and int(dut.flash_ready.value)
        await FallingEdge(dut.sys_clk)
        if accepted: idx += 1
        if idx == len(image) or int(dut.weight_load_error.value): break
    dut.flash_valid.value = 0
    assert idx == len(image), f"flash stalled at byte{idx}, error={dut.weight_load_error.value}"

    if not int(dut.weight_load_done.value) and not int(dut.weight_load_error.value):
        await First(RisingEdge(dut.weight_load_done), RisingEdge(dut.weight_load_error), Timer(6, unit="ms"))
    assert int(dut.weight_load_error.value) == 0, "weight boot loader reported CRC/load error"
    assert int(dut.weight_load_done.value) == 1, "weight boot loader did not finish"
    assert int(dut.ddr_write_seen.value) == 1, "weight boot did not write DDR"
    assert int(dut.boot_write_count.value) >= 2503, "weight boot emitted too few DDR write beats"
    for channel, path in WEIGHT_HEX.items():
        expected = _read_weight_hex(path)
        base = WEIGHT_BASE[channel]
        observed = [int(dut.ddr_mem[base + idx].value) for idx in range(26624)]
        assert observed == expected, f"DDR payload mismatch at channel {channel} base {base}"
    assert int(dut.boot_read_count.value) == 2496, "boot must read back all 3 26624B model tiles"
    cover("system.weight_boot_to_ddr")


async def _wait_for_channel_ready(dut, channel: int):
    if not (
        dut.active_channel.value.is_resolvable
        and int(dut.active_channel.value) == channel
        and int(dut.weights_ready.value) == 1
    ):
        await First(RisingEdge(dut.weights_ready), Timer(2, unit="ms"))
    assert (
        dut.active_channel.value.is_resolvable
        and int(dut.active_channel.value) == channel
        and int(dut.weights_ready.value) == 1
    ), f"channel {channel} did not finish DDR weight prefetch"


async def _feed_channel_samples(dut, channel: int, samples: list[int]):
    ready_name = ["eeg_ready", "ecg_ready", "emg_ready"][channel]
    valid_name = ["eeg_valid", "ecg_valid", "emg_valid"][channel]
    sample_name = ["eeg_sample", "ecg_sample", "emg_sample"][channel]
    ready = getattr(dut, ready_name)
    valid = getattr(dut, valid_name)
    sample = getattr(dut, sample_name)

    sent = 0
    await FallingEdge(dut.sys_clk)
    for cycle in range(200000):
        sample.value = samples[sent] & 0xFFFF
        valid.value = 1
        await RisingEdge(dut.sys_clk)
        accepted = int(ready.value)
        await FallingEdge(dut.sys_clk)
        if accepted:
            sent += 1
            if sent == len(samples): break
    valid.value = 0
    getattr(dut, ["eeg_frame_ready","ecg_frame_ready","emg_frame_ready"][channel]).value = 0
    assert sent == 2048, f"channel{channel} sample acceptance stopped at{sent}"


async def _wait_for_cnn_class(dut, channel: int) -> int:
    cnn_done = dut.u_shared_ai.u_shared_cnn.done
    if not (cnn_done.value.is_resolvable and int(cnn_done.value)):
        await First(RisingEdge(cnn_done), Timer(8, unit="ms"))
    assert cnn_done.value.is_resolvable and int(cnn_done.value), (
        f"channel {channel} did not produce a CNN class"
    )
    assert int(dut.active_channel.value) == channel
    return int(dut.u_shared_ai.u_shared_cnn.class_out.value)


@cocotb.test()
async def test_weight_boot_to_ddr_then_replay_stft_cnn_decision_osd(dut):
    """Custom harness: real boot/STFT/CNN arithmetic at direct sample ports."""

    replay = {channel: _read_i16_hex(path, REPLAY_WINDOW) for channel, path in REPLAY_HEX.items()}

    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    await _reset(dut)
    await _boot_weights(dut)

    # Empty-source scheduler must remain idle after verified boot.
    reads_before = int(dut.ai_read_count.value)
    for _ in range(200): await RisingEdge(dut.sys_clk)
    assert int(dut.ai_read_count.value) == reads_before == 0
    assert int(dut.weights_ready.value) == 0

    observed = {}
    for channel in (0, 1, 2):
        # Full frame is already buffered in Python. Advertise ONLY this source
        # until all2048 samples are accepted; no permanent full-frame constants.
        await FallingEdge(dut.sys_clk)
        getattr(dut,["eeg_frame_ready","ecg_frame_ready","emg_frame_ready"][channel]).value = 1
        await _wait_for_channel_ready(dut, channel)
        assert int(dut.ddr_read_seen.value) == 1, "AI prefetch did not read DDR"
        cover("system.ddr_weights_used", channel=channel)

        await _feed_channel_samples(dut, channel, replay[channel])
        observed[channel] = await _wait_for_cnn_class(dut, channel)
        assert observed[channel] == EXPECTED_CLASS[channel], (
            f"channel {channel} class mismatch: "
            f"expected {EXPECTED_CLASS[channel]}, observed {observed[channel]}"
        )
        cover("system.replay_expected_class", channel=channel, observed=observed[channel])

    for _ in range(20):
        await RisingEdge(dut.sys_clk)

    assert int(dut.final_class.value) == 2, "decision layer did not escalate to critical"
    # Honest clinical severity: only ECG AFIB AFL (bit 3) escalates AI severity; EEG sleep & EMG gesture stay Normal.
    assert (int(dut.triggered_sensors.value) & 0b11100) == 0b01000, (
        f"Unexpected AI triggered_sensors mask: 0b{int(dut.triggered_sensors.value):05b}"
    )
    assert dut.osd_r.value.is_resolvable
    assert dut.osd_g.value.is_resolvable
    assert dut.osd_b.value.is_resolvable
    cover("system.decision_to_osd", final_class=int(dut.final_class.value))
