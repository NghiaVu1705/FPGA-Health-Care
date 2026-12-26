# FPGA HealthCare System — Edge Multi-Modal `BioTF-MinGRU` Biomedical Monitoring SoC

An edge multi-modal biomedical monitoring System-on-Chip targeting the **Sipeed Tang Mega 138K Pro Dock** (`GW5AST-LV138FPG676AC1/I0`, Device Version B). The design pairs Gowin's hardened **800 MHz RISC-V `AE350_SOC` (RV32IMAC)** with a deterministic FPGA data-plane that acquires **EEG (256 Hz)**, **ECG (500 Hz)**, **EMG (1,000 Hz)**, and **SpO₂ / Temperature (1 Hz)**, executes a bit-exact **AC-Log 64-point STFT (`stft64-aclog`)** alongside a unified **8-DSP SIMD INT8 `BioTF-MinGRU`** accelerator (Dual-Branch Raw 1D Multi-Scale Dilated ResTCN + Q0.7 0-LUT Convex-Shift `Bi-MinGRU` + 2D Spectral CNN, `24,560` weights / `32 KB` tile / `5.14 ms @ 50 MHz`) backed by **1 GB 32-bit DDR3** and a **112 KB `BMEDWGT1 v4`** CRC-32 boot ROM, enforces a **live 4D / 7-axis on-chip OOD abstention guard**, performs **honest 5-source clinical severity fusion**, emits **10 Hz binary telemetry** plus an interactive **USB-UART CLI**, and renders a real-time **720p60 DVI/HDMI** waveform and OSD HUD.

> **Non-Medical Research & Physical-Hardware Disclaimer**
> This repository is an academic research and engineering prototype. It is **not** a cleared or certified medical device and **must not** be used for clinical diagnosis, patient monitoring, triage, or treatment decisions. Primary INT8 weights are evaluated strictly on **real open-access, patient-disjoint PhysioNet clinical cohorts** (`PTB-XL v1.0.3` + `MIT-BIH NSTDB` + `CinC 2017`, `HMC Sleep Staging v1.1`, `GRABMyo v1.1.0`) alongside an archived synthetic regression baseline (`ml/reports/synthetic_benchmark_report.json`). Biomedical analog front-ends (AFEs), patient galvanic isolation, prospective clinical validation, regulatory certification, and **physical L3 Tang Mega 138K Pro Dock + ESP32-S3 hardware bring-up** remain outside the verified scope below (`L3 = BLOCKED` until physical hardware is attached).

---

## Key Verified Metrics Snapshot

| Domain | Headline Result | Scope / Evidence Artifact |
|---|---|---|
| **Gowin Pro Dock PnR (`V1.9.12.03`, GUI + CLI)** | **CLS `22,069` (`32%`)** · Logic `25,313` (`19%`) · FF `21,127` (`16%`, **0 Latch**) · **DSP `18.5 / 298` (`7%`)** · **BSRAM `253 / 340` (`75%`)** · Power **`682.189 mW`** | `GW5AST-LV138FPG676AC1/I0` Dev B, dual-mode GUI (`healthcare_soc.gprj`) + CLI (`build_gowin.sh`), **`3,760 / 3,760`** `INIT_RAM` exact match, `.fs` **`41,943,301` B**, SHA-256 `093c7853...` |
| **Static Timing Analysis (STA)** | **`69 / 69` SDC Active (`0 Non-Actived`)** · **0 Setup (`+0.005 ns`) / 0 Hold (`+0.126 ns`) / 0 Rec (`+4.453 ns`) / 0 Rem (`+0.258 ns`) / 0 MPW (`+2.123 ns`)**, **`TNS = 0.000`** | `apb_pclk` `50.013 MHz`, `pixel_clk` `83.917 MHz`, `ddr_clk_out` `172.099 MHz`, `clk` `209.916 MHz`, `clk_ddr` `2240.143 MHz`; **0** blanket `set_clock_groups` |
| **Upgraded 3-Seed Real PhysioNet INT8 ML** | **ECG `69.61 ± 1.16%`** (dep. **`68.27%`**, `+23.45 pp`) · **EEG `67.23 ± 0.17%`** (dep. **`67.29%`**, `+43.48 pp`) · **EMG `65.08 ± 1.09%`** (dep. **`66.33%`**, `+37.76 pp`; cross-day **`63.44%`**) | `BioTF-MinGRU` (`24,560` INT8 W / `32 KB` tile / `256,837 cyc` = **`5.14 ms @ 50 MHz`**), `64,424` clinical windows, fixed ADC gain, 0% patient leakage, multi-ch KD (`ml/reports/real_physionet_report.json`) |
| **Robustness & Live 4D / 7-Axis OOD Guard** | Combined NSTDB `bw+ma+em` **`67.15%` @ 12 dB** (`−1.12 pp`) · **CinC 2017 real noisy OOD AUROC `0.8372`** · Noise AUROC `0.954–1.000` · **4/4 flatline/DC/rail faults rejected** | Hardware CSRs `REG_ACCEL_SIG_ENERGY (0x0224)` + `REG_ACCEL_CLIP_STAT (0x0228)` checked vs CRC-protected `0x7FF0..0x7FFF` tile envelope in AE350 (`ml/reports/robustness_report.json`) |
| **`pyuvm`, Parity, Coverage & Mutation DV** | **`pyuvm` `75 / 75` (`100.0%`)** across `104,402` txns · **Unbiased Real Parity `90 / 90` (`100.0%`)** · **Mutation `6 / 6` KILLED** · Owned Line **`96.04%`** · Core Line/Toggle **`96.55%` / `76.48%`** | `verification/env/` (35-CSR RAL + 32 KB window + `0x0224`/`0x0228`, 1,024-beat DDR3, serial agents); `ml/reports/unbiased_rtl_parity_vectors.npz` |
| **RTL Sim, SVA, Lint & Formal BMC** | Lint **`12 / 12`** · Icarus **`26 / 26`** (`51` cases) · Verilator **`44 / 44`** (`94` cases) · SVA **`11 / 11`** (`26` cases) · **SymbiYosys Formal `8 / 8`** (**`163` asserts / `37` covers**) | Zero SVA violations, zero `-Wall` lint warnings, zero formal failures (`make -C verification formal REQUIRE_FORMAL=1`) |
| **AE350 FW, Co-Sim, Pytest & ESP32-S3** | AE350 ELF **`11,880 B`** (`0` warn) · **AE350 Co-Sim `3 / 3` PASS** (Verilator + Icarus) · Pytest **`348 / 348`** (`281` DV/FW + `67` ML) · ESP32-S3 **`6 / 6`** + `0`-warn build | Honest severity (`ECG MI` Critical; EEG Sleep & EMG Gesture Normal) + live `HEALTH_ABSTAIN(8)` verified; **Physical Board L3 remains BLOCKED** |

---

## 1. Repository Layout (Canonical Single-Markdown Structure)

The repository maintains **strictly one tracked Markdown file (`README.md`)**, zero `v1..v4` version suffixes in tracked filenames, zero duplicate ROM mirrors, and zero large raw `.npy`/`.fs` binaries in Git:

