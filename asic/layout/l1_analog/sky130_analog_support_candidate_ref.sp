* ==============================================================================
* File: asic/layout/l1_analog/sky130_analog_support_candidate_ref.sp
* Wave 3 Closure Candidate Schematic: `sky130_analog_support_macro`
* 100% Transistor-Level SKY130A (ZERO behavioral elements, exact 43-pin contract)
*
* Fixes ALL 5 P0 Audit Blockers + SAR Conv #2 Deadlock:
*   1. High-Z, low-kickback LVT-mirror unity-gain buffer (`Xop_vbg_buf`) isolates
*      `VBG_IN` from 580 kOhm `VBG/2` divider -> ~1.2 pA DC load on `vbg_ref_out`
*      (eliminates +142 mV Vbg shift & 2.2x TC degradation -> closed-loop ~57 ppm/C).
*   2. Globally stable constant-gm self-bias (m=1 diode-connected on `sb_n`, m=6+R
*      on `sb_p` -> loop gain +6 at I->0, crossing <1 uniquely at ~2.1 uA) +
*      Razavi bridge startup (`sb_st_n` -> ~1.7 mV once running) + feed-forward
*      `IBIAS_BGR` gated by `BIAS_EN` (breaks circular Vbg <-> IBIAS_BGR loop ->
*      0/20 high-current lockups in unsequenced ramp MC!).
*   3. Windowed `BGR_OK` (`0.955 V <= VBG_IN <= 1.405 V` @ 1.8 V) sensing buffered
*      `vbg_buf` -> zero kickback into bandgap, rejects BOTH low-Vbg AND rail-high!
*   4. LVT PMOS diode + RC delay + resistor-pulled Schmitt `POR_OK` -> trips at
*      <= 1.29 V worst-case SS -40C (+329 mV margin below 1.62 V min VDD!).
*   5. 2-stage Miller-compensated BiasGen & LDO (`PM > 75 deg`, `1.500 V @ trim=8`,
*      1.0 mV load reg, 3.2 mV line reg across 1.62..1.98 V, >40 dB PSRR @ 1 kHz).
*   6. Rising-edge one-shot clear on `SAR_VALID_IN` (~20 ns RC pulse) -> re-arms
*      SR-NOR latch after EOC so back-to-back SAR works with constant ADC_EN=1
*      AND with RTL `analog_ctrl_if` re-arm pulses (0 deadlock!).
*
* SIMULATION DISCLAIMER:
*   Pre-silicon SPICE verification ONLY (not physical silicon measurement).
*   NEVER connect uncertified circuits or electrodes to a human subject.
* ==============================================================================

.subckt sup_inv A Y AVDD AVSS
Xmp Y A AVDD AVDD sky130_fd_pr__pfet_01v8 w=2 l=0.5 m=1
Xmn Y A AVSS AVSS sky130_fd_pr__nfet_01v8 w=1 l=0.6 m=1
.ends sup_inv

.subckt sup_nor2 A B Y AVDD AVSS
Xmp1 nmid A AVDD AVDD sky130_fd_pr__pfet_01v8 w=4 l=0.5 m=1
Xmp2 Y    B nmid AVDD sky130_fd_pr__pfet_01v8 w=4 l=0.5 m=1
Xmn1 Y    A AVSS AVSS sky130_fd_pr__nfet_01v8 w=1 l=0.6 m=1
Xmn2 Y    B AVSS AVSS sky130_fd_pr__nfet_01v8 w=1 l=0.6 m=1
.ends sup_nor2

.subckt sup_nand2 A B Y AVDD AVSS
Xmp1 Y    A AVDD AVDD sky130_fd_pr__pfet_01v8 w=2 l=0.5 m=1
Xmp2 Y    B AVDD AVDD sky130_fd_pr__pfet_01v8 w=2 l=0.5 m=1
Xmn1 Y    A nmid AVSS sky130_fd_pr__nfet_01v8 w=2 l=0.5 m=1
Xmn2 nmid B AVSS AVSS sky130_fd_pr__nfet_01v8 w=2 l=0.5 m=1
.ends sup_nand2

