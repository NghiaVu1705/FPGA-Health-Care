* ==============================================================================
* File: asic/analog/afe_biopotential_chain.sp
* PROVENANCE: hybrid (transistor-level SKY130 LNA core + behavioral ESD/PGA/AA-LPF/headroom/bypass)
*   - Front-end LNA active core (`sky130_afe_ota`) uses REAL SkyWater 130 nm
*     BSIM4 transistors (`sky130_fd_pr__pfet_01v8`, `sky130_fd_pr__nfet_01v8`).
*   - Input ESD clamp diodes, programmable gain stage (with 1.8 V rail soft
*     clipping), 2nd-order Butterworth anti-aliasing LPF, headroom/clipping
*     comparator, and test bypass mux are explicitly BEHAVIORAL macromodels.
*
* SIMULATION DISCLAIMER:
*   Pre-silicon SPICE simulation ONLY (not physical silicon measurement).
*   NEVER connect uncertified circuits or electrodes to a human subject.
*
* Selectable Modes (via .param overrides):
*   - ECG/EMG mode (default): pga_gain=2.5  -> Av ~ 40 dB (100 V/V), f_lp ~ 350 Hz
*   - EEG high-gain mode:     pga_gain=25.0 -> Av ~ 60 dB (1000 V/V), f_lp ~ 150 Hz
*   - Bypass self-test mode:  bypass_en=1   -> Av ~ 0 dB (1 V/V) direct to ADC
*   - Electrode DC offset:    voff_dc=+/-0.30 V blocked by Cin capacitive coupling
* ==============================================================================

.lib "__SKY130_LIB_SPICE__" tt
.option gmin=1e-15

* Default mode: ECG/EMG (Av ~ 40 dB, HPF ~ 0.5 Hz, LPF ~ 350 Hz)
.param pga_gain=2.5
.param r_aa=100k
.param c_aa1=6.42n
.param c_aa2=3.21n
.param bypass_en=0
.param c_mis=0.002
.param r_tol=1.0
.param c_tol=1.0
.param rf_tol=1.0
.param voff_dc=0.0
.param vcm_in_dc=0.65
.param vdiff_tran_amp=1.0m
.param tran_freq=20

* ---- Transistor-level SKY130 1.8 V OTA core (real BSIM4 devices) ----
.subckt sky130_afe_ota inp inn out vdd vss ibias
Xmbp0 ibias ibias vdd  vdd  sky130_fd_pr__pfet_01v8 W=40 L=2 m=4
Xm5   tail  ibias vdd  vdd  sky130_fd_pr__pfet_01v8 W=60 L=3 m=8
Xm1   n1    inn   tail tail sky130_fd_pr__pfet_01v8 W=80 L=2 m=16
Xm2   n2    inp   tail tail sky130_fd_pr__pfet_01v8 W=80 L=2 m=16
Xm3   n1    n1    vss  vss  sky130_fd_pr__nfet_01v8 W=8  L=6 m=2
Xm4   n2    n1    vss  vss  sky130_fd_pr__nfet_01v8 W=8  L=6 m=2
Xm6   out   n2    vss  vss  sky130_fd_pr__nfet_01v8 W=24 L=2 m=3
Xm7   out   ibias vdd  vdd  sky130_fd_pr__pfet_01v8 W=40 L=2 m=12
Rz    n2    ncomp 2.8k
Cc    ncomp out   12p
.ends sky130_afe_ota

* ---- Behavioral ESD clamp diode model ----
.model d_esd D(Is=1e-14 N=1.05 Rs=5 Cjo=2p)

* ---- Full Hybrid Biopotential AFE Channel ----
.subckt biopotential_afe_ch in_p in_n adc_in clip_flag vdd vss vcm_lna vmid ibias
* 1) High-Z input current-limiting protection + ESD clamp (behavioral)
Rprot_p in_p    inp_esd {10k * r_tol}
Rprot_n in_n    inn_esd {10k * r_tol}
Desd_ph inp_esd vdd     d_esd
Desd_pl vss     inp_esd d_esd
Desd_nh inn_esd vdd     d_esd
Desd_nl vss     inn_esd d_esd