```text
HealthCare_System/
├── README.md                          # Single canonical Markdown specification, results & build guide
├── LICENSE                            # MIT License (original code; vendor IP under Gowin EDA terms)
├── .github/workflows/ci.yml           # Full CI: ML, config, CDC, HIL, ESP32, AE350, lint, Icarus, Verilator, SVA, pyuvm, mutation, coverage, formal
│
├── ml/                                # Clinical PhysioNet ETL, BioTF-MinGRU model, KD/STE training, robustness & BMEDWGT1 v4 packing
│   ├── datasets/                      # fetch_real_datasets.py, process_ecg.py, process_eeg_hmc.py, process_emg_grabmyo.py, verify_and_metadata.py, extract_sample.py
│   ├── data/                          # dataset_metadata.json, real/dataset_metadata.json + .gitignore (raw *.npy kept out of Git)
│   ├── preprocess/stft_transform.py   # Bit-exact stft64-aclog golden model (AC-Sqrt LUT + Col-0 hop log2-gain + signal quality)
│   ├── common/                        # BioTF-MinGRU PyTorch model.py, integer cnn_reference.py, 32 KB weight_image.py, dataset_utils.py
│   ├── training/                      # train.py (multi-ch KD + NSTDB aug), hardware_finetune.py, inference.py, evaluate_robustness.py, run_real_benchmark.py
│   ├── quantization/                  # export_weights.py (32 KB tile + 16 B OOD envelope), pack_weight_image.py (BMEDWGT1 v4 112 KB)
│   ├── checkpoints/                   # Val-selected float, QAT & hardware-STE checkpoints + JSON summaries
│   ├── weights/                       # 32,768 B INT8 hex tiles, BMEDWGT1 v4 binary (99,357 B) & cryptographic manifest
│   ├── reports/                       # real_physionet_report.json, robustness_report.json, synthetic_benchmark_report.json, unbiased_rtl_parity_vectors.npz (250 KB)
│   └── tests/                         # 67 ML, bit-exact contract, dataset provenance & weight-container pytests
│
├── rtl/                               # Synthesizable Verilog-2001 FPGA SoC RTL & vendor IP wrappers
│   ├── top/healthcare_soc_top.v       # Pro Dock top (ENABLE_AE350=1 silicon / =0 stub simulation)
│   ├── soc/biomed_ai_subsystem.v      # APB3 CSR slave (0xF800_0000), 32 KB window (0x8000..0xFFFF), OOD CSRs, honest severity, RR scheduler
│   ├── dsp/                           # stft_top.v (Tap-1 raw read port + Tap-2 AC-Log STFT + MAV/AC/Rail stats), fft_radix2_64.v
│   ├── ai/                            # Unified 8-DSP SIMD BioTF-MinGRU accelerator (cnn_engine.v, cnn_top.v)
│   ├── decision/                      # Vitals threshold (threshold_proc.v) & 5-source fusion (decision_layer.v)
│   ├── memory/                        # weight_boot_loader (112 KB split 64+32+16 KB ROM), ddr3_burst_writer, ddr3_weight_prefetcher (1,024 beats), weight_cache (32 KB)
│   ├── peripherals/                   # spi_slave (Mode 0), uart_{rx,tx,top} (115200 8N1), i2c_slave (0x48)
│   ├── display/                       # vga_timing (720p60), waveform_display, osd_overlay (honest PhysioNet labels + ABSTAIN), text_renderer
│   ├── common/                        # sdp_ram, sync_fifo, frame_sample_queue, ddr_native_cdc_adapter, cdc_bus_handshake, healthcare_telemetry, replay_sample_source, reset_sync
│   ├── ip/                            # ae350/, bsram/, ddr3/ (32-bit Pro Dock), dvi_tx/, pll/
│   └── roms/                          # Canonical ROMs: biomed_weights.hex (112 KB), {eeg,ecg,emg}/cnn_weights.{hex,mi} (32 KB), replay_{eeg,ecg,emg}.hex, font & STFT ROMs
│
├── fpga/                              # Gowin V1.9.12.03 Pro Dock dual-mode GUI + CLI flow
│   ├── healthcare_soc.gprj            # Direct Gowin IDE GUI project (1:1 INIT_RAM lockstep with CLI)
│   ├── impl/healthcare_soc_process_config.json  # Tracked GUI process settings (TopModule, IncludePath, CPU=true for N16)
│   ├── constraints/                   # tang_mega_138k_pro.cst (FPG676A pins + INS_LOC), tang_mega_138k_pro.sdc (69/69 Active)
│   └── scripts/                       # build_gowin.tcl & build_gowin.sh (prepare | syn | all)
│
├── firmware/                          # Bare-metal AE350 RV32IMAC & ESP32-S3 stimulus firmware
│   ├── ae350/                         # RV32IMAC firmware (build/itcm0..3 tracked), live 7-axis OOD guard, honest severity, CLI, host co-sim & tests
│   └── esp32_stimulus/                # ESP32-S3 stimulus_node/ sketch synced to real PhysioNet replay ROMs, host checks & tests
│
└── verification/                      # pyuvm, cocotb, SVA, mutation, Line+Toggle cov, SymbiYosys formal & offline HIL
    ├── Makefile, filelists/           # Unified Verilator / Icarus runner (uvm_regression, mutation_gate, coverage_code, coverage_toggle, formal)
    ├── env/                           # Reusable pyuvm agents (APB+RAL, 1,024-beat DDR3, SPI/UART/I2C), passive SocMonitor, Scoreboards, Coverage
    ├── tests/                         # unit/, subsystem/ (incl. 90/90 unbiased_real_parity), memory/, integration/ (incl. 3/3 ae350_cosim), uvm/, native/, release/
    ├── formal/                        # 8 SymbiYosys + Z3 BMC harnesses (163 asserts, 37 covers)
    ├── sva/                           # 10 Verilator SVA bind checkers (incl. biomed_ai_subsystem_sva.sv, ddr3_weight_prefetcher_sva.sv)
    ├── models/                        # ae350_apb_bfm.v, ae350_cosim_tb.v, serial_protocols_tb.v, gowin_ip_models.v
    ├── hil/                           # Offline HIL wire/oracle/compare/telemetry/reset_journal/measurements
    ├── coverage/                      # coverage_plan.json, functional_coverage.py, coverage_gate.py
    └── scripts/                       # check_configuration, audit_cdc_inventory, run_mutation_sanity, run_formal, run_signoff
```

---

## 2. `BioTF-MinGRU` Architecture & Hardware/ML Co-Design

### 2.1 Root-Cause Analysis of the Prior Ceiling & Literature Grounding (2020–2026)

Diagnostic ablations on patient-disjoint PhysioNet data proved why the legacy 64-point STFT + 1,040-weight `TinyCNN-v2` capped at `44.82%` ECG / `23.81%` EEG / `28.57%` EMG:

1. **STFT Phase & Envelope Destruction (`stft64-corrected-v2`):** On 500 Hz ECG (bin width `7.81 Hz`), `34.05%` of total spectrogram energy was trapped in `bin 0` (local DC offset), crushing AC bins (`ac_mean = 3.46`), while bins `7..31` (`78%` of the image) were near-dead (`entropy 5.990 → 2.746 bits`). Even scaling a 2D-STFT CNN `16×` (`16.7K` params) capped at `47.81%` ECG accuracy with **`0.00%` drop on inverted Lead II (`-x[n]`)**, whereas a half-size (`9.2K`) Raw-1D ResTCN reached `50.77%` and collapsed to random chance (`20.97%`) on `-x[n]`, proving cardiac pathology (`MI`/`STTC`/`CD`) fundamentally requires signed P-QRS-T polarity erased by magnitude spectrograms. Meanwhile, per-hop `norm_shift(max_mag)` destroyed intra-window EMG burst RMS (`corr = 0.116`) and EEG delta/REM amplitude contrast (`corr = -0.327`).
2. **Dataset & Normalization Traps:** Per-window `p99.5` amplitude normalization erased ECG LVH (`HYP`) R-wave voltage, EEG N3 (`>75 µV`) vs N1/REM contrast, and EMG contraction dynamic range (`10×–22×`), while `EEGMMIDB` runs `R03..R06` interleaved unparsed EDF+ TAL `T0` REST segments (`50.4%`) across 8 s windows.
3. **2020–2026 Literature Foundation:**
   - **Raw 1D vs. 2D STFT on Edge ECG/EEG/EMG:** Strodthoff et al. (*IEEE JBHI* 2021) and Mehari & Strodthoff (2023; S4 reaches `0.9417` AUROC on 12-lead PTB-XL, showing `100 Hz ≈ 500 Hz` and 3 s saturation → justifying a stride-2/pool-2 1D stem with zero information loss); Narotamo et al. (*BSPC* 2024); Pham et al. (*MINA*, *IEEE TCAS-I* 2025); Farag (*Sensors* 2023, 15 KB 1D CNN inter-patient ECG); Lu et al. (*IEEE TCAS-I* 2022, 9 DSP / 5.5 BRAM FPGA ECG); `XSleepNet` (*IEEE TPAMI* 2022, dual raw+STFT fusion), `TinySleepNet`, `AttnSleep`, Sun et al. (FPGA INT8 CNN+BiLSTM), `EEG-TCNet`; Aarotale & Rattani (*IEEE BIBM* 2024, GRABMyo 1D Dilated CNN).
   - **Cross-Channel Knowledge Distillation (0 Extra FPGA Cost):** *WearECG* (2026) and *BiMa-ECGSR* (2026) document the single-lead precordial ceiling on PTB-XL; Su et al. (*Sensors*/arXiv 2025/2026) close this via `12→1` lead KD, mirrored by Nyamoradi & Fathi (2026, `22→1` EEG KD) and Qiu et al. (*JNE* 2026, multi→few-channel sEMG KD).
   - **Hardware-Friendly Recurrence, SNNs & Integer Quantization:** `minGRU` (Feng et al. 2024) removes the previous hidden state from gate projections (1/3 the weights of GRU, zero recurrent GEMMs); `2QGRU` (Molina Fernandez 2026) and `LightMamba` (Wei *DATE* 2025) validate shift/PoT sequence mixing; Menon et al. (*ICLR* 2021) Logit Adjustment and Jacob et al. (*CVPR* 2018) integer-only requantization preserve tail recall under INT8. By contrast, LIF SNN accelerators (Scrugli et al. *DATE* 2024 / *IEEE TBCAS* 2025; Busia et al. `SYNtzulu` *IEEE TBCAS* 2025) target 0-DSP coin-cell FPGAs (e.g., iCE40), while rate-coded spikes (*SparrowSNN* 2024) multiply BRAM weight reads and lose 1–4 pp patient-disjoint multi-class F1.

