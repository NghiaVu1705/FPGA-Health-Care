# FPGA HealthCare System — Edge Multi-Modal `BioTF-MinGRU` + AE350 Heterogeneous Biomedical Monitoring SoC

An edge multi-modal biomedical monitoring System-on-Chip targeting the **Sipeed Tang Mega 138K Pro Dock** (`GW5AST-LV138FPG676AC1/I0`, Device Version B). The design pairs Gowin's hardened **800 MHz RISC-V `AE350_SOC` (RV32IMAC)** with a deterministic FPGA data-plane that acquires **ECG (`250 Hz`, `8.192 s`)**, **EEG (`64 Hz`, `32.0 s` full AASM epoch)**, **4-channel packed EMG (`4×512 @ 500 Hz`, `1.024 s`)**, and **SpO₂ / Temperature (`1 Hz`)**, executes a bit-exact **AC-Log 64-point STFT (`stft64-aclog`)** alongside a unified **8-DSP SIMD INT8 `BioTF-MinGRU`** accelerator (Dual-Branch Raw 1D 1-ch/4-ch Multi-Scale Dilated ResTCN + Q0.7 0-LUT Convex-Shift `Bi-MinGRU` + 2D Spectral CNN with channel-block pooling, **`26,624 B` compact tile**, **`4.932 ms`** 4-ch EMG / **`5.137 ms`** 1-ch ECG & EEG `@ 50 MHz`) backed by **1 GB 32-bit DDR3** (`832` 32-byte beats per tile) and an **`80 KB` `BMEDWGT1 v5`** CRC-32 boot ROM (**`227 / 340` BSRAM = `67%`, `-26` BSRAMs** vs. the prior `253/340` build). Through zero-CDC APB3 registers (`REG_ACCEL_FC1_0..11`, `REG_ACCEL_TILE_MODE`, `REG_RAW_BUF_WIN`), the **AE350 RV32IMAC** executes fixed-point C99 clinical co-processors (ECG Pan-Tompkins RR/HRV + 2-window MLP fusion, EEG CausalRMS + 0-lag Causal GRU / Fixed-Lag `L=4` BiGRU sequence decoding, and EMG `fc1[48]` fast online adaptation via EMA centering, Cosine-Prototype, and closed-form Cholesky Dual-Ridge), enforces a **live 4D / 7-axis on-chip OOD abstention guard**, performs **honest 5-source clinical severity fusion**, emits **10 Hz binary telemetry** plus an interactive **USB-UART CLI**, and renders a real-time **720p60 DVI/HDMI** waveform and OSD HUD.

> **Non-Medical Research & Physical-Hardware Disclaimer**
> This repository is an academic research and engineering prototype. It is **not** a cleared or certified medical device and **must not** be used for clinical diagnosis, patient monitoring, triage, or treatment decisions. Primary INT8 weights and AE350 co-processors are evaluated strictly on **real open-access, patient-disjoint multi-hospital and cross-device clinical cohorts** (`ecg-arrhythmia v1.0.0` + `PTB-XL v1.0.3` + `MIT-BIH NSTDB` + 100% zero-shot AliveCor `CinC 2017`; full `HMC Sleep Staging v1.1` 151/151 + `Sleep-EDF Expanded v1.0.0` 78/78; `GRABMyo v1.1.0` 4-ch + external Myo `EMG-EPN-612`) alongside an archived synthetic regression baseline ([synthetic_benchmark_report.json](ml/reports/synthetic_benchmark_report.json)). Biomedical analog front-ends (AFEs), patient galvanic isolation, prospective clinical validation, regulatory certification, and **physical L3 Tang Mega 138K Pro Dock + ESP32-S3 hardware bring-up** remain outside the verified scope below (`L3 = BLOCKED` until physical hardware is attached).

---

## Key Verified Metrics Snapshot

| Domain | Headline Result | Scope / Evidence Artifact |
|---|---|---|
| **Gowin Pro Dock PnR (`V1.9.12.03`, GUI == CLI)** | **BSRAM `227 / 340` (`67%`, `-26` BSRAMs)** · **CLS `23,611` (`35%`)** · Logic `26,173` (`19%`) · FF `23,000` (`17%`, **0 Latch**) · **DSP `18.5 / 298` (`7%`)** · Power **`668.086 mW`** (`T_j = 33.165 °C`) | `GW5AST-LV138FPG676AC1/I0` Dev B, GUI ([healthcare_soc.gprj](fpga/healthcare_soc.gprj)) == CLI ([build_gowin.sh](fpga/scripts/build_gowin.sh)), **`3,741 / 3,741`** `INIT_RAM` exact match, `.fs` **`41,561,605` B** (GUI `1bdb60d5...`, CLI `0cd315a8...`) |
| **Static Timing Analysis (STA)** | **`69 / 69` SDC Active (`0 Non-Actived`)** · **`TNS = 0.000` on ALL 8 clocks** · Setup **`+0.007 ns`** · Hold **`+0.126 ns`** · Rec **`+4.567 ns`** · Rem **`+0.253 ns`** · MPW **`+2.123 ns`** | `apb_pclk` **`50.016 MHz`**, `pixel_clk` `93.998 MHz`, `ddr_clk_out` `172.416 MHz`, `clk` `232.876 MHz`, `clk_ddr` `2240.143 MHz`; `78,404` paths / `78,261` endpoints; **0** blanket `set_clock_groups` |
| **3-Seed Real Multi-Hospital INT8 + AE350 ML** | **ECG `92.86%`** (`88.14%` F1, `92.81%` AFib Sens; zero-shot **`CinC 2017` AFib AUROC `0.9791` / OOD `0.9255`**) · **EEG `Sleep-EDF-78` `83.35%` / `HMC-151` `76.19%`** (Combined `79.21%`) · **EMG `83.50% → 90.54% [1-trial] → 91.67% [2-trial]`** (strict D1→D2/3 `87.00% → 91.43%`; external **`EMG-EPN-612` `80.59% → 84.39%`**) | `BioTF-MinGRU` (`BMEDWGT1 v5`, `26,624 B` tile, `80 KB` ROM, `4.932 ms` 4-ch EMG / `5.137 ms` 1-ch ECG & EEG `@ 50 MHz`), `313,782` primary windows (`63,275` subjs) + `8,528` CinC17 + `15,000` EPN-612 trials, 0% patient leakage ([real_physionet_report.json](ml/reports/real_physionet_report.json)) |
| **NSTDB Robustness & Live 7-Axis OOD Guard** | Real MIT-BIH NSTDB `bw+ma+em`: **`12 dB: 89.21%`**, **`6 dB: 84.91%`** · **Noise AUROC `1.000` (ECG) / `0.998` (EEG) / `1.000` (EMG)** (`0.0%` FAR) · **100% (`4/4`) flatline/DC/rail rejection** | CSRs `0x0224`/`0x0228` checked vs CRC-protected `0x67F0..0x67FF` (APB `0xE7F0..0xE7FF`) envelope + AE350 ECG SQI ([robustness_report.json](ml/reports/robustness_report.json)) |
| **`pyuvm`, Real Parity, Coverage & Mutation DV** | **`pyuvm` `82 / 82` (`100.0%`)** over `85,205` txns · **Real Parity `90 / 90` (`100.0%`)** · **Mutation `6 / 6` KILLED** · Owned Line **`95.98%`** · Core Line **`96.25%`** / Toggle **`76.94%`** | `verification/env/` (RAL incl. `0x0230..0x0260` + `0x4000..0x5FFF`, `832`-beat DDR3, serial agents); [unbiased_rtl_parity_vectors.npz](ml/reports/unbiased_rtl_parity_vectors.npz) |
| **RTL Sim, SVA, Lint & Formal BMC** | Lint **`12 / 12`** · Icarus **`26 / 26`** · SVA **`11 / 11`** (`43` asserts, `21` covers) · **SymbiYosys Formal `8 / 8`** (**`163` asserts / `37` covers**) · Post-`occ_full_r` fix re-verified | Zero SVA violations, zero `-Wall` lint warnings, zero formal failures (`make -C verification formal REQUIRE_FORMAL=1`) |
| **AE350 FW, Co-Sim, Pytest & ESP32-S3** | AE350 ELF **`63,036 B`** ITCM / **`23,792 B`** DTCM `.bss` (`0` warn, **`13 / 13`** pytest, **100% C-vs-Py parity**) · **Co-Sim `3 / 3`** (Verilator + Icarus) · Pytest **`363 / 363`** (`77` ML + `286` DV/FW) · ESP32-S3 **`6 / 6`** (`0`-warn build) | Honest severity (`ECG AFIB AFL` Critical; EEG Sleep & EMG Gesture Normal) + live `HEALTH_ABSTAIN(8)`; **Physical Board L3 remains BLOCKED** |

---

## 1. Repository layout and hardware guides

| Task | Start here |
|---|---|
| Build the FPGA demo | [Gowin project](fpga/healthcare_soc.gprj) · [Build scripts](fpga/scripts/) |
| Connect sensors and run host checks | [Drivers](firmware/sensors/drivers/) · [Host tools](firmware/sensors/host/) · [Tests](verification/sensors/) |
| Review the two PCBs | [Hardware report](hardware/pcb/HARDWARE_VERIFICATION_REPORT.md) · [Carrier pin map](hardware/pcb/fpga_carrier/pin_mapping.md) · [BOM audit](hardware/pcb/bom_master/pcba_cost_and_bom_audit.md) |
| Print or assemble the enclosure | [Parts and assemblies](hardware/enclosure/) · [Mechanical contract](hardware/enclosure/mechanical_contract.json) |
| Inspect the SKY130A Caravan prototype | [ASIC RTL](asic/rtl/) · [Layout targets](asic/layout/tapeout/tapeout_target_config.json) · [Package pinout](asic/packaging/package_pinout.csv) |

**ASIC status — Wave 3, Non-AI.** The repository stores [run72](asic/layout/gds/semi_final.gds) as the comparison baseline. The separate RC2 v47 candidate (`42769625…`) passed the project's internal checks. Shuttle approval, production SRAM integration and package confirmation are pending. The FPGA metrics below apply to the Gowin implementation.

