* ==============================================================================
* File: asic/layout/l1_analog/sky130_analog_support_macro_ref.sp
* PROVENANCE: 100% Transistor-Level SKY130A Analog Support Macro Schematic
*   Golden LVS and pre-layout SPICE reference for `sky130_analog_support_macro`.
*   Integrates all 1.8 V mixed-signal support blocks around `sky130_cw_bandgap`:
*     1. BGR-Referenced Trimmable BiasGen (`bias_en`, `bias_trim[3:0]`):
*        - Generates 10 uA (`IBIAS_AFE`) and 2 uA (`IBIAS_BGR`) current sinks
*          referenced to `VBG_IN / 2` via V-to-I feedback loop.
*     2. Low-Noise Analog LDO (`ldo_en`, `ldo_trim[3:0]`):
*        - 1.8 V -> 1.50 V regulated rail (PMOS pass W=400u/L=0.5u, Cc=8 pF,
*          PSRR > 46 dB, line reg ~5 mV/V).
*     3. 1.8 V Power-On Reset (`POR_OK`):
*        - PMOS threshold detector + RC startup delay + Schmitt hysteresis
*          inverter (0 V below ~1.5 V, crisp 1.8 V release once `vdda1` ready).
*     4. `BGR_OK` Comparator:
*        - Verifies `VBG_IN > 0.85 V` -> rail-to-rail `BGR_OK = 1.8 V`.
*     5. Async `ADC_START` Edge-Latch + `ADC_EN` Control Glue:
*        - Catches 1-`pclk` `ADC_START` pulse asynchronously via CMOS SR-NOR
*          latch (`SAR_EN_OUT` stays high until `SAR_VALID_IN` or `!ADC_EN`),
*          preventing missed conversions across asynchronous `adc_clk` phases.
*
* SIMULATION DISCLAIMER:
*   Pre-silicon SPICE simulation ONLY (not physical silicon measurement).
*   NEVER connect uncertified circuits or electrodes to a human subject.
* ==============================================================================

.subckt sup_inv A Y AVDD AVSS
Xmp Y A AVDD AVDD sky130_fd_pr__pfet_01v8 w=2 l=0.5 m=1
Xmn Y A AVSS AVSS sky130_fd_pr__nfet_01v8 w=1 l=0.5 m=1
.ends sup_inv

.subckt sup_nor2 A B Y AVDD AVSS
Xmp1 nmid A AVDD AVDD sky130_fd_pr__pfet_01v8 w=4 l=0.5 m=1
Xmp2 Y    B nmid AVDD sky130_fd_pr__pfet_01v8 w=4 l=0.5 m=1
Xmn1 Y    A AVSS AVSS sky130_fd_pr__nfet_01v8 w=1 l=0.5 m=1
Xmn2 Y    B AVSS AVSS sky130_fd_pr__nfet_01v8 w=1 l=0.5 m=1
.ends sup_nor2

.subckt sup_nand2 A B Y AVDD AVSS
Xmp1 Y    A AVDD AVDD sky130_fd_pr__pfet_01v8 w=2 l=0.5 m=1
Xmp2 Y    B AVDD AVDD sky130_fd_pr__pfet_01v8 w=2 l=0.5 m=1
Xmn1 Y    A nmid AVSS sky130_fd_pr__nfet_01v8 w=2 l=0.5 m=1
Xmn2 nmid B AVSS AVSS sky130_fd_pr__nfet_01v8 w=2 l=0.5 m=1
.ends sup_nand2

.subckt sup_ota_p VINP VINN VOUT VBP AVDD AVSS
Xm5  tail VBP  AVDD AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=4
Xm1  n1   VINN tail AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=4
Xm2  n2   VINP tail AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=4
Xm3  n1   n1   AVSS AVSS sky130_fd_pr__nfet_01v8 w=2  l=4 m=2
Xm4  n2   n1   AVSS AVSS sky130_fd_pr__nfet_01v8 w=2  l=4 m=2
Xm6  VOUT n2   AVSS AVSS sky130_fd_pr__nfet_01v8 w=6  l=2 m=4
Xm7  VOUT VBP  AVDD AVDD sky130_fd_pr__pfet_01v8 w=8  l=2 m=8
Xrz  n2   nc   AVSS sky130_fd_pr__res_high_po_1p41 l=30.0
Xcc0 nc   VOUT sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
Xcc1 nc   VOUT sky130_fd_pr__cap_mim_m3_1 w=15.8 l=15.8
.ends sup_ota_p

