# Bo 2 V2.1 (`fpga_carrier`) Complete Pin Mapping & Interface Specification

- **Board:** `fpga_carrier` V2.1 (2-Layer JLCPCB 1.60 mm FR-4, `F.Cu` Signal/Power + `B.Cu` Solid GND Plane; `POWER_3A` `1.00–1.50 mm` trunks & `BUCK_SW` `1.40 mm` 0-via switching node)
- **Dimensions:** `132.0 × 52.0 × 1.60 mm` (KiCad top-left `(0.0, 0.0)` to bottom-right `(132.0, 52.0)`, `1.5 mm` rounded corners)
- **Mechanical Contract:** `hardware/enclosure/mechanical_contract.json` v2.1.0 (`<= 0.05 mm` port alignment measured directly from exported `fpga_carrier.step`)
- **FPGA Constraint Reference:** `fpga/constraints/tang_mega_138k_pro.cst` (`GW5AST-LV138FPG676AC1/I0`, Sipeed Tang Mega 138K Pro Dock)
- **LCSC Catalog Reference:** `hardware/pcb/bom_master/lcsc_parts_catalog.json` v2.1.0
- **Manufacturing Pack:** Strict KiCad 10.0.5 ERC (`0/0/0`) & DRC (`0/0/0`, `solder_mask_min_width=0.10 mm`), separate `fpga_carrier-PTH.drl` / `fpga_carrier-NPTH.drl` drill files, JLCPCB CPL with soldered-pad-bbox centroids (`J3`/`J11`, `Q1..Q3`, `SW4`) and verified SMT rotation offsets.

---

## 1. Tang Mega 138K Pro Dock `PMOD1 / J24` Interface (`J1`)

> **STRICT PIN LOCK:** Bo 2 V2 connects **ONLY** to `PMOD1 / J24` (`LVCMOS33 3.3 V`).
> **STRICTLY FORBIDDEN (0 connections):** `PMOD0`, DDR3 Banks 6–7 (`SSTL15 1.5 V`), 720p60 HDMI/DVI (`tmds_clk_p/n_0`, `tmds_d_p/n_0[0..2]`), and onboard BL616C USB-UART (`P15 / N16`).

| `J1` Pin | Pro Dock `J24` Net | FPGA Ball | I/O Standard | Direction | Bo 2 Internal Net & Destination |
|---:|---|---|---|---|---|
| **1** | `3V3` | Power | 3.3 V | Power | `3V3_DOCK_J24` → `JP_3V3_SRC` (`J7`) Pin 3 (isolated from onboard `AMS1117-3.3` by default) |
| **2** | `3V3` | Power | 3.3 V | Power | `3V3_DOCK_J24` → `JP_3V3_SRC` (`J7`) Pin 3 |
| **3** | `GND` | Ground | 0 V | Common | `GND` (`GND_FPGA`) — Solid `B.Cu` ground plane |
| **4** | `GND` | Ground | 0 V | Common | `GND` (`GND_FPGA`) — Solid `B.Cu` ground plane |
| **5** | `uart_rx_emg` | **`H14`** | `LVCMOS33` (PU) | Input to FPGA | `FPGA_H14_UART_RX` → `JP_UART_SEL` (`J6`) Pin 3 (`CH343_TXD` or direct `AFE_MISO`) |
| **6** | Spare / Unused | — | — | NC | Explicitly No-Connect (unassigned on Dock PMOD1) |
| **7** | `spi_mosi` | **`L17`** | `LVCMOS33` (PD) | Out / Bi | `AFE_MOSI` → `J_AFE` (`J2`) Pin 7 (Bo 1 `ADS1299` `DIN`) |
| **8** | `i2c_scl` | **`L18`** | `LVCMOS33` (OD) | Master Out | `I2C_SCL` → 3.3 V I²C Bus (`2.2 kΩ` Basic `C4190` pull-up `R1` to `+3V3`) |
| **9** | `spi_sck` | **`E25`** | `LVCMOS33` (PD) | Master Out | `AFE_SCLK` → `J_AFE` (`J2`) Pin 5 (Bo 1 `ADS1299` `SCLK`) |
| **10** | `i2c_sda` | **`D25`** | `LVCMOS33` (OD) | Bi-dir | `I2C_SDA` → 3.3 V I²C Bus (`2.2 kΩ` Basic `C4190` pull-up `R2` to `+3V3`) |
| **11** | `spi_cs_n` | **`C24`** | `LVCMOS33` (PU) | Master Out | `AFE_CS_N` → `J_AFE` (`J2`) Pin 6 (Bo 1 `ADS1299` `CS_N`) |
| **12** | `uart_tx_debug` | **`B24`** | `LVCMOS33` | Output from FPGA | `FPGA_B24_UART_TX` → `JP_UART_SEL` (`J6`) Pin 4 (`CH343_RXD` or direct `AFE_DRDY_N`) |

