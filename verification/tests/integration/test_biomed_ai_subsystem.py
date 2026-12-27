from pathlib import Path
import math

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge

from coverage.functional_coverage import cover


PROJECT_ROOT = Path(__file__).resolve().parents[3]
HAMMING_HEX = PROJECT_ROOT / "rtl/roms/hamming_coeff_rom.hex"
TWIDDLE_HEX = PROJECT_ROOT / "rtl/roms/fft_twiddle_rom.hex"
EEG_WEIGHTS_HEX = PROJECT_ROOT / "rtl/roms/eeg/cnn_weights.hex"
ECG_WEIGHTS_HEX = PROJECT_ROOT / "rtl/roms/ecg/cnn_weights.hex"
EMG_WEIGHTS_HEX = PROJECT_ROOT / "rtl/roms/emg/cnn_weights.hex"


def _read_hex(path, pad_to=None):
    values = [int(line.strip(), 16) for line in path.read_text().splitlines() if line.strip()]
    if pad_to is not None and len(values) < pad_to:
        values += [0] * (pad_to - len(values))
    return values


def _pack_256(payload):
    value = 0
    for idx, byte in enumerate(payload):
        value |= (byte & 0xFF) << (idx * 8)
    return value


async def _reset(dut, *, ddr_calib_ok=1, frame_ready=(1, 1, 1)):
    dut.rst_n.value = 0
    dut.eeg_sample.value = 0
    dut.eeg_valid.value = 0
    dut.eeg_frame_ready.value = frame_ready[0]
    dut.ecg_sample.value = 0
    dut.ecg_valid.value = 0
    dut.ecg_frame_ready.value = frame_ready[1]
    dut.emg_sample.value = 0
    dut.emg_valid.value = 0
    dut.emg_frame_ready.value = frame_ready[2]
    dut.spo2_raw.value = 98
    dut.temp_raw.value = 37
    dut.vitals_updated.value = 0
    dut.ddr_calib_ok.value = ddr_calib_ok  # Configure before reset releases/reservation.
    dut.hamming_rom_data.value = 0
    dut.twiddle_rom_data.value = 0
    dut.ddr_cmd_ready.value = ddr_calib_ok
    dut.ddr_rd_data.value = 0
    dut.ddr_rd_data_valid.value = 0
    dut.ddr_rd_data_end.value = 0
    dut.apb_psel.value = 0
    dut.apb_penable.value = 0
    dut.apb_pwrite.value = 0
    dut.apb_paddr.value = 0
    dut.apb_pwdata.value = 0
    dut.apb_pstrb.value = 0
    for _ in range(8):
        await RisingEdge(dut.sys_clk)
    dut.rst_n.value = 1
    for _ in range(4):
        await RisingEdge(dut.sys_clk)


async def _drive_roms(dut, hamming, twiddle):
    while True:
        await RisingEdge(dut.sys_clk)
        h_addr = dut.hamming_rom_addr.value
        t_addr = dut.twiddle_rom_addr.value
        dut.hamming_rom_data.value = hamming[int(h_addr) & 0x3F] if h_addr.is_resolvable else 0
        dut.twiddle_rom_data.value = twiddle[int(t_addr) & 0x1F] if t_addr.is_resolvable else 0


async def _drive_ddr_reads(dut, memories):
    pending = []
    while True:
        await RisingEdge(dut.sys_clk)

        if dut.ddr_cmd_en.value.is_resolvable and int(dut.ddr_cmd_en.value):
            addr = int(dut.ddr_addr.value)
            base = max((candidate for candidate in memories if candidate <= addr), default=0)
            offset = addr - base
            payload = memories.get(base, [0] * 26624)[offset : offset + 32]
            payload += [0] * (32 - len(payload))
            pending.append(payload)

        if pending:
            dut.ddr_rd_data.value = _pack_256(pending.pop(0))
            dut.ddr_rd_data_valid.value = 1
            dut.ddr_rd_data_end.value = 1
        else:
            dut.ddr_rd_data_valid.value = 0
            dut.ddr_rd_data_end.value = 0


async def _wait_for(dut, predicate, limit, message):
    for _ in range(limit):
        await RisingEdge(dut.sys_clk)
        if predicate():
            return
    raise AssertionError(message)


