* ==============================================================================
* File: asic/analog/adc_sampling_compare.sp
* PROVENANCE: hybrid (behavioral discrete ADC switched-cap models for MCP3204,
*             ADS131M04, and ADS1299-4 + transistor-level SKY130 1.8 V CMOS
*             transmission-gate track-and-hold switch)
*   - MCP3204, ADS131M04, and ADS1299-4 input sampling stages are explicitly
*     BEHAVIORAL switched-cap / high-Z PGA macromodels calibrated to official
*     manufacturer datasheets.
*   - Integrated SKY130 1.8 V SAR Track-and-Hold (`sky130_tg_sw`) uses REAL
*     SkyWater 130 nm BSIM4 MOSFETs (`sky130_fd_pr__nfet_01v8` and `pfet_01v8`)
*     to demonstrate real 1.8 V switch kickback & signal-dependent charge injection.
*
* SIMULATION DISCLAIMER:
*   Pre-silicon SPICE simulation ONLY (not physical silicon measurement).
*   NEVER connect uncertified circuits or electrodes to a human subject.
* ==============================================================================

.lib "__SKY130_LIB_SPICE__" tt

.model sw_mcp sw(Vt=0.9 Vh=0.05 Ron=1000 Roff=1e11)
.model sw_mod sw(Vt=0.9 Vh=0.05 Ron=500  Roff=1e11)

* ------------------------------------------------------------------------------
* 1) MCP3204 (BEHAVIORAL 12-bit SAR, VDD=3.3 V, Csample=20 pF, Rsw=1 kOhm,
*    t_acq = 1.67 us @ 50 kSPS, worst-case mux step from 0 V to 1.65 V)
* ------------------------------------------------------------------------------
Vclk_mcp  clk_mcp 0 PULSE(0 1.8 1.0u 5n 5n 1.67u 10u)
Vsrc_mcp  src_mcp 0 DC 1.65

* 1a) Unbuffered high-Z sensor/RC filter (Rsrc=50 kOhm) -> fails 12-bit settling
Rsrc_hi   src_mcp  pin_hi  50k
S_mcp_hi  pin_hi   cap_hi  clk_mcp 0 sw_mcp
C_mcp_hi  cap_hi   0       20p IC=0

* 1b) Low-Z buffered AFE output (Rsrc=100 Ohm) -> settles cleanly (< 0.1 LSB)
Rsrc_lo   src_mcp  pin_lo  100
S_mcp_lo  pin_lo   cap_lo  clk_mcp 0 sw_mcp
C_mcp_lo  cap_lo   0       20p IC=0

* ------------------------------------------------------------------------------
* 2) ADS131M04 (BEHAVIORAL 24-bit Delta-Sigma, AVDD=3.3 V, Vref=1.2 V,
*    f_mod=4.096 MHz, C_mod=1.5 pF, Rin>=1 MOhm @ PGA>=8, AA RC=1 kOhm + 10 nF)
* ------------------------------------------------------------------------------
Vclk_131  clk_131  0 PULSE(0 1.8 1.0u 2n 2n 120n 244n)
Vclk_131b clk_131b 0 PULSE(1.8 0 1.0u 2n 2n 120n 244n)
Vsrc_131  src_131  0 DC 0.60
Raa_131   src_131  pin_131  1k
Caa_131   pin_131  0        10n IC=0.60
Rin_131   pin_131  0        1meg
S1_131    pin_131  cmod_131 clk_131  0 sw_mod
S2_131    cmod_131 0        clk_131b 0 sw_mod
Cmod_131  cmod_131 0        1.5p IC=0

* ------------------------------------------------------------------------------
* 3) ADS1299-4 (BEHAVIORAL 24-bit Biopotential Delta-Sigma, AVDD=5.0 V / +/-2.5 V,
*    continuous-time high-Z PGA Rin=1 GOhm, Ibias=300 pA, Cin=20 pF, Rprot=10 kOhm)
* ------------------------------------------------------------------------------
Vsrc_1299 src_1299 0 DC 0.50
Rprot_299 src_1299 pin_1299 10k
Caa_1299  pin_1299 0        10n IC=0.50
Rin_1299  pin_1299 0        1g
Ibias_299 pin_1299 0        DC 300p
Cin_1299  pin_1299 0        20p IC=0.50