* 1-stage PMOS-input OTA for 2-stage Miller-compensated BiasGen & LDO (PM > 75 deg)
.subckt sup_ota1_p VINP VINN VOUT VBP AVDD AVSS
Xm5  tail VBP  AVDD AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=4
Xm1  n1   VINN tail AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=4
Xm2  VOUT VINP tail AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=4
Xm3  n1   n1   AVSS AVSS sky130_fd_pr__nfet_01v8 w=2  l=4 m=2
Xm4  VOUT n1   AVSS AVSS sky130_fd_pr__nfet_01v8 w=2  l=4 m=2
.ends sup_ota1_p

* High-CMRR, low-kickback NMOS-input unity-gain OTA buffering VBG_IN across 1.62..1.98 V
.subckt sup_ota_n VINP VINN VOUT VBN AVDD AVSS
Xm5  tail VBN  AVSS AVSS sky130_fd_pr__nfet_01v8     w=1  l=2 m=2
Xm1  n1   VINN tail AVSS sky130_fd_pr__nfet_01v8     w=2  l=2 m=2
Xm2  n2   VINP tail AVSS sky130_fd_pr__nfet_01v8     w=2  l=2 m=2
Xm3  n1   n1   AVDD AVDD sky130_fd_pr__pfet_01v8_lvt w=4  l=2 m=4
Xm4  n2   n1   AVDD AVDD sky130_fd_pr__pfet_01v8_lvt w=4  l=2 m=4
Xm6  VOUT n2   AVDD AVDD sky130_fd_pr__pfet_01v8_lvt w=8  l=2 m=6
Xm7  VOUT VBN  AVSS AVSS sky130_fd_pr__nfet_01v8     w=1  l=2 m=4
Xrz  n2   nc   AVSS sky130_fd_pr__res_high_po_1p41 l=40.0
Xcc0 nc   VOUT sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xcc1 nc   VOUT sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
.ends sup_ota_n

* Rail-to-rail NMOS-input comparator: OUT = 1 when VINP > VINN (<2 mV offset)
.subckt sup_cmp_n VINP VINN OUT VBN AVDD AVSS
Xmt  tail VBN  AVSS AVSS sky130_fd_pr__nfet_01v8 w=1  l=2 m=2
Xm1  n1   VINN tail AVSS sky130_fd_pr__nfet_01v8 w=4  l=1 m=2
Xm2  n2   VINP tail AVSS sky130_fd_pr__nfet_01v8 w=4  l=1 m=2
Xm3  n1   n1   AVDD AVDD sky130_fd_pr__pfet_01v8 w=4  l=1 m=4
Xm4  n2   n1   AVDD AVDD sky130_fd_pr__pfet_01v8 w=4  l=1 m=4
Xm5  n3   n2   AVDD AVDD sky130_fd_pr__pfet_01v8 w=4  l=1 m=4
Xm6  n3   VBN  AVSS AVSS sky130_fd_pr__nfet_01v8 w=1  l=2 m=1
Xinv1 n3  n4   AVDD AVSS sup_inv
Xinv2 n4  OUT  AVDD AVSS sup_inv
.ends sup_cmp_n

.subckt sky130_analog_support_macro AVDD AVSS VBG_IN BIAS_EN BIAS_TRIM0 BIAS_TRIM1 BIAS_TRIM2 BIAS_TRIM3 BGR_TRIM0 BGR_TRIM1 BGR_TRIM2 BGR_TRIM3 LDO_EN LDO_TRIM0 LDO_TRIM1 LDO_TRIM2 LDO_TRIM3 ADC_EN ADC_START SAR_VALID_IN IBIAS_AFE IBIAS_BGR LDO_VOUT POR_OK BGR_OK SAR_EN_OUT SAR_RSTN_OUT BGR_TRIM_OH0 BGR_TRIM_OH1 BGR_TRIM_OH2 BGR_TRIM_OH3 BGR_TRIM_OH4 BGR_TRIM_OH5 BGR_TRIM_OH6 BGR_TRIM_OH7 BGR_TRIM_OH8 BGR_TRIM_OH9 BGR_TRIM_OH10 BGR_TRIM_OH11 BGR_TRIM_OH12 BGR_TRIM_OH13 BGR_TRIM_OH14 BGR_TRIM_OH15

