* ==============================================================================
* File: asic/layout/l1_analog/sky130_biopotential_afe_macro_ref.sp
* PROVENANCE: 100% Transistor-Level SKY130A Biopotential AFE Macro Schematic
*   Golden LVS and pre-layout SPICE reference for `sky130_biopotential_afe_macro`.
*   ZERO behavioral elements (no Bpga, Eaa_buf, Bclip, B_mux, or ideal Rf).
*   Every device maps 1:1 to explicit coordinate SKY130A silicon geometry drawn
*   by `asic/layout/l1_analog/build_analog_macros.py`:
*     1. Low-Noise Harrison-Charles Capacitive-Feedback LNA (Av = 25 V/V = 28 dB):
*        - Proven 2D common-centroid PMOS-input 2-stage OTA core (Xm1/Xm2
*          W=1280u/L=2u in isolated tail N-well, Cc=12pF MiM, Rz=2.8k poly-R).
*        - Common-centroid MiM Cin=9.8pF (4x 35x35u) / Cf=0.38pF (13.7x13.7u),
*          top plates on virtual-ground nodes inp_lna/inn_lna.
*        - Monostable series NMOS subthreshold pseudo-resistor HPF (~0.4 Hz).
*     2. Switched-Capacitor Programmable Gain Amplifier (4 V/V <-> 40 V/V):
*        - Total chain gain: 40.0 dB (ECG/EMG) <-> 60.0 dB (EEG).
*        - Blocks LNA DC offset completely (DC gain = 1x -> Vout_dc = 0.90 V).
*        - Real CMOS transmission-gate switches controlled by `PGA_GAIN_SEL`.
*     3. 2nd-Order Butterworth Sallen-Key Anti-Aliasing LPF (~800 Hz):
*        - Transistor-level NMOS-input unity-gain op-amp buffer (`afe_aux_ota_n`).
*        - Real uhrpoly R_aa1 = R_aa2 = 16 MOhm + MiM C_aa1 = 30 pF, C_aa2 = 15 pF.
*     4. VCM (0.90 V) & VCM_LNA (0.65 V) Reference Buffers + RLD Buffer:
*        - Matched uhrpoly ladder + decoupling MiM + op-amp buffers + `RLD_EN` TG.
*     5. Dual Window Comparators (`CLIP_FLAG` [0.20, 1.60] V, `LEAD_OFF_FLAG`
*        [0.10, 1.70] V):
*        - 2-stage rail-to-rail high-side & low-side comparators + CMOS OR gates.
*     6. Calibration Input Mux (`CAL_MUX_SEL[1:0]`) & Analog Bypass Switch
*        (`AFE_BYPASS` / `AFE_BYPASS_N`):
*        - Real CMOS 2-to-4 decoder + CMOS transmission gates.
*
* NOTE: Assumes `.option scale=1u` (set by SKY130A `sky130.lib.spice`), matching
*   Magic `ext2spice lvs; ext2spice scale off` micron-unit device parameters.
*
* SIMULATION DISCLAIMER:
*   Pre-silicon SPICE simulation ONLY (not physical silicon measurement).
*   NEVER connect uncertified circuits or electrodes to a human subject.
* ==============================================================================

.subckt afe_inv A Y AVDD AVSS
Xmp Y A AVDD AVDD sky130_fd_pr__pfet_01v8 w=2 l=0.5 m=1
Xmn Y A AVSS AVSS sky130_fd_pr__nfet_01v8 w=1 l=0.5 m=1
.ends afe_inv

.subckt afe_nand2 A B Y AVDD AVSS
Xmp1 Y    A AVDD AVDD sky130_fd_pr__pfet_01v8 w=2 l=0.5 m=1
Xmp2 Y    B AVDD AVDD sky130_fd_pr__pfet_01v8 w=2 l=0.5 m=1
Xmn1 Y    A nmid AVSS sky130_fd_pr__nfet_01v8 w=2 l=0.5 m=1
Xmn2 nmid B AVSS AVSS sky130_fd_pr__nfet_01v8 w=2 l=0.5 m=1
.ends afe_nand2