* ------------------------------------------------------------------------------
* 4) Integrated SKY130 1.8 V SAR Track-and-Hold (TRANSISTOR-LEVEL SKY130 TG)
*    Real BSIM4 sky130_fd_pr__nfet_01v8 + pfet_01v8 transmission gate,
*    Cdac = 4 pF (kT/C noise = 32.2 uVrms), t_acq = 500 ns, Rdrv = 200 Ohm.
*    Compares mid-rail Vin=0.90 V vs low-rail Vin=0.30 V to expose real
*    signal-dependent charge injection in 1.8 V CMOS.
* ------------------------------------------------------------------------------
Vdd_sky   vdd_sky  0 DC 1.8
Vss_sky   vss_sky  0 DC 0
Vphi      phi      0 PULSE(0 1.8 1.0u 2n 2n 500n 10u)
Vphib     phib     0 PULSE(1.8 0 1.0u 2n 2n 500n 10u)

.subckt sky130_tg_sw a b en enb vdd vss
Xmn a en  b vss sky130_fd_pr__nfet_01v8 W=4  L=0.15 m=2
Xmp a enb b vdd sky130_fd_pr__pfet_01v8 W=12 L=0.15 m=2
.ends sky130_tg_sw

Vsrc_s90  src_s90  0 DC 0.90
Rdrv_s90  src_s90  pin_s90 200
Xtg_s90   pin_s90  cap_s90 phi phib vdd_sky vss_sky sky130_tg_sw
Cdac_s90  cap_s90  0 4p IC=0.20

Vsrc_s30  src_s30  0 DC 0.30
Rdrv_s30  src_s30  pin_s30 200
Xtg_s30   pin_s30  cap_s30 phi phib vdd_sky vss_sky sky130_tg_sw
Cdac_s30  cap_s30  0 4p IC=0.90

.control
set filetype=ascii
tran 5n 4.0u uic

* MCP3204 metrics (12-bit @ 3.3 V -> 1 LSB = 0.8057 mV)
meas tran mcp_hi_min     min  v(pin_hi) from=1.0u to=2.67u
meas tran mcp_hi_vfinal  find v(cap_hi) at=2.66u
meas tran mcp_lo_min     min  v(pin_lo) from=1.0u to=2.67u
meas tran mcp_lo_vfinal  find v(cap_lo) at=2.66u
let mcp_hi_kick_mv  = (1.65 - mcp_hi_min) * 1e3
let mcp_hi_err_mv   = abs(1.65 - mcp_hi_vfinal) * 1e3
let mcp_hi_err_lsb  = mcp_hi_err_mv / (3300.0 / 4096.0)
let mcp_lo_kick_mv  = (1.65 - mcp_lo_min) * 1e3
let mcp_lo_err_mv   = abs(1.65 - mcp_lo_vfinal) * 1e3
let mcp_lo_err_lsb  = mcp_lo_err_mv / (3300.0 / 4096.0)

* ADS131M04 metrics
meas tran ads131_min     min  v(pin_131) from=2.0u to=3.5u
meas tran ads131_max     max  v(pin_131) from=2.0u to=3.5u
meas tran ads131_avg     avg  v(pin_131) from=2.0u to=3.5u
let ads131_ripple_mv = (ads131_max - ads131_min) * 1e3
let ads131_droop_mv  = abs(0.60 - ads131_avg) * 1e3

* ADS1299-4 metrics
meas tran ads1299_vpin   find v(pin_1299) at=3.0u
let ads1299_err_uv   = abs(0.50 - ads1299_vpin) * 1e6

* Integrated SKY130 1.8 V SAR T&H metrics (12-bit @ 1.8 V -> 1 LSB = 0.4395 mV)
meas tran sky90_track    find v(cap_s90) at=1.495u
meas tran sky90_hold     find v(cap_s90) at=1.80u
meas tran sky90_pin_min  min  v(pin_s90) from=1.0u to=1.50u
meas tran sky30_track    find v(cap_s30) at=1.495u
meas tran sky30_hold     find v(cap_s30) at=1.80u
let sky90_settle_err_mv = abs(0.90 - sky90_track) * 1e3
let sky90_chginj_mv     = (sky90_hold - sky90_track) * 1e3
let sky90_kick_mv       = (0.90 - sky90_pin_min) * 1e3
let sky30_settle_err_mv = abs(0.30 - sky30_track) * 1e3
let sky30_chginj_mv     = (sky30_hold - sky30_track) * 1e3
let sky_chginj_diff_mv  = abs(sky90_chginj_mv - sky30_chginj_mv)

print mcp_hi_kick_mv mcp_hi_err_mv mcp_hi_err_lsb
print mcp_lo_kick_mv mcp_lo_err_mv mcp_lo_err_lsb
print ads131_ripple_mv ads131_droop_mv ads1299_err_uv
print sky90_settle_err_mv sky90_chginj_mv sky90_kick_mv
print sky30_settle_err_mv sky30_chginj_mv sky_chginj_diff_mv

quit
.endc
.end
