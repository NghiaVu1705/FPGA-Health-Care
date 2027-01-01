# PCBA Cost, LCSC Sourcing & BOM/CPL Audit Report (V2.1 — Manufacturing Release)

**Project:** HealthCare_System (Multi-Modal Biomedical Monitor — Bo 1 V2.1 Isolated ADS1299-8 AFE + Bo 2 V2.1 Tang Mega 138K Pro Carrier w/ 3S LiPo 12 V Power + 5-Part V2.1 3D Enclosure)  
**Audit Date:** 2026-12-29  
**Author:** `fix-bo2-pcb` (synced with `fix-bo1-pcb` V2.1 updates)  
**Reference Catalog:** `hardware/pcb/bom_master/lcsc_parts_catalog.json` (`v2.1.0`) & `hardware/pcb/bom_master/ads1299_pinout_verified.json`  
**SPICE Verification:** `hardware/pcb/spice/spice_summary.json` (`ngspice-47`, all **5 / 5** decks PASS)

> **Pricing Disclaimer:** Unit component prices, JLCPCB PCB/PCBA fees, and 3D-printing quotes are realistic **qty-5 prototype benchmark estimates in USD** (verify live LCSC stock, reel fees, tariffs, and shipping at checkout before ordering).

---

## 1. Automated BOM ↔ CPL Cross-Audit Summary

| Metric | Bo 1 V2.1 (`afe_ads1299_iso`) | Bo 2 V2.1 (`fpga_carrier`, 3S 12V) | Status |
| :--- | :---: | :---: | :---: |
| PCB Stackup & Size | 4-Layer `JLC04161H-7628`, 1.60 mm, `53.0 × 79.0 mm` | 2-Layer FR-4, 1.60 mm, `132.0 × 52.0 mm` | PASS |
| KiCad 10.0.5 ERC / Strict DRC | `0/0/0` ERC, `0/0/0` DRC (4 mm DRU active on 103/103 nets) | `0/0/0` ERC, `0/0/0` DRC (`solder_mask_min_width=0.10 mm`) | **PASS** |
| Gerber Drills (PTH / NPTH Split) | Separate `-PTH.drl` & `-NPTH.drl` (`0` MixedPlating) | Separate `-PTH.drl` & `-NPTH.drl` (`0` MixedPlating) | **PASS** |
| BOM Line Items | 26 | 55 | PASS |
| Total Placed Parts (SMD + THT) | 109 | 127 | PASS |
| SMD Parts (`cpl_jlcpcb.csv`) | 103 | 117 | PASS |
| CPL Rows (`bom` ↔ `cpl` 1:1) | **103 / 103** (JLCPCB rotations applied) | **117 / 117** (pad-bbox centroids + JLCPCB rotations) | **PASS** |
| Missing from CPL / Extra in CPL | 0 / 0 | 0 / 0 | **PASS** |
| THT Parts Incorrectly in CPL | 0 | 0 | **PASS** |
| Unknown / Invalid LCSC C-Codes | **0** | **0** | **PASS** |
| JLCPCB **Basic** SMD Parts | **65 / 103 (63.1%)** | **89 / 117 (76.1%)** | PASS |
| Unique Basic LCSC Codes | 10 | 19 | — |
| Unique Extended SMD LCSC Codes | 10 | 22 | — |
| Extended SMD Feeder Fees (`$3.00` / unique) | `$30.00` | `$66.00` | — |
| Extended THT / Manual THT Parts | 2 Ext-THT (2 uniq) + 4 Manual (incl. 2× `SJ1-3523N`) | 4 Ext-THT (3 uniq) + 6 Manual | — |
| Est. Unit Component Cost (1 board) | **`$54.46`** | **`$13.79`** | — |