### 2.2 Head-to-Head 3-Seed Architecture Benchmark & Why `Bi-MinGRU` Beat `LIF-SNN`

Before committing RTL, all four candidate families were benchmarked head-to-head across 3 seeds in bit-exact hardware INT8 + STE on identical patient-disjoint splits (`ml/data/real/` baseline prior to dataset expansion):

| Candidate Model (Strict Patient-Disjoint Baseline) | INT8 Weights (Tile) | MACs | Est. Core FPGA & Latency | **ECG INT8 3-Seed** *(Depl / F1)* | **EMG INT8 3-Seed** *(Depl / F1)* | **EEG\* INT8 3-Seed** *(Depl / F1)* |
|---|---:|---:|---|---|---|---|
| **0. `TinyCNN-v2` (Legacy 2D-STFT)** | `1,040` (`1.2 KB`) | `0.13M` | `1+5 DSP / 14 BSRAM` · `2.55 ms` | `44.24 ± 1.42%` *(44.82 / 39.52%)* | `30.16 ± 3.28%` *(28.57 / 28.74%)* | `23.33 ± 1.26%` *(23.81 / 23.19%)* |
| **A. `MS-1D-ResTCN` (Raw 1D `k=3,7,15`, `d=1..8`)** | `11,584` (`13.0 KB`) | `1.60M` | `8 DSP / 16 BSRAM` · `4.50 ms` | `51.15 ± 0.91%` *(51.50 / 48.34%)* | `46.63 ± 0.69%` *(47.02 / 47.44%)* | **`32.54 ± 1.80%`** *(**33.81 / 32.88%**)* |
| **B. `Dual-1D2D-Fusion` (Raw 1D + AC-Log STFT)** | `18,536` (`19.9 KB`) | `1.31M` | `8+5 DSP / 24 BSRAM` · `4.90 ms` | `51.92 ± 2.28%` *(54.38 / **50.23%**)* | `43.85 ± 1.24%` *(43.45 / 41.16%)* | `31.11 ± 2.35%` *(29.52 / 24.37%)* |
| **C. `CNN-BiMinGRU` (1D-CNN + Q0.7 Shift BiMinGRU)** | **`8,864`** (**`10.1 KB`**) | **`1.22M`** | `8 DSP / 16 BSRAM` (**0 LUT**) · **`3.70 ms`** | **`53.69 ± 0.64%`** *(**54.26** / 49.63%)* | **`48.41 ± 0.34%`** *(**48.21** / 47.34%)* | `29.05 ± 2.97%` *(31.43 / 30.72%)* |
| **D. `CNN-LIF-SNN` (1D-CNN + `T=32` `V-=V>>>2` SNN)** | `11,008` (`12.2 KB`) | `1.43M` | `8 DSP / 16 BSRAM` · `4.20 ms` | `50.96 ± 0.88%` *(51.73 / 47.56%)* | `45.44 ± 3.28%` *(47.62 / 47.88%)* | `29.52 ± 2.97%` *(31.90 / 29.72%)* |

*\*Legacy `EEGMMIDB` before replacing with `HMC Sleep Staging v1.1`.*

**Empirical Verdict (`Bi-MinGRU` vs. `LIF-SNN` on Tang Mega 138K Pro):**
- On a 298-DSP FPGA (`GW5AST-LV138`), `CNN-BiMinGRU` beat `CNN-LIF-SNN` on both ECG (**`+2.73 pp`**, `53.69%` vs `50.96%`) and EMG (**`+2.97 pp`**, `48.41%` vs `45.44%`) with **19.5% fewer weights** (`8,864` vs `11,008`), **14.7% fewer MACs** (`1.22M` vs `1.43M`), **lower 3-seed variance** (`±0.34–0.64%` vs `±0.88–3.28%`), and **zero nonlinear LUT ROMs** via Q0.7 hard-sigmoid shift-convex gating (`h_t = ((128 - z_t)*h_{t-1} + z_t*h~_t + 64) >>> 7`).
- Combining the best of **A** (dilated `d=1..8` multi-scale 1D ResTCN), **B** (upgraded AC-Log 2D STFT branch from `stft_top` for EEG sleep spectral bands), and **C** (0-LUT Q0.7 `Bi-MinGRU` sequence aggregator) yields the deployed **`BioTF-MinGRU`** hybrid topology.

### 2.3 Locked `BioTF-MinGRU` Dataflow & 32 KB Weight Tile Contract

All layers use exact modulo-`2^32` signed `INT32` MAC accumulators + `INT32` bias and 5-bit arithmetic right shifts `s ∈ [0..23]`: `relu_u8 = clamp(acc >>> s, 0, 127)`, `clip_i8 = clamp(acc >>> s, -127, 127)`, and `gate_u8 = clamp((acc >>> s) + 64, 0, 128)`.

1. **Tap 1 — Raw 1D Temporal Branch (`raw[0..2047]` signed INT16 read directly from `stft_top.u_sample_buf`, 0 extra sample BSRAMs):**
   - **Multi-Scale Stem (`s=2`) + Fused `MaxPool1d(2)`:** parallel `stem_k3 (1→4, k=3)`, `stem_k7 (1→4, k=7)`, `stem_k15 (1→8, k=15)` → `(16, 512)` (`8 KB`).
   - **4× Dilated Depthwise-Separable 1D ResTCN Stages:** `dw1(16, k=7, d=1) → pw1(16→32) + Pool2` → `(32, 256)`; `dw2(32, k=7, d=2) → pw2(32→32, clip_i8) + skip → [0,127] + Pool2` → `(32, 128)`; `dw3(32, k=7, d=4) → pw3(32→48) + Pool2` → `(48, 64)`; `dw4(48, k=5, d=8) → pw4(48→48, clip_i8) + skip → [0,127]` → `(48, 64)` + global max pool **`tcn_max[48]`**.
   - **0-LUT Q0.7 Shift-Convex `Bi-MinGRU` (`T=64`, `H=24` fwd + `24` bwd):** `zf/hf/zb/hb` `1×1` projections (`48→24`), recurrence `state = ((128 - z)*state + z*h_tilde + 64) >>> 7` (overflow-free by convexity, `state=0` init), `u = max(0, state)` → **`gru_max[48]`** + **`gru_avg[48] = sum >>> 6`**.
2. **Tap 2 — AC-Log 2D Spectral Branch (`stft64-aclog`, `stft_fingerprint = 9ddef4892a2b6023...`):**
   - Keeps 32×64 Hamming + 64-pt radix-2 DIT FFT + alpha-max `mag[0..31]` intact. Per hop `h=0..31`: excludes `k=0` from `max_ac = max_{k=1..31} mag[k]`, applies 128-entry `SQRT_LUT[v] = floor(sqrt(v*127)+0.5)` on normalized AC bins `1..31`, and encodes hop log2-gain `spec[h, 0] = min(127, 5 * msb_pos)` in column `0`.
   - `c2d1(1→8, 3×3) + Pool2` (`16×16×8`) → `dw2d2(8, 3×3)` → `pw2d2(8→16, 1×1) + Pool2` (`8×8×16`) → 4-band dual time-only frequency-preserving pool (`max` + `sum >>> 4`) → **`spec_feat[128]`**.
3. **Fusion Head & Unified 8-DSP SIMD Engine (`rtl/ai/cnn_engine.v`):**
   - `feat[0..271] = concat(gru_max[48], gru_avg[48], tcn_max[48], spec_feat[128])` → **`fc1 (272 → 48, relu_u8)`** → **`fc2 (48 → 6, clip_i8)`** → lowest-index argmax + `top1_top2_margin` over `active_classes`.
   - Executes on **8 SIMD `MULTADDALU18X18` DSPs** with `2 × 8 KB` ping-pong feature-map BSRAMs and a `32 KB` `weight_cache` in exactly **`256,837` cycles (`5.14 ms @ 50 MHz`)** (`<0.3%` real-time duty cycle; `32 KB` DDR3 prefetch takes `~0.697 ms`).

