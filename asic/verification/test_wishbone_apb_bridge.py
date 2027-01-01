"""Cocotb testbench for asic/rtl/wishbone_apb_bridge.v."""
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, ReadOnly


async def reset_dut(dut, cycles=4):
    dut.wb_rst_i.value = 1
    dut.wbs_stb_i.value = 0
    dut.wbs_cyc_i.value = 0
    dut.wbs_we_i.value = 0
    dut.wbs_sel_i.value = 0
    dut.wbs_adr_i.value = 0
    dut.wbs_dat_i.value = 0
    dut.cfg_timeout_i.value = 0
    dut.prdata.value = 0
    dut.pready.value = 1
    dut.pslverr.value = 0
    for _ in range(cycles):
        await RisingEdge(dut.wb_clk_i)
    dut.wb_rst_i.value = 0
    await RisingEdge(dut.wb_clk_i)


async def wb_xfer(dut, addr, we=0, data=0, sel=0xF, max_cycles=100, expect_ack_on_err=False):
    dut.wbs_adr_i.value = addr
    dut.wbs_we_i.value = we
    dut.wbs_dat_i.value = data
    dut.wbs_sel_i.value = sel
    dut.wbs_cyc_i.value = 1
    dut.wbs_stb_i.value = 1

    ack = 0
    err = 0
    rdata = 0
    for _ in range(max_cycles):
        await RisingEdge(dut.wb_clk_i)
        await ReadOnly()
        ack = int(dut.wbs_ack_o.value)
        err = int(dut.wbs_err_o.value)
        if not expect_ack_on_err:
            assert not (ack and err), "wbs_ack_o and wbs_err_o asserted simultaneously"
        if ack or err:
            rdata = int(dut.wbs_dat_o.value)
            break
    else:
        raise AssertionError(f"Wishbone transaction timed out at addr=0x{addr:08x}")

    # Drop cyc/stb on the edge where master samples ack/err and verify single-cycle pulse
    await RisingEdge(dut.wb_clk_i)
    dut.wbs_cyc_i.value = 0
    dut.wbs_stb_i.value = 0
    await ReadOnly()
    assert int(dut.wbs_ack_o.value) == 0, "Duplicate wbs_ack_o pulse detected!"
    assert int(dut.wbs_err_o.value) == 0, "Duplicate wbs_err_o pulse detected!"
    await RisingEdge(dut.wb_clk_i)
    return ack, err, rdata


class ApbSlaveModel:
    def __init__(self, dut, wait_states=0, inject_err_addrs=None, hang_addrs=None):
        self.dut = dut
        self.wait_states = wait_states
        self.inject_err_addrs = set(inject_err_addrs or [])
        self.hang_addrs = set(hang_addrs or [])
        self.mem = {}
        self.last_pstrb = None
        self.transfers = []
        self._stop = False

    async def run(self):
        wait_cnt = 0
        prev_setup = False
        saved_sig = None
        while not self._stop:
            await RisingEdge(self.dut.wb_clk_i)
            await ReadOnly()
            psel = int(self.dut.psel.value)
            penable = int(self.dut.penable.value)
            paddr = int(self.dut.paddr.value)
            pwrite = int(self.dut.pwrite.value)
            pwdata = int(self.dut.pwdata.value)
            pstrb = int(self.dut.pstrb.value)

            # Check APB3 invariant: penable implies psel
            assert not (penable and not psel), "APB violation: penable without psel"
            if psel and not pwrite:
                assert pstrb == 0, f"APB read must drive pstrb=0, got {pstrb:#x}"

            if psel and not penable:
                prev_setup = True
                saved_sig = (paddr, pwrite, pwdata, pstrb)
                wait_cnt = 0
                await RisingEdge(self.dut.wb_clk_i) if False else None
            elif psel and penable:
                if prev_setup:
                    assert (paddr, pwrite, pwdata, pstrb) == saved_sig, "APB signals changed SETUP->ACCESS"
                    prev_setup = False
                if paddr in self.hang_addrs:
                    # Stay not-ready forever until bridge aborts
                    continue
                if wait_cnt < self.wait_states:
                    wait_cnt += 1
                    continue
                # Complete transfer on this clock edge if pready was 1
            else:
                prev_setup = False
                wait_cnt = 0