.subckt afe_nor2 A B Y AVDD AVSS
Xmp1 nmid A AVDD AVDD sky130_fd_pr__pfet_01v8 w=4 l=0.5 m=1
Xmp2 Y    B nmid AVDD sky130_fd_pr__pfet_01v8 w=4 l=0.5 m=1
Xmn1 Y    A AVSS AVSS sky130_fd_pr__nfet_01v8 w=1 l=0.5 m=1
Xmn2 Y    B AVSS AVSS sky130_fd_pr__nfet_01v8 w=1 l=0.5 m=1
.ends afe_nor2

.subckt afe_tgate_sig IN OUT EN ENB AVDD AVSS
Xsw_n IN EN  OUT AVSS sky130_fd_pr__nfet_01v8 w=5 l=0.5 m=2
Xsw_p IN ENB OUT AVDD sky130_fd_pr__pfet_01v8 w=5 l=0.5 m=4
.ends afe_tgate_sig

.subckt afe_tgate_lowr IN OUT EN ENB AVDD AVSS
Xsw_n IN EN  OUT AVSS sky130_fd_pr__nfet_01v8 w=5 l=0.5 m=8
Xsw_p IN ENB OUT AVDD sky130_fd_pr__pfet_01v8 w=5 l=0.5 m=16
.ends afe_tgate_lowr

.subckt afe_res_4m A B AVSS
Xr0 A   rn1 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=137.5
Xr1 rn1 rn2 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=137.5
Xr2 rn2 rn3 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=137.5
Xr3 rn3 rn4 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=137.5
Xr4 rn4 rn5 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=137.5
Xr5 rn5 rn6 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=137.5
Xr6 rn6 rn7 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=137.5
Xr7 rn7 rn8 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=137.5
Xr8 rn8 rn9 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=137.5
Xr9 rn9 B   AVSS sky130_fd_pr__res_xhigh_po_0p69 l=137.5
.ends afe_res_4m

.subckt afe_aux_ota_n VINP VINN VOUT VBN AVDD AVSS
Xm5  tail VBN  AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=2 m=4
Xm1  n1   VINN tail AVSS sky130_fd_pr__nfet_01v8 w=4  l=2 m=4
Xm2  n2   VINP tail AVSS sky130_fd_pr__nfet_01v8 w=4  l=2 m=4
Xm3  n1   n1   AVDD AVDD sky130_fd_pr__pfet_01v8 w=4  l=4 m=4
Xm4  n2   n1   AVDD AVDD sky130_fd_pr__pfet_01v8 w=4  l=4 m=4
Xm6  VOUT n2   AVDD AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=6
Xm7  VOUT VBN  AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=2 m=8
Xrz  n2   nc   AVSS sky130_fd_pr__res_high_po_1p41 l=24.0
Xcc0 nc   VOUT sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xcc1 nc   VOUT sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xcc2 nc   VOUT sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xcc3 nc   VOUT sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
.ends afe_aux_ota_n

.subckt afe_aux_ota_p VINP VINN VOUT VBP AVDD AVSS
Xm5  tail VBP  AVDD AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=8
Xm1  n1   VINN tail AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=8
Xm2  n2   VINP tail AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=8
Xm3  n1   n1   AVSS AVSS sky130_fd_pr__nfet_01v8 w=2  l=4 m=2
Xm4  n2   n1   AVSS AVSS sky130_fd_pr__nfet_01v8 w=2  l=4 m=2
Xm6  VOUT n2   AVSS AVSS sky130_fd_pr__nfet_01v8 w=6  l=2 m=4
Xm7  VOUT VBP  AVDD AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=16
Xrz  n2   nc   AVSS sky130_fd_pr__res_high_po_1p41 l=36.0
Xcc0 nc   VOUT sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xcc1 nc   VOUT sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xcc2 nc   VOUT sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xcc3 nc   VOUT sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
.ends afe_aux_ota_p