```text
HealthCare_System/
├── README.md                          # Project index, FPGA specification, results and build guide
├── LICENSE                            # MIT License (original code; vendor IP under Gowin EDA terms)
├── .github/workflows/ci.yml           # Full CI: ML, config, CDC, HIL, ESP32, AE350, lint, Icarus, Verilator, SVA, pyuvm, mutation, coverage, formal
│
├── ml/                                # Multi-hospital PhysioNet/Zenodo ETL, BioTF-MinGRU, AE350 decoders, robustness & BMEDWGT1 v5 packing
│   ├── datasets/                      # fetch_real_datasets.py, process_ecg.py, process_eeg_hmc.py, process_emg_grabmyo.py, verify_and_metadata.py, extract_sample.py
│   ├── data/                          # dataset_metadata.json, real/dataset_metadata.json + .gitignore (raw *.npy kept out of Git)
│   ├── preprocess/stft_transform.py   # Bit-exact stft64-aclog golden model (AC-Sqrt LUT + Col-0 hop log2-gain + signal quality)
│   ├── common/                        # BioTF-MinGRU model.py, integer cnn_reference.py, 26,624 B weight_image.py, ae350_decoders.py, dataset_utils.py
│   ├── training/                      # train.py (multi-ch KD + NSTDB aug), hardware_finetune.py, inference.py, evaluate_robustness.py, run_real_benchmark.py
│   ├── quantization/                  # export_weights.py (26,624 B tile + flags + OOD envelope), pack_weight_image.py (BMEDWGT1 v5 80 KB)
│   ├── checkpoints/                   # Val-selected float, QAT & hardware-STE checkpoints + JSON summaries
│   ├── weights/                       # 26,624 B INT8 hex tiles, BMEDWGT1 v5 binary (80,925 B) & cryptographic manifest
│   ├── reports/                       # real_physionet_report.json, robustness_report.json, synthetic_benchmark_report.json, unbiased_rtl_parity_vectors.npz (275 KB)
│   └── tests/                         # 77 ML, bit-exact contract, AE350 decoder, dataset provenance & weight-container pytests
│
├── rtl/                               # Synthesizable Verilog-2001 FPGA SoC RTL & vendor IP wrappers
│   ├── top/healthcare_soc_top.v       # Pro Dock top (ENABLE_AE350=1 silicon / =0 stub simulation), H2 split 3x replay ROMs
│   ├── soc/biomed_ai_subsystem.v      # APB3 CSR slave (0xF800_0000), FC1 0x0230..0x025C, TILE_MODE 0x0260, RAW_BUF_WIN 0x4000..0x5FFF, honest severity
│   ├── dsp/                           # stft_top.v (Tap-1 raw 2048x16 read port + Tap-2 AC-Log STFT + MAV/AC/Rail stats), fft_radix2_64.v
│   ├── ai/                            # Unified 8-DSP SIMD BioTF-MinGRU accelerator (cnn_engine.v 1-ch/4-ch + FF kbuf + ch_pool_2d, cnn_top.v)
│   ├── decision/                      # Vitals threshold (threshold_proc.v) & 5-source fusion (decision_layer.v)
│   ├── memory/                        # weight_boot_loader (80 KB split 64+16 KB ROM), ddr3_burst_writer, ddr3_weight_prefetcher (832 beats), weight_cache
│   ├── peripherals/                   # spi_slave (Mode 0), uart_{rx,tx,top} (115200 8N1), i2c_slave (0x48)
│   ├── display/                       # vga_timing (720p60), waveform_display, osd_overlay (honest clinical labels + ABSTAIN), text_renderer
│   ├── common/                        # sdp_ram, sync_fifo, frame_sample_queue (registered occ_full_r), ddr_native_cdc_adapter, cdc_bus_handshake, healthcare_telemetry, replay_sample_source, reset_sync
│   ├── ip/                            # ae350/, bsram/, ddr3/ (32-bit Pro Dock), dvi_tx/, pll/
│   └── roms/                          # Canonical ROMs: biomed_weights.hex (80 KB), {eeg,ecg,emg}/cnn_weights.{hex,mi} (26,624 B), replay_{eeg,ecg,emg}.hex, font & STFT ROMs
│
├── fpga/                              # Gowin V1.9.12.03 Pro Dock dual-mode GUI + CLI flow
│   ├── healthcare_soc.gprj            # Direct Gowin IDE GUI project (1:1 INIT_RAM lockstep with CLI)
│   ├── impl/healthcare_soc_process_config.json  # Tracked GUI process settings (TopModule, IncludePath, CPU=true for N16)
│   ├── constraints/                   # tang_mega_138k_pro.cst (FPG676A pins + INS_LOC), tang_mega_138k_pro.sdc (69/69 Active)
│   └── scripts/                       # build_gowin.tcl & build_gowin.sh (prepare | syn | all)
│
├── asic/                              # Caravan RTL, boot firmware, analog circuits, layout and verification
│   ├── layout/                        # Analog and digital macros, memory, die and wrapper flows
│   ├── packaging/                     # Pinout, bonding plan and diagrams
│   └── third_party/                   # IP sources, provenance and licenses
├── hardware/
│   ├── pcb/                           # ADS1299 front end, FPGA carrier, BOM, Gerbers and SPICE
│   └── enclosure/                     # STEP assemblies, printable STL parts and generators
├── firmware/                          # AE350, sensor interfaces and ESP32-S3 stimulus
│   ├── sensors/                       # Drivers, register HAL, host CLI and ESP32 reader
│   ├── ae350/                         # RV32IMAC firmware (build/itcm0..3 tracked), coproc.{c,h}, coproc_weights.h, live 7-axis OOD guard, honest severity, CLI, host co-sim & 13 tests
│   └── esp32_stimulus/                # ESP32-S3 stimulus_node/ sketch synced to real PhysioNet replay ROMs, host checks & tests
│
└── verification/                      # pyuvm, cocotb, SVA, mutation, Line+Toggle cov, SymbiYosys formal & offline HIL
    ├── sensors/                       # Sensor, display, firmware and mixed-signal checks
    ├── Makefile, filelists/           # Unified Verilator / Icarus runner (uvm_regression, mutation_gate, coverage_code, coverage_toggle, formal)
    ├── env/                           # Reusable pyuvm agents (APB+RAL, 832-beat DDR3, SPI/UART/I2C), passive SocMonitor, Scoreboards, Coverage
    ├── tests/                         # unit/, subsystem/ (incl. 90/90 unbiased_real_parity), memory/, integration/ (incl. 3/3 ae350_cosim), uvm/, native/, release/
    ├── formal/                        # 8 SymbiYosys + Z3 BMC harnesses (163 asserts, 37 covers)
    ├── sva/                           # 10 Verilator SVA bind checkers (incl. biomed_ai_subsystem_sva.sv, ddr3_weight_prefetcher_sva.sv)
    ├── models/                        # ae350_apb_bfm.v, ae350_cosim_tb.v, serial_protocols_tb.v, gowin_ip_models.v
    ├── hil/                           # Offline HIL wire/oracle/compare/telemetry/reset_journal/measurements
    ├── coverage/                      # coverage_plan.json, functional_coverage.py, coverage_gate.py
    └── scripts/                       # check_configuration, audit_cdc_inventory, run_mutation_sanity, run_formal, run_signoff
```

---

## 2. Production `BioTF-MinGRU` + AE350 Heterogeneous Architecture & `BMEDWGT1 v5` Contract

### 2.1 Five Co-Designed Hardware/ML Upgrades (H1–H5)

Building on the empirical proof that our dual-branch **Raw-1D Dilated ResTCN + Q0.7 0-LUT `Bi-MinGRU` + AC-Log 2D Spectral CNN** (`BioTF-MinGRU`) outperforms both legacy 2D-STFT `TinyCNN` and `CNN-LIF-SNN` on patient-disjoint clinical waveforms, the production upgrade closes the remaining accuracy, generalization, and FPGA BSRAM gaps through five tightly co-designed hardware/software improvements (zero `stft_top` changes, zero new DSPs):

1. **H1 — Compact `26,624 B` Tile & `80 KB` `BMEDWGT1 v5` Boot ROM (`-16` BSRAMs, `+18.8%` Faster Prefetch):** Eliminates the unused `6,228 B` zero-padding tail of the legacy `32 KB` tile, shrinking each model tile from `32,768 B` (`1,024` DDR3 beats) to **`26,624 B` (`0x6800`, `832` DDR3 beats, `~0.566 ms` prefetch)** and packing all 6 boot entries (`80,925 B`) into an **`80 KB` (`81,920 B`)** split Boot ROM (`40` pROMs vs. `56`).
2. **H2 — Power-of-2 Split `3× replay_rom` (`-6` BSRAMs):** Splits each `6,144 × 16b` on-chip replay ROM into `4,096 + 2,048` blocks (`3 × 6 = 18` pROMs vs. `24`), eliminating Gowin's non-power-of-2 BSRAM rounding penalty.
3. **H3 — Flip-Flop `128 B` `u_kbuf_ram` (`-2` SDPBs) + Packing (`-2` BSRAMs):** Replaces the small `128 B` kernel scratchpad in [cnn_engine.v](rtl/ai/cnn_engine.v) with flip-flops (`0` BSRAMs), bringing total SoC BSRAM usage down **`-26` blocks from `253 / 340` (`75%`) to `227 / 340` (`67% ≤ 70%`)**.
4. **H4 — Zero-BSRAM APB3 Co-Processing Interface (`0` BSRAMs, `0` DSPs):** Exposes penultimate `fc1[48]` `uint8` embeddings via **`REG_ACCEL_FC1_0..11` (`0x0230..0x025C`)**, active tile configuration via **`REG_ACCEL_TILE_MODE` (`0x0260`)**, and the `2,048 × INT16` raw waveform buffer directly from `stft_top.u_sample_buf` via read-only **`REG_RAW_BUF_WIN` (`0x4000..0x5FFF`)** (returns `0` whenever `cnn_busy || stft_busy`), enabling fixed-point clinical co-processors on the 800 MHz `AE350_SOC` (`<0.5 ms` steady, `<0.06%` CPU).
5. **H5 — Uniform `192 B` 1-ch / 4-ch Stem + `ch_pool_2d` (`0` BSRAMs, `0` DSPs, Faster 4-ch EMG):**
   - **1-ch Mode (`mode_in_ch = 0`, ECG `250 Hz` `8.192 s` & EEG `64 Hz` `32.0 s`):** Parallel `stem_k3 (1→4, k=3)`, `stem_k7 (1→4, k=7)`, `stem_k15 (1→8, k=15)` (`160 B` + `32 B` zero pad) with `s=2` + fused `MaxPool1d(2)` → `(16, 512)`, executing in **`256,837` cycles (`5.137 ms @ 50 MHz`)**.
   - **4-ch Mode (`mode_in_ch = 2, ch_pool_2d = 1`, EMG `4×512 @ 500 Hz` `1.024 s`):** Block-packs 4 forearm bipolar EMG pairs (`[F1-F9, F3-F11, F5-F13, F7-F15]`) into `raw[0..2047]` (`{ch[1:0], t[8:0]}`), executes `stem_g0 (4→8, k=3, d=1, s=1)` + `stem_g1 (4→8, k=3, d=2, s=1)` (`96 B + 96 B`) with no stride/pool downsampling → `(16, 512)`, and switches `OP_POOL_2D` via a 5-LUT mux (`ch_pool_2d`) to pool each of the 4 channel blocks independently — executing **faster at `246,613` cycles (`4.932 ms @ 50 MHz`)** with **2× faster gesture response (`1.024 s` vs. `2.048 s`)**.

