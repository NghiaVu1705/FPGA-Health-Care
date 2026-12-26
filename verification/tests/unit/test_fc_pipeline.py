"""Independent integer FC16->6 checks; no reference/oracle module is imported.

Inputs remain stable through logits_valid, as required by the unbuffered FC
interface. FC_TAP_CYCLES=2 is solely the sealed pre-change latency measurement;
the default 3 checks the new product/accumulate pipeline's exact latency.
"""
import json
import os
import random
from pathlib import Path

import cocotb
from cocotb.triggers import Timer
from coverage.functional_coverage import cover

C_IN, C_OUT = 16, 6
TAP_CYCLES = int(os.environ.get("FC_TAP_CYCLES", "3"))
LATENCY = C_OUT * (C_IN * TAP_CYCLES + 2) + C_OUT


def signed(value, bits):
    return (value + (1 << (bits - 1))) % (1 << bits) - (1 << (bits - 1))


def pack(values, bits):
    return sum((v % (1 << bits)) << (bits * i) for i, v in enumerate(values))


def expected(gap, weights, bias, shift):
    # Sum mathematical integers, then reduce the sum modulo 2^32. This is
    # equivalent to wrapping each addition, independent of the RTL sequencing.
    raw = [signed(bias[c] + sum(signed(gap[i] * weights[c][i], 16)
                               for i in range(C_IN)), 32) for c in range(C_OUT)]
    logits = [max(-127, min(127, n >> shift)) for n in raw]
    winner = max(range(C_OUT), key=lambda c: logits[c])  # First equal maximum.
    return logits, winner


def bias_case(values, shift=0):
    return [0] * C_IN, [[0] * C_IN for _ in range(C_OUT)], values, shift


async def tick(d, **values):
    d.sys_clk.value = 0
    for name, value in values.items():
        getattr(d, name).value = value
    await Timer(10, unit="ns")
    d.sys_clk.value = 1
    await Timer(10, unit="ns")


async def reset(d):
    await tick(d, rst_n=0, gap_valid=0, gap_in=0, w=0, b=0, shift=0)
    assert not int(d.logits_valid.value)
    await tick(d, rst_n=1)


async def frame(d, case, label, busy_pulses=()):
    gap, weights, bias, shift = case
    logits, winner = expected(*case)
    await tick(d, gap_valid=1, gap_in=pack(gap, 16),
               w=pack([v for row in weights for v in row], 8),
               b=pack(bias, 32), shift=shift)
    assert not int(d.logits_valid.value), (label, "valid on acceptance edge")
    for elapsed in range(1, LATENCY + 1):
        await tick(d, gap_valid=int(elapsed in busy_pulses))
        assert int(d.logits_valid.value) == int(elapsed == LATENCY), (label, elapsed, LATENCY)
    observed = [signed((int(d.logits.value) >> (8 * c)) & 255, 8) for c in range(C_OUT)]
    assert observed == logits, (label, observed, logits)
    assert int(d.class_out.value) == winner, (label, int(d.class_out.value), winner, logits)
    return {"case": label, "shift": shift, "latency_cycles": LATENCY,
            "logits": logits, "class": winner}