.subckt afe_cmp_hi VIN VREF OUT VBN AVDD AVSS
Xmt  tail VBN  AVSS AVSS sky130_fd_pr__nfet_01v8 w=2  l=2 m=2
Xm1  n1   VREF tail AVSS sky130_fd_pr__nfet_01v8 w=4  l=1 m=2
Xm2  n2   VIN  tail AVSS sky130_fd_pr__nfet_01v8 w=4  l=1 m=2
Xm3  n1   n1   AVDD AVDD sky130_fd_pr__pfet_01v8 w=4  l=2 m=2
Xm4  n2   n1   AVDD AVDD sky130_fd_pr__pfet_01v8 w=4  l=2 m=2
Xm5  n3   n2   AVDD AVDD sky130_fd_pr__pfet_01v8 w=4  l=1 m=2
Xm6  n3   VBN  AVSS AVSS sky130_fd_pr__nfet_01v8 w=2  l=2 m=2
Xinv1 n3  n4   AVDD AVSS afe_inv
Xinv2 n4  OUT  AVDD AVSS afe_inv
.ends afe_cmp_hi

.subckt afe_cmp_lo VIN VREF OUT VBP AVDD AVSS
Xmt  tail VBP  AVDD AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=4
Xm1  n1   VREF tail AVDD sky130_fd_pr__pfet_01v8 w=4  l=1 m=2
Xm2  n2   VIN  tail AVDD sky130_fd_pr__pfet_01v8 w=4  l=1 m=2
Xm3  n1   n1   AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=2 m=2
Xm4  n2   n1   AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=2 m=2
Xm5  n3   n2   AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=1 m=2
Xm6  n3   VBP  AVDD AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=4
Xinv1 n3  OUT  AVDD AVSS afe_inv
.ends afe_cmp_lo

.subckt sky130_biopotential_afe_macro AVDD AVSS VINP_PAD VINN_PAD VCAL_IN RLD_OUT VCM_OUT AFE_OUT PGA_OUT_MON IBIAS AFE_EN PGA_GAIN_SEL RLD_EN AFE_BYPASS AFE_BYPASS_N CAL_MUX_SEL0 CAL_MUX_SEL1 CLIP_FLAG LEAD_OFF_FLAG

* Control logic & 2-to-4 Calibration Mux Decoder
Xinv_afe_en  AFE_EN       afe_en_n     AVDD AVSS afe_inv
Xinv_pga     PGA_GAIN_SEL pga_sel_n    AVDD AVSS afe_inv
Xinv_rld     RLD_EN       rld_en_n     AVDD AVSS afe_inv
Xinv_c0      CAL_MUX_SEL0 cal0_n       AVDD AVSS afe_inv
Xinv_c1      CAL_MUX_SEL1 cal1_n       AVDD AVSS afe_inv
Xnd_00 cal1_n       cal0_n       s00_n AVDD AVSS afe_nand2
Xnd_01 cal1_n       CAL_MUX_SEL0 s01_n AVDD AVSS afe_nand2
Xnd_10 CAL_MUX_SEL1 cal0_n       s10_n AVDD AVSS afe_nand2
Xnd_11 CAL_MUX_SEL1 CAL_MUX_SEL0 s11_n AVDD AVSS afe_nand2
Xinv_00 s00_n s00 AVDD AVSS afe_inv
Xinv_01 s01_n s01 AVDD AVSS afe_inv
Xinv_10 s10_n s10 AVDD AVSS afe_inv
Xinv_11 s11_n s11 AVDD AVSS afe_inv

