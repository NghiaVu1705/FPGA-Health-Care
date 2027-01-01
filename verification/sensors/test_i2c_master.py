"""Cocotb verification suite for rtl/peripherals/i2c_master.v."""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, ReadOnly, Timer

ADDR_CTRL = 0x00
ADDR_CMD = 0x04
ADDR_STATUS = 0x08
ADDR_TXDATA = 0x0C
ADDR_RXDATA = 0x10
ADDR_TIMEOUT_CFG = 0x14

CTRL_EN = 1 << 0

CMD_START = 1 << 0
CMD_STOP = 1 << 1
CMD_READ = 1 << 2
CMD_WRITE = 1 << 3
CMD_ACK_NACK = 1 << 4
CMD_GO = 1 << 5

STAT_BUSY = 1 << 0
STAT_RX_ACK_ERR = 1 << 1
STAT_ARB_LOST = 1 << 2
STAT_DONE = 1 << 3
STAT_TIMEOUT_ERR = 1 << 4
STAT_BUS_BUSY = 1 << 5


async def reset_dut(dut, cycles=4):
    dut.presetn.value = 0
    dut.psel.value = 0
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.paddr.value = 0
    dut.pwdata.value = 0
    dut.scl_i.value = 1
    dut.sda_i.value = 1
    for _ in range(cycles):
        await RisingEdge(dut.pclk)
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)


async def apb_write(dut, addr, data, expect_err=False):
    await RisingEdge(dut.pclk)
    dut.psel.value = 1
    dut.penable.value = 0
    dut.pwrite.value = 1
    dut.paddr.value = addr
    dut.pwdata.value = data
    await RisingEdge(dut.pclk)
    dut.penable.value = 1
    await ReadOnly()
    assert int(dut.pready.value) == 1
    err = int(dut.pslverr.value)
    assert bool(err) == expect_err, f"APB write 0x{addr:02X}: pslverr={err}, expected={expect_err}"
    await RisingEdge(dut.pclk)
    dut.psel.value = 0
    dut.penable.value = 0
    dut.pwrite.value = 0
    await Timer(1, unit="ns")


async def apb_read(dut, addr, expect_err=False):
    await RisingEdge(dut.pclk)
    dut.psel.value = 1
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.paddr.value = addr
    await RisingEdge(dut.pclk)
    dut.penable.value = 1
    await ReadOnly()
    assert int(dut.pready.value) == 1
    val = int(dut.prdata.value)
    err = int(dut.pslverr.value)
    assert bool(err) == expect_err, f"APB read 0x{addr:02X}: pslverr={err}, expected={expect_err}"
    await RisingEdge(dut.pclk)
    dut.psel.value = 0
    dut.penable.value = 0
    return val


