# Hardware Independent Verification & Signoff Report (V2.1 — GO FOR JLCPCB MANUFACTURING & 3D PRINTING)

**Project:** HealthCare_System Clinical Multi-Modal Vital-Signs Monitor (V2.1)  
**Scope:** Bo 1 V2.1 (`hardware/pcb/afe_ads1299_iso/`), Bo 2 V2.1 (`hardware/pcb/fpga_carrier/`), V2.1 LCSC BOM & SPICE (`hardware/pcb/bom_master/`, `hardware/pcb/spice/`), and V2.1 Print-Ready 3D Mechanical Enclosure + Full Patient Cable System (`hardware/enclosure/`)  
**Verification Role:** Independent V2.1 Final Signoff Auditor (`verifier-v21`)  
**Verification Date:** 2026-12-29  
**Toolchain:** KiCad `10.0.5` (`kicad-cli` + `pcbnew` Python API), `ngspice-47`, EasyEDA/JLCPCB official footprint database + `Bouni/kicad-jlcpcb-tools` & `matthewlai/JLCKicadTools` rotation DBs, GemCAD `step_checker` (`OCCT 7.9.3.1` / `build123d` / `trimesh`)  
**Final Verdict:** **V2.1 — GO FOR JLCPCB MANUFACTURING & 3D PRINTING (100% OF ALL 7 V2.1 ACCEPTANCE GATES INDEPENDENTLY VERIFIED PASS)**

---

## Executive Signoff Matrix (V2.1)