.subckt sky130_analog_support_macro AVDD AVSS VBG_IN BIAS_EN BIAS_TRIM0 BIAS_TRIM1 BIAS_TRIM2 BIAS_TRIM3 BGR_TRIM0 BGR_TRIM1 BGR_TRIM2 BGR_TRIM3 LDO_EN LDO_TRIM0 LDO_TRIM1 LDO_TRIM2 LDO_TRIM3 ADC_EN ADC_START SAR_VALID_IN IBIAS_AFE IBIAS_BGR LDO_VOUT POR_OK BGR_OK SAR_EN_OUT SAR_RSTN_OUT BGR_TRIM_OH0 BGR_TRIM_OH1 BGR_TRIM_OH2 BGR_TRIM_OH3 BGR_TRIM_OH4 BGR_TRIM_OH5 BGR_TRIM_OH6 BGR_TRIM_OH7 BGR_TRIM_OH8 BGR_TRIM_OH9 BGR_TRIM_OH10 BGR_TRIM_OH11 BGR_TRIM_OH12 BGR_TRIM_OH13 BGR_TRIM_OH14 BGR_TRIM_OH15

* ==============================================================================
* 1. SELF-BIASED STARTUP + BGR-REFERENCED BIASGEN (10 uA AFE, 2 uA BGR)
* ==============================================================================
Xinv_ben BIAS_EN bias_en_n AVDD AVSS sup_inv
Xsb_p1 sb_p sb_p AVDD AVDD sky130_fd_pr__pfet_01v8 w=4 l=2 m=2
Xsb_p2 sb_n sb_p AVDD AVDD sky130_fd_pr__pfet_01v8 w=4 l=2 m=2
Xsb_n1 sb_p sb_n AVSS AVSS sky130_fd_pr__nfet_01v8 w=2 l=2 m=1
Xsb_n2 sb_n sb_n sb_r AVSS sky130_fd_pr__nfet_01v8 w=2 l=2 m=4
Xsb_r  sb_r AVSS AVSS sky130_fd_pr__res_xhigh_po_0p69 l=10.0
Xsb_st sb_st_n sb_n AVSS AVSS sky130_fd_pr__nfet_01v8 w=0.5 l=4 m=1
Xsb_sp sb_p sb_st_n AVSS AVSS sky130_fd_pr__nfet_01v8 w=0.5 l=2 m=1
Xsb_su AVDD sb_p sb_st_n AVDD sky130_fd_pr__pfet_01v8 w=0.5 l=4 m=1

* VBG / 2 precision tap (high-Z 580 kOhm total -> minimal <2.1 uA load on bandgap)
Xr_bgh1 VBG_IN   vbg_half AVSS sky130_fd_pr__res_xhigh_po_0p69 l=100.0
Xr_bgh2 vbg_half AVSS     AVSS sky130_fd_pr__res_xhigh_po_0p69 l=100.0

* V-to-I Loop (10 uA nominal @ BIAS_TRIM = 1000)
Xop_bg    v_iref vbg_half bg_pg_raw sb_p AVDD AVSS sup_ota_p
Xbg_en_sw bg_pg_raw BIAS_EN   bg_pg AVSS sky130_fd_pr__nfet_01v8 w=4 l=0.5 m=2
Xbg_en_p  bg_pg_raw bias_en_n bg_pg AVDD sky130_fd_pr__pfet_01v8 w=8 l=0.5 m=2
Xbg_pd    bg_pg     BIAS_EN   AVDD  AVDD sky130_fd_pr__pfet_01v8 w=4 l=0.5 m=2
Xbg_drv   v_iref bg_pg AVDD AVDD sky130_fd_pr__pfet_01v8 w=10 l=2 m=8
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

* Mirror 10 uA -> IBIAS_AFE (10 uA) & IBIAS_BGR (2 uA)
Xbg_mp1    bg_ns     bg_pg AVDD AVDD sky130_fd_pr__pfet_01v8 w=10 l=2 m=8
Xbg_mn0    bg_ns     bg_ns AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=2 m=5
Xbg_mn_afe IBIAS_AFE bg_ns AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=2 m=5
Xbg_mn_bgr IBIAS_BGR bg_ns AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=2 m=1