### 1.1 Key V2 LCSC Verification & Critical C-Code Corrections
Every active/passive LCSC C-code on Bo 2 V2 was verified directly against LCSC/JLCPCB catalogs (catching 3 critical errors from the initial draft brief before PCB release):
- **`TPS54302DDCR`** (synchronous `12 V → 5.056 V / 3 A` buck, 400 kHz, TSOT-23-6): **`C311983`** *(corrected from `C154996`, which is a `SOD4002-SH` diode!)*. Uses **100% Basic** feedback divider `110 kΩ` (`100k C25803 + 10k C25804`) / `14.7 kΩ` (`10k C25804 + 4.7k C23162`) → `5.056 V` nominal (`ngspice-47`: `5.054–5.058 V`, ripple `5.86–9.59 mVpp << 30 mVpp`).
- **`XT30PW-M30.G.Y`** (Amass right-angle PCB male plug for 3S LiPo): **`C431092`** *(corrected from `C2913283` / `C429963`!)*.
- **`AOD4185`** (AOS `-40 V / -40 A / 15 mΩ` TO-252 P-MOSFET): **`C400894`** *(corrected from `C20917`, which is `AO3400A` N-ch!)*. Reused **3×** (`Q_CHG`, `Q_OR_BAT`, `Q_PWR`) for **1 Extended feeder fee**.
- **`CH224K`** (`C970725`, ESSOP-10-150mil-1mm): USB-C PD 3.0 sink requesting **`15 V`** via single `56 kΩ` `CFG1` resistor (`C23206`).
- **`DC005`** (`C431533`, DC5521 right-angle barrel jack): external `15 V` wall input (alt: Same Sky `PJ-002A` `C3096082`). Note: Tang Mega 138K Pro Dock `SY8105I` accepts `4.5–18 V` abs max; OR-ing through `SS34` (`C8678` Basic, qty 4) keeps `V_12V_SYS` at `~14.1 V` on wall power (`~3.9 V` safety margin below `18 V`).
- **`CN3703`** (`C34452`, TSSOP-16, fixed `12.60 V ±1%` 3S Li-ion buck charger, `300 kHz`): `R_CS = 0.13 Ω` 2512 1W (`C620836`) → `I_chg = 200 mV / 0.13 Ω = 1.54 A` (`P_diss = 0.31 W << 1.0 W`). Compensation: `COM1 = 470 pF` (`C27694`), `COM2 = 220 nF` (`C344195`) + `120 Ω` (`C22787`), `COM3 = 100 nF` (`C14663` Basic).
- **Shared `10 µH` Molded Inductor (`FXL0630-100-M`, `C167223`):** `Isat = 5.5 A`, `Irms = 4.5 A`, `DCR = 49 mΩ typ`. Qty **2×** (buck + charger = **1 Extended feeder fee**).
- **System Protection & Power Headers:** `SMD1812P300TF/16` (`C702820`, 3 A / 16 V PPTC), `SMBJ15A` (`C2912077`, SMB 600 W TVS), `2× S2B-XH-A` (`C157931`, `J_12V_FPGA` + `J_5V_DISP`), `2× TYPE-C-31-M-12` (`C165948`, `J_USBC_UART` + `J_USBC_PD`), **`AMS1117-3.3` Basic (`C6186`)** (`+3V3`).
- **3S `VBAT_SENSE` Divider:** `100 kΩ` Basic (`C25803`) / `22 kΩ` Basic (`C31850`) + `100 nF` (`C14663` Basic) → `9.0–14.6 V → 1.623–2.633 V` (`< 3.3 V`), `fc = 88.27 Hz`.
- **V2.1 Physical Footprint, Safety & CPL Fixes (Bo 1 + Bo 2):**
  - **Bo 1 `J_ECG`/`J_EEG` (`SJ1-3523N`, `C20182914`):** Replaced incompatible `C2884926` (`PJ-320A`) with Same Sky / CUI Devices `SJ1-3523N` (`C20182914`; alt DigiKey `CP1-3523N-ND` / Mouser `490-SJ1-3523N`) matching `Bo1_Local:Jack_3.5mm_CUI_SJ1-3523N_Edge` 100% physically.
  - **Bo 1 `U_DCDC` (`B0505D-1WR3`, `C5369444`):** Kept DIP-8 1.5 kVDC isolated DC-DC for bench prototype; silkscreen & schematic banner updated honestly to `1.5kV DC-DC / 5kV ISO7741 BARRIER | >=5mm CLEARANCE | PROTOTYPE ONLY`.
  - **Bo 2 `SW4` (`MSK12C02`, `C431540`):** Replaced mismatched `SW_SPDT_PCM12` footprint with official `Bo2_Local:SW_SPDT_Shouhan_MSK12C02` + parametric STEP (`Y_step=-52.880 mm` cutout match).
  - **Bo 2 High-Current Copper Upgrade & CPL Fixes:** All 2.5–3.0 A trunks upgraded to `1.00–1.50 mm` (`0` vias on `/BUCK5V_SW` & `/V_12V_SYS`, `4×` stitched `0.8/0.4 mm` vias on layer hops). Both Bo 1 (`103/103`) and Bo 2 (`117/117`) CPLs apply verified JLCPCB SMT rotation offsets and soldered-pad-bbox centroids (`J3`/`J11` shifted `+1.460 mm` to `Y_cpl=5.140 mm`; `Q1..Q3` body-centered `-0.840 mm`; `SW4` `+0.575 mm`).