| Gate | Description | Key Independently Measured V2.1 Metrics | Verdict |
| :--- | :--- | :--- | :---: |
| **Gate 1** | LCSC BOM, CPL Centroids/Rotations & PCBA Cost Audit | Bo 1 V2.1 **`103/103`** SMD (`0` THT-in-CPL, `0` DNP, `0.0000 mm` center err, `12/12` non-passive JLCPCB rotations verified, `J_ECG`/`J_EEG` `C20182914` `SJ1-3523N` 100% exact 8-pad/hole match); Bo 2 V2.1 **`117/117`** SMD (`0` THT-in-CPL, `0` DNP, `J3`/`J11` `C165948` `Mid Y=5.140 mm` within **`0.036 mm`** of EasyEDA `+1.424 mm` origin `5.104 mm`, `SW4` `C431540` `MSK12C02` within **`0.025 mm`** of EasyEDA origin, ALL non-passive EasyEDA pad-cloud rotations verified incl. `U8` `90°`, `U9` `0°`, `J5` `180°`, `D1..D11` cathode-exact `delta=0°`, `Q1..Q3` `delta=+180°`, `U7` `180°`); `lcsc_parts_catalog.json` `v2.1.0` (`80` codes, `0` unknown LCSC); qty-5 PCBA delivered est. **`$509.45`** + Bambu A1 print **`$7.50–$9.40`** (`450.80 cm³`) | **PASS** |
| **Gate 2** | SPICE & Power Validation (`ngspice-47`) | All **5/5** `.cir` decks exit **`rc=0`** and match `spice_summary.json` (incl. V2.1 `2 mVpp / 1 mVpk` `SIN(0 1m 100k)` wording): `TPS54302` (`9–15 V → 5.056 V / 2.5 A`): `V_fb=0.5960 V`, `V_out=5.054–5.058 V`, ripple **`5.86–9.59 mVpp`** (`<< 30 mVpp`), `I_L_pk <= 2.926 A` (`1.25×=3.658 A << 5.5 A` `Isat`); 3S `VBAT_SENSE` `100k/22k` (`1.623–2.633 V < 3.3 V`, `f_c=88.27 Hz`); AFE EMI (`-0.006 dB @ 500 Hz`, `-37.33 dB @ 1 MHz`, `-57.33 dB @ 10 MHz`); RLD (`PM=+72.54°`, `0.37%` OS); I²C `2.2 kΩ` (`130.5–186.5 ns << 300 ns`, `V_OL=0.073 V`); LDO RC (`-31.53 dB @ 100 kHz`, `-50.33 dB @ 1 MHz`, `0.259 mVpp` post-LDO) | **PASS** |
| **Gate 3** | KiCad 10.0.5 Schematic ERC | `--severity-all`: Bo 1 V2.1 **`0` Errors / `0` Warnings / `0` Unconnected**; Bo 2 V2.1 **`0` Errors / `0` Warnings / `0` Unconnected** | **PASS** |
| **Gate 4** | KiCad 10.0.5 Strict DRC, Isolation DRU, Power Copper Graph, Drills & Parity | Both boards (`--refill-zones --schematic-parity --severity-all`): **`0` Violations / `0` Warnings / `0` Unconnected / `0` Parity**. **Bo 1:** `79/79` functional (`103/103` named) nets classified (`0` Default-only), negative DRU test fires `Galvanic_Isolation_FPGA_to_Patient_4mm`, `0` copper in `5.0 mm` band, **`>= 5.600 mm`** clearance (`5.600 mm` `In1/In2`, `6.120 mm` `F/B.Cu`), `45.0×2.60 mm` slot, honest `1.5kV DC-DC / 5kV ISO7741 BARRIER` silkscreen, `1.600 mm` 4L stackup, separate `-PTH`/`-NPTH` drills (`AFE_H1..H4` strictly NPTH). **Bo 2:** strict `.kicad_pro` rules enabled (`solder_mask_min_width=0.10`, negative mask-bridge DRC triggers violation; `courtyards_overlap=error`, `pth/npth_inside_courtyard=error`, `POWER_3A` `1.20 mm` & `BUCK_SW` `1.00 mm` netclasses, `0` stale `BOOST_SW`), programmatic copper graph confirms **`1.00–1.50 mm`** trunks on ALL high-current rails (`0` vias on `/BUCK5V_SW` & `/V_12V_SYS`, `4×` stitched vias on layer hops, `0` power neckdowns), `SW4` `MSK12C02` exact match, strict `PMOD1/J24` lock (`0` forbidden pins), `12/12` `J_HOST↔J2` parity, `U9` `TMP117` 8-seg `1.0 mm` U-slot + `B.Cu` keepout, separate `-PTH`/`-NPTH` drills (`0` `MixedPlating`), `1.60 mm` thickness | **PASS** |
| **Gate 5** | 3D CAD Print-Readiness, V2.1 Mechanical Fixes, 9/9 Port Alignment & Non-Partial Interference | All **5/5** printable `.step` & `.stl` pairs (`<= 250×250 mm` Bambu A1 bed, total **`450.80 cm³`**): `1/1` valid solid, **`shell_count = 1`**, `open_shells = 0`, `BHE = 0`, STL watertight `True` & **`1` component**, GemCAD FDM DFM (`0.4 mm` nozzle, `resume=False`) **`5/5 PASS` (`0` findings)**, EMG cuff 4× pairs exact **`20.0000 mm`**. All **4 V2.1 mechanical fixes verified by OCCT metrology:** (1) `front_bezel` 4× `OD 8.40 mm` display bosses w/ open `Ø4.00×6.20 mm` bores (`0.0000 mm³` probe); (2) `bottom_cover` 2× rear slide-in tongues + catching shelves + 2× front M3 CSK screws/open `Ø4.00 mm` heat-set insert bosses (`0.200 mm` boss-to-body & lid-to-LiPo clearance, `0.0 mm³` LiPo/XT30 interference); (3) open-front fingertip sensor terrace (`U8 MAX30102` **`1.975 mm`** & `U9 TMP117` **`1.935 mm`** rim-to-sensor `<= 2.0 mm`, `0.0000 mm³` finger corridor obstruction, `0.405 mm` min clearance to all 227 fresh Bo 2 solids, `0.250 mm` to buttons); (4) Bo 1 corner **`0.5000 mm`** (`>= 0.50 mm`), 3S LiPo under bezel **`1.7893 mm`** (`>= 0.80 mm`), Left USB-C `45°` chamfered pocket, **9/9 ports `<= 0.15 mm`** vs fresh PCBs/Sipeed STEPs. Both assemblies strictly NEWER than both PCB STEPs; full non-partial (`partial_audit = False`, `resume = False`) OCCT audits: `healthcare_monitor_assembly.step` (**`134/134`** valid solids) & `healthcare_monitor_full_system.step` (**`181/181`** valid solids) BOTH **`interference_free = True` (`0` collisions, `0.0 mm³`)** | **PASS** |
| **Gate 6** | Fresh Independent Visual Inspection (`read_file`) | Freshly rendered and inspected at high resolution via `read_file`: Bo 1 V2.1 Top & Bottom (`kicad-cli pcb render`), Bo 2 V2.1 Top & Bottom (`kicad-cli pcb render`), V2.1 4-fix mechanical closeups (open bezel bores, ergonomic sensor terrace, battery lid retention, Bo 1 corner), 4-wall orthographic port alignments + chamfered Left USB-C pocket + interior plan, and full-system 3/4 + installed bottom battery lid — **`0` visual defects, collisions, or clipped silkscreens** | **PASS** |
| **Gate 7** | Repo Hygiene, Zero-Conflict & Deliverable Completeness | `0` tracked modified files (`git diff --stat` empty), `0` absolute user-home path leaks across all files in `hardware/`, `0` `.bak`/`.tmp`/`__pycache__`/`.pyc`/`.DS_Store`/`.lck`/`fp-info-cache` junk files, all required V2.1 Gerber/Drill/BOM/CPL/STEP/STL deliverables verified present and non-empty | **PASS** |

---

## Gate 1 — LCSC BOM, CPL Centroids/Rotations & PCBA Cost Audit (V2.1)

Independently cross-checked `hardware/pcb/bom_master/lcsc_parts_catalog.json` (`v2.1.0`, `80` indexed real LCSC C-codes), `hardware/pcb/bom_master/pcba_cost_and_bom_audit.md`, both boards' `bom_jlcpcb.csv` + `cpl_jlcpcb.csv` against `.kicad_pcb` pads via `pcbnew`, AND verified non-passive component origins and rotations directly against official EasyEDA/JLCPCB component footprints (`easyeda.com` package definitions) plus `Bouni/kicad-jlcpcb-tools` (`placement_centre()`) & `matthewlai/JLCKicadTools` (`cpl_rotations_db.csv`).

