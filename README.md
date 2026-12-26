# FPGA HealthCare System — Edge Multi-Modal Biomedical Monitoring SoC

An edge multi-modal biomedical monitoring System-on-Chip targeting the **Sipeed Tang Mega 138K Pro Dock** (`GW5AST-LV138FPG676AC1/I0`, Device Version B). The design pairs Gowin's hardened **800 MHz RISC-V `AE350_SOC` (RV32IMAC)** with a deterministic, BSRAM-optimized FPGA data-plane that acquires **EEG (256 Hz)**, **ECG (500 Hz)**, **EMG (1000 Hz)**, and **SpO₂ / Temperature (1 Hz)**, runs a bit-exact **64-point STFT** and a **1-DSP INT8 `TinyCNN-v2`** accelerator backed by **1 GB 32-bit DDR3**, performs **5-source clinical severity fusion**, emits **10 Hz binary telemetry** plus an interactive **USB-UART CLI**, and renders a real-time **720p60 DVI/HDMI** waveform and OSD HUD.

> **Non-Medical Research & Educational Disclaimer**
> This repository is an academic research and engineering prototype. It is **not** a certified medical device and **must not** be used for clinical diagnosis, patient monitoring, or treatment decisions. Primary INT8 weights are evaluated on **real open-access patient-disjoint PhysioNet cohorts** (`PTB-XL`, `EEGMMIDB`, `GRABMyo`) alongside an archived synthetic reference benchmark (`ml/reports/synthetic_benchmark_report.json`); real biomedical analog front-ends (AFEs), patient galvanic isolation, clinical regulatory validation, and **physical L3 Tang Mega 138K Pro Dock + ESP32-S3 board bring-up** remain outside the verified scope below.

---

## Key Verified Metrics Snapshot

| Domain | Headline Result | Scope / Evidence Artifact |
|---|---|---|
| **Gowin Pro Dock PnR (`V1.9.12.03`)** | Logic **19,640** (**15%**) · FF **18,577** (**14%**, 0 latch) · CLS **17,701** (**26%**) · BSRAM **175** (**52%**, 44 demand-gated `CE/CEB`) · DSP **11.5** (**4%**) · PRIMARY **5/8** · **LW 3/8 (−50%)** | `GW5AST-LV138FPG676AC1/I0` Dev B, `healthcare.fs` **40,925,445 B** (`39.03 MiB`), SHA-256 `c4367b1c...`, `EX3988=0`, `IF0007=0`, `IF0005=0`, `EX3791=0` |
| **Static Timing Analysis (STA)** | **0 Setup / 0 Hold (`+0.126 ns`) / 0 Rec (`+2.183 ns`) / 0 Rem (`+0.277 ns`) / 0 MPW (`+2.123 ns`)**, **`TNS = 0.000`** | `pixel_clk` **98.421 MHz** (+22.6%), `ddr_clk_out` **199.325 MHz** (+12.6%), `apb_pclk` **50.707 MHz** (**Logic Level 14→9**), 68,386 paths / 64,841 endpoints, **0** blanket `set_clock_groups` |
| **`pyuvm`, Coverage & Mutation DV** | `pyuvm` **5/5 PASS** · Passive Coverage **75/75 (100.0%)** · Mutation Gate **6/6 KILLED (100.0%)** · Core RTL **95.88% Line** / **69.81% Toggle** | `verification/env/` (`ApbAgent` + 33-CSR RAL, `DdrAgent`, `Spi/Uart/I2c` agents, passive `SocMonitor`), `8,104` monitor txns, `unbiased_real_parity` **36/36** bit-exact |
| **RTL Simulation, SVA & Lint** | Post-PPA Verilator **23/23 PASS** (Full suite **41/41** Verilator, **28/28** Icarus) · Verilator SVA **11/11 PASS** · Lint **12/12 PASS** | **9** real RTL/FW corner bugs found & fixed by **Gemini Carbon (High)**; 0 unreviewed `-Wall` lint warnings |
| **Formal BMC (`SymbiYosys`)** | **9/9** mandatory properties · **8/8** harnesses · **162/162** asserts · **37/37** covers PASS | `make -C verification formal REQUIRE_FORMAL=1`, 0 BLOCKED, 0 FAIL |
| **Real PhysioNet 3-Seed INT8 ML** | ECG **44.24±1.42%** (dep. **44.82%**) · EEG **23.33±1.26%** (dep. **23.81%**) · EMG **30.16±3.28%** (dep. **28.57%**) · OOD Guard **AUROC 0.990–1.000** (`FAR=0.000`) | Patient-disjoint `PTB-XL` / `EEGMMIDB` / `GRABMyo` (0 leakage), 1,040 INT8 weights (`127,337 cyc` / `2.547 ms`); archived synthetic ref `99.22% / 99.78% / 100.00%` |
| **AE350 FW, HIL & ESP32-S3** | AE350 ELF **10,112 B** (`0` warn) · **19,446** APB3 co-sim txns (`0` SLVERR) · Pytest **338/338 PASS** · ESP32-S3 **6/6** + `0`-warn compile | ML **59** (+5 PyTorch), HIL **145**, AE350 FW **6**, Release **128**; ESP32-S3 Flash **28%** / RAM **8%**; **Physical Board L3 remains BLOCKED** |

---

## 1. Repository Layout (5 Clean Pillars)

The project is organized into four clean in-repo pillars plus one isolated external archive (keeping `README.md` as the **only `.md` file** in the repository, zero version-tagged project filenames, and zero duplicate `.hex` ROM mirrors):

```text
HealthCare_System/
├── README.md                          # [Pillar 4] Single canonical Markdown specification & guide
├── LICENSE                            # MIT License (original code; vendor IP under Gowin terms)
├── .github/workflows/ci.yml           # End-to-end CI (ML, HIL, ESP32, AE350, lint, sim, SVA, pyuvm, mutation, toggle, formal)
│
├── ml/                                # [Pillar 1] Real PhysioNet + synthetic ML, bit-exact STFT/CNN, robustness & packing
│   ├── datasets/                      # fetch_real_datasets.py (PTB-XL/EEGMMIDB/GRABMyo), generate_data.py, extract_sample.py
│   ├── data/                          # dataset_metadata.json + .gitignore (keeps *.npy/*.npz/raw/ out of Git)
│   ├── preprocess/stft_transform.py   # Bit-exact stft64-corrected-v2 golden model
│   ├── common/                        # TinyCNN PyTorch model, dataset_utils.py, integer cnn_reference.py, weight_image.py
│   ├── training/                      # train.py, hardware_finetune.py, inference.py, evaluate_robustness.py
│   ├── quantization/                  # export_weights.py, pack_weight_image.py (BMEDWGT1 v3 w/ raw-split SHA-256 provenance)
│   ├── checkpoints/                   # Deployed val-selected float, QAT & hardware-STE checkpoints + summaries
│   ├── weights/                       # 2,048 B INT8 hex tiles, BMEDWGT1 v3 binary (7,202 B) & cryptographic manifest
│   ├── reports/                       # real_physionet_report.json, robustness_report.json, synthetic_benchmark_report.json
│   └── tests/                         # ML contract, dataset reproducibility, hardware fine-tune & weight-image pytest suite
│
├── rtl/                               # [Pillar 2] Synthesizable Verilog-2001 FPGA SoC RTL & vendor IP
│   ├── top/healthcare_soc_top.v       # Pro Dock deployment top (ENABLE_AE350=1 silicon / =0 stub sim)
│   ├── soc/biomed_ai_subsystem.v      # APB3 CSR slave (0xF800_0000), RR scheduler, watchdog, HW fusion
│   ├── dsp/                           # BSRAM STFT pipeline (fft_radix2_64.v, stft_top.v)
│   ├── ai/                            # Compact 1-DSP TinyCNN accelerator (cnn_engine.v, cnn_top.v)
│   ├── decision/                      # Vitals threshold (threshold_proc.v) & 5-source fusion (decision_layer.v)
│   ├── memory/                        # weight_boot_loader, ddr3_burst_writer, ddr3_weight_prefetcher, weight_cache
│   ├── peripherals/                   # spi_slave (Mode 0), uart_{rx,tx,top} (115200 8N1), i2c_slave (0x48)
│   ├── display/                       # vga_timing (720p60), waveform_display, osd_overlay, text_renderer
│   ├── common/                        # sdp_ram, sync_fifo, frame_sample_queue, ddr_native_cdc_adapter, cdc_bus_handshake, healthcare_telemetry, replay_sample_source, reset_sync
│   ├── ip/                            # ae350/, bsram/, ddr3/ (32-bit Pro Dock), dvi_tx/, pll/
│   └── roms/                          # Single canonical ROM home (biomed_weights, font8x16, replay_{eeg,ecg,emg}, STFT & CNN ROMs)
│
├── fpga/                              # [Pillar 2] Gowin V1.9.12.03 Pro Dock project, constraints & scripts
│   ├── healthcare_soc.gprj            # Gowin IDE GUI project (builds directly out-of-the-box; 1:1 lockstep with build_gowin.tcl)
│   ├── impl/healthcare_soc_process_config.json  # Tracked GUI process config (TopModule, IncludePath, CPU=true for N16, STA/PnR)
│   ├── constraints/                   # tang_mega_138k_pro.cst (FPG676A pins + INS_LOC), tang_mega_138k_pro.sdc
│   └── scripts/                       # build_gowin.tcl & build_gowin.sh (prepare | syn | all)
│
├── firmware/                          # [Pillar 2 & 3] Bare-metal AE350 & ESP32-S3 embedded firmware
│   ├── ae350/                         # Hard RISC-V AE350 RV32IMAC firmware (build/itcm0..3 tracked), host co-sim & tests
│   └── esp32_stimulus/                # [Pillar 3] ESP32-S3 stimulus_node/ Arduino sketch, host capture & tests
│
└── verification/                      # [Pillar 2] pyuvm, cocotb, SVA, mutation, toggle cov, SymbiYosys BMC, native & HIL
    ├── Makefile, filelists/           # Unified Verilator / Icarus runner (uvm_regression, mutation_gate, coverage_toggle)
    ├── env/                           # Reusable pyuvm agents (APB+RAL, DDR, SPI/UART/I2C), SocMonitor, Scoreboards, Coverage
    ├── tests/                         # unit/, subsystem/, memory/, integration/, uvm/, native/, release/
    ├── formal/                        # 8 SymbiYosys BMC harnesses closing all 9 mandatory properties
    ├── sva/                           # 10 Verilator SVA bind checkers (incl. biomed_ai_subsystem_sva.sv)
    ├── models/                        # ae350_apb_bfm.v, ae350_cosim_tb.v, serial_protocols_tb.v, gowin_ip_models.v
    ├── hil/                           # Offline HIL wire/oracle/compare/telemetry/reset_journal/measurements
    ├── coverage/                      # coverage_plan.json, functional_coverage.py, coverage_gate.py
    └── scripts/                       # check_configuration, audit_cdc_inventory, run_mutation_gate, run_formal, run_signoff
```