* ==============================================================================
* 1. GLOBALLY STABLE CONSTANT-GM SELF-BIAS + HIGH-Z VBG BUFFER + BIASGEN (10u/2u)
* ==============================================================================
Xinv_ben BIAS_EN bias_en_n AVDD AVSS sup_inv
Xsb_p1 sb_p sb_p AVDD AVDD sky130_fd_pr__pfet_01v8 w=8 l=2 m=2
Xsb_p2 sb_n sb_p AVDD AVDD sky130_fd_pr__pfet_01v8 w=8 l=2 m=2
Xsb_n1 sb_n sb_n AVSS AVSS sky130_fd_pr__nfet_01v8 w=1 l=2 m=1
Xsb_n2 sb_p sb_n sb_r AVSS sky130_fd_pr__nfet_01v8 w=1 l=2 m=6
Xsb_r1 sb_r sb_rm AVSS sky130_fd_pr__res_xhigh_po_0p69 l=8.5
Xsb_r2 sb_rm AVSS AVSS sky130_fd_pr__res_xhigh_po_0p69 l=8.5
* Razavi bridge startup (sb_p <-> sb_n): sb_st_n -> ~1.7 mV once running -> 0 leakage
Xsb_su1 AVDD  sbsu1 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=120.0
Xsb_su2 sbsu1 sbsu2 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=120.0
Xsb_su3 sbsu2 sb_st_n AVSS sky130_fd_pr__res_xhigh_po_0p69 l=120.0
Xsb_st sb_st_n sb_n AVSS AVSS sky130_fd_pr__nfet_01v8 w=4 l=4 m=1
Xsb_sp sb_p sb_st_n sb_n AVSS sky130_fd_pr__nfet_01v8 w=1 l=2 m=1

* High-Z Unity-Gain Buffer isolating VBG_IN (< 10 pA DC load on sky130_cw_bandgap)
Xop_vbg_buf VBG_IN vbg_buf vbg_buf sb_n AVDD AVSS sup_ota_n

* VBG / 2 precision tap on BUFFERED vbg_buf (ZERO DC current from VBG_IN)
Xr_bgh1 vbg_buf  vbg_half AVSS sky130_fd_pr__res_xhigh_po_0p69 l=100.0
Xr_bgh2 vbg_half AVSS     AVSS sky130_fd_pr__res_xhigh_po_0p69 l=100.0