@cocotb.test()
async def shifts_signed_wrap_saturation_and_all_argmax_ties(d):
    await reset(d)
    results = []
    rails = [-32768, 32767, -257, 257, -400, 400, -1, 1] * 2
    rail_weights = [[[-128, 127, -1, 1, -127, 126][(c + i) % 6]
                     for i in range(C_IN)] for c in range(C_OUT)]
    for shift in range(32):
        if shift < 24:
            unit = 1 << shift
            biases = [127 * unit - 1, 127 * unit, 128 * unit,
                      -127 * unit - 1, -127 * unit, -126 * unit]
        else:
            biases = [-(1 << 31), -(1 << 31) + 1, -1, 0, (1 << 31) - 2, (1 << 31) - 1]
        results.append(await frame(d, bias_case(biases, shift), f"shift_bias_{shift}"))
        cover(f"demo.fc.shift_bias.{shift}")
        case = rails, rail_weights, [2147483647, -2147483648, 0, -1, 127, -128], shift
        results.append(await frame(d, case, f"shift_products_{shift}"))
        cover(f"demo.fc.shift_products.{shift}")

    # Hardcoded distinguishing examples: signed INT16 products, not full products.
    gap = [400, -400, 32767, -32768] + [0] * 12
    weights = [[0] * C_IN for _ in range(C_OUT)]
    for c, i, weight in [(0, 0, 127), (1, 1, 127), (2, 2, 127),
                         (3, 3, -128), (4, 3, 1), (5, 2, -128)]:
        weights[c][i] = weight
    case = gap, weights, [0] * C_OUT, 9
    assert expected(*case) == ([-29, 28, 63, 0, -64, 0], 2)
    results.append(await frame(d, case, "product_wrap_distinguishing"))
    cover("demo.fc.product_wrap_distinguishing")
    # Bias overflow must wrap before arithmetic shift/clamp.
    weights = [[1] + [0] * 15, [-1] + [0] * 15] + [[0] * 16 for _ in range(4)]
    case = [1] + [0] * 15, weights, [2147483647, -2147483648, -128, -127, 127, 128], 0
    assert expected(*case) == ([-127, 127, -127, -127, 127, 127], 1)
    results.append(await frame(d, case, "accumulator_wrap_distinguishing"))
    cover("demo.fc.accumulator_wrap_distinguishing")

    for sign in ("positive", "negative"):
        for winner in range(C_OUT):
            biases = [-100] * C_OUT
            biases[winner] = 100 if sign == "positive" else -1
            results.append(await frame(d, bias_case(biases), f"winner_{sign}_{winner}"))
            cover(f"demo.fc.winner.{sign}.{winner}")
        for first in range(C_OUT):
            for second in range(first + 1, C_OUT):
                biases = [-100] * C_OUT
                biases[first] = biases[second] = 70 if sign == "positive" else -2
                results.append(await frame(d, bias_case(biases), f"tie_{sign}_{first}_{second}"))
                cover(f"demo.fc.tie.{sign}.{first}.{second}")
    for value in (0, -127, 127):
        results.append(await frame(d, bias_case([value] * C_OUT), f"all_equal_{value}"))
        cover(f"demo.fc.all_equal.{value}")
    for _ in range(LATENCY + 2):
        await tick(d, gap_valid=0)
        assert not int(d.logits_valid.value), "duplicate result without new acceptance"
    cover("demo.fc.no_duplicate_result")
    (Path(os.environ["RUN_ROOT"]) / "fc_arithmetic_metrics.json").write_text(
        json.dumps({"sys_clk_hz": 50000000, "C_IN": C_IN, "C_OUT": C_OUT,
                    "tap_cycles": TAP_CYCLES, "frames": results}, indent=2))


@cocotb.test()
async def repeated_frames_busy_requests_and_reset_recovery(d):
    await reset(d)
    rng = random.Random(11092026)
    results = []
    for index in range(64):
        case = ([rng.randrange(-32768, 32768) for _ in range(C_IN)],
                [[rng.randrange(-128, 128) for _ in range(C_IN)] for _ in range(C_OUT)],
                [rng.randrange(-(1 << 31), 1 << 31) for _ in range(C_OUT)], index % 32)
        # Launch each next frame on the first edge after the previous valid.
        results.append(await frame(d, case, f"repeat_{index}", busy_pulses=(1, 2, 3, LATENCY - 1)))
    cover("demo.fc.repeated_64_frames", frames=64)
    cover("demo.fc.busy_requests_ignored")
    for elapsed in (1, TAP_CYCLES, C_IN * TAP_CYCLES + 1, LATENCY - 1):
        await tick(d, gap_valid=1, gap_in=0, w=0, b=0, shift=0)
        for _ in range(elapsed):
            await tick(d, gap_valid=0)
        await reset(d)
        for _ in range(LATENCY + 1):
            await tick(d)
            assert not int(d.logits_valid.value), "reset allowed old result"
        results.append(await frame(d, bias_case([-3, -2, -1, 0, 1, 2]), f"reset_after_{elapsed}"))
    cover("demo.fc.reset_cancels_and_recovers", phases=4)
    (Path(os.environ["RUN_ROOT"]) / "fc_repeated_metrics.json").write_text(
        json.dumps({"tap_cycles": TAP_CYCLES, "frames": results}, indent=2))
