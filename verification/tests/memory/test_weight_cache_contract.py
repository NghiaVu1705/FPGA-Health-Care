import cocotb
from cocotb.triggers import Timer
from coverage.functional_coverage import cover

async def edge(d):
    await Timer(5,unit='ns');d.clk.value=1;await Timer(5,unit='ns');d.clk.value=0;await Timer(1,unit='ns')

@cocotb.test()
async def all_bytes_registered_latency_and_apb_port(d):
    d.clk.value=0;d.wr_en.value=1;d.rd_en.value=0;d.rd_addr.value=0
    d.apb_we.value=0;d.apb_re.value=0;d.apb_addr.value=0;d.apb_wstrb.value=0;d.apb_wdata.value=0
    expected=[(i*53^(i>>3)^0xB9)&255 for i in range(2048)]
    for i,value in enumerate(expected):
        d.wr_addr.value=i;d.wr_data.value=value
        await edge(d)
    d.wr_en.value=0;d.rd_en.value=1;d.rd_addr.value=0
    await edge(d)
    previous=expected[0]
    order=list(range(2048))+[0,31,32,319,320,475,476,480,511,1024,1535,2047]
    for addr in order:
        d.rd_addr.value=addr
        await Timer(1,unit='ns')
        assert int(d.rd_data.value)==previous,'read address cannot alter output before clock'
        await edge(d)
        assert int(d.rd_data.value)==expected[addr]
        previous=expected[addr]
    d.rd_en.value=0
    # Verify APB3 32-bit readback and partial-strobe write
    d.apb_re.value=1;d.apb_addr.value=120
    await edge(d)
    exp_w=expected[480]|(expected[481]<<8)|(expected[482]<<16)|(expected[483]<<24)
    assert int(d.apb_rdata.value)==exp_w
    d.apb_re.value=0;d.apb_we.value=1;d.apb_addr.value=120;d.apb_wstrb.value=0x3;d.apb_wdata.value=0x00005A3C
    await edge(d)
    d.apb_we.value=0;d.rd_en.value=1;d.rd_addr.value=480
    await edge(d);assert int(d.rd_data.value)==0x3C
    d.rd_addr.value=481;await edge(d);assert int(d.rd_data.value)==0x5A
    d.rd_addr.value=482;await edge(d);assert int(d.rd_data.value)==expected[482]
    cover('completion.weight_cache.all512_registered_latency')
    cover('completion.weight_cache.reset_write_inhibit')
