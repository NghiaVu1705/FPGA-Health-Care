"""Open-drain I2C thresholds, reset positions, unsupported reads and ACK chaining."""
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import Timer,RisingEdge,ReadOnly
from coverage.functional_coverage import cover

@cocotb.test()
async def thresholds_reset_unsupported_read_and_sequential_ack(d):
    d.rst_n.value=0;d.scl.value=1;d.sda_drive_low.value=0
    cocotb.start_soon(Clock(d.sys_clk,20,unit='ns').start())
    async def monitor():
        while True:
            await RisingEdge(d.sys_clk);await ReadOnly()
            # Any active-high slave drive would conflict with master LOW and
            # resolve X, rejected here. The RTL output assignment is also 0/Z.
            if int(d.sda_drive_low.value):assert int(d.sda_in.value)==0
    cocotb.start_soon(monitor())
    async def wait():await Timer(5000,unit='ns')
    await wait();d.rst_n.value=1;await wait()
    async def start():
        d.sda_drive_low.value=0;d.scl.value=1;await wait()
        d.sda_drive_low.value=1;await wait();d.scl.value=0;await wait()
    async def stop():
        d.scl.value=0;d.sda_drive_low.value=1;await wait()
        d.scl.value=1;await wait();d.sda_drive_low.value=0;await wait()
    async def bits(v,count=8):
        for i in range(7,7-count,-1):
            d.sda_drive_low.value=not((v>>i)&1);await wait()
            d.scl.value=1;await wait();d.scl.value=0;await wait()
    async def byte(v):
        await bits(v);d.sda_drive_low.value=0;await wait();d.scl.value=1;await wait()
        ack=int(d.sda_in.value)==0;d.scl.value=0;await wait();return ack
    async def write(reg,v,ack=True):
        await start();assert await byte(0x90);assert await byte(reg)
        assert await byte(v)==ack;await stop()
    async def read(ack=False):
        v=0
        for _ in range(8):
            d.sda_drive_low.value=0;await wait();d.scl.value=1;await wait()
            v=(v<<1)|int(d.sda_in.value);d.scl.value=0;await wait()
        d.sda_drive_low.value=ack;await wait();d.scl.value=1;await wait()
        d.scl.value=0;await wait();d.sda_drive_low.value=0;await wait();return v
    await write(0,255,False)
    assert int(d.spo2_raw.value)==255 and not int(d.spo2_valid.value)
    assert int(d.input_invalid.value) and int(d.protocol_error_count.value)==1
    cover('completion.serial_i2c_corners.spo2_255')
    for val in (0,69,70,71,72,73,74,75,76,77,78,79,255):
        before=int(d.accepted_count.value)
        await write(1,val)
        assert int(d.temp_raw.value)==val and int(d.temp_valid.value)
        assert int(d.accepted_count.value)==before+1
        await start();assert await byte(0x90);assert await byte(1)
        await start();assert await byte(0x91);assert await read()==val;await stop()
        cover(f'completion.serial_i2c_corners.temp.{val}')
    before=int(d.accepted_count.value);errors=int(d.protocol_error_count.value)
    await start();assert await byte(0x90);assert not await byte(7)
    await start();assert not await byte(0x91);await stop()
    assert int(d.accepted_count.value)==before and int(d.protocol_error_count.value)==errors+2
    cover('completion.serial_i2c_corners.unsupported_register_read')
    await write(0,98);await write(1,74)
    await start();assert await byte(0x90);assert await byte(0)
    await start();assert await byte(0x91)
    assert await read(True)==98 and await read(False)==74
    await stop();cover('completion.serial_i2c_corners.sequential_ack_read')
    for phase in ('address','register','data'):
        await start()
        if phase!='address':assert await byte(0x90)
        if phase=='data':assert await byte(0)
        await bits({'address':0x90,'register':0,'data':95}[phase],4)
        d.rst_n.value=0;await wait();d.scl.value=1;d.sda_drive_low.value=0;await wait()
        d.rst_n.value=1;await wait()
        assert int(d.spo2_raw.value)==98 and int(d.temp_raw.value)==72
        assert not int(d.spo2_valid.value) and not int(d.temp_valid.value)
        assert int(d.accepted_count.value)==int(d.protocol_error_count.value)==0
        await write(0,97)
        assert int(d.spo2_raw.value)==97 and int(d.spo2_valid.value)
        assert int(d.accepted_count.value)==1
        cover(f'completion.serial_i2c_corners.reset_midbyte.{phase}')
    cover('completion.serial_i2c_corners.open_drain_low_dominates')
