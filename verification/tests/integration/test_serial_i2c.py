import cocotb
from coverage.functional_coverage import cover
from cocotb.clock import Clock
from cocotb.triggers import Timer

@cocotb.test()
async def open_drain_validity_readback_abort(d):
    d.rst_n.value=0;d.scl.value=1;d.sda_drive_low.value=0
    cocotb.start_soon(Clock(d.sys_clk,20,unit='ns').start())
    async def wait():await Timer(5000,unit='ns')
    await wait();d.rst_n.value=1;await wait()
    assert not int(d.spo2_valid.value) and not int(d.temp_valid.value)
    cover("completion.serial_i2c.defaults_invalid")
    async def start():
        d.sda_drive_low.value=0;d.scl.value=1;await wait()
        d.sda_drive_low.value=1;await wait();d.scl.value=0;await wait()
    async def stop():
        d.scl.value=0;d.sda_drive_low.value=1;await wait()
        d.scl.value=1;await wait();d.sda_drive_low.value=0;await wait()
    async def byte(v):
        for i in range(7,-1,-1):
            d.sda_drive_low.value=not ((v>>i)&1);await wait()
            d.scl.value=1;await wait();d.scl.value=0;await wait()
        d.sda_drive_low.value=0;await wait();d.scl.value=1;await wait()
        ack=int(d.sda_in.value)==0
        d.scl.value=0;await wait()
        return ack
    async def write(reg,v,good=True):
        await start();assert await byte(0x90);assert await byte(reg)
        assert await byte(v)==good;await stop()
    for v in (0,89,90,94,95,100):
        await write(0,v);assert int(d.spo2_raw.value)==v and int(d.spo2_valid.value)
        cover(f"completion.serial_i2c.spo2.{v}")
    stamp=int(d.spo2_timestamp.value)
    await write(0,101,False)
    assert not int(d.spo2_valid.value) and int(d.input_invalid.value)
    cover("completion.serial_i2c.invalid_spo2_nack")
    await write(0,98);await write(1,74)
    assert int(d.temp_valid.value) and int(d.temp_timestamp.value)>=stamp
    assert int(d.temp_raw.value)==74 and int(d.spo2_valid.value)
    cover("completion.serial_i2c.separate_vitals_timestamps")
    # Pointer write followed by repeated START/read, slave releases for NACK.
    await start();assert await byte(0x90);assert await byte(0)
    await start();assert await byte(0x91)
    read=0
    for _ in range(8):
        d.sda_drive_low.value=0;await wait();d.scl.value=1;await wait()
        read=(read<<1)|int(d.sda_in.value)
        d.scl.value=0;await wait()
    d.sda_drive_low.value=0;await wait();d.scl.value=1;await wait();d.scl.value=0;await wait()
    await stop();assert read==98
    cover("completion.serial_i2c.repeated_start_read_nack")
    before=int(d.accepted_count.value)
    await start();assert not await byte(0x92);await stop()
    assert int(d.accepted_count.value)==before and int(d.spo2_raw.value)==98
    cover("completion.serial_i2c.invalid_address")
    await start();assert await byte(0x90);assert not await byte(7);await stop()
    assert int(d.accepted_count.value)==before and int(d.spo2_raw.value)==98
    cover("completion.serial_i2c.invalid_register")
    await start();assert await byte(0x90);assert await byte(0)
    for bit in (1,0,0,1):
        d.sda_drive_low.value=not bit;await wait();d.scl.value=1;await wait();d.scl.value=0;await wait()
    await stop()
    assert int(d.spo2_raw.value)==98 and int(d.accepted_count.value)==before
    assert int(d.protocol_error_count.value)==3
    cover("completion.serial_i2c.partial_abort")