- **Pillar 5 — External Competition & Proof Archive** (`/Users/m1/Documents/1/HealthCare_Competition_Archives/`): **104 files** (**74.00 MiB**, 104/104 SHA-256 bit-exact verified against `ARCHIVE_MANIFEST.txt`), containing competition deliverables (ViMach 2026, DEFI 2026 IEEE, Eureka Nhịp Mạch, VietFuture 2026, Overleaf draft, baseline diagrams, and Nhóm 8 NCKH documents containing private personal IDs) strictly isolated outside Git.

---

## 2. Deepseek V4.1 Flash 1214 Fast Max Audit Closure

Every valid engineering critique raised during the independent DV, AI/ML, and architecture audit was verified against the live codebase and closed with executable, reproducible evidence while keeping non-medical and physical-board boundaries strictly honest:

| Audit Area & Finding | Root Gap Identified | Verified Closure & Proof |
|---|---|---|
| **DV-1: Testbench Architecture** | Cocotb directed scripts without reusable UVM agents, RAL, or independent scoreboards | Built reusable `pyuvm` library (`verification/env/`): `ApbAgent`, 33-CSR `BiomedRegModel(uvm_reg_block)` + `ApbRegAdapter`/`Predictor`, constrained-random `DdrAgent` (`1..12` cyc variable latency + `cmd_ready` backpressure), `Spi/Uart/I2c` fault-injecting agents, and `BiomedScoreboard`/`SerialScoreboard` (**5/5** `uvm_regression` PASS). |
| **DV-2: Functional Coverage Discipline** | Imperative `cover()` calls with limited cross/transition coverage | Replaced with purely passive event-driven monitors (`SocMonitor`, `ApbMonitor`, `DdrMonitor`, serial monitors) feeding `BiomedCoverageCollector(uvm_subscriber)`: **75/75 (100.0%)** across `8,104` txns (`Single 23/23`, `Cross 42/42`, `Transition 10/10`). |
| **DV-3: Mutation & Toggle Depth** | Missing RTL mutation kill check and toggle coverage measurement | Added `make -C verification mutation_gate` (**6/6 mutants KILLED = 100.0%**) and `make -C verification coverage_toggle` (core RTL **95.88% Line** `791/825`, **69.81% Toggle** `17,727/25,392`), both wired into `.github/workflows/ci.yml`. |
| **DV-4: Unbiased RTL Parity** | Curated `replay_*.hex` demos are insufficient for unbiased RTL arithmetic parity | Added `unbiased_real_parity` (`ASSERT=1`) verifying stratified non-curated held-out real PhysioNet test windows (`36/36` bit-exact 6×INT8 logits/class/`max_score` vs `cnn_reference.py`). |
| **DV-5: Deep RTL/FW Bugs & PPA** | Subtle hardware/firmware corner hazards and `apb_pclk`/`pixel_clk`/`LW` margins | **Gemini Carbon (High)** found & fixed **9 real bugs** (CLI replay offset, telemetry coherency tear, APB weight-window hazard, stale `ACCEL_STAT_DONE`/abort deadlock, sticky `VITALS_RAW`, `MODE_EPOCH` wrap, OSD contrast, S2/S3 debounce, UART/WDT/UB) and closed Gowin PPA (`pixel_clk` **98.421 MHz**, `ddr_clk_out` **199.325 MHz**, `apb_pclk` Logic Level **14→9**, **LW 3/8 [-50%]**, **44 demand-gated BSRAMs**). |
| **AI-1: Real Patient-Disjoint Data** | Synthetic-only benchmark (`99.2–100%`) cannot measure generalization on real physiology | Integrated 3 real open-access PhysioNet cohorts (`PTB-XL v1.0.3`, `EEGMMIDB v1.0.0`, `GRABMyo v1.1.0`) with **0-patient-leakage** verification and 3-seed validation-selected INT8 evaluation (`ml/reports/real_physionet_report.json`); archived synthetic reference cleanly. |
| **AI-2: Robustness & OOD Abstention** | Missing noise/wander/clip/gain perturbations and OOD/sensor-fault rejection | Built `ml/training/evaluate_robustness.py` (`ml/reports/robustness_report.json`); discovered ReLU broadband-energy overconfidence in raw one-sided INT8 margins and verified a zero-RTL-change val-calibrated two-sided INT8 margin + spectral AC-energy guard (**AUROC 0.990–1.000** noise, **0.938–1.000** cross, **FAR = 0.000**, 100% flatline/DC reject). |
| **AI-3: End-to-End Provenance** | Boot weight manifest did not cryptographically bind raw dataset splits | Embedded `dataset_source="real_physionet"`, `patient_disjoint_verified=true`, and all 9 `raw_split_sha256` digests (`train/val/test × x/y/pid`) inside each `model_id` in `BMEDWGT1` v3 (`pack_weight_image.py --check` + `test_dataset_reproducibility.py`). |
| **Repo & Scope Honesty** | Legacy version-tagged filenames, duplicate ROMs, private PII files in workspace | Consolidated to 4 clean in-repo pillars + single `README.md`, 0 version-tagged names, 0 duplicate ROMs, 104 competition/PII files moved to external SHA-256 archive; non-medical & physical L3 `BLOCKED` boundaries explicitly retained. |

---

## 3. System & Hardware Architecture

### 3.1 High-Level SoC Block Diagram

```text
                       Tang Mega 138K Pro Dock (GW5AST-LV138FPG676AC1/I0 Dev B)
  ┌─────────────────────────────────────────────────────────────────────────────────────────────┐
  │  HARD CONTROL PLANE (AE350_SOC @ 800 MHz, PLL_R[0])                                         │
  │  ┌───────────────────────────────────────────────────────────────────────────────────────┐  │
  │  │ Andes RV32IMAC Core │ 64 KB ITCM (0x8000_0000) │ 64 KB DTCM (0x0000_0000)             │  │
  │  │ Hard Peripherals: UART1 (BL616C USB CLI P15/N16) · UART2 (Telemetry B24) · GPIO · WDT │  │
  │  │                   PIT · RTC (32.768 kHz) · PLIC (EXT_INT[15:0])                       │  │
  │  └──────────────────────────────┬────────────────────────────────────────────────────────┘  │
  │                                 │ Synchronous 50 MHz AMBA APB3 (0xF800_0000, zero-CDC)      │
  │  ═══════════════════════════════╪═════════════════════════════════════════════════════════  │
  │  DETERMINISTIC FPGA DATA PLANE  ▼ (sys_clk = apb_pclk = 50 MHz)                             │
  │                                                                                             │
  │  [PMOD1 J24 / ESP32-S3]                                                                     │
  │   SPI (EEG/ECG) ──► spi_slave ──┐   ┌───────────────────┐   ┌────────────────────────────┐  │
  │   UART (EMG)    ──► uart_top  ──┼──►│ 3× frame_sample_  │──►│ Shared BSRAM stft_top      │  │
  │   Replay ROMs   ──► (3×6144×16) ┘   │ queue (4096×16)   │   │ (64-pt DIT FFT, 1024 B)    │  │
  │   I2C (0x48)    ──► i2c_slave ──┐   │ atomic 2048 resv  │   └─────────────┬──────────────┘  │
  │                                 │   └───────────────────┘                 ▼                 │
  │   8 KB Boot ROM (BMEDWGT1 v3)   │                            ┌───────────────────────────┐  │
  │     │ (4 BSRAMs, CE-gated)      │                            │ Compact 1-DSP cnn_top /   │  │
  │     ▼                           │                            │ cnn_engine (TinyCNN-v2)   │  │
  │   weight_boot_loader (CRC-32)   │                            │ 2×2048×8 ping-pong BSRAM  │  │
  │     │  + full 3×2 KB readback   │                            │ 127,337 cyc (2.547 ms)    │  │
  │     ▼                           │                            └─────────────┬─────────────┘  │
  │   ddr_native_cdc_adapter ◄──────┼─────────► ddr3_weight_prefetcher         │ 6×INT8 logits  │
  │     ▲ (50 MHz ↔ 100 MHz UI)     │             (64 beats = 2,048 B)         ▼                │
  │     ▼                           │                     │       ┌──────────────────────────┐  │
  │   DDR3_Memory_Interface_Top     │                     ▼       │ APB3 CSRs + Standalone   │  │
  │   1 GB 32-bit DDR3 (400 MHz)    │               weight_cache  │ AUTO_SCHED_EN Fallback   │  │
  │   (Banks 6–7, PLL_L[0])         │             (4×512×8 SDPB)  │ (threshold + decision +  │  │
  │                                 └────────────────────────────►│  healthcare_telemetry)   │  │
  │                                                               └─────────────┬────────────┘  │
  │                                                                             │ 4-phase CDC   │
  │  VIDEO PLANE (pixel_clk = 74.25 MHz / clk_tmds_5x = 371.25 MHz)             ▼ mailboxes     │
  │   Accepted Samples ──► waveform_display (5-cyc) ──► osd_overlay (5-cyc, VS-latched HUD +    │
  │                        (epoch/band CE-gated RAM)     AE350 16-char banner) ──► DVI_TX_Top   │
  └─────────────────────────────────────────────────────────────────────────────────────────────┘
```