async def apb_responder(dut, mem, cfg):
    """Drives pready/prdata/pslverr cleanly on clock edges."""
    wait_rem = 0
    in_access = False
    while True:
        await RisingEdge(dut.wb_clk_i)
        psel = int(dut.psel.value)
        penable = int(dut.penable.value)
        paddr = int(dut.paddr.value)
        pwrite = int(dut.pwrite.value)
        pwdata = int(dut.pwdata.value)
        pstrb = int(dut.pstrb.value)

        if psel and not penable:
            # SETUP phase: prepare ACCESS response
            in_access = True
            wait_rem = cfg.get("wait_states", 0)
            if paddr in cfg.get("hang_addrs", set()):
                dut.pready.value = 0
                dut.pslverr.value = 0
                dut.prdata.value = 0
            elif wait_rem > 0:
                dut.pready.value = 0
                dut.pslverr.value = 0
                dut.prdata.value = 0
            else:
                dut.pready.value = 1
                dut.pslverr.value = 1 if paddr in cfg.get("err_addrs", set()) else 0
                dut.prdata.value = mem.get(paddr, 0)
        elif psel and penable and in_access:
            if paddr in cfg.get("hang_addrs", set()):
                dut.pready.value = 0
            elif int(dut.pready.value) == 1:
                # Commit write with byte strobes
                cfg["last_pstrb"] = pstrb
                if pwrite and paddr not in cfg.get("err_addrs", set()):
                    old = mem.get(paddr, 0)
                    new_val = old
                    for b in range(4):
                        if (pstrb >> b) & 1:
                            mask = 0xFF << (8 * b)
                            new_val = (new_val & ~mask) | (pwdata & mask)
                    mem[paddr] = new_val
                in_access = False
                dut.pready.value = 1
                dut.pslverr.value = 0
            else:
                wait_rem -= 1
                if wait_rem <= 0:
                    dut.pready.value = 1
                    dut.pslverr.value = 1 if paddr in cfg.get("err_addrs", set()) else 0
                    dut.prdata.value = mem.get(paddr, 0)
        else:
            in_access = False
            dut.pready.value = 1
            dut.pslverr.value = 0


@cocotb.test()
async def test_basic_rw_and_byte_enables(dut):
    cocotb.start_soon(Clock(dut.wb_clk_i, 40, unit="ns").start())
    await reset_dut(dut)
    mem = {}
    cfg = {"wait_states": 0, "err_addrs": set(), "hang_addrs": set()}
    cocotb.start_soon(apb_responder(dut, mem, cfg))

    # Full 32-bit write & readback
    ack, err, _ = await wb_xfer(dut, 0x3000_0010, we=1, data=0x1122_3344, sel=0xF)
    assert ack == 1 and err == 0
    ack, err, rdata = await wb_xfer(dut, 0x3000_0010, we=0, sel=0xF)
    assert ack == 1 and err == 0 and rdata == 0x1122_3344
    assert cfg["last_pstrb"] == 0, "Read must zero pstrb"

    # Byte-enable partial write (bytes 1 and 3 only)
    ack, err, _ = await wb_xfer(dut, 0x3000_0010, we=1, data=0xAA00_BB00, sel=0xA)
    assert ack == 1 and err == 0 and cfg["last_pstrb"] == 0xA
    ack, err, rdata = await wb_xfer(dut, 0x3000_0010, we=0, sel=0xF)
    assert ack == 1 and err == 0 and rdata == 0xAA22_BB44, f"Got 0x{rdata:08x}"

    # Full 64 KiB AI window addresses (wbs_adr_i[16] == 1: CSRs + weight window)
    for ai_addr, val in [
        (0x3001_0000, 0x4249_4F33),
        (0x3001_0228, 0xCAFE_0228),
        (0x3001_8000, 0x1234_8000),
        (0x3001_FFFC, 0xBEEF_FFFC),
    ]:
        ack, err, _ = await wb_xfer(dut, ai_addr, we=1, data=val, sel=0xF)
        assert ack == 1 and err == 0
        ack, err, rdata = await wb_xfer(dut, ai_addr, we=0, sel=0xF)
        assert ack == 1 and err == 0 and rdata == val, f"Addr 0x{ai_addr:08x}: got 0x{rdata:08x}"


