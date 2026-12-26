"""T-DEC-01/02/03 UNIT scope; core independently owns timestamp freshness.
Oracle uses Python deque/Counter, not RTL shift/count implementation.
"""
from collections import Counter, deque
import itertools
import random
import cocotb
from cocotb.triggers import Timer
from coverage.functional_coverage import cover


class Bench:
    def __init__(self, d):
        self.d = d
        self.history = deque(maxlen=5)
        self.fault = 0
        self.last = (0, 0, 0)

    async def tick(self, values=(0,0,0,0,0), event=0, valid=31, stale=0, error=0, clear=0, reset=0):
        d = self.d
        d.sys_clk.value = 0
        d.rst_n.value = not reset
        d.epoch_clear.value = clear
        d.classes_valid.value = event
        d.source_valid.value = valid
        d.source_stale.value = stale
        d.source_error.value = error
        for name, val in zip(("eeg", "ecg", "emg", "spo2", "temp"), values):
            getattr(d, name+"_class").value = val
        await Timer(5, unit="ns")
        d.sys_clk.value = 1
        await Timer(5, unit="ns")
        bad = 3 in values
        meta = valid == 31 and stale == 0 and error == 0
        eligible = event and meta and not bad
        trigger = sum((v != 0) << (4-i) for i,v in enumerate(values))
        if clear or reset:
            self.history.clear()
            self.fault = 0
            self.last = (0,0,0)
            eligible = False
        else:
            self.fault |= event and bad
            if eligible:
                self.history.append(max(values))
                counts = Counter(self.history)
                winner = max(counts, key=lambda v:(counts[v],v))
                n = counts[winner]
                self.last = (winner, 2 if n >= 4 else 1 if n == 3 else 0, trigger)
            elif event and meta and bad:
                self.last = (2, 0, trigger)
        expected_valid = len(self.history) == 5 and meta and not bad and not self.fault and not clear
        assert int(d.warmup_count.value) == len(self.history)
        assert int(d.decision_update.value) == bool(eligible)
        assert int(d.decision_valid.value) == bool(expected_valid)
        assert int(d.invalid_code_fault.value) == bool(self.fault)
        assert (int(d.class_out.value), int(d.confidence.value), int(d.triggered_sensors.value)) == self.last
        if eligible:
            cover(f'completion.dec.warmup.{len(self.history)}')
            if len(self.history)==5:
                cover(f'completion.dec.winner.{self.last[0]}')
                cover(f'completion.dec.confidence.{self.last[1]}')
                if sum(n==max(counts.values()) for n in counts.values())>1:
                    cover(f'completion.dec.tie_high.{self.last[0]}')
        elif event and meta and bad and not (clear or reset):
            cover('completion.dec.invalid_fallback_no_vote')


@cocotb.test()
async def warmup_freshness_event_atomicity(dut):
    b = Bench(dut)
    await b.tick(reset=1)
    for count in range(5):
        await b.tick((2,0,0,0,0), event=1)
        assert int(dut.decision_valid.value) == (count == 4)
    for mask in (1,2,4,8,16):
        await b.tick(valid=31 ^ mask, event=1)
        cover(f'completion.dec.missing.{mask}')
        await b.tick(stale=mask, event=1)
        cover(f'completion.dec.stale.{mask}')
        await b.tick(error=mask, event=1)
        cover(f'completion.dec.error.{mask}')
    # Arbitrary polls do not push history; freshness can fall without an event.
    for _ in range(20): await b.tick((0,0,0,0,0))
    cover('completion.dec.poll_no_vote')
    await b.tick(clear=1, event=1)
    cover('completion.dec.epoch_clear_priority')
    # Any single missing source blocks eligible events after epoch cancellation.
    for missing in range(5):
        for _ in range(6): await b.tick(event=1, valid=31 ^ (1 << missing))
    # Simultaneous new CNN/vitals values form ONE max event.
    await b.tick((0,0,0,0,2), event=1)
    assert int(dut.warmup_count.value) == 1
    cover('completion.dec.atomic_single_event')
    for _ in range(4): await b.tick(event=1)
    # New stale/invalid state never makes old last-good fresh.
    await b.tick(stale=31)
    cover('completion.dec.async_stale_invalidation')
    await b.tick(error=31)
    cover('completion.dec.async_fault_invalidation')


@cocotb.test()
async def independent_temporal_vote_exhaustive(dut):
    b = Bench(dut)
    await b.tick(reset=1)
    # Every length-five severity history includes all ties/confidence counts.
    for history in itertools.product(range(3), repeat=5):
        await b.tick(clear=1)
        for i, sev in enumerate(history):
            values = [0] * 5
            values[i] = sev
            await b.tick(values, event=1)
    cover('completion.dec.all_243_temporal_histories')
    # All input severity combinations, invalid3 fallback and metadata fault.
    for values in itertools.product(range(4), repeat=5):
        await b.tick(clear=1)
        await b.tick(values, event=1)
    cover('completion.dec.all_1024_source_combinations')
    rng = random.Random(57)
    await b.tick(clear=1)
    for _ in range(500):
        await b.tick(tuple(rng.randrange(3) for _ in range(5)), event=rng.randrange(2))