---

## 2. Inter-Board Keyed Shrouded Header `J_AFE` (`J2` ↔ Frozen Bo 1 `J_HOST`)

2×6 2.54 mm keyed shrouded IDC header (`DC3-12P`), locked 12/12 1:1 with frozen Bo 1 `afe_ads1299_iso` `J_HOST`:

| `J2` Pin | Signal Name | Domain | Direction | Bo 2 Source / Destination |
|---:|---|---|---|---|
| **1** | `3V3_FPGA` (`+3V3`) | FPGA Primary | Power Out | Bo 2 `+3V3` rail (feeds Bo 1 `ISO7741` primary `VCC1`, `100 nF` `C2` bypass) |
| **2** | `GND_FPGA` (`GND`) | FPGA Primary | Return | Solid `B.Cu` ground plane |
| **3** | `VBUS_5V_FOR_ISO` (`+5V`) | FPGA Primary | Power Out | Bo 2 `+5V` (`5.056 V` from `TPS54302` 3A buck; feeds Bo 1 `B0505D-1WR3`, `10 µF` `C1` bypass) |
| **4** | `GND_FPGA` (`GND`) | FPGA Primary | Return | Solid `B.Cu` ground plane |
| **5** | `AFE_SCLK` | 3.3 V LVCMOS | Bo 2 → Bo 1 | `J_PMOD1` Pin 9 (`E25`) |
| **6** | `AFE_CS_N` | 3.3 V LVCMOS | Bo 2 → Bo 1 | `J_PMOD1` Pin 11 (`C24`) |
| **7** | `AFE_MOSI` | 3.3 V LVCMOS | Bo 2 → Bo 1 | `J_PMOD1` Pin 7 (`L17`) |
| **8** | `AFE_MISO` | 3.3 V LVCMOS | Bo 1 → Bo 2 | `JP_UART_SEL` (`J6`) Pin 5 (routes to FPGA `H14` in Direct SPI mode) |
| **9** | `AFE_DRDY_N` | 3.3 V LVCMOS | Bo 1 → Bo 2 | `TCA9534` (`U10`) `P2` + `JP_UART_SEL` (`J6`) Pin 6 (`10 kΩ` pull-up `R4`) |
| **10** | `AFE_RESET_N` | 3.3 V LVCMOS | Bo 2 → Bo 1 | `TCA9534` (`U10`) `P0` (`10 kΩ` pull-up `R3` to `+3V3`) |
| **11** | `AFE_START` | 3.3 V LVCMOS | Bo 2 → Bo 1 | `TCA9534` (`U10`) `P1` (`10 kΩ` pull-down `R5` to `GND`, safe idle on reset) |
| **12** | `GND_FPGA` (`GND`) | FPGA Primary | Return | Solid `B.Cu` ground plane |

---

## 3. V2 3S 12V Power Architecture, Charging & Outputs

- **3S LiPo Battery Input (`J4`, `J_BAT_3S`, `XT30PW-M30.G.Y`, `C431092`):**
  - Pin 2 (`+`): `VBAT_3S` (`9.0–12.6 V` flat 3S LiPo with integrated 3S BMS).
  - Pin 1 (`-`): `GND`.
  - Mounted flush on left `-X` edge facing directly into the removable 3S battery bay wire notch (`X=0.0..14.0, Y_kicad=25.50`).