* 2) Capacitive-coupled LNA (Harrison-Charles) using REAL SKY130 BSIM4 OTA
*    Cin = 40 pF, Cf = 1 pF -> Av_lna = 40 V/V (32.04 dB)
*    Rf = 318.3 GOhm MOS pseudo-resistor -> f_hp = 1/(2*pi*Rf*Cf) = 0.50 Hz
*    Blocks +/-300 mV electrode half-cell DC offset before 1.8 V OTA gates.
Cin_p   inp_esd inp_lna {40p * c_tol * (1 + c_mis)}
Cin_n   inn_esd inn_lna {40p * c_tol * (1 - c_mis)}
Cf_p    inp_lna vcm_lna {1.0p * c_tol}
Cf_n    inn_lna lna_out {1.0p * c_tol}
Rf_p    inp_lna vcm_lna {318.3g * rf_tol}
Rf_n    inn_lna lna_out {318.3g * rf_tol}
Xota    inp_lna inn_lna lna_out vdd vss ibias sky130_afe_ota

* 3) Behavioral PGA with 1.8 V rail soft-clipping (0.05..1.75 V) & finite PSRR
Bpga    pga_raw vss V = v(vmid) + 0.85 * tanh((pga_gain * (v(lna_out) - v(vcm_lna)) + 1e-4 * (v(vdd) - 1.8)) / 0.85)
Rpga    pga_raw pga_out 200
* Quiescent supply current budget for behavioral PGA + LPF + comparator + mux (~25 uA @ 1.8 V = 45 uW)
Ipga_q  vdd     vss     DC 25u

* 4) Behavioral 2nd-order Butterworth Sallen-Key Anti-Aliasing LPF
Raa1    pga_out aa_n1   {r_aa * r_tol}
Raa2    aa_n1   aa_n2   {r_aa * r_tol}
Caa1    aa_n1   afe_out {c_aa1 * c_tol}
Caa2    aa_n2   vss     {c_aa2 * c_tol}
Eaa_buf afe_raw vss     aa_n2 vss 1.0
Raa_out afe_raw afe_out 100

* 5) Behavioral Headroom / Clipping Window Comparator (flags 1.8 V outside [0.15 V, 1.65 V])
Bclip   clip_flag vss V = 0.9 * (1 + tanh(((abs(v(afe_out) - v(vmid)) - 0.75) / 0.01)))

* 6) Behavioral Test Bypass Mux (bypass_en=0 -> AFE path; bypass_en=1 -> 0 dB direct diff buffer)
B_mux   mux_raw vss V = (1 - bypass_en) * v(afe_out) + bypass_en * (v(vmid) + (v(inp_esd) - v(inn_esd)))
Rmux    mux_raw adc_in  50
Cload   adc_in  vss     10p
.ends biopotential_afe_ch

* ------------------------------------------------------------------------------
* Channel 1: Differential Signal, Bandwidth, Noise & Transient Headroom/Clipping
* ------------------------------------------------------------------------------
Vdd1    vdd1    0 DC 1.8 AC 0
Vss     vss     0 DC 0
Vcm_lna vcm_lna 0 DC 0.65
Vmid    vmid    0 DC 0.90
Ibias1  ibias1  vss DC 10u

Vcm_src cm_node 0 DC {vcm_in_dc} AC 0
Vdiff   vdiff_n 0 DC {voff_dc} AC 1 SIN({voff_dc} {vdiff_tran_amp} {tran_freq} 0 0)
Ein_p   in_p    cm_node vdiff_n 0  0.5
Ein_n   in_n    cm_node vdiff_n 0 -0.5

Xafe1   in_p in_n adc_in clip_flag vdd1 vss vcm_lna vmid ibias1 biopotential_afe_ch

* ------------------------------------------------------------------------------
* Channel 2: Common-Mode AC Path (CMRR with realistic capacitor mismatch c_mis)
* ------------------------------------------------------------------------------
Vdd2    vdd2    0 DC 1.8 AC 0
Ibias2  ibias2  vss DC 10u
Vcm_ac  cm_ac   0 DC {vcm_in_dc} AC 1
Xafe2   cm_ac cm_ac adc_cm clip_cm vdd2 vss vcm_lna vmid ibias2 biopotential_afe_ch