class OpenDrainI2cSlaveBfm:
    """Open-drain I2C slave BFM with register map, stretching, and arbitration rival."""

    def __init__(self, dut, slave_addr=0x48, regs=None):
        self.dut = dut
        self.slave_addr = slave_addr
        self.regs = dict(regs or {})
        self.stretch_cycles = 0
        self.hang_scl = False
        self.force_arb_low = False
        self.start_count = 0
        self.stop_count = 0
        self._stop = False
        self._task = None

    def start(self):
        self._stop = False
        self._task = cocotb.start_soon(self._run())

    def stop(self):
        self._stop = True
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self.dut.scl_i.value = 1
        self.dut.sda_i.value = 1

    async def _run(self):
        state = "IDLE"
        bit_idx = 7
        shift = 0
        reg_ptr = 0
        got_reg_ptr = False
        rw_read = False
        slave_sda_low = False
        slave_scl_low = False
        stretch_rem = 0

        prev_scl = 1
        prev_sda = 1

        while not self._stop:
            await RisingEdge(self.dut.pclk)

            m_scl_oe = int(self.dut.scl_oe_o.value)
            m_sda_oe = int(self.dut.sda_oe_o.value)

            # Handle clock stretching hold countdown when master releases SCL
            if self.hang_scl:
                slave_scl_low = True
            elif stretch_rem > 0:
                if m_scl_oe == 0:
                    slave_scl_low = True
                    stretch_rem -= 1
                    if stretch_rem == 0:
                        slave_scl_low = False
                else:
                    slave_scl_low = True
            else:
                slave_scl_low = False

            # Wired-AND open-drain bus computation
            bus_scl = 0 if (m_scl_oe or slave_scl_low) else 1
            bus_sda = 0 if (m_sda_oe or slave_sda_low or self.force_arb_low) else 1

            self.dut.scl_i.value = bus_scl
            self.dut.sda_i.value = bus_sda

            # Detect START / Repeated START / STOP
            if prev_scl == 1 and bus_scl == 1 and prev_sda == 1 and bus_sda == 0:
                self.start_count += 1
                state = "ADDR"
                bit_idx = 7
                shift = 0
                slave_sda_low = False
            elif prev_scl == 1 and bus_scl == 1 and prev_sda == 0 and bus_sda == 1:
                self.stop_count += 1
                state = "IDLE"
                slave_sda_low = False
                got_reg_ptr = False
            else:
                # Rising SCL edge: sample bus SDA
                if prev_scl == 0 and bus_scl == 1:
                    if state == "ADDR":
                        shift = ((shift << 1) | bus_sda) & 0xFF
                        if bit_idx == 0:
                            addr7 = (shift >> 1) & 0x7F
                            rw_read = bool(shift & 1)
                            if addr7 == self.slave_addr:
                                state = "ADDR_ACK_PREP"
                            else:
                                state = "IGNORE"
                        else:
                            bit_idx -= 1
                    elif state == "WRITE_DATA":
                        shift = ((shift << 1) | bus_sda) & 0xFF
                        if bit_idx == 0:
                            if not got_reg_ptr:
                                reg_ptr = shift
                                got_reg_ptr = True
                            else:
                                self.regs[reg_ptr] = shift
                                reg_ptr = (reg_ptr + 1) & 0xFF
                            state = "WRITE_ACK_PREP"
                        else:
                            bit_idx -= 1
                    elif state == "READ_MACK":
                        # Master ACK=0 -> continue reading next byte; NACK=1 -> stop reading
                        if bus_sda == 0:
                            reg_ptr = (reg_ptr + 1) & 0xFF
                            shift = self.regs.get(reg_ptr, 0x00)
                            bit_idx = 7
                            state = "READ_NEXT_PREP"
                        else:
                            state = "IDLE"

                # Falling SCL edge: update slave SDA drive / stretch
                elif prev_scl == 1 and bus_scl == 0:
                    if state == "ADDR_ACK_PREP":
                        slave_sda_low = True  # Drive ACK=0
                        if self.stretch_cycles > 0:
                            stretch_rem = self.stretch_cycles
                        state = "ADDR_ACK_DONE"
                    elif state == "ADDR_ACK_DONE":
                        if rw_read:
                            shift = self.regs.get(reg_ptr, 0x00)
                            bit_idx = 7
                            slave_sda_low = (((shift >> 7) & 1) == 0)
                            state = "READ_DATA"
                        else:
                            slave_sda_low = False
                            bit_idx = 7
                            shift = 0
                            state = "WRITE_DATA"
                    elif state == "WRITE_ACK_PREP":
                        slave_sda_low = True  # Drive ACK=0
                        if self.stretch_cycles > 0:
                            stretch_rem = self.stretch_cycles
                        state = "WRITE_ACK_DONE"
                    elif state == "WRITE_ACK_DONE":
                        slave_sda_low = False
                        bit_idx = 7
                        shift = 0
                        state = "WRITE_DATA"
                    elif state == "READ_DATA":
                        if bit_idx == 0:
                            slave_sda_low = False  # Release SDA for master ACK/NACK
                            state = "READ_MACK"
                        else:
                            bit_idx -= 1
                            slave_sda_low = (((shift >> bit_idx) & 1) == 0)
                    elif state == "READ_NEXT_PREP":
                        slave_sda_low = (((shift >> 7) & 1) == 0)
                        state = "READ_DATA"
                    elif state in ("IDLE", "IGNORE"):
                        slave_sda_low = False

            prev_scl = bus_scl
            prev_sda = bus_sda