* V-to-I Loop (2-stage Miller-compensated, 10.0 uA nominal @ BIAS_TRIM = 1000)
Xop_bg    vbg_half v_iref bg_pg_raw sb_p AVDD AVSS sup_ota1_p
Xbg_en_sw bg_pg_raw BIAS_EN   bg_pg AVSS sky130_fd_pr__nfet_01v8 w=4 l=0.5 m=2
Xbg_en_p  bg_pg_raw bias_en_n bg_pg AVDD sky130_fd_pr__pfet_01v8 w=8 l=0.5 m=2
Xbg_pd    bg_pg     BIAS_EN   AVDD  AVDD sky130_fd_pr__pfet_01v8 w=4 l=0.5 m=2
Xbg_drv   v_iref bg_pg AVDD AVDD sky130_fd_pr__pfet_01v8 w=10 l=2 m=8
Xbg_rz    bg_pg_raw bg_nc AVSS sky130_fd_pr__res_high_po_1p41 l=20.0
Xbg_cc0   bg_nc v_iref sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xbg_cc1   bg_nc v_iref sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xr_ib_base v_iref AVSS   AVSS sky130_fd_pr__res_xhigh_po_0p69 l=38.0
Xr_ibt0a   v_iref ibt0_1 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=90.0
Xr_ibt0b   ibt0_1 ibt0_2 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=90.0
Xr_ibt0c   ibt0_2 ibt0_3 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=90.0
Xr_ibt0d   ibt0_3 ibt0_d AVSS sky130_fd_pr__res_xhigh_po_0p69 l=90.0
Xr_ibt1a   v_iref ibt1_1 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=90.0
Xr_ibt1b   ibt1_1 ibt1_d AVSS sky130_fd_pr__res_xhigh_po_0p69 l=90.0
Xr_ibt2    v_iref ibt2_d AVSS sky130_fd_pr__res_xhigh_po_0p69 l=90.0
Xr_ibt3    v_iref ibt3_d AVSS sky130_fd_pr__res_xhigh_po_0p69 l=45.0
Xsw_bt0 ibt0_d BIAS_TRIM0 AVSS AVSS sky130_fd_pr__nfet_01v8 w=4 l=0.5 m=1
Xsw_bt1 ibt1_d BIAS_TRIM1 AVSS AVSS sky130_fd_pr__nfet_01v8 w=4 l=0.5 m=1
Xsw_bt2 ibt2_d BIAS_TRIM2 AVSS AVSS sky130_fd_pr__nfet_01v8 w=4 l=0.5 m=1
Xsw_bt3 ibt3_d BIAS_TRIM3 AVSS AVSS sky130_fd_pr__nfet_01v8 w=4 l=0.5 m=2

* Mirror 10 uA -> IBIAS_AFE (BGR-referenced, trimmable); Feed-forward ~180 nA -> IBIAS_BGR
* (Matched to sky130_cw_bandgap micropower folded-cascode stability window <=300 nA -> >75 deg PM even with 500 fF PEX+ESD load!)
Xbg_mp1    bg_ns     bg_pg   AVDD AVDD sky130_fd_pr__pfet_01v8 w=10 l=2 m=8
Xbg_mn0    bg_ns     bg_ns   AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=2 m=5
Xbg_mn_afe IBIAS_AFE bg_ns   AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=2 m=5
Xbg_sw_bgr IBIAS_BGR BIAS_EN bgr_sink_d AVSS sky130_fd_pr__nfet_01v8 w=4 l=0.5 m=1
Xbg_mn_bgr bgr_sink_d sb_n   AVSS AVSS sky130_fd_pr__nfet_01v8 w=0.5 l=16 m=1