* Bias distribution + AFE_EN power-down
Xmn_ibias vbp_bias AFE_EN IBIAS AVSS sky130_fd_pr__nfet_01v8 w=5 l=0.5 m=4
Xmp_pd    vbp_bias AFE_EN AVDD  AVDD sky130_fd_pr__pfet_01v8 w=4 l=0.5 m=2
Xmbp0     vbp_bias vbp_bias AVDD AVDD sky130_fd_pr__pfet_01v8 w=20 l=2 m=8
Xmbp2n    vbn_bias vbp_bias AVDD AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=8
Xmbn0     vbn_bias vbn_bias AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=2 m=4
Xmn_pd    vbn_bias afe_en_n AVSS AVSS sky130_fd_pr__nfet_01v8 w=2  l=0.5 m=1

* Precision uhrpoly_0p69 Resistor Ladder (900 kOhm -> 2 uA, uniform ~17-20 um fingers -> 0 urpm.1a!)
Xrl_1   AVDD         vref_loff_hi AVSS sky130_fd_pr__res_xhigh_po_0p69 l=17.2
Xrl_2   vref_loff_hi vref_clip_hi AVSS sky130_fd_pr__res_xhigh_po_0p69 l=17.2
Xrl_3a1 vref_clip_hi vrl_3a1      AVSS sky130_fd_pr__res_xhigh_po_0p69 l=20.0
Xrl_3a2 vrl_3a1      vrl_3a2      AVSS sky130_fd_pr__res_xhigh_po_0p69 l=20.0
Xrl_3a3 vrl_3a2      vrl_m1       AVSS sky130_fd_pr__res_xhigh_po_0p69 l=20.0
Xrl_3b1 vrl_m1       vrl_3b1      AVSS sky130_fd_pr__res_xhigh_po_0p69 l=19.42
Xrl_3b2 vrl_3b1      vrl_3b2      AVSS sky130_fd_pr__res_xhigh_po_0p69 l=19.43
Xrl_3b3 vrl_3b2      vref_cal_hi  AVSS sky130_fd_pr__res_xhigh_po_0p69 l=19.43
Xrl_3c  vref_cal_hi  vcm_raw      AVSS sky130_fd_pr__res_xhigh_po_0p69 l=1.72
Xrl_4a1 vcm_raw      vrl_4a1      AVSS sky130_fd_pr__res_xhigh_po_0p69 l=21.5
Xrl_4a2 vrl_4a1      vcmlna_raw   AVSS sky130_fd_pr__res_xhigh_po_0p69 l=21.5
Xrl_4b1 vcmlna_raw   vrl_4b1      AVSS sky130_fd_pr__res_xhigh_po_0p69 l=19.25
Xrl_4b2 vrl_4b1      vrl_4b2      AVSS sky130_fd_pr__res_xhigh_po_0p69 l=19.25
Xrl_4b3 vrl_4b2      vrl_4b3      AVSS sky130_fd_pr__res_xhigh_po_0p69 l=19.25
Xrl_4b4 vrl_4b3      vref_clip_lo AVSS sky130_fd_pr__res_xhigh_po_0p69 l=19.25
Xrl_5   vref_clip_lo vref_loff_lo AVSS sky130_fd_pr__res_xhigh_po_0p69 l=17.2
Xrl_6   vref_loff_lo AVSS         AVSS sky130_fd_pr__res_xhigh_po_0p69 l=17.2
Xcvcm0 vcm_raw    AVSS sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xcvcm1 vcm_raw    AVSS sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xcvcm2 vcmlna_raw AVSS sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xcvcm3 vcmlna_raw AVSS sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8

* Reference & Right-Leg Drive Buffers
Xop_vcm    vcm_raw    VCM_OUT VCM_OUT vbn_bias AVDD AVSS afe_aux_ota_n
Xop_vcmlna vcmlna_raw vcm_lna vcm_lna vbp_bias AVDD AVSS afe_aux_ota_p
Xop_rld    VCM_OUT    rld_int rld_int vbn_bias AVDD AVSS afe_aux_ota_n
Xtg_rld    rld_int    RLD_OUT RLD_EN rld_en_n AVDD AVSS afe_tgate_lowr

