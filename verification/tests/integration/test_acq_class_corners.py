"""Each modality rejects class6/7 after a full2048 real queue transaction."""
import cocotb
from cocotb.handle import Force,Release
from cocotb.triggers import FallingEdge,RisingEdge,Timer
from coverage.functional_coverage import cover
from tests.integration.test_acq_core import setup,step

@cocotb.test()
async def invalid_class_all_modalities_6_7(d):
    await setup(d)
    for ch in range(3):
        for invalid in (6,7):
            await step(d,rst_n=0,ddr_calib_ok=0,sample_valid=0)
            await step(d,rst_n=1)
            for i in range(2048):await step(d,sample_valid=1<<ch,samples=((i+100)&65535)<<(16*ch))
            await step(d,sample_valid=0,ddr_calib_ok=1)
            accepted=[]
            for _ in range(10000):
                await step(d)
                if int(d.sample_fire_seen.value):accepted.append(int(d.sample_seen.value))
                if int(d.u_core.state.value)==4:break
            else:raise AssertionError('target transaction did not reach WAIT')
            assert int(d.u_core.active_channel.value)==ch
            assert int(d.u_core.sample_count.value)==2048 and accepted==list(range(100,2148))
            assert int(d.weights_ready.value) and not int(d.result_valid.value)
            await FallingEdge(d.sys_clk)
            d.u_core.cnn_class_valid.value=Force(1);d.u_core.cnn_class.value=Force(invalid)
            await RisingEdge(d.sys_clk);await Timer(1,unit='ns')
            assert int(d.u_core.cnn_invalid_class_error.value)
            assert not int(d.result_valid.value) and not int(d.weights_ready.value)
            assert int(d.source_error_out.value)&28==28 and not int(d.source_valid_out.value)&28
            assert not int(d.cnn_timeout_error.value) and not int(d.model_integrity_error.value)
            await FallingEdge(d.sys_clk)
            d.u_core.cnn_class_valid.value=Release();d.u_core.cnn_class.value=Release()
            for _ in range(10):await step(d)
            assert int(d.u_core.state.value)==8 and int(d.u_core.cnn_invalid_class_error.value)
            assert not int(d.result_valid.value) and int(d.read_commands.value)==16
            cover(f'completion.acq_class_corners.invalid.{ch}.{invalid}',accepted_samples=2048)