| Tile Byte Offset (`32,768 B`) | Field | Size | Layout / Notes |
|---|---|---:|---|
| `0 .. 159` | Multi-scale 1D stem (`stem_k3/k7/k15`) | `160 B` | `int8` `(4,3) + (4,7) + (8,15)` |
| `160 .. 6,335` | 4× Dilated 1D DWS-ResTCN (`dw1..pw4`) | `6,176 B` | `int8` `d=1,2,4,8` depthwise + pointwise |
| `6,336 .. 10,943` | `Bi-MinGRU` projections (`zf, hf, zb, hb`) | `4,608 B` | `4 × int8[24][48]` |
| `10,944 .. 11,215` | 2D Spectral CNN (`c2d1, dw2d2, pw2d2`) | `272 B` | `int8` `(8,3,3) + (8,3,3) + (16,8)` |
| `11,216 .. 24,559` | Fusion MLP (`fc1 48×272`, `fc2 6×48`) | `13,344 B` | Total **`24,560`** signed INT8 weights |
| `24,560 .. 26,503` | Layer biases (all 20 layers) | `1,944 B` | `486 × int32` little-endian |
| `26,504 .. 26,523` | Dynamic shifts (all 20 layers) | `20 B` | `20 × uint8` in `0..23` |
| `26,524 .. 32,751` | Zero padding | `6,228 B` | Must be `0x00` (enforced by decoder & CRC-32) |
| `32,752 .. 32,767` (`0x7FF0..0x7FFF`) | **Hardware OOD Calibration Envelope** | `16 B` | `<HBBHHHHHBB`: `magic=0x4F44`, `margin[min,max]`, `ac_q4[min,max]`, `mav[min,max]`, `max_rail_cnt`, `active_classes`, `0` |

### 2.4 `BMEDWGT1 v4` 112 KB Boot Container (`ml/weights/biomed_weights_manifest.json`)

Packed canonically into `rtl/roms/biomed_weights.hex` (`BOOT_ROM_DEPTH = 114,688 B` = `112 KB`, split in RTL as `64 KB + 32 KB + 16 KB` = `56` BSRAMs to avoid Gowin rounding `112 KB` up to `64` BSRAMs). `MAGIC="BMEDWGT1"`, `VERSION=4`, `entry_count=6`, `image_len=99,357 B` (`image_sha256 = f560ea2f6738f9abb51349afc32c08a636481bdc9e6a16c47850ced31d272a90`, `payload_crc32 = 0xb12304bf`, `rom_sha256 = 96f1c8ae6dd6f49257aaa5e376fa7d5fb2d13fde8dca73611306147044fb34e1`). Every model entry binds `dataset_source="real_physionet"`, `patient_disjoint_verified=true`, and all 9 `raw_split_sha256` digests (`train/val/test × x/y/pid`) inside `model_id`:

| Entry | Kind | Flash Offset | DDR Byte Addr | Size | Deployed IEEE CRC-32 | `model_id` SHA-256 Prefix |
|---|---|---:|---:|---:|---|---|
| `eeg_cnn` | `cnn` | `0x00200` (`512`) | `0x0000_0000` | `32,768 B` | **`0x122ee936`** | `73455700cde41c48...` |
| `ecg_cnn` | `cnn` | `0x08200` (`33,280`) | `0x0001_0000` | `32,768 B` | **`0x65a23353`** | `a2143b7eb78f82f8...` |
| `emg_cnn` | `cnn` | `0x10200` (`66,048`) | `0x0002_0000` | `32,768 B` | **`0x4737dc38`** | `ba16e16c1aee5d9b...` |
| `hamming` | `stft` | `0x18200` (`98,816`) | `0x0003_0000` | `64 B` | `0x235b7941` | Local STFT ROM verified |
| `twiddle` | `stft` | `0x18300` (`99,072`) | `0x0003_1000` | `128 B` | `0xca9aaaa6` | Local STFT ROM verified |
| `image_meta` | `descriptor` | `0x18400` (`99,328`) | `0x0003_2000` | `29 B` | `0xdcf7d43f` | Descriptor (`biotfm` v4) |

---

## 3. Upgraded Real Clinical Datasets (0% Patient Leakage, Clean Open Licenses)

All three modalities use **fixed physical ADC gain** (`mV/µV → int16` in `[-2048, 2047]`, DC mean removed only, **no** per-window `p99.5` scaling), **strict 0% patient leakage** (`train ∩ val = train ∩ test = val ∩ test = ∅` on `*_pid.npy`), **multi-channel offline KD teachers**, and **100% commercial-OK open licenses** (`64,424` total windows across `14,760` subjects; raw `.npy` caches stay out of Git via `ml/data/.gitignore`):

| Modality | Open PhysioNet Source, DOI & License | Rate & Physical ADC Gain (`2,048 int16`) | Offline KD Teacher | Subjects (`tr / va / te`) | Windows (`tr / va / te`) | Ordered Classes |
|---|---|---|---|---|---|---|
| **ECG** | **PTB-XL v1.0.3 Full** (`10.13026/kfzx-aw45`, **CC BY 4.0**, official `strat_fold` 1–8/9/10) + **MIT-BIH NSTDB v1.0.0** (`10.13026/C2HS3T`, **ODC-By 1.0**, `bw/ma/em` HTTP) + **CinC 2017 v1.0.0** (`10.13026/C26G6V`, **CC BY 3.0**, `284` noisy `~` OOD) | **500 Hz native** (4.096 s) · Lead II · **`1 mV = 500 counts`** (0.000% test clip; preserves `HYP` R-wave voltage) | **12-lead → 1-lead** (`[N, 12, 512]` f16 @ 125 Hz) | **14,627** (`11,645 / 1,501 / 1,481`) | **32,488** (`25,914 / 3,274 / 3,300`) | `0:NORM`, `1:MI`, `2:STTC`, `3:CD`, `4:HYP`, `5:RESERVED` |
| **EEG** | **HMC Sleep Staging v1.1** (`10.13026/t79q-fr32`, **CC BY 4.0**; replaces broken `EEGMMIDB`) | **256 Hz native** (8.000 s, 0 resampling) · `C4-M1` · **`100 µV = 1000 counts`** (`1.93×–2.27×` N3/REM RMS contrast) | **4-ch → 1-ch** (`F4-M1, C4-M1, O2-M1, C3-M2`) | **90** (`62 / 14 / 14`) | **21,100** (`15,500 / 2,800 / 2,800`) | `0:W`, `1:N1`, `2:N2`, `3:N3`, `4:REM`, `5:RESERVED` |
| **EMG** | **GRABMyo v1.1.0 Full 3-Session** (`10.13026/89dm-f662`, **CC BY 4.0**, 3 sess × 7 trials × 6 gest) | **2,048 → 1,000 Hz** (`resample_poly(125,256)`, 2.048 s) · forearm **`F7-F15`** · **`1 mV = 3000 counts`** (`10.1×–22.7×` `WristExt/Rest` RMS) | **14-pair → 1-pair** (8 forearm + 6 wrist bipolar) | **43** (`30 / 6 / 7`) | **10,836** (`7,560 / 1,512 / 1,764`) | `0:Rest`, `1:WristExt`, `2:WristFlex`, `3:Supination`, `4:HandOpen`, `5:HandClose` |

**Why Excluded Datasets Were Rejected (Live License & Signal Forensics):**
- **`EEGMMIDB`:** Unparsed EDF+ TAL `T0` REST cues (`50.4%`) straddling 8 s windows plus weak single-channel `Cz` motor imagery capped linear & CNN models near Bayes chance (`~25%`); replaced by native-256 Hz `HMC Sleep Staging v1.1`.
- **License / Access Traps:** `Ninapro DB4/DB5` and `BCI Competition IV 2a/2b` carry **`CC BY-ND`** (No-Derivatives); `Ninapro DB2/DB7`, `putEMG`, and `emg2pose` are Non-Commercial / No-Redistribution; `TUH` (`TUSZ/TUAR`) and `SHHS` require restricted DUAs; `ISRUC` timed out.
- **Channel / Scope Mismatch:** `GRABMyoFlow v1.0.0` contains wrist-only channels (`W1..W12`, zero forearm channels incompatible with `F7-F15`); `PhysioNet Challenge 2021` overlaps `PTB-XL`; `MIMIC-IV-ECG` (`33.8 GB`, `ODbL`), `CODE-15%` (`46.3 GB`), and `Hyser` (`135.2 GB`) are deferred to Phase-2 external-cohort studies. *(Note: `MIT-BIH NSTDB` returns HTTP 404 on AWS S3 and is fetched cleanly from `https://physionet.org/files/nstdb/1.0.0/`.)*

---

## 4. Patient-Disjoint 3-Seed INT8 Results, Robustness & Live OOD Guard

### 4.1 3-Seed Real PhysioNet INT8 Benchmark (`ml/reports/real_physionet_report.json`)

Trained across **3 independent seeds** (`20260609`, `20260713`, `20261226`) with offline multi-channel Teacher KD, real MIT-BIH NSTDB noise augmentation (ECG), EMA, and bit-exact Hardware-STE. Deployed checkpoints were selected **strictly by validation INT8 `(macro_f1, balanced_accuracy, accuracy)`** with zero test peeking:

