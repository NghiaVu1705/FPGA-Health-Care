"""T-CDC-02/03: external sequence/coherence oracle, directed coalescing, reset.
No lossless assertion for an unbackpressured producer. Payload embeds seq,
complement, mode/epoch relationships; receive must be an ordered unique subset.
"""
import os
import random
import cocotb
from cocotb.triggers import Timer, RisingEdge, FallingEdge, ReadOnly
from cocotb.utils import get_sim_time
from coverage.functional_coverage import cover


def payload(seq):
    return (seq << 32) | ((seq ^ 0xA55A) << 16) | ((~seq) & 65535)


class Bench:
    def __init__(self, dut, src_period=10, dst_period=14, phase=1):
        self.dut = dut
        self.src_period, self.dst_period, self.phase = src_period, dst_period, phase
        self.enabled = [True, True]
        self.sent = []
        self.got = []
        self.tasks = []
        self.cancelled = False

    async def clock(self, signal, period, phase, index):
        signal.value = 0
        await Timer(phase + 0.1, unit="ns")
        while True:
            signal.value = 1 if self.enabled[index] else 0
            await Timer(period / 2, unit="ns")
            signal.value = 0
            await Timer(period / 2, unit="ns")

    async def observe(self):
        while True:
            await RisingEdge(self.dut.dst_clk)
            await ReadOnly()
            if int(self.dut.dst_update.value):
                word = int(self.dut.dst_data.value)
                assert not self.cancelled, "ghost event during reset cancellation"
                assert word in self.sent, f"torn/unsubmitted word {word:016x}"
                if self.got:
                    assert word > self.got[-1], "duplicate/out-of-order snapshot"
                    cover('completion.cdc.ordered_unique')
                self.got.append(word)
                cover('completion.cdc.coherent_word')

    async def held_property(self):
        while True:
            await RisingEdge(self.dut.src_clk)
            # Pre-edge state: busy means the previous word cannot be overwritten.
            busy = int(self.dut.src_busy.value)
            active = int(self.dut.src_rst_n.value) and int(self.dut.dst_rst_n.value)
            # Unreset storage has no value contract until a word is in flight.
            # Keep the same held-word assertion whenever ownership is active.
            held = int(self.dut.src_data_r.value) if active and busy else None
            await ReadOnly()
            if active and busy:
                assert int(self.dut.src_data_r.value) == held, "payload changed before ACK"
                cover('completion.cdc.held_until_ack')

    async def start(self):
        d = self.dut
        d.src_update.value = 0
        d.src_data.value = 0
        d.src_rst_n.value = d.dst_rst_n.value = 0
        self.tasks = [cocotb.start_soon(self.clock(d.src_clk, self.src_period, 0, 0)),
                      cocotb.start_soon(self.clock(d.dst_clk, self.dst_period, self.phase, 1)),
                      cocotb.start_soon(self.observe()), cocotb.start_soon(self.held_property())]
        await Timer(3 * max(self.src_period, self.dst_period), unit="ns")
        d.src_rst_n.value = d.dst_rst_n.value = 1
        await self.drain()

    async def send(self, seq):
        await FallingEdge(self.dut.src_clk)
        self.dut.src_data.value = payload(seq)
        self.dut.src_update.value = 1
        self.sent.append(payload(seq))
        await FallingEdge(self.dut.src_clk)
        self.dut.src_update.value = 0

    async def drain(self):
        await Timer(20 * max(self.src_period, self.dst_period), unit="ns")

    def stop(self):
        for t in self.tasks:
            t.cancel()


