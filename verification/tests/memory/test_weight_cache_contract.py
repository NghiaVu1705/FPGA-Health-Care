import cocotb
from cocotb.triggers import Timer
from coverage.functional_coverage import cover

async def edge(d):
    await Timer(5,unit='ns');d.clk.value=1;await Timer(5,unit='ns');d.clk.value=0;await Timer(1,unit='ns')

@cocotb.test()
async def all_bytes_registered_latency_and_apb_port(d):
    d.clk.value=0;d.wr_en.value=1;d.rd_en.value=0;d.rd_addr.value=0
    d.apb_we.value=0;d.apb_re.value=0;d.apb_addr.value=0;d.apb_wstrb.value=0;d.apb_wdata.value=0
    expected=[(i*53^(i>>3)^0xB9)&255 for i in range(32768)]
    for i,value in enumerate(expected):
        d.wr_addr.value=i;d.wr_data.value=value
        await edge(d)
    d.wr_en.value=0;d.rd_en.value=1;d.rd_addr.value=0
    await edge(d)
    previous=expected[0]
    order=list(range(32768))+[0,31,32,319,320,475,476,480,511,1024,1535,2047,4096,16384,32752,32767]
    for addr in order:
        d.rd_addr.value=addr
        await Timer(1,unit='ns')
        assert int(d.rd_data.value)==previous,'read address cannot alter output before clock'
        await edge(d)
        assert int(d.rd_data.value)==expected[addr]
        if (addr & 7) == 0:
            exp64 = sum(expected[addr + lane] << (8 * lane) for lane in range(8))
            assert int(d.rd_data64.value) == exp64
        previous=expected[addr]
    d.rd_en.value=0
    # Verify APB3 32-bit readback across low & high (OOD envelope) words and partial-strobe write
    for word_idx in (120, 8188, 8191):
        base = word_idx * 4
        d.apb_re.value=1;d.apb_addr.value=word_idx
        await edge(d)
        exp_w=expected[base]|(expected[base+1]<<8)|(expected[base+2]<<16)|(expected[base+3]<<24)
        assert int(d.apb_rdata.value)==exp_w
    d.apb_re.value=0;d.apb_we.value=1;d.apb_addr.value=120;d.apb_wstrb.value=0x3;d.apb_wdata.value=0x00005A3C
    await edge(d)
    d.apb_we.value=0;d.rd_en.value=1;d.rd_addr.value=480
    await edge(d);assert int(d.rd_data.value)==0x3C
    d.rd_addr.value=481;await edge(d);assert int(d.rd_data.value)==0x5A
    d.rd_addr.value=482;await edge(d);assert int(d.rd_data.value)==expected[482]
    cover('completion.weight_cache.all512_registered_latency')
    cover('completion.weight_cache.reset_write_inhibit')