| Modality & Upgraded Cohort | Legacy `TinyCNN` INT8 | Offline Multi-Ch Teacher (Float) | **`BioTF-MinGRU` 3-Seed INT8 Acc (mean ± std)** | **`BioTF-MinGRU` 3-Seed INT8 Macro-F1** | **Deployed INT8 Test Acc (95% Wilson CI)** | **Deployed Macro-F1 / BalAcc** | **Gain vs. `TinyCNN`** |
|---|---:|---:|---:|---:|---:|---:|---:|
| **ECG** (`PTB-XL` Full, `1,481` test pts, `n=3,300`) | `44.82%` *(F1 `39.52%`)* | `78.91%` *(12-lead, F1 `69.72%`)* | **`69.61 ± 1.16%`** | **`54.21 ± 1.04%`** | **`68.27%`** `[66.66, 69.84]%` *(seed `20260609`)* | **`53.13%` / `52.33%`** | **`+23.45 pp`** |
| **EEG** (`HMC Sleep` 256 Hz, `14` test pts, `n=2,800`) | `23.81%` *(F1 `23.19%`)* | `76.29%` *(4-ch, F1 `72.62%`)* | **`67.23 ± 0.17%`** | **`61.76 ± 0.32%`** | **`67.29%`** `[65.53, 69.00]%` *(seed `20260713`)* | **`61.75%` / `62.60%`** | **`+43.48 pp`** |
| **EMG** (`GRABMyo` 3-Sess, `7` test subjs, `n=1,764`) | `28.57%` *(F1 `28.74%`)* | `93.20%` *(14-pair, F1 `93.16%`)* | **`65.08 ± 1.09%`** | **`63.73 ± 1.39%`** | **`66.33%`** `[64.09, 68.49]%` *(seed `20260609`)* | **`65.30%` / `66.33%`** | **`+37.76 pp`** |

- **EMG Multi-Day & Strict Cross-Day Generalization (`emg_*_session.npy`):**
  - Deployed model held-out per-session test accuracy: **Session 1 `60.54%`** (F1 `58.40%`), **Session 2 `64.80%`** (F1 `65.02%`), **Session 3 `73.64%`** (F1 `72.79%`).
  - **Strict Day-1 → Day-2/3 Cross-Day Protocol** (trained & quantized strictly on Session 1 across 30 train / 6 val subjects, evaluated bit-exact INT8 on 7 unseen test subjects across Sessions 2 + 3, `n = 1,176`): **`63.44%`** INT8 Accuracy (`95%` Wilson `[60.64%, 66.14%]`, Macro-F1 **`62.42%`** — Day 2 `59.18%`, Day 3 `67.69%`, vs. Day 1 unseen subjects `56.46%`), confirming zero cross-day electrode-shift collapse.
- **Zero Reserved-Slot Leakage & Archived Synthetic Baseline:** Both 5-class models (`ECG` and `EEG`) emit **`0`** predictions for `class 5 (RESERVED)` (`logit[5] = -127`). The prior controlled synthetic reference remains archived in `ml/reports/synthetic_benchmark_report.json` (`99.22%` EEG / `99.78%` ECG / `100.00%` EMG).

### 4.2 Real MIT-BIH NSTDB Noise Robustness & Perturbation Sweep (`ml/reports/robustness_report.json`)

**Real Physiological Artifact Sweep on `3,300` Held-Out PTB-XL Test ECGs (`MIT-BIH NSTDB v1.0.0`):**

| Real NSTDB Noise Record | Clean Baseline | `24 dB` | `18 dB` | `12 dB` | `6 dB` | `0 dB` |
|---|---:|---:|---:|---:|---:|---:|
| **`bw` (Baseline Wander)** | `68.27%` | `68.67%` (`+0.39 pp`) | `68.30%` (`+0.03 pp`) | `68.45%` (`+0.18 pp`) | `67.58%` (`-0.70 pp`) | `63.18%` (`-5.09 pp`) |
| **`ma` (Muscle Artifact)** | `68.27%` | `68.12%` (`-0.15 pp`) | `68.18%` (`-0.09 pp`) | `67.88%` (`-0.39 pp`) | `66.24%` (`-2.03 pp`) | `57.12%` (`-11.15 pp`) |
| **`em` (Electrode Motion)** | `68.27%` | `68.30%` (`+0.03 pp`) | `68.52%` (`+0.24 pp`) | `67.24%` (`-1.03 pp`) | `63.58%` (`-4.70 pp`) | `46.91%` (`-21.36 pp`) |
| **Combined `bw + ma + em`** | `68.27%` | **`68.45%` (`+0.18 pp`)** | **`67.97%` (`-0.30 pp`)** | **`67.15%` (`-1.12 pp`)** | **`63.42%` (`-4.85 pp`)** | `49.39%` (`-18.88 pp`) |

**Synthetic Perturbations & On-Chip 4D / 7-Axis OOD Abstention Guard:**

| Modality | Clean Acc | AWGN `20 / 10 / 5 / 0 dB` | `0.3 Hz` Wander `0.5σ / 1.0σ` | Gain `0.5 / 0.75 / 1.5 / 2.0×` | Hardware 4D Guard AUROC (Noise / Cross / Real OOD) | ID Accept / Selective Acc | Noise FAR / Flatline-DC-Rail Faults |
|---|---:|---|---|---|---|---|---|
| **ECG** | `68.27%` | `68.3 / 67.8 / 66.7 / 55.8%` | `68.6 / 65.5%` | `58.8 / 69.2 / 57.1 / 41.5%` | **`1.0000` / `0.9951` / `0.8372`** *(CinC17 `~`, `n=284`)* | `98.5%` / `68.38%` | **`0.0%`** / **4/4 Rejected** |
| **EEG** | `67.29%` | `64.9 / 40.2 / 22.6 / 20.8%` | `65.4 / 60.3%` | `61.8 / 65.9 / 62.5 / 56.4%` | **`0.9982` / `0.9100`** / — | `97.9%` / `67.57%` | **`0.0%`** / **4/4 Rejected** |
| **EMG** | `66.33%` | `65.6 / 55.2 / 40.9 / 33.0%` | `61.2 / 54.1%` | `64.3 / 66.2 / 54.8 / 46.2%` | **`0.9543`** / `0.7457` / — | `97.6%` / `66.03%` | *Wide `22×` MAV env.* / **4/4 Rejected** |

### 4.3 Live 4D / 7-Axis Hardware + AE350 OOD Guard & Honest Clinical Severity

- **Live Hardware Telemetry (`0x0224`, `0x0228`) & CRC-Protected Tile Envelope (`0xF800_FFF0..0xFFFC`):**
  - `REG_ACCEL_SIG_ENERGY (0x0224) = {RAW_MAV_COUNTS[31:16], SPEC_AC_MEAN_Q4[15:0]}`
  - `REG_ACCEL_CLIP_STAT (0x0228) = {12'd0, TOP1_TOP2_MARGIN[19:12], ADC_RAIL_COUNT[11:0]}`
  - After every inference, `fusion_record_channel_ex()` checks all **7 bounds** across the 4 hardware axes (`margin < margin_min`, `margin > margin_max`, `spec_ac_q4 < ac_q4_min`, `spec_ac_q4 > ac_q4_max`, `raw_mav < mav_min`, `raw_mav > mav_max`, `rail_cnt > max_rail_cnt`) loaded from the tile's CRC-protected `0x7FF0..0x7FFF` envelope:
    - **EEG:** `margin=[1, 149]`, `ac_q4=[135, 470]`, `mav=[28, 591]`, `max_rail=181`, `active_classes=5`
    - **ECG:** `margin=[1, 128]`, `ac_q4=[74, 235]`, `mav=[7, 123]`, `max_rail=64`, `active_classes=5`
    - **EMG:** `margin=[1, 159]`, `ac_q4=[114, 1103]`, `mav=[3, 733]`, `max_rail=100`, `active_classes=6`
  - **Fail-Safe Abstention Behavior:** Any violation sets `HEALTH_ABSTAIN(8)`, renders `"AE350 ABSTAIN   "` + `CLS_DISPLAY_ABSTAIN(7)` (`"Exx: ABSTAIN "` on HDMI OSD), **holds the 5-event fusion vote window** (blocking false `Critical` alarms on flatline/noise/rail faults), reports `ABSTAIN=1` in CLI/telemetry, drops `decision_valid=0` after 3 consecutive OOD frames (`OOD_PERSIST_DROP_FRAMES = 3`), and recovers automatically when valid physiology returns.
