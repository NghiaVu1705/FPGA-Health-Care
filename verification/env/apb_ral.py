"""APB3 Register Abstraction Layer (RAL) for `biomed_ai_subsystem` (0x0000..0xFFFF).

Built on genuine `pyuvm` RAL primitives (`uvm_reg_block`, `uvm_reg`, `uvm_reg_field`,
`uvm_reg_map`, `uvm_reg_adapter`, `uvm_reg_bus_op`, `uvm_subscriber` explicit predictor)
and provides reusable RAL verification sequences:
  - `ResetValueSeq`
  - `RwWalkBitSeq`
  - `RoProtectionSeq`
  - `WeightWindowCrcSeq`
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import Iterable

from pyuvm import (
    access_e,
    check_t,
    path_t,
    uvm_door_e,
    uvm_predict_e,
    uvm_reg,
    uvm_reg_adapter,
    uvm_reg_block,
    uvm_reg_bus_op,
    uvm_reg_field,
    uvm_resp_t,
    uvm_sequence,
    uvm_subscriber,
)

from env.apb_agent import ApbSeqItem

APB_BASE_ADDR = 0xF800_0000
RAW_BUF_WIN_OFFSET = 0x4000
RAW_BUF_WIN_BYTES = 8192
RAW_BUF_WIN_WORDS = RAW_BUF_WIN_BYTES // 4
WEIGHT_WINDOW_OFFSET = 0x8000
WEIGHT_WINDOW_BYTES = 32768
WEIGHT_WINDOW_WORDS = WEIGHT_WINDOW_BYTES // 4
WEIGHT_TILE_BYTES = 26624
WEIGHT_TILE_WORDS = WEIGHT_TILE_BYTES // 4
OOD_ENV_OFFSET = 0xE7F0

RESERVED_OFFSETS = (
    0x0020,
    0x00FC,
    0x0120,
    0x022C,
    0x0264,
    0x1000,
    0x1800,
    0x201C,
    0x3FFC,
    0x6000,
    0x7FFC,
)

ACCEL_CSR_OFFSETS = (
    0x0200, 0x0204, 0x0208, 0x020C, 0x0210, 0x0214,
    0x0218, 0x021C, 0x0220, 0x0224, 0x0228,
    0x0230, 0x0234, 0x0238, 0x023C, 0x0240, 0x0244,
    0x0248, 0x024C, 0x0250, 0x0254, 0x0258, 0x025C,
    0x0260,
)


def classify_csr_block(addr: int) -> str:
    """Classify an APB address/offset into its architectural CSR block."""
    off = addr & 0xFFFF
    if off in (0x0000, 0x0004, 0x0008, 0x000C, 0x0010, 0x0014, 0x0018, 0x001C):
        return "sys"
    if off in (0x0100, 0x0104, 0x0108, 0x010C, 0x0110, 0x0114, 0x0118, 0x011C):
        return "acq"
    if off in ACCEL_CSR_OFFSETS:
        return "accel"
    if RAW_BUF_WIN_OFFSET <= off < RAW_BUF_WIN_OFFSET + RAW_BUF_WIN_BYTES:
        return "raw_win"
    if WEIGHT_WINDOW_OFFSET <= off < WEIGHT_WINDOW_OFFSET + WEIGHT_WINDOW_BYTES:
        return "weight_win"
    if off in (0x2000, 0x2004, 0x2008, 0x200C, 0x2010, 0x2014, 0x2018):
        return "osd"
    return "reserved"


class BiomedRegField(uvm_reg_field):
    """Extended pyuvm register field supporting W1P (write-1-pulse, reads as 0)."""

    def __init__(self, name: str = "field") -> None:
        super().__init__(name)
        self.semantic_access: str = "RW"

    def configure_field(
        self,
        parent: uvm_reg,
        size: int,
        lsb_pos: int,
        access: str,
        is_volatile: bool,
        reset: int,
    ) -> None:
        self.semantic_access = access
        pyuvm_access = "WC" if access == "W1P" else access
        self.configure(parent, size, lsb_pos, pyuvm_access, is_volatile, reset)
        self.reset()

    def predict_write(self, cur_val: int, wr_val: int) -> int:
        if self.semantic_access == "W1P":
            return 0
        return super().predict_write(cur_val, wr_val)


class BiomedReg(uvm_reg):
    """32-bit CSR register with declarative field specifications."""

    def __init__(
        self,
        name: str,
        offset: int,
        block_tag: str,
        field_specs: tuple[tuple[str, int, int, str, bool, int], ...],
        check_reset: bool = True,
    ) -> None:
        super().__init__(name, 32)
        self.offset: int = offset
        self.block_tag: str = block_tag
        self.field_specs = field_specs
        self.check_reset: bool = check_reset
        self.named_fields: dict[str, BiomedRegField] = {}

    def build(self) -> None:
        for fname, size, lsb, access, is_vol, reset in self.field_specs:
            fld = BiomedRegField(fname)
            fld.configure_field(self, size, lsb, access, is_vol, reset)
            self.named_fields[fname] = fld

    def reset_value(self) -> int:
        val = 0
        for _, size, lsb, _, _, reset in self.field_specs:
            val |= (reset & ((1 << size) - 1)) << lsb
        return val

    def rw_mask(self) -> int:
        mask = 0
        for _, size, lsb, access, _, _ in self.field_specs:
            if access == "RW":
                mask |= ((1 << size) - 1) << lsb
        return mask

    def has_only_ro_fields(self) -> bool:
        return all(access == "RO" for _, _, _, access, _, _ in self.field_specs)

    def has_w1p_fields(self) -> bool:
        return any(access == "W1P" for _, _, _, access, _, _ in self.field_specs)

    def has_w1c_fields(self) -> bool:
        return any(access == "W1C" for _, _, _, access, _, _ in self.field_specs)

    def is_volatile_reg(self) -> bool:
        return any(is_vol for _, _, _, _, is_vol, _ in self.field_specs)


class ApbRegAdapter(uvm_reg_adapter):
    """Converts pyuvm `uvm_reg_bus_op` to/from `ApbSeqItem`."""

    def __init__(self, name: str = "apb_reg_adapter", base_addr: int = APB_BASE_ADDR) -> None:
        super().__init__(name)
        self.base_addr: int = base_addr
        self.byte_enable = True
        self.provide_response = False
        self.set_parent_sequence(uvm_sequence("ral_bus_seq"))

    def reg2bus(self, rw: uvm_reg_bus_op) -> ApbSeqItem:
        raw_addr = int(rw.addr, 16) if isinstance(rw.addr, str) else int(rw.addr)
        full_addr = raw_addr if raw_addr >= self.base_addr else (self.base_addr + raw_addr)
        is_write = rw.kind == access_e.UVM_WRITE
        return ApbSeqItem(
            name=f"ral_{'wr' if is_write else 'rd'}_{raw_addr:04x}",
            addr=full_addr,
            write=is_write,
            wdata=int(rw.data) & 0xFFFFFFFF if is_write else 0,
            pstrb=0xF if is_write else 0x0,
        )

    def bus2reg(self, bus_item: ApbSeqItem, rw: uvm_reg_bus_op) -> None:
        rw.kind = access_e.UVM_WRITE if bus_item.write else access_e.UVM_READ
        rw.addr = hex(bus_item.addr & 0xFFFF)
        rw.data = bus_item.wdata if bus_item.write else bus_item.rdata
        rw.status = uvm_resp_t.ERROR_RESP if bus_item.slverr else uvm_resp_t.PASS_RESP


class BiomedRegModel(uvm_reg_block):
    """Complete pyuvm RAL model for every CSR in `biomed_ai_subsystem` (0x0000..0x2018)."""

    def __init__(self, name: str = "biomed_reg_model", base_addr: int = APB_BASE_ADDR) -> None:
        super().__init__(name)
        self.base_addr: int = base_addr
        self.reg_by_offset: dict[int, BiomedReg] = {}
        self.ordered_regs: list[BiomedReg] = []
        self.apb_map = None

    def _add_csr(
        self,
        name: str,
        offset: int,
        block_tag: str,
        rights: str,
        field_specs: tuple[tuple[str, int, int, str, bool, int], ...],
        check_reset: bool = True,
    ) -> BiomedReg:
        reg = BiomedReg(name, offset, block_tag, field_specs, check_reset=check_reset)
        reg.configure(self, hex(offset), "")
        self.apb_map.add_reg(reg, "0x0", rights)
        self.reg_by_offset[offset] = reg
        self.ordered_regs.append(reg)
        setattr(self, name, reg)
        return reg

    def build(self) -> None:
        self.blk_create_map("apb_map", self.base_addr)
        self.apb_map = self.blk_get_def_map()

        # ── System / Control Block (0x0000..0x001C) ──────────────────────────
        self._add_csr(
            "BUILD_ID", 0x0000, "sys", "RO",
            (("BUILD_ID", 32, 0, "RO", False, 0x4843_5632),),
        )
        self._add_csr(
            "SYS_CTRL", 0x0004, "sys", "RW",
            (
                ("AUTO_SCHED_EN", 1, 0, "RW", False, 1),
                ("MODE_OVERRIDE", 1, 1, "RW", False, 0),
                ("REPLAY_CASE", 2, 2, "RW", False, 0),
                ("SOFT_RESET", 1, 4, "W1P", True, 0),
                ("UART_TX_SEL", 1, 5, "RW", False, 0),
                ("LED_OVERRIDE", 1, 6, "RW", False, 0),
            ),
        )
        self._add_csr(
            "SYS_STATUS", 0x0008, "sys", "RO",
            (
                ("DDR_CALIB_SYS", 1, 0, "RO", True, 0),
                ("BOOT_RUN_ENABLE", 1, 1, "RO", True, 0),
                ("WEIGHTS_READY", 1, 2, "RO", True, 0),
                ("MODE_REPLAY", 1, 3, "RO", True, 0),
                ("REPLAY_CASE", 2, 4, "RO", True, 0),
                ("DDR_ERR", 1, 6, "RO", True, 0),
                ("MODEL_INTEGRITY_ERR", 1, 7, "RO", True, 0),
                ("SENSOR_OVERFLOW_ERR", 1, 8, "RO", True, 0),
                ("VITALS_INVALID", 1, 9, "RO", True, 0),
                ("CNN_TIMEOUT_ERR", 1, 10, "RO", True, 0),
                ("CNN_INVALID_CLASS_ERR", 1, 11, "RO", True, 0),
                ("BTN_STATUS", 4, 12, "RO", True, 0),
                ("MODE_EPOCH", 16, 16, "RO", True, 0),
            ),
            check_reset=False,
        )
        self._add_csr(
            "IRQ_EN", 0x000C, "sys", "RW",
            (("IRQ_EN", 5, 0, "RW", False, 0),),
        )
        self._add_csr(
            "IRQ_STAT", 0x0010, "sys", "RW",
            (("IRQ_STAT", 5, 0, "W1C", True, 0),),
            check_reset=False,
        )
        self._add_csr(
            "TIMESTAMP_MS", 0x0014, "sys", "RO",
            (("TIMESTAMP_MS", 32, 0, "RO", True, 0),),
            check_reset=False,
        )
        self._add_csr(
            "SW_LED_OUT", 0x0018, "sys", "RW",
            (("SW_LED_OUT", 6, 0, "RW", False, 0),),
        )
        self._add_csr(
            "RESET_COUNT", 0x001C, "sys", "RO",
            (("RESET_COUNT", 32, 0, "RO", True, 1),),
        )

        # ── Acquisition & Vitals Telemetry Block (0x0100..0x011C) ────────────
        for name, off in (
            ("EEG_QUEUE_STAT", 0x0100),
            ("ECG_QUEUE_STAT", 0x0104),
            ("EMG_QUEUE_STAT", 0x0108),
            ("VITALS_RAW", 0x010C),
            ("PROTO_ERR_CNT", 0x0110),
            ("EEG_FRAME_META", 0x0114),
            ("ECG_FRAME_META", 0x0118),
            ("EMG_FRAME_META", 0x011C),
        ):
            self._add_csr(
                name, off, "acq", "RO",
                ((name, 32, 0, "RO", True, 0),),
                check_reset=False,
            )

        # ── Shared STFT + BioTF-MinGRU Accelerator & OOD CSRs (0x0200..0x0228)
        self._add_csr(
            "ACCEL_CTRL", 0x0200, "accel", "RW",
            (
                ("START", 1, 0, "W1P", True, 0),
                ("CH_SEL", 2, 1, "RW", False, 0),
                ("LOAD_WGT", 1, 3, "W1P", True, 0),
                ("CRC_RESET", 1, 4, "W1P", True, 0),
            ),
        )
        self._add_csr(
            "ACCEL_STATUS", 0x0204, "accel", "RO",
            (
                ("AI_BUSY", 1, 0, "RO", True, 0),
                ("SW_ACCEL_DONE", 1, 1, "RO", True, 0),
                ("SW_WGT_READY", 1, 2, "RO", True, 0),
                ("WGT_LOADING", 1, 3, "RO", True, 0),
                ("CNN_TIMEOUT_ERR", 1, 4, "RO", True, 0),
                ("CNN_INVALID_CLASS_ERR", 1, 5, "RO", True, 0),
                ("WEIGHT_PREFETCH_ERR", 1, 6, "RO", True, 0),
                ("LAST_CLASS", 3, 8, "RO", True, 0),
                ("LAST_MAX_SCORE", 8, 11, "RO", True, 0),
                ("ACTIVE_CHANNEL", 2, 19, "RO", True, 0),
            ),
        )
        self._add_csr("ACCEL_LOGITS_0", 0x0208, "accel", "RO", (("LOGITS_0", 32, 0, "RO", True, 0),))
        self._add_csr("ACCEL_LOGITS_1", 0x020C, "accel", "RO", (("LOGITS_1", 16, 0, "RO", True, 0),))
        self._add_csr("ACCEL_CYCLES", 0x0210, "accel", "RO", (("CYCLES", 20, 0, "RO", True, 0),))
        self._add_csr("WGT_CRC32", 0x0214, "accel", "RO", (("WGT_CRC32", 32, 0, "RO", True, 0),))
        self._add_csr("EXP_EEG_CRC32", 0x0218, "accel", "RO", (("EXP_EEG_CRC32", 32, 0, "RO", True, 0),), check_reset=False)
        self._add_csr("EXP_ECG_CRC32", 0x021C, "accel", "RO", (("EXP_ECG_CRC32", 32, 0, "RO", True, 0),), check_reset=False)
        self._add_csr("EXP_EMG_CRC32", 0x0220, "accel", "RO", (("EXP_EMG_CRC32", 32, 0, "RO", True, 0),), check_reset=False)
        self._add_csr(
            "ACCEL_SIG_ENERGY", 0x0224, "accel", "RO",
            (
                ("SPEC_AC_MEAN_Q4", 16, 0, "RO", True, 0),
                ("RAW_MAV_COUNTS", 16, 16, "RO", True, 0),
            ),
        )
        self._add_csr(
            "ACCEL_CLIP_STAT", 0x0228, "accel", "RO",
            (
                ("ADC_RAIL_COUNT", 12, 0, "RO", True, 0),
                ("TOP1_TOP2_MARGIN", 8, 12, "RO", True, 0),
            ),
        )
        for fc1_idx in range(12):
            self._add_csr(
                f"ACCEL_FC1_{fc1_idx}",
                0x0230 + fc1_idx * 4,
                "accel",
                "RO",
                ((f"FC1_{fc1_idx}", 32, 0, "RO", True, 0),),
            )
        self._add_csr(
            "ACCEL_TILE_MODE", 0x0260, "accel", "RO",
            (
                ("MODE_IN_CH", 2, 0, "RO", True, 0),
                ("CH_POOL_2D", 1, 2, "RO", True, 0),
                ("ACTIVE_CLASSES", 3, 3, "RO", True, 0),
            ),
        )

        # ── OSD Mailbox Block (0x2000..0x2018) ───────────────────────────────
        self._add_csr(
            "OSD_CTRL", 0x2000, "osd", "RW",
            (
                ("OSD_OVERRIDE", 1, 0, "RW", False, 0),
                ("OSD_COMMIT", 1, 1, "W1P", True, 0),
            ),
        )
        self._add_csr("OSD_SUMMARY", 0x2004, "osd", "RW", (("OSD_SUMMARY", 32, 0, "RW", False, 0),))
        self._add_csr("OSD_VITALS", 0x2008, "osd", "RW", (("OSD_VITALS", 32, 0, "RW", False, 0),))
        self._add_csr("OSD_BANNER_0", 0x200C, "osd", "RW", (("OSD_BANNER_0", 32, 0, "RW", False, 0x2020_2020),))
        self._add_csr("OSD_BANNER_1", 0x2010, "osd", "RW", (("OSD_BANNER_1", 32, 0, "RW", False, 0x2020_2020),))
        self._add_csr("OSD_BANNER_2", 0x2014, "osd", "RW", (("OSD_BANNER_2", 32, 0, "RW", False, 0x2020_2020),))
        self._add_csr("OSD_BANNER_3", 0x2018, "osd", "RW", (("OSD_BANNER_3", 32, 0, "RW", False, 0x2020_2020),))

        self.set_lock()

    def reset_mirrors(self) -> None:
        for reg in self.ordered_regs:
            reg.reset()

    def lookup_offset(self, addr: int) -> BiomedReg | None:
        return self.reg_by_offset.get(addr & 0xFFFF)

    async def write_reg(self, reg: BiomedReg, value: int) -> uvm_resp_t:
        return await reg.write(value & 0xFFFFFFFF, self.apb_map, path_t.FRONTDOOR, check_t.NO_CHECK)

    async def read_reg(self, reg: BiomedReg) -> tuple[uvm_resp_t, int]:
        return await reg.read(self.apb_map, path_t.FRONTDOOR, check_t.NO_CHECK)


class ApbRegPredictor(uvm_subscriber):
    """Explicit UVM RAL predictor attached to passive `ApbMonitor.ap`.

    Updates RAL mirrors solely from actually observed APB3 bus completions.
    """

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.reg_model: BiomedRegModel | None = None
        self.observed_writes: int = 0
        self.observed_reads: int = 0
        self.observed_raw_win_txns: int = 0
        self.observed_weight_win_txns: int = 0
        self.observed_reserved_txns: int = 0
        self.mirror_mismatches: list[str] = []

    def write(self, tt: ApbSeqItem) -> None:
        if self.reg_model is None:
            return
        off = tt.addr & 0xFFFF
        if tt.write:
            self.observed_writes += 1
        else:
            self.observed_reads += 1

        if RAW_BUF_WIN_OFFSET <= off < RAW_BUF_WIN_OFFSET + RAW_BUF_WIN_BYTES:
            self.observed_raw_win_txns += 1
            return

        if WEIGHT_WINDOW_OFFSET <= off < WEIGHT_WINDOW_OFFSET + WEIGHT_WINDOW_BYTES:
            self.observed_weight_win_txns += 1
            return

        reg = self.reg_model.lookup_offset(off)
        if reg is None:
            self.observed_reserved_txns += 1
            if not tt.write and tt.rdata != 0:
                self.mirror_mismatches.append(
                    f"Reserved APB offset 0x{off:04X} returned non-zero 0x{tt.rdata:08X}"
                )
            return

        if tt.write:
            reg.predict(
                tt.wdata,
                be=tt.pstrb,
                kind=uvm_predict_e.UVM_PREDICT_WRITE,
                path=uvm_door_e.UVM_FRONTDOOR,
                map=self.reg_model.apb_map,
            )
            if off == 0x0004 and (tt.wdata & 0x10):
                # SOFT_RESET W1P increments RESET_COUNT by 1 in RTL
                rc = self.reg_model.RESET_COUNT
                rc.predict(
                    (rc.get_mirrored_value() + 1) & 0xFFFFFFFF,
                    kind=uvm_predict_e.UVM_PREDICT_DIRECT,
                    path=uvm_door_e.UVM_FRONTDOOR,
                    map=self.reg_model.apb_map,
                )
        else:
            if not reg.is_volatile_reg():
                expected = reg.get_mirrored_value()
                if tt.rdata != expected:
                    self.mirror_mismatches.append(
                        f"CSR mirror mismatch on {reg.get_name()} (0x{off:04X}): "
                        f"observed=0x{tt.rdata:08X} mirrored=0x{expected:08X}"
                    )
            else:
                reg.predict(
                    tt.rdata,
                    kind=uvm_predict_e.UVM_PREDICT_DIRECT,
                    path=uvm_door_e.UVM_FRONTDOOR,
                    map=self.reg_model.apb_map,
                )


# ── Reusable RAL Verification Sequences ───────────────────────────────────────
class _ApbDirectMixin:
    async def _raw_apb(self, addr: int, write: bool, wdata: int = 0, pstrb: int = 0xF, pre_delay: int = 0) -> ApbSeqItem:
        item = ApbSeqItem(
            name=f"direct_{'wr' if write else 'rd'}_{addr & 0xFFFF:04x}",
            addr=APB_BASE_ADDR + (addr & 0xFFFF),
            write=write,
            wdata=wdata,
            pstrb=pstrb,
            pre_delay=pre_delay,
        )
        await self.start_item(item)
        await self.finish_item(item)
        return item


class ResetValueSeq(uvm_sequence):
    """Reads every deterministic CSR in `BiomedRegModel` and verifies exact reset values."""

    def __init__(self, name: str, reg_model: BiomedRegModel) -> None:
        super().__init__(name)
        self.reg_model = reg_model
        self.checked_regs: int = 0

    async def body(self) -> None:
        for reg in self.reg_model.ordered_regs:
            status, rdata = await self.reg_model.read_reg(reg)
            assert status == uvm_resp_t.PASS_RESP, f"Reset read error on {reg.get_name()}"
            if reg.check_reset:
                expected = reg.reset_value()
                assert rdata == expected, (
                    f"Reset mismatch on {reg.get_name()} (0x{reg.offset:04X}): "
                    f"got 0x{rdata:08X}, expected 0x{expected:08X}"
                )
                self.checked_regs += 1
        assert self.checked_regs >= 15, f"Expected >=15 reset-checked CSRs, got {self.checked_regs}"


class RwWalkBitSeq(uvm_sequence, _ApbDirectMixin):
    """Walking-1, walking-0, alternating pattern, W1P/W1C, and reserved-alias tests."""

    def __init__(self, name: str, reg_model: BiomedRegModel, dut=None) -> None:
        super().__init__(name)
        self.reg_model = reg_model
        self.dut = dut
        self.checked_ops: int = 0

    async def body(self) -> None:
        # 1. Walking-1, walking-0, and alternating patterns on every RW register
        rw_regs = [r for r in self.reg_model.ordered_regs if r.rw_mask() != 0]
        for reg in rw_regs:
            mask = reg.rw_mask()
            # Keep AUTO_SCHED_EN = 0 while walking SYS_CTRL unless explicitly testing bit 0
            patterns: list[int] = [0x0000_0000, mask, 0xAAAA_AAAA & mask, 0x5555_5555 & mask]
            for bit in range(32):
                if mask & (1 << bit):
                    patterns.append(1 << bit)
                    patterns.append(mask ^ (1 << bit))

            for pat in patterns:
                # For SYS_CTRL, ensure we never inadvertently pulse W1P SOFT_RESET (bit 4)
                # or ACCEL_CTRL W1P bits (bits 0,3,4) or OSD_CTRL W1P bit (bit 1) during RW walk.
                write_val = pat & mask
                st = await self.reg_model.write_reg(reg, write_val)
                assert st == uvm_resp_t.PASS_RESP
                st, rd = await self.reg_model.read_reg(reg)
                assert st == uvm_resp_t.PASS_RESP
                assert rd == write_val, (
                    f"RW walk mismatch on {reg.get_name()} (0x{reg.offset:04X}): "
                    f"wrote=0x{write_val:08X} read=0x{rd:08X}"
                )
                self.checked_ops += 1

        # 2. Test W1P SOFT_RESET increments RESET_COUNT and auto-clears bit 4
        _, rc_before = await self.reg_model.read_reg(self.reg_model.RESET_COUNT)
        await self.reg_model.write_reg(self.reg_model.SYS_CTRL, 0x10)  # AUTO_SCHED_EN=0, SOFT_RESET=1
        _, sc_after = await self.reg_model.read_reg(self.reg_model.SYS_CTRL)
        assert (sc_after & 0x10) == 0, f"SOFT_RESET W1P bit did not auto-clear: 0x{sc_after:08X}"
        _, rc_after = await self.reg_model.read_reg(self.reg_model.RESET_COUNT)
        assert rc_after == (rc_before + 1), (
            f"RESET_COUNT did not increment on SOFT_RESET: before={rc_before} after={rc_after}"
        )
        self.checked_ops += 2

        # 3. Test OSD shadow commit W1P (writes shadow -> pulses OSD_COMMIT -> checks auto-clear & DUT output)
        await self.reg_model.write_reg(self.reg_model.OSD_SUMMARY, 0x1234_5678)
        await self.reg_model.write_reg(self.reg_model.OSD_VITALS, 0x0000_4862)
        await self.reg_model.write_reg(self.reg_model.OSD_BANNER_0, int.from_bytes(b"UVM ", "little"))
        await self.reg_model.write_reg(self.reg_model.OSD_BANNER_1, int.from_bytes(b"RAL ", "little"))
        await self.reg_model.write_reg(self.reg_model.OSD_BANNER_2, int.from_bytes(b"PASS", "little"))
        await self.reg_model.write_reg(self.reg_model.OSD_BANNER_3, int.from_bytes(b"    ", "little"))
        await self.reg_model.write_reg(self.reg_model.OSD_CTRL, 0x3)  # OVERRIDE=1, COMMIT=1
        _, osd_ctrl_rd = await self.reg_model.read_reg(self.reg_model.OSD_CTRL)
        assert osd_ctrl_rd == 0x1, f"OSD_COMMIT W1P did not auto-clear: got 0x{osd_ctrl_rd:08X}"
        if self.dut is not None:
            assert int(self.dut.osd_sw_summary.value) == 0x1234_5678
            assert int(self.dut.osd_sw_vitals.value) == 0x0000_4862
            banner = int(self.dut.osd_sw_banner.value).to_bytes(16, "little")
            assert banner == b"UVM RAL PASS    ", f"OSD banner mismatch: {banner!r}"
        self.checked_ops += 3

        # 4. Test W1C IRQ_STAT clearing and IRQ_EN masking
        await self.reg_model.write_reg(self.reg_model.IRQ_EN, 0x1F)
        if self.dut is not None:
            # Pulse eeg_frame_ready briefly to latch IRQ_STAT[1]
            self.dut.eeg_frame_ready.value = 1
            _, irq_st = await self.reg_model.read_reg(self.reg_model.IRQ_STAT)
            self.dut.eeg_frame_ready.value = 0
            _, irq_st2 = await self.reg_model.read_reg(self.reg_model.IRQ_STAT)
            assert (irq_st2 & 0x2) != 0, "Expected sticky IRQ_STAT[1] from eeg_frame_ready"
            await self.reg_model.write_reg(self.reg_model.IRQ_STAT, 0x2)
            _, irq_cleared = await self.reg_model.read_reg(self.reg_model.IRQ_STAT)
            assert (irq_cleared & 0x2) == 0, f"W1C failed to clear IRQ_STAT[1]: 0x{irq_cleared:08X}"
            self.checked_ops += 2

        # 5. Reserved-address alias safety + RO raw waveform window (0x4000..0x5FFF) check:
        #    write sentinel to RW CSRs, hammer reserved offsets and raw window,
        #    verify reads succeed with slverr==0 and RW CSRs are uncorrupted!
        await self.reg_model.write_reg(self.reg_model.SW_LED_OUT, 0x2A)
        await self.reg_model.write_reg(self.reg_model.OSD_SUMMARY, 0xCAFE_BABE)
        for roff in RESERVED_OFFSETS:
            wr_item = await self._raw_apb(roff, write=True, wdata=0xDEAD_BEEF)
            assert wr_item.slverr == 0
            rd_item = await self._raw_apb(roff, write=False)
            assert rd_item.slverr == 0 and rd_item.rdata == 0, (
                f"Reserved offset 0x{roff:04X} returned 0x{rd_item.rdata:08X} (expected 0)"
            )
            self.checked_ops += 1

        for raw_off in (RAW_BUF_WIN_OFFSET, RAW_BUF_WIN_OFFSET + 0x1000, RAW_BUF_WIN_OFFSET + RAW_BUF_WIN_BYTES - 4):
            rd_before = await self._raw_apb(raw_off, write=False)
            assert rd_before.slverr == 0
            wr_raw = await self._raw_apb(raw_off, write=True, wdata=0x5A5A_A5A5)
            assert wr_raw.slverr == 0
            rd_after = await self._raw_apb(raw_off, write=False)
            assert rd_after.slverr == 0 and rd_after.rdata == rd_before.rdata, (
                f"RO raw buffer window 0x{raw_off:04X} mutated by write: "
                f"before=0x{rd_before.rdata:08X} after=0x{rd_after.rdata:08X}"
            )
            self.checked_ops += 1

        _, led_chk = await self.reg_model.read_reg(self.reg_model.SW_LED_OUT)
        _, osd_chk = await self.reg_model.read_reg(self.reg_model.OSD_SUMMARY)
        assert led_chk == 0x2A and osd_chk == 0xCAFE_BABE, "Reserved/raw-window write aliased into live CSR!"


class RoProtectionSeq(uvm_sequence):
    """Attempts illegal writes to every RO CSR and verifies values stay intact."""

    def __init__(self, name: str, reg_model: BiomedRegModel) -> None:
        super().__init__(name)
        self.reg_model = reg_model
        self.checked_regs: int = 0

    async def body(self) -> None:
        ro_regs = [r for r in self.reg_model.ordered_regs if r.has_only_ro_fields()]
        for reg in ro_regs:
            st, before = await self.reg_model.read_reg(reg)
            assert st == uvm_resp_t.PASS_RESP
            for bad_val in (0xFFFF_FFFF, 0xA5A5_5A5A, 0x0000_0000):
                st_w = await self.reg_model.write_reg(reg, bad_val)
                assert st_w == uvm_resp_t.PASS_RESP
                st_r, after = await self.reg_model.read_reg(reg)
                assert st_r == uvm_resp_t.PASS_RESP
                assert after == before, (
                    f"RO register {reg.get_name()} (0x{reg.offset:04X}) was mutated by write 0x{bad_val:08X}: "
                    f"before=0x{before:08X} after=0x{after:08X}"
                )
            self.checked_regs += 1
        assert self.checked_regs >= 15


class WeightWindowCrcSeq(uvm_sequence, _ApbDirectMixin):
    """Streams 26,624 B BioTF-MinGRU v5 weight tiles through APB3 window 0x8000..0xE7FC and verifies
    byte-strobe partial writes, full 6,656-word BSRAM readback (incl. 0xE7F0..0xE7FC OOD envelope),
    SW_WGT_READY, and HW CRC-32."""

    def __init__(
        self,
        name: str,
        reg_model: BiomedRegModel,
        tiles: Iterable[tuple[str, bytes]],
    ) -> None:
        super().__init__(name)
        self.reg_model = reg_model
        self.tiles = list(tiles)
        self.verified_tiles: list[tuple[str, int]] = []

    async def body(self) -> None:
        # Ensure software scheduling mode (AUTO_SCHED_EN = 0) so model_crc is SW-controlled.
        await self.reg_model.write_reg(self.reg_model.SYS_CTRL, 0x0000_0000)

        # Partial PSTRB byte-lane test on word 0 (0x8000)
        await self.reg_model.write_reg(self.reg_model.ACCEL_CTRL, 0x10)  # CRC_RESET
        await self._raw_apb(WEIGHT_WINDOW_OFFSET, write=True, wdata=0x1122_3344, pstrb=0xF)
        await self._raw_apb(WEIGHT_WINDOW_OFFSET, write=True, wdata=0xAABB_CCDD, pstrb=0x5)  # bytes 0 & 2 only
        rd0 = await self._raw_apb(WEIGHT_WINDOW_OFFSET, write=False)
        assert rd0.rdata == 0x11BB_33DD, f"PSTRB partial write failed: got 0x{rd0.rdata:08X}"

        # Verify HW streaming CRC matched the 6 actually enabled strobe bytes
        exp_partial_crc = zlib.crc32(bytes([0x44, 0x33, 0x22, 0x11, 0xDD, 0xBB])) & 0xFFFFFFFF
        _, hw_partial_crc = await self.reg_model.read_reg(self.reg_model.WGT_CRC32)
        assert hw_partial_crc == exp_partial_crc, (
            f"Partial-strobe HW CRC32 mismatch: got 0x{hw_partial_crc:08X} expected 0x{exp_partial_crc:08X}"
        )

        # Full 26,624-byte v5 tile uploads (6,656 x 32-bit words) + readback + IEEE CRC-32 check
        for label, tile_bytes in self.tiles:
            assert len(tile_bytes) == WEIGHT_TILE_BYTES, (
                f"{label}: expected {WEIGHT_TILE_BYTES} B, got {len(tile_bytes)}"
            )
            # Clear SW_WGT_READY via SOFT_RESET (keeping AUTO_SCHED_EN=0), then reset CRC
            await self.reg_model.write_reg(self.reg_model.SYS_CTRL, 0x10)
            await self.reg_model.write_reg(self.reg_model.ACCEL_CTRL, 0x10)
            _, crc_zero = await self.reg_model.read_reg(self.reg_model.WGT_CRC32)
            assert crc_zero == 0, f"WGT_CRC32 did not reset to 0: 0x{crc_zero:08X}"

            for word_idx in range(WEIGHT_TILE_WORDS):
                word = struct.unpack_from("<I", tile_bytes, word_idx * 4)[0]
                wr = await self._raw_apb(WEIGHT_WINDOW_OFFSET + word_idx * 4, write=True, wdata=word, pstrb=0xF)
                assert wr.slverr == 0

            # Check SW_WGT_READY asserted on final tile word (word 6655 @ 0xE7FC)
            _, accel_st = await self.reg_model.read_reg(self.reg_model.ACCEL_STATUS)
            assert (accel_st & 0x4) != 0, f"{label}: SW_WGT_READY not asserted after 6656-word upload"

            # Check hardware streaming CRC-32 against Python zlib.crc32
            expected_crc = zlib.crc32(tile_bytes) & 0xFFFFFFFF
            _, hw_crc = await self.reg_model.read_reg(self.reg_model.WGT_CRC32)
            assert hw_crc == expected_crc, (
                f"{label}: HW WGT_CRC32 mismatch: got 0x{hw_crc:08X}, expected 0x{expected_crc:08X}"
            )

            # Full 6,656-word readback check from dual-access weight_cache BSRAM (incl. 0xE7F0..0xE7FC OOD envelope)
            for word_idx in range(WEIGHT_TILE_WORDS):
                expected_word = struct.unpack_from("<I", tile_bytes, word_idx * 4)[0]
                rd = await self._raw_apb(WEIGHT_WINDOW_OFFSET + word_idx * 4, write=False)
                assert rd.slverr == 0 and rd.rdata == expected_word, (
                    f"{label}: BSRAM readback mismatch at word {word_idx}: "
                    f"got 0x{rd.rdata:08X}, expected 0x{expected_word:08X}"
                )

            self.verified_tiles.append((label, hw_crc))