| Metric | Bo 1 V2.1 (`afe_ads1299_iso`) | Bo 2 V2.1 (`fpga_carrier`) | Requirement | Result |
| :--- | :---: | :---: | :---: | :---: |
| Total PCB Footprints | 118 | 132 | — | Verified |
| BOM Rows / Total Placed Parts | 26 / 109 | 55 / 127 | Match PCB/Schematics | **PASS** |
| SMD Footprints (`cpl_jlcpcb.csv`) | **103 / 103** | **117 / 117** | 1:1 SMD parity, 0 THT-in-CPL, 0 DNP | **PASS** |
| Unknown / Invalid LCSC C-Codes | **0** | **0** | 100% real catalog LCSC codes | **PASS** |
| Body-Center / EasyEDA Origin Accuracy | **`0.0000 mm`** | **`0.0000 mm`** (`J3`/`J11`: **`0.036 mm`**, `SW4`: **`0.025 mm`** vs EasyEDA) | `<= 0.25 mm` vs JLCPCB/EasyEDA | **PASS** |
| JLCPCB Basic SMD Share | **65 / 103 (`63.1%`)** | **89 / 117 (`76.1%`)** | Basic Parts optimized | **PASS** |
| Est. Unit BOM / Qty-5 PCB+PCBA | `$54.46` / `$330.30` | `$13.79` / `$151.15` | Combined delivered **`$509.45`** (incl. `$28` ship) | **PASS** |

### 1.1 Critical V2.1 Footprint, Origin & SMT Rotation Verification
- **Bo 1 `J_ECG` / `J_EEG` (`C20182914`, Same Sky/CUI `SJ1-3523N`):** Verified 100% (`0.00 mm`) 8-feature physical match against EasyEDA `C20182914` (`AUDIO-TH_SJ1-3523N`: 3 PTH pads `S/T/R` at `5.0 mm` axial / `10.0 mm` transverse + 5× `Ø1.20 mm` NPTH pegs).
- **Bo 1 CPL Rotations (`12/12` non-passive SMD parts verified):** `C_VCAP1` (`C7196`, `CP_EIA-3528-21`) `+180°` → `180.0°`; `U_ADS1299` (`C476817`, `TQFP-64`) `+270°` → `180.0°`; `U_ISO1/2` (`C571196`, `SOIC-16W`) `+270°` → `0.0°`; `U_NEG_LDO` (`C33835`, `MSOP-8`), `U_POS_LDO` (`C2869949`, `SOT-23-5`), `U_DIG_LDO` (`C80670`, `SOT-23-5`), `U_INV` (`C69527`, `SOT-23-6`), `U_TVS1..4` (`C138714`, `USON-10`) `+270°` → `270.0°` (all matching `matthewlai/JLCKicadTools` / `Bouni/kicad-jlcpcb-tools`).
- **Bo 2 `J3` / `J11` (`TYPE-C-31-M-12`, `C165948`) CRITICAL CPL VERIFICATION:**
  - Official EasyEDA `C165948` (`USB-C_SMD-TYPE-C-31-M-12_1`, UUID `df8405e2fa0e40a984c435ad4c8d5cf3`) places its origin `(0, 0)` midway between rear SMD pads (`+2.474 mm`) and front PTH shield legs (`-2.474 mm`), which is exactly **`+1.424 mm` inward** from KiCad `USB_C_Receptacle_HRO_TYPE-C-31-M-12`'s origin (`Y_bl = 3.680 + 1.424 = 5.104 mm`).
  - Bo 2 `cpl_jlcpcb.csv` computes soldered-pad-bbox `placement_centre()` (`+1.460 mm`) → **`Mid Y = 5.1400 mm`**, matching EasyEDA's exact `C165948` origin within **`0.036 mm` (`36 µm << 0.25 mm`)**, with `Rotation = 180.0°` matching `matthewlai/JLCKicadTools` (`^USB_C_Receptacle_HRO_TYPE-C-31-M-12*, 180`).