- **Honest PhysioNet Clinical Severity Mapping (`firmware/ae350/fusion.c` ↔ `rtl/soc/biomed_ai_subsystem.v` ↔ `rtl/display/osd_overlay.v`):**
  - **ECG (`PTB-XL`):** `0:NORM` → Normal; **`1:MI` → Critical (`ECG_CRITICAL_CLASS = 1`)**; `2:STTC`, `3:CD`, `4:HYP` → Abnormal; `5:RESERVED`.
  - **EEG (`HMC Sleep Staging`):** `0:WAKE`, `1:STAGE N1`, `2:STAGE N2`, `3:STAGE N3`, `4:REM` → **Normal** (physiological sleep stages; `EEG_CRITICAL_CLASS = 8'hFF`); `5:RESERVED`.
  - **EMG (`GRABMyo`):** `0:REST`, `1:WRST EXT`, `2:WRST FLX`, `3:SUPINAT`, `4:HND OPEN`, `5:HND CLOS` → **Normal** (physiological hand/wrist gestures; `EMG_CRITICAL_CLASS = 8'hFF`).
  - **Vitals (prototype thresholds, not clinical guidelines):** SpO₂ Normal `≥ 95%`, Abnormal `90..94%`, Critical `< 90%`, `> 100%` invalid; Temp (`0.5 °C/LSB`) Normal `72..75` (`36.0–37.5 °C`), Abnormal `70..71` or `76..78`, Critical `< 70` (`< 35.0 °C`) or `> 78` (`> 39.0 °C`). Critical system alarms therefore originate honestly from **ECG `MI` + SpO₂ `< 90%` + Temp `< 35.0 / > 39.0 °C`**.

```bash
# Reproduce upgraded clinical datasets, 3-seed BioTF-MinGRU training, robustness & BMEDWGT1 v4 packing
python3 ml/datasets/fetch_real_datasets.py --out ml/data/real
python3 ml/training/run_real_benchmark.py --dataset real --device auto
python3 ml/training/evaluate_robustness.py --dataset real
python3 ml/quantization/pack_weight_image.py --check
python3 ml/datasets/extract_sample.py --dataset real

# Run full ML & bit-exact contract test suite (67/67 PASS)
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -v ml/tests/
```

---

## 5. System Architecture, Pinout, APB3 CSRs & AE350 RV32IMAC Firmware

### 5.1 High-Level SoC Block Diagram

```text
                       Tang Mega 138K Pro Dock (GW5AST-LV138FPG676AC1/I0 Dev B)
  ┌───────────────────────────────────────────────────────────────────────────────────────────────┐
  │  HARD CONTROL PLANE (AE350_SOC @ 800 MHz, PLL_R[0])                                           │
  │  ┌─────────────────────────────────────────────────────────────────────────────────────────┐  │
  │  │ Andes RV32IMAC Core │ 64 KB ITCM (0x8000_0000, 11.88 KB FW) │ 64 KB DTCM (0x0000_0000) │  │
  │  │ Hard Peripherals: UART1 (BL616C USB CLI P15/N16) · UART2 (Telemetry B24) · GPIO · WDT   │  │
  │  │                   PIT · RTC (32.768 kHz) · PLIC (EXT_INT[15:0])                         │  │
  │  └──────────────────────────────┬──────────────────────────────────────────────────────────┘  │
  │                                 │ Synchronous 50 MHz AMBA APB3 (0xF800_0000, zero-CDC)        │
  │  ═══════════════════════════════╪═══════════════════════════════════════════════════════════  │
  │  DETERMINISTIC FPGA DATA PLANE  ▼ (sys_clk = apb_pclk = 50 MHz)                               │
  │                                                                                               │
  │  [PMOD1 J24 / ESP32-S3]                                                                       │
  │   SPI (EEG/ECG) ──► spi_slave ──┐   ┌───────────────────┐   ┌──────────────────────────────┐  │
  │   UART (EMG)    ──► uart_top  ──┼──►│ 3× frame_sample_  │──►│ stft_top (stft64-aclog)      │  │
  │   Replay ROMs   ──► (3×6144×16) ┘   │ queue (4096×16)   │   │ Tap-1: raw 2048×16 read port │  │
  │   I2C (0x48)    ──► i2c_slave ──┐   │ atomic 2048 resv  │   │ Tap-2: AC-Sqrt+Log2 32×32    │  │
  │                                 │   └───────────────────┘   │ + MAV / AC_Q4 / RAIL stats   │  │
  │   112 KB Boot ROM (BMEDWGT1 v4) │                           └──────────────┬───────────────┘  │
  │     │ (64+32+16 KB = 56 BSRAM)  │                                          ▼                  │
  │     ▼                           │                           ┌──────────────────────────────┐  │
  │   weight_boot_loader (CRC-32)   │                           │ Unified 8-DSP SIMD Engine    │  │
  │     │  + full 3×32 KB readback  │                           │ cnn_top / cnn_engine         │  │
  │     ▼                           │                           │ BioTF-MinGRU (2×8 KB FM RAM) │  │
  │   ddr_native_cdc_adapter ◄──────┼─────────► ddr3_weight_    │ 256,837 cyc (5.14 ms @ 50M)  │  │
  │     ▲ (50 MHz ↔ 100 MHz UI)     │           prefetcher      └──────────────┬───────────────┘  │
  │     ▼                           │           (1,024 beats =                 │ 6×INT8 + Margin  │
  │   DDR3_Memory_Interface_Top     │            32 KB / 0.70 ms)              ▼                  │
  │   1 GB 32-bit DDR3 (400 MHz)    │                 │         ┌──────────────────────────────┐  │
  │   (Banks 6–7, PLL_L[0])         │                 ▼         │ APB3 CSRs (0x0000..0x2018,   │  │
  │                                 │           weight_cache    │ 0x8000..0xFFFF 32 KB window) │  │
  │                                 │            (32 KB SDPB)   │ + Standalone AUTO_SCHED_EN   │  │
  │                                 └──────────────────────────►│ Fallback + Telemetry         │  │
  │                                                             └──────────────┬───────────────┘  │
  │                                                                            │ 4-phase CDC      │
  │  VIDEO PLANE (pixel_clk = 74.25 MHz / clk_tmds_5x = 371.25 MHz)            ▼ mailboxes        │
  │   Accepted Samples ──► waveform_display ──► osd_overlay (VS-latched HUD, honest PhysioNet     │
  │                        (epoch/band CEB)     labels + ABSTAIN + AE350 banner) ──► DVI_TX_Top   │
  └───────────────────────────────────────────────────────────────────────────────────────────────┘
```

### 5.2 Tang Mega 138K Pro Dock Pinout, Hard Macros & Clock/CDC Architecture

Verified against Sipeed Dock-4071f Rev 1.2 / SOM4071 schematics (`fpga/constraints/tang_mega_138k_pro.cst`, **99 / 312 I/O pins locked**):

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
- **Audited CDC & Reset Discipline (`audit_cdc_inventory.py --self-test`: 30 checks, 6/6 negative self-tests, 36 crossings, 0 blanket `set_clock_groups`, `69/69` SDC Active):** Three 4-phase acknowledged mailboxes (`cdc_bus_handshake.v`, BMC-32 proven) bridge `sys_clk ↔ pixel_clk`; `ddr_native_cdc_adapter.v` (BMC-32 proven) bridges `sys_clk ↔ ddr_clk_out` with strictly one outstanding request and sticky fault quarantine.

### 5.3 APB3 Register Map (`0xF800_0000`) & Bare-Metal AE350 Firmware

All registers are 32-bit word-aligned (`PRDATA` registered on SETUP `psel && !penable`).

| Offset Range | Register(s) | Access | Purpose & Key Bitfields |
|---|---|---|---|
| `0x0000` | `REG_BUILD_ID` | RO | Fixed build ID `0x48435632` (`"HCV2"`) |
| `0x0004`–`0x001C` | `REG_SYS_CTRL`, `REG_SYS_STATUS`, `REG_IRQ_EN`, `REG_IRQ_STAT`, `REG_TICK_MS`, `REG_LED_OUT`, `REG_RESET_COUNT` | RW/RO/W1C | `AUTO_SCHED_EN` (reset `1`, cleared by AE350 `fw_init()`), replay override, soft-reset pulse, `UART_TX_SEL`, sticky fault flags, debounced buttons, 16-bit `MODE_EPOCH`, PLIC IRQs |
| `0x0100`–`0x011C` | `REG_{EEG,ECG,EMG}_QUEUE_STAT`, `REG_VITALS_RAW`, `REG_PROTO_ERR_CNT`, `REG_{EEG,ECG,EMG}_FRAME_INFO` | RO | Queue occupancy/high-water/ready/overflow/discontinuity/drop; stale-qualified SpO₂/Temp; 4×8-bit saturating protocol error counters; per-channel `frame_id` & `epoch` |
| `0x0200`–`0x0220` | `REG_ACCEL_CTRL`, `REG_ACCEL_STATUS`, `REG_ACCEL_LOGITS_{0_3,4_5}`, `REG_ACCEL_CYCLES`, `REG_ACCEL_WGT_CRC32`, `REG_BOOT_MODEL_CRC_{EEG,ECG,EMG}` | RW / RO | Launch STFT+`BioTF-MinGRU` / 32 KB DDR3 prefetch; status + `CLASS_OUT` + `MAX_SCORE`; 6×INT8 logits; exact cycles (`256,837`); hardware IEEE CRC-32 of active 32 KB tile & boot CRCs |
| **`0x0224`** | **`REG_ACCEL_SIG_ENERGY`** | RO | **`{RAW_MAV_COUNTS[31:16], SPEC_AC_MEAN_Q4[15:0]}`** (live hardware signal quality for OOD guard) |
| **`0x0228`** | **`REG_ACCEL_CLIP_STAT`** | RO | **`{12'd0, TOP1_TOP2_MARGIN[19:12], ADC_RAIL_COUNT[11:0]}`** (live margin & 12-bit rail saturation counter) |
| `0x2000`–`0x2018` | `REG_OSD_CTRL`, `REG_OSD_SUMMARY`, `REG_OSD_VITALS`, `REG_OSD_BANNER_0..3` | RW | Atomic HUD override (`SW_OVERRIDE`, `COMMIT`), packed clinical summary/vitals/masks, 16-char ASCII banner (`"AE350 CRIT  93% "`, `"AE350 ABSTAIN   "`) |
| **`0x8000`–`0xFFFF`** | **`REG_CNN_WGT_WINDOW`** (`8,192 × 32b = 32 KB`) | RW | Guarded APB3 window to `weight_cache` (non-overlapping with `0x2000` OSD); **`0xFFF0..0xFFFF`** exposes the 16-byte CRC-protected OOD calibration envelope (`magic=0x4F44`) |