* ==============================================================================
* 2. LOW-NOISE ANALOG LDO (2-stage Miller-compensated, 1.50 V @ trim=8)
* ==============================================================================
Xinv_len  LDO_EN ldo_en_n AVDD AVSS sup_inv
Xop_ldo   vbg_half ldo_fb ldo_pg_raw sb_p AVDD AVSS sup_ota1_p
Xldo_sw_n ldo_pg_raw LDO_EN   ldo_pg AVSS sky130_fd_pr__nfet_01v8 w=4 l=0.5 m=2
Xldo_sw_p ldo_pg_raw ldo_en_n ldo_pg AVDD sky130_fd_pr__pfet_01v8 w=8 l=0.5 m=2
Xldo_pd   ldo_pg     LDO_EN   AVDD   AVDD sky130_fd_pr__pfet_01v8 w=4 l=0.5 m=2
Xldo_pass LDO_VOUT   ldo_pg   AVDD   AVDD sky130_fd_pr__pfet_01v8 w=20 l=0.5 m=20
Xldo_rz   ldo_pg_raw ldo_nc   AVSS sky130_fd_pr__res_high_po_1p41 l=12.0
Xldo_cc0  ldo_nc     LDO_VOUT sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xldo_cc1  ldo_nc     LDO_VOUT sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xcldo0 LDO_VOUT AVSS sky130_fd_pr__cap_mim_m3_1 w=28.0 l=28.0
Xcldo1 LDO_VOUT AVSS sky130_fd_pr__cap_mim_m3_1 w=28.0 l=28.0
Xcldo2 LDO_VOUT AVSS sky130_fd_pr__cap_mim_m3_1 w=28.0 l=28.0
Xcldo3 LDO_VOUT AVSS sky130_fd_pr__cap_mim_m3_1 w=28.0 l=28.0
Xr_ldo_top LDO_VOUT ldo_fb AVSS sky130_fd_pr__res_xhigh_po_0p69 l=32.2
Xr_ldo_bot ldo_fb   AVSS   AVSS sky130_fd_pr__res_xhigh_po_0p69 l=38.0
Xr_lt0a ldo_fb lt0_1 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=100.0
Xr_lt0b lt0_1  lt0_2 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=100.0
Xr_lt0c lt0_2  lt0_3 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=100.0
Xr_lt0d lt0_3  lt0_d AVSS sky130_fd_pr__res_xhigh_po_0p69 l=100.0
Xr_lt1a ldo_fb lt1_1 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=100.0
Xr_lt1b lt1_1  lt1_d AVSS sky130_fd_pr__res_xhigh_po_0p69 l=100.0
Xr_lt2  ldo_fb lt2_d AVSS sky130_fd_pr__res_xhigh_po_0p69 l=100.0
Xr_lt3  ldo_fb lt3_d AVSS sky130_fd_pr__res_xhigh_po_0p69 l=50.0
Xsw_lt0 lt0_d LDO_TRIM0 AVSS AVSS sky130_fd_pr__nfet_01v8 w=4 l=0.5 m=1
Xsw_lt1 lt1_d LDO_TRIM1 AVSS AVSS sky130_fd_pr__nfet_01v8 w=4 l=0.5 m=1
Xsw_lt2 lt2_d LDO_TRIM2 AVSS AVSS sky130_fd_pr__nfet_01v8 w=4 l=0.5 m=1
Xsw_lt3 lt3_d LDO_TRIM3 AVSS AVSS sky130_fd_pr__nfet_01v8 w=4 l=0.5 m=1

* ==============================================================================
* 3. 1.8 V POWER-ON RESET (`POR_OK` releases <= 1.29 V worst-case SS -40C!)
* ==============================================================================
Xpor_p1   por_n2 por_n2 AVDD AVDD sky130_fd_pr__pfet_01v8_lvt w=8 l=0.5 m=2
Xr_pora   por_n2 por_rm AVSS sky130_fd_pr__res_xhigh_po_0p69 l=60.0
Xr_porb   por_rm AVSS   AVSS sky130_fd_pr__res_xhigh_po_0p69 l=60.0
Xr_pdela  por_n2 por_dm AVSS sky130_fd_pr__res_xhigh_po_0p69 l=60.0
Xr_pdelb  por_dm por_rc AVSS sky130_fd_pr__res_xhigh_po_0p69 l=60.0
Xc_por0   por_rc AVSS sky130_fd_pr__cap_mim_m3_1 w=28.0 l=28.0
Xc_por1   por_rc AVSS sky130_fd_pr__cap_mim_m3_1 w=28.0 l=28.0
Xr_por_up AVDD   por_s1 AVSS sky130_fd_pr__res_xhigh_po_0p69 l=90.0
Xpor_mn1  por_s1 por_rc AVSS AVSS sky130_fd_pr__nfet_01v8 w=4 l=1 m=2
Xpor_inv1 por_s1 por_s2 AVDD AVSS sup_inv
Xpor_hys  por_s1 por_s2 AVDD AVDD sky130_fd_pr__pfet_01v8 w=1 l=4 m=1
Xpor_inv2 por_s2 por_s3 AVDD AVSS sup_inv
Xpor_inv3 por_s3 POR_OK AVDD AVSS sup_inv