@cocotb.test()
async def test_shared_ai_prefetches_weights_and_runs_one_eeg_slot(dut):
    hamming = _read_hex(HAMMING_HEX)
    twiddle = _read_hex(TWIDDLE_HEX)
    memories = {
        0: _read_hex(EEG_WEIGHTS_HEX, 26624),
        0x10000: _read_hex(ECG_WEIGHTS_HEX, 26624),
        0x20000: _read_hex(EMG_WEIGHTS_HEX, 26624),
    }

    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_roms(dut, hamming, twiddle))
    cocotb.start_soon(_drive_ddr_reads(dut, memories))
    await _reset(dut)

    await _wait_for(
        dut,
        lambda: int(dut.weights_ready.value) == 1 and int(dut.active_channel.value) == 0,
        60000,
        "Shared AI did not finish EEG weight prefetch",
    )
    assert int(dut.weight_prefetch_error.value) == 0
    cover("shared_ai.weight_prefetch")

    dut.vitals_updated.value = 1
    await RisingEdge(dut.sys_clk)
    dut.vitals_updated.value = 0

    samples = [
        int(round(12000.0 * math.sin(2.0 * math.pi * 8.0 * idx / 64.0)))
        for idx in range(2048)
    ]
    sent = 0
    while sent < len(samples):
        await RisingEdge(dut.sys_clk)
        if int(dut.eeg_ready.value):
            dut.eeg_sample.value = samples[sent] & 0xFFFF
            dut.eeg_valid.value = 1
            sent += 1
        else:
            dut.eeg_valid.value = 0
    await RisingEdge(dut.sys_clk)
    dut.eeg_valid.value = 0

    observed_cache_read = False
    observed_cnn_done = False
    for _ in range(360000):
        await RisingEdge(dut.sys_clk)
        if (
            not observed_cache_read
            and dut.u_shared_cnn.wgt_rd_en.value.is_resolvable
            and int(dut.u_shared_cnn.wgt_rd_en.value) == 1
            and dut.u_shared_cnn.wgt_rd_addr.value.is_resolvable
            and int(dut.u_shared_cnn.wgt_rd_addr.value) >= 100
        ):
            observed_cache_read = True
            cover("shared_ai.cache_to_cnn")
        if dut.u_shared_cnn.done.value.is_resolvable and int(dut.u_shared_cnn.done.value):
            observed_cnn_done = True
        if observed_cnn_done and int(dut.active_channel.value) == 1:
            break

    assert observed_cache_read, "Shared CNN did not read weights from the 26,624 B local cache tile"
    assert observed_cnn_done, "Shared CNN did not produce done pulse for EEG slot"
    assert int(dut.active_channel.value) == 1, "Scheduler did not advance from EEG to ECG"
    cover("shared_ai.channel_advance")

    assert dut.final_class.value.is_resolvable
    assert dut.triggered_sensors.value.is_resolvable
    assert dut.confidence.value.is_resolvable
    cover("shared_ai.decision_update", final_class=int(dut.final_class.value))


@cocotb.test()
async def test_fallback_drains_without_ddr_calib(dut):
    """Legacy testcase name retained: unavailable DDR now leaves AI idle.

    Waveform/replay acquisition is separate from the AI consumer. Even complete
    frames and asserted sample valid cannot authorize a reservation before DDR
    is ready. Calibration starts LOW, rather than dropping after a reservation.
    """
    hamming = _read_hex(HAMMING_HEX)
    twiddle = _read_hex(TWIDDLE_HEX)

    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_roms(dut, hamming, twiddle))
    # No DDR response driver: initial unavailable calibration must not issue IO.
    await _reset(dut, ddr_calib_ok=0)
    dut.eeg_valid.value = 1
    dut.ecg_valid.value = 1
    dut.emg_valid.value = 1
    for _ in range(4000):
        await RisingEdge(dut.sys_clk)
        assert not int(dut.eeg_ready.value) and not int(dut.ecg_ready.value) and not int(dut.emg_ready.value)
        assert not int(dut.eeg_reserve.value) and not int(dut.ecg_reserve.value) and not int(dut.emg_reserve.value)
        assert not int(dut.ddr_cmd_en.value) and not int(dut.weights_ready.value)
        assert not int(dut.sample_fire.value) and int(dut.sample_count.value) == 0
        assert not int(dut.result_valid.value) and not int(dut.weight_prefetch_error.value)
        assert not int(dut.cnn_timeout_error.value) and not int(dut.calib_lost.value)


@cocotb.test()
async def test_scheduler_skips_incomplete_channel_frames(dut):
    """An incomplete slow channel must not monopolize the shared accelerator."""
    hamming = _read_hex(HAMMING_HEX)
    twiddle = _read_hex(TWIDDLE_HEX)
    memories = {
        0: _read_hex(EEG_WEIGHTS_HEX, 26624),
        0x10000: _read_hex(ECG_WEIGHTS_HEX, 26624),
        0x20000: _read_hex(EMG_WEIGHTS_HEX, 26624),
    }

    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_roms(dut, hamming, twiddle))
    cocotb.start_soon(_drive_ddr_reads(dut, memories))
    # Ready mask must be present before the first released edge can reserve.
    await _reset(dut, frame_ready=(0, 1, 0))

    await _wait_for(
        dut,
        lambda: int(dut.active_channel.value) == 1 and int(dut.ecg_ready.value) == 1,
        60000,
        "scheduler waited on incomplete EEG instead of selecting complete ECG",
    )
    assert int(dut.eeg_ready.value) == 0
    cover("shared_ai.skip_incomplete_frame")