- **AE350 RV32IMAC Firmware (`firmware/ae350/`):** Linked into **64 KB ITCM @ `0x8000_0000`** (`11,880 B` = `18.1%` of ITCM, `0` warnings under `-Wall -Wextra -Werror`) and **64 KB DTCM @ `0x0000_0000`**. `elf2itcm.py` generates tracked `firmware/ae350/build/itcm0..3` for out-of-the-box Gowin GUI/CLI builds.
- **133-Byte `healthcare.telemetry.v1` Binary Telemetry (UART2 `B24`, 115200 8N1, 10 Hz):** `C3 3C 01 80` + 128-byte LE payload + 1-byte XOR checksum (schema SHA-256 `211bd59c74f2599739c1d9234ca1fecf001f9d77bd0e7d7d8c22d308e6ae3a82`), carrying `health_state` (including `HEALTH_ABSTAIN = 8`), per-channel CRC-32 `last_result_model_id`, queue counters, and 7-bit fault mask.
- **Interactive USB-UART1 CLI (`P15/N16`, 115200 8N1):** `help`, `status` (includes `ABSTAIN=<0|1>(<mask>,cnt=<n>)`), `logits` (prints honest class label or `ABSTAIN`, 6×INT8 logits, `margin%`, `mav`, `ac_q4`, `rail`), `crc`, `mode live|norm|abn|crit`, and `reset`.

```bash
# Build RV32IMAC ELF + itcm0..3 + host co-sim library (-Wall -Wextra -Werror)
make -C firmware/ae350 clean all

# Run AE350 firmware unit & OOD/honest-severity tests (8/8 PASS)
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -v firmware/ae350/tests/
```

---

## 6. Gowin V1.9.12.03 Pro Dock Dual-Mode (GUI + CLI) Signoff & PPA

Verified identically on **`GW5AST-LV138FPG676AC1/I0` (Device Version B)** across both **Gowin IDE GUI** (`open_project fpga/healthcare_soc.gprj; run syn; run pnr` with 0 extra Tcl flags, using tracked `fpga/impl/healthcare_soc_process_config.json`) and **CLI** (`./fpga/scripts/build_gowin.sh`):

- **Dual-Mode DRC & Netlist Parity:** `ERROR = 0`, `EX3937 = 0`, `EX3988 = 0`, `IF0007 = 0`, `IF0005 = 0`, `EX3791 = 0`, `PR2017 = 0`; **`3,760 / 3,760` `INIT_RAM` lines exact match** between GUI and CLI synthesis netlists.

| Metric | Legacy `TinyCNN-v2` (1-DSP, 2 KB Tile) | **Upgraded `BioTF-MinGRU` (8-DSP, 32 KB Tile, 112 KB ROM)** | Gate / Margin |
|---|---|---|---|
| **CLS Slices** | `17,701 / 69,120` (`26%`) | **`22,069 / 69,120` (`32%`)** | **PASS (`≤ 45%`)** |
| **Logic (LUT + ALU)** | `19,640 / 138,240` (`15%`) | **`25,313 / 138,240` (`19%`)** | **PASS** |
| **Registers (FF / Latch)** | `18,577 / 139,140` (`14%`, `0 Latch`) | **`21,127 / 139,140` (`16%`, `0 Latch`)** (`21,118` Logic + `9` I/O FF) | **PASS (`0` Latch)** |
| **DSP Blocks** | `11.5 / 298` (`4%`) | **`18.5 / 298` (`7%`)** | **PASS (`≤ 25%`)** |
| **BSRAM (`18 Kb` Blocks)** | `175 / 340` (`52%`) | **`253 / 340` (`75%`)** *(split `64+32+16 KB` boot ROM)* | **PASS (`≤ 75%`, `253 ≤ 255`)** |
| **AE350_SOC / Global Clocks** | `1 / 1` · `PRIMARY 5/8`, `LW 3/8` | **`1 / 1` · `PRIMARY 7/8` (`88%`), `LW 8/8` (`100%`)** | **PASS** |
| **SDC Constraints** | All Active | **`69 / 69` `Actived` (`0 Non-Actived`)** | **PASS (`0` blanket groups)** |
| **`apb_pclk` (50.000 MHz)** | `50.707 MHz` (`TNS = 0.000`) | **`50.013 MHz`** (`0` Setup / `0` Hold, **`TNS = 0.000`**) | **PASS (`+0.005 ns` WNS)** |
| **`pixel_clk` (74.250 MHz)** | `98.421 MHz` (`TNS = 0.000`) | **`83.917 MHz`** (`0` Setup / `0` Hold, **`TNS = 0.000`**) | **PASS (`+13.0%` Fmax)** |
| **`ddr_clk_out` (100.000 MHz)** | `199.325 MHz` (`TNS = 0.000`) | **`172.099 MHz`** (`0` Setup / `0` Hold, **`TNS = 0.000`**) | **PASS (`+72.1%` Fmax)** |
| **`clk` / `clk_ddr` (50 / 400 MHz)** | `198.857 / 2240.143 MHz` | **`209.916 / 2240.143 MHz`** (`0` Setup / `0` Hold) | **PASS (`4.2× / 5.6×`)** |
| **Worst Slacks (All 8 Clocks)** | `TNS = 0.000` | Setup **`+0.005 ns`** · Hold **`+0.126 ns`** · Rec **`+4.453 ns`** · Rem **`+0.258 ns`** · MPW **`+2.123 ns`** | **0 Violations (`TNS = 0.000`)** |
| **Vectorless Power (`power.html`)** | `594.379 mW` | **`682.189 mW`** (Dynamic `585.720 mW`, Quiescent `96.468 mW`; `T_j = 33.338 °C`, max ambient `76.662 °C`) | **PASS** |
| **Inference & Prefetch Latency** | `127,337 cyc` (`2.55 ms`) | **`256,837 cyc` (`5.14 ms @ 50 MHz`)** · `32 KB` DDR3 prefetch **`~0.697 ms`** | **PASS (`<0.3%` duty)** |
| **Bitstream (`healthcare_soc.fs`)** | `40,925,445 B` (`c4367b1c...`) | **`41,943,301 B`** · SHA-256 **`093c78532309b6bfc9642fa472086313270a2629aaf2261d03a721b715089a83`** | **Verified GUI + CLI** |

---

## 7. Verification Suite (`pyuvm`, Real Parity, Formal, Mutation & Coverage)

### 7.1 Verification Signoff Matrix