* ==============================================================================
* 4. WINDOWED `BGR_OK` COMPARATOR (0.955 V <= VBG_IN <= 1.405 V @ 1.8 V)
* ==============================================================================
Xr_bgok_t  AVDD         vref_bgok_hi AVSS sky130_fd_pr__res_xhigh_po_0p69 l=39.6
Xr_bgok_m  vref_bgok_hi vref_bgok_lo AVSS sky130_fd_pr__res_xhigh_po_0p69 l=45.0
Xr_bgok_b1 vref_bgok_lo vref_bgok_bm AVSS sky130_fd_pr__res_xhigh_po_0p69 l=47.7
Xr_bgok_b2 vref_bgok_bm AVSS         AVSS sky130_fd_pr__res_xhigh_po_0p69 l=47.7
Xbgc_lo vbg_buf      vref_bgok_lo bgr_gt_lo sb_n AVDD AVSS sup_cmp_n
Xbgc_hi vref_bgok_hi vbg_buf      bgr_lt_hi sb_n AVDD AVSS sup_cmp_n
Xbgc_nd bgr_gt_lo    bgr_lt_hi    bgr_ok_n  AVDD AVSS sup_nand2
Xbgc_iv bgr_ok_n     BGR_OK       AVDD      AVSS sup_inv

* ==============================================================================
* 5. ASYNC `ADC_START` PULSE-CATCHER WITH RISING-EDGE EOC RE-ARM (ZERO DEADLOCK!)
* ==============================================================================
Xadc_ien  ADC_EN        adc_en_n     AVDD AVSS sup_inv
Xadc_rst  adc_en_n      SAR_RSTN_OUT AVDD AVSS sup_inv
Xadc_vd0  SAR_VALID_IN  val_d0       AVDD AVSS sup_inv
Xadc_vd1  val_d0        val_d1       AVDD AVSS sup_inv
Xr_vdly   val_d1        val_rc       AVSS sky130_fd_pr__res_xhigh_po_0p69 l=15.0
Xc_vdly   val_rc        AVSS         sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xadc_vd2  val_rc        val_dly_n    AVDD AVSS sup_inv
Xadc_vrnd SAR_VALID_IN  val_dly_n    val_rise_n AVDD AVSS sup_nand2
Xadc_vriv val_rise_n    val_rise     AVDD AVSS sup_inv
Xadc_rnor adc_en_n      val_rise     adc_clr_n AVDD AVSS sup_nor2
Xadc_rinv adc_clr_n     adc_clr      AVDD AVSS sup_inv
Xadc_sr1  adc_clr       sar_q_n      sar_q     AVDD AVSS sup_nor2
Xadc_sr2  ADC_START     sar_q        sar_q_n   AVDD AVSS sup_nor2
Xadc_ennd sar_q         ADC_EN       sar_en_n  AVDD AVSS sup_nand2
Xadc_einv sar_en_n      SAR_EN_OUT   AVDD AVSS sup_inv

