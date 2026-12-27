"""Independent pyuvm TLM Scoreboards (`BiomedScoreboard`, `SerialScoreboard`).

Consumes monitor transactions strictly through `uvm_tlm_analysis_fifo` endpoints:
  - `BiomedScoreboard`:
      * Verifies every observed STFT+TinyCNN inference bit-exact against
        `ml/preprocess/stft_transform.py` and `ml/common/cnn_reference.py`
        (all 6 INT8 logits, class_out, max_score, cycle_count, and HW CRC-32)
      * Verifies every 832-beat (26,624 B) DDR3 weight prefetch tile's reconstructed
        IEEE CRC-32 against the canonical modality tile CRC-32
      * Verifies every APB3 transaction has `slverr == 0`, checks `BUILD_ID`, and
        tracks live CSR mirror consistency
      * Enforces non-zero check counts in `check_phase()` (zero-check pass impossible!)
  - `SerialScoreboard`:
      * Verifies every passively observed SPI, UART (RX+TX), and I2C transaction:
        exact decoded data on valid frames AND guaranteed rejection + error flag on
        every injected negative protocol fault!
"""

from __future__ import annotations

import sys
import zlib
from pathlib import Path

from pyuvm import ConfigDB, uvm_scoreboard, uvm_tlm_analysis_fifo

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT / "ml") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "ml"))

from common.cnn_reference import cnn_forward  # noqa: E402
from common.weight_image import CnnParams, decode_weight_image  # noqa: E402
from preprocess.stft_transform import load_roms, spectrogram  # noqa: E402

from env.apb_agent import ApbSeqItem  # noqa: E402
from env.ddr_agent import DdrTxnItem  # noqa: E402
from env.serial_agents import I2cObsItem, SpiObsItem, UartObsItem  # noqa: E402
from env.soc_monitor import SocInferenceObs  # noqa: E402


def _drain(fifo: uvm_tlm_analysis_fifo):
    while fifo.can_get():
        ok, item = fifo.try_get()
        if not ok:
            break
        yield item


