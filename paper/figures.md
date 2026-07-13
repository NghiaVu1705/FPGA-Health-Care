# Figure sources for the manuscript

Each figure in `main.tex` is inserted as a compile-safe placeholder
(`\figph{...}`). Render the Mermaid below (e.g. Mermaid Live Editor →
export SVG → convert to PDF, or `mmdc -i fig.mmd -o fig.pdf`), then replace
the matching placeholder with:

```latex
\includegraphics[width=\columnwidth]{fig1_arch.pdf}   % column-width figure
% or, for a double-column figure:
% \includegraphics[width=\textwidth]{figX.pdf} inside figure*[t]
```

Keep fonts ≥ 8 pt after scaling to a 3.4 in (single-column) width so the
diagrams remain legible in print.

---

## Fig. 1 — Top-level architecture (`fig1_arch`)

Caption: *Top-level architecture of the FPGA biomedical monitoring prototype.*

Drawing notes: left-to-right dataflow. Group the three SPI/UART ingress
streams into FIFOs that converge on the shared lane; show the I²C vitals
path bypassing the AI lane into threshold logic; show the DDR3 weight path
entering the shared lane from below; end at the OSD on the right. Use one
color for the AI/compute path, a second for the weight/memory path, and a
third for the display path.

```mermaid
flowchart LR
  EEG[EEG via SPI] --> FIFO1[EEG FIFO]
  ECG[ECG via SPI] --> FIFO2[ECG FIFO]
  EMG[EMG via UART] --> FIFO3[EMG FIFO]
  Vitals[SpO2 / Temp via I2C] --> Threshold[Threshold Logic]
  FIFO1 --> Shared[Shared STFT + Tiny CNN]
  FIFO2 --> Shared
  FIFO3 --> Shared
  ROM[Packed Weight Image ROM + CRC Boot] --> DDR[DDR3]
  DDR --> Prefetch[512-B Weight Prefetch]
  Prefetch --> Cache[Weight Cache 512x8]
  Cache --> Shared
  Shared --> Severity[6-Class to 3-Level Severity]
  Severity --> Decision[5-Source Decision Layer]
  Threshold --> Decision
  Decision --> CDC[CDC to Pixel Domain]
  CDC --> OSD[HDMI/DVI OSD + Waveforms]
```

---

## Fig. 2 — Shared STFT+CNN time-multiplexed pipeline (`fig2_pipeline`)

Caption: *Shared STFT+TinyCNN time-multiplexed pipeline across the three
biosignal modalities.*

Drawing notes: a sequence diagram emphasizing that one physical lane is
reused per modality turn. Each modality turn = (select weight base → load
512-B tile → collect 2048 samples → stream 32×32 spectrogram → 6-class →
severity). Consider a thin "turn separator" between EEG, ECG, EMG groups.

```mermaid
sequenceDiagram
  participant Scheduler
  participant DDR as DDR3 Prefetch
  participant Cache as Weight Cache
  participant STFT
  participant CNN
  participant Decision

  Scheduler->>DDR: Select EEG weight base (0)
  DDR->>Cache: Load 512-byte tile
  Scheduler->>STFT: Collect 2048 EEG samples
  STFT->>CNN: Stream 32x32 spectrogram
  CNN->>Decision: 6-class output -> severity

  Scheduler->>DDR: Select ECG weight base (4096)
  DDR->>Cache: Load 512-byte tile
  Scheduler->>STFT: Collect 2048 ECG samples
  STFT->>CNN: Stream 32x32 spectrogram
  CNN->>Decision: 6-class output -> severity

  Scheduler->>DDR: Select EMG weight base (8192)
  DDR->>Cache: Load 512-byte tile
  Scheduler->>STFT: Collect 2048 EMG samples
  STFT->>CNN: Stream 32x32 spectrogram
  CNN->>Decision: 6-class output -> severity
```

---

## Fig. 3 — Weight image boot/prefetch/cache flow (`fig3_weights`)

Caption: *Weight image boot, DDR3 prefetch, and local-cache flow.*

Drawing notes: linear left-to-right. Annotate the packed image with
`magic=BMEDWGT1, v1, CRC32, 3607 B`; annotate DDR3 with the three bases
(EEG=0, ECG=4096, EMG=8192); annotate the prefetch edge with
`16 beats × 256-bit = 512 B`.

```mermaid
flowchart LR
  QAT[QAT Training] --> Export[INT8 Export]
  Export --> Pack[Packed Weight Image + Manifest<br/>BMEDWGT1 v1, CRC32, 3607 B]
  Pack --> ROM[On-Chip Weight Image ROM]
  ROM --> Boot[CRC32 Weight Boot Loader]
  Boot --> DDR[DDR3 Address Space<br/>EEG=0 / ECG=4096 / EMG=8192]
  DDR --> Prefetch[DDR3 Weight Prefetcher<br/>16x256-bit = 512 B]
  Prefetch --> Cache[512x8 Local Weight Cache]
  Cache --> CNN[Tiny CNN Engine]
```

---

## Fig. 4 — HW/SW co-verification flow (`fig4_verif`)

Caption: *Hardware/software co-verification flow from QAT model to RTL
parity and coverage.*

Drawing notes: top row = software model producing golden vectors; bottom
row = RTL under cocotb/Icarus/Verilator + SVA; vertical "parity check"
arrows link STFT model↔STFT RTL and integer-CNN↔CNN RTL. End at a coverage
badge (170/170 functional, line coverage gated).

```mermaid
flowchart TB
  Gen[Synthetic Raw Biosignal Generator<br/>2048 int16 windows] --> SModel[STFT Software Model]
  SModel --> QATm[PyTorch QAT TinyCNN]
  QATm --> Exp[INT8 Export + Weight Packing]
  Exp --> IntRef[Integer Reference Inference<br/>golden vectors]

  subgraph HW[RTL under cocotb / Icarus / Verilator + SVA]
    STFTrtl[STFT RTL]
    CNNrtl[Tiny CNN RTL]
    DDRrtl[Weight Boot + DDR3 Prefetch]
    Toprtl[top_shared_ai Replay + Smoke]
  end

  SModel -. byte-exact parity .-> STFTrtl
  IntRef -. byte-exact parity .-> CNNrtl
  Exp -. CRC pass/fail .-> DDRrtl
  IntRef --> Toprtl
  STFTrtl --> Cov[Coverage: 170/170 functional, line coverage gated]
  CNNrtl --> Cov
  DDRrtl --> Cov
  Toprtl --> Cov
```