- **Bo 2 `SW4` (`Shouhan MSK12C02`, `C431540`):** Verified exact `Bo2_Local:SW_SPDT_Shouhan_MSK12C02` footprint (`3.00 / 1.50 mm` pin pitch, 4 shield pads, `2× Ø0.85 mm` NPTH pegs at `±1.50 mm`), parametric 3D model `models/SW_SPDT_Shouhan_MSK12C02.step` present and rendered, BOM `C431540` exact match, CPL `Mid Y = 2.5450 mm` matching EasyEDA `C431540` origin (`2.520 mm`) within **`0.025 mm`** (`Rotation = 180.0°`).
- **Bo 2 Non-Passive SMT Rotations (2D EasyEDA Pad-Cloud Overlay Verified after `#27` Re-Audit):**
  - `U8` (`MAX30102EFD+T`, `C6454833`, `OESIP-14_...-TL`): **`90.0°`** (`delta = 0°`, `0.000 mm` pad-cloud RMS & Pin-1 error)
  - `U9` (`TMP117AIDRVR`, `C699536`, `WSON-6_...-TL-EP`): **`0.0°`** (`delta = 0°`, `0.130 mm` RMS, `0.141 mm` Pin-1 error)
  - `J5` (`SM04B-SRSS-TB`, `C160404`): **`180.0°`** (`delta = 0°`, `0.000 mm` RMS, `0.001 mm` Pin-1 error)
  - `D7..D10` (`SS34`, `C8678`, `D_SMA`), `D11` (`SMBJ15A`, `C2912077`, `D_SMB`), `D1..D3, D5..D6` (`LED_0603`/`LED_0805`, `C2286/C2293/C2296/C2297`): **`delta = 0°`** (`D1/D2/D3/D5/D7 = 0.0°`, `D6/D8/D10/D11 = 90.0°`, `D9 = 180.0°`; verified Cathode `K`/`C`/`-` is `-X` left in both KiCad `0°` and EasyEDA `0°`, `0.037–0.441 mm` cathode-exact match)
  - `Q1..Q3` (`AOD4185`, `C400894`, `TO-252-3_...-BR-CW`): **`delta = +180°`** (`Q1/Q2 = 180.0°`, `Q3 = 270.0°`, Drain tab & Gate Pin 1 aligned, `0.513 mm` Pin-1 error)
  - `U7` (`ME6211C18M5G-N`, `C236671`, `SOT-23-5_...-BR`): **`180.0°`** (`0.163 mm` RMS); `U1`/`U5` (`C7519`/`C311983`, `SOT-23-6_...-BL`): **`270.0°`** (`0.012 mm` RMS); `U3` (`C2846043`, `TQFN-16`): **`270.0°`** (`0.036 mm` RMS); `U4`/`U10` (`C34452`/`C783615`, `TSSOP-16`): **`270.0°`** (`0.003 mm` RMS); `U11` (`C970725`, `ESSOP-10`): **`270.0°`** (`0.346 mm` RMS); `U6` (`C6186`, `SOT-223-3_...-BR`): **`180.0°`** (`0.180 mm` RMS); `L1/L2` (`C167223`) & `SW1..SW3` (`C319409`): **`0.0°`** (`0.000–0.025 mm` RMS).
- **V2.1 5-Part 3D Print Cost Table (`pcba_cost_and_bom_audit.md` Section 3.2):** Verified synced to V2.1 measured STL/STEP solid volume **`450.80 cm³`** (`559.0 g` solid / `~375 g` printed @ 3 walls + 20% gyroid): Bambu Lab A1 PLA+/PETG **`$7.50–$9.40`**.

---

## Gate 2 — SPICE Re-Simulation (`ngspice-47`, All 5/5 PASS)

Independently executed all **5** `.cir` decks under `hardware/pcb/spice/` via `/opt/homebrew/bin/ngspice -b` (all **5/5** exited **`rc=0`**) and verified numerical parity with `hardware/pcb/spice/spice_summary.json` (including V2.1 stimulus clarity fix `tran_100kHz_2mVpp_1mVpk_ldo_to_vavdd_mVpp`):

| SPICE Deck | Independently Simulated Metrics (`ngspice-47`) | Acceptance Limit | Result |
| :--- | :--- | :--- | :---: |
| **`power_3s_buck12v_to_5v.cir`** | `v(fb_node) = 0.596004 V`; `9.0 V`: `V_out = 5.0579 V`, ripple **`5.86 mVpp`**, `I_L_pk = 2.770 A`; `12.6 V`: `V_out = 5.0539 V`, ripple **`8.45 mVpp`**, `I_L_pk = 2.881 A`; `15.0 V`: `V_out = 5.0562 V`, ripple **`9.59 mVpp`**, `I_L_pk = 2.926 A` (`1.25× = 3.658 A << 5.5 A` `Isat`); 3S `VBAT_SENSE` (`100k/22k`): `1.623 / 2.002 / 2.272 / 2.633 V`, `f_c = 88.27 Hz` | `5.0 V` reg, `< 30 mVpp`, `Isat >= 1.25× I_pk`, `VBAT_SENSE < 3.3 V` | **PASS** |
| `afe_electrode_emi_ac.cir` | Differential (`10k + 220pF CM + 470pF DM`): `-0.00013 dB @ 45 Hz`, `-0.00062 dB @ 150 Hz`, **`-0.00595 dB @ 500 Hz`**, `f_-3dB = 13.60 kHz`, `-17.41 dB @ 100 kHz`, **`-37.33 dB @ 1 MHz`**, **`-57.33 dB @ 10 MHz`** | `< 0.1 dB` passband loss | **PASS** |
| `afe_rld_stability.cir` | DC loop gain `100.00 dB`, `UGBW = 943.73 kHz`, **`PM = +72.54°`**, `GM > 30.75 dB`, 100 mV step overshoot **`0.37%`**, `t_90 = 4.78 µs` | `PM >= 45°`, stable settling | **PASS** |
| `i2c_400khz_bus.cir` | `2.2 kΩ` Basic (`C4190`): **`t_r = 130.52 ns`** (`70 pF`) / **`186.46 ns`** (`100 pF`), **`V_OL = 0.0733 V`** | `t_r < 300 ns`, `V_OL < 0.4 V` | **PASS** |
| `power_rails_ldo_boost.cir` | Stage-1 `f_c = 2.649 kHz`, **`-31.53 dB @ 100 kHz`**, **`-50.33 dB @ 1 MHz`**, **`-53.98 dB @ 2 MHz`**; transient `50 mVpp → 1.326 mVpp` pre-LDO, `2 mVpp` (`1 mVpk`) → **`0.259 mVpp`** post-LDO | Low-noise biomedical ripple budget | **PASS** |

---