@cocotb.test()
async def ratio_phase_pending_latest(dut):
    seed = int(os.getenv("COCOTB_RANDOM_SEED", "1"))
    rng = random.Random(seed)
    ratios = [(4, 18), (10, 10), (18, 4), (10, 13), (7, 11)]
    for src, dst in ratios:
        for phase in (0, 1, 3):
            b = Bench(dut, src, dst, phase)
            await b.start()
            # No coalescing for isolated requests: exact external oracle.
            for seq in range(1, 5):
                await b.send(seq)
                await b.drain()
            assert b.got == b.sent
            cover('completion.cdc.isolated_exact')
            # Paused destination: one held + exactly newest pending survive.
            b.enabled[1] = False
            await Timer(dst * 2, unit="ns")
            for seq in range(5, 25):
                await b.send(seq)
            assert len(b.got) == 4
            b.enabled[1] = True
            await b.drain()
            assert b.got == [payload(i) for i in (1, 2, 3, 4, 5, 24)]
            cover('completion.cdc.pending_latest')
            # Bursts, idle intervals and back-to-back high update cycles.
            for seq in range(25, 125):
                await FallingEdge(dut.src_clk)
                dut.src_update.value = 1
                dut.src_data.value = payload(seq)
                b.sent.append(payload(seq))
                if rng.random() < 0.25:
                    await FallingEdge(dut.src_clk)
                    dut.src_update.value = 0
                    await Timer(rng.randrange(1, 8) * src, unit="ns")
            await FallingEdge(dut.src_clk)
            dut.src_update.value = 0
            await b.drain()
            assert b.got[-1] == payload(124), "latest snapshot not eventually delivered"
            cover(f'completion.cdc.ratio.{src}_{dst}.phase.{phase}')
            count = len(b.got)
            await b.drain()
            assert len(b.got) == count, "extra idle pulse"
            cover('completion.cdc.no_idle_pulse')
            dut._log.info("seed=%d src=%sns dst=%sns phase=%sns submitted=%d received=%d coalesced=%d",
                          seed, src, dst, phase, len(b.sent), len(b.got), len(b.sent)-len(b.got))
            b.stop()


@cocotb.test()
async def one_sided_reset_every_transfer_phase(dut):
    # At 0..100 ns after update: held, pending, req sync, capture, ack sync, idle.
    for side in ("src", "dst", "both"):
        for delay in (0.2, 4.2, 10.2, 18.2, 26.2, 40.2, 70.2, 100.2):
            for paused in (None, "src", "dst"):
                b = Bench(dut)
                await b.start()
                if paused == "dst":
                    b.enabled[1] = False
                    await Timer(28, unit="ns")
                await b.send(1)
                await b.send(2)
                await Timer(delay, unit="ns")
                if paused == "src":
                    b.enabled[0] = False
                    await Timer(20, unit="ns")
                b.cancelled = True
                if side in ("src", "both"): dut.src_rst_n.value = 0
                if side in ("dst", "both"): dut.dst_rst_n.value = 0
                # Short asynchronous pulse intentionally need not span a clock.
                await Timer(0.8, unit="ns")
                assert int(dut.dst_update.value) == 0
                assert int(dut.dst_data.value) == 0
                dut.src_rst_n.value = dut.dst_rst_n.value = 1
                b.enabled[0] = b.enabled[1] = True
                b.sent.clear()
                b.got.clear()
                await b.drain()
                assert b.got == [], "cancelled epoch resurrected after reset"
                b.cancelled = False
                await b.send(100)
                await b.drain()
                assert b.got == [payload(100)]
                cover(f'completion.cdc.reset.{side}.delay.{delay}.pause.{paused or "none"}')
                b.stop()


@cocotb.test()
async def source_clock_pause_holds_pending(dut):
    b = Bench(dut)
    await b.start()
    b.enabled[1] = False
    await Timer(28, unit="ns")
    await b.send(1)
    await b.send(2)
    b.enabled[0] = False
    await Timer(20, unit="ns")
    b.enabled[1] = True
    await b.drain()
    assert b.got == [payload(1)], "source pause must hold pending until ACK can return"
    b.enabled[0] = True
    await b.drain()
    assert b.got == [payload(1), payload(2)]
    cover('completion.cdc.source_pause')
    b.stop()