@cocotb.test()
async def test_wait_states_and_pslverr(dut):
    cocotb.start_soon(Clock(dut.wb_clk_i, 40, unit="ns").start())
    await reset_dut(dut)
    ack_on_err = int(dut.ACK_ON_ERR.value) if hasattr(dut, "ACK_ON_ERR") else 0
    dut.cfg_timeout_i.value = 16
    mem = {0x3000_0104: 0xDEAD_C0DE}
    cfg = {"wait_states": 5, "err_addrs": {0x3000_01FC}, "hang_addrs": set()}
    cocotb.start_soon(apb_responder(dut, mem, cfg))

    # Slow slave with 5 wait states succeeds
    ack, err, rdata = await wb_xfer(dut, 0x3000_0104, we=0, expect_ack_on_err=bool(ack_on_err))
    assert ack == 1 and err == 0 and rdata == 0xDEAD_C0DE

    # Slave pslverr propagates cleanly; when ACK_ON_ERR=1, also asserts single-cycle ACK + ERR_RDATA
    ack, err, rdata = await wb_xfer(dut, 0x3000_01FC, we=0, expect_ack_on_err=bool(ack_on_err))
    assert ack == ack_on_err and err == 1
    if ack_on_err:
        assert rdata == 0xDEAD_BEEF, f"Expected ERR_RDATA=0xDEAD_BEEF, got 0x{rdata:08x}"
    assert int(dut.psel.value) == 0 and int(dut.penable.value) == 0


@cocotb.test()
async def test_slave_hang_timeout_and_recovery(dut):
    cocotb.start_soon(Clock(dut.wb_clk_i, 40, unit="ns").start())
    await reset_dut(dut)
    ack_on_err = int(dut.ACK_ON_ERR.value) if hasattr(dut, "ACK_ON_ERR") else 0
    dut.cfg_timeout_i.value = 8
    mem = {0x3000_0020: 0x55AA_1234}
    cfg = {"wait_states": 0, "err_addrs": set(), "hang_addrs": {0x3000_0700}}
    cocotb.start_soon(apb_responder(dut, mem, cfg))

    # Hung slave must abort after 8 ACCESS cycles and assert wbs_err_o + timeout_flag_o
    dut.wbs_adr_i.value = 0x3000_0700
    dut.wbs_we_i.value = 0
    dut.wbs_sel_i.value = 0xF
    dut.wbs_cyc_i.value = 1
    dut.wbs_stb_i.value = 1

    seen_timeout_flag = False
    cycles = 0
    for _ in range(30):
        await RisingEdge(dut.wb_clk_i)
        await ReadOnly()
        cycles += 1
        if int(dut.timeout_flag_o.value):
            seen_timeout_flag = True
        if int(dut.wbs_err_o.value):
            assert int(dut.wbs_ack_o.value) == ack_on_err
            if ack_on_err:
                assert int(dut.wbs_dat_o.value) == 0xDEAD_BEEF
            assert int(dut.psel.value) == 0 and int(dut.penable.value) == 0
            break
    else:
        raise AssertionError("Hung slave did not trigger timeout error")

    assert seen_timeout_flag, "timeout_flag_o did not pulse on slave hang"
    assert 9 <= cycles <= 13, f"Unexpected timeout latency: {cycles} cycles"

    # Verify zero duplicate ACK/ERR on the following cycle
    await RisingEdge(dut.wb_clk_i)
    await ReadOnly()
    assert int(dut.wbs_ack_o.value) == 0 and int(dut.wbs_err_o.value) == 0

    await RisingEdge(dut.wb_clk_i)
    dut.wbs_cyc_i.value = 0
    dut.wbs_stb_i.value = 0
    await RisingEdge(dut.wb_clk_i)

    # Bridge must recover cleanly for subsequent valid transaction
    ack, err, rdata = await wb_xfer(dut, 0x3000_0020, we=0, expect_ack_on_err=bool(ack_on_err))
    assert ack == 1 and err == 0 and rdata == 0x55AA_1234

    # Master abort mid-transfer must NOT emit a spurious ACK/ERR after cyc/stb drop
    dut.wbs_adr_i.value = 0x3000_0700
    dut.wbs_we_i.value = 0
    dut.wbs_sel_i.value = 0xF
    dut.wbs_cyc_i.value = 1
    dut.wbs_stb_i.value = 1
    await RisingEdge(dut.wb_clk_i)
    await RisingEdge(dut.wb_clk_i)
    dut.wbs_cyc_i.value = 0
    dut.wbs_stb_i.value = 0
    for _ in range(15):
        await RisingEdge(dut.wb_clk_i)
        await ReadOnly()
        assert int(dut.wbs_ack_o.value) == 0, "Spurious ACK after master abort!"
        assert int(dut.wbs_err_o.value) == 0, "Spurious ERR after master abort!"

    # Subsequent transaction still succeeds cleanly
    await RisingEdge(dut.wb_clk_i)
    ack, err, rdata = await wb_xfer(dut, 0x3000_0020, we=0, expect_ack_on_err=bool(ack_on_err))
    assert ack == 1 and err == 0 and rdata == 0x55AA_1234