## Gate 3 — KiCad 10.0.5 Schematic ERC (`--severity-all`)

| Schematic | ERC Errors | ERC Warnings | Unconnected Pins | Result |
| :--- | :---: | :---: | :---: | :---: |
| `hardware/pcb/afe_ads1299_iso/afe_ads1299_iso.kicad_sch` (Bo 1 V2.1) | **0** | **0** | **0** | **PASS** |
| `hardware/pcb/fpga_carrier/fpga_carrier.kicad_sch` (Bo 2 V2.1) | **0** | **0** | **0** | **PASS** |

---

## Gate 4 — KiCad 10.0.5 Strict DRC, Isolation, Power Copper Graph, Pin Lock & Drills

### 4.1 Independent KiCad 10.0.5 DRC (`--refill-zones --schematic-parity --severity-all`)

| Board | Layers & Stackup | Size (`mm`) | DRC Violations | Warnings | Unconnected | Parity | Drills (`gerber/`) | Result |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `afe_ads1299_iso.kicad_pcb` (Bo 1 V2.1) | 4L `JLC04161H-7628` (`1.600 mm` stackup & `.gbrjob`) | `53.0 × 79.0` | **0** | **0** | **0** | **0** | Separate `-PTH.drl` & `-NPTH.drl` (`16` files, `0` `MixedPlating`, `H1..H4` strictly NPTH `Ø3.20`) | **PASS** |
| `fpga_carrier.kicad_pcb` (Bo 2 V2.1) | 2L FR-4 (`1.60 mm` `.kicad_pcb` & `.gbrjob`) | `132.0 × 52.0` | **0** | **0** | **0** | **0** | Separate `-PTH.drl` & `-NPTH.drl` (`14` files, `0` `MixedPlating`, `H1..H4` + USB-C/MSK12C02 pegs NPTH) | **PASS** |

### 4.2 Bo 1 V2.1 Galvanic Isolation, Netclass Coverage & Honest Rating Verification
- **100% Netclass Coverage (`.kicad_pro` + `.kicad_dru`):** Independently evaluated all `103` named nets against `afe_ads1299_iso.kicad_pro` `netclass_patterns`: **`79/79` functional nets** (`10` `FPGA_Primary`, `8` `Patient_Power`, `61` `Patient_Iso`) + `24/24` patient-side `unconnected-*` = **`103/103` classified (`0` Default-only)**.
- **Independent Negative DRU Test:** Injected a scratch `/AFE_SCLK` track at `Y = 57.0 mm` inside the barrier and ran `kicad-cli pcb drc`: triggered `Clearance violation (rule 'Galvanic_Isolation_FPGA_to_Patient_4mm' clearance 4.0000 mm; actual 3.8288 mm)`, proving active DRC enforcement.
- **Physical 4-Layer Clearance (`pcbnew`):** **`0` copper items** (tracks/vias/pads/filled zones) inside the `5.0 mm` keepout band (`Y = 54.2..59.2 mm`); exact minimum FPGA-to-Patient clearance is **`5.6000 mm`** (`In1/In2` zones `53.9..59.5`) and **`6.1200 mm`** (`F.Cu`/`B.Cu` pads `U_DCDC.5..U_DCDC.1`), with milled `Edge.Cuts` slot **`45.0 × 2.60 mm`** (`Y = 55.325..58.075`).
- **Honest Barrier Silkscreen & Schematic Banner:** Bottom silkscreen (`B.SilkS`) verified visually on fresh render as `1.5kV DC-DC / 5kV ISO7741 BARRIER` + `>=5mm CLEARANCE | PROTOTYPE ONLY`; schematic banner matches (`1.5 kVDC B0505D-1WR3 / 5 kVrms ISO7741 | PROTOTYPE ONLY`).

### 4.3 Bo 2 V2.1 Strict DRC Rules, Programmatic High-Current Copper Graph, Pin Lock & Parity
- **Strict Rules Verified in `fpga_carrier.kicad_pro`:** `solder_mask_min_width = 0.1`, `solder_mask_clearance = 0.0`, `solder_mask_bridge = error`, `courtyards_overlap = error`, `pth_inside_courtyard = error`, `npth_inside_courtyard = error`, `lib_footprint_mismatch = warning`. Independent negative `solder_mask_bridge` DRC test in scratch (0.05 mm pad-to-pad mask gap) triggered `1` violation (`Front solder mask aperture bridges items with different nets`). Netclasses verified: `Default`, `POWER_3A` (`1.20 mm`, `0.8/0.4` via), `BUCK_SW` (`1.00 mm`, `0.8/0.4` via), `Power_LowCurr` (`0.50 mm`), `18` `netclass_patterns`, **`0` stale `BOOST_SW`**.
- **Independent Copper Connectivity Graph Audit (`pcbnew` — Source-to-Load Bottleneck Check):**