### 2.2 Locked `BioTF-MinGRU` Dataflow & Compact `26,624 B` (`0x6800`) Weight Tile Map

All layers use exact modulo-`2^32` signed `INT32` MAC accumulators + `INT32` bias and 5-bit arithmetic right shifts `s ∈ [0..23]`: `relu_u8 = clamp(acc >>> s, 0, 127)`, `clip_i8 = clamp(acc >>> s, -127, 127)`, and `gate_u8 = clamp((acc >>> s) + 64, 0, 128)`.

1. **Tap 1 — Raw 1D Temporal Branch (`raw[0..2047]` signed INT16 from `stft_top.u_sample_buf`):**
   - Uniform `192 B` 1-ch (`k=3,7,15`, `s=2 + Pool2`) or 4-ch (`k=3, d=1/2`, `s=1`) stem → `(16, 512)` → 4× dilated depthwise-separable 1D ResTCN stages (`dw1..pw4`, `d=1,2,4,8`) → `(48, 64)` + global max pool **`tcn_max[48]`** → 0-LUT Q0.7 shift-convex **`Bi-MinGRU`** (`T=64`, `H=24` fwd + `24` bwd, `state = ((128 - z)*state + z*h_tilde + 64) >>> 7`) → **`gru_max[48]`** + **`gru_avg[48] = sum >>> 6`**.
2. **Tap 2 — AC-Log 2D Spectral Branch (`stft64-aclog`, `stft_fingerprint = 9ddef4892a2b6023...`):**
   - 32×64 Hamming + 64-pt radix-2 DIT FFT + alpha-max `mag[0..31]`, excluding `k=0` from `max_ac`, 128-entry `SQRT_LUT` on AC bins `1..31`, hop log2-gain `min(127, 5 * msb_pos)` in column `0` → `c2d1(1→8, 3×3) + Pool2` → `dw2d2(8, 3×3) → pw2d2(8→16, 1×1) + Pool2` → 4-band frequency-preserving (`ch_pool_2d=0`) or 4-channel-block (`ch_pool_2d=1`) dual pool (`max` + `sum >>> 4`) → **`spec_feat[128]`**.
3. **Fusion Head & Penultimate Tap (`rtl/ai/cnn_engine.v`):**
   - `feat[0..271] = concat(gru_max[48], gru_avg[48], tcn_max[48], spec_feat[128])` → **`fc1 (272 → 48, relu_u8)`** *(latched into APB3 `REG_ACCEL_FC1_0..11`)* → **`fc2 (48 → 6, clip_i8)`** → lowest-index argmax + `top1_top2_margin` over `active_classes`.

| Tile Byte Offset (`26,624 B = 0x6800`) | Field | Size | Layout / Alignment Notes (All Sections 8-Byte Aligned) |
|---|---|---:|---|
| `0 .. 191` (`0x0000..0x00BF`) | **Uniform 1-ch / 4-ch Stem Slot** | `192 B` | `mode_in_ch=0`: `stem_k3/k7/k15` (`160 B`) + `32 B` `0x00`; `mode_in_ch=2`: `stem_g0 (8,3,4)` (`96 B`) + `stem_g1 (8,3,4)` (`96 B`) |
| `192 .. 6,367` | 4× Dilated 1D DWS-ResTCN (`dw1..pw4`) | `6,176 B` | `int8` `d=1,2,4,8` depthwise + pointwise |
| `6,368 .. 10,975` | `Bi-MinGRU` projections (`zf, hf, zb, hb`) | `4,608 B` | `4 × int8[24][48]` |
| `10,976 .. 11,247` | 2D Spectral CNN (`c2d1, dw2d2, pw2d2`) | `272 B` | `int8` `(8,3,3) + (8,3,3) + (16,8)` |
| `11,248 .. 24,591` | Fusion MLP (`fc1 48×272`, `fc2 6×48`) | `13,344 B` | Total `24,592 B` INT8 weight region |
| `24,592 .. 26,535` | Layer biases (all 20 layers) | `1,944 B` | `486 × int32` little-endian |
| `26,536 .. 26,555` (`0x67A8..0x67BB`) | Dynamic shifts (all 20 layers) | `20 B` | `20 × uint8` in `0..23` (`S_INIT` sub-reads `0..2`) |
| `26,556 .. 26,559` (`0x67BC..0x67BF`) | **`tile_mode_flags`** | `4 B` | `[1:0]=mode_in_ch` (`0`=1-ch, `2`=4-ch), `[2]=ch_pool_2d`, `[7:3]=n_active_classes`, `[31:8]=0` |
| `26,560 .. 26,607` (`0x67C0..0x67EF`) | Zero padding | `48 B` | Must be `0x00` (enforced by decoder & CRC-32) |
| `26,608 .. 26,623` (`0x67F0..0x67FF`) | **Hardware OOD Calibration Envelope** | `16 B` | `<HBBHHHHHBB`: `magic=0x4F44`, `margin[min,max]`, `ac_q4[min,max]`, `mav[min,max]`, `max_rail_cnt`, `active_classes`, `0` |

### 2.3 `BMEDWGT1 v5` `80 KB` Boot Container ([biomed_weights_manifest.json](ml/weights/biomed_weights_manifest.json))

Packed canonically into [rtl/roms/biomed_weights.hex](rtl/roms/biomed_weights.hex) (`BOOT_ROM_DEPTH = 81,920 B` = `80 KB`, split in RTL as `64 KB + 16 KB` = `40` pROM BSRAMs). `MAGIC="BMEDWGT1"`, `VERSION=5`, `entry_count=6`, `header_and_table_bytes=448`, `payload_start=512`, `image_len=80,925 B` (`image_sha256 = e550d1eeb4e29bee5f6d289f3ce42d7eb47b8b278530097658ed001d340711a8`, `payload_crc32 = 0x9e99c849`, `rom_sha256 = e21c486db4334ded3afab63d89dcaed61d360d8f27a640507658fe7fa5b04621`). Every model entry cryptographically binds `dataset_source="real_physionet"`, `patient_disjoint_verified=true`, and all 9 `raw_split_sha256` digests (`train/val/test × x/y/pid`) inside `model_id`:

| Entry | Kind | Flash Offset | DDR Byte Addr | Size | `tile_mode_flags` | Deployed IEEE CRC-32 | `model_id` / Tile SHA-256 Prefix |
|---|---|---:|---:|---:|---|---|---|
| `eeg_cnn` | `cnn` | `0x00200` (`512`) | `0x0000_0000` | `26,624 B` | `0x00000028` (1-ch, 5 cls) | **`0x3d335963`** | `41c47dc5077d6cc4...` / `69374509fe5feb65...` |
| `ecg_cnn` | `cnn` | `0x06A00` (`27,136`) | `0x0001_0000` | `26,624 B` | `0x00000028` (1-ch, 5 cls) | **`0x618492cc`** | `f9a195b2130ee99f...` / `cb2f21dd067fb4a6...` |
| `emg_cnn` | `cnn` | `0x0D200` (`53,760`) | `0x0002_0000` | `26,624 B` | `0x00000036` (4-ch + `ch_pool_2d`, 6 cls) | **`0x569a2200`** | `5d52a8fc259c879f...` / `b2c0e6b9548cb057...` |
| `hamming` | `stft` | `0x13A00` (`80,384`) | `0x0003_0000` | `64 B` | — | `0x235b7941` | Local STFT ROM verified (`3b6dc3fd...`) |
| `twiddle` | `stft` | `0x13B00` (`80,640`) | `0x0003_1000` | `128 B` | — | `0xca9aaaa6` | Local STFT ROM verified (`98672817...`) |
| `image_meta` | `descriptor` | `0x13C00` (`80,896`) | `0x0003_2000` | `29 B` | — | `0xdcf7d43f` | Descriptor (`biotfm` v5, `42311cac...`) |

---

## 3. Upgraded Multi-Hospital & Cross-Device Clinical Cohorts (0% Patient Leakage, 100% Open Commercial-OK Licenses)

All primary cohorts use **fixed physical ADC gain** (`mV/µV → int16` in `[-2048, 2047]`, DC mean removed, no per-window `p99.5` scaling), **strict 0% patient leakage** (`train ∩ val = train ∩ test = val ∩ test = ∅` on `*_pid.npy`), **multi-channel offline KD teachers**, and **100% commercial-OK open licenses** (`313,782` primary windows across `63,275` subjects, plus `8,528` zero-shot AliveCor `CinC 2017` recordings and `15,000` external Myo Armband `EMG-EPN-612` trials across `100` unseen subjects; raw `.npy` caches stay out of Git via [ml/data/.gitignore](ml/data/.gitignore)):

| Modality | Open Clinical / Wearable Sources, DOIs & Licenses | Rate, Window & Physical ADC Gain | Offline KD Teacher | Primary Subjects (`tr / va / te`) | Primary Windows (`tr / va / te`) | Ordered Classes (`0..5`) |
|---|---|---|---|---|---|---|
| **ECG** | **`ecg-arrhythmia v1.0.0`** (China, `45,151` clean recs / `44,671` pts, `JS01052` blacklisted, `10.13026/wgex-er52`, **CC BY 4.0**) + **`PTB-XL v1.0.3`** (Germany, `21,132` recs / `18,869` pts, `10.13026/kfzx-aw45`, **CC BY 4.0**) + **`MIT-BIH NSTDB v1.0.0`** (`10.13026/C2HS3T`, **ODC-By 1.0**) + **100% Zero-Shot `CinC 2017 v1.0.0`** (USA AliveCor, `8,528` recs = `8,249` clean + `279 '~'`, `10.13026/C26G6V`, **CC BY 3.0**) | **`250 Hz`** (`8.192 s`, 2,048 samples) · Lead II primary + paired Lead I train · **`1 mV = 500 counts`** (`0.000%` test clip) | **12-lead → 1-lead** (`[N, 12, 512]` f16 @ `62.5 Hz`) | **63,003** (`50,356 / 6,350 / 6,297`) | **65,802** (`52,650 / 6,579 / 6,573`) | `0:SR`, `1:AFIB_AFL`, `2:SBRAD`, `3:STACH_SVT`, `4:ECTOPIC_ARR`, `5:RESERVED` |
| **EEG** | **Full `HMC Sleep Staging v1.1`** (ALL **`151 / 151`** clinical pts, `137,243` epochs, `C4-M1`, `10.13026/t79q-fr32`, **CC BY 4.0**) + **Full `Sleep-EDF Expanded v1.0.0` sleep-cassette** (ALL **`78 / 78`** healthy subjects, `99,957` in-bed epochs, `Fpz-Cz`, `10.13026/C2X676`, **ODC-By 1.0**) | **`64 Hz`** (**`32.0 s`** full AASM epoch, **`df = 1.000 Hz`** exact STFT) · **`10 counts/µV`** + AE350 Causal Running-RMS Gain Norm (`40`-ep median, target `180` counts) | **4-ch / 2-ch → 1-ch** (`[N, 4, 2048]` f16) | **229** (`159 / 35 / 35` = `23` HMC + `12` Sleep-EDF test) | **237,144** (`164,979 / 35,274 / 36,891`) | `0:W`, `1:N1`, `2:N2`, `3:N3`, `4:REM`, `5:RESERVED` |
| **EMG** | **Full `GRABMyo v1.1.0`** (`43` subjs × `3` days × `7` trials × `6` gest, `10.13026/89dm-f662`, **CC BY 4.0**) + **External Cross-Device `EMG-EPN-612`** (Zenodo `4421500`, `10.5281/zenodo.4421500`, **CC BY 4.0**, **`100` unseen consumer Myo subjs / `15,000` trials @ `200 Hz`**, 4 alternating pods) | **`500 Hz`** (`1.024 s`, **`4×512`** block-packed in 2,048 int16) · 4 forearm bipolar pairs `[F1-F9, F3-F11, F5-F13, F7-F15]` · **`1 mV = 2,000 counts`** | **14-pair → 4-pair** (`[N, 14, 512]` f16) | **43** (`30 / 6 / 7`) | **10,836** (`7,560 / 1,512 / 1,764`) | `0:Rest`, `1:WristExt`, `2:WristFlex`, `3:Supination`, `4:HandOpen`, `5:HandClose` |