* ------------------------------------------------------------------------------
* Channel 3: Supply AC Injection Path (PSRR+)
* ------------------------------------------------------------------------------
Vdd3    vdd3    0 DC 1.8 AC 1
Ibias3  ibias3  vss DC 10u
Xafe3   cm_node cm_node adc_psr clip_psr vdd3 vss vcm_lna vmid ibias3 biopotential_afe_ch

* ------------------------------------------------------------------------------
* Channel 4: In-Band Step Settling Testbench (1 mV differential step at t=5 ms)
* ------------------------------------------------------------------------------
Vdd4    vdd4    0 DC 1.8 AC 0
Ibias4  ibias4  vss DC 10u
Vstep4  vst4    0 PULSE(0 1.0m 5m 10u 10u 20m 50m)
E4p     in4p    cm_node vst4 0  0.5
E4n     in4n    cm_node vst4 0 -0.5
Xafe4   in4p in4n adc_step clip_step vdd4 vss vcm_lna vmid ibias4 biopotential_afe_ch

.control
set filetype=ascii

* 1) DC Operating Point & Power
op
let power_uw        = -i(Vdd1) * 1.8 * 1e6
let lna_out_dc_v    = v(xafe1.lna_out)
let adc_in_dc_v     = v(adc_in)
let clip_flag_dc_v  = v(clip_flag)
print power_uw lna_out_dc_v adc_in_dc_v clip_flag_dc_v

* 2) AC Transfer Function: Gain, HPF/LPF -3 dB Corners, CMRR, PSRR
ac dec 40 0.05 100k
let g_db   = db(v(adc_in))
let g_lin  = mag(v(adc_in))
let cm_db  = db(v(adc_cm))
let psr_db = db(v(adc_psr))

meas ac gain_midband_db  find g_db  at=10
meas ac gain_midband_vv  find g_lin at=10
meas ac gain_50_db       find g_db  at=50
meas ac gain_60_db       find g_db  at=60
let target_3db = gain_midband_db - 3.0
meas ac f_hp_hz when g_db=target_3db rise=1
meas ac f_lp_hz when g_db=target_3db fall=1

meas ac acm_10_db  find cm_db  at=10
meas ac acm_50_db  find cm_db  at=50
meas ac acm_60_db  find cm_db  at=60
meas ac apsr_10_db find psr_db at=10
meas ac apsr_50_db find psr_db at=50
meas ac apsr_60_db find psr_db at=60

let cmrr_midband_db = gain_midband_db - acm_10_db
let cmrr_50_db      = gain_50_db      - acm_50_db
let cmrr_60_db      = gain_60_db      - acm_60_db
let psrr_midband_db = gain_midband_db - apsr_10_db
let psrr_50_db      = gain_50_db      - apsr_50_db
let psrr_60_db      = gain_60_db      - apsr_60_db

print gain_midband_db gain_midband_vv f_hp_hz f_lp_hz
print cmrr_midband_db cmrr_50_db cmrr_60_db
print psrr_midband_db psrr_50_db psrr_60_db

* 3) Integrated Input-Referred Noise (0.5-150 Hz and 0.5-500 Hz)
noise v(adc_in) Vdiff dec 30 0.5 150
setplot noise2
let noise_0p5_150hz_uvrms = inoise_total * 1e6
print noise_0p5_150hz_uvrms

noise v(adc_in) Vdiff dec 30 0.5 500
setplot noise4
let noise_0p5_500hz_uvrms = inoise_total * 1e6
print noise_0p5_500hz_uvrms

* 4) Transient Swing, Clipping Detection & Step Settling
tran 0.1m 100m
meas tran vout_max_v      max  v(adc_in)    from=25m to=100m
meas tran vout_min_v      min  v(adc_in)    from=25m to=100m
meas tran clip_flag_max_v max  v(clip_flag) from=25m to=100m
meas tran vstep_peak_v    max  v(adc_step)  from=5m  to=20m
meas tran vstep_base_v    find v(adc_step)  at=4.9m
let vstep_90 = vstep_base_v + 0.90 * (vstep_peak_v - vstep_base_v)
meas tran t_step_90 when v(adc_step)=vstep_90 rise=1 td=5m
let t_step_rise90_ms = (t_step_90 - 5e-3) * 1e3
print vout_max_v vout_min_v clip_flag_max_v t_step_rise90_ms

quit
.endc
.end