@cocotb.test()
async def conditioned_release_and_fresh_startup(dut):
    """Retained payload must stay hidden across either reset with clocks stopped.

    Count local edges explicitly. Updates on release edges 1/2 are ignored;
    the first eligible source edge remains edge 3, with no extra receipt stage.
    """
    async def edge(clock):
        clock.value = 0
        await Timer(1, unit="ns")
        clock.value = 1
        await Timer(1, unit="ns")
        clock.value = 0
        await Timer(1, unit="ns")

    async def rounds(count):
        received = []
        for _ in range(count):
            await edge(dut.src_clk)
            await edge(dut.dst_clk)
            if int(dut.dst_update.value):
                received.append(int(dut.dst_data.value))
        return received

    dut.src_clk.value = dut.dst_clk.value = 0
    dut.src_rst_n.value = dut.dst_rst_n.value = 0
    dut.src_update.value = 0
    dut.src_data.value = 0
    await Timer(1, unit="ns")
    dut.src_rst_n.value = dut.dst_rst_n.value = 1
    await rounds(3)

    for side in ("src", "dst", "both"):
        for first in ("src", "dst"):
            # Establish nonzero old data, then reset while both clocks pause.
            dut.src_data.value = payload(501)
            dut.src_update.value = 1
            await edge(dut.src_clk)
            dut.src_update.value = 0
            assert await rounds(12) == [payload(501)]
            assert int(dut.dst_data_storage.value) == payload(501)
            reset_time = get_sim_time(unit="ps")
            if side in ("src", "both"):
                dut.src_rst_n.value = 0
            if side in ("dst", "both"):
                dut.dst_rst_n.value = 0
            # Settle delta cycles at the same timestamp, with no clock edge.
            await ReadOnly()
            assert get_sim_time(unit="ps") == reset_time
            assert int(dut.dst_data.value) == 0
            assert int(dut.dst_update.value) == 0
            assert int(dut.src_local_rst_n.value) == 0
            assert int(dut.dst_local_rst_n.value) == 0
            assert int(dut.dst_has_data.value) == 0
            # Storage really retained poison; the public zero is validity-gated.
            assert int(dut.dst_data_storage.value) == payload(501)
            await Timer(1, unit="ps")  # Leave read-only phase before driving.
            dut.src_data.value = payload(777)
            dut.src_update.value = 1
            dut.src_rst_n.value = dut.dst_rst_n.value = 1
            await Timer(1, unit="ns")
            for domain in (first, "dst" if first == "src" else "src"):
                clock = getattr(dut, domain + "_clk")
                release = getattr(dut, domain + "_local_rst_n")
                other = getattr(dut, ("dst" if domain == "src" else "src") + "_local_rst_n")
                for n in (1, 2):
                    await edge(clock)
                    assert int(release.value) == int(n == 2)
                    if domain == first:
                        assert int(other.value) == 0, "paused domain released without an edge"
                    assert int(dut.src_toggle.value) == 0
                    assert int(dut.dst_data.value) == 0
                    assert int(dut.dst_update.value) == 0
            dut.src_update.value = 0
            assert await rounds(8) == [], "recovery-only update became a request"
            assert int(dut.dst_has_data.value) == 0
            assert int(dut.dst_data.value) == 0
            # Cancel again to measure the exact first eligible source edge.
            dut.src_rst_n.value = 0
            await Timer(1, unit="ps")
            dut.src_rst_n.value = 1
            dut.src_data.value = payload(1001)
            dut.src_update.value = 1
            for n in (1, 2, 3):
                await edge(dut.src_clk)
                assert int(dut.src_toggle.value) == int(n == 3)
            dut.src_update.value = 0
            # Destination release takes two edges; req synchronization and
            # capture then take three more. Source clock is paused throughout.
            for n in range(1, 6):
                await edge(dut.dst_clk)
                assert int(dut.dst_update.value) == int(n == 5)
                assert int(dut.dst_data.value) == (payload(1001) if n == 5 else 0)
            assert await rounds(10) == []
            cover(f'continuous.cdc.local_reset.{side}.{first}_first')