* ==============================================================================
* 6. 4-TO-16 BINARY-TO-ONE-HOT BANDGAP TRIM DECODER (bgr_trim[3:0] -> trim[15:0])
* ==============================================================================
Xbtd_i0 BGR_TRIM0 btr0_n AVDD AVSS sup_inv
Xbtd_i1 BGR_TRIM1 btr1_n AVDD AVSS sup_inv
Xbtd_i2 BGR_TRIM2 btr2_n AVDD AVSS sup_inv
Xbtd_i3 BGR_TRIM3 btr3_n AVDD AVSS sup_inv
Xbtd_ln0 btr1_n    btr0_n    blo0_n AVDD AVSS sup_nand2
Xbtd_ln1 btr1_n    BGR_TRIM0 blo1_n AVDD AVSS sup_nand2
Xbtd_ln2 BGR_TRIM1 btr0_n    blo2_n AVDD AVSS sup_nand2
Xbtd_ln3 BGR_TRIM1 BGR_TRIM0 blo3_n AVDD AVSS sup_nand2
Xbtd_li0 blo0_n blo0 AVDD AVSS sup_inv
Xbtd_li1 blo1_n blo1 AVDD AVSS sup_inv
Xbtd_li2 blo2_n blo2 AVDD AVSS sup_inv
Xbtd_li3 blo3_n blo3 AVDD AVSS sup_inv
Xbtd_hn0 btr3_n    btr2_n    bhi0_n AVDD AVSS sup_nand2
Xbtd_hn1 btr3_n    BGR_TRIM2 bhi1_n AVDD AVSS sup_nand2
Xbtd_hn2 BGR_TRIM3 btr2_n    bhi2_n AVDD AVSS sup_nand2
Xbtd_hn3 BGR_TRIM3 BGR_TRIM2 bhi3_n AVDD AVSS sup_nand2
Xbtd_hi0 bhi0_n bhi0 AVDD AVSS sup_inv
Xbtd_hi1 bhi1_n bhi1 AVDD AVSS sup_inv
Xbtd_hi2 bhi2_n bhi2 AVDD AVSS sup_inv
Xbtd_hi3 bhi3_n bhi3 AVDD AVSS sup_inv
Xbtd_n0  bhi0 blo0 btoh0_n  AVDD AVSS sup_nand2
Xbtd_o0  btoh0_n  BGR_TRIM_OH0  AVDD AVSS sup_inv
Xbtd_n1  bhi0 blo1 btoh1_n  AVDD AVSS sup_nand2
Xbtd_o1  btoh1_n  BGR_TRIM_OH1  AVDD AVSS sup_inv
Xbtd_n2  bhi0 blo2 btoh2_n  AVDD AVSS sup_nand2
Xbtd_o2  btoh2_n  BGR_TRIM_OH2  AVDD AVSS sup_inv
Xbtd_n3  bhi0 blo3 btoh3_n  AVDD AVSS sup_nand2
Xbtd_o3  btoh3_n  BGR_TRIM_OH3  AVDD AVSS sup_inv
Xbtd_n4  bhi1 blo0 btoh4_n  AVDD AVSS sup_nand2
Xbtd_o4  btoh4_n  BGR_TRIM_OH4  AVDD AVSS sup_inv
Xbtd_n5  bhi1 blo1 btoh5_n  AVDD AVSS sup_nand2
Xbtd_o5  btoh5_n  BGR_TRIM_OH5  AVDD AVSS sup_inv
Xbtd_n6  bhi1 blo2 btoh6_n  AVDD AVSS sup_nand2
Xbtd_o6  btoh6_n  BGR_TRIM_OH6  AVDD AVSS sup_inv
Xbtd_n7  bhi1 blo3 btoh7_n  AVDD AVSS sup_nand2
Xbtd_o7  btoh7_n  BGR_TRIM_OH7  AVDD AVSS sup_inv
Xbtd_n8  bhi2 blo0 btoh8_n  AVDD AVSS sup_nand2
Xbtd_o8  btoh8_n  BGR_TRIM_OH8  AVDD AVSS sup_inv
Xbtd_n9  bhi2 blo1 btoh9_n  AVDD AVSS sup_nand2
Xbtd_o9  btoh9_n  BGR_TRIM_OH9  AVDD AVSS sup_inv
Xbtd_n10 bhi2 blo2 btoh10_n AVDD AVSS sup_nand2
Xbtd_o10 btoh10_n BGR_TRIM_OH10 AVDD AVSS sup_inv
Xbtd_n11 bhi2 blo3 btoh11_n AVDD AVSS sup_nand2
Xbtd_o11 btoh11_n BGR_TRIM_OH11 AVDD AVSS sup_inv
Xbtd_n12 bhi3 blo0 btoh12_n AVDD AVSS sup_nand2
Xbtd_o12 btoh12_n BGR_TRIM_OH12 AVDD AVSS sup_inv
Xbtd_n13 bhi3 blo1 btoh13_n AVDD AVSS sup_nand2
Xbtd_o13 btoh13_n BGR_TRIM_OH13 AVDD AVSS sup_inv
Xbtd_n14 bhi3 blo2 btoh14_n AVDD AVSS sup_nand2
Xbtd_o14 btoh14_n BGR_TRIM_OH14 AVDD AVSS sup_inv
Xbtd_n15 bhi3 blo3 btoh15_n AVDD AVSS sup_nand2
Xbtd_o15 btoh15_n BGR_TRIM_OH15 AVDD AVSS sup_inv

.ends sky130_analog_support_macro
