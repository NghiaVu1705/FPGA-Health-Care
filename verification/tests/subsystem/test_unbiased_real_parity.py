"""Bit-exact RTL parity verification of `biomed_ai_subsystem` (STFT + BioTF-MinGRU v5 + Co-Proc & OOD CSRs)
on ALL 90 unbiased held-out real PhysioNet patient vectors (`ml/reports/unbiased_rtl_parity_vectors.npz`).

Runs the complete hardware signal path (`stft_top` Tap-1/Tap-2 -> `cnn_top`/`cnn_engine` ->
`weight_cache` 32 KB -> `ddr3_weight_prefetcher` 832-beat / 26,624 B -> APB3 CSRs) in Verilator + SVA
and asserts 100% bit-exact agreement on ALL 90 vectors (30 EEG + 30 ECG + 30 EMG):
  1. All 48 UINT8 FC1 bottleneck features (`REG_ACCEL_FC1_0..11 (0x0230..0x025C)`)
  2. All 6 signed INT8 logits (`REG_ACCEL_LOGITS_0_3 (0x0208)`, `REG_ACCEL_LOGITS_4_5 (0x020C)`)
  3. Predicted `class_out`, `max_score` (`REG_ACCEL_STATUS (0x0204)`), and `REG_ACCEL_TILE_MODE (0x0260)`
  4. Signal-energy OOD CSR `REG_ACCEL_SIG_ENERGY (0x0224)` (`{raw_mav_counts, spec_ac_mean_q4}`)
  5. Clip/margin OOD CSR `REG_ACCEL_CLIP_STAT (0x0228)` (`{12'd0, top1_top2_margin, adc_rail_count}`)
  6. Exact latency (`256,837` cyc = `5.137 ms` 1-ch EEG/ECG; `246,613` cyc = `4.932 ms` 4-ch EMG)
  7. 26,624 B weight tile streaming IEEE CRC-32 (`REG_ACCEL_WGT_CRC32 (0x0214)`),
     16-byte OOD calibration envelope at `0xF800_E7F0..0xE7FC`, and RO `REG_RAW_BUF_WIN (0x4000..0x5FFF)`
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import Edge, FallingEdge, First, RisingEdge, Timer

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT / "ml") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "ml"))

from common.cnn_reference import cnn_forward  # noqa: E402
from common.weight_image import decode_weight_image, read_hex_image  # noqa: E402
from preprocess.stft_transform import load_roms, spectrogram  # noqa: E402

PARITY_NPZ = PROJECT_ROOT / "ml/reports/unbiased_rtl_parity_vectors.npz"
HAMMING_HEX = PROJECT_ROOT / "rtl/roms/hamming_coeff_rom.hex"
TWIDDLE_HEX = PROJECT_ROOT / "rtl/roms/fft_twiddle_rom.hex"
WEIGHT_HEX = {
    0: ("eeg", 0x0000_0000, PROJECT_ROOT / "rtl/roms/eeg/cnn_weights.hex"),
    1: ("ecg", 0x0001_0000, PROJECT_ROOT / "rtl/roms/ecg/cnn_weights.hex"),
    2: ("emg", 0x0002_0000, PROJECT_ROOT / "rtl/roms/emg/cnn_weights.hex"),
}
CH_NAMES = ("eeg", "ecg", "emg")

APB_BASE = 0xF800_0000
REG_SYS_CTRL = APB_BASE + 0x0004
REG_ACCEL_CTRL = APB_BASE + 0x0200
REG_ACCEL_STATUS = APB_BASE + 0x0204
REG_ACCEL_LOGITS_0_3 = APB_BASE + 0x0208
REG_ACCEL_LOGITS_4_5 = APB_BASE + 0x020C
REG_ACCEL_CYCLES = APB_BASE + 0x0210
REG_ACCEL_WGT_CRC32 = APB_BASE + 0x0214
REG_ACCEL_SIG_ENERGY = APB_BASE + 0x0224
REG_ACCEL_CLIP_STAT = APB_BASE + 0x0228
REG_ACCEL_FC1_0 = APB_BASE + 0x0230
REG_ACCEL_TILE_MODE = APB_BASE + 0x0260
REG_RAW_BUF_WIN_BASE = APB_BASE + 0x4000
REG_OOD_ENV_BASE = APB_BASE + 0xE7F0

EXPECTED_CYCLES = {"eeg": 256837, "ecg": 256837, "emg": 246613}


def _to_int8(b: int) -> int:
    b &= 0xFF
    return b - 256 if (b & 0x80) else b


def _unpack_logits_csr(l03: int, l45: int) -> list[int]:
    return [
        _to_int8((l03 >> 0) & 0xFF),
        _to_int8((l03 >> 8) & 0xFF),
        _to_int8((l03 >> 16) & 0xFF),
        _to_int8((l03 >> 24) & 0xFF),
        _to_int8((l45 >> 0) & 0xFF),
        _to_int8((l45 >> 8) & 0xFF),
    ]


def _pack_256(chunk: bytes) -> int:
    return int.from_bytes(chunk.ljust(32, b"\x00"), "little")


async def _apb_write(dut, addr: int, data: int, pstrb: int = 0xF) -> None:
    await FallingEdge(dut.sys_clk)
    dut.apb_psel.value = 1
    dut.apb_penable.value = 0
    dut.apb_pwrite.value = 1
    dut.apb_paddr.value = addr
    dut.apb_pwdata.value = data & 0xFFFFFFFF
    dut.apb_pstrb.value = pstrb
    await RisingEdge(dut.sys_clk)
    await FallingEdge(dut.sys_clk)
    dut.apb_penable.value = 1
    await RisingEdge(dut.sys_clk)
    assert int(dut.apb_pready.value) == 1 and int(dut.apb_pslverr.value) == 0
    await FallingEdge(dut.sys_clk)
    dut.apb_psel.value = 0
    dut.apb_penable.value = 0
    dut.apb_pwrite.value = 0


async def _apb_read(dut, addr: int) -> int:
    await FallingEdge(dut.sys_clk)
    dut.apb_psel.value = 1
    dut.apb_penable.value = 0
    dut.apb_pwrite.value = 0
    dut.apb_paddr.value = addr
    dut.apb_pwdata.value = 0
    dut.apb_pstrb.value = 0
    await RisingEdge(dut.sys_clk)
    await FallingEdge(dut.sys_clk)
    dut.apb_penable.value = 1
    await RisingEdge(dut.sys_clk)
    assert int(dut.apb_pready.value) == 1 and int(dut.apb_pslverr.value) == 0
    val = int(dut.apb_prdata.value) & 0xFFFFFFFF
    await FallingEdge(dut.sys_clk)
    dut.apb_psel.value = 0
    dut.apb_penable.value = 0
    return val


async def _drive_stft_roms(dut, hamming: list[int], twiddle: list[int]) -> None:
    """Event-driven 1-cycle sync ROM models (zero VPI overhead during 256k-cycle CNN)."""

    async def _ham_loop() -> None:
        a = dut.hamming_rom_addr
        d = dut.hamming_rom_data
        while True:
            await Edge(a)
            await RisingEdge(dut.sys_clk)
            d.value = hamming[int(a.value) & 0x3F] if a.value.is_resolvable else 0

    async def _tw_loop() -> None:
        a = dut.twiddle_rom_addr
        d = dut.twiddle_rom_data
        while True:
            await Edge(a)
            await RisingEdge(dut.sys_clk)
            d.value = twiddle[int(a.value) & 0x1F] if a.value.is_resolvable else 0

    cocotb.start_soon(_ham_loop())
    cocotb.start_soon(_tw_loop())
    await RisingEdge(dut.sys_clk)
    dut.hamming_rom_data.value = hamming[0]
    dut.twiddle_rom_data.value = twiddle[0]


async def _drive_ddr_responder(dut, mem_by_base: dict[int, bytes]) -> None:
    """Event-driven 1-cycle DDR3 native read responder (zero idle polling)."""
    cmd_en = dut.ddr_cmd_en
    ddr_addr = dut.ddr_addr
    rd_data = dut.ddr_rd_data
    rd_valid = dut.ddr_rd_data_valid
    rd_end = dut.ddr_rd_data_end

    dut.ddr_cmd_ready.value = 1
    rd_data.value = 0
    rd_valid.value = 0
    rd_end.value = 0

    while True:
        if not (cmd_en.value.is_resolvable and int(cmd_en.value)):
            await RisingEdge(cmd_en)
        await RisingEdge(dut.sys_clk)
        if cmd_en.value.is_resolvable and int(cmd_en.value):
            addr = int(ddr_addr.value)
            base = (addr // 0x10000) * 0x10000
            off = addr - base
            buf = mem_by_base.get(base, b"")
            chunk = buf[off : off + 32] if off < len(buf) else b""
            await FallingEdge(dut.sys_clk)
            rd_data.value = _pack_256(chunk)
            rd_valid.value = 1
            rd_end.value = 1
            await RisingEdge(dut.sys_clk)
            await FallingEdge(dut.sys_clk)
            rd_valid.value = 0
            rd_end.value = 0


async def _reset(dut) -> None:
    dut.rst_n.value = 0
    for sig_name in (
        "eeg_sample", "eeg_valid", "eeg_frame_ready",
        "ecg_sample", "ecg_valid", "ecg_frame_ready",
        "emg_sample", "emg_valid", "emg_frame_ready",
        "vitals_updated", "acquisition_flush", "timestamp_now",
        "eeg_epoch", "ecg_epoch", "emg_epoch",
        "eeg_frame_id", "ecg_frame_id", "emg_frame_id",
        "eeg_frame_timestamp", "ecg_frame_timestamp", "emg_frame_timestamp",
        "eeg_discontinuity", "ecg_discontinuity", "emg_discontinuity",
        "spo2_timestamp", "temp_timestamp",
        "expected_eeg_crc", "expected_ecg_crc", "expected_emg_crc",
        "expected_model_crc_valid",
        "apb_psel", "apb_penable", "apb_pwrite", "apb_paddr", "apb_pwdata", "apb_pstrb",
        "csr_mode_replay", "csr_replay_case", "csr_ddr_bridge_err",
        "csr_sensor_overflow_err", "csr_vitals_invalid", "csr_btn_status",
        "csr_mode_epoch", "csr_eeg_queue_stat", "csr_ecg_queue_stat",
        "csr_emg_queue_stat", "csr_proto_err_cnt",
    ):
        getattr(dut, sig_name).value = 0
    dut.spo2_raw.value = 98
    dut.temp_raw.value = 73
    dut.spo2_valid.value = 1
    dut.temp_valid.value = 1
    dut.ddr_calib_ok.value = 1
    dut.csr_ddr_calib_sys.value = 1
    dut.csr_boot_run_enable.value = 1

    for _ in range(8):
        await RisingEdge(dut.sys_clk)
    await FallingEdge(dut.sys_clk)
    dut.rst_n.value = 1
    for _ in range(4):
        await RisingEdge(dut.sys_clk)


@cocotb.test()
async def test_unbiased_real_parity_all_90_vectors(dut):
    """Prove 90/90 bit-exact RTL parity on real held-out PhysioNet patient vectors + OOD CSRs."""
    assert PARITY_NPZ.is_file(), f"Missing unbiased parity vector archive: {PARITY_NPZ}"
    npz = np.load(PARITY_NPZ, allow_pickle=False)

    hamming, twiddle = load_roms(HAMMING_HEX, TWIDDLE_HEX)
    tiles_by_ch: dict[int, bytes] = {}
    params_by_ch = {}
    mem_by_base: dict[int, bytes] = {}
    for ch, (mod, base, path) in WEIGHT_HEX.items():
        raw_tile = read_hex_image(path)
        tile_b = bytes(raw_tile)
        tiles_by_ch[ch] = tile_b
        params_by_ch[ch] = decode_weight_image(raw_tile, n_classes=6)
        mem_by_base[base] = tile_b

    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_stft_roms(dut, hamming, twiddle))
    cocotb.start_soon(_drive_ddr_responder(dut, mem_by_base))
    await _reset(dut)

    # Switch to SW mode (AUTO_SCHED_EN = 0) so each modality's 26,624 B tile is prefetched ONCE
    # and reused across all 30 real patient vectors for that modality.
    await _apb_write(dut, REG_SYS_CTRL, 0x0000_0000)

    total_checked = 0
    per_mod_exact = {}
    per_mod_correct = {}
    per_mod_cycles = {}

    for ch in (0, 1, 2):
        mod = CH_NAMES[ch]
        tile_b = tiles_by_ch[ch]
        expected_crc = zlib.crc32(tile_b) & 0xFFFFFFFF

        # Prefetch 26,624 B tile via 832-beat DDR3 prefetcher + verify streaming CRC-32 & OOD envelope
        await _apb_write(dut, REG_ACCEL_CTRL, (ch << 1) | 0x10)  # CRC_RESET
        await _apb_write(dut, REG_ACCEL_CTRL, (ch << 1) | 0x08)  # LOAD_WEIGHT_DDR
        # Wait for SW_WGT_READY (832 beats * ~35 cycles ~= 29k cycles = 290 us @ 100 MHz sim clk)
        await Timer(360, unit="us")
        for _ in range(100):
            st = await _apb_read(dut, REG_ACCEL_STATUS)
            if (st & 0x4) and not (st & 0x8):
                break
            await Timer(20, unit="us")
        else:
            raise AssertionError(f"{mod}: DDR3 26,624 B weight prefetch timed out")

        hw_crc = await _apb_read(dut, REG_ACCEL_WGT_CRC32)
        assert hw_crc == expected_crc, f"{mod}: HW CRC32 0x{hw_crc:08x} != 0x{expected_crc:08x}"

        # Readback 16-byte OOD envelope at 0xF800_E7F0..0xE7FC
        ood_words = [await _apb_read(dut, REG_OOD_ENV_BASE + 4 * w) for w in range(4)]
        assert struct.pack("<4I", *ood_words) == tile_b[26608:26624], f"{mod}: OOD envelope readback mismatch"

        x_arr = np.asarray(npz[f"{mod}_x"], dtype=np.int16)
        spec_arr = np.asarray(npz[f"{mod}_spec"], dtype=np.uint8)
        exp_fc1_arr = np.asarray(npz[f"{mod}_expected_fc1"], dtype=np.uint8)
        exp_logits_arr = np.asarray(npz[f"{mod}_expected_logits"], dtype=np.int8)
        exp_class_arr = np.asarray(npz[f"{mod}_expected_class"], dtype=np.uint8)
        exp_margin_arr = np.asarray(npz[f"{mod}_expected_margin"], dtype=np.uint8)
        exp_sig_e_arr = np.asarray(npz[f"{mod}_expected_sig_energy"], dtype=np.uint32)
        exp_clip_arr = np.asarray(npz[f"{mod}_expected_clip_stat"], dtype=np.uint32)
        exp_tile_mode = int(np.asarray(npz[f"{mod}_tile_mode_flags"]).item()) & 0xFF
        y_true_arr = np.asarray(npz[f"{mod}_y_true"], dtype=np.uint8)

        n_vec = len(x_arr)
        assert n_vec == 30, f"{mod}: expected 30 held-out vectors, got {n_vec}"

        sample_sig = getattr(dut, f"{mod}_sample")
        valid_sig = getattr(dut, f"{mod}_valid")
        ready_sig = getattr(dut, f"{mod}_ready")
        fready_sig = getattr(dut, f"{mod}_frame_ready")

        mod_exact = 0
        mod_correct = 0
        mod_cycles = set()

        for idx in range(n_vec):
            x_vec = x_arr[idx]
            exp_spec = spec_arr[idx]
            exp_fc1 = [int(v) for v in exp_fc1_arr[idx]]
            exp_logits = [int(v) for v in exp_logits_arr[idx]]
            exp_cls = int(exp_class_arr[idx])
            exp_max = exp_logits[exp_cls]
            exp_margin = int(exp_margin_arr[idx])
            exp_sig_e = int(exp_sig_e_arr[idx])
            exp_clip = int(exp_clip_arr[idx])

            # Cross-check NPZ expectations against live Python reference on first vector per modality
            if idx == 0:
                sp_ref = spectrogram(x_vec, hamming, twiddle)
                assert np.array_equal(np.asarray(sp_ref, dtype=np.uint8), exp_spec)
                ref = cnn_forward(sp_ref, params_by_ch[ch], raw_samples=x_vec)
                assert [int(v) for v in ref["fc1"]] == exp_fc1
                assert [int(v) for v in ref["logits"]] == exp_logits
                assert int(ref["class"]) == exp_cls
                assert int(ref["top1_top2_margin"]) == exp_margin

            # Assert frame_ready and launch SW inference
            await FallingEdge(dut.sys_clk)
            fready_sig.value = 1
            await _apb_write(dut, REG_ACCEL_CTRL, (ch << 1) | 0x01)

            if int(ready_sig.value) == 0:
                await First(RisingEdge(ready_sig), Timer(50, unit="us"))
            assert int(ready_sig.value) == 1, f"{mod}[{idx}]: {mod}_ready did not assert"

            # Stream all 2,048 signed INT16 samples
            for s in x_vec:
                await FallingEdge(dut.sys_clk)
                sample_sig.value = int(s) & 0xFFFF
                valid_sig.value = 1
                await RisingEdge(dut.sys_clk)
                assert int(ready_sig.value) == 1
            await FallingEdge(dut.sys_clk)
            valid_sig.value = 0
            fready_sig.value = 0

            # Event-driven wait for result_valid (~246,613 4-ch or ~256,837 1-ch CNN + ~12k STFT cycles)
            if int(dut.result_valid.value) == 0:
                await First(RisingEdge(dut.result_valid), Timer(10, unit="ms"))
            assert int(dut.result_valid.value) == 1, f"{mod}[{idx}]: inference timed out"
            await RisingEdge(dut.sys_clk)

            # Read ALL inference + co-processor + OOD CSRs over APB3
            accel_st = await _apb_read(dut, REG_ACCEL_STATUS)
            l03 = await _apb_read(dut, REG_ACCEL_LOGITS_0_3)
            l45 = await _apb_read(dut, REG_ACCEL_LOGITS_4_5)
            cyc = await _apb_read(dut, REG_ACCEL_CYCLES)
            sig_e = await _apb_read(dut, REG_ACCEL_SIG_ENERGY)
            clip_s = await _apb_read(dut, REG_ACCEL_CLIP_STAT)
            tile_m = await _apb_read(dut, REG_ACCEL_TILE_MODE)
            rtl_fc1 = []
            for fc1_w in range(12):
                w = await _apb_read(dut, REG_ACCEL_FC1_0 + fc1_w * 4)
                rtl_fc1.extend(((w >> 0) & 0xFF, (w >> 8) & 0xFF, (w >> 16) & 0xFF, (w >> 24) & 0xFF))

            # Verify RO raw waveform buffer window (0x4000..0x5FFF) when idle
            if idx == 0:
                for sample_idx in range(2048):
                    rw = await _apb_read(dut, REG_RAW_BUF_WIN_BASE + sample_idx * 4)
                    exp_se = int(x_vec[sample_idx]) & 0xFFFFFFFF
                    assert rw == exp_se, f"{mod}[0] RAW_BUF_WIN[{sample_idx}] mismatch: rtl=0x{rw:08x} exp=0x{exp_se:08x}"
            else:
                for sample_idx in (0, 511, 1024, 2047):
                    rw = await _apb_read(dut, REG_RAW_BUF_WIN_BASE + sample_idx * 4)
                    exp_se = int(x_vec[sample_idx]) & 0xFFFFFFFF
                    assert rw == exp_se, f"{mod}[{idx}] RAW_BUF_WIN[{sample_idx}] mismatch: rtl=0x{rw:08x} exp=0x{exp_se:08x}"

            rtl_logits = _unpack_logits_csr(l03, l45)
            rtl_cls = (accel_st >> 8) & 0x7
            rtl_max = _to_int8((accel_st >> 11) & 0xFF)
            rtl_margin = (clip_s >> 12) & 0xFF

            assert (accel_st & 0x2) != 0, f"{mod}[{idx}]: SW_ACCEL_DONE not set"
            assert (accel_st & 0x70) == 0, f"{mod}[{idx}]: unexpected accel error bits in 0x{accel_st:08x}"
            assert rtl_fc1 == exp_fc1, f"{mod}[{idx}] FC1[48] mismatch"
            assert tile_m == exp_tile_mode, f"{mod}[{idx}] REG_ACCEL_TILE_MODE (0x0260) mismatch: rtl=0x{tile_m:02x} exp=0x{exp_tile_mode:02x}"
            assert cyc == EXPECTED_CYCLES[mod], f"{mod}[{idx}] cycle_count {cyc} != {EXPECTED_CYCLES[mod]}"
            assert rtl_logits == exp_logits, f"{mod}[{idx}] LOGITS mismatch: rtl={rtl_logits} exp={exp_logits}"
            assert rtl_cls == exp_cls, f"{mod}[{idx}] CLASS mismatch: rtl={rtl_cls} exp={exp_cls}"
            assert rtl_max == exp_max, f"{mod}[{idx}] MAX_SCORE mismatch: rtl={rtl_max} exp={exp_max}"
            assert sig_e == exp_sig_e, f"{mod}[{idx}] REG_ACCEL_SIG_ENERGY (0x0224) mismatch: rtl=0x{sig_e:08x} exp=0x{exp_sig_e:08x}"
            assert clip_s == exp_clip, f"{mod}[{idx}] REG_ACCEL_CLIP_STAT (0x0228) mismatch: rtl=0x{clip_s:08x} exp=0x{exp_clip:08x}"
            assert rtl_margin == exp_margin, f"{mod}[{idx}] MARGIN mismatch: rtl={rtl_margin} exp={exp_margin}"

            mod_cycles.add(cyc)
            mod_exact += 1
            total_checked += 1
            if rtl_cls == int(y_true_arr[idx]):
                mod_correct += 1

        per_mod_exact[mod] = mod_exact
        per_mod_correct[mod] = mod_correct
        per_mod_cycles[mod] = sorted(mod_cycles)
        dut._log.info(
            "UNBIASED REAL PARITY %s: %d/30 bit-exact (fc1[48]+logits+class+margin+0x0224+0x0228+0x0260+raw_win), "
            "cycles=%s (%.3f ms @ 50MHz), label_acc=%d/30 (%.1f%%)",
            mod.upper(), mod_exact, per_mod_cycles[mod],
            per_mod_cycles[mod][0] / 50000.0, mod_correct, 100.0 * mod_correct / 30.0,
        )

    assert total_checked == 90, f"Expected 90 vectors, checked {total_checked}"
    dut._log.info(
        "ALL 90/90 UNBIASED REAL PATIENT PARITY PASS: EEG=%d/30 ECG=%d/30 EMG=%d/30 "
        "cycles=%s label_correct=%s",
        per_mod_exact["eeg"], per_mod_exact["ecg"], per_mod_exact["emg"],
        per_mod_cycles, per_mod_correct,
    )