- **Preserved Verified Subsystems:** Locked 12-pin `J_AFE ↔ J_HOST` parity (`pin 3 = VBUS_5V_FOR_ISO`); Bo 2 V2.1 keeps strict `PMOD1/J24` lock, `CH343P` (`C2846043`, TQFN-16-EP), `USBLC6-2SC6` (`C7519`), `MAX30102EFD+T` (`C6454833`, 1.8 V core via `ME6211C18M5G-N` `C236671`), `TMP117AIDRVR` (`C699536`, `0x49`, 1.0 mm U-slot), `TCA9534PWR` (`C783615`, `0x20`), `2.2 kΩ` Basic I²C pull-ups (`C4190`), `MSK12C02` (`C431540`), `3× 1TS009A-1800-5000-CT` (`C319409`), `SM04B-SRSS-TB` (`C160404`).

---

## 2. Basic vs. Extended Optimization Notes

- **Part Reuse Capturing Multi-Feeder Savings:** `4× SS34` (`C8678` Basic), `3× AOD4185` (`C400894`), `2× FXL0630-100-M` (`C167223`), `2× S2B-XH-A` (`C157931`), `2× TYPE-C-31-M-12` (`C165948`), `2× ISO7741DWR` (`C571196`), plus ALL-BASIC `5.056 V` (`TPS54302`) and `-2.491 V` (`TPS7A3001`) feedback dividers and `100k/22k` `VBAT_SENSE` divider.
- **High Basic Share:** `63.1%` Basic SMD on Bo 1 (`65/103`) and **`76.1%` Basic SMD on Bo 2 V2 (`89/117`)**.
- **Optional Future Cost Trim:** Keeping `C27675` (220 pF) & `C27694` (470 pF) on Bo 1 preserves `+25.8 dB` of 1 MHz RF rejection over Basic `47 pF`. On Bo 2 V2, `470 pF` (`C27694`) is reused on `CN3703` `COM1`.

---

## 3. Realistic Prototype Cost Estimate (Qty 5 PCBs + PCBA + 1 V2 Enclosure Set)

### 3.1 JLCPCB PCB Fabrication + SMT PCBA (5 pcs Each Board, Single-Sided Top SMD)

| Line Item | Bo 1 (`afe_ads1299_iso`, 4L) | Bo 2 V2 (`fpga_carrier`, 2L) | Notes |
| :--- | :---: | :---: | :--- |
| Bare PCBs (5 pcs, 1.6 mm ENIG/HASL) | `$16.00` | `$6.00` | 4L `JLC04161H-7628` (`53×79`) vs 2L (`132×52`) |
| PCBA Setup + Stencil | `$10.00` | `$8.00` | Single-sided Top SMD |
| Extended SMD Feeder Fees (`$3.00` × uniq) | `$30.00` (10) | `$66.00` (22) | Basic Parts = `$0.00` |
| SMT Placement | `$2.00` | `$2.20` | 515 joints (Bo 1) / 585 joints (Bo 2 V2) |
| SMD + Ext-THT/Manual Components (5 boards) | `$272.30` (`$54.46 × 5`) | `$68.95` (`$13.79 × 5`) | `5× ADS1299IPAGR` = `$192.50`; `10× SJ1-3523N` = `$11.50` |
| **Subtotal per Board Run (5 pcs)** | **`$330.30`** (`$66.06/ea`) | **`$151.15`** (`$30.23/ea`) | Excl. shipping & manual THT labor |
| **Est. Combined Express Shipping (DHL/FedEx)** | — | — | `~$28.00` combined parcel from JLCPCB |
| **Total 5× Bo 1 + 5× Bo 2 V2.1 (Delivered Est.)** | **`$330.30`** | **`$151.15`** | **`$509.45` total (`$101.89 / pair`, incl. `$28` ship)** |

*Tip: Populating **2 of 5** Bo 1 boards with `ADS1299IPAGR` (`C476817`) drops immediate prototype cash outlay by **`~$115.50`** (to **`~$393.95`** total) while keeping 3 bare spare PCBs.*

### 3.2 V2.1 3D Enclosure & EMG Forearm Mount Cost (Measured Directly from V2.1 `.stl`/`.step` Meshes)

| Part (`hardware/enclosure/*.stl`) | Exact Solid Vol (`cm³`) | 100% Solid PLA Mass (`g`) | Est. Printed Mass (`g`, 3 walls + 20% gyroid) |
| :--- | :---: | :---: | :---: |
| `main_body.stl` (`234×160×65 mm`, 3S bay) | 241.29 | 299.2 | ~199 |
| `bottom_cover_and_battery_bay.stl` | 112.68 | 139.7 | ~93 |
| `front_bezel.stl` | 70.85 | 87.9 | ~59 |
| `emg_4ch_forearm_mount.stl` | 22.52 | 27.9 | ~20 |
| `button_caps.stl` | 3.46 | 4.3 | ~4 |
| **Total (All 5 V2.1 Parts)** | **450.80 cm³** | **559.0 g** | **~375 g** |