### 3.2 Hardware / Software Partitioning & Standalone Fallback

- **Silicon Mode (`ENABLE_AE350 = 1`, default in `fpga/scripts/build_gowin.tcl` / `fpga/healthcare_soc.gprj`):** `ae350_soc_wrapper` drives `sys_clk = apb_pclk` (50 MHz) directly from `PLL_R[0]`'s shared bus clock, eliminating a separate system PLL, saving a `PRIMARY` clock network, and guaranteeing zero-CDC synchronous APB3 access at `0xF800_0000`. At boot, `SYS_CTRL.AUTO_SCHED_EN` resets to `1` so the hardware FSM brings up DDR3 and validates weights; once `fw_init()` executes on AE350, firmware clears `AUTO_SCHED_EN` (`1 → 0`), assumes round-robin scheduling with fail-closed abort recovery, verifies HW CRC-32 per tile, runs 5-source clinical fusion + logit-margin confidence, commits atomic 16-character OSD banners, drives UART2 binary telemetry (`SYS_CTRL.UART_TX_SEL = 1`), and serves the UART1 interactive CLI.
- **Open-Source Simulation / Autonomous Fallback (`ENABLE_AE350 = 0`, default under `-DUSE_GOWIN_IP_STUBS`):** Bypasses the encrypted AE350 IP (`sys_clk = clk`, APB3 idle) so `biomed_ai_subsystem` operates autonomously via hardware round-robin scheduling, `threshold_proc`, `decision_layer`, and `healthcare_telemetry`.

### 3.3 Tang Mega 138K Pro Dock Pinout & Hard-Macro Placement (`fpga/constraints/tang_mega_138k_pro.cst`)

Verified against Sipeed Dock-4071f Rev 1.2 / Dock-4071f3 and SOM4071 schematics (`GW5AST-LV138FPG676AC1/I0`, Device Version B; **99/312 I/O pins constrained, 100% locked**):

