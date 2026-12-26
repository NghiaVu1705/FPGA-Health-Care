"""Exhaustive final-top mask wiring review using explicit white-box injection.

This is not a serial end-to-end or CDC transfer test. It checks the connection
between an already latched display snapshot and the real OSD module input.
"""
import cocotb
from cocotb.triggers import Timer
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, First, RisingEdge, Timer


async def deposit_checked(register, receiver, value):
    """Write producer storage, then verify the actual receiving boundary.

    Verilator may expose a combinational alias as a read-only mirror despite
    accepting VPI Force calls. A checked deposit into the real producer reg
    makes this white-box test explicit and portable; it is not live ingress.
    """
    register.value = value
    await Timer(1, unit="ns")
    assert int(register.value) == value, "producer-register injection failed"
    assert int(receiver.value) == value, "injection did not reach receiver"


async def received_snapshot(dut, candidate):
    """Inject explicit post-CDC storage and make its validity observable."""
    await deposit_checked(dut.u_cdc_decision.dst_has_data,
                          dut.u_cdc_decision.dst_has_data, 1)
    await deposit_checked(dut.u_cdc_decision.dst_data_storage,
                          dut.decision_bundle_pix, candidate)


@cocotb.test()
async def stale_or_faulted_sources_are_unavailable_to_osd(dut):
    dut.clk.value = 0
    dut.rst_n.value = 0
    await Timer(2, unit="ns")
    for present in range(32):
        for stale in range(32):
            for error in range(32):
                # Actual latched snapshot storage; upper 32 bits are sequence.
                snapshot = (present << 114) | (stale << 109) | (error << 104)
                await deposit_checked(dut.display_frame_bundle,
                                      dut.display_frame_bundle, snapshot)
                assert int(dut.source_valid_pix.value) == present
                assert int(dut.source_stale_pix.value) == stale
                assert int(dut.source_error_pix.value) == error
                expected = present & ~stale & ~error & 31
                actual = int(dut.u_osd.source_valid.value)
                assert actual == expected, (
                    f"OSD fresh-mask mismatch present={present:05b} "
                    f"stale={stale:05b} error={error:05b}: {actual:05b}!={expected:05b}"
                )
    dut._log.info("32768 present/stale/error mask combinations PASS; white-box wiring scope only")


@cocotb.test()
async def frame_snapshot_is_atomic_and_held_between_vs_edges(dut):
    """Isolated top frame-latch wiring; mailbox and VGA timing have own tests.

    Inject at the *received* mailbox boundary and VS to exercise both sides
    of the latch edge. This is explicitly not a physical or serial test.
    """
    dut.rst_n.value = 0
    dut.case_next_n.value = 1
    dut.uart_rx_emg.value = 1
    dut.spi_cs_n.value = 1
    dut.spi_sck.value = 0
    dut.spi_mosi.value = 0
    dut.i2c_scl.value = 1
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())
    await Timer(400, unit="ns")
    dut.rst_n.value = 1
    await Timer(2000, unit="ns")
    assert int(dut.pixel_rst_n.value)
    await FallingEdge(dut.clk)
    await deposit_checked(dut.u_vga.vs_reg, dut.vs, 0)
    width = len(dut.display_frame_bundle)
    mask = (1 << width) - 1
    held = int(dut.display_frame_bundle.value)
    for sequence in range(1, 33):
        # Every related field changes, not just the sequence subfield.
        candidate = (sequence * 0x193BC7A03F658DA402B8CD99776543210FEDCBA987) & mask
        await FallingEdge(dut.clk)
        await received_snapshot(dut, candidate)
        assert int(dut.vs.value) == 0
        await RisingEdge(dut.clk)
        await Timer(1, unit="ns")
        assert int(dut.display_frame_bundle.value) == held
        await FallingEdge(dut.clk)
        # Refresh receipt immediately before the latch edge in case the real
        # mailbox completed another normal background update in between.
        await received_snapshot(dut, candidate)
        await deposit_checked(dut.u_vga.vs_reg, dut.vs, 1)
        await RisingEdge(dut.clk)
        await Timer(1, unit="ns")
        held = candidate
        assert int(dut.display_frame_bundle.value) == held
        # A receipt immediately after the boundary must wait until next VS.
        await received_snapshot(dut, candidate ^ mask)
        for _ in range(3):
            await RisingEdge(dut.clk)
            await Timer(1, unit="ns")
            assert int(dut.display_frame_bundle.value) == held
        await FallingEdge(dut.clk)
        await deposit_checked(dut.u_vga.vs_reg, dut.vs, 0)
        await RisingEdge(dut.clk)
        await Timer(1, unit="ns")
        assert int(dut.display_frame_bundle.value) == held
    dut._log.info("32 multi-field snapshots: atomic VS capture, no repeated latch while VS high, post-edge update deferred PASS")


@cocotb.test()
async def periodic_publication_preserves_complete_sample_and_cadence(dut):
    """Actual top publisher sampled/published edges; no payload forcing."""
    dut.rst_n.value=0
    dut.case_next_n.value=1
    dut.uart_rx_emg.value=1
    dut.spi_cs_n.value=1
    dut.spi_sck.value=0
    dut.spi_mosi.value=0
    dut.i2c_scl.value=1
    cocotb.start_soon(Clock(dut.clk,20,unit="ns").start())
    await Timer(400,unit="ns")
    dut.rst_n.value=1
    await Timer(2000,unit="ns")
    assert int(dut.sys_rst_n.value)==1
    previous_publication=None
    publications=0
    observed_payloads=set()
    for cycle in range(16384):
        await FallingEdge(dut.clk)
        raw=int(dut.display_payload.value)
        sampled=int(dut.display_sample.value)
        published=int(dut.display_published.value)
        count=int(dut.display_refresh_count.value)
        sequence=int(dut.display_sequence.value)
        await RisingEdge(dut.clk)
        await Timer(1,unit="ns")
        assert int(dut.display_sample.value)==raw
        assert int(dut.display_refresh_count.value)==((count+1)&1023)
        if count==1:
            assert int(dut.display_update.value)==1
            assert int(dut.display_published.value)==sampled
            assert int(dut.display_sequence.value)==((sequence+1)&0xffffffff)
            if previous_publication is not None:
                assert cycle-previous_publication==1024
            previous_publication=cycle
            publications+=1
            observed_payloads.add(sampled)
        else:
            assert int(dut.display_update.value)==0
            assert int(dut.display_published.value)==published
            assert int(dut.display_sequence.value)==sequence
    assert publications==16
    # Wait for the real 112 KB BMEDWGT1 v4 boot to complete, then capture the
    # next periodic publication so the genuine BOOTING -> WARMUP transition is observed.
    if not int(dut.boot_run_enable.value):
        await First(RisingEdge(dut.boot_run_enable), RisingEdge(dut.weight_load_error), Timer(15, unit="ms"))
    assert int(dut.boot_run_enable.value) == 1
    for _ in range(1030):
        await RisingEdge(dut.clk)
        await Timer(1, unit="ns")
        if int(dut.display_update.value) == 1:
            observed_payloads.add(int(dut.display_published.value))
            break
    assert len(observed_payloads)>=2
    dut._log.info("16 coherent periodic snapshots, exact1024edge cadence, actual boot transition PASS")