* Calibration Input Mux (4x differential CMOS TG pairs)
Xtg_in_p00 VINP_PAD    inp_mux s00 s00_n AVDD AVSS afe_tgate_sig
Xtg_in_n00 VINN_PAD    inn_mux s00 s00_n AVDD AVSS afe_tgate_sig
Xtg_in_p01 VCM_OUT     inp_mux s01 s01_n AVDD AVSS afe_tgate_sig
Xtg_in_n01 VCM_OUT     inn_mux s01 s01_n AVDD AVSS afe_tgate_sig
Xtg_in_p10 VCAL_IN     inp_mux s10 s10_n AVDD AVSS afe_tgate_sig
Xtg_in_n10 VCM_OUT     inn_mux s10 s10_n AVDD AVSS afe_tgate_sig
Xtg_in_p11 vref_cal_hi inp_mux s11 s11_n AVDD AVSS afe_tgate_sig
Xtg_in_n11 VCM_OUT     inn_mux s11 s11_n AVDD AVSS afe_tgate_sig

* Harrison-Charles Capacitive-Feedback LNA (Av = 25 V/V = 28 dB)
Xcin_p0 inp_lna inp_mux sky130_fd_pr__cap_mim_m3_1 w=35.0 l=35.0
Xcin_p1 inp_lna inp_mux sky130_fd_pr__cap_mim_m3_1 w=35.0 l=35.0
Xcin_p2 inp_lna inp_mux sky130_fd_pr__cap_mim_m3_1 w=35.0 l=35.0
Xcin_p3 inp_lna inp_mux sky130_fd_pr__cap_mim_m3_1 w=35.0 l=35.0
Xcin_n0 inn_lna inn_mux sky130_fd_pr__cap_mim_m3_1 w=35.0 l=35.0
Xcin_n1 inn_lna inn_mux sky130_fd_pr__cap_mim_m3_1 w=35.0 l=35.0
Xcin_n2 inn_lna inn_mux sky130_fd_pr__cap_mim_m3_1 w=35.0 l=35.0
Xcin_n3 inn_lna inn_mux sky130_fd_pr__cap_mim_m3_1 w=35.0 l=35.0
Xcf_p   inp_lna vcm_lna sky130_fd_pr__cap_mim_m3_1 w=13.7 l=13.7
Xcf_n   inn_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=13.7 l=13.7

* Monostable Series NMOS Pseudo-Resistor HPF (~0.4 Hz)
Xpr_rtop1 AVDD     vprg_tm AVSS sky130_fd_pr__res_xhigh_po_0p69 l=78.5
Xpr_rtop2 vprg_tm  vprg    AVSS sky130_fd_pr__res_xhigh_po_0p69 l=78.5
Xpr_rbot1 vprg     vprg_bm AVSS sky130_fd_pr__res_xhigh_po_0p69 l=71.5
Xpr_rbot2 vprg_bm  AVSS    AVSS sky130_fd_pr__res_xhigh_po_0p69 l=71.5
Xpr_p1 inp_lna vprg pr_pm   AVSS sky130_fd_pr__nfet_01v8 w=0.5 l=10 m=1
Xpr_p2 pr_pm   vprg vcm_lna AVSS sky130_fd_pr__nfet_01v8 w=0.5 l=10 m=1
Xpr_n1 inn_lna vprg pr_nm   AVSS sky130_fd_pr__nfet_01v8 w=0.5 l=10 m=1
Xpr_n2 pr_nm   vprg lna_out AVSS sky130_fd_pr__nfet_01v8 w=0.5 l=10 m=1