- **Dual 15 V External Charging / Wall Power Inputs (OR-ed via `SS34` Basic `C8678` `D7/D8` → `V_EXT_IN`):**
  - **`J11` (`J_USBC_PD`, `TYPE-C-31-M-12`, `C165948`) + `U11` (`CH224K`, `C970725`):** Single-resistor `R31 = 56 kΩ` (`C23206`) on `CFG1` negotiates **`15 V` USB-C PD** (`VBUS_PD_15V`); `R30 = 1 kΩ` + `C31 = 1 µF` feeds `VDD`; Yellow `PG#` LED (`D6`, `C2296`) + `R32 = 4.7 kΩ`.
  - **`J12` (`J_DC12V_IN`, `DC005` `DC5521`, `C431533`):** Center Pin 1 = `V_DC_IN` (`14.5–16 V` wall adapter), Sleeve Pin 2 = `GND`.
- **3S Li-Ion Buck Charger (`U4`, `CN3703`, `C34452`, Fixed `12.60 V ±1%`, `300 kHz`):**
  - High-side P-MOSFET `Q1` (`AOD4185`, `C400894`), freewheeling catch diode `D9` (`SS34`, `C8678`), `10 µH` shielded inductor `L2` (`FXL0630-100-M`, `C167223`, `Isat=5.5 A`), current sense `R13 = 0.13 Ω 1 W` 2512 (`C620836`) → **`I_chg = 1.54 A`**.
  - Loop compensation: `COM1 = 470 pF` (`C36`, `C27694`), `COM2 = 120 Ω` (`R33`, `C22787`) + `220 nF` (`C37`, `C344195`), `COM3 = 100 nF` (`C38`), `VG = 100 nF` to `VCC` (`C35`), `TEMP = 10 kΩ` (`R38`), `EOC = 10 kΩ` (`R39`).
  - Open-drain status LEDs (`D2` Red `CHRG`, `D3` Green `DONE`) pulled up to `+3V3` (safe for `TCA9534` P6/P7).
- **Power-Path OR-ing & High-Side Master Power Switch:**
  - `D10` (`SS34` Basic, `V_EXT_IN → V_BUS_PRE`, clamps wall 15 V to `~14.1 V << 18 V` Tang Mega Dock `SY8105I` abs max).
  - `Q2` (`AOD4185`, `C400894`): Source = `V_BUS_PRE`, Drain = `VBAT_3S`, Gate = `V_EXT_IN` w/ `100 kΩ` (`R34`) to `GND` (reverse-blocking body diode isolates battery from wall bus while charging; turns on at `15 mΩ` on battery).
  - `SW4` (`SW_PWR`, Shouhan `MSK12C02`, `C431540`, exact `Bo2_Local:SW_SPDT_Shouhan_MSK12C02` footprint & parametric STEP) drives high-side P-MOSFET `Q3` (`AOD4185`, `-40 V / -40 A / 15 mΩ`, pull-up `R35 = 100 kΩ`, gate limiter `R36 = 1 kΩ`) → `F1` (`SMD1812P300TF/16` `3 A / 16 V` PPTC, `C702820`) + `D11` (`SMBJ15A` `15 V / 600 W` TVS, `C2912077`) → **`V_12V_SYS`**.
- **High-Current Copper Ampacity (IPC-2152 V2.1 Upgrade):**
  - `/VBAT_3S`: `1.20–1.50 mm` (`4×` stitched `0.8/0.4 mm` vias per hop; `U4.14` `< 100 µA` sense exit `0.30 mm` `1.46 mm` long).
  - `/VBUS_PD_15V`: `1.00–1.40 mm` 3 A trunk (`4×` stitched `0.8/0.4 mm` vias per hop; `2×` parallel `0.40 mm` `J11.A4/A9` exits; `< 5 mA` CH224K sense branch).
  - `/V_12V_SYS`: `1.00–1.40 mm` continuous `F.Cu` highway (`0` vias; `U5.3` SOT-23-6 exit `0.45 mm` immediately widening into `1.20 mm`).
  - `/BUCK5V_SW`: `1.00–1.40 mm` short `F.Cu` node (`0` vias; `U5.2` SOT-23-6 exit `0.45 mm` immediately widening into `1.40 mm`).
  - `/V_EXT_IN`, `/V_BUS_PRE`, `/V_DC_IN`, `Net-(Q3-D)`, `/CHG_SW`, `+5V`: `1.00–1.50 mm` trunks (`0` vias on `/V_DC_IN`/`Net-(Q3-D)`/`/CHG_SW` and 3 A `+5V` path; `4×` stitched `0.8/0.4 mm` vias on `/V_EXT_IN` & `/V_BUS_PRE`).