**Dataset Forensics & License Hygiene:**
- **ECG SNOMED/SCP Harmonization ([process_ecg.py](ml/datasets/process_ecg.py)):** Forensic RR-dynamics verification merged `ecg-arrhythmia` SNOMED `{164889003, 164890007}` into `AFIB_AFL`, mapped `{427172004 PVC, 10370003 PACE, 63593006 SVPB}` into `ECTOPIC_ARR`, blacklisted corrupted `JS01052`, and shifted `500 → 250 Hz` (`8.192 s`) + paired Lead I/II training with polarity-flip augmentation so a single clinical model generalizes zero-shot to handheld single-lead USA AliveCor (`CinC 2017`) strips.
- **Excluded Restricted/Non-Commercial Sources:** Datasets carrying `CC BY-ND` (`Ninapro DB4/DB5`, `BCI Competition IV 2a/2b`), Non-Commercial / No-Redistribution clauses (`Ninapro DB2/DB7`, `putEMG`, `emg2pose`), restricted DUAs (`TUH`, `SHHS`), or incompatible wrist-only montages (`GRABMyoFlow`) are strictly excluded.

---

## 4. Patient-Disjoint 3-Seed INT8 + AE350 Results, Robustness & Live OOD Guard

### 4.1 3-Seed Bit-Exact INT8 & AE350 Co-Processor Benchmark ([real_physionet_report.json](ml/reports/real_physionet_report.json))

All three modalities were trained across **3 independent seeds** (`20260609`, `20260713`, `20261226`) with offline multi-channel Teacher KD, real MIT-BIH NSTDB noise augmentation (ECG), EMA, and bit-exact Hardware-STE. Deployed checkpoints were selected **strictly by validation INT8 `(macro_f1, balanced_accuracy, accuracy)`** with zero test peeking:

| Modality & Cohort | Prior `BioTF-MinGRU` Baseline | Offline Multi-Ch Teacher (Float) | **Upgraded 3-Seed Raw INT8 (mean ± std)** *(Acc / Macro-F1)* | **Deployed Raw INT8 Test (95% Wilson CI)** | **Deployed + AE350 Co-Processor (Bit-Exact C99)** | **Gain vs. Prior Baseline** |
|---|---:|---:|---|---|---|---|
| **ECG** (`ecg-arrhythmia + PTB-XL`, `6,297` test pts, `n=6,573`) | `68.27%` *(F1 `53.13%`)* | `93.67%` *(12-lead, F1 `89.46%`)* | **`92.42 ± 0.15%`** / **`87.37 ± 0.17%`** *(BalAcc `88.23 ± 0.26%`)* | **`92.59%`** `[91.93, 93.20]%` *(seed `20261226`, F1 `87.54%`, AFib Sens `90.89%`)* | **Pan-Tompkins RR/MLP (`afib_bias=+0.10`):** **`92.86%` Acc / `88.14%` F1 / `92.81%` AFib Sens** | **`+24.59 pp`** |
| **EEG** (Unified `HMC-151 + Sleep-EDF-78`, `35` test subjs, `n=36,891`) | `67.29%` *(F1 `61.75%`)* | `77.01%` *(4-ch, F1 `73.11%`)* | **`73.19 ± 0.65%`** / **`69.14 ± 0.64%`** *(isolated 32 s epoch)* | **`73.83%`** `[73.37, 74.27]%` *(seed `20260713`, F1 `69.80%`, BalAcc `70.18%`)* | **CausalRMS + Causal GRU (0-lag):** **`79.21%` Acc / `75.26%` F1** *(BiGRU `L=4`: `78.67% / 74.99%`; HMM: `74.96%`)* | **`+11.92 pp` Acc / `+13.51 pp` F1** |
| **EMG** (`GRABMyo` 4-ch `4×512 @ 500 Hz`, `7` test subjs, `n=1,764`) | `66.33%` *(F1 `65.30%`)* | `92.23%` *(14-pair, F1 `92.21%`)* | **`81.35 ± 3.68%`** / **`81.55 ± 3.66%`** *(0-cal)* | **`83.50%`** `[81.70, 85.16]%` *(seed `20260713`, F1 `83.72%`, `WristFlex` `87.41%`)* | **`fc1[48]` Online Adapt:** `0-lbl` **`87.57%`** → **`1-trial` Dual-Ridge `90.54%`** (Proto `89.68%`) → **`2-trial` Dual-Ridge `91.67%`** (`F1 91.70%`) | **`+17.17 pp` (0-cal) / `+25.34 pp` (2-trial)** |

### 4.2 Cross-Hospital, Cross-Day & Cross-Device Generalization Proof

| Generalization Protocol | Unseen External / Held-Out Cohort | Raw Bit-Exact INT8 | **+ AE350 Co-Processor (Bit-Exact C99)** | Notes |
|---|---|---|---|---|
| **ECG Per-Hospital Breakdown** | `ecg-arrhythmia` (`n=4,467`) / `PTB-XL fold10` (`n=2,106`) | `93.58%` / `90.50%` | **`93.98%`** (`93.39%` AFib Sens) / **`90.50%`** (`89.17%` AFib Sens) | Single unified `26,624 B` tile across China + Germany |
| **ECG 100% Zero-Shot Cross-Device** | **USA AliveCor `CinC 2017`** (`n=8,249` clean + `279 '~'`) | 1-win AFib AUROC `0.9710`, `F1_NAO 71.31%` | **2-win (`16.38 s`) AFib AUROC `0.9791`**, **`F1_NAO 72.67%`** (`F1_N 85.35%`, `F1_A 73.11%`, `F1_O 59.55%`, `Sens 90.77%`, `Spec 94.18%`), **`'~'` OOD AUROC `0.9255`** | Zero `CinC 2017` training samples; `'~'` OOD `0.9083` vs. CinC clean / `0.9441` HW4D+SQI |
| **EEG Cross-Cohort Breakdown** | **`Sleep-EDF-78`** (`12` unseen subjs, `15,576` ep) | `78.00%` Acc / `71.34%` F1 | HMM `79.32%` → **Causal GRU0 `83.35%` Acc / `77.21%` F1** (`BiGRU_L4`: `82.11% / 75.80%`) | Healthy `Fpz-Cz` montage; CausalRMS removes `1.6×` gain shift |
| **EEG Clinical Pathology Cohort** | **`HMC-151`** (`23` clinical pts, `21,315` ep) | `70.77%` Acc / `67.61%` F1 | HMM `71.78%` → **Causal GRU0 `76.19%` Acc / `73.30%` F1** (`BiGRU_L4`: `76.15% / 73.43%`) | Clinical `C4-M1` sleep-disorder cohort (near human inter-rater ceiling) |
| **EMG Strict Cross-Day (`D1 → D2/3`)** | Trained strictly on Session 1 → unseen subjects Sessions 2+3 | `81.21%` (0-cal) | `0-label` EMA **`87.00%`** → `1-trial` Proto **`89.29%`** / Ridge `88.89%` → **`2-trial` Dual-Ridge `91.43%`** (`F1 91.37%`) | Confirms zero cross-day electrode-shift collapse |
| **EMG External Cross-Device** | **`EMG-EPN-612`** (**`100` unseen consumer Myo subjs / `15,000` trials @ `200 Hz`**) | **`80.59%`** (`F1 80.41%`, 0-cal) | `0-label` `82.01%` → `2-trial` Dual-Ridge `82.59%` → **`5-trial` Dual-Ridge `84.39%`** (`F1 84.28%`, `min_rec 76.10%`) | Bit-exact INT8 transfer from research `GRABMyo` to consumer Myo Armband |

- **Zero Reserved-Slot Leakage & Archived Synthetic Baseline:** Both 5-class models (`ECG` and `EEG`) emit **`0`** predictions for `class 5 (RESERVED)` (`logit[5] = -127`). The controlled synthetic regression baseline remains archived in [synthetic_benchmark_report.json](ml/reports/synthetic_benchmark_report.json) (`99.22%` EEG / `99.78%` ECG / `100.00%` EMG).

### 4.3 Real MIT-BIH NSTDB Noise Robustness & Hardware 4D / 7-Axis OOD Guard ([robustness_report.json](ml/reports/robustness_report.json))

**Real Physiological Artifact Sweep on `4,096` Held-Out Clinical Test ECGs (`MIT-BIH NSTDB v1.0.0`, Clean `92.59%`):**

| Real NSTDB Noise Record | `24 dB` | `18 dB` | `12 dB` | `6 dB` | `0 dB` |
|---|---:|---:|---:|---:|---:|
| **`bw` (Baseline Wander)** | `92.65%` (`+0.12 pp`) | `92.31%` (`-0.22 pp`) | `92.07%` (`-0.46 pp`) | `91.11%` (`-1.42 pp`) | **`89.72%`** (`-2.81 pp`) |
| **`ma` (Muscle Artifact)** | `92.36%` (`-0.17 pp`) | `91.33%` (`-1.20 pp`) | `90.14%` (`-2.39 pp`) | `86.67%` (`-5.86 pp`) | `70.63%` (`-21.90 pp`) |
| **`em` (Electrode Motion)** | `92.46%` (`-0.07 pp`) | `91.14%` (`-1.39 pp`) | `87.26%` (`-5.27 pp`) | `81.88%` (`-10.64 pp`) | `73.00%` (`-19.53 pp`) |
| **Combined `bw + ma + em`** | **`92.29%`** (`-0.24 pp`) | **`91.67%`** (`-0.85 pp`) | **`89.21%`** (`-3.32 pp`) | **`84.91%`** (`-7.62 pp`) | **`75.56%`** (`-16.97 pp`) |