| Subsystem | Ports / Signals | Package Pads | Bank / I/O Standard | Notes |
|---|---|---|---|---|
| **Clock** | `clk` (50 MHz osc) | `P16` | 3.3V `LVCMOS33` | Primary reference oscillator |
| **User Buttons (active-low)** | `rst_n` (S0), `case_next_n` (S1), `btn2_n` (S2), `btn3_n` (S3) | `K16`, `F15`, `G15`, `G16` | 3.3V `LVCMOS33`, `PULL_MODE=UP` | S0 resets; S1–S3 all 16-bit debounced (`65,535` cyc) and exposed in `SYS_STATUS[15:12]` & AE350 GPIO |
| **User LEDs (active-low)** | `led_n[0..5]` | `J14`, `R26`, `L20`, `M25`, `N21`, `N23` | 3.3V `LVCMOS33` | HW default: `[0]` heartbeat, `[1]` boot done, `[2]` boot err, `[3]` DDR calib, `[4]` AI ready, `[5]` decision valid; SW-overridable via `REG_LED_OUT` |
| **Onboard BL616C USB-UART** | `usb_uart_tx`, `usb_uart_rx` | `P15` (TX), `N16` (RX) | 3.3V `LVCMOS33` | AE350 UART1 interactive CLI (115200 8N1, `OSCR=14/DIV=31`, `+0.0064%` err); **requires `-use_cpu_as_gpio 1`** |
| **720p60 HDMI/DVI TX** | `tmds_clk_p/n_0`, `tmds_d_p/n_0[0..2]` | `Y22/Y23`, `AB24/AC24`, `V24/W24`, `AA22/AA23` | Bank 2 `LVDS25`, `DRIVE=3.5` | DVI/TMDS 1280×720@60 Hz (no HDMI audio/HDCP) |
| **PMOD1 (`J24`) ↔ ESP32-S3** | `spi_cs_n`, `spi_sck`, `spi_mosi`, `uart_rx_emg`, `uart_tx_debug`, `i2c_sda`, `i2c_scl` | `C24`, `E25`, `L17`, `H14`, `B24`, `D25`, `L18` | 3.3V `LVCMOS33` | External 3.3V I²C pull-ups required; **never use PMOD0** |
| **1 GB 32-bit DDR3** | `ddr_dq[31:0]`, `ddr_dqs[3:0]`, `ddr_dm[3:0]`, `ddr_addr[14:0]`, `ddr_bank[2:0]`, `ddr_ck`, `ddr_cs/ras/cas/we/cke/odt/reset_n` | Banks 6–7 (`M2/L2` CK, `N8` RST#, 32-bit DQ/4-lane DQS) | Banks 6–7 `SSTL15` / `SSTL15D` 1.5V | 1:4 ratio, BL8, 256-bit native bus, physical `ADDR_UNIT=4` (`byte_addr >> 2`) |

**Locked Physical Hard-Macro Constraints:**
- `INS_LOC "g_ae350.u_ae350/u_ae350_pll/PLL_inst" PLL_R[0];`
- `CLOCK_LOC "g_ae350.u_ae350/rtc_clk_r" LOCAL_CLOCK;`
- `INS_LOC "u_ddr_pll/u_pll/PLL_inst" PLL_L[0];`
- `INS_LOC "u_ddr3/gw3_top/u_ddr_phy_top/u_dll" DDRDLLM_BL;`
- `INS_LOC "u_ddr3/gw3_top/u_ddr_phy_top/fclkdiv" LEFTSIDE[4];`

### 3.4 Clock Domains & Audited CDC / Reset Architecture (`fpga/constraints/tang_mega_138k_pro.sdc`)

| Clock Domain | Source | Frequency | Role | Reset Synchronizer |
|---|---|---:|---|---|
| `clk` | P16 oscillator | 50.000 MHz | Reference to AE350, DDR3 & TMDS PLLs | External `rst_n` (`K16`) |
| `ae_core` | AE350 `PLL_R[0]` `CLKOUT1` (`×16`) | 800.000 MHz | Hardened RV32IMAC CPU core | AE350 internal POR (255 cyc post-lock) |
| `apb_pclk` / `sys_clk` | AE350 `PLL_R[0]` `CLKOUT0` (`÷1`) | 50.000 MHz | Shared AHB/APB3 bus + entire FPGA data-plane | `u_rst_sys` (async assert, 2-FF sync release) |
| `clk_ddr` | DDR `PLL_L[0]` `CLKOUT2` (`×8`) | 400.000 MHz | DDR3 PHY memory clock (`tCK = 2500 ps`) | DDR3 PHY internal reset |
| `ddr_clk_out` | DDR3 PHY `fclkdiv` (`÷4`) | 100.000 MHz | 256-bit native DDR3 user interface | `u_rst_ddr_ui` (`sys_rst_n && !ddr_rst_native`) |
| `clk_tmds_5x` | `u_tmds_pll` `CLKOUT0` (`×297/40`) | 371.250 MHz | DVI/TMDS 10:1 DDR serializer clock | `pixel_rst_n` (`OSER10/RESET` bounded ≤8.0 ns) |
| `pixel_clk` | `u_tmds_pll` `u_div5` (`÷5`) | 74.250 MHz | 1280×720 (`1650×750`) 60.0 Hz video pipeline | `u_rst_pix` (async assert, 2-FF sync release) |
| `rtc_clk` | `ae350_soc_wrapper` divider | 32.768 kHz | AE350 hard RTC (`LOCAL_CLOCK`) | AE350 internal POR |

**CDC & Constraint Hygiene (`audit_cdc_inventory.py --self-test` — 28 checks, 6/6 negative self-tests, 36 audited crossings, 0 blanket `set_clock_groups`):**
- **Zero blanket `set_clock_groups`:** Every timing exception in `tang_mega_138k_pro.sdc` is object-scoped and matched to a verified synchronizer primitive (0 Non-Actived SDC constraints). Related clocks (`pixel_clk ↔ clk_tmds_5x`, `clk_ddr ↔ ddr_clk_out`) stay synchronously timed.
- **Display & Waveform CDC Mailboxes (`cdc_bus_handshake.v`, BMC-32 verified):** Three 4-phase acknowledged mailboxes cross `sys_clk ↔ pixel_clk`: (1) **156-bit** decision/vitals/OSD bundle (`u_cdc_decision`, `set_max_delay 10.0 ns`), (2) **133-bit** waveform descriptor `{generation[31:0], epoch[31:0], counts[35:0], pointers[32:0]}` (`set_max_delay 10.0 ns`), and (3) **32-bit** reverse generation ACK (`set_max_delay 12.0 ns`). `osd_overlay` latches one coherent snapshot on the rising edge of `VS` in vertical blanking; waveform ring RAM (`3×2048×8`) uses epoch + initialized-count gating and active-band `CEB` gating (`−79.3%` BSRAM reads).
- **DDR3 CDC Bridge (`ddr_native_cdc_adapter.v`, BMC-32 verified):** Strictly one outstanding transaction across `sys_clk ↔ ddr_clk_out` with independent command/write-data acceptance, held **320-bit** request bundle (`set_max_delay 9.0 ns`), held **257-bit** read response (`set_max_delay 12.0 ns`), 2-FF `calib`/`fault` syncs, and sticky quarantine on calibration loss or timeout.
- **Vendor PHY Synchronizer Entries:** Scoped to encrypted Gowin `u_ddr3/gw3_top/u_ddr_phy_top` reset/calibration synchronizers, including the silicon-verified 3-FF `FCLK` synchronizer behind `IDES8_MEM/CALIB` (`gw5a/prim_sim.v:9650`).

---

## 4. APB3 Register Map (`0xF800_0000`) & AE350 RV32IMAC Firmware

### 4.1 Locked APB3 CSR Contract (`firmware/ae350/apb_regs.h` ↔ `rtl/soc/biomed_ai_subsystem.v`)

All registers are 32-bit word-aligned. `PRDATA` is registered on the APB SETUP cycle (`psel && !penable`) for clean timing closure at 50 MHz (`apb_pclk` Logic Level **9**, `TNS = 0.000`).

| Offset Range | Register(s) | Access | Purpose & Key Bitfields |
|---|---|---|---|
| `0x0000` | `REG_BUILD_ID` | RO | Fixed build ID `0x48435632` (`"HCV2"`) |
| `0x0004` | `REG_SYS_CTRL` | RW | `[0] AUTO_SCHED_EN` (reset `1`), `[1] SW_MODE_OVERRIDE`, `[3:2] REPLAY_CASE` (`0`=Live, `1..3`=Replay cases), `[4] SOFT_RESET_PULSE` (self-clearing), `[5] UART_TX_SEL` (`0`=HW telemetry, `1`=AE350 UART2), `[6] LED_SW_OVERRIDE` |
| `0x0008` | `REG_SYS_STATUS` | RO | `[0] DDR_CALIB_SYS`, `[1] BOOT_RUN_EN`, `[2] AI_MODEL_READY`, `[3] MODE_REPLAY`, `[5:4] REPLAY_CASE`, `[11:6]` sticky fault flags (`DDR_BRIDGE`, `MODEL_INTEGRITY`, `OVERFLOW`, `VITALS_INVALID`, `CNN_TIMEOUT`, `CNN_INVALID_CLASS`), `[15:12] BTN` (debounced), `[31:16] MODE_EPOCH` |
| `0x000C` / `0x0010` | `REG_IRQ_EN` / `REG_IRQ_STAT` | RW / W1C | Interrupt mask & W1C status: `[0] ACCEL_DONE` (fires only on valid `commit_event`), `[1..3] {EEG,ECG,EMG}_READY`, `[4] FAULT` (routed to PLIC `EXT_INT`) |
| `0x0014`–`0x001C` | `REG_TICK_MS`, `REG_LED_OUT`, `REG_RESET_COUNT` | RO/RW/RO | 1 ms monotonic tick (50,000 cyc), 6-bit active-high SW LED drive, soft-reset counter |
| `0x0100`–`0x0108` | `REG_{EEG,ECG,EMG}_QUEUE_STAT` | RO | `[11:0] occupancy`, `[23:12] high_water`, `[24] frame_ready`, `[25] overflow`, `[26] discontinuity`, `[31:27] drop_sat` |
| `0x010C` / `0x0110` | `REG_VITALS_RAW`, `REG_PROTO_ERR_CNT` | RO | `[7:0] SpO2`, `[15:8] Temp (0.5°C)`, `[19:16]` stale-qualified valid/updated/invalid flags; 4×8-bit saturating `{FLUSH, VITALS, UART, SPI}` error counters |
| `0x0114`–`0x011C` | `REG_{EEG,ECG,EMG}_FRAME_INFO` | RO | `[15:0] frame_id`, `[31:16] epoch` for each channel's latest frame |
| `0x0200` / `0x0204` | `REG_ACCEL_CTRL` / `REG_ACCEL_STATUS` | RW / RO | Trigger STFT+CNN (`[0] START`, `[2:1] CH_SEL`, `[3] LOAD_WEIGHT_DDR`, `[4] CRC_RESET`); status (`BUSY`, `DONE`, `WGT_READY`, `WGT_LOADING`, fault flags, `[10:8] CLASS_OUT`, `[18:11] MAX_SCORE`, `[20:19] ACTIVE_CH`) |
| `0x0208` / `0x020C` | `REG_ACCEL_LOGITS_0_3`, `REG_ACCEL_LOGITS_4_5` | RO | All 6 signed INT8 logits (`class c` in byte `c`) |
| `0x0210`–`0x0220` | `REG_ACCEL_CYCLES`, `REG_ACCEL_WGT_CRC32`, `REG_BOOT_MODEL_CRC_{EEG,ECG,EMG}` | RO | Exact CNN cycle count (`127,337`), hardware IEEE CRC-32 of active 2 KB tile, validated boot CRCs per modality |
| `0x1000`–`0x17FF` | `REG_CNN_WGT_WINDOW` | RW | Guarded direct APB3 access window (`512 × 32-bit = 2,048 B`) to `weight_cache` (blocked when `AUTO_SCHED_EN`, `ai_busy`, `prefetch_busy`, or `PSTRB==0`) |
| `0x2000`–`0x2018` | `REG_OSD_CTRL`, `REG_OSD_SUMMARY`, `REG_OSD_VITALS`, `REG_OSD_BANNER_0..3` | RW | Atomic HUD override (`SW_OVERRIDE`, `COMMIT`), packed clinical summary/vitals/masks, and 16-byte ASCII banner (e.g., `"AE350 CRIT  61% "`) |

### 4.2 Bare-Metal RV32IMAC Firmware (`firmware/ae350/`)

- **Memory Map & Footprint:** Linked via `firmware/ae350/link.ld` against the verified Gowin MUG1029 AE350 map: **64 KB ITCM @ `0x8000_0000`** (reset vector, A25 I-cache enabled via CSR `0x7CA`) and **64 KB DTCM @ `0x0000_0000`** (live at reset). Compiled binary occupies **10,112 B (9.88 KB, 2,528 words = 15.4% of ITCM)** with **0 B `.data`** (`0` warnings under `-Wall -Wextra -Werror`). `elf2itcm.py` splits `ae350_healthcare.bin` into tracked `firmware/ae350/build/itcm0..3` with byte-exact round-trip verification so `fpga/scripts/build_gowin.sh` runs immediately after `git clone`; `build_gowin.tcl` enforces fail-closed **`EX3988 == 0`**.
- **Clinical Fusion & Safety Policy (`fusion.c`, `main.c`):**
  - **6→3 Severity Map (research prototype policy):** Normal = `0` for all 3 AI modalities; Critical = `EEG:2`, `ECG:4`, `EMG:3`; other valid classes `∈ {1..5}` = Abnormal; `≥ 6` triggers sticky `cnn_invalid_class_error`. *(ECG class 5 is locked `RESERVED` in the real PTB-XL 5-class tile with `logit[5] = -127`.)*
  - **Vitals Thresholds (demo thresholds, not clinical guidelines):** SpO₂ Normal `≥ 95%`, Abnormal `90..94%`, Critical `< 90%`, `> 100%` invalid. Temperature (`0.5 °C` units): Normal `72..75` (`36.0–37.5 °C`), Abnormal `70..71` or `76..78`, Critical `< 70` or `> 78`.
  - **5-Source Fusion & Fail-Closed Recovery:** Computes `max(EEG, ECG, EMG, SpO2, Temp)` severity over a 5-event temporal majority window (tie → higher severity). `decision_valid` asserts only when all 5 sources are fresh (`EEG ≤ 16,020 ms`, `ECG ≤ 8,212 ms`, `EMG ≤ 4,116 ms`, `Vitals ≤ 3,000 ms`, stale-qualified in RTL) and 5 eligible events have occurred. Firmware tracks modular 16-bit `MODE_EPOCH` wraparound (`0xFFFF → 0x0000`), updates saturating `ch_flush[0..2]` telemetry counters, initializes LEDs immediately in `fw_init()`, and recovers cleanly from RTL aborts / `INVALID_CLASS_ERR` / `WGT_PREFETCH_ERR`.
  - **Fail-Closed Weight Integrity:** Every DDR3 prefetch compares `REG_ACCEL_WGT_CRC32` against `REG_BOOT_MODEL_CRC(ch)`; any mismatch quarantines the channel and raises `model_integrity_error`. Validated active 32-bit CRC-32 is reported directly in `last_result_model_id`.
- **133-Byte `healthcare.telemetry.v1` Binary Telemetry (UART2 `B24`, 115200 8N1, 10 Hz / 100 ms):**
  - Frame: 4-byte prefix `C3 3C 01 80` + 128-byte little-endian payload + 1-byte XOR of first 132 bytes = **133 bytes** (schema SHA-256 `211bd59c74f2599739c1d9234ca1fecf001f9d77bd0e7d7d8c22d308e6ae3a82` in `verification/hil/telemetry_schema.json`).
  - Payload summary: `[0..15]` `telemetry_sequence (u32)`, `timestamp_ms (u32)`, `cycle_tick (u64)`; `[16..23]` `health_state`, `source_valid/stale/error` (`bit4..0 = {EEG, ECG, EMG, SpO2, Temp}`), `mode_replay`, `warmup_count`, `decision_valid`, readiness flags `{ai_model_ready, boot_run_enable, ddr_calib_sys}`; `[24..83]` per-channel `accepted/drop/flush/occupancy/high_water (15×u32)`; `[84..103]` `last_result_{frame_id, epoch, model_id (CRC-32), timestamp_ms}`, `last_result_channel`, `{eeg,ecg,emg}_class_core`; `[104..123]` `{spi,uart,vitals}_protocol_error_count`, `mode_epoch`, `total_flushed_samples`; `[124..127]` `final_class`, `triggered_sensors`, `confidence`, and fault byte 127 `{0, model_integrity, cnn_invalid_class, invalid_code, vitals_invalid, overflow, cnn_timeout, ddr_bridge}`.
- **Interactive USB-UART1 CLI (`P15/N16`, 115200 8N1, `OSCR=14/DIV=31`, `cli.c`):**

| Command | Action |
|---|---|
| `help` | List available CLI commands |
| `status` | Print `BUILD_ID`, `TICK_MS`, `HEALTH`, `CLASS`, `CONF`, `MARGIN%`, `DVAL`, per-channel classes, vitals, `MASK[V,S,E,F]`, telemetry `SEQ` |
| `logits` | Print latest 6 signed INT8 logits and top-2 margin `%` for EEG, ECG, and EMG |
| `crc` | Print validated boot model IEEE CRC-32s (`EEG/ECG/EMG`) and last hardware active tile CRC-32 |
| `mode live\|norm\|abn\|crit` | Switch cleanly between live serial acquisition (`0`, clearing `hw_replay_case`) and on-chip replay cases (`1=norm`, `2=abn`, `3=crit`) |
| `reset` | Trigger synchronous fabric soft-reset (`SYS_CTRL[4]`) and clear fusion epoch |

```bash
# Build RV32IMAC ELF + itcm0..3 + host co-sim library (-Wall -Wextra -Werror)
make -C firmware/ae350 clean all

# Run firmware unit & mock-APB3 test suite (6/6 PASS)
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -v firmware/ae350/tests/
```

---

## 5. Real PhysioNet ML Pipeline, Bit-Exact STFT/TinyCNN-v2, Robustness & `BMEDWGT1` v3

### 5.1 Real Patient-Disjoint PhysioNet Cohorts (`ml/datasets/fetch_real_datasets.py`)

All three modalities are fetched directly from open-access PhysioNet repositories, resampled to the exact FPGA sensor rates, constrained to the 12-bit signed SPI envelope (`[-2048, 2047]`), converted via the bit-exact `stft64-corrected-v2` golden model (`stft_fingerprint = 8c87cf82458f4d76...`), and verified **zero-patient-leakage** (`train ∩ val = train ∩ test = val ∩ test = ∅` on `*_pid.npy`). Raw `.npy`/`.npz` caches stay out of Git via `ml/data/.gitignore`.

| Modality | PhysioNet Source & License | Sampling & Window (`2,048 int16`) | Subjects (`tr / va / te`, 0 Leakage) | Windows (`tr / va / te`) | Ordered Classes |
|---|---|---|---|---|---|
| **ECG** | `ptb-xl` v1.0.3 (Lead II, official `strat_fold` 1–8/9/10), **CC BY 4.0** | 500 Hz native (4.096 s) | **2,742** (`1,877 / 434 / 431`) | `3,778 / 886 / 868` | `0:NORM`, `1:MI`, `2:STTC`, `3:CD`, `4:HYP`, `5:RESERVED` (`logit[5]=-127`, 0 preds) |
| **EEG** | `eegmmidb` v1.0.0 (`Cz..`, 160→256 Hz `resample_poly(8,5)`), **ODC-By v1.0** | 256 Hz (8.000 s) | **30** clean (`20 / 5 / 5`) | `1,680 / 210 / 210` | `0:EyesOpen`, `1:EyesClosed`, `2:FistExec`, `3:FistImag`, `4:FeetExec`, `5:FeetImag` |
| **EMG** | `grabmyo` v1.1.0 (Session 1, bipolar `F1-F9`, 2048→1000 Hz `resample_poly(125,256)`), **CC BY 4.0** | 1,000 Hz (2.048 s) | **43** (`30 / 6 / 7`) | `720 / 144 / 168` | `0:WristExt`, `1:WristFlex`, `2:Supination`, `3:Pronation`, `4:HandOpen`, `5:HandClose` |

### 5.2 Bit-Exact `stft64-corrected-v2` & `TinyCNN-v2` Hardware Contract

1. **STFT (`ml/preprocess/stft_transform.py` ↔ `rtl/dsp/stft_top.v`):**
   - 2,048 signed INT16 samples → 32 non-overlapping 64-sample hops → Hamming window Q0.8 (`>>> 8`) → 64-point radix-2 DIT FFT (bit-reversed input, Q1.14 signed twiddle LE32 `{im[15:0], re[15:0]}`, full-width complex multiply `[45:14]`, signed32 wrap before `>>> 1` per stage) → bins `0..31` alpha-max magnitude `m = (max(|re|,|im|) + (min(|re|,|im|) >> 1)) & 0xffffffff` → per-row power-of-2 shift `s ∈ [0..25]` (smallest `s` with `max_bin <= (127 << s)`) → `min(127, m >> s)` emitted as 1,024 bytes (`index = time_row * 32 + freq_bin`).
2. **TinyCNN-v2 (`ml/common/cnn_reference.py` ↔ `rtl/ai/cnn_engine.v`):**
   - Exact signed `INT8 × UINT8 → INT32` MAC + `INT32` bias (**zero 16-bit product wrap**), dynamic 4-bit arithmetic right shift `0..15` per layer, ReLU clamp `[0, 127]` (`FC` clamp `[-127, 127]`), and lowest-index argmax tie-break. Executed on **1 DSP (`MULTADDALU12X12`)** with **2 ping-pong `sdp_ram` BSRAMs (`2048×8`)** in **127,337 cycles (2.547 ms @ 50 MHz)**.

| Stage | Operation | Output Shape | Weights | Biases (`int32`) | Activation / Notes |
|---|---|---|---:|---:|---|
| 1 | **Conv1** `3×3`, `1→8`, pad=1 + ReLU + **MaxPool1** `2×2` (fused) | `16×16×8` | 72 B | 8 | Dynamic `shift_c1` (`0..15`), clamp `[0, 127]` |
| 2 | **DW2** `3×3`, `8→8`, groups=8, pad=1 + ReLU | `16×16×8` | 72 B | 8 | Dynamic `shift_dw2` (`0..15`), clamp `[0, 127]` |
| 3 | **PW2** `1×1`, `8→16` + ReLU + **MaxPool2** `2×2` (fused) | `8×8×16` | 128 B | 16 | Dynamic `shift_pw2` (`0..15`), clamp `[0, 127]` |
| 4 | **Dual Time-Only Freq-Preserving Pool** (4 freq bands `b=0..3`) | `128` (`u8`) | — | — | `feat[0..63] = max`, `feat[64..127] = sum >> 4` over `t=0..7, df=0..1` |
| 5 | **FC** `128→6` + Argmax | `6` (`i8`) | 768 B | 6 | Dynamic `shift_fc` (`0..15`), clamp `[-127, 127]`, tie → lowest index |

### 5.3 Verified 3-Seed Real PhysioNet INT8 Benchmark (`ml/reports/real_physionet_report.json`)

Trained across **3 independent seeds** (`20260609`, `20260713`, `20261226`) with class-weighted cross-entropy, spectrogram augmentation (±2 hop shift, 0.85–1.15× gain jitter, proportional noise, light time mask), `Conv+BN` → exact BN fold (`< 1e-6`) → QAT → validation percentile + ±1 shift search → auto-temperature Hardware-STE; deployed checkpoint chosen strictly by **validation Macro-F1** (zero test peeking):

| Modality (Chance) | Float Test Acc (3-Seed) | **INT8 Test Acc (3-Seed mean±std)** | **INT8 Macro-F1 (3-Seed mean±std)** | Val-Selected Deployed Seed | **Deployed INT8 Test Acc (95% Wilson CI)** | Deployed Macro-F1 / BalAcc | Shifts `(c1,dw2,pw2,fc)` |
|---|---:|---:|---:|---:|---:|---:|---|
| **ECG** (5 cls, 20.0%) | `45.66 ± 0.40%` | **`44.24 ± 1.42%`** | **`39.66 ± 1.33%`** | `20260713` (`val_f1=45.54%`) | **`44.82%`** `[41.54, 48.14]%` (`n=868`) | `39.52% / 40.06%` | `(6, 5, 7, 8)` |
| **EEG** (6 cls, 16.7%) | `25.56 ± 1.98%` | **`23.33 ± 1.26%`** | **`22.06 ± 2.47%`** | `20260609` (`val_f1=29.92%`) | **`23.81%`** `[18.55, 30.01]%` (`n=210`) | `23.19% / 23.81%` | `(7, 5, 6, 6)` |
| **EMG** (6 cls, 16.7%) | `30.75 ± 2.41%` | **`30.16 ± 3.28%`** | **`30.22 ± 3.49%`** | `20260609` (`val_f1=42.10%`) | **`28.57%`** `[22.28, 35.82]%` (`n=168`) | `28.74% / 28.57%` | `(7, 7, 7, 8)` |

> **Honest Real-World vs. Synthetic Reference Note:** Single-channel, short-window (`2,048` samples), patient-disjoint classification under a locked **1,040-weight / 2,048-byte / 1-DSP** hardware budget is genuinely challenging (all active classes achieve non-zero recall with `0` reserved-slot predictions; float→INT8 quantization drop is only `0.6–2.2 pp`). For controlled regression reference, the prior synthetic benchmark (seed `20260609`, 900 windows/modality) is archived in `ml/reports/synthetic_benchmark_report.json`: EEG **99.22%** (`0.9922` F1), ECG **99.78%** (`0.9978` F1, VPC `100.0%`), EMG **100.00%** (`1.0000` F1).

### 5.4 Robustness, Sensor-Fault & OOD Abstention (`ml/reports/robustness_report.json`)

Evaluated via `ml/training/evaluate_robustness.py` on deployed INT8 tiles across additive noise, baseline drift, ADC clipping, gain shifts, sensor faults (flatline/DC), white-noise OOD, and cross-modality OOD:

| Modality | Clean INT8 Acc | AWGN `20 / 10 / 5 / 0 dB` | `0.3 Hz` Wander `0.5σ / 1.0σ` | 12-bit Clip `2× / 3×` | Gain `0.5 / 0.75 / 1.5 / 2.0×` | Raw 1-Sided Margin OOD AUROC (Noise / Cross) | **2-Sided Margin + AC-Energy Guard AUROC (Noise / Cross)** | Guard FAR / Flatline-DC Reject |
|---|---:|---|---|---|---|---|---|---|
| **ECG** | `44.82%` | `24.9 / 17.3 / 19.4 / 23.3%` | `40.3 / 32.6%` | `39.5 / 32.8%` | `39.4 / 43.7 / 42.3 / 39.5%` | `0.0377 / 0.0473` *(ReLU overconf.)* | **`1.0000 / 0.9999`** | **`0.000`** / **100%** |
| **EEG** | `23.81%` | `20.5 / 19.1 / 17.1 / 17.6%` | `23.8 / 16.7%` | `21.0 / 25.2%` | `21.0 / 22.9 / 20.5 / 21.0%` | `0.7619 / 0.5821` | **`1.0000 / 0.9444`** | **`0.000`** / **100%** |
| **EMG** | `28.57%` | `30.4 / 30.4 / 25.6 / 22.6%` | `27.4 / 26.2%` | `33.9 / 29.8%` | `18.5 / 29.2 / 30.4 / 33.9%` | `0.0158 / 0.4218` *(ReLU overconf.)* | **`0.9903 / 0.9383`** | **`0.000`** / **100%** |

- **Key Scientific Finding:** Raw one-sided INT8 `top1 − top2` margin fails on ECG (`0.0377`) and EMG (`0.0158`) under white-noise OOD because broadband noise excites all 32 STFT bins and triggers classic ReLU overconfidence, while static bias terms produce non-zero margins on flatline/DC faults. Pairing validation-calibrated **two-sided INT8 margin bounds `[p2.5, p97.5]`** with **spectral AC-energy bounds `[p2, p98]`** requires **zero RTL changes** and achieves `0.990–1.000` noise AUROC, `0.938–1.000` cross-modality AUROC, `0.000` false-accept rate, and `100%` flatline/DC fault rejection across all three modalities.

### 5.5 Locked 2,048-Byte Weight Tile & `BMEDWGT1` v3 Cryptographic Boot ROM

| Tile Byte Offset | Field | Size | Layout |
|---|---|---:|---|
| `0..71` | `conv1_w` | 72 B | `int8[8][3][3]` |
| `72..143` | `dw2_w` | 72 B | `int8[8][3][3]` |
| `144..271` | `pw2_w` | 128 B | `int8[16][8]` |
| `272..1039` | `fc_w` | 768 B | `int8[6][128]` |
| `1040..1191` | Biases (`conv1/dw2/pw2/fc`) | 152 B | 38 × `int32` little-endian (`8 + 8 + 16 + 6`) |
| `1192..1195` | Dynamic shifts | 4 B | `uint8` `{shift_c1, shift_dw2, shift_pw2, shift_fc}` (`0..15`) |
| `1196..2047` | Zero padding | 852 B | Must be `0x00` (enforced by decoder & CRC-32) |

**`BMEDWGT1` v3 Boot Container (`ml/quantization/pack_weight_image.py` → `ml/weights/biomed_weights_manifest.json`):** `MAGIC="BMEDWGT1"`, `VERSION=3`, `entry_count=6`, `image_len=7,202 B` (`image_sha256=611812f3dbc0afc9...`, `payload_crc32=0xdb9d4e8b`), padded to an **8,192 B (8 KB)** boot ROM (`rom_sha256=4cfc29f37f70b1f4...`) stored canonically at `rtl/roms/biomed_weights.hex`. Each model entry embeds `dataset_source="real_physionet"`, `patient_disjoint_verified=true`, and all 9 `raw_split_sha256` digests (`train/val/test × x/y/pid`) inside `model_id`:

| Entry | Kind | Flash Offset | DDR Byte Addr | Size | IEEE CRC-32 | Model ID Prefix |
|---|---|---:|---:|---:|---|---|
| `eeg_cnn` | `cnn` | `0x0200` | `0x00000` | 2,048 B | `0x307494a8` | `4f635643f9fb3057...` |
| `ecg_cnn` | `cnn` | `0x0A00` | `0x01000` | 2,048 B | `0xf67609ac` | `5192eb6679e52ea6...` |
| `emg_cnn` | `cnn` | `0x1200` | `0x02000` | 2,048 B | `0xed010c53` | `f622d03a7d894e52...` |
| `hamming` | `stft` | `0x1A00` | `0x10000` | 64 B | `0x235b7941` | STFT local ROM verified |
| `twiddle` | `stft` | `0x1B00` | `0x11000` | 128 B (32×LE32) | `0xca9aaaa6` | STFT local ROM verified |
| `image_meta` | `descriptor` | `0x1C00` | `0x12000` | 34 B (`biomed-weight-payload-v3-tinycnn2\n`) | `0xf1da3cca` | Descriptor |

```bash
# Reproduce real PhysioNet fetch, training, quantization, robustness, packing & replay ROMs
python3 ml/datasets/fetch_real_datasets.py --out ml/data/real
python3 ml/training/train.py --dataset real --device auto --pretrain-epochs 60 --qat-epochs 25
python3 ml/quantization/export_weights.py --dataset real
python3 ml/training/hardware_finetune.py --dataset real --device auto --epochs 45
python3 ml/training/inference.py --dataset real --modalities all --split test
python3 ml/training/evaluate_robustness.py --dataset real
python3 ml/quantization/pack_weight_image.py --check
python3 ml/datasets/extract_sample.py --dataset real

# Run ML, reproducibility & weight-packing tests (59 passed; +5 PyTorch tests when torch installed)
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -v ml/tests/
```

---

## 6. Gemini Carbon (High) — 9 RTL/Firmware Bugfixes & Gowin V1.9.12.03 Pro Dock PPA

### 6.1 Nine Real Bugs Found, Fixed & Verified

1. **CLI Replay Mode Off-By-One & S1 Live-Override (`firmware/ae350/cli.c`, `main.c`, `rtl/top/healthcare_soc_top.v`):** Fixed `cli.c` passing `0/1/2` instead of `1/2/3` for `mode norm/abn/crit`, cleared `hw_replay_case <= 2'd0` on `sw_soft_reset_pulse || sw_mode_override`, and pulsed `SW_MODE_OVERRIDE` (`REPLAY_CASE=0`) on `mode live`.
2. **Hardware Fallback Telemetry Coherency Tear (`rtl/top/healthcare_soc_top.v`):** Replaced unregistered combinational `disp_*` signals in `telemetry_snapshot` with registered `disp_*_r` fields aligned to `display_sample`.
3. **APB3 Weight-Window Hazard & Zero-Strobe Corruption (`rtl/soc/biomed_ai_subsystem.v`, `rtl/memory/weight_cache.v`):** Guarded `apb_wgt_we` (`!sw_auto_sched_en && !ai_busy && !prefetch_busy && (|apb_pstrb)`), gated `apb_wgt_re` (`!wgt_rd_en`), and added `apb_we_safe`/`apb_re_safe` in `weight_cache.v`.
4. **Stale `ACCEL_STAT_DONE`, Spurious IRQ, Abort Deadlock & Model-ID (`rtl/soc/biomed_ai_subsystem.v`, `firmware/ae350/main.c`):** Cleared `sw_accel_done` on `flush_w` and rejected starts, gated `irq_events_w[0] = commit_event`, added fail-closed scheduler abort/error recovery in `main.c`, and populated `last_result_model_id` with the active 32-bit model CRC-32.
5. **Sticky `VITALS_RAW` Defeating 3,000 ms Sensor Disconnect Timeout (`rtl/soc/biomed_ai_subsystem.v`):** Qualified `vitals_raw_word[17:16]` with `!source_stale_out[1:0]` and cleared `vitals_updated_seen` when stale so AE350 enters fail-closed `HEALTH_STALE` on I²C disconnect.
6. **16-Bit `MODE_EPOCH` Wrap-to-Zero, Missing Flush Counters & Init LEDs (`firmware/ae350/app.h`, `main.c`):** Added modular `uint16_t last_hw_epoch` delta tracking (`0xFFFF → 0x0000`), saturating `ch_flush[0..2]` counters on mode flushes & `QSTAT_DISCONTINUITY`, and immediate `update_leds()` in `fw_init()`.
7. **Illegible Black-on-Dark-Gray OSD Text When `!full_valid` (`rtl/display/osd_overlay.v`):** Switched foreground contrast check to `class_idx == IDX_ABNORMAL` / `conf_idx == IDX_ABNORMAL` so warmup/stale/fault banners remain high-contrast.
8. **Undebounced Mechanical Buttons S2 & S3 (`rtl/top/healthcare_soc_top.v`):** Added matching 16-bit (`65,535`-cycle) debounce filters (`btn2_stable`, `btn3_stable`) alongside S1 (`case_next_n`).
9. **AE350 `ATCUART100` / `ATCWDT200` / CLI `INT32_MIN` UB (`firmware/ae350/uart.c`, `wdt.c`, `cli.c`):** Cleared `LCR.DLAB` before writing `IER`, tuned `OSCR=14, DIV=31` (`+0.0064%` baud error at 50 MHz/115200 vs `+0.47%`), avoided u32 overflow and blind `THR` writes, cleared sticky W1C WDT status cleanly, and eliminated signed-negation UB on `INT32_MIN`.

### 6.2 Final Gowin V1.9.12.03 Pro Dock PPA & STA Comparison (`GW5AST-LV138FPG676AC1/I0` Dev B)

Built identically via **Gowin IDE GUI** (open `fpga/healthcare_soc.gprj` directly and run Synthesis + PnR out-of-the-box with bundled `rtl/ip/ae350/` IP, portable `ITCM_INIT_PATH`, and tracked `fpga/impl/healthcare_soc_process_config.json`) or CLI (`GOWIN_RUN_STAGE=all ./fpga/scripts/build_gowin.sh`) on frozen real-PhysioNet `rtl/roms/` (`EX3988=0`, `IF0007=0`, `IF0005=0`, `EX3791=0`, 0 Non-Actived SDC constraints):

| Metric | Baseline (`gowin_pro_v2`) | Final Optimized (`gowin_pro_final`) | Delta / Engineering Impact |
|---|---|---|---|
| **`pixel_clk` Fmax** (`74.25 MHz`) | `80.299 MHz` (Lvl 12, WNS `+1.015 ns`) | **`98.421 MHz`** (`> +3.30 ns` margin) | **+18.122 MHz (+22.6%)** — `class_name8` & BCD off `hcount`, flat LUTs, mod-2048 `read_age` |
| **`ddr_clk_out` Fmax** (`100 MHz`) | `176.946 MHz` (Lvl 3) | **`199.325 MHz`** (Lvl 3) | **+22.379 MHz (+12.6%)** — buffered `ui_local_rst_n` (`syn_maxfan=32`) |
| **`apb_pclk` Depth & Fmax** (`50 MHz`) | `52.957 MHz` (**Logic Level 14**, `+1.117 ns`) | **`50.707 MHz` (Logic Level 9, `+0.279 ns`)** | **−5 Logic Levels (−35.7%: 14 → 9)** — 2-level LUT4 epoch XOR tree, buffered `commit_event`/`sys_local_rst_n`, `TNS=0.000` |
| **`clk` / `clk_ddr` Fmax** | `215.332 / 2240.143 MHz` | **`198.857 / 2240.143 MHz`** | **4.0× / 5.6×** constraint margin |
| **STA Violations (All 8 Clocks)** | 0 Setup / 0 Hold / 0 Rec / 0 Rem / 0 MPW | **0 Setup / 0 Hold (`+0.126 ns`) / 0 Rec (`+2.183 ns`) / 0 Rem (`+0.277 ns`) / 0 MPW (`+2.123 ns`), `TNS=0.000`** | **100% clean timing closure** across `64,841` endpoints (`68,386` paths) |
| **Logic (LUT + ALU)** | `20,294 / 138,240` (`15%`) | **`19,640 / 138,240` (`15%`)** | **−654 Logic cells (−3.2%)** |
| **Registers (FFs / Latches)** | `19,096 / 139,140` (`14%`, 0 latch) | **`18,577 / 139,140` (`14%`, 0 latch)** | **−519 Flip-Flops (−2.7%)**, **`0` Latches** |
| **CLS Slices** | `18,309 / 69,120` (`27%`) | **`17,701 / 69,120` (`26%`)** | **−608 CLSs (−3.3%, −1% total device)** |
| **BSRAM / DSP / PLL / AE350** | `175 [52%]` / `11.5 [4%]` / `3 [25%]` / `1/1` | **`175 [52%]` / `11.5 [4%]` / `3 [25%]` / `1/1`** | TinyCNN-v2 = **1 DSP**, STFT = **5 DSPs**; **44 fabric BSRAMs demand-gated (`CE/CEB`)** |
| **Global Clocks (`PRIMARY` / `LW`)** | `PRIMARY` `5/8` (`63%`), `LW` `6/8` (`75%`) | **`PRIMARY` `5/8` (`63%`), `LW` `3/8` (`38%`)** | **−3 `LW` Global Spines (−50%)** — only `sys_rst_n`, `pixel_rst_n`, `ddr_rst_native` on `LW` |
| **Vectorless Power (`healthcare.power.html`)** | `594.582 mW` (Dyn `498.114`, Logic `10.568`) | **`594.379 mW`** (Dyn `497.911`, Logic `10.363`) | **44 fabric BSRAMs** switched from `CE/CEB=VCC` to real demand gating (`12` FIFO, `24` replay ROM, `4` boot ROM, `3` waveform `−79.3%`, `1` font ROM) |
| **Bitstream (`.fs` & SHA-256)** | `40,670,981 B` (`e0144d7f...`) | **`40,925,445 B` (`39.03 MiB`)** | SHA-256: `c4367b1cdde0bb19a62ce854da43d69f20acffa7740b0e470bc5dba464b54035` |

---

## 7. Verification Suite (`pyuvm`, Mutation Gate, Toggle Coverage & Formal BMC)

### 7.1 Verification Signoff Matrix

| Verification Suite | Tool / Config | Result | Details |
|---|---|---|---|
| **`pyuvm` UVM Regression** | Verilator 5.050 + `pyuvm` + SVA | **5 / 5 PASS** | `uvm_apb_ral` (`ASSERT=1`, `5,265` APB txns, 33 CSRs, 4×2KB PSTRB/CRC32 tiles), `uvm_biomed_soc` (`ASSERT=1`, `SEED=1,2,3`, 12 bit-exact inferences + 768 variable-latency DDR3 beats/seed), `uvm_serial_protocols` (`spi=31, uart_rx=35, uart_tx=5, i2c=24`), `unbiased_real_parity` (`ASSERT=1`, **36/36** bit-exact real PhysioNet test vectors) |
| **Passive-Monitor Functional Coverage** | `BiomedCoverageCollector` (`uvm_subscriber`) | **75 / 75 (100.0%)** | Zero imperative `cover()` calls (`8,104` sampled monitor txns): Single **23/23**, Cross **42/42** (`modality×ddr_latency 9/9`, `modality×queue_occupancy 9/9`, `apb_op×csr_block 12/12`, `serial_proto×fault_type 12/12`), Transition **10/10** (`severity 3/3`, `apb_sched_handoff 2/2`, `ddr_burst_state 5/5`) |
| **Executable RTL Mutation Sanity Gate** | `make -C verification mutation_gate` | **6 / 6 KILLED (100.0%)** | `weight_boot_crc_bypass`, `cnn_shift_off_by_one`, `cnn_argmax_tie_invert`, `decision_tie_high_invert`, `apb_build_id_corrupt`, `queue_overflow_drop_suppress` (`0` survived, `0` build errors, `rtl/` SHA-256 untouched) |
| **Core RTL Line + Toggle Coverage** | Verilator `--coverage-line --coverage-toggle` | **95.88% Line · 69.81% Toggle** | Across 16 instrumented suites + SVA: **791/825** Line, **17,727/25,392** Toggle (`cnn_engine.v` 99.33%/97.09%, `fft_radix2_64.v` 98.17%/100.00%, `decision_layer.v` 96.55%/100.00%, `weight_cache.v` 100.00%/100.00%) |
| **Core, Integration, Display & SVA Suites** | Verilator + cocotb + Icarus | **23 / 23 Post-PPA PASS** | Full core+completion: **41/41** Verilator, **28/28** Icarus, **11/11** Verilator SVA bind suites, **12/12** `-Wall` lint PASS |
| **AE350 C-Firmware ↔ RTL APB3 Co-Sim** | `ae350_cosim` (Verilator + `libae350_fw`) | **PASS (1 / 1)** | **19,446** live APB3 txns (`0` SLVERR), 7 frames / 384 DDR3 beats + cache-hit, bit-exact 6×INT8 logits, 8 OSD commits, UART1 CLI + 8 decoded 133 B UART2 packets |
| **Formal Bounded Proofs (BMC)** | SymbiYosys + Yosys + Z3 (`REQUIRE_FORMAL=1`) | **9/9 Props · 8/8 PASS** | **162/162** elaborated assertions proven, **37/37** reachability covers reached (`threshold_proc`, `decision_layer`, `cdc_bus_handshake`, `acq_queue`, `ddr_adapter_dynamic32`, `ddr_prefetch_dynamic`, `scheduler_safety`, `scheduler_liveness`) |
| **Config / Clock / CDC / Pytest Gates** | Python preflight & pytest suites | **338 / 338 PASS** | `check_configuration.py` (38 sources, 10 ROMs), `run_clock_profile.py` (`74.25 MHz / 60.0 Hz / 0.0% err`), `audit_cdc_inventory.py --self-test` (28 checks, 6 neg tests, 36 crossings), ML **59** (+5 torch) + HIL **145** + AE350 FW **6** + Release **128** |

### 7.2 Exact Reproduction Commands

Every runner writes into a fresh output directory (`RUN_ROOT` / `GOWIN_BUILD_ROOT`) and refuses to overwrite prior evidence.

```bash
# 1. Preflight, ROM provenance, clock & CDC structural audits
PYTHONDONTWRITEBYTECODE=1 python3 ml/quantization/pack_weight_image.py --check
PYTHONDONTWRITEBYTECODE=1 python3 verification/scripts/check_configuration.py
PYTHONDONTWRITEBYTECODE=1 python3 verification/scripts/run_clock_profile.py --out /tmp/hc_clock_profile
PYTHONDONTWRITEBYTECODE=1 python3 verification/scripts/audit_cdc_inventory.py --self-test --output /tmp/hc_cdc_audit.json

# 2. Software, HIL, AE350 firmware, release contract & ESP32-S3 host checks
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -o cache_dir=/tmp/hc_pytest \
  ml/tests/ verification/hil/tests/ firmware/ae350/tests/ verification/tests/release/
PYTHONDONTWRITEBYTECODE=1 python3 firmware/esp32_stimulus/run_checks.py --out /tmp/hc_esp32_checks

# 3. RTL lint, cocotb, AE350 co-sim, SVA, pyuvm, mutation gate, toggle cov & formal BMC
export RUN_ROOT="/tmp/hc_dv_$(date -u +%Y%m%dT%H%M%S)"
make -C verification lint RUN_ROOT="$RUN_ROOT"
make -C verification regression SIM=verilator WAVES=0 RUN_ROOT="$RUN_ROOT"
make -C verification regression SIM=icarus WAVES=0 RUN_ROOT="$RUN_ROOT"
make -C verification run_test DUT=ae350_cosim SIM=verilator WAVES=0 RUN_ROOT="$RUN_ROOT"
make -C verification assertions RUN_ROOT="$RUN_ROOT"
make -C verification uvm_regression RUN_ROOT="$RUN_ROOT"
make -C verification mutation_gate RUN_ROOT="$RUN_ROOT"
make -C verification coverage_toggle RUN_ROOT="$RUN_ROOT"
make -C verification formal REQUIRE_FORMAL=1 RUN_ROOT="$RUN_ROOT"

# 4. Final-top native Verilator C++ campaign
python3 verification/tests/native/run_native_top.py \
  --root "$PWD" --out "$RUN_ROOT/native_accel" --profile accelerated --seed 1 --provisional

# 5. Reproducible Gowin V1.9.12.03 Pro Dock FPGA flow (CLI or open fpga/healthcare_soc.gprj directly in Gowin IDE GUI)
make -C firmware/ae350 all
GOWIN_BUILD_ROOT="/tmp/hc_gowin_$(date -u +%Y%m%dT%H%M%S)" GOWIN_RUN_STAGE=all ./fpga/scripts/build_gowin.sh
```

---

## 8. ESP32-S3 External Stimulus Firmware & Physical L3 HIL Protocol

### 8.1 PMOD1 (`J24`) Wiring & Wire Protocols (`firmware/esp32_stimulus/`)

The ESP32-S3 continuous stimulus node streams all 6,144-sample held-out real PhysioNet EEG/ECG/EMG replay ROMs (`eegmmidb_S026/S006`, `ptbxl_14375/12255/13652`, `grabmyo_participant8/34/20`; `0` SPI clip candidates) at **256 / 500 / 1,000 Hz** plus SpO₂ (98%) and Temp (`72` = 36.0 °C) at **1 Hz** using a **64-bit monotonic `esp_timer_get_time()`** rational deadline scheduler (zero cumulative drift, fail-closed fault latch).

| ESP32-S3 GPIO | Direction & Signal | Pro Dock `J24` Pin | FPGA Pad | Protocol Contract |
|---:|---|---:|---|---|
| `GPIO 4` | `CS` → `spi_cs_n` | 11 | `C24` | **SPI Mode 0**, 500 kHz (FPGA envelope ≤1 MHz), MSB-first, 16-bit/CS: `{type[3:0], adc[11:0]}` |
| `GPIO 5` | `SCK` → `spi_sck` | 9 | `E25` | `type=0x0` EEG, `type=0x8` ECG; `adc = sample + 2048` (`-2048..2047`, no clipping) |
| `GPIO 6` | `MOSI` → `spi_mosi` | 7 | `L17` | CS setup/hold 2 µs; values outside 12-bit signed stop run (`spi_clip_candidates`) |
| `GPIO 7` | `TX` → `uart_rx_emg` | 5 | `H14` | **UART 115200 8N1**: 4 bytes `0xAA, hi, lo, (hi XOR lo)` (signed INT16 EMG, ~347.2 µs/frame) |
| `GPIO 8` | `RX` ← `uart_tx_debug` | 12 | `B24` | Optional 133 B `healthcare.telemetry.v1` capture into JSONL/binary USB logs |
| `GPIO 9` | `SDA` ↔ `i2c_sda` | 10 | `D25` | **I²C 100 kHz**, 7-bit addr `0x48` (`0x90` write), single-byte writes: reg `0x00`=SpO₂, `0x01`=Temp×2 |
| `GPIO 10` | `SCL` → `i2c_scl` | 8 | `L18` | **External 3.3V pull-ups required on SDA/SCL** (`J24` has no on-board pull-ups) |
| `GND` | Common reference | 3 or 4 | `GND` | **Separate USB power + common GND only — do NOT bridge 3.3V rails, never use PMOD0 or 1.5V DDR pins** |

```bash
# Sync embedded samples.h from rtl/roms/replay_{eeg,ecg,emg}.hex (or --check)
python3 firmware/esp32_stimulus/generate_samples.py --check

# Run all 6 host C++/Python verification checks (fresh output dir required)
python3 firmware/esp32_stimulus/run_checks.py --out /tmp/esp32_host_check

# Compile real ESP32-S3 firmware (arduino-cli 1.5.1, esp32:esp32 3.3.11)
# Verified: Flash 376,282 B (28%) / RAM 28,560 B (8%), 0 warnings, 0 errors
arduino-cli compile \
  --fqbn 'esp32:esp32:esp32s3:USBMode=hwcdc,CDCOnBoot=cdc,CPUFreq=240' \
  --warnings all firmware/esp32_stimulus/stimulus_node
```

### 8.2 Offline HIL Verification Toolkit (`verification/hil/`) & Physical L3 Checklist

All offline HIL tools are tested (**145/145 pytest PASS**) and aligned to 2,048-byte `TinyCNN-v2` tiles and `BMEDWGT1` v3 CRC-32 `model_id` tags (`zlib.crc32(tile) & 0xFFFFFFFF`). Every tool enforces `l3_signoff = false` and never promotes simulations or fixtures to physical board measurements.

```bash
python3 -m verification.hil.wire samples.csv stimulus.json
python3 -m verification.hil.oracle stimulus.json \
  --eeg-weights ml/weights/eeg_weights.hex --ecg-weights ml/weights/ecg_weights.hex \
  --emg-weights ml/weights/emg_weights.hex --hamming rtl/roms/hamming_coeff_rom.hex \
  --twiddle rtl/roms/fft_twiddle_rom.hex --source-snapshot-sha256 "$SOURCE_SNAPSHOT_SHA256" --out oracle.json
python3 -m verification.hil.compare oracle.json board_capture.json --out board_compare.json
python3 -m verification.hil.telemetry uart_capture.bin \
  --schema verification/hil/telemetry_schema.json --evidence-kind BOARD_CAPTURE \
  --out decoded.jsonl --summary decode_summary.json
python3 -m verification.hil.reset_journal summary campaign/reset.sqlite \
  --campaign-id RUN_ID --board-id BOARD_SERIAL --evidence-kind BOARD_CAPTURE
python3 -m verification.hil.measurements {latency|power|soak|boots} input.json --out result.json
```

**Physical L3 Hardware Bring-Up Checklist (`BLOCKED` — pending physical board):**
- **H01–H03:** Complete `verification/hil/board_profile_template.json`, capture Gowin Programmer JTAG log + `healthcare.fs` SHA-256, and verify physical 32-bit DDR3 calibration + 3×2 KB readback.
- **H04–H06:** Stream ESP32-S3 over PMOD1 `J24` and match against `oracle.json` via LA + GAO, confirm physical 720p60 DVI monitor lock + OSD HUD, and verify live fault/disconnect recovery.
- **H07–H08:** Record calibrated rail/board `V×I` power and endpoint latency (never substituting vectorless Gowin power estimates), 20 true power-cycled cold boots (`verification/hil/cold_boot_roster_template.csv`), and continuous **≥8-hour** nominal-rate soak logged against the persistent SQLite host reset journal.

---

## 9. Transparent Remaining Physical-Hardware & Clinical Scope

1. **Physical L3 Board Bring-Up (`BLOCKED` — hardware not attached):** Physical Tang Mega 138K Pro Dock + ESP32-S3 wiring, JTAG programming, physical 32-bit DDR3 calibration/readback, live PMOD1 capture vs. oracle, physical DVI monitor verification, calibrated rail power/latency measurements, 20 true power-cycled cold boots, ≥8-hour soak, and persistent POR reset tracking.
2. **Biomedical Analog Front-End (AFE) & Patient Safety:** Current ingress is digital SPI/UART/I²C; patient electrodes, instrumentation amplifiers, galvanic isolation, ESD/EMC protection, and clinical PCB design are outside this repository.
3. **Clinical Accuracy & Regulatory Compliance:** Deployed INT8 weights are evaluated on real patient-disjoint PhysioNet cohorts (`44.82%` ECG / `23.81%` EEG / `28.57%` EMG under 1,040 INT8 weights) strictly as an edge hardware research benchmark. Multi-lead/higher-capacity clinical models, calibrated medical probabilities, prospective trials, and regulatory certification (IEC 62304 / ISO 13485 / FDA / CE) remain future clinical research phases.

---

## License

Original RTL, RV32IMAC firmware, Python ML/HIL tooling, ESP32-S3 stimulus firmware, and verification harnesses are released under the **MIT License** (`LICENSE`). Gowin vendor IP files (`RiscV_AE350_SOC`, `DDR3_Memory_Interface_Top`, `DVI_TX_Top`, PLL/BSRAM primitives) remain subject to Gowin Semiconductor EDA licensing terms.