- **Switched 12 V Direct FPGA Output (`J13`, `J_12V_FPGA`, `S2B-XH-A`, `C157931`):**
  - Pin 1 = `V_12V_SYS` (`9.0–12.6 V` battery / `~14.1 V` wall), Pin 2 = `GND`. Feeds right-angle `DC5521` barrel plug cable straight into Tang Mega 138K Pro Dock's 12 V jack.
- **Synchronous `12 V → 5.056 V / 3 A` Buck (`U5`, `TPS54302DDCR`, `C311983`):**
  - `L1` = `10 µH` (`FXL0630-100-M`, `C167223`), `C43` = `100 nF` BOOT, `R37` = `100 kΩ` EN pull-up, input `2× 22 µF 25 V + 100 nF`, output `3× 22 µF 25 V + 100 nF` (SPICE ripple `5.86–9.59 mVpp << 30 mVpp`).
  - ALL-Basic feedback divider: `R_top = 100 kΩ + 10 kΩ` (`R20+R21`), `R_bot = 10 kΩ + 4.7 kΩ` (`R22+R23`) → **`5.056 V`**.
  - Feeds **`J8` (`J_5V_DISP`, `S2B-XH-A`, `C157931`, Pin 1=`+5V`, Pin 2=`GND` → 7" HDMI IPS display)**, **`J2` Pin 3 (`VBUS_5V_FOR_ISO` → Bo 1)**, and **`U6` (`AMS1117-3.3` Basic `C6186` → `3V3_LDO_OUT` → `JP_3V3_SRC` → `+3V3` → `U7` `ME6211-1.8` → `+1V8`)**.
- **3S `VBAT_SENSE` Divider (`R18 = 100 kΩ C25803` / `R19 = 22 kΩ C31850` Basic + `C11 = 100 nF` on `V_12V_SYS`):**
  - Scales `9.0 V → 1.623 V`, `11.1 V → 2.002 V`, `12.6 V → 2.272 V`, `14.6 V → 2.633 V` (`< 3.3 V`) into `J_ADS1115` Pin 7 (`AIN0`), with `0 µA` off-state battery drain.

---

## 4. Configuration Jumpers, USB-C UART & 3.3 V I²C Bus

- **`JP_UART_SEL` (`J6`, 2×3 2.54 mm):** Shunt `1–3 & 2–4` for `CH343P` USB-C UART (`J3`, `USBLC6-2SC6`, DNP `ADuM3160` w/ `0 Ω` bypasses `R8–R11`); shunt `3–5 & 4–6` for direct `AFE_MISO` / `AFE_DRDY_N` on `H14/B24`.
- **`JP_3V3_SRC` (`J7`, 1×3 2.54 mm):** Default shunt `1–2` (`AMS1117-3.3` → `+3V3`); `2–3` selects `3V3_DOCK_J24`.
- **`J_BTN_DOCK` (`J10`, 1×4 2.54 mm):** Direct button override (`BTN1_CASE_NEXT_N`, `BTN2_N`, `BTN3_N`, `GND`).
- **3.3 V I²C Bus (`D25 SDA` / `L18 SCL`, `2.2 kΩ` Basic `C4190` pull-ups `R1/R2`):**
  - `0x20`: `TCA9534PWR` (`U10`, `C783615`) — `P0=AFE_RESET_N`, `P1=AFE_START`, `P2=AFE_DRDY_N`, `P3..P5=BTN1..3`, `P6=CHG_CHRG_N`, `P7=CHG_STDBY_N`.
  - `0x48`: `ADS1115` 1×10 socket (`J9`, `ADDR=GND`, `AIN0=VBAT_SENSE`).
  - `0x49`: `TMP117AIDRVR` (`U9`, `C699536`, `ADD0=+3V3`, inside `1.0 mm` U-shaped `Edge.Cuts` thermal slot + `B.Cu` keepout).
  - `0x57`: `MAX30102EFD+T` (`U8`, `C6454833`, `+1V8` core VDD from `ME6211-1.8` `U7`, `+3V3` VLED+).
  - Qwiic (`J5`, `SM04B-SRSS-TB`, `C160404`): `1:GND, 2:+3V3, 3:SDA, 4:SCL`.

---

## 5. V2.1 Mechanical Alignment Verification (`mechanical_contract.json` v2.1.0)

| Feature | Ref | KiCad PCB `(X, Y)` mm | Contract `(X, Y)` mm | Notes |
|---|---|---:|---:|---|
| M3 Mounting Holes | `H1..H4` | `(4,48), (128,48), (4,4), (128,4)` | `(4,48), (128,48), (4,4), (128,4)` | `Ø3.2 mm` NPTH (strictly in `-NPTH.drl`) |
| External DC15V Jack | `J12` | Edge `(18.0, 52.0)` | Edge `(18.0, 52.0)` | `DC005` `C431533`, bore center `X=18.00`, front face flush `Y=52.00` |
| USB-C PD 15V Sink | `J11` | Edge `(36.0, 52.0)` | Edge `(36.0, 52.0)` | `C165948`, center `X=36.00`, front lip flush `Y=52.00`, CPL pad-bbox `(36.000, 5.140)` `180°` |
| Master Power Switch | `SW4` | Edge `(54.0, 52.0)` | Edge `(54.0, 52.0)` | `MSK12C02` `C431540` (`SW_SPDT_Shouhan_MSK12C02`), placed `(54.00, 50.03)`, actuator tip `Y=52.88` |
| USB-C UART Bridge | `J3` | Edge `(72.0, 52.0)` | Edge `(72.0, 52.0)` | `C165948`, center `X=72.00`, front lip flush `Y=52.00`, CPL pad-bbox `(72.000, 5.140)` `180°` |
| 3S Battery XT30 | `J4` | Edge `(0.0, 25.5)` | Left `(4.5, 25.5)` | `XT30PW-M` `C431092`, mouth flush `X=0.00`, centered `Y=25.50` facing `-X` |
| Switched 12V to FPGA | `J13` | `(14.0, 6.05)` | `(14.0, 6.0)` | `S2B-XH-A` `C157931`, mouth `Y=0.30` facing `+Y_cad` |
| PMOD1 / J24 Header | `J1` | `(31.0, 6.0)` | `(31.0, 6.0)` | Unshrouded `PinHeader_2x06_P2.54mm_Vertical` (Sipeed PMOD standard; clears `J6`), pad-centroid exact `0.00 mm` |
| 5V Display Header | `J8` | `(52.0, 6.05)` | `(52.0, 6.0)` | `S2B-XH-A` `C157931`, mouth `Y=0.30` facing `+Y_cad` |
| Bo 1 AFE Header | `J2` | `(101.5, 6.0)` | `(101.5, 6.0)` | 2×6 keyed IDC, exact `0.00 mm` alignment to Bo 1 `J_HOST` |
| MAX30102 SpO₂ | `U8` | `(90.0, 41.5)` | `(90.0, 41.5)` | Top-facing `F.Cu`, rotated `90°` |
| TMP117 Skin Temp | `U9` | `(105.0, 41.5)` | `(105.0, 41.5)` | Inside `1.0 mm` U-shaped `Edge.Cuts` thermal slot (`X=101.2..108.8, Y=37.7..44.7`) |
| Tactile Buttons | `SW1..SW3` | `(119.5, 39.5/26.5/13.5)` | `(119.5, 39.5/26.5/13.5)` | `C319409` `6×6×5 mm` vertical tactile switches |
| FPC HDMI Keepout | Silk/CrtYd | `X=68..82, Y=0..10` | `X=68..82, Y=0..10` | `0` components placed inside (`<= 6.0 mm` height) |