| High-Current Rail | Verified Source → Load Copper Width (`mm`) | Via Architecture on Power Path | Low-Current / Short Pad Exits | Result |
| :--- | :---: | :---: | :--- | :---: |
| `/VBAT_3S` | `J4.2 → Q2.2` **`1.50`**, `J4.2 → R13.2` **`1.50`**, `R13.2 → C10.1` **`1.40`** | `2 × 4` stitched `0.8/0.4 mm` vias (`min_cl = 4`) | `U4.14` (`<100 µA` sense): `0.30 × 1.46 mm` | **PASS** |
| `/VBUS_PD_15V` | `J11.A4/B4/A9/B9 → D7.2` **`1.00–1.40`** trunk | `2 × 4` stitched `0.8/0.4 mm` vias (`min_cl = 4`) | `2×` parallel `0.40 mm` (`1.43 mm` short USB-C fanouts); `U11.8`/`R30`/`R32` (`<5 mA` CH224K sense) | **PASS** |
| `/V_12V_SYS` | `F1.2 → J13.1` **`1.20`**, `F1.2 → U5.3` **`1.00–1.40`** trunk | **`0` vias** (`F.Cu` only) | `U5.3` TSOT-23-6 exit: `0.45 × 1.89 mm` | **PASS** |
| `/BUCK5V_SW` | `U5.2 → L1.1` **`1.00–1.40`** trunk | **`0` vias** (strictly `F.Cu`!) | `U5.2` TSOT-23-6 exit: `0.45 × 1.89 mm` | **PASS** |
| `/V_EXT_IN` | `D7.1 → Q1.3` **`1.00`**, `D8.1 → Q1.3` **`1.00`**, `D7.1 → D8.1` **`1.40`** | `0` vias (`D7→Q1`) / `4×` stitched vias (`D8→Q1`) | `U4.15` (`<5 mA` sense): `0.30 mm` | **PASS** |
| `+5V` | `L1.2 → J8.1` **`1.40`**, `L1.2 → U6.3` **`1.20`**, `L1.2 → J2.3` **`1.00`** | **`0` vias** on 3 A trunk; `2×` vias on `<120 mA` `J2.3` | **`0` segments `< 1.00 mm`** | **PASS** |
| `/V_DC_IN`, `/CHG_SW`, `/V_BUS_PRE`, `Net-(Q3-D)` | **`1.20–1.50 mm`** across all trunks | `0` vias (`F.Cu`) or `2 × 4` stitched vias (`/V_BUS_PRE`) | None | **PASS** |

- **`PMOD1/J24` Lock (`fpga/constraints/tang_mega_138k_pro.cst`):** Programmatically verified Bo 2 `J1` (`PinHeader_2x06_P2.54mm_Vertical`, unshrouded per `mechanical_contract.json` `v2.1.0`): `C24, E25, L17, H14, B24, D25, L18` ONLY — **`0` forbidden pins** (`PMOD0`/DDR3/HDMI/BL616C).
- **`12/12` `J_HOST ↔ J2` Inter-Board Parity:** Verified exact 1:1 pin-by-pin match across pins `1..12`.
- **`U9` (`TMP117`) Thermal Relief:** Verified at exact `(105.000, 41.500 mm)` surrounded by `8` `Edge.Cuts` U-slot segments (`1.0 mm`) + `B.Cu` keepout (`[100.8..109.2, 37.3..45.1]`, **`0` `B.Cu` copper under `U9`**).

---

## Gate 5 — 3D Enclosure Print-Readiness, V2.1 Mechanical Fixes, 9/9 Port Alignment & Non-Partial OCCT Interference

### 5.1 All 5 Printable Parts (`.step` & `.stl`, Bambu A1 `<= 250×250 mm`, GemCAD FDM DFM `0.4 mm`, `resume=False`)

| Part (`hardware/enclosure/`) | Exact OCCT BBox (`mm`) | Vol (`cm³`) | Solids / Shells / Open / BHE | STL Watertight / Comps / BBox Err | GemCAD FDM DFM (`0.4 mm`) | Result |
| :--- | :---: | ---: | :---: | :---: | :---: | :---: |
| `front_bezel` | `234.00 × 139.69 × 23.01` | `70.851` | `1/1` / **`1`** / `0` / `0` | `True` / **`1`** / `0.0000 mm` | **`PASS`** (`0` findings) | **PASS** |
| `main_body` | `234.00 × 160.00 × 65.00` | `241.292` | `1/1` / **`1`** / `0` / `0` | `True` / **`1`** / `0.0000 mm` | **`PASS`** (`0` findings) | **PASS** |
| `bottom_cover_and_battery_bay` | `234.00 × 221.90 × 8.40` | `112.676` | `1/1` / **`1`** / `0` / `0` | `True` / **`1`** / `0.0000 mm` | **`PASS`** (`0` findings) | **PASS** |
| `button_caps` | `10.80 × 36.80 × 28.75` | `3.461` | `1/1` / **`1`** / `0` / `0` | `True` / **`1`** / `0.0034 mm` | **`PASS`** (`0` findings) | **PASS** |
| `emg_4ch_forearm_mount` | `91.24 × 37.73 × 64.00` | `22.517` | `1/1` / **`1`** / `0` / `0` | `True` / **`1`** / `0.0000 mm` | **`PASS`** (`0` findings) | **PASS** |
| **Total 5-Part Printable Set** | **All `<= 250 × 250 mm`** | **`450.797`** | **`5/5`** (`shell=1, open=0`) | **`5/5` watertight, `1` comp** | **`5/5 PASS`** | **PASS** |

- **EMG 4-CH Forearm Cuff Metrology:** Direct OCCT cylinder extraction verified `8/8` snap bores `Ø10.5000 mm` and all **4/4 bipolar channel pairs exact `20.0000 mm`** center-to-center (`0.0000 mm` error).