| Manufacturing Option (1 Complete 5-Part V2.1 Set) | Est. Material / Print Cost | Notes |
| :--- | :---: | :--- |
| **Bambu Lab A1 (In-House FDM, PLA+/PETG)** | **`$7.50 – $9.40`** | ~375 g @ `$20–$25/kg` spool (+ M3 brass heat-set inserts `~$1.50`) |
| **JLCPCB SLA (9600 / UTR-8221 Resin, 450.8 cm³)** | **`$45.10 – $67.60`** | ~`$0.10–$0.15/cm³` solid volume + finishing (excl. shipping) |
| **JLCPCB MJF (PA12 Nylon, 450.8 cm³)** | **`$90.20 – $126.20`** | Production-grade housing & forearm cuff (excl. shipping) |

### 3.3 Off-the-Shelf Hardware & COTS Total (1 Complete V2 Unit)
- **Sipeed Tang Mega 138K Pro Dock + SOM:** `~$75–$90`
- **7" HDMI IPS Display (1024×600):** `~$28–$40`
- **3S LiPo Pack (`11.1 V`, 2000–2500 mAh, integrated BMS + XT30) + 15 V USB-C PD PSU / DC5521 adapter + harnesses + M3 hardware:** `~$28–$42`
- **1× Assembled Bo 1 + Bo 2 V2 (amortized qty 5) + Bambu A1 Enclosure:** `~$100 + $10 = $110`
- **Total Est. Per-Unit Hardware BOM (at qty 5):** **`~$241 – $282`** (excl. electrodes/leads).

---

## 4. SPICE Verification Summary (`ngspice-47`, All 5/5 PASS)

| Deck (`hardware/pcb/spice/`) | Key Verified Metrics | Status |
| :--- | :--- | :---: |
| `afe_electrode_emi_ac.cir` | Passband loss `<= 0.006 dB` (`0.05–500 Hz`), `1 MHz` EMI `-37.3 dB`, `10 MHz` `-57.3 dB` | **PASS** |
| `afe_rld_stability.cir` | DC loop gain `100 dB`, phase margin **`+72.54°`** (`>> 45°`), overshoot `0.37%` | **PASS** |
| `i2c_400khz_bus.cir` | `2.2 kΩ` Basic (`C4190`): `tr = 130.5 ns @ 70 pF`, `186.5 ns @ 100 pF` (`<< 300 ns`) | **PASS** |
| `power_rails_ldo_boost.cir` | Isolated RC filters `-31.5 dB @ 100 kHz`, `-50.3 dB @ 1 MHz` (`2 mVpp` / `1 mVpk` `SIN(0 1m 100k)` LDO ripple → `0.259 mVpp` on AVDD), all LDOs thermally PASS | **PASS** |
| **`power_3s_buck12v_to_5v.cir` (V2)** | `TPS54302` (`9–15 V → 5.056 V / 2.5 A`): `V_fb=0.5960 V`, ripple **`5.86–9.59 mVpp`** (`<< 30 mVpp`), `I_pk<=2.93 A` (`1.25×=3.66 A << 5.5 A` `Isat`); `VBAT_SENSE 100k/22k`: `1.623–2.633 V < 3.3 V`, `fc=88.27 Hz` | **PASS** |

---

## 5. Deliverable Files (`bom_master/` & `spice/`)
- `hardware/pcb/bom_master/lcsc_parts_catalog.json` (`v2.1.0`)
- `hardware/pcb/bom_master/ads1299_pinout_verified.json` (unchanged, Bo 1 64-pin locked)
- `hardware/pcb/bom_master/pcba_cost_and_bom_audit.md` (V2.1 updated)
- `hardware/pcb/spice/afe_electrode_emi_ac.cir` (unchanged)
- `hardware/pcb/spice/afe_rld_stability.cir` (unchanged)
- `hardware/pcb/spice/i2c_400khz_bus.cir` (unchanged)
- `hardware/pcb/spice/power_rails_ldo_boost.cir` (unchanged)
- `hardware/pcb/spice/power_3s_buck12v_to_5v.cir` (V2)
- `hardware/pcb/spice/spice_summary.json` (V2.1 updated — `2 mVpp`/`1 mVpk` stimulus wording clarified, all 5/5 PASS)