**Synthetic Perturbations & Live 7-Axis Hardware OOD Guard (`0x67F0..0x67FF` / APB `0xE7F0..0xE7FF`):**

| Modality | Clean Acc | AWGN `20 / 10 / 5 / 0 dB` | `0.3 Hz` Wander `0.5σ / 1.0σ` | Gain `0.5 / 0.75 / 1.5 / 2.0×` | Hardware 4D Guard AUROC (Noise / Cross / Real OOD) | ID Accept / Selective Acc | Noise FAR / Flatline-DC-Rail Faults |
|---|---:|---|---|---|---|---|---|
| **ECG** | `92.59%` | `90.9 / 86.8 / 70.7 / 25.5%` | `92.0 / 90.5%` | `90.5 / 91.9 / 91.7 / 89.8%` | **`1.0000` / `0.9869` / `0.9441`** *(CinC17 `~`, HW4D+SQI; `0.9124` HW4D; `0.9255` SQI+margin)* | `98.0%` / **`93.36%`** | **`0.0%`** / **4/4 Rejected** |
| **EEG** | `73.83%` | `72.2 / 51.0 / 33.2 / 24.0%` | `74.3 / 70.8%` | `64.4 / 73.4 / 73.3 / 67.0%` | **`0.9982` / `0.9306`** / — | `98.4%` / **`74.17%`** | **`0.0%`** / **4/4 Rejected** |
| **EMG** | `83.50%` | `83.5 / 81.3 / 76.8 / 65.2%` | `74.1 / 57.4%` | `76.9 / 82.7 / 80.1 / 73.7%` | **`1.0000` / `0.8236`** / — | `98.8%` / **`84.10%`** | **`0.0%`** / **4/4 Rejected** |

### 4.4 Live 7-Axis OOD Abstention Guard & Honest Clinical Severity Mapping

- **Live Hardware Signal-Quality Telemetry (`0x0224`, `0x0228`) & CRC-Protected Tile Envelope (`0xF800_E7F0..0xE7FC`):**
  - `REG_ACCEL_SIG_ENERGY (0x0224) = {RAW_MAV_COUNTS[31:16], SPEC_AC_MEAN_Q4[15:0]}`
  - `REG_ACCEL_CLIP_STAT (0x0228) = {12'd0, TOP1_TOP2_MARGIN[19:12], ADC_RAIL_COUNT[11:0]}`
  - After every inference, `fusion_record_channel_ex()` checks all **7 bounds** across the 4 hardware axes (`margin < margin_min`, `margin > margin_max`, `spec_ac_q4 < ac_q4_min`, `spec_ac_q4 > ac_q4_max`, `raw_mav < mav_min`, `raw_mav > mav_max`, `rail_cnt > max_rail_cnt`) plus AE350 ECG Pan-Tompkins SQI/beat-count checks loaded from the CRC-protected `0x67F0..0x67FF` tile envelope:
    - **EEG:** `margin=[1, 134]`, `ac_q4=[172, 835]`, `mav=[30, 722]`, `max_rail=247`, `active_classes=5`
    - **ECG:** `margin=[5, 159]`, `ac_q4=[97, 367]`, `mav=[7, 186]`, `max_rail=64`, `active_classes=5`
    - **EMG:** `margin=[2, 107]`, `ac_q4=[107, 701]`, `mav=[2, 203]`, `max_rail=64`, `active_classes=6`
  - **Fail-Safe Abstention:** Any violation enters `HEALTH_ABSTAIN(8)`, renders `"AE350 ABSTAIN   "` + `CLS_DISPLAY_ABSTAIN(7)` (`"Exx: ABSTAIN "` on HDMI OSD), **holds the 5-event fusion vote window** (blocking false `Critical` alarms on flatline/noise/rail faults), reports `ABSTAIN=1` in CLI/telemetry, drops `decision_valid=0` after 3 consecutive OOD frames (`OOD_PERSIST_DROP_FRAMES = 3`), and recovers automatically once valid physiology returns.
- **Honest Real-World Clinical Severity Mapping ([fusion.c](firmware/ae350/fusion.c) ↔ [biomed_ai_subsystem.v](rtl/soc/biomed_ai_subsystem.v) ↔ [osd_overlay.v](rtl/display/osd_overlay.v)):**
  - **ECG (`250 Hz` Rhythm/Arrhythmia):** `0:NORM` → Normal; **`1:AFIB AFL` → Critical (`ECG_CRITICAL_CLASS = 1`)**; `2:BRADY`, `3:TACHY`, `4:ECTOPIC` → Abnormal *(plus AE350 Pan-Tompkins clinical override: HR `< 40` bpm, HR `> 150` bpm, or RR pause `> 2,500 ms` escalates to Critical)*; `5:RESERVED`.
  - **EEG (`HMC-151 + Sleep-EDF-78`):** `0:WAKE`, `1:STAGE N1`, `2:STAGE N2`, `3:STAGE N3`, `4:REM` → **Normal** (physiological sleep stages; `EEG_CRITICAL_CLASS = 8'hFF`); `5:RESERVED`.
  - **EMG (`4-ch GRABMyo`):** `0:REST`, `1:WRST EXT`, `2:WRST FLX`, `3:SUPINAT`, `4:HND OPEN`, `5:HND CLOS` → **Normal** (physiological hand/wrist gestures; `EMG_CRITICAL_CLASS = 8'hFF`).
  - **Vitals (prototype thresholds, not clinical guidelines):** SpO₂ Normal `≥ 95%`, Abnormal `90..94%`, Critical `< 90%`, `> 100%` invalid; Temp (`0.5 °C/LSB`) Normal `72..75` (`36.0–37.5 °C`), Abnormal `70..71` or `76..78`, Critical `< 70` (`< 35.0 °C`) or `> 78` (`> 39.0 °C`). Critical system alarms therefore originate honestly from **ECG `AFIB AFL` / extreme HR-pause + SpO₂ `< 90%` + Temp `< 35.0 / > 39.0 °C`**.

```bash
# Reproduce multi-hospital clinical datasets, 3-seed BioTF-MinGRU + AE350 decoders, robustness & BMEDWGT1 v5 packing
python3 ml/datasets/fetch_real_datasets.py --out ml/data/real
python3 ml/training/run_real_benchmark.py --dataset real --device auto
python3 ml/training/evaluate_robustness.py --dataset real
python3 ml/quantization/pack_weight_image.py --check
python3 ml/datasets/extract_sample.py --dataset real

# Run full ML, AE350 decoder & bit-exact contract test suite (77/77 PASS)
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -v ml/tests/
```

---

## 5. System Architecture, Pinout, APB3 CSRs & AE350 RV32IMAC Co-Processor Firmware

### 5.1 High-Level Heterogeneous SoC Block Diagram

```text
                       Tang Mega 138K Pro Dock (GW5AST-LV138FPG676AC1/I0 Dev B)
  ┌───────────────────────────────────────────────────────────────────────────────────────────────┐
  │  HARD CONTROL + CO-PROCESSING PLANE (AE350_SOC @ 800 MHz, PLL_R[0])                           │
  │  ┌─────────────────────────────────────────────────────────────────────────────────────────┐  │
  │  │ Andes RV32IMAC │ 64 KB ITCM (63,036 B FW, 96.2%) │ 64 KB DTCM (23,792 B .bss, 40.8K stk)│  │
  │  │ Fixed-Point C99 Co-Processors: ECG Pan-Tompkins RR/MLP · EEG CausalRMS+GRU/BiGRU/HMM ·  │  │
  │  │   EMG fc1[48] EMA/Proto/Cholesky-Ridge · 7-Axis OOD Guard · Honest 5-Source Fusion      │  │
  │  │ Hard Peripherals: UART1 (USB CLI P15/N16) · UART2 (Telemetry B24) · GPIO · WDT · PLIC   │  │
  │  └──────────────────────────────┬──────────────────────────────────────────────────────────┘  │
  │                                 │ Synchronous 50 MHz AMBA APB3 (0xF800_0000, zero-CDC)        │
  │  ═══════════════════════════════╪═══════════════════════════════════════════════════════════  │
  │  DETERMINISTIC FPGA DATA PLANE  ▼ (sys_clk = apb_pclk = 50 MHz)                               │
  │                                                                                               │
  │  [PMOD1 J24 / ESP32-S3]                                                                       │
  │   SPI (EEG/ECG) ──► spi_slave ──┐   ┌───────────────────┐   ┌──────────────────────────────┐  │
  │   UART (EMG)    ──► uart_top  ──┼──►│ 3× frame_sample_  │──►│ stft_top (stft64-aclog)      │  │
  │   Replay ROMs   ──► (3×6144×16, ┘   │ queue (4096×16,   │   │ Tap-1: raw 2048×16 read port │  │
  │     H2 split 4K+2K)                 │  reg occ_full_r)  │   │  (also APB 0x4000..0x5FFF)   │  │
  │   I2C (0x48)    ──► i2c_slave ──┐   └───────────────────┘   │ Tap-2: AC-Sqrt+Log2 32×32    │  │
  │                                 │                           │ + MAV / AC_Q4 / RAIL stats   │  │
  │   80 KB Boot ROM (BMEDWGT1 v5)  │                           └──────────────┬───────────────┘  │
  │     │ (H1 64+16 KB = 40 pROMs)  │                                          ▼                  │
  │     ▼                           │                           ┌──────────────────────────────┐  │
  │   weight_boot_loader (CRC-32)   │                           │ Unified 8-DSP SIMD Engine    │  │
  │     │  + full 3×26,624B readback│                           │ cnn_top / cnn_engine (H3/H5) │  │
  │     ▼                           │                           │ BioTF-MinGRU (1-ch & 4-ch)   │  │
  │   ddr_native_cdc_adapter ◄──────┼─────────► ddr3_weight_    │ 4.932 ms EMG / 5.137 ms ECG  │  │
  │     ▲ (50 MHz ↔ 100 MHz UI)     │           prefetcher      └──────────────┬───────────────┘  │
  │     ▼                           │           (832 beats =                   │ fc1[48] + 6×INT8 │
  │   DDR3_Memory_Interface_Top     │            26,624 B /                    ▼                  │
  │   1 GB 32-bit DDR3 (400 MHz)    │            ~0.566 ms)     ┌──────────────────────────────┐  │
  │   (Banks 6–7, PLL_L[0])         │                 │         │ APB3 CSRs: 0x0000..0x0260,   │  │
  │                                 │                 ▼         │ 0x2000..0x2018, 0x4000..5FFF │  │
  │                                 │           weight_cache    │ & 0x8000..0xFFFF (0xE7F0 OOD)│  │
  │                                 └──────────────────────────►│ + AUTO_SCHED_EN + Telemetry  │  │
  │                                                             └──────────────┬───────────────┘  │
  │                                                                            │ 4-phase CDC      │
  │  VIDEO PLANE (pixel_clk = 74.25 MHz / clk_tmds_5x = 371.25 MHz)            ▼ mailboxes        │
  │   Accepted Samples ──► waveform_display ──► osd_overlay (VS-latched HUD, honest clinical      │
  │                        (epoch/band CEB)     labels + ABSTAIN + AE350 banner) ──► DVI_TX_Top   │
  └───────────────────────────────────────────────────────────────────────────────────────────────┘
```

