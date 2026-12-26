"""Negative control injections are explicit; never used for positive parity.
Direct presets of watchdog counters exercise 1,000,000-cycle target boundaries
without spending 20ms of simulated empty cycles per boundary. All frames retain
2048 actual queue/sample handshakes. Forced CNN signals emulate fault responses.
"""
import cocotb
from coverage.functional_coverage import cover
from cocotb.handle import Force,Release
from cocotb.triggers import FallingEdge,RisingEdge,Timer
from tests.integration.test_acq_core import setup,step

async def fresh_frame(d):
    await step(d,rst_n=0,sample_valid=0,flush=0,ddr_calib_ok=0,response_hold=0)
    await step(d,rst_n=1)
    for i in range(2048):await step(d,sample_valid=1,samples=(i*71+7)&65535)
    await step(d,sample_valid=0,ddr_calib_ok=1)

async def state(d,n,limit=60000):
    for _ in range(limit):
        if int(d.u_core.state.value)==n:return
        await step(d)
    raise AssertionError((n,int(d.u_core.state.value)))

async def inject(d, **values):
    """Place control-only fault responses before an edge and verify receipt.

    Verilator's VPI force on the driven core wires is not effective in this
    build. Deposit into the timed CNN stub's producer registers for one edge;
    its normal sequential driver resumes on that edge. No datapath oracle,
    core state, or accepted-sample count is changed by this adapter.
    """
    verilator = cocotb.SIM_NAME.lower().startswith("verilator")
    for k, v in values.items():
        if verilator and isinstance(v, Release):
            continue  # Producer deposits expire at the next sequential write.
        if verilator and isinstance(v, Force):
            if k in ("cnn_done", "cnn_class"):
                producer = "done" if k == "cnn_done" else "class_out"
                getattr(d.u_core.u_shared_cnn, producer).value = v.value
            else:
                raise AssertionError(f"No verified producer adapter for {k}")
        else:
            getattr(d.u_core, k).value = v
    await Timer(1, unit="ns")
    for k, v in values.items():
        if not isinstance(v, Release):
            expected = v.value if isinstance(v, Force) else v
            assert int(getattr(d.u_core, k).value) == expected, (k, expected, "injection not received")

async def edge(d,**values):
    await FallingEdge(d.sys_clk)
    await inject(d, **values)
    await RisingEdge(d.sys_clk);await Timer(1,unit='ns')

@cocotb.test()
async def cancellation_all_phases_and_result_same_edge(d):
    await setup(d)
    for phase in (0,1,3,4):
        await fresh_frame(d);await state(d,phase)
        if phase==3:
            for _ in range(17):await step(d)
            assert int(d.u_core.sample_count.value)>0
        await step(d,flush=1)
        assert not int(d.result_valid.value) and not int(d.queue_valid.value)
        assert not int(d.weights_ready.value)
        await step(d,flush=0)
        for _ in range(60000):
            await step(d)
            if int(d.u_core.state.value)==6:
                for _ in range(8): await step(d)
                break
        assert int(d.u_core.state.value)==6 and not int(d.result_valid.value)
        assert int(d.occupancies.value)==0 and int(d.queues[0].q.epoch.value)==1
        # Late output after cancellation is never adopted as a new result.
        await edge(d,cnn_done=Force(1),cnn_class=Force(2))
        assert not int(d.result_valid.value)
        cover(f"completion.acq_faults.cancel_phase.{phase}", late_result_rejected=True)
        await edge(d,cnn_done=Release(),cnn_class=Release())
    await fresh_frame(d);await state(d,4)
    await FallingEdge(d.sys_clk)
    d.flush.value=1
    await inject(d,cnn_done=Force(1),cnn_class=Force(2))
    await RisingEdge(d.sys_clk);await Timer(1,unit='ns')
    assert not int(d.result_valid.value) and not int(d.weights_ready.value)
    cover("completion.acq_faults.cancel_result_same_edge")
    await edge(d,cnn_done=Release(),cnn_class=Release())