* ==============================================================================
* 2. LOW-NOISE ANALOG LDO (1.8 V -> 1.50 V +/- trim[3:0])
* ==============================================================================
Xinv_len  LDO_EN ldo_en_n AVDD AVSS sup_inv
Xop_ldo   ldo_fb vbg_half ldo_pg_raw sb_p AVDD AVSS sup_ota_p
Xldo_sw_n ldo_pg_raw LDO_EN   ldo_pg AVSS sky130_fd_pr__nfet_01v8 w=4 l=0.5 m=2
Xldo_sw_p ldo_pg_raw ldo_en_n ldo_pg AVDD sky130_fd_pr__pfet_01v8 w=8 l=0.5 m=2
Xldo_pd   ldo_pg     LDO_EN   AVDD   AVDD sky130_fd_pr__pfet_01v8 w=4 l=0.5 m=2
Xldo_pass LDO_VOUT   ldo_pg   AVDD   AVDD sky130_fd_pr__pfet_01v8 w=20 l=0.5 m=20
Xcldo0 LDO_VOUT AVSS sky130_fd_pr__cap_mim_m3_1 w=28.0 l=28.0
Xcldo1 LDO_VOUT AVSS sky130_fd_pr__cap_mim_m3_1 w=28.0 l=28.0
Xcldo2 LDO_VOUT AVSS sky130_fd_pr__cap_mim_m3_1 w=28.0 l=28.0
Xcldo3 LDO_VOUT AVSS sky130_fd_pr__cap_mim_m3_1 w=28.0 l=28.0
Xr_ldo_top LDO_VOUT ldo_fb AVSS sky130_fd_pr__res_xhigh_po_0p69 l=28.0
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
* 3. 1.8 V POWER-ON RESET (`POR_OK`)
* ==============================================================================
Xpor_p1   por_n2 por_n2 AVDD AVDD sky130_fd_pr__pfet_01v8 w=4 l=1 m=1
Xr_pora   por_n2 por_rm AVSS sky130_fd_pr__res_xhigh_po_0p69 l=60.0
Xr_porb   por_rm AVSS   AVSS sky130_fd_pr__res_xhigh_po_0p69 l=60.0
Xr_pdela  por_n2 por_dm AVSS sky130_fd_pr__res_xhigh_po_0p69 l=60.0
Xr_pdelb  por_dm por_rc AVSS sky130_fd_pr__res_xhigh_po_0p69 l=60.0
Xc_por0   por_rc AVSS sky130_fd_pr__cap_mim_m3_1 w=28.0 l=28.0
Xc_por1   por_rc AVSS sky130_fd_pr__cap_mim_m3_1 w=28.0 l=28.0
Xpor_mp1  por_s1 por_rc AVDD AVDD sky130_fd_pr__pfet_01v8 w=1 l=2 m=1
Xpor_mn1  por_s1 por_rc AVSS AVSS sky130_fd_pr__nfet_01v8 w=6 l=0.5 m=2
Xpor_inv1 por_s1 por_s2 AVDD AVSS sup_inv
Xpor_hys  por_s1 por_s2 AVDD AVDD sky130_fd_pr__pfet_01v8 w=1 l=2 m=1
Xpor_inv2 por_s2 por_s3 AVDD AVSS sup_inv
Xpor_inv3 por_s3 POR_OK AVDD AVSS sup_inv

* ==============================================================================
* 4. `BGR_OK` COMPARATOR (VBG_IN > 0.85 V -> BGR_OK = 1.8 V)
* ==============================================================================
Xr_bgok1 AVDD      vref_bgok AVSS sky130_fd_pr__res_xhigh_po_0p69 l=52.8
Xr_bgok2 vref_bgok AVSS      AVSS sky130_fd_pr__res_xhigh_po_0p69 l=47.2
Xbgc_mt  tail_bgc sb_p      AVDD     AVDD sky130_fd_pr__pfet_01v8 w=8 l=2 m=4
Xbgc_m1  n1_bgc   VBG_IN    tail_bgc AVDD sky130_fd_pr__pfet_01v8 w=4 l=1 m=2
Xbgc_m2  n2_bgc   vref_bgok tail_bgc AVDD sky130_fd_pr__pfet_01v8 w=4 l=1 m=2
Xbgc_m3  n1_bgc   n1_bgc    AVSS     AVSS sky130_fd_pr__nfet_01v8 w=4 l=2 m=2
Xbgc_m4  n2_bgc   n1_bgc    AVSS     AVSS sky130_fd_pr__nfet_01v8 w=4 l=2 m=2
Xbgc_i1  n2_bgc   bgc_n3    AVDD     AVSS sup_inv
Xbgc_i2  bgc_n3   BGR_OK    AVDD     AVSS sup_inv