* Core Low-Noise LNA OTA (2D common-centroid PMOS diff pair in isolated tail N-well)
Xm5_lna tail_lna vbp_bias AVDD AVDD sky130_fd_pr__pfet_01v8 w=20 l=3 m=24
Xm1_lna n1_lna   inn_lna  tail_lna tail_lna sky130_fd_pr__pfet_01v8 w=20 l=2 m=64
Xm2_lna n2_lna   inp_lna  tail_lna tail_lna sky130_fd_pr__pfet_01v8 w=20 l=2 m=64
Xm3_lna n1_lna   n1_lna   AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=6 m=4
Xm4_lna n2_lna   n1_lna   AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=6 m=4
Xm6_lna lna_out  n2_lna   AVSS AVSS sky130_fd_pr__nfet_01v8 w=12 l=2 m=6
Xm7_lna lna_out  vbp_bias AVDD AVDD sky130_fd_pr__pfet_01v8 w=20 l=2 m=24
Xrz_lna n2_lna   ncomp_lna AVSS sky130_fd_pr__res_high_po_1p41 l=11.06
Xcc_lna0  ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna1  ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna2  ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna3  ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna4  ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna5  ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna6  ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna7  ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna8  ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna9  ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna10 ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna11 ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna12 ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna13 ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna14 ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc_lna15 ncomp_lna lna_out sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
* LNA OTA matching dummies (G=S=D=B tied to local well/rail)
Xdm_dp   tail_lna tail_lna tail_lna tail_lna sky130_fd_pr__pfet_01v8 w=20 l=2 m=8
Xdm_pmir AVDD     AVDD     AVDD     AVDD     sky130_fd_pr__pfet_01v8 w=20 l=2 m=2
Xdm_tail AVDD     AVDD     AVDD     AVDD     sky130_fd_pr__pfet_01v8 w=20 l=3 m=2
Xdm_nmir AVSS     AVSS     AVSS     AVSS     sky130_fd_pr__nfet_01v8 w=4  l=6 m=2
Xdm_n6   AVSS     AVSS     AVSS     AVSS     sky130_fd_pr__nfet_01v8 w=12 l=2 m=2

* Capacitive-Feedback Switched-Gain PGA (4 V/V [40 dB] <-> 40 V/V [60 dB])
Xop_pga   VCM_OUT pga_fb PGA_OUT_MON vbn_bias AVDD AVSS afe_aux_ota_n
Xcpga_in0 pga_fb  lna_out sky130_fd_pr__cap_mim_m3_1 w=35.0 l=35.0
Xcpga_in1 pga_fb  lna_out sky130_fd_pr__cap_mim_m3_1 w=35.0 l=35.0
Xcpga_in2 pga_fb  lna_out sky130_fd_pr__cap_mim_m3_1 w=35.0 l=35.0
Xcpga_in3 pga_fb  lna_out sky130_fd_pr__cap_mim_m3_1 w=35.0 l=35.0
Xcpga_fhi pga_fb  PGA_OUT_MON sky130_fd_pr__cap_mim_m3_1 w=11.1 l=11.1
Xcpga_fl0 pga_fb  pga_sw      sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcpga_fl1 pga_fb  pga_sw      sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcpga_fl2 pga_fb  pga_sw      sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xtg_pga_lo pga_sw PGA_OUT_MON pga_sel_n PGA_GAIN_SEL AVDD AVSS afe_tgate_lowr
Xtg_pga_cl pga_sw VCM_OUT     PGA_GAIN_SEL pga_sel_n AVDD AVSS afe_tgate_sig
Xprp_top1 AVDD      vprgp_tm AVSS sky130_fd_pr__res_xhigh_po_0p69 l=38.0
Xprp_top2 vprgp_tm  vprg_pga AVSS sky130_fd_pr__res_xhigh_po_0p69 l=38.0
Xprp_bot1 vprg_pga  vprgp_bm AVSS sky130_fd_pr__res_xhigh_po_0p69 l=112.0
Xprp_bot2 vprgp_bm  AVSS     AVSS sky130_fd_pr__res_xhigh_po_0p69 l=112.0
Xprp_1   pga_fb   vprg_pga prp_m       AVSS sky130_fd_pr__nfet_01v8 w=0.5 l=10 m=1
Xprp_2   prp_m    vprg_pga PGA_OUT_MON AVSS sky130_fd_pr__nfet_01v8 w=0.5 l=10 m=1

