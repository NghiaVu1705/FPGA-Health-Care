* ==============================================================================
* File: asic/layout/l1_analog/sky130_afe_ota_macro_ref.sp
* PROVENANCE: 100% transistor/passive-level SKY130A analog macro schematic
*   Golden LVS and pre-layout SPICE reference for `sky130_afe_ota_macro`.
*   Every single device corresponds 1:1 to physical SKY130A silicon geometry
*   drawn in `asic/layout/l1_analog/build_afe_ota_macro.py`:
*     - Common-centroid 2D PMOS differential input pair (`Xm1`, `Xm2`) in a
*       dedicated isolated N-well (`bulk = tail`) with matching dummies.
*     - Interdigitated common-centroid NMOS current mirror (`Xm3`, `Xm4`) with
*       outer dummy fingers tied to `AVSS`.
*     - Interdigitated PMOS bias/load mirror (`Xmbp0`, `Xm7`) + tail current
*       source (`Xm5`) with outer dummy fingers tied to `AVDD`.
*     - Stage-2 common-source NMOS (`Xm6`) with outer dummy fingers tied to `AVSS`.
*     - Real SKY130A P+ high-R poly nulling resistor (`Xrz`, ~2.80 kOhm).
*     - Real SKY130A 4x4 MiM Miller compensation capacitor (`Xcc0..Xcc15`, ~12.0 pF).
*     - Real SKY130A CMOS transmission-gate bypass switch (`Xsw_n`, `Xsw_p`).
*
* NOTE: Assumes `.option scale=1u` (set by SKY130A `sky130.lib.spice`), matching
*   Magic `ext2spice lvs; ext2spice scale off` micron-unit device parameters.
*
* SIMULATION DISCLAIMER:
*   Pre-silicon SPICE simulation ONLY (not physical silicon measurement).
*   NEVER connect uncertified circuits or electrodes to a human subject.
* ==============================================================================

.subckt sky130_afe_ota_macro AVDD AVSS VINP VINN VOUT IBIAS BYP_EN BYP_ENB BYP_IN BYP_OUT

* Bias PMOS mirror reference (IBIAS sinks 10 uA; W_tot=160u, L=2u)
Xmbp0 IBIAS IBIAS AVDD AVDD sky130_fd_pr__pfet_01v8 w=20 l=2 m=8

* Tail PMOS current source (~20 uA; W_tot=480u, L=3u for high Rout / CMRR)
Xm5   tail  IBIAS AVDD AVDD sky130_fd_pr__pfet_01v8 w=20 l=3 m=24

* Common-centroid PMOS differential pair (dedicated N-well: bulk = tail)
* 4 rows x 16 active fingers/row per side -> W_tot=1280u, L=2u per side
Xm1   n1    VINN  tail tail sky130_fd_pr__pfet_01v8 w=20 l=2 m=64
Xm2   n2    VINP  tail tail sky130_fd_pr__pfet_01v8 w=20 l=2 m=64

* Interdigitated common-centroid NMOS current-mirror load (W_tot=16u, L=6u/side)
Xm3   n1    n1    AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=6 m=4
Xm4   n2    n1    AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=6 m=4

* Stage-2 common-source NMOS (W_tot=72u, L=2u) + PMOS load (~30 uA; W_tot=480u, L=2u)
Xm6   VOUT  n2    AVSS AVSS sky130_fd_pr__nfet_01v8 w=12 l=2 m=6
Xm7   VOUT  IBIAS AVDD AVDD sky130_fd_pr__pfet_01v8 w=20 l=2 m=24

* Matching dummy fingers (G=S=D=B tied to local well/rail; zero DC current)
Xdm_dp   tail tail tail tail sky130_fd_pr__pfet_01v8 w=20 l=2 m=8
Xdm_pmir AVDD AVDD AVDD AVDD sky130_fd_pr__pfet_01v8 w=20 l=2 m=2
Xdm_tail AVDD AVDD AVDD AVDD sky130_fd_pr__pfet_01v8 w=20 l=3 m=2
Xdm_nmir AVSS AVSS AVSS AVSS sky130_fd_pr__nfet_01v8 w=4  l=6 m=2
Xdm_n6   AVSS AVSS AVSS AVSS sky130_fd_pr__nfet_01v8 w=12 l=2 m=2

* Miller RHP-zero nulling resistor Rz (~2.80 kOhm)
* Real SKY130A P+ high-R poly resistor (w=1.41u, l_drawn=10.90u -> l_ext=11.06u)
Xrz   n2    ncomp AVSS sky130_fd_pr__res_high_po_1p41 l=11.06

* Miller compensation capacitor Cc (~12.03 pF): 4x4 array of 19.2u x 19.2u MiM tiles
* Top plate (mimcap / met4) = ncomp, Bottom plate (met3) = VOUT
Xcc0  ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc1  ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc2  ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc3  ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc4  ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc5  ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc6  ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc7  ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc8  ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc9  ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc10 ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc11 ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc12 ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc13 ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc14 ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2
Xcc15 ncomp VOUT sky130_fd_pr__cap_mim_m3_1 w=19.2 l=19.2

* CMOS Transmission-Gate Analog Bypass Switch (BYP_IN <-> BYP_OUT)
* NMOS: W_tot=20u, L=0.5u (4x5u); PMOS: W_tot=40u, L=0.5u (8x5u) -> Ron < 100 Ohm
Xsw_n BYP_IN BYP_EN  BYP_OUT AVSS sky130_fd_pr__nfet_01v8 w=5 l=0.5 m=4
Xsw_p BYP_IN BYP_ENB BYP_OUT AVDD sky130_fd_pr__pfet_01v8 w=5 l=0.5 m=8

.ends sky130_afe_ota_macro