| Verification Suite | Tool / Config | Result | Verified Scope |
|---|---|---|---|
| **Preflight, Config & CDC Audit** | `check_configuration.py`, `audit_cdc_inventory.py` | **PASS** | 29 owned RTL sources, 13 Gowin `rtl/ip/` wrappers in Tcl/`.gprj`, 10 ROMs, `BMEDWGT1 v4` 112 KB, 32 KB cache, 1,024-beat prefetcher, APB3 `0x8000..0xFFFF`, `0x0224`/`0x0228`, honest severity (`EEG/EMG=0xFF, ECG=1`); CDC 30 checks, 6/6 negative tests, 36 crossings |
| **Pytest Software, ML, HIL & FW** | `pytest` | **`348 / 348` PASS** | **281** DV/FW (`273` HIL + Release contracts + `8` AE350 firmware) + **67** ML (`BioTF-MinGRU` contract, dataset provenance, hardware-STE, `BMEDWGT1 v4`) |
| **Verilator Lint (`make lint`)** | Verilator 5.050 `-Wall` | **`12 / 12` PASS** | Zero errors, zero unreviewed warnings across all targets |
| **Icarus Verilog Regression** | Icarus + cocotb (`SIM=icarus`) | **`26 / 26` DUTs (`51 / 51` cases)** | Full 4-state regression including `cnn_engine` and `3 / 3` `ae350_cosim` in Icarus |
| **Verilator Regression Suites** | Verilator 5.050 + cocotb | **`44 / 44` DUTs (`94 / 94` cases)** | Full `coverage_code` 44-DUT matrix + standalone contracts (`weight_cache_contract`, `acq_control`, `top_probe`, `replay_vitals`, `top_boot_timeout`) |
| **Verilator SVA Assertions** | `make assertions` (`ASSERT=1`) | **`11 / 11` DUTs (`26 / 26` cases)** | Zero SVA violations across all 10 bind checkers |
| **`pyuvm` UVM Regression & Coverage** | Verilator + `pyuvm` + SVA | **`75 / 75` (`100.0%`)** | `uvm_apb_ral` (32 KB window + `0x0224`/`0x0228`), `uvm_biomed_soc` (3/3 seeds, 1,024-beat variable-latency DDR3), `uvm_serial_protocols`, `unbiased_real_parity`; passive-monitor coverage across 5 runs / **`104,402` txns** (Single `23/23`, Cross `42/42`, Transition `10/10`) |
| **Unbiased Held-Out Real Parity** | `unbiased_real_parity` (Verilator+SVA) | **`90 / 90` (`100.0%`)** | EEG `30/30`, ECG `30/30`, EMG `30/30` held-out real patients bit-exact on all 6 INT8 logits + class + `max_score` + `0x0224` + `0x0228` + `0xFFF0..0xFFFC` OOD envelope + exact `256,837` cyc (`5.14 ms`) |
| **AE350 C-FW ↔ RTL APB3 Co-Sim** | `ae350_cosim` (Verilator & Icarus) | **`3 / 3` PASS** | (1) Critical ECG MI (`EEG=3, ECG=1, EMG=5`, 822 APB txns, 6,144 DDR3 beats w/ cache hit, OSD `"AE350 CRIT  93% "`, 8 valid 133 B UART2 telemetry frames); (2) Honest Clinical Severity (`N3`+`HND CLOS`+`NORM` → Normal `trig=0`; `MI` alone → Critical `trig=0x08`); (3) Live OOD Abstention (Flatline + Rail + Isolated Low-Margin → `HEALTH_ABSTAIN(8)`, `"AE350 ABSTAIN   "`, vote hold, 3-frame `decision_valid=0` drop + recovery) |
| **SymbiYosys + Z3 Formal BMC** | `make formal REQUIRE_FORMAL=1` | **`8 / 8` PASS (`163` asserts / `37` covers)** | `threshold_proc` (`2/0`), `decision_layer` (`15/3`), `cdc_bus_handshake` (`23/3`), `acq_queue` (`8/3`), `ddr_adapter_dynamic32` (`19/8`), `ddr_prefetch_dynamic` (`13/6`), `scheduler_safety` (`65/7`), `scheduler_liveness` (`18/7`) |
| **RTL Mutation Sanity Gate** | `make mutation_gate` | **`6 / 6` KILLED (`100.0%`)** | 0 survived, 0 build errors, `rtl/` SHA-256 bit-for-bit untouched |
| **Verilator Line & Toggle Coverage** | `coverage_code` & `coverage_toggle` | **Owned Line `96.04%` · Core Line `96.55%` / Toggle `76.48%`** | Owned deployment-top (`29/29` sources): `3,926 / 4,088` (`cnn_engine.v` `99.78%`, `stft_top.v` `97.74%`, `biomed_ai_subsystem.v` `96.35%`); Core 16 SVA suites: Line `1,147 / 1,188`, Toggle `26,643 / 34,838` (`cnn_engine.v` Line `99.54%` / Toggle `96.17%`) |

### 7.2 Exact Reproduction Commands

Every runner writes to an isolated output directory (`RUN_ROOT` / `GOWIN_BUILD_ROOT`) without polluting the Git tree:

```bash
# 1. Preflight, BMEDWGT1 v4 provenance & CDC structural audit
PYTHONDONTWRITEBYTECODE=1 python3 ml/quantization/pack_weight_image.py --check
PYTHONDONTWRITEBYTECODE=1 python3 verification/scripts/check_configuration.py
PYTHONDONTWRITEBYTECODE=1 python3 verification/scripts/audit_cdc_inventory.py --self-test --out /tmp/hc_cdc_audit.json

# 2. Software, ML, HIL, AE350 firmware, release contract & ESP32-S3 host checks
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

### 8.1 PMOD1 (`J24`) Wiring & Synced Real PhysioNet Replay Cases (`firmware/esp32_stimulus/`)

The ESP32-S3 continuous stimulus node embeds the 3×6,144-sample held-out real PhysioNet replay ROMs (`Case 1 Normal: W/NORM/Rest`, `Case 2 Abnormal: N2/STTC/WristExt`, `Case 3 Critical: N3/MI/HandClose`; **`0` SPI clip candidates** across all 18,432 samples, `samples_manifest.json` SHA-256 verified) and streams at **256 / 500 / 1,000 Hz** plus SpO₂ / Temp at **1 Hz** via a 64-bit monotonic `esp_timer_get_time()` rational deadline scheduler:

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

# Verified ESP32-S3 Arduino compile (0 warnings, Flash 28% / RAM 8%)
arduino-cli compile \
  --fqbn 'esp32:esp32:esp32s3:CDCOnBoot=cdc,USBMode=hwcdc' \
  --warnings all firmware/esp32_stimulus/stimulus_node
```

### 8.2 Offline HIL Verification Toolkit (`verification/hil/`) & Physical L3 Checklist

All offline HIL tools (`wire`, `oracle`, `compare`, `telemetry`, `reset_journal`, `measurements`) are updated to 32,768-byte `BioTF-MinGRU` tiles, `stft64-aclog`, and `BMEDWGT1 v4` CRC-32 `model_id` tags, and enforce `l3_signoff = false` unless real `BOARD_CAPTURE` evidence is provided:

- **Physical L3 Hardware Bring-Up Checklist (`BLOCKED` — pending physical Tang Mega 138K Pro Dock + ESP32-S3 hardware):**
  - **H01–H03:** Complete `verification/hil/board_profile_template.json`, capture Gowin Programmer JTAG log + `healthcare_soc.fs` SHA-256 (`093c7853...`), and verify physical 32-bit DDR3 calibration + 3×32 KB readback CRCs (`0x122ee936` / `0x65a23353` / `0x4737dc38`).
  - **H04–H06:** Stream ESP32-S3 over PMOD1 `J24` and match against `oracle.json` via LA + GAO, confirm physical 720p60 DVI monitor lock + honest PhysioNet OSD HUD + live `ABSTAIN` banner on cable disconnect/flatline, and verify fault recovery.
  - **H07–H08:** Record calibrated rail/board `V×I` power (never substituting vectorless `682.189 mW` estimates) and endpoint latency, 20 true power-cycled cold boots (`verification/hil/cold_boot_roster_template.csv`), and continuous **≥8-hour** nominal-rate soak logged against the persistent SQLite host reset journal.

---

## 9. Transparent Remaining Physical-Hardware & Clinical Boundaries

1. **Physical L3 Board Bring-Up (`BLOCKED` — physical hardware not attached):** Physical Tang Mega 138K Pro Dock + ESP32-S3 wiring, JTAG programming, physical 32-bit DDR3 calibration/readback, live PMOD1 capture vs. oracle, physical DVI monitor verification, calibrated rail power/latency measurements, 20 cold boots, and ≥8-hour soak remain to be executed on physical silicon.
2. **Biomedical Analog Front-End (AFE) & Patient Safety:** Current ingress is digital SPI/UART/I²C; patient electrodes, instrumentation amplifiers, galvanic isolation, ESD/EMC protection, and medical-grade PCB safety are outside this repository.
3. **Clinical Accuracy & Regulatory Scope:** Deployed single-channel INT8 `BioTF-MinGRU` weights achieve `68.27%` ECG (`PTB-XL`), `67.29%` EEG (`HMC Sleep`), and `66.33%` EMG (`GRABMyo`; `63.44%` strict cross-day) strictly as an open-source FPGA edge research prototype under a `32 KB` / `8-DSP` budget. Multi-lead clinical diagnostics, calibrated clinical probability curves, prospective multi-center validation, tighter EMG noise-rejection filters, and regulatory clearance (IEC 62304 / ISO 13485 / FDA / CE) remain outside this project.

---

## License

Original RTL, RV32IMAC firmware, Python ML/HIL tooling, ESP32-S3 stimulus firmware, and verification harnesses are released under the **MIT License** (`LICENSE`). Gowin vendor IP files (`RiscV_AE350_SOC`, `DDR3_Memory_Interface_Top`, `DVI_TX_Top`, PLL/BSRAM primitives) remain subject to Gowin Semiconductor EDA licensing terms.