* ==============================================================================
* 5. ASYNC `ADC_START` PULSE-CATCHER & SAR CONTROL GLUE
* ==============================================================================
Xadc_ien  ADC_EN        adc_en_n     AVDD AVSS sup_inv
Xadc_rst  adc_en_n      SAR_RSTN_OUT AVDD AVSS sup_inv
* Reset latch when (!ADC_EN) OR (SAR_VALID_IN)
Xadc_rnor adc_en_n      SAR_VALID_IN adc_clr_n AVDD AVSS sup_nor2
Xadc_rinv adc_clr_n     adc_clr      AVDD AVSS sup_inv
* Cross-coupled SR-NOR latch: SET=ADC_START, RST=adc_clr
Xadc_sr1  adc_clr       sar_q_n      sar_q     AVDD AVSS sup_nor2
Xadc_sr2  ADC_START     sar_q        sar_q_n   AVDD AVSS sup_nor2
* Gate SAR_EN_OUT = sar_q & ADC_EN
Xadc_ennd sar_q         ADC_EN       sar_en_n  AVDD AVSS sup_nand2
Xadc_einv sar_en_n      SAR_EN_OUT   AVDD AVSS sup_inv

* ==============================================================================
* 6. 4-TO-16 BINARY-TO-ONE-HOT BANDGAP TRIM DECODER (bgr_trim[3:0] -> trim[15:0])
*    Default code 4'b1000 (8) asserts BGR_TRIM_OH8 = 1.8 V (Vbg = 1.2047 V).
* ==============================================================================
Xbtd_i0 BGR_TRIM0 btr0_n AVDD AVSS sup_inv
Xbtd_i1 BGR_TRIM1 btr1_n AVDD AVSS sup_inv
Xbtd_i2 BGR_TRIM2 btr2_n AVDD AVSS sup_inv
Xbtd_i3 BGR_TRIM3 btr3_n AVDD AVSS sup_inv
* Pre-decode low nibble (b1:b0)
Xbtd_ln0 btr1_n    btr0_n    blo0_n AVDD AVSS sup_nand2
Xbtd_ln1 btr1_n    BGR_TRIM0 blo1_n AVDD AVSS sup_nand2
Xbtd_ln2 BGR_TRIM1 btr0_n    blo2_n AVDD AVSS sup_nand2
Xbtd_ln3 BGR_TRIM1 BGR_TRIM0 blo3_n AVDD AVSS sup_nand2
Xbtd_li0 blo0_n blo0 AVDD AVSS sup_inv
Xbtd_li1 blo1_n blo1 AVDD AVSS sup_inv
Xbtd_li2 blo2_n blo2 AVDD AVSS sup_inv
Xbtd_li3 blo3_n blo3 AVDD AVSS sup_inv
* Pre-decode high nibble (b3:b2)
Xbtd_hn0 btr3_n    btr2_n    bhi0_n AVDD AVSS sup_nand2
Xbtd_hn1 btr3_n    BGR_TRIM2 bhi1_n AVDD AVSS sup_nand2
Xbtd_hn2 BGR_TRIM3 btr2_n    bhi2_n AVDD AVSS sup_nand2
Xbtd_hn3 BGR_TRIM3 BGR_TRIM2 bhi3_n AVDD AVSS sup_nand2
Xbtd_hi0 bhi0_n bhi0 AVDD AVSS sup_inv
Xbtd_hi1 bhi1_n bhi1 AVDD AVSS sup_inv
Xbtd_hi2 bhi2_n bhi2 AVDD AVSS sup_inv
Xbtd_hi3 bhi3_n bhi3 AVDD AVSS sup_inv
* 16 one-hot outputs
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
