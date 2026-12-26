// ae350_soc_wrapper.v - Clean Verilog-2001 wrapper around Gowin RiscV_AE350_SOC_Top
//
// Provides:
//   - PLL_R[0] clock generation (50 MHz -> 800 MHz CORE_CLK, 50 MHz AHB/DDR/APB)
//   - 32.768 kHz RTC divider (mark `rtc_clk_r` LOCAL_CLOCK in CST)
//   - Lock-qualified synchronous POR/HW reset release
//   - Extended APB3 master interface (0xF800_0000..0xFBFF_FFFF)
//   - 16 PLIC user interrupts (EXT_INT[15:0])
//   - UART1 (onboard BL616 USB-UART: P15 TX / N16 RX with -use_cpu_as_gpio 1)
//   - UART2 (PMOD1 J24 telemetry: B24 TX / H14 RX)
//   - Split 32-bit GPIO (GPIO_IN / GPIO_OE / GPIO_OUT)
//   - JTAG TAP and unused UART modem control signals tied to safe idle levels
//
// Synthesis files required alongside this wrapper:
//   - $IDE/ipcore/RiscV_AE350_SOC/data/riscv_ae350_top.v
//   - $IDE/ipcore/RiscV_AE350_SOC/data/riscv_ae350_soc.v
//   - $IDE/ipcore/RiscV_AE350_SOC/data/gw_itcm.v
//   - $IDE/ipcore/RiscV_AE350_SOC/data/gw_dtcm.v
//   - rtl/gowin_ip/pll_init.v
//   - rtl/gowin_ip/ae350/ae350_pll.v
//   - include_path: rtl/gowin_ip/ae350;$IDE/ipcore/RiscV_AE350_SOC/data

module ae350_soc_wrapper (
    input  wire        clk_50m,      // 50 MHz board oscillator (P16)
    input  wire        ext_rst_n,    // Active-low board reset (K16)

    // Clock & reset status outputs
    output wire        pll_lock,
    output wire        bus_clk_50m,  // Shared 50 MHz AHB/DDR/APB clock from PLL_R[0]
    output wire        ae350_rstn_o, // Lock-qualified active-low reset fed to AE350

    // PLIC extended interrupts (sampled on bus clock)
    input  wire [15:0] ext_int,

    // Extended APB3 master interface (0xF800_0000 - 0xFBFF_FFFF)
    output wire        apb_pclk,
    output wire        apb_prstn,
    output wire        apb_psel,
    output wire        apb_penable,
    output wire        apb_pwrite,
    output wire [31:0] apb_paddr,
    output wire [31:0] apb_pwdata,
    output wire [3:0]  apb_pstrb,
    output wire [2:0]  apb_pprot,
    input  wire [31:0] apb_prdata,
    input  wire        apb_pready,
    input  wire        apb_pslverr,

    // UART1 (0xF020_0000) -> Onboard BL616 USB-UART CLI (P15/N16)
    output wire        uart1_txd,
    input  wire        uart1_rxd,

    // UART2 (0xF030_0000) -> PMOD1 J24 telemetry UART (B24/H14)
    output wire        uart2_txd,
    input  wire        uart2_rxd,

    // GPIO (0xF070_0000) -> Split 32-bit GPIO
    input  wire [31:0] gpio_in,
    output wire [31:0] gpio_oe,
    output wire [31:0] gpio_out
);
    wire ae_core_clk;
    wire ae_bus_clk;

    ae350_pll u_ae350_pll (
        .clkin   (clk_50m),
        .reset   (~ext_rst_n),
        .clkout0 (ae_bus_clk),   // 50 MHz (shared AHB/DDR/APB)
        .clkout1 (ae_core_clk),  // 800 MHz (CORE_CLK via PLL_R[0])
        .lock    (pll_lock)
    );

    assign bus_clk_50m = ae_bus_clk;

    // 32.768 kHz RTC clock from 50 MHz (50,000,000 / (2 * 763) = 32,765.4 Hz)
    reg [9:0] rtc_div_cnt;
    reg       rtc_clk_r;
    always @(posedge clk_50m or negedge ext_rst_n) begin
        if (!ext_rst_n) begin
            rtc_div_cnt <= 10'd0;
            rtc_clk_r   <= 1'b0;
        end else if (rtc_div_cnt == 10'd762) begin
            rtc_div_cnt <= 10'd0;
            rtc_clk_r   <= ~rtc_clk_r;
        end else begin
            rtc_div_cnt <= rtc_div_cnt + 10'd1;
        end
    end

    // Hold AE350 in reset for 255 cycles of clk_50m after PLL lock
    reg [7:0] por_cnt;
    wire      por_done = &por_cnt;
    always @(posedge clk_50m or negedge ext_rst_n) begin
        if (!ext_rst_n) begin
            por_cnt <= 8'd0;
        end else if (!pll_lock) begin
            por_cnt <= 8'd0;
        end else if (!por_done) begin
            por_cnt <= por_cnt + 8'd1;
        end
    end

    assign ae350_rstn_o = por_done;

    RiscV_AE350_SOC_Top u_ae350_soc (
        // Debug JTAG held safely in reset
        .TCK_IN      (1'b0),
        .TMS_IN      (1'b1),
        .TRST_IN     (1'b0),
        .TDI_IN      (1'b1),
        .TDO_OUT     (),
        .TDO_OE      (),

        // PLIC extended interrupts
        .EXT_INT     (ext_int),

        // Extended APB3 Slave (0xF800_0000 - 0xFBFF_FFFF)
        .APB_PRDATA  (apb_prdata),
        .APB_PREADY  (apb_pready),
        .APB_PSLVERR (apb_pslverr),
        .APB_PADDR   (apb_paddr),
        .APB_PENABLE (apb_penable),
        .APB_PSEL    (apb_psel),
        .APB_PWDATA  (apb_pwdata),
        .APB_PWRITE  (apb_pwrite),
        .APB_PPROT   (apb_pprot),
        .APB_PSTRB   (apb_pstrb),
        .APB_PCLK    (apb_pclk),
        .APB_PRSTN   (apb_prstn),

        // UART1 (0xF020_0000)
        .UART1_TXD   (uart1_txd),
        .UART1_RTSN  (),
        .UART1_RXD   (uart1_rxd),
        .UART1_CTSN  (1'b0),
        .UART1_DSRN  (1'b0),
        .UART1_DCDN  (1'b0),
        .UART1_RIN   (1'b1),
        .UART1_DTRN  (),
        .UART1_OUT1N (),
        .UART1_OUT2N (),

        // UART2 (0xF030_0000)
        .UART2_TXD   (uart2_txd),
        .UART2_RTSN  (),
        .UART2_RXD   (uart2_rxd),
        .UART2_CTSN  (1'b0),
        .UART2_DCDN  (1'b0),
        .UART2_DSRN  (1'b0),
        .UART2_RIN   (1'b1),
        .UART2_DTRN  (),
        .UART2_OUT1N (),
        .UART2_OUT2N (),

        // Split GPIO (0xF070_0000)
        .GPIO_IN     (gpio_in),
        .GPIO_OE     (gpio_oe),
        .GPIO_OUT    (gpio_out),

        // Clocks & Resets
        .CORE_CLK    (ae_core_clk),
        .DDR_CLK     (ae_bus_clk),
        .AHB_CLK     (ae_bus_clk),
        .APB_CLK     (ae_bus_clk),
        .RTC_CLK     (rtc_clk_r),
        .POR_RSTN    (por_done),
        .HW_RSTN     (por_done)
    );
endmodule
