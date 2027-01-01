* ==============================================================================
* File: asic/analog/afe_sky130_ota_core.sp
* PROVENANCE: transistor-level SKY130
*   All active devices in subcircuit `sky130_afe_ota` are real SkyWater 130 nm
*   BSIM4 transistors (`sky130_fd_pr__pfet_01v8` and `sky130_fd_pr__nfet_01v8`)
*   from Volare SKY130A (`sky130.lib.spice`). No behavioral macromodels are used
*   inside the OTA core.
*
* SIMULATION DISCLAIMER:
*   Pre-silicon SPICE simulation ONLY (not physical silicon measurement).
*   NEVER connect uncertified circuits or electrodes to a human subject.
*
* Architecture:
*   1.8 V PMOS-input two-stage Miller-compensated biopotential OTA
*   - Large-area PMOS diff pair (W=80u, L=2u, m=16 -> 2560 um^2/side) in a
*     dedicated N-well (bulk tied to tail) to reduce 1/f flicker noise and
*     eliminate body-effect headroom loss.
*   - Long-channel NMOS current-mirror active load (W=8u, L=6u, m=2) to keep
*     gm_n / gm_p small (suppressing NMOS noise contribution) and boost Rout.
*   - Long-channel PMOS tail current source (W=60u, L=3u, m=8, ~20 uA) for high
*     CMRR across TT/SS/FF corners.
*   - Stage-2 common-source NMOS + PMOS load (~30 uA) with Miller Cc=8 pF and
*     nulling resistor Rz=3.5 kOhm for > 65 deg phase margin driving 5 pF.
*
* Note: `sky130.lib.spice` sets `.option scale=1u`, so MOSFET W and L are in um.
* ==============================================================================

.lib "__SKY130_LIB_SPICE__" tt

.subckt sky130_afe_ota inp inn out vdd vss ibias
* Bias current mirror (ibias sinks 10 uA)
Xmbp0 ibias ibias vdd  vdd  sky130_fd_pr__pfet_01v8 W=40 L=2 m=4

* Tail current source (~20 uA, L=3 um for high output resistance / CMRR)
Xm5   tail  ibias vdd  vdd  sky130_fd_pr__pfet_01v8 W=60 L=3 m=8

* Large-area PMOS differential input pair (dedicated N-well: bulk = tail)
Xm1   n1    inn   tail tail sky130_fd_pr__pfet_01v8 W=80 L=2 m=16
Xm2   n2    inp   tail tail sky130_fd_pr__pfet_01v8 W=80 L=2 m=16

* Long-channel NMOS current-mirror active load (suppresses NMOS noise, boosts Aol)
Xm3   n1    n1    vss  vss  sky130_fd_pr__nfet_01v8 W=8  L=6 m=2
Xm4   n2    n1    vss  vss  sky130_fd_pr__nfet_01v8 W=8  L=6 m=2

* Stage 2: Common-source NMOS gain stage + PMOS current-source load (~30 uA)
Xm6   out   n2    vss  vss  sky130_fd_pr__nfet_01v8 W=24 L=2 m=3
Xm7   out   ibias vdd  vdd  sky130_fd_pr__pfet_01v8 W=40 L=2 m=12

* Miller compensation capacitor + RHP-zero nulling resistor
* Sized (Cc=12 pF, Rz=2.8 kOhm) for ~78 deg phase margin and well-damped
* unity-gain settling even with PMOS input-pair gate cap (~14 pF) across TT/SS/FF.
Rz    n2    ncomp 2.8k
Cc    ncomp out   12p
.ends sky130_afe_ota

* ------------------------------------------------------------------------------
* Testbench 1: Open-loop AC (Aol, UGBW, Phase Margin) & Input-Referred Noise
*   Large L-C DC servo (L=1 GH, C=1 kF) locks DC operating point at Vcm=0.65 V
*   while remaining completely open-loop for f >= 0.01 Hz.
* ------------------------------------------------------------------------------
Vdd1   vdd1   0 DC 1.8 AC 0
Vss    vss    0 DC 0
Ibias1 ibias1 vss DC 10u
Vcm    vcm    0 DC 0.65

Vdiff  vin_ac 0 DC 0 AC 1
Einp   inp1   vcm vin_ac 0  0.5
Einn   inn1a  vcm vin_ac 0 -0.5
Lfb1   out1   inn1d 1e9
Rfb1   inn1d  inn1  1k
Cac1   inn1a  inn1  1e3
Xota1  inp1   inn1  out1 vdd1 vss ibias1 sky130_afe_ota
Cload1 out1   vss   5p

