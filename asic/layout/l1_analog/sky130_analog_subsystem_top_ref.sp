* ==============================================================================
* File: asic/layout/l1_analog/sky130_analog_subsystem_top_ref.sp
* Golden Top-Level LVS Reference for `sky130_analog_subsystem_top`
*   Matches exact 54-pin contract of `asic/rtl/user_analog_project_wrapper.v`.
*   100% Transistor-Level SKY130A Integration (ZERO behavioral blocks):
*     - u_afe: sky130_biopotential_afe_macro (Harrison-Charles LNA + PGA + LPF + RLD/VCM + Clip/LeadOff)
*     - u_sup: sky130_analog_support_macro   (BiasGen + Analog LDO + POR + BGR_OK + SAR latch + 4-to-16 trim dec)
*     - u_bgr: bandgap                       (sky130_cw_bandgap 1.205V, 50.7 ppm/C)
*     - u_sar: sar_10b                       (sky130_cw_sar_10b 1.8V 10-bit SAR ADC, MSB-aligned to adc_data[11:2])
* ==============================================================================

.include "sky130_biopotential_afe_macro_ref.sp"
.include "sky130_analog_support_macro_ref.sp"
.include "../../third_party/sky130_cw_bandgap/netlist/schematic/bandgap.sch.spice"
.include "../../third_party/sky130_cw_sar_10b/netlist/layout/sar_10b.lay.spice"

.subckt sky130_analog_subsystem_top vdda1 vssa1 afe_in_p afe_in_n vbg_ref_out afe_rld_out afe_vcm_buf afe_cal_in afe_pga_out_mon afe_lpf_out_mon afe_ibias_ext afe_bypass_p ldo_vout_mon afe_en pga_gain_sel rld_en afe_bypass afe_bypass_n cal_mux_sel[0] cal_mux_sel[1] ldo_en bias_en bias_trim[0] bias_trim[1] bias_trim[2] bias_trim[3] bgr_trim[0] bgr_trim[1] bgr_trim[2] bgr_trim[3] ldo_trim[0] ldo_trim[1] ldo_trim[2] ldo_trim[3] adc_en adc_start adc_clk adc_eoc adc_data[0] adc_data[1] adc_data[2] adc_data[3] adc_data[4] adc_data[5] adc_data[6] adc_data[7] adc_data[8] adc_data[9] adc_data[10] adc_data[11] clip_flag lead_off_flag por_ok bgr_ok

* 1. Biopotential AFE Macro
Xu_afe vdda1 vssa1 afe_in_p afe_in_n afe_cal_in afe_rld_out afe_vcm_buf afe_lpf_out_mon
+ afe_pga_out_mon afe_ibias_ext afe_en pga_gain_sel rld_en afe_bypass afe_bypass_n
+ cal_mux_sel[0] cal_mux_sel[1] clip_flag lead_off_flag sky130_biopotential_afe_macro

* 2. Analog Support Macro (BiasGen + LDO + POR + BGR_OK + Async ADC_START Latch + 4-to-16 BGR Trim Decoder)
Xu_sup vdda1 vssa1 vbg_ref_out bias_en bias_trim[0] bias_trim[1] bias_trim[2] bias_trim[3]
+ bgr_trim[0] bgr_trim[1] bgr_trim[2] bgr_trim[3] ldo_en ldo_trim[0] ldo_trim[1] ldo_trim[2] ldo_trim[3]
+ adc_en adc_start adc_eoc afe_ibias_ext ibias_bgr ldo_vout_mon por_ok bgr_ok sar_en_int sar_rstn_int
+ bgr_oh0 bgr_oh1 bgr_oh2 bgr_oh3 bgr_oh4 bgr_oh5 bgr_oh6 bgr_oh7
+ bgr_oh8 bgr_oh9 bgr_oh10 bgr_oh11 bgr_oh12 bgr_oh13 bgr_oh14 bgr_oh15 sky130_analog_support_macro

* 3. SKY130A Bandgap Reference (`sky130_cw_bandgap`)
Xu_bgr vdda1 vbg_ref_out vssa1 ibias_bgr
+ bgr_oh15 bgr_oh14 bgr_oh13 bgr_oh12 bgr_oh11 bgr_oh10 bgr_oh9 bgr_oh8
+ bgr_oh7 bgr_oh6 bgr_oh5 bgr_oh4 bgr_oh3 bgr_oh2 bgr_oh1 bgr_oh0 bandgap

* 4. SKY130A 1.8V 10-bit SAR ADC (`sky130_cw_sar_10b`, MSB-aligned to adc_data[11:2])
Xu_sar afe_lpf_out_mon afe_vcm_buf adc_data[10] adc_data[11] adc_data[9] adc_data[8]
+ adc_data[7] adc_data[6] sar_rstn_int adc_data[5] adc_data[4] adc_data[3] adc_data[2]
+ adc_eoc vssa1 sar_en_int adc_clk vdda1 vssa1 vdda1 vssa1 sar_10b

* 5. Clean poly tie-lo for LSBs adc_data[1:0] & isolated analog bypass probe tap (~200 Ohm xhr_1p41)
Xtie_d0  adc_data[0] vssa1 vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0
Xtie_d1  adc_data[1] vssa1 vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0
Xtap_byp afe_bypass_p afe_lpf_out_mon vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0

.ends sky130_analog_subsystem_top