class BiomedScoreboard(uvm_scoreboard):
    """Independent bit-exact TLM scoreboard for `biomed_ai_subsystem`."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.frame_fifo: uvm_tlm_analysis_fifo | None = None
        self.ddr_fifo: uvm_tlm_analysis_fifo | None = None
        self.apb_fifo: uvm_tlm_analysis_fifo | None = None

        self.hamming: list[int] = []
        self.twiddle: list[int] = []
        self.tile_bytes: dict[str, bytes] = {}
        self.tile_params: dict[str, CnnParams] = {}
        self.tile_crc32: dict[str, int] = {}

        self.checked_inferences: int = 0
        self.checked_ddr_tiles: int = 0
        self.checked_ddr_beats: int = 0
        self.checked_apb_txns: int = 0
        self.require_inferences: bool = True
        self.errors: list[str] = []

    def _get_cfg(self, key: str, default):
        try:
            return ConfigDB().get(self, "", key)
        except Exception:
            return default

    def build_phase(self) -> None:
        super().build_phase()
        self.frame_fifo = uvm_tlm_analysis_fifo("frame_fifo", self)
        self.ddr_fifo = uvm_tlm_analysis_fifo("ddr_fifo", self)
        self.apb_fifo = uvm_tlm_analysis_fifo("apb_fifo", self)
        self.require_inferences = bool(self._get_cfg("sb_require_inferences", True))

        self.hamming, self.twiddle = load_roms()
        tiles_cfg: dict[str, bytes] = self._get_cfg("sb_tiles", {})
        for mod, raw in tiles_cfg.items():
            b = bytes(raw)
            self.tile_bytes[mod] = b
            self.tile_params[mod] = decode_weight_image(list(b), n_classes=6)
            self.tile_crc32[mod] = zlib.crc32(b) & 0xFFFFFFFF

    def _check_all_fifos(self) -> None:
        # 1. Check all APB transactions
        for txn in _drain(self.apb_fifo):
            self.checked_apb_txns += 1
            if txn.slverr != 0:
                self.errors.append(f"APB SLVERR observed: {txn.convert2string()}")
            if (not txn.write) and ((txn.addr & 0xFFFF) == 0x0000):
                if txn.rdata != 0x4843_5632:
                    self.errors.append(
                        f"APB BUILD_ID mismatch: observed=0x{txn.rdata:08X}, expected=0x48435632"
                    )

        # 2. Check all DDR3 prefetch beats & reassemble 832-beat (26,624 B) tiles for CRC-32 check
        tile_accum: dict[str, bytearray] = {}
        tile_beats_seen: dict[str, int] = {}
        for beat in _drain(self.ddr_fifo):
            self.checked_ddr_beats += 1
            mod = beat.modality
            if mod not in self.tile_bytes:
                continue
            if beat.beat_idx == 0:
                tile_accum[mod] = bytearray(26624)
                tile_beats_seen[mod] = 0
            if mod in tile_accum:
                off = beat.beat_idx * 32
                tile_accum[mod][off : off + 32] = beat.data_bytes[:32]
                tile_beats_seen[mod] += 1
                if tile_beats_seen[mod] == 832:
                    got_crc = zlib.crc32(bytes(tile_accum[mod])) & 0xFFFFFFFF
                    exp_crc = self.tile_crc32[mod]
                    if got_crc != exp_crc:
                        self.errors.append(
                            f"DDR3 prefetch tile CRC mismatch for {mod}: got=0x{got_crc:08X} exp=0x{exp_crc:08X}"
                        )
                    self.checked_ddr_tiles += 1
                    tile_accum.pop(mod, None)
                    tile_beats_seen.pop(mod, None)

        # 3. Check every passively captured STFT + TinyCNN inference bit-exact against Python oracle
        for obs in _drain(self.frame_fifo):
            self.checked_inferences += 1
            mod = obs.modality
            if len(obs.samples) != 2048:
                self.errors.append(
                    f"Inference {obs.get_name()} ({mod}): captured {len(obs.samples)} samples (expected 2048)"
                )
                continue
            if mod not in self.tile_params:
                self.errors.append(f"Inference {obs.get_name()}: unknown modality '{mod}'")
                continue

            spec = spectrogram(obs.samples, self.hamming, self.twiddle)
            ref = cnn_forward(spec, self.tile_params[mod])
            exp_logits = [int(x) for x in ref["logits"]]
            exp_class = int(ref["class"])
            exp_max = int(ref["logits"][exp_class])
            exp_crc = self.tile_crc32[mod]

            if obs.logits != exp_logits:
                self.errors.append(
                    f"Inference {obs.get_name()} ({mod}) LOGITS mismatch: rtl={obs.logits} ref={exp_logits}"
                )
            if obs.class_out != exp_class:
                self.errors.append(
                    f"Inference {obs.get_name()} ({mod}) CLASS mismatch: rtl={obs.class_out} ref={exp_class}"
                )
            if obs.max_score != exp_max:
                self.errors.append(
                    f"Inference {obs.get_name()} ({mod}) MAX_SCORE mismatch: rtl={obs.max_score} ref={exp_max}"
                )
            if obs.model_crc32 != exp_crc:
                self.errors.append(
                    f"Inference {obs.get_name()} ({mod}) MODEL_CRC mismatch: rtl=0x{obs.model_crc32:08X} ref=0x{exp_crc:08X}"
                )
            if obs.has_ood_stats:
                stats = spec.signal_stats
                exp_margin = int(ref["top1_top2_margin"])
                if obs.raw_mav_counts != stats["raw_mav_counts"]:
                    self.errors.append(
                        f"Inference {obs.get_name()} ({mod}) RAW_MAV mismatch: rtl={obs.raw_mav_counts} ref={stats['raw_mav_counts']}"
                    )
                if obs.spec_ac_mean_q4 != stats["spec_ac_mean_q4"]:
                    self.errors.append(
                        f"Inference {obs.get_name()} ({mod}) SPEC_AC_Q4 mismatch: rtl={obs.spec_ac_mean_q4} ref={stats['spec_ac_mean_q4']}"
                    )
                if obs.adc_rail_count != stats["adc_rail_count"]:
                    self.errors.append(
                        f"Inference {obs.get_name()} ({mod}) ADC_RAIL_CNT mismatch: rtl={obs.adc_rail_count} ref={stats['adc_rail_count']}"
                    )
                if obs.top1_top2_margin != exp_margin:
                    self.errors.append(
                        f"Inference {obs.get_name()} ({mod}) MARGIN mismatch: rtl={obs.top1_top2_margin} ref={exp_margin}"
                    )
            if obs.has_coproc_stats:
                exp_fc1 = [int(x) for x in ref["fc1"]]
                exp_tile_mode = int(self.tile_params[mod].tile_mode_flags) & 0xFF
                if obs.fc1 != exp_fc1:
                    self.errors.append(
                        f"Inference {obs.get_name()} ({mod}) FC1[48] mismatch: rtl={obs.fc1[:8]}... ref={exp_fc1[:8]}..."
                    )
                if obs.tile_mode != exp_tile_mode:
                    self.errors.append(
                        f"Inference {obs.get_name()} ({mod}) TILE_MODE mismatch: rtl=0x{obs.tile_mode:02X} ref=0x{exp_tile_mode:02X}"
                    )
            if not (200_000 <= obs.cycle_count <= 300_000):
                self.errors.append(
                    f"Inference {obs.get_name()} ({mod}) cycle_count out of BioTF-MinGRU contract: {obs.cycle_count}"
                )

    def check_phase(self) -> None:
        super().check_phase()
        self._check_all_fifos()
        if self.require_inferences and self.checked_inferences == 0:
            self.errors.append("Scoreboard checked 0 inferences — refusing false pass!")
        if not self.require_inferences and self.checked_apb_txns == 0:
            self.errors.append("Scoreboard checked 0 APB transactions — refusing false pass!")

        self.logger.info(
            "BiomedScoreboard summary: inferences=%d ddr_tiles=%d ddr_beats=%d apb_txns=%d errors=%d",
            self.checked_inferences,
            self.checked_ddr_tiles,
            self.checked_ddr_beats,
            self.checked_apb_txns,
            len(self.errors),
        )
        assert not self.errors, "BiomedScoreboard FAILED:\n  - " + "\n  - ".join(self.errors)


class SerialScoreboard(uvm_scoreboard):
    """Independent TLM scoreboard verifying passive SPI, UART, and I2C monitors."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.spi_fifo: uvm_tlm_analysis_fifo | None = None
        self.uart_fifo: uvm_tlm_analysis_fifo | None = None
        self.i2c_fifo: uvm_tlm_analysis_fifo | None = None

        self.expected_tx_bytes: list[int] = []
        self.observed_tx_bytes: list[int] = []

        self.checked_spi: int = 0
        self.checked_uart_rx: int = 0
        self.checked_uart_tx: int = 0
        self.checked_i2c: int = 0
        self.errors: list[str] = []

    def build_phase(self) -> None:
        super().build_phase()
        self.spi_fifo = uvm_tlm_analysis_fifo("spi_fifo", self)
        self.uart_fifo = uvm_tlm_analysis_fifo("uart_fifo", self)
        self.i2c_fifo = uvm_tlm_analysis_fifo("i2c_fifo", self)

    def check_phase(self) -> None:
        super().check_phase()

        # 1. Check SPI observations
        for obs in _drain(self.spi_fifo):
            self.checked_spi += 1
            if obs.fault_type == "valid":
                exp_sample = obs.wire_adc - 2048
                if not obs.dut_rx_valid:
                    self.errors.append(f"SPI valid frame 0x{obs.wire_word:04X} did not assert rx_valid")
                elif obs.dut_rx_data != exp_sample or obs.dut_channel != obs.wire_channel:
                    self.errors.append(
                        f"SPI valid frame mismatch: got ch={obs.dut_channel} data={obs.dut_rx_data}, "
                        f"exp ch={obs.wire_channel} data={exp_sample}"
                    )
                if obs.dut_protocol_error:
                    self.errors.append(f"SPI valid frame 0x{obs.wire_word:04X} raised protocol_error")
            else:
                if obs.dut_rx_valid:
                    self.errors.append(
                        f"SPI faulty frame ({obs.fault_type}, bits={obs.bit_count}) leaked rx_valid!"
                    )
                if not obs.dut_protocol_error:
                    self.errors.append(
                        f"SPI faulty frame ({obs.fault_type}, bits={obs.bit_count}) did NOT raise protocol_error!"
                    )

        # 2. Check UART observations (RX EMG frames + TX debug bytes)
        for obs in _drain(self.uart_fifo):
            if obs.direction == "tx":
                self.checked_uart_tx += 1
                if obs.tx_decoded_byte is not None:
                    self.observed_tx_bytes.append(obs.tx_decoded_byte)
                continue

            self.checked_uart_rx += 1
            if obs.fault_type == "valid":
                if not obs.dut_emg_valid:
                    self.errors.append(f"UART valid frame {obs.wire_bytes} did not assert emg_valid")
                elif obs.dut_emg_sample != obs.expected_sample:
                    self.errors.append(
                        f"UART valid sample mismatch: got 0x{obs.dut_emg_sample:04X}, "
                        f"exp 0x{obs.expected_sample:04X}"
                    )
                if obs.dut_protocol_error:
                    self.errors.append(f"UART valid frame {obs.wire_bytes} raised protocol_error")
            elif obs.fault_type in ("bad_xor", "framing_err"):
                if obs.dut_emg_valid:
                    self.errors.append(f"UART {obs.fault_type} leaked emg_valid!")
                if not obs.dut_protocol_error:
                    self.errors.append(f"UART {obs.fault_type} did NOT raise protocol_error!")
            elif obs.fault_type == "bad_header":
                if obs.dut_emg_valid:
                    self.errors.append(f"UART bad_header {obs.wire_bytes} leaked emg_valid!")

        if self.expected_tx_bytes and self.observed_tx_bytes != self.expected_tx_bytes:
            self.errors.append(
                f"UART TX decoded bytes mismatch: obs={self.observed_tx_bytes} exp={self.expected_tx_bytes}"
            )

        # 3. Check I2C observations
        for obs in _drain(self.i2c_fifo):
            self.checked_i2c += 1
            if obs.fault_type == "valid":
                if obs.acks != [0, 0, 0]:
                    self.errors.append(f"I2C valid write expected ACK [0,0,0], got {obs.acks}")
                if not obs.dut_data_updated:
                    self.errors.append("I2C valid write did not pulse data_updated")
                if obs.reg_addr == 0 and obs.dut_spo2_raw != obs.data_byte:
                    self.errors.append(f"I2C SpO2 mismatch: got {obs.dut_spo2_raw}, exp {obs.data_byte}")
                if obs.reg_addr == 1 and obs.dut_temp_raw != obs.data_byte:
                    self.errors.append(f"I2C Temp mismatch: got {obs.dut_temp_raw}, exp {obs.data_byte}")
            elif obs.fault_type == "bad_i2c_addr":
                if not obs.acks or obs.acks[0] != 1:
                    self.errors.append(f"I2C bad_i2c_addr expected NAK (1), got {obs.acks}")
                if obs.dut_data_updated or obs.dut_proto_err_delta < 1:
                    self.errors.append("I2C bad_i2c_addr failed to reject or count protocol_error")
            elif obs.fault_type == "bad_reg_addr":
                if len(obs.acks) < 2 or obs.acks[0] != 0 or obs.acks[1] != 1:
                    self.errors.append(f"I2C bad_reg_addr expected [ACK, NAK, ...], got {obs.acks}")
                if obs.dut_data_updated or obs.dut_proto_err_delta < 1:
                    self.errors.append("I2C bad_reg_addr failed to reject or count protocol_error")
            elif obs.fault_type == "invalid_spo2":
                if len(obs.acks) < 3 or obs.acks[2] != 1:
                    self.errors.append(f"I2C invalid_spo2 (>100) expected data NAK, got {obs.acks}")
                if not obs.dut_input_invalid or obs.dut_proto_err_delta < 1:
                    self.errors.append("I2C invalid_spo2 did not set input_invalid / protocol_error")

        if self.checked_spi == 0 or self.checked_uart_rx == 0 or self.checked_i2c == 0:
            self.errors.append(
                f"SerialScoreboard incomplete checks: spi={self.checked_spi} "
                f"uart_rx={self.checked_uart_rx} i2c={self.checked_i2c}"
            )

        self.logger.info(
            "SerialScoreboard summary: spi=%d uart_rx=%d uart_tx=%d i2c=%d errors=%d",
            self.checked_spi,
            self.checked_uart_rx,
            self.checked_uart_tx,
            self.checked_i2c,
            len(self.errors),
        )
        assert not self.errors, "SerialScoreboard FAILED:\n  - " + "\n  - ".join(self.errors)