### 5.2 Tang Mega 138K Pro Dock Pinout, Hard Macros & Clock/CDC Architecture

Verified against Sipeed Dock-4071f Rev 1.2 / SOM4071 schematics ([tang_mega_138k_pro.cst](fpga/constraints/tang_mega_138k_pro.cst), **99 / 312 I/O pins locked**):

| Subsystem | Ports / Signals | Package Pads | Bank / Standard | Notes |
|---|---|---|---|---|
| **Clock** | `clk` (50 MHz osc) | `P16` | 3.3V `LVCMOS33` | Primary reference oscillator |
| **Buttons (active-low)** | `rst_n` (S0), `case_next_n` (S1), `btn2_n` (S2), `btn3_n` (S3) | `K16`, `F15`, `G15`, `G16` | 3.3V `LVCMOS33`, `PULL_MODE=UP` | S1–S3 16-bit debounced (`65,535` cyc), exposed in `SYS_STATUS[15:12]` |
| **LEDs (active-low)** | `led_n[0..5]` | `J14`, `R26`, `L20`, `M25`, `N21`, `N23` | 3.3V `LVCMOS33` | Heartbeat, boot done/err, DDR calib, AI ready, decision valid (SW-overridable) |
| **BL616C USB-UART** | `usb_uart_tx`, `usb_uart_rx` | `P15` (TX), `N16` (RX) | 3.3V `LVCMOS33` | AE350 UART1 CLI (115200 8N1, `OSCR=14/DIV=31`, `+0.0064%` err); requires `-use_cpu_as_gpio 1` |
| **720p60 HDMI/DVI TX** | `tmds_clk_p/n_0`, `tmds_d_p/n_0[0..2]` | `Y22/Y23`, `AB24/AC24`, `V24/W24`, `AA22/AA23` | Bank 2 `LVDS25`, `DRIVE=3.5` | 1280×720@60 Hz (`pixel_clk = 74.25 MHz`, `clk_tmds_5x = 371.25 MHz`) |
| **PMOD1 (`J24`) ↔ ESP32-S3** | `spi_cs_n`, `spi_sck`, `spi_mosi`, `uart_rx_emg`, `uart_tx_debug`, `i2c_sda`, `i2c_scl` | `C24`, `E25`, `L17`, `H14`, `B24`, `D25`, `L18` | 3.3V `LVCMOS33` | External 3.3V I²C pull-ups required; **never use PMOD0** |
| **1 GB 32-bit DDR3** | `ddr_dq[31:0]`, `ddr_dqs[3:0]`, `ddr_dm[3:0]`, `ddr_addr[14:0]`, `ddr_bank[2:0]`, `ddr_ck`, ctrl | Banks 6–7 (`M2/L2` CK, `N8` RST#) | `SSTL15` / `SSTL15D` 1.5V | 1:4 ratio (`400 MHz` PHY / `100 MHz` UI), 256-bit native bus, `ADDR_UNIT=4` |

- **Locked Physical Hard Macros:** `PLL_R[0]` (`AE350_SOC` 800 MHz core / 50 MHz zero-CDC `apb_pclk`), `LOCAL_CLOCK` (`rtc_clk` 32.768 kHz), `PLL_L[0]` (DDR3 400 MHz), `DDRDLLM_BL`, `LEFTSIDE[4]` (`fclkdiv`).
- **Audited CDC & Reset Discipline ([audit_cdc_inventory.py](verification/scripts/audit_cdc_inventory.py) `--self-test`: 30 checks, 6/6 negative self-tests, 36 crossings, 0 blanket `set_clock_groups`, `69/69` SDC Active):** Three 4-phase acknowledged mailboxes ([cdc_bus_handshake.v](rtl/common/cdc_bus_handshake.v), BMC-32 proven) bridge `sys_clk ↔ pixel_clk`; [ddr_native_cdc_adapter.v](rtl/common/ddr_native_cdc_adapter.v) (BMC-32 proven) bridges `sys_clk ↔ ddr_clk_out` with strictly one outstanding request and sticky fault quarantine.

### 5.3 APB3 Register Map (`0xF800_0000`) & Bare-Metal AE350 Firmware

All registers are 32-bit word-aligned (`PRDATA` registered on SETUP `psel && !penable`; [apb_regs.h](firmware/ae350/apb_regs.h)):

| Offset Range | Register(s) | Access | Purpose & Key Bitfields |
|---|---|---|---|
| `0x0000` | `REG_BUILD_ID` | RO | Fixed build ID `0x48435632` (`"HCV2"`) |
| `0x0004`–`0x001C` | `REG_SYS_CTRL`, `REG_SYS_STATUS`, `REG_IRQ_EN`, `REG_IRQ_STAT`, `REG_TICK_MS`, `REG_LED_OUT`, `REG_RESET_COUNT` | RW/RO/W1C | `AUTO_SCHED_EN` (reset `1`, cleared by `fw_init()`), replay override, soft-reset pulse, `UART_TX_SEL`, sticky fault flags, debounced buttons, 16-bit `MODE_EPOCH`, PLIC IRQs |
| `0x0100`–`0x011C` | `REG_{EEG,ECG,EMG}_QUEUE_STAT`, `REG_VITALS_RAW`, `REG_PROTO_ERR_CNT`, `REG_{EEG,ECG,EMG}_FRAME_INFO` | RO | Queue occupancy/high-water/ready/overflow/discontinuity/drop; stale-qualified SpO₂/Temp; 4×8-bit saturating protocol error counters; per-channel `frame_id` & `epoch` |
| `0x0200`–`0x0220` | `REG_ACCEL_CTRL`, `REG_ACCEL_STATUS`, `REG_ACCEL_LOGITS_{0_3,4_5}`, `REG_ACCEL_CYCLES`, `REG_ACCEL_WGT_CRC32`, `REG_BOOT_MODEL_CRC_{EEG,ECG,EMG}` | RW / RO | Launch STFT+`BioTF-MinGRU` / `832`-beat DDR3 prefetch; status + `CLASS_OUT` + `MAX_SCORE`; 6×INT8 logits; exact cycles (`246,613` EMG / `256,837` ECG & EEG); hardware IEEE CRC-32 of active `26,624 B` tile & boot CRCs |
| **`0x0224`** | **`REG_ACCEL_SIG_ENERGY`** | RO | **`{RAW_MAV_COUNTS[31:16], SPEC_AC_MEAN_Q4[15:0]}`** (live hardware signal quality for OOD guard) |
| **`0x0228`** | **`REG_ACCEL_CLIP_STAT`** | RO | **`{12'd0, TOP1_TOP2_MARGIN[19:12], ADC_RAIL_COUNT[11:0]}`** (live margin & 12-bit rail saturation counter) |
| **`0x0230`–`0x025C`** | **`REG_ACCEL_FC1_0..11`** | RO | **48× `uint8` penultimate `fc1` embeddings** packed little-endian (`FC1_k = {fc1[4k+3], fc1[4k+2], fc1[4k+1], fc1[4k]}`) for AE350 EEG GRU/BiGRU & EMG adaptation |
| **`0x0260`** | **`REG_ACCEL_TILE_MODE`** | RO | **`{24'd0, active_classes[7:3], ch_pool_2d[2], mode_in_ch[1:0]}`** (`0x28` EEG/ECG 1-ch 5-cls; `0x36` EMG 4-ch + `ch_pool_2d` 6-cls) |
| `0x2000`–`0x2018` | `REG_OSD_CTRL`, `REG_OSD_SUMMARY`, `REG_OSD_VITALS`, `REG_OSD_BANNER_0..3` | RW | Atomic HUD override (`SW_OVERRIDE`, `COMMIT`), packed clinical summary/vitals/masks, 16-char ASCII banner (`"AE350 CRIT  93% "`, `"AE350 ABSTAIN   "`) |
| **`0x4000`–`0x5FFF`** | **`REG_RAW_BUF_WIN`** (`2,048 × 32b`) | RO | Sign-extended `INT16` raw waveform samples directly from `stft_top.u_sample_buf` for AE350 ECG Pan-Tompkins & EEG CausalRMS (returns `0` while `cnn_busy \|\| stft_busy`) |
| **`0x8000`–`0xFFFF`** | **`REG_CNN_WGT_WINDOW`** (`8,192 × 32b = 32 KB`) | RW | Guarded APB3 window holding the compact `26,624 B` v5 tile (`0x8000..0xE7FF`); **`0xE7F0..0xE7FF`** exposes the 16-byte CRC-protected OOD envelope (`magic=0x4F44`) |

- **AE350 RV32IMAC Co-Processor Firmware ([firmware/ae350/](firmware/ae350/)):**
  - Linked into **64 KB ITCM @ `0x8000_0000`** (**`63,036 / 65,536 B` = `96.2%`, `2,500 B` spare**, `0` warnings under `-Wall -Wextra -Werror` on RV32 & Host) and **64 KB DTCM @ `0x0000_0000`** (**`.bss` = `23,792 / 65,536 B` = `36.3%`, `41,744 B = 40.8 KB` stack**). `elf2itcm.py` generates tracked `firmware/ae350/build/itcm0..3` (`sha256 = 2e1c971e54e4164c...`) for out-of-the-box Gowin GUI/CLI builds.
  - Pure fixed-point C99 ([coproc.c](firmware/ae350/coproc.c), [coproc_weights.h](firmware/ae350/coproc_weights.h), `COPROC_WEIGHTS_TRAINED=1u`) verified at **100.0% C-vs-Python class agreement** across all 5 reference decoder suites (`EEG Causal GRU` max diff `0.0318`, `EEG BiGRU L4` `0.0286`, `ECG PT+MLP` `0.0369`, `EMG Proto` `0.0038`, `EMG Dual-Ridge` `0.0069`) and **`13 / 13` pytest PASS**.
- **133-Byte `healthcare.telemetry.v1` Binary Telemetry (UART2 `B24`, 115200 8N1, 10 Hz):** `C3 3C 01 80` + 128-byte LE payload + 1-byte XOR checksum (schema SHA-256 `211bd59c74f2599739c1d9234ca1fecf001f9d77bd0e7d7d8c22d308e6ae3a82`), carrying `health_state` (including `HEALTH_ABSTAIN = 8`), per-channel CRC-32 `last_result_model_id`, queue counters, and 7-bit fault mask.
- **Interactive USB-UART1 CLI (`P15/N16`, 115200 8N1, [cli.c](firmware/ae350/cli.c)):** `help`, `status` (includes `ABSTAIN`), `logits` (prints honest class label or `ABSTAIN`, 6×INT8 logits, `margin%`, `mav`, `ac_q4`, `rail`), `crc`, `mode live|norm|abn|crit`, `cal status|reset|fit`, `cal mode off|center|proto|ridge`, `cal capture <0..5>`, `eeg raw|hmm|gru|bigru`, and `reset`.

```bash
# Build RV32IMAC ELF + itcm0..3 + host co-sim library (-Wall -Wextra -Werror)
make -C firmware/ae350 clean all

# Run AE350 firmware unit, co-processor C-vs-Py, OOD & honest-severity tests (13/13 PASS)
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -v firmware/ae350/tests/
```

---

## 6. Gowin V1.9.12.03 Pro Dock Dual-Mode (GUI == CLI) Signoff & PPA

Verified identically on **`GW5AST-LV138FPG676AC1/I0` (Device Version B)** across both **Gowin IDE GUI** (`open_project fpga/healthcare_soc.gprj; run syn; run pnr` with 0 extra Tcl flags, using tracked [healthcare_soc_process_config.json](fpga/impl/healthcare_soc_process_config.json)) and **CLI** ([build_gowin.sh](fpga/scripts/build_gowin.sh)):

- **Dual-Mode DRC & Netlist Parity:** `ERROR = 0`, `EX3937 = 0`, `EX3988 = 0`, `IF0007 = 0`, `IF0005 = 0`, `EX3791 = 0`, `PR2017 = 0`; **`3,741 / 3,741` non-zero `INIT_RAM` rows 100% exact match** between GUI and CLI netlists (global SHA-256 `febb5c24737e9ccf`: `weight_image_rom` `40/40`, `replay_rom{,_0,_1}` `3×6/6`, `gowin_bsram_hamming` `1/1`, `gowin_bsram_twiddle` `1/1`, `text_renderer` `1/1`, plus `gw_itcm` inferred with `0` warnings).
- **Timing Closure Fix:** An initial `-0.665 ns` `apb_pclk` setup path through the 6-level `occupancy == 4096` comparator in [frame_sample_queue.v](rtl/common/frame_sample_queue.v) was closed cleanly with a cycle-identical 1-bit registered `occ_full_r` (proven by SymbiYosys `acq_queue.sby` BMC-32 and Verilator `acq_queue`/`acq_queue_corners`), achieving **`TNS = 0.000`** on all 8 clocks.

| Metric | Prior `BioTF-MinGRU` (`BMEDWGT1 v4`, 112 KB ROM) | **Production `BioTF-MinGRU` + AE350 (`BMEDWGT1 v5`, 80 KB ROM, H1–H5)** | Gate / Margin |
|---|---|---|---|
| **BSRAM (`18 Kb` Blocks)** | `253 / 340` (`75%`) | **`227 / 340` (`67%` [`66.8%`], `-26` BSRAMs)** *(SP `66`, SDPB `70`, pROM `59`)* | **PASS (`≤ 70%`)** |
| **CLS Slices** | `22,069 / 69,120` (`32%`) | **`23,611 / 69,120` (`35%`)** | **PASS (`≤ 45%`)** |
| **Logic (LUT + ALU)** | `25,313 / 138,240` (`19%`) | **`26,173 / 138,240` (`19%`)** (`21,373` LUT + `4,800` ALU) | **PASS** |
| **Registers (FF / Latch)** | `21,127 / 139,140` (`16%`, `0 Latch`) | **`23,000 / 139,140` (`17%`, `0 Latch`)** (`22,991` Logic + `9` I/O FF) | **PASS (`0` Latch)** |
| **DSP Blocks** | `18.5 / 298` (`7%`) | **`18.5 / 298` (`7%`, `0` new DSPs)** | **PASS (`≤ 25%`)** |
| **I/O, AE350 & Clocks** | `99/312`, `1/1`, `PRIMARY 7/8`, `LW 8/8` | **`99 / 312` (`32%`) · `AE350_SOC 1/1` · `PRIMARY 7/8` (`88%`), `LW 8/8` (`100%`) · `PLL 3/12`, `DDRDLL 1/4`** | **PASS** |
| **SDC Constraints** | `69 / 69` Active | **`69 / 69` `Actived` (`0 Non-Actived`)**, `78,404` paths / `78,261` endpoints | **PASS (`0` blanket groups)** |
| **`apb_pclk` (50.000 MHz)** | `50.013 MHz` (`TNS = 0.000`) | **`50.016 MHz`** (`0` Setup / `0` Hold, **`TNS = 0.000`**) | **PASS (`+0.007 ns` WNS)** |
| **`pixel_clk` (74.250 MHz)** | `83.917 MHz` (`TNS = 0.000`) | **`93.998 MHz`** (`0` Setup / `0` Hold, **`TNS = 0.000`**) | **PASS (`+26.6%` Fmax)** |
| **`ddr_clk_out` (100.000 MHz)** | `172.099 MHz` (`TNS = 0.000`) | **`172.416 MHz`** (`0` Setup / `0` Hold, **`TNS = 0.000`**) | **PASS (`+72.4%` Fmax)** |
| **`clk` / `clk_ddr` (50 / 400 MHz)** | `209.916 / 2240.143 MHz` | **`232.876 / 2240.143 MHz`** (`0` Setup / `0` Hold, **`TNS = 0.000`**) | **PASS (`4.66× / 5.60×`)** |
| **Worst Slacks (All 8 Clocks)** | Setup `+0.005 ns` (`TNS = 0.000`) | Setup **`+0.007 ns`** · Hold **`+0.126 ns`** · Rec **`+4.567 ns`** · Rem **`+0.253 ns`** · MPW **`+2.123 ns`** | **0 Violations (`TNS = 0.000`)** |
| **Vectorless Power (`power.html`)** | `682.189 mW` (`T_j = 33.338 °C`) | **`668.086 mW`** (Dynamic `571.617 mW`, Quiescent `96.468 mW`; **`T_j = 33.165 °C`**, max ambient `76.835 °C`) | **PASS (`-14.1 mW`)** |
| **Inference & Prefetch Latency** | `256,837 cyc` (`5.14 ms`) / `~0.697 ms` | **4-ch EMG `246,613 cyc` (`4.932 ms`) · 1-ch ECG & EEG `256,837 cyc` (`5.137 ms`)** · `832`-beat prefetch **`~0.566 ms`** | **PASS (`<0.5%` duty)** |
| **Bitstreams (`.fs`, `41,561,605 B`)** | `41,943,301 B` (`093c7853...`) | GUI SHA-256 **`1bdb60d5ee4dc2e3ad023a57a53db1573d9f50682cdd89e663280e7bc9c4db5f`** · CLI SHA-256 **`0cd315a85e1e8552572d3e1141309f0a93605b053ce23f64342932ad6ab2beb9`** | **GUI == CLI (`INIT_RAM` 100%)** |

---

## 7. Verification Suite (`pyuvm`, Real Parity, Formal, Mutation & Coverage)

### 7.1 Verification Signoff Matrix

| Verification Suite | Tool / Config | Result | Verified Scope |
|---|---|---|---|
| **Preflight, Config & CDC Audit** | [check_configuration.py](verification/scripts/check_configuration.py), [audit_cdc_inventory.py](verification/scripts/audit_cdc_inventory.py) | **PASS** | `29` owned RTL sources, `10` ROM definitions, `BMEDWGT1 v5` `80 KB` (`81,920 B`), `26,624 B` tile, `832` DDR3 beats, CSRs `0x0224..0x0260` + `0x4000..0x5FFF`, honest severity (`ECG=1, EEG/EMG=0xFF`); CDC `30` checks, `6/6` negative tests, `36` crossings |
| **Pytest Software, ML, HIL & FW** | `pytest` | **`363 / 363` PASS** | **`77`** ML (`BioTF-MinGRU` contract, AE350 decoders, dataset provenance, hardware-STE, `BMEDWGT1 v5`) + **`286`** DV/FW (`273` HIL + Release contracts + **`13`** AE350 firmware) |
| **Verilator Lint (`make lint`)** | Verilator `-Wall` | **`12 / 12` PASS** | Zero errors, zero unreviewed warnings across all targets |
| **Icarus Verilog Regression** | Icarus + cocotb (`SIM=icarus`) | **`26 / 26` DUTs PASS** | Full 4-state regression (`0` FAIL), including `cnn_engine` and `3 / 3` `ae350_cosim` in Icarus |
| **Verilator SVA Assertions** | `make assertions` (`ASSERT=1`) | **`11 / 11` DUTs PASS** | `43` SVA asserts, `21` covers, `0` violations across all 10 bind checkers |
| **`pyuvm` UVM Regression & Coverage** | Verilator + `pyuvm` + SVA | **`82 / 82` (`100.0%`)** | `uvm_apb_ral` (`0x0230..0x0260`, `0x4000..0x5FFF` RO, `26,624 B` CRC), `uvm_biomed_soc` (3/3 seeds, `832`-beat DDR3 + `fc1[48]`/`tile_mode` scoreboard), `uvm_serial_protocols`, `unbiased_real_parity`; passive-monitor coverage across 5 runs / **`85,205` txns** (Single `28/28`, Cross `44/44`, Transition `10/10`) |
| **Unbiased Held-Out Real Parity** | `unbiased_real_parity` (Verilator+SVA) | **`90 / 90` (`100.0%`)** | EEG `30/30` (`256,837` cyc = `5.137 ms`), ECG `30/30` (`256,837` cyc = `5.137 ms`), EMG `30/30` (`246,613` cyc = `4.932 ms`) held-out real patients bit-exact across `fc1[48]`, `logits[6]`, `class`, `margin`, `0x0224`, `0x0228`, `0x0260`, `REG_RAW_BUF_WIN`, and `0xE7F0..0xE7FC` |
| **AE350 C-FW ↔ RTL APB3 Co-Sim** | `ae350_cosim` (Verilator & Icarus) | **`3 / 3` PASS** (both sims) | Cycle-exact (`9,041` APB txns, `4,992` DDR3 beats = `6×832` w/ cache hit): (1) Critical ECG `AFIB AFL` + AE350 Pan-Tompkins RR/MLP fusion (`94.0 bpm / 13 beats`); (2) Honest severity (`STAGE N3` + 4-ch EMG stay Normal; live EMG `fc1[48]` `cal capture 0/1/5` + `cal fit` + `RIDGE`/`PROTO`); (3) Live 7-axis OOD `ABSTAIN` (flatline + rail `2048` + low-margin `2 < 5` + 3-frame drop + clean recovery) |
| **SymbiYosys + Z3 Formal BMC** | `make formal REQUIRE_FORMAL=1` | **`8 / 8` PASS (`163` asserts / `37` covers)** | `threshold_proc` (`2/0`), `decision_layer` (`15/3`), `cdc_bus_handshake` (`23/3`), `acq_queue` (`8/3`, post-`occ_full_r` fix), `ddr_adapter_dynamic32` (`19/8`), `ddr_prefetch_dynamic` (`13/6`), `scheduler_safety` (`65/7`), `scheduler_liveness` (`18/7`), `15` assumes |
| **RTL Mutation Sanity Gate** | `make mutation_gate` | **`6 / 6` KILLED (`100.0%`)** | `0` survived, `0` build errors, `rtl/` SHA-256 bit-for-bit untouched |
| **Verilator Line & Toggle Coverage** | `coverage_code` & `coverage_toggle` | **Owned Line `95.98%` · Core Line `96.25%` / Toggle `76.94%`** | Owned deployment-top (`44/44` DUTs, `29` owned sources / `31` modules, `denominator_complete=True`): **`3,990 / 4,157` (`95.98%`)**; Core 16 Verilator+SVA suites: **Line `1,180 / 1,226` (`96.25%`)**, **Toggle `27,029 / 35,132` (`76.94%`)** |

### 7.2 Exact Reproduction Commands

Every runner writes to an isolated output directory (`RUN_ROOT` / `GOWIN_BUILD_ROOT`) without polluting the Git tree:

```bash
# 1. Preflight, BMEDWGT1 v5 provenance & CDC structural audit
PYTHONDONTWRITEBYTECODE=1 python3 ml/quantization/pack_weight_image.py --check
PYTHONDONTWRITEBYTECODE=1 python3 verification/scripts/check_configuration.py
PYTHONDONTWRITEBYTECODE=1 python3 verification/scripts/audit_cdc_inventory.py --self-test --out /tmp/hc_cdc_audit.json

# 2. Software, ML, HIL, AE350 firmware, release contract & ESP32-S3 host checks (363/363 pytests)
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -o cache_dir=/tmp/hc_pytest \
  ml/tests/ verification/hil/tests/ firmware/ae350/tests/ verification/tests/release/
PYTHONDONTWRITEBYTECODE=1 python3 firmware/esp32_stimulus/run_checks.py --out /tmp/hc_esp32_checks

# 3. RTL lint, Icarus, Verilator, AE350 co-sim, SVA, pyuvm, mutation gate, coverage & formal BMC
export RUN_ROOT="/tmp/hc_dv_$(date -u +%Y%m%dT%H%M%S)"
make -C verification lint RUN_ROOT="$RUN_ROOT"
make -C verification regression SIM=icarus WAVES=0 RUN_ROOT="$RUN_ROOT"
make -C verification run_test DUT=ae350_cosim SIM=verilator WAVES=0 RUN_ROOT="$RUN_ROOT"
make -C verification assertions RUN_ROOT="$RUN_ROOT"
make -C verification uvm_regression RUN_ROOT="$RUN_ROOT"
make -C verification mutation_gate RUN_ROOT="$RUN_ROOT"
make -C verification coverage_code RUN_ROOT="$RUN_ROOT"
make -C verification coverage_toggle RUN_ROOT="$RUN_ROOT"
make -C verification formal REQUIRE_FORMAL=1 RUN_ROOT="$RUN_ROOT"

# 4. Gowin V1.9.12.03 Pro Dock FPGA flow (CLI or open fpga/healthcare_soc.gprj directly in Gowin IDE GUI)
make -C firmware/ae350 all
GOWIN_BUILD_ROOT="/tmp/hc_gowin_$(date -u +%Y%m%dT%H%M%S)" GOWIN_RUN_STAGE=all ./fpga/scripts/build_gowin.sh
```

---

## 8. ESP32-S3 External Stimulus Firmware & Physical L3 HIL Protocol

### 8.1 PMOD1 (`J24`) Wiring & Synced Real PhysioNet Replay Cases ([firmware/esp32_stimulus/](firmware/esp32_stimulus/))

The ESP32-S3 continuous stimulus node embeds the 3×6,144-sample held-out real clinical replay ROMs (`Case 1 Normal: W/SR/Rest`, `Case 2 Abnormal: N2/SBRAD/WristExt`, `Case 3 Critical: N3/AFIB_AFL/HandClose`; **`0` SPI clip candidates** across all 18,432 samples, [samples_manifest.json](firmware/esp32_stimulus/samples_manifest.json) SHA-256 verified) and streams EEG/ECG over SPI Mode 0, EMG over UART, and SpO₂/Temp at `1 Hz` over I²C via a 64-bit monotonic `esp_timer_get_time()` rational deadline scheduler (`stimulus.h` wire schedule `256 / 500 / 1,000 Hz`; FPGA acquires sample-rate-agnostic 2,048-sample frames):

| ESP32-S3 GPIO | Direction & Signal | Pro Dock `J24` Pin | FPGA Pad | Protocol Contract |
|---:|---|---:|---|---|
| `GPIO 4` | `CS` → `spi_cs_n` | 11 | `C24` | **SPI Mode 0**, 500 kHz (FPGA envelope ≤1 MHz), MSB-first, 16-bit/CS: `{type[3:0], adc[11:0]}` |
| `GPIO 5` | `SCK` → `spi_sck` | 9 | `E25` | `type=0x0` EEG, `type=0x8` ECG; `adc = sample + 2048` (`-2048..2047`, 0 clipping) |
| `GPIO 6` | `MOSI` → `spi_mosi` | 7 | `L17` | CS setup/hold 2 µs; values outside 12-bit signed stop run |
| `GPIO 7` | `TX` → `uart_rx_emg` | 5 | `H14` | **UART 115200 8N1**: 4 bytes `0xAA, hi, lo, (hi XOR lo)` (signed INT16 EMG) |
| `GPIO 8` | `RX` ← `uart_tx_debug` | 12 | `B24` | Optional 133 B `healthcare.telemetry.v1` capture into USB logs |
| `GPIO 9` | `SDA` ↔ `i2c_sda` | 10 | `D25` | **I²C 100 kHz**, 7-bit addr `0x48` (`0x90` write), single-byte writes: reg `0x00`=SpO₂, `0x01`=Temp×2 |
| `GPIO 10` | `SCL` → `i2c_scl` | 8 | `L18` | **External 3.3V pull-ups required on SDA/SCL** (`J24` has no on-board pull-ups) |
| `GND` | Common reference | 3 or 4 | `GND` | **Separate USB power + common GND only — do NOT bridge 3.3V rails, never use PMOD0 or 1.5V DDR pins** |

```bash
# Verify embedded samples.h matches rtl/roms/replay_{eeg,ecg,emg}.hex and run host checks (6/6 PASS)
python3 firmware/esp32_stimulus/generate_samples.py --check
python3 firmware/esp32_stimulus/run_checks.py --out /tmp/esp32_host_check

# Verified ESP32-S3 Arduino compile (0 warnings, 376,266 B flash / 28,560 B RAM)
arduino-cli compile \
  --fqbn 'esp32:esp32:esp32s3:CDCOnBoot=cdc,USBMode=hwcdc' \
  --warnings all firmware/esp32_stimulus/stimulus_node
```

### 8.2 Offline HIL Verification Toolkit ([verification/hil/](verification/hil/)) & Physical L3 Checklist

All offline HIL tools (`wire`, `oracle`, `compare`, `telemetry`, `reset_journal`, `measurements`) are updated to `26,624 B` `BioTF-MinGRU` tiles, `stft64-aclog`, and `BMEDWGT1 v5` CRC-32 `model_id` tags, and enforce `l3_signoff = false` unless real `BOARD_CAPTURE` evidence is provided:

- **Physical L3 Hardware Bring-Up Checklist (`BLOCKED` — pending physical Tang Mega 138K Pro Dock + ESP32-S3 hardware):**
  - **H01–H03:** Complete [board_profile_template.json](verification/hil/board_profile_template.json), capture Gowin Programmer JTAG log + `healthcare_soc.fs` SHA-256 (`1bdb60d5...` GUI / `0cd315a8...` CLI), and verify physical 32-bit DDR3 calibration + 3×`26,624 B` readback CRCs (`0x3d335963` / `0x618492cc` / `0x569a2200`).
  - **H04–H06:** Stream ESP32-S3 over PMOD1 `J24` and match against `oracle.json` via LA + GAO, confirm physical 720p60 DVI monitor lock + honest clinical OSD HUD + live `ABSTAIN` banner on cable disconnect/flatline, and verify fault recovery.
  - **H07–H08:** Record calibrated rail/board `V×I` power (never substituting vectorless `668.086 mW` estimates) and endpoint latency, 20 true power-cycled cold boots ([cold_boot_roster_template.csv](verification/hil/cold_boot_roster_template.csv)), and continuous **≥8-hour** nominal-rate soak logged against the persistent SQLite host reset journal.

---

## 9. Transparent Remaining Physical-Hardware & Clinical Boundaries

1. **Physical L3 Board Bring-Up (`BLOCKED` — physical hardware not attached):** Physical Tang Mega 138K Pro Dock + ESP32-S3 wiring, JTAG programming, physical 32-bit DDR3 calibration/readback, live PMOD1 capture vs. oracle, physical DVI monitor verification, calibrated rail power/latency measurements, 20 cold boots, and ≥8-hour soak remain to be executed on physical silicon.
2. **Biomedical Analog Front-End (AFE) & Patient Safety:** Current ingress is digital SPI/UART/I²C; patient electrodes, instrumentation amplifiers, galvanic isolation, ESD/EMC protection, and medical-grade PCB safety are outside this repository.
3. **Clinical Accuracy & Regulatory Scope:** Deployed `BioTF-MinGRU` + AE350 weights achieve `92.86%` ECG (`0.9791` zero-shot `CinC 2017` AFib AUROC), `83.35%` `Sleep-EDF-78` / `76.19%` `HMC-151` EEG, and `83.50% → 91.67%` `GRABMyo` (`80.59% → 84.39%` external `EMG-EPN-612`) strictly as an open-source FPGA edge research prototype under a `26,624 B` / `8-DSP` / `64 KB` ITCM budget. Prospective multi-center clinical trials, calibrated clinical probability curves, multi-lead diagnostic certification, and regulatory clearance (IEC 62304 / ISO 13485 / FDA / CE) remain outside this project.

---

## License

Original RTL, RV32IMAC firmware, Python ML/HIL tooling, ESP32-S3 stimulus firmware, and verification harnesses are released under the **MIT License** ([LICENSE](LICENSE)). Gowin vendor IP files (`RiscV_AE350_SOC`, `DDR3_Memory_Interface_Top`, `DVI_TX_Top`, PLL/BSRAM primitives) remain subject to Gowin Semiconductor EDA licensing terms.