### 5.2 Direct OCCT Metrology of All 4 V2.1 Mechanical Fixes
1. **`front_bezel` 4× Display Clamp Bosses:** Verified all 4 bosses at `OD 8.4000 mm` (`(96,120.45)`, `(160,120.45)`, `(32,11.55)`, `(160,11.55)` print XY) with open `Ø4.0000 × 6.2000 mm` pilot bores (`open_probe_interference = 0.0000 mm³` on all 4; `shell_count = 1`, `0` sealed cavities).
2. **`bottom_cover_and_battery_bay` Battery Lid Retention:** Verified 2× integral rear slide-in tongues (`76.44 mm³` each at `X=[22..36],[60..74], Y=[57.5..61.4], Z=[1.55..2.95]`) engaging stepped catching shelves (`85.05 mm³` each) + 2× front flush M3 CSK mounts & open `Ø4.00 mm` M3 heat-set insert bosses at `(35.0, 7.35)` & `(66.0, 7.35)` (`bore_open_iv = 0.0000 mm³`, **`0.2000 mm`** clearance to `main_body` clearance bays). Verified `0.2000 mm` lid-to-cover clearance, `0.2000 mm` lid-to-3S-LiPo clearance, **`0.0000 mm³`** LiPo/XT30 interference (`7.00–7.48 mm` XT30 clearance).
3. **`front_bezel` Ergonomic Open-Front Fingertip Sensor Terrace:** Verified flat terrace floor `Z = [11.8000, 13.3500 mm]`. Exact rim-to-sensor depth: **`U8 MAX30102` (`Z = 11.375`) = `1.9750 mm` (`<= 2.0 mm`)** and **`U9 TMP117` (`Z = 11.415`) = `1.9350 mm` (`<= 2.0 mm`)**. Open-front fingertip approach corridor obstruction = **`0.0000 mm³`** on both sensors; minimum clearance across ALL `227` unfiltered fresh Bo 2 solids = **`0.4050 mm`**; to `BTN1..3` caps = **`0.2500 mm`**; to `main_body` front chin saddle = **`0.3000 mm`**.
4. **`main_body` Clearances & 9/9 External Port Alignment Against Fresh Bo 1, Bo 2 & Real Sipeed STEPs:**
   - Bo 1 rear-right corner clearance = **`0.5000 mm`** (`>= 0.50 mm`); 3S LiPo clearance under `front_bezel` = **`1.7893 mm`** (`>= 0.80 mm`); Left `-X` USB-C `45°` chamfered outer access pocket verified (`4` chamfer faces).

| Wall / Port | `main_body.step` Cutout `(U, V)` mm | Fresh STEP Connector `(U, V)` mm | 2D Error (`mm`) | Result |
| :--- | :---: | :---: | ---: | :---: |
| Right `+X` — Bo 1 `J_ECG` (`SJ1-3523N`) | `(112.5000, 13.0950)` (`Ø8.40`) | `(112.5000, 13.0950)` (`R=3.000`) | **`0.0000`** | **PASS** |
| Right `+X` — Bo 1 `J_EEG` (`SJ1-3523N`) | `(127.0000, 13.0950)` (`Ø8.40`) | `(127.0000, 13.0950)` (`R=3.000`) | **`0.0000`** | **PASS** |
| Right `+X` — Bo 1 `J_EMG` (`DC3-10P`) | `(144.5000, 15.2650)` (`21.60×10.20`) | `(144.5000, 15.1450–15.2650)` | **`0.0000–0.1200`** | **PASS** |
| Front `-Y` — Bo 2 `J_DC12V_IN` (`DC005`) | `(114.0000, 16.9950)` (`Ø10.20/12.20`) | `(114.0000, 16.9950)` (`R=4.200`) | **`0.0000`** | **PASS** |
| Front `-Y` — Bo 2 `J_USBC_PD` (`C165948`) | `(132.0000, 11.7900)` (`12.00×6.60`) | `(132.0000, 11.7750–11.7900)` | **`0.0000–0.0150`** | **PASS** |
| Front `-Y` — Bo 2 `SW_PWR` (`MSK12C02`) | `(150.0000, 11.2950)` (`10.20×4.80`) | `(150.0000, 11.2950)` (body; slider `±0.80`) | **`0.0000`** | **PASS** |
| Front `-Y` — Bo 2 `J_USBC_UART` (`C165948`) | `(168.0000, 11.7900)` (`12.00×6.60`) | `(168.0000, 11.7750–11.7900)` | **`0.0000–0.0150`** | **PASS** |
| Left `-X` — Real Sipeed Dock `USB-C #1` | `(99.1580, 11.7250)` (`13.60×8.40` + chamfer) | `(99.1577, 11.7250)` (`8.94×4.35`) | **`0.0003`** | **PASS** |
| Left `-X` — Real Sipeed Dock `USB-C #2` | `(114.5110, 11.7250)` (`13.60×8.40` + chamfer) | `(114.5109, 11.7250)` (`8.94×4.35`) | **`0.0001`** | **PASS** |