@cocotb.test()
async def watchdog_success_timeout_and_invalid_class(d):
    await setup(d)
    # Real 2,048 B DDR3 prefetch + pipeline flush before ST_COLLECT -> ST_WAIT.
    await fresh_frame(d);await state(d,4)
    assert int(d.u_core.sample_count.value)==2048
    # success on the exact last permitted edge takes priority over timeout.
    await edge(d,wait_count=999999,cnn_done=Force(1),cnn_class=Force(2))
    assert int(d.result_valid.value) and not int(d.cnn_timeout_error.value)
    await edge(d,cnn_done=Release(),cnn_class=Release())
    cover("completion.acq_faults.success_at_deadline", injection="counter/CNN response preset")
    # N-1 edge has no timeout; Nth edge times out; N+1 late result rejected.
    await fresh_frame(d);await state(d,4)
    await edge(d,wait_count=999998,cnn_done=Force(0))
    assert not int(d.cnn_timeout_error.value)
    cover("completion.acq_faults.no_timeout_before_deadline")
    await edge(d,cnn_done=Force(0))
    assert int(d.cnn_timeout_error.value) and not int(d.weights_ready.value)
    cover("completion.acq_faults.timeout_at_deadline")
    await edge(d,cnn_done=Force(1),cnn_class=Force(2))
    assert not int(d.result_valid.value)
    cover("completion.acq_faults.late_result_rejected")
    await edge(d,cnn_done=Release(),cnn_class=Release())
    # Invalid classifier indices do not map to a disease or fresh result.
    for invalid in (6,7):
        await fresh_frame(d);await state(d,4)
        await edge(d,cnn_done=Force(1),cnn_class=Force(invalid))
        assert not int(d.result_valid.value) and int(d.u_core.cnn_invalid_class_error.value)
        assert not int(d.cnn_timeout_error.value)
        cover(f"completion.acq_faults.invalid_class.{invalid}")
        await edge(d,cnn_done=Release(),cnn_class=Release())

@cocotb.test()
async def prefetch_crc_corruption_missing_expected_and_revocation(d):
    await setup(d)
    expected=int(d.expected_eeg_crc.value)
    for kind in ('one_byte_corrupt','wrong_expected','missing_valid'):
        d.expected_eeg_crc.value=expected ^ int(kind=='wrong_expected')
        d.expected_model_crc_valid.value=int(kind!='missing_valid')
        d.inject_prefetch_corruption.value=int(kind=='one_byte_corrupt')
        await fresh_frame(d)
        pipe_seen=False
        for _ in range(60000):
            await step(d)
            pipe_seen |= bool(int(d.u_core.pipe_run_cnn.value))
            if int(d.model_integrity_error.value):break
        assert int(d.model_integrity_error.value),kind
        assert not pipe_seen,'bad tile was allowed to release CNN'
        assert not int(d.weights_ready.value) and not int(d.result_valid.value)
        assert int(d.u_core.state.value)==8 and int(d.read_commands.value)==1024
        assert not int(d.cnn_timeout_error.value) and not int(d.u_core.cnn_invalid_class_error.value)
        d.expected_eeg_crc.value=expected;d.expected_model_crc_valid.value=1;d.inject_prefetch_corruption.value=0
        for _ in range(10):await step(d)
        assert int(d.model_integrity_error.value) and int(d.read_commands.value)==1024
        cover(f"completion.acq_faults.integrity_reject.{kind}", before_cnn_load=True, sticky=True)
    # Revoking expected metadata after validated prefetch cancels before/within collect.
    for phase in (1,3):
        d.expected_eeg_crc.value=expected;d.expected_model_crc_valid.value=1;d.inject_prefetch_corruption.value=0
        await fresh_frame(d);await state(d,phase)
        await step(d,expected_model_crc_valid=0)
        assert int(d.model_integrity_error.value) and not int(d.weights_ready.value)
        assert not int(d.result_valid.value) and int(d.u_core.state.value)==8
        cover(f"completion.acq_faults.integrity_revoke.{phase}")

    # Revocation while a native response is outstanding must drain/quarantine,
    # not blindly reset the prefetcher and reassign a late response.
    d.expected_model_crc_valid.value=1
    await fresh_frame(d)
    await step(d,response_hold=1)
    for _ in range(30):
        await step(d)
        if int(d.read_commands.value)==1:break
    await step(d,expected_model_crc_valid=0)
    assert int(d.model_integrity_error.value) and int(d.u_core.state.value)==7
    await step(d,response_hold=0)
    for _ in range(60000):
        await step(d)
        if int(d.u_core.state.value)==8 and int(d.read_commands.value)==1024:
            for _ in range(8): await step(d)
            break
    assert int(d.read_commands.value)==1024 and int(d.u_core.state.value)==8
    assert not int(d.weight_prefetch_error.value) and not int(d.result_valid.value)
    cover("completion.acq_faults.integrity_outstanding_drain", read_commands=1024)
