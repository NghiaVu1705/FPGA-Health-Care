// Gowin RiscV_AE350_SOC IP configuration for HealthCare_System
// Target: GW5AST-LV138FPG676AC1/I0 (Device Version B, Tang Mega 138K Pro Dock)
//
// Memory architecture:
//   - 64 KB embedded ITCM (gw_itcm on ROM_HADDR @ 0x8000_0000, 32 SP BSRAMs)
//   - 64 KB embedded DTCM (gw_dtcm on DDR_HADDR @ 0x0000_0000, 32 SP BSRAMs)
//   - Embedded 16-bit DDR3 DISABLED (Pro Dock uses 32-bit DDR3 managed by fabric)
//   - Embedded SPI Flash DISABLED (firmware boots directly from initialized ITCM)
//
// Peripherals & Bus:
//   - Extended APB3 Slave enabled (0xF800_0000..0xFBFF_FFFF) for biomed_soc_fabric
//   - PLIC Extended Interrupts enabled (EXT_INT[15:0])
//   - UART1 (0xF020_0000): onboard BL616 USB-UART CLI (P15 TX / N16 RX)
//   - UART2 (0xF030_0000): PMOD1 J24 telemetry stream (B24 TX / H14 RX)
//   - GPIO  (0xF070_0000): split GPIO_IN / GPIO_OE / GPIO_OUT (no inout pads)
//   - PIT   (0xF040_0000), WDT (0xF050_0000), RTC (0xF060_0000)

`define AE350_EMB_ITCM_EN
`define AE350_EMB_DTCM_EN
`define AE350_EXT_INT_EN
`define AE350_EXT_APB_SLAVE_EN
`define AE350_APB_UART1_EN
`define AE350_APB_UART2_EN
`define AE350_APB_GPIO_EN
`define AE350_APB_PIT_EN
`define AE350_APB_WDT_EN
`define AE350_APB_RTC_EN
