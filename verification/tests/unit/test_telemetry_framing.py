"""Atomic telemetry bytes and cancellation; payload is not a lossless event log."""
import random
import cocotb
from cocotb.triggers import Timer


async def edge(dut):
    dut.clk.value = 0
    await Timer(10, unit="ns")
    dut.clk.value = 1
    await Timer(10, unit="ns")


async def reset(dut):
    dut.clk.value = 0
    dut.rst_n.value = 0
    dut.tx_ready.value = 0
    dut.snapshot.value = 0
    await edge(dut)
    dut.rst_n.value = 1


def packet(payload):
    body = bytes.fromhex("c33c0180") + payload
    checksum = 0
    for value in body:
        checksum ^= value
    return body + bytes([checksum])


@cocotb.test()
async def atomic_bytes_stalls_reset_and_counter(dut):
    await reset(dut)
    rng = random.Random(4701)
    payload = bytes(range(128))
    dut.snapshot.value = int.from_bytes(payload, "little")
    await edge(dut)
    assert int(dut.tx_valid.value) == 1
    received = []
    previous_stall = None
    for cycle in range(1000):
        valid, data = int(dut.tx_valid.value), int(dut.tx_data.value)
        if previous_stall is not None:
            assert valid and data == previous_stall, "byte changed during stall"
        ready = rng.randrange(4) != 0
        dut.tx_ready.value = ready
        previous_stall = data if valid and not ready else None
        if valid and ready:
            received.append(data)
        # Live inputs change throughout transmit, but the packet must stay atomic.
        dut.snapshot.value = rng.getrandbits(1024)
        await edge(dut)
        if len(received) == 133:
            break
    assert bytes(received) == packet(payload)
    assert int(dut.packet_count.value) == 1
    assert int(dut.tx_valid.value) == 0

    # Coordinated reset in the middle of a stalled packet cancels it completely.
    dut.tx_ready.value = 0
    for _ in range(500):
        await edge(dut)
        if int(dut.tx_valid.value):
            break
    assert int(dut.tx_valid.value)
    await reset(dut)
    assert not int(dut.tx_valid.value)
    assert int(dut.packet_count.value) == 0
    payload = bytes(reversed(range(128)))
    dut.snapshot.value = int.from_bytes(payload, "little")
    await edge(dut)
    received = []
    dut.tx_ready.value = 1
    for _ in range(133):
        assert int(dut.tx_valid.value)
        received.append(int(dut.tx_data.value))
        await edge(dut)
    assert bytes(received) == packet(payload)
    assert not int(dut.tx_valid.value)
    assert int(dut.packet_count.value) == 1
    dut._log.info("133-byte atomic packets: exact little-endian payload/XOR, random stalls and reset cancellation PASS")
