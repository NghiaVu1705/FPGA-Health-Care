* ==============================================================================
* File: asic/layout/l1_analog/sky130_analog_subsystem_candidate_ref.sp
* Wave 3 Closure Candidate Top-Level LVS Reference for `sky130_analog_subsystem_top`
*   Matches exact 54-pin contract of `asic/rtl/user_analog_project_wrapper.v`.
*   100% Transistor-Level SKY130A Integration (ZERO behavioral blocks):
*     - u_afe: sky130_biopotential_afe_macro (Wave 3 candidate, Vth-tracked pseudo-R)
*     - u_sup: sky130_analog_support_macro   (Wave 3 candidate, 5 P0s + SAR B2B fixed)
*     - u_bgr: bandgap                       (sky130_cw_bandgap 1.205V)
*     - u_sar: sar_10b                       (sky130_cw_sar_10b 1.8V 10-bit SAR ADC)
*     - ESD:   11x dual-rail SKY130A clamps (22x 60 um^2 diodes) + 3x ~200 Ohm poly-R
* ==============================================================================

.include "sky130_biopotential_afe_candidate_ref.sp"
.include "sky130_analog_support_candidate_ref.sp"
.include "../../third_party/sky130_cw_bandgap/netlist/schematic/bandgap.sch.spice"
.include "../../third_party/sky130_cw_sar_10b/netlist/layout/sar_10b.lay.spice"

.subckt sky130_analog_subsystem_top vdda1 vssa1 afe_in_p afe_in_n vbg_ref_out afe_rld_out afe_vcm_buf afe_cal_in afe_pga_out_mon afe_lpf_out_mon afe_ibias_ext afe_bypass_p ldo_vout_mon afe_en pga_gain_sel rld_en afe_bypass afe_bypass_n cal_mux_sel[0] cal_mux_sel[1] ldo_en bias_en bias_trim[0] bias_trim[1] bias_trim[2] bias_trim[3] bgr_trim[0] bgr_trim[1] bgr_trim[2] bgr_trim[3] ldo_trim[0] ldo_trim[1] ldo_trim[2] ldo_trim[3] adc_en adc_start adc_clk adc_eoc adc_data[0] adc_data[1] adc_data[2] adc_data[3] adc_data[4] adc_data[5] adc_data[6] adc_data[7] adc_data[8] adc_data[9] adc_data[10] adc_data[11] clip_flag lead_off_flag por_ok bgr_ok

* 1. Biopotential AFE Macro (sensitive input gates isolated behind ~200 Ohm ESD poly-R)
Xu_afe vdda1 vssa1 afe_in_p_int afe_in_n_int afe_cal_in_int afe_rld_out afe_vcm_buf afe_lpf_out_mon
+ afe_pga_out_mon afe_ibias_ext afe_en pga_gain_sel rld_en afe_bypass afe_bypass_n
+ cal_mux_sel[0] cal_mux_sel[1] clip_flag lead_off_flag sky130_biopotential_afe_macro

* 2. Analog Support Macro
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

* 5. Poly Tie-Lo for LSBs adc_data[1:0], Bypass Probe Tap, & 3x ESD Series Poly Resistors (~200 Ohm)
Xtie_d0     adc_data[0]  vssa1           vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0
Xtie_d1     adc_data[1]  vssa1           vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0
Xtap_byp    afe_bypass_p afe_lpf_out_mon vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0
Xesd_r_inp  afe_in_p     afe_in_p_int    vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0
Xesd_r_inn  afe_in_n     afe_in_n_int    vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0
Xesd_r_cal  afe_cal_in   afe_cal_in_int  vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0

* 6. On-Chip Dual-Rail SKY130A ESD Clamps on ALL 11 North io_analog[0..10] Pins
*    Physical geometry: 10 x 6 um (60 um^2, perim 32 um) per diode.
*    Note: area=6e+13, perim=3.2e+07 match Magic `ext2spice lvs` sky130A.tech
*    (`a=area*1E12 p=perim*1E6`) convention; SPICE sims normalize by 1e-12/1e-6.
Xesd_dn_0 vssa1 afe_in_p sky130_fd_pr__diode_pw2nd_05v5 area=6e+13 perim=3.2e+07
Xesd_up_0 afe_in_p vdda1 sky130_fd_pr__diode_pd2nw_05v5 area=6e+13 perim=3.2e+07
Xesd_dn_1 vssa1 afe_in_n sky130_fd_pr__diode_pw2nd_05v5 area=6e+13 perim=3.2e+07
Xesd_up_1 afe_in_n vdda1 sky130_fd_pr__diode_pd2nw_05v5 area=6e+13 perim=3.2e+07
Xesd_dn_2 vssa1 vbg_ref_out sky130_fd_pr__diode_pw2nd_05v5 area=6e+13 perim=3.2e+07
Xesd_up_2 vbg_ref_out vdda1 sky130_fd_pr__diode_pd2nw_05v5 area=6e+13 perim=3.2e+07
Xesd_dn_3 vssa1 afe_rld_out sky130_fd_pr__diode_pw2nd_05v5 area=6e+13 perim=3.2e+07
Xesd_up_3 afe_rld_out vdda1 sky130_fd_pr__diode_pd2nw_05v5 area=6e+13 perim=3.2e+07
Xesd_dn_4 vssa1 afe_vcm_buf sky130_fd_pr__diode_pw2nd_05v5 area=6e+13 perim=3.2e+07
Xesd_up_4 afe_vcm_buf vdda1 sky130_fd_pr__diode_pd2nw_05v5 area=6e+13 perim=3.2e+07
Xesd_dn_5 vssa1 afe_cal_in sky130_fd_pr__diode_pw2nd_05v5 area=6e+13 perim=3.2e+07
Xesd_up_5 afe_cal_in vdda1 sky130_fd_pr__diode_pd2nw_05v5 area=6e+13 perim=3.2e+07
Xesd_dn_6 vssa1 afe_pga_out_mon sky130_fd_pr__diode_pw2nd_05v5 area=6e+13 perim=3.2e+07
Xesd_up_6 afe_pga_out_mon vdda1 sky130_fd_pr__diode_pd2nw_05v5 area=6e+13 perim=3.2e+07
Xesd_dn_7 vssa1 afe_lpf_out_mon sky130_fd_pr__diode_pw2nd_05v5 area=6e+13 perim=3.2e+07
Xesd_up_7 afe_lpf_out_mon vdda1 sky130_fd_pr__diode_pd2nw_05v5 area=6e+13 perim=3.2e+07
Xesd_dn_8 vssa1 afe_ibias_ext sky130_fd_pr__diode_pw2nd_05v5 area=6e+13 perim=3.2e+07
Xesd_up_8 afe_ibias_ext vdda1 sky130_fd_pr__diode_pd2nw_05v5 area=6e+13 perim=3.2e+07
Xesd_dn_9 vssa1 afe_bypass_p sky130_fd_pr__diode_pw2nd_05v5 area=6e+13 perim=3.2e+07
Xesd_up_9 afe_bypass_p vdda1 sky130_fd_pr__diode_pd2nw_05v5 area=6e+13 perim=3.2e+07
Xesd_dn_10 vssa1 ldo_vout_mon sky130_fd_pr__diode_pw2nd_05v5 area=6e+13 perim=3.2e+07
Xesd_up_10 ldo_vout_mon vdda1 sky130_fd_pr__diode_pd2nw_05v5 area=6e+13 perim=3.2e+07

.ends sky130_analog_subsystem_top