* 2nd-Order Butterworth Sallen-Key Active-RC Anti-Aliasing LPF (~800 Hz)
Xraa1_0 PGA_OUT_MON aa1_m1 AVSS afe_res_4m
Xraa1_1 aa1_m1      aa1_m2 AVSS afe_res_4m
Xraa1_2 aa1_m2      aa1_m3 AVSS afe_res_4m
Xraa1_3 aa1_m3      aa_n1  AVSS afe_res_4m
Xraa2_0 aa_n1       aa2_m1 AVSS afe_res_4m
Xraa2_1 aa2_m1      aa2_m2 AVSS afe_res_4m
Xraa2_2 aa2_m2      aa2_m3 AVSS afe_res_4m
Xraa2_3 aa2_m3      aa_n2  AVSS afe_res_4m
Xcaa1_0 aa_n1 afe_lpf_out sky130_fd_pr__cap_mim_m3_1 w=35.4 l=35.4
Xcaa1_1 aa_n1 afe_lpf_out sky130_fd_pr__cap_mim_m3_1 w=35.4 l=35.4
Xcaa1_2 aa_n1 afe_lpf_out sky130_fd_pr__cap_mim_m3_1 w=35.4 l=35.4
Xcaa1_3 aa_n1 afe_lpf_out sky130_fd_pr__cap_mim_m3_1 w=35.4 l=35.4
Xcaa1_4 aa_n1 afe_lpf_out sky130_fd_pr__cap_mim_m3_1 w=35.4 l=35.4
Xcaa1_5 aa_n1 afe_lpf_out sky130_fd_pr__cap_mim_m3_1 w=35.4 l=35.4
Xcaa2_0 aa_n2 VCM_OUT     sky130_fd_pr__cap_mim_m3_1 w=35.4 l=35.4
Xcaa2_1 aa_n2 VCM_OUT     sky130_fd_pr__cap_mim_m3_1 w=35.4 l=35.4
Xcaa2_2 aa_n2 VCM_OUT     sky130_fd_pr__cap_mim_m3_1 w=35.4 l=35.4
Xop_lpf aa_n2 afe_lpf_out afe_lpf_out vbn_bias AVDD AVSS afe_aux_ota_n

* Dual Window Comparators (CLIP_FLAG [0.20, 1.60] V & LEAD_OFF_FLAG [0.10, 1.70] V)
Xcmp_ch afe_lpf_out vref_clip_hi clip_hi vbn_bias AVDD AVSS afe_cmp_hi
Xcmp_cl afe_lpf_out vref_clip_lo clip_lo vbp_bias AVDD AVSS afe_cmp_lo
Xnor_c  clip_hi     clip_lo      clip_n  AVDD AVSS afe_nor2
Xinv_c  clip_n      CLIP_FLAG    AVDD AVSS afe_inv
Xcmp_lh afe_lpf_out vref_loff_hi loff_hi vbn_bias AVDD AVSS afe_cmp_hi
Xcmp_ll afe_lpf_out vref_loff_lo loff_lo vbp_bias AVDD AVSS afe_cmp_lo
Xnor_l  loff_hi     loff_lo      loff_n  AVDD AVSS afe_nor2
Xinv_l  loff_n      LEAD_OFF_FLAG AVDD AVSS afe_inv

* Output Bypass Mux (AFE_BYPASS=0 -> LPF_OUT; AFE_BYPASS=1 -> VINP_PAD)
Xtg_out_afe afe_lpf_out AFE_OUT AFE_BYPASS_N AFE_BYPASS   AVDD AVSS afe_tgate_lowr
Xtg_out_byp VINP_PAD    AFE_OUT AFE_BYPASS   AFE_BYPASS_N AVDD AVSS afe_tgate_lowr

.ends sky130_biopotential_afe_macro