### 5.3 Assembly Freshness & Full Non-Partial OCCT Volumetric Interference Audit (`step_checker`, `resume=False`)
- **Timestamp Freshness Confirmed (`0` stale solids):** `healthcare_monitor_assembly.step` and `healthcare_monitor_full_system.step` are strictly NEWER on disk than both `afe_ads1299_iso.step` and `fpga_carrier.step`.

| Assembly `.step` File | Valid Solids / Shells (`open`) | `partial_audit` | `interference_free` | Colliding Pairs / Max Vol | Audit Time | Result |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `healthcare_monitor_assembly.step` | **`134 / 134`** / `134` (`0`) | **`False`** | **`True`** | **`0` / `0.0 mm³`** | `274.96 s` | **PASS** |
| `healthcare_monitor_full_system.step` | **`181 / 181`** / `181` (`0`) | **`False`** | **`True`** | **`0` / `0.0 mm³`** | `324.17 s` | **PASS** |

---

## Gate 6 — Fresh Independent Visual Inspection (`read_file`)

All 7 fresh independent renders were generated directly from the final V2.1 `.kicad_pcb` and `.step` files and inspected at high resolution via `read_file`:
1. **Bo 1 V2.1 Top & Bottom (`kicad-cli pcb render`):** Confirmed clean unclipped top silkscreens (`J_CLK_EXT`, `J_CH78_TEST`, `U_POS_LDO`, `U_NEG_LDO`, `U_INV`, `U_DIG_LDO`, `U_DCDC`, `U_ISO1/2`, `J_HOST`), crisp 4-layer isolation slot, honest bottom `1.5kV DC-DC / 5kV ISO7741 BARRIER` silkscreen, and bare NPTH `AFE_H1..H4` mounting holes.
2. **Bo 2 V2.1 Top & Bottom (`kicad-cli pcb render`):** Confirmed clean unclipped `DC15V`/`PD15V`/`PWR`/`UART`/`3S XT30`/`12V_FPGA`/`5V_DISP`/`J_AFE`/`SpO2`/`TMP117` silkscreens, real white/black `MSK12C02` `SW4` 3D body on front edge, thick `F.Cu`/`B.Cu` power copper trunks with `4×` via arrays, crisp `TMP117` U-slot & `B.Cu` keepout, clear `FPC HDMI KEEPOUT H<=6mm`, and `v2.1` back silkscreen.
3. **V2.1 4-Fix Mechanical Closeups, 4-Wall Port Elevations, Interior Plan & Full System:** Visually confirmed all 4 open `OD 8.4 / Ø4.0×6.2 mm` bezel bores, ergonomic open-front `MAX30102`/`TMP117` fingertip terrace, print-pose & installed bottom battery lid (2× rear tongues + 2× front flush M3 CSK screws/heat-set insert bosses), concentric 9/9 external port alignment incl. `MSK12C02` & `45°` chamfered Left USB-C pocket, interior layout (real Sipeed Dock + 3S LiPo + fresh Bo 1/Bo 2 + 6 harnesses), and complete full system with Red ECG / Blue EEG / Green 4-CH EMG forearm cuff.

---

## Gate 7 — Hygiene, Zero-Conflict & V2.1 Deliverable Completeness

- **Git Scope Hygiene (`git status --porcelain=v1`, `git diff --stat`):** `0` tracked modified files; `0` changes outside `hardware/`.
- **Absolute User-Home Path Leak Scan across all files in `hardware/`:** **`0` matches**.
- **Junk / Cache / Temp / Lock Files under `hardware/`:** **`0`** (`.bak`, `.tmp`, `__pycache__`, `.pyc`, `.DS_Store`, `.lck`, `fp-info-cache`).
- **Complete V2.1 Manufacturing & 3D Printing Deliverables Verified:**
  - `hardware/pcb/afe_ads1299_iso/` (Bo 1 V2.1): `.kicad_pro/.kicad_sch/.kicad_pcb/.kicad_dru`, `afe_ads1299_iso.step`, `bom_jlcpcb.csv`, `cpl_jlcpcb.csv`, `gerber/` (16 files incl. separate `-PTH.drl` & `-NPTH.drl`).
  - `hardware/pcb/fpga_carrier/` (Bo 2 V2.1): `.kicad_pro/.kicad_sch/.kicad_pcb`, `Bo2_V2.kicad_sym`, `Bo2_Local.pretty/`, `models/AMASS_XT30PW-M.step`, `models/SW_SPDT_Shouhan_MSK12C02.step`, `fpga_carrier.step`, `bom_jlcpcb.csv`, `cpl_jlcpcb.csv`, `pin_mapping.md`, `gerber/` (14 files incl. separate `-PTH.drl` & `-NPTH.drl`).
  - `hardware/pcb/bom_master/`: `lcsc_parts_catalog.json` (`v2.1.0`), `ads1299_pinout_verified.json`, `pcba_cost_and_bom_audit.md`.
  - `hardware/pcb/spice/`: all 5 `.cir` decks + `spice_summary.json`.
  - `hardware/enclosure/`: `mechanical_contract.json` (`2.1.0`), `enclosure_common.py`, `build_enclosure_parts.py`, `build_assembly.py`, `refs/tang_mega_138k_pro_dock_real.step`, all 5 printable `.step` + `.stl` pairs, `healthcare_monitor_assembly.step`, and `healthcare_monitor_full_system.step`.