async def exec_i2c_cmd(dut, cmd, max_polls=600):
    await apb_write(dut, ADDR_CMD, cmd | CMD_GO)
    for _ in range(max_polls):
        st = await apb_read(dut, ADDR_STATUS)
        if (st & STAT_BUSY) == 0:
            return st
    raise AssertionError(f"I2C command 0x{cmd:02X} timed out waiting for busy==0")


@cocotb.test()
async def test_write_and_read_with_repeated_start(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    slave = OpenDrainI2cSlaveBfm(dut, slave_addr=0x48, regs={0x0F: 0x01, 0x10: 0x17})
    slave.start()

    # Enable I2C master with prescale=4
    await apb_write(dut, ADDR_CTRL, CTRL_EN | (4 << 8))
    assert (await apb_read(dut, ADDR_STATUS) & STAT_BUS_BUSY) == 0

    # Write 2 bytes (0xAB, 0xCD) starting at reg 0x01
    await apb_write(dut, ADDR_TXDATA, (0x48 << 1) | 0)
    st = await exec_i2c_cmd(dut, CMD_START | CMD_WRITE)
    assert (st & STAT_DONE) and not (st & (STAT_RX_ACK_ERR | STAT_ARB_LOST | STAT_TIMEOUT_ERR))
    assert st & STAT_BUS_BUSY
    await apb_write(dut, ADDR_STATUS, STAT_DONE)

    for idx, b in enumerate([0x01, 0xAB, 0xCD]):
        await apb_write(dut, ADDR_TXDATA, b)
        cmd = CMD_WRITE | (CMD_STOP if idx == 2 else 0)
        st = await exec_i2c_cmd(dut, cmd)
        assert (st & STAT_DONE) and not (st & STAT_RX_ACK_ERR)
        await apb_write(dut, ADDR_STATUS, STAT_DONE)

    assert slave.regs[0x01] == 0xAB
    assert slave.regs[0x02] == 0xCD
    assert slave.stop_count == 1
    assert (await apb_read(dut, ADDR_STATUS) & STAT_BUS_BUSY) == 0

    # Read back reg 0x01..0x02 using Repeated START!
    await apb_write(dut, ADDR_TXDATA, (0x48 << 1) | 0)
    st = await exec_i2c_cmd(dut, CMD_START | CMD_WRITE)
    assert (st & STAT_DONE) and not (st & STAT_RX_ACK_ERR)
    await apb_write(dut, ADDR_STATUS, STAT_DONE)

    await apb_write(dut, ADDR_TXDATA, 0x01)
    st = await exec_i2c_cmd(dut, CMD_WRITE)
    assert (st & STAT_DONE) and not (st & STAT_RX_ACK_ERR)
    await apb_write(dut, ADDR_STATUS, STAT_DONE)

    # Repeated START + read address
    await apb_write(dut, ADDR_TXDATA, (0x48 << 1) | 1)
    st = await exec_i2c_cmd(dut, CMD_START | CMD_WRITE)
    assert (st & STAT_DONE) and not (st & STAT_RX_ACK_ERR)
    await apb_write(dut, ADDR_STATUS, STAT_DONE)

    # Read byte 0 with master ACK
    st = await exec_i2c_cmd(dut, CMD_READ)
    assert st & STAT_DONE
    b0 = await apb_read(dut, ADDR_RXDATA)
    await apb_write(dut, ADDR_STATUS, STAT_DONE)

    # Read byte 1 with master NACK + STOP
    st = await exec_i2c_cmd(dut, CMD_READ | CMD_ACK_NACK | CMD_STOP)
    assert st & STAT_DONE
    b1 = await apb_read(dut, ADDR_RXDATA)
    await apb_write(dut, ADDR_STATUS, STAT_DONE)

    assert [b0, b1] == [0xAB, 0xCD], f"I2C readback mismatch: {[hex(b0), hex(b1)]}"
    assert slave.start_count == 3  # 1 write START + 1 read START + 1 repeated START
    assert slave.stop_count == 2
    assert int(dut.irq_o.value) == 0
    slave.stop()


@cocotb.test()
async def test_nack_detection_and_recovery(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    slave = OpenDrainI2cSlaveBfm(dut, slave_addr=0x48, regs={0x00: 0x55})
    slave.start()
    await apb_write(dut, ADDR_CTRL, CTRL_EN | (4 << 8))

    # Address wrong slave 0x55 -> NACK
    await apb_write(dut, ADDR_TXDATA, (0x55 << 1) | 0)
    st = await exec_i2c_cmd(dut, CMD_START | CMD_WRITE | CMD_STOP)
    assert st & STAT_RX_ACK_ERR, "Expected rx_ack_err on NACKed address"
    assert int(dut.irq_o.value) == 1
    await apb_write(dut, ADDR_STATUS, STAT_RX_ACK_ERR | STAT_DONE)
    assert int(dut.irq_o.value) == 0

    # Subsequent valid transaction to 0x48 succeeds cleanly
    await apb_write(dut, ADDR_TXDATA, (0x48 << 1) | 0)
    st = await exec_i2c_cmd(dut, CMD_START | CMD_WRITE | CMD_STOP)
    assert (st & STAT_DONE) and not (st & STAT_RX_ACK_ERR)
    slave.stop()


@cocotb.test()
async def test_clock_stretching_success(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    slave = OpenDrainI2cSlaveBfm(dut, slave_addr=0x48, regs={0x00: 0x7E})
    slave.stretch_cycles = 35
    slave.start()

    await apb_write(dut, ADDR_TIMEOUT_CFG, 200)
    await apb_write(dut, ADDR_CTRL, CTRL_EN | (4 << 8))

    await apb_write(dut, ADDR_TXDATA, (0x48 << 1) | 0)
    st = await exec_i2c_cmd(dut, CMD_START | CMD_WRITE)
    assert (st & STAT_DONE) and not (st & (STAT_TIMEOUT_ERR | STAT_RX_ACK_ERR))
    await apb_write(dut, ADDR_STATUS, STAT_DONE)

    await apb_write(dut, ADDR_TXDATA, 0x00)
    st = await exec_i2c_cmd(dut, CMD_WRITE)
    assert (st & STAT_DONE) and not (st & (STAT_TIMEOUT_ERR | STAT_RX_ACK_ERR))
    await apb_write(dut, ADDR_STATUS, STAT_DONE)

    await apb_write(dut, ADDR_TXDATA, (0x48 << 1) | 1)
    st = await exec_i2c_cmd(dut, CMD_START | CMD_WRITE)
    assert (st & STAT_DONE) and not (st & (STAT_TIMEOUT_ERR | STAT_RX_ACK_ERR))
    await apb_write(dut, ADDR_STATUS, STAT_DONE)

    st = await exec_i2c_cmd(dut, CMD_READ | CMD_ACK_NACK | CMD_STOP)
    assert (st & STAT_DONE) and not (st & STAT_TIMEOUT_ERR)
    assert await apb_read(dut, ADDR_RXDATA) == 0x7E
    slave.stop()


@cocotb.test()
async def test_clock_stretch_timeout_recovery(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    slave = OpenDrainI2cSlaveBfm(dut, slave_addr=0x48, regs={0x00: 0x33})
    slave.hang_scl = True
    slave.start()

    await apb_write(dut, ADDR_TIMEOUT_CFG, 50)
    await apb_write(dut, ADDR_CTRL, CTRL_EN | (4 << 8))

    await apb_write(dut, ADDR_TXDATA, (0x48 << 1) | 0)
    st = await exec_i2c_cmd(dut, CMD_START | CMD_WRITE)
    assert st & STAT_TIMEOUT_ERR, "Expected timeout_err when slave holds SCL low"
    assert int(dut.irq_o.value) == 1
    assert int(dut.scl_oe_o.value) == 0, "Master must release SCL on timeout"
    assert int(dut.sda_oe_o.value) == 0, "Master must release SDA on timeout"

    # Release stuck slave and recover
    slave.hang_scl = False
    for _ in range(5):
        await RisingEdge(dut.pclk)
    await apb_write(dut, ADDR_STATUS, STAT_TIMEOUT_ERR)
    assert int(dut.irq_o.value) == 0

    await apb_write(dut, ADDR_TXDATA, (0x48 << 1) | 0)
    st = await exec_i2c_cmd(dut, CMD_START | CMD_WRITE | CMD_STOP)
    assert (st & STAT_DONE) and not (st & (STAT_TIMEOUT_ERR | STAT_RX_ACK_ERR))
    slave.stop()


@cocotb.test()
async def test_arbitration_loss_detection(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    slave = OpenDrainI2cSlaveBfm(dut, slave_addr=0x48)
    slave.force_arb_low = True  # Rival master holds SDA low
    slave.start()

    await apb_write(dut, ADDR_CTRL, CTRL_EN | (4 << 8))
    await apb_write(dut, ADDR_TXDATA, 0x90)
    st = await exec_i2c_cmd(dut, CMD_START | CMD_WRITE)

    assert st & STAT_ARB_LOST, "Expected arb_lost when bus SDA is held low"
    assert int(dut.irq_o.value) == 1
    assert int(dut.scl_oe_o.value) == 0
    assert int(dut.sda_oe_o.value) == 0

    # Release rival and verify clean recovery
    slave.force_arb_low = False
    for _ in range(5):
        await RisingEdge(dut.pclk)
    await apb_write(dut, ADDR_STATUS, STAT_ARB_LOST)
    assert int(dut.irq_o.value) == 0

    await apb_write(dut, ADDR_TXDATA, (0x48 << 1) | 0)
    st = await exec_i2c_cmd(dut, CMD_START | CMD_WRITE | CMD_STOP)
    assert (st & STAT_DONE) and not (st & (STAT_ARB_LOST | STAT_RX_ACK_ERR))
    slave.stop()


@cocotb.test()
async def test_mid_operation_reset_and_pslverr(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    # Unmapped APB pslverr check
    assert await apb_read(dut, 0xFC, expect_err=True) == 0
    await apb_write(dut, 0xFC, 0x55AA, expect_err=True)

    slave = OpenDrainI2cSlaveBfm(dut, slave_addr=0x48)
    slave.start()
    await apb_write(dut, ADDR_CTRL, CTRL_EN | (6 << 8))
    await apb_write(dut, ADDR_TXDATA, (0x48 << 1) | 0)
    await apb_write(dut, ADDR_CMD, CMD_START | CMD_WRITE | CMD_GO)

    for _ in range(20):
        await RisingEdge(dut.pclk)
    assert (await apb_read(dut, ADDR_STATUS) & STAT_BUSY) != 0

    await reset_dut(dut, cycles=3)
    assert int(dut.scl_oe_o.value) == 0
    assert int(dut.sda_oe_o.value) == 0
    assert int(dut.irq_o.value) == 0
    assert (await apb_read(dut, ADDR_STATUS) & STAT_BUSY) == 0
    slave.stop()