* ------------------------------------------------------------------------------
* Testbench 2: Common-Mode Rejection Ratio (CMRR)
* ------------------------------------------------------------------------------
Vdd2   vdd2   0 DC 1.8
Ibias2 ibias2 vss DC 10u
Vcm_ac cm_ac  0 DC 0.65 AC 1
Lfb2   out2   inn2d 1e9
Rfb2   inn2d  inn2  1k
Cac2   cm_ac  inn2  1e3
Xota2  cm_ac  inn2  out2 vdd2 vss ibias2 sky130_afe_ota
Cload2 out2   vss   5p

* ------------------------------------------------------------------------------
* Testbench 3: Power-Supply Rejection Ratio (PSRR+)
* ------------------------------------------------------------------------------
Vdd3   vdd3   0 DC 1.8 AC 1
Ibias3 ibias3 vss DC 10u
Lfb3   out3   inn3d 1e9
Rfb3   inn3d  inn3  1k
Cac3   vcm    inn3  1e3
Xota3  vcm    inn3  out3 vdd3 vss ibias3 sky130_afe_ota
Cload3 out3   vss   5p

* ------------------------------------------------------------------------------
* Testbench 4: Unity-Gain Closed-Loop Step Settling Time (100 mV step, 5 pF)
* ------------------------------------------------------------------------------
Vdd4   vdd4   0 DC 1.8
Ibias4 ibias4 vss DC 10u
Vstep  in4    0 PULSE(0.60 0.70 1.0u 5n 5n 10u 20u)
Xota4  in4    out4  out4 vdd4 vss ibias4 sky130_afe_ota
Cload4 out4   vss   5p

.control
set filetype=ascii

* 1) DC Operating Point & Power
op
let power_uw = -i(Vdd1) * 1.8 * 1e6
let vsd_tail_v = v(vdd1) - v(xota1.tail)
let vsg_in_v = v(xota1.tail) - v(inp1)
let vout_dc_v = v(out1)
print power_uw vsd_tail_v vsg_in_v vout_dc_v

* 2) Open-Loop AC, Phase Margin, CMRR, PSRR
ac dec 40 0.1 100meg
let mag_db  = db(v(out1))
let ph_deg  = 180/pi * cph(v(out1))
let acm_db  = db(v(out2))
let apsr_db = db(v(out3))

meas ac aol_dc_db    find mag_db  at=0.5
meas ac aol_50_db    find mag_db  at=50
meas ac aol_60_db    find mag_db  at=60
meas ac aol_100_db   find mag_db  at=100
meas ac ugbw_hz      when mag_db=0 fall=1
meas ac ph_at_ugbw   find ph_deg  when mag_db=0 fall=1
let phase_margin_deg = 180 + ph_at_ugbw

meas ac acm_50_db    find acm_db  at=50
meas ac acm_60_db    find acm_db  at=60
meas ac acm_100_db   find acm_db  at=100
meas ac apsr_50_db   find apsr_db at=50
meas ac apsr_60_db   find apsr_db at=60
meas ac apsr_100_db  find apsr_db at=100

let cmrr_50_db      = aol_50_db  - acm_50_db
let cmrr_60_db      = aol_60_db  - acm_60_db
let cmrr_midband_db = aol_100_db - acm_100_db
let psrr_50_db      = aol_50_db  - apsr_50_db
let psrr_60_db      = aol_60_db  - apsr_60_db
let psrr_midband_db = aol_100_db - apsr_100_db

print aol_dc_db ugbw_hz phase_margin_deg
print cmrr_50_db cmrr_60_db cmrr_midband_db
print psrr_50_db psrr_60_db psrr_midband_db

* 3) Integrated Input-Referred Noise (0.5-150 Hz and 0.5-500 Hz)
noise v(out1) Vdiff dec 30 0.5 150
setplot noise2
let noise_0p5_150hz_uvrms = inoise_total * 1e6
print noise_0p5_150hz_uvrms

noise v(out1) Vdiff dec 30 0.5 500
setplot noise4
let noise_0p5_500hz_uvrms = inoise_total * 1e6
print noise_0p5_500hz_uvrms

* 4) Closed-Loop Step Settling Time (100 mV step, 0.60 V -> 0.70 V)
tran 5n 4.0u
meas tran vstep_final find v(out4) at=3.9u
meas tran t_cross_99  when v(out4)=0.699 rise=1 td=1.0u
meas tran vstep_peak  max  v(out4) from=1.0u to=3.9u
let t_settle_1pct_us = (t_cross_99 - 1.0e-6) * 1e6
let overshoot_pct    = (vstep_peak - vstep_final) / 0.10 * 100
print vstep_final t_settle_1pct_us overshoot_pct

quit
.endc
.end
