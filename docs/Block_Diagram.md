# Tài liệu Sơ đồ khối — Hệ thống AI Y sinh Thời gian thực (`top_shared_ai`)

> Mô tả sơ đồ khối **toàn hệ thống** và **từng module RTL**. Đối chiếu trực tiếp với
> mã nguồn trong `rtl/`. Đi kèm `Spec.md` (catalog thông số) và `README.md`.
>
> **Cách xem sơ đồ:** mỗi module có (1) sơ đồ khối Mermaid — render được trên GitHub,
> VS Code (cài "Markdown Preview Mermaid Support") hoặc dán vào <https://mermaid.live>;
> và sơ đồ TOP có thêm bản **ASCII** đọc được ở mọi nơi.
>
> **Quy ước miền clock:** 🟦 `sys_clk` 50 MHz · 🟧 `pixel_clk` 73.33 MHz ·
> 🟥 `serial_clk` 366.67 MHz · 🟩 `ddr_*` ~400/100 MHz.

---

## 1. Sơ đồ khối TOP — `top_shared_ai`

### 1.1 Bản ASCII (tổng quát)

```
                          clk 50MHz ──┬─────────────┬──────────────┐
 rst_n ───────────────────────────┐   │             │              │
                                   ▼   ▼             ▼              ▼
                              ┌─────────────┐ ┌────────────┐ ┌────────────┐
                              │ gowin_pll_sys│ │  TMDS_PLL  │ │  Gowin_PLL │
                              │  → sys_clk   │ │→pixel/serial│ │ → ddr_mem  │
                              └──────┬───────┘ └─────┬──────┘ └─────┬──────┘
                            reset_sync×2 (sys_rst_n, pixel_rst_n)
 ┌──────────────────────────── MIỀN sys_clk (🟦) ───────────────────────────────┐
 │  CẢM BIẾN                          PHÁT LẠI (self-test AB13)                  │
 │  uart_rx_emg─►[uart_top]─emg─┐     case_next_n─►[debounce]─►replay_case 0..3  │
 │  spi_*──────►[spi_slave]─eeg/ecg─┐        └─►[replay_rom ×3 (2048×16)]──┐     │
 │  i2c_*──────►[i2c_slave]─spo2/temp│                                      │     │
 │                                   ▼  MUX (mode_replay ? replay : sensor) ▼     │
 │                          ┌───────[sync_fifo ×3  eeg/ecg/emg  2048×16]──────┐  │
 │                          │                                                 │  │
 │  BOOT WEIGHT             ▼                         ┌──────────────────┐    │  │
 │  [weight_image_rom]─►[weight_boot_loader]          │ biomed_shared_ai │◄───┘  │
 │     (4096×8)        (CRC32 + ddr3_burst_writer)    │     _system      │       │
 │                          │  ddr_cmd_boot           │ STFT+CNN 1 lane  │       │
 │                          ▼      (arbitration)      │ time-mux+DDR$    │       │
 │             ┌─────────[ DDR3MI (native 256-bit) ]──┤ ddr_cmd_ai       │       │
 │             │            ▲                          └───┬─────────────┘       │
 │   ddr_* pins│            └─ hamming/twiddle ROM ────────┤ decision bundle     │
 │             ▼                                           │ {class,trig,conf}9b │
 └─────────────┼───────────────────────────────────────── │ ────────────────────┘
       (DDR3 SDRAM)                            CDC: cdc_bus_handshake + sync_2ff
                                                           │ (sys_clk → pixel_clk)
 ┌──────────────────────────── MIỀN pixel_clk (🟧) ────────▼──────────────────────┐
 │  [vga_timing]─hcount/vcount/de─►[waveform_display]─►[osd_overlay]─►[text_renderer]│
 │       │  1280×720@60                                  │  r/g/b 24-bit            │
 │       └─ hs/vs/de ──► (delay-line khớp OSD_LATENCY=5) ─┴─►[DVI_TX_Top]─►TMDS pins │
 └──────────────────────────────────────────────────────────────────────────────────┘
```

### 1.2 Bản Mermaid

```mermaid
flowchart TB
    clk([clk 50MHz]):::pin --> PLLS
    rstn([rst_n]):::pin --> RS

    subgraph PLLS[PLL & Reset]
        P1["gowin_pll_sys → sys_clk"]:::sys
        P2["TMDS_PLL → pixel_clk + serial_clk"]:::pix
        P3["Gowin_PLL → ddr_mem_clk"]:::ddr
        RS["reset_sync ×2"]
    end

    subgraph ING[Ingress · sys_clk]
        U["uart_top (EMG)"]:::sys
        SP["spi_slave (EEG/ECG)"]:::sys
        I2["i2c_slave (SpO₂/Temp)"]:::sys
    end

    subgraph RP[Self-test AB13]
        DB["debounce → replay_case"]:::sys
        RR["replay_rom ×3"]:::sys
    end

    MUX{{"MUX: mode_replay?"}}:::sys
    U --> MUX
    SP --> MUX
    RR --> MUX
    DB --> RR
    MUX --> FIFO["sync_fifo ×3 (2048×16)"]:::sys

    subgraph BOOT[Boot weight · sys_clk]
        WR["weight_image_rom 4096×8"]:::sys
        WBL["weight_boot_loader (CRC32 + ddr3_burst_writer)"]:::sys
    end
    WR --> WBL --> DDR[("DDR3MI native 256-bit")]:::ddr

    FIFO --> AI
    AI["biomed_shared_ai_system<br/>STFT + CNN 1 lane time-mux"]:::sys
    I2 --> AI
    HT["hamming/twiddle ROM"]:::sys --> AI
    AI <--> DDR
    DDR --> AI

    AI -->|"{class,trig,conf} 9-bit"| CDC["cdc_bus_handshake + sync_2ff"]:::cdc
    CDC --> OSDIN

    subgraph DISP[Display · pixel_clk]
        VGA["vga_timing 1280×720@60"]:::pix
        WAVE["waveform_display"]:::pix
        OSD["osd_overlay"]:::pix
        TXT["text_renderer"]:::pix
        OSDIN(( ))
        VGA --> WAVE --> OSD --> DVI["DVI_TX_Top"]:::pix
        OSD --- TXT
        OSDIN --> OSD
    end
    DVI --> TMDS([TMDS pins]):::pin

    classDef sys fill:#DCE9F2,stroke:#156082;
    classDef pix fill:#FCE3D4,stroke:#E97132;
    classDef ddr fill:#DDF0DE,stroke:#196B24;
    classDef cdc fill:#EFE0EE,stroke:#A02B93;
    classDef pin fill:#0E2841,color:#fff;
```

### 1.3 Cổng ngoài (FPGA pins)

| Nhóm | Tín hiệu | Hướng | Mô tả |
|---|---|---|---|
| Clock/Reset | `clk`, `rst_n`, `case_next_n` | in | 50 MHz, reset (AA13), nút self-test (AB13) |
| UART | `uart_rx_emg`, `uart_tx_debug` | in/out | EMG vào · debug ra |
| SPI | `spi_sck/mosi/cs_n` | in | EEG/ECG (mode 0, 16-bit) |
| I²C | `i2c_scl`, `i2c_sda` | in/io | SpO₂/nhiệt độ (addr 0x48) |
| DDR3 | `ddr_addr[15]`,`ddr_bank[3]`,`ddr_cs/ras/cas/we`,`ddr_ck(_n)`,`ddr_cke`,`ddr_odt`,`ddr_reset_n`,`ddr_dm[4]`,`ddr_dq[32]`,`ddr_dqs(_n)[4]` | out/io | giao tiếp DDR3 SDRAM |
| HDMI | `tmds_clk_p/n_0`, `tmds_d_p/n_0[2:0]` | out | TMDS/DVI |
| Status | `weight_load_done`, `weight_load_error` | out | đèn báo boot |

### 1.4 Miền clock & reset

| Clock | Tần số | Reset đồng bộ | Khối dùng |
|---|---|---|---|
| `sys_clk` | 50 MHz | `sys_rst_n` (reset_sync) | ingress, FIFO, boot, AI core, DDR ctrl |
| `pixel_clk` | 73.33 MHz | `pixel_rst_n` (reset_sync) | vga/waveform/osd/text/DVI |
| `serial_clk` | 366.67 MHz | — | TMDS serializer (5×) |
| `ddr_mem_clk` | ~400 MHz | — | DDR3 PHY |

**Vượt miền clock (CDC) sys→pixel:** gói quyết định 9-bit `{final_class[2], triggered_sensors[5], confidence[2]}`
qua `cdc_bus_handshake` (nguyên tử); các cờ 1-bit + vitals 8-bit qua `sync_2ff` từng bit.

### 1.5 Cây phân cấp module

```
top_shared_ai
├─ gowin_pll_sys / TMDS_PLL / Gowin_PLL        (vendor PLL)
├─ reset_sync ×2
├─ uart_top → uart_rx, uart_tx                 (EMG ingress + debug)
├─ spi_slave                                   (EEG/ECG ingress)
├─ i2c_slave                                   (SpO₂/Temp ingress)
├─ replay_rom ×3                               (self-test AB13)
├─ sync_fifo ×3                                (đệm mẫu 2048×16)
├─ weight_image_rom → weight_boot_loader → crc32, ddr3_burst_writer
├─ DDR3MI                                       (vendor DDR3 controller)
├─ gowin_bsram_hamming, gowin_bsram_twiddle
├─ biomed_shared_ai_system
│   ├─ ddr3_weight_prefetcher → weight_cache_512x8
│   ├─ stft_top → fft_radix2_64  (+ Hamming & magnitude nội tuyến)
│   ├─ cnn_top → conv2d_engine ×4 (→ mac_unit), relu_unit ×33,
│   │            maxpool_unit ×2, global_maxpool_unit, fc_layer
│   ├─ threshold_proc
│   └─ decision_layer                           (+ 3 hàm severity_map)
├─ cdc_bus_handshake → sync_2ff                 (CDC quyết định)
├─ sync_2ff ×22                                 (cờ + vitals CDC)
├─ vga_timing → waveform_display → osd_overlay → text_renderer
└─ DVI_TX_Top                                   (vendor TMDS)
```

---

## 2. Sơ đồ khối từng module

### 2.1 `biomed_shared_ai_system` — Lõi AI ghép kênh thời gian

**Chức năng:** điều phối 1 lane STFT+CNN dùng chung cho EEG/ECG/EMG (round-robin),
prefetch trọng số DDR3→cache trước mỗi kênh, gộp severity + threshold → decision.

```mermaid
flowchart LR
    subgraph CORE[biomed_shared_ai_system · sys_clk]
        FSM["FSM 6 trạng thái<br/>PREFETCH→RESET→CNN_LOAD<br/>→COLLECT→WAIT→NEXT"]:::ctl
        PF["ddr3_weight_prefetcher"]:::mem
        WC["weight_cache_512x8"]:::mem
        STFT["stft_top"]:::dsp
        CNN["cnn_top"]:::dsp
        SEV["severity_map ×3<br/>(6 lớp → 3 mức)"]:::ctl
        TH["threshold_proc"]:::ctl
        DEC["decision_layer"]:::ctl
    end
    smp[/"eeg/ecg/emg_sample+valid"/] --> FSM --> STFT --> CNN
    DDR[("DDR3")] --> PF --> WC --> CNN
    CNN -->|cnn_class| SEV --> DEC
    vit[/"spo2/temp"/] --> TH --> DEC
    DEC --> out[/"final_class, triggered_sensors,<br/>confidence, decision_update"/]
    classDef ctl fill:#EFE0EE,stroke:#A02B93;
    classDef dsp fill:#DCE9F2,stroke:#156082;
    classDef mem fill:#DDF0DE,stroke:#196B24;
```

| Hướng | Cổng chính | Mô tả |
|---|---|---|
| in | `eeg/ecg/emg_sample[15:0]+valid`, `spo2_raw[8]`,`temp_raw[8]`,`vitals_updated` | mẫu cảm biến + vitals |
| out | `eeg/ecg/emg_ready` | back-pressure cho FIFO |
| io | `hamming_rom_addr/data`, `twiddle_rom_addr/data` | đọc ROM hệ số |
| io | `ddr_cmd/addr/en`, `ddr_rd_data*` | đọc trọng số DDR3 |
| out | `final_class[2]`,`triggered_sensors[5]`,`confidence[2]`,`decision_update` | kết quả → OSD |
| out | `active_channel[2]`,`ai_busy`,`weights_ready`,`weight_prefetch_error`,`cnn_timeout_error` | trạng thái |

**FSM:** `ST_PREFETCH`→`ST_RESET`(flush 15 ck)→`ST_CNN_LOAD`(512 ck)→`ST_COLLECT`(2048 mẫu)→`ST_WAIT`(watchdog 1e6)→`ST_NEXT`(đổi kênh).

---

### 2.2 STFT

#### `stft_top` — điều phối STFT
**Chức năng:** 2048 mẫu → 32 hop×64 → (Hamming → FFT-64 → magnitude → chuẩn hoá) → phổ 32×32 UINT8.

```mermaid
flowchart LR
    in[/"sample_in[16]+valid"/] --> BUF["sample_buf 2048×16 (BSRAM)"]:::mem
    BUF --> HW["Hamming (nội tuyến)<br/>mẫu×rom>>8"]:::dsp
    HW --> FFT["fft_radix2_64"]:::dsp
    FFT --> MAG["magnitude (nội tuyến)<br/>|max|+|min|/2, chuẩn hoá [0,127]"]:::dsp
    MAG --> SB["spec_buf 1024×8 (BSRAM)"]:::mem
    SB --> out[/"spec_out[8]+valid (1024 byte)"/]
    HR[/"hamming_rom"/] --> HW
    TR[/"twiddle_rom"/] --> FFT
    FSM["FSM: IDLE→HAMMING→FFT→MAG→NEXT→OUTPUT"]:::ctl
    classDef mem fill:#DDF0DE,stroke:#196B24;
    classDef dsp fill:#DCE9F2,stroke:#156082;
    classDef ctl fill:#EFE0EE,stroke:#A02B93;
```

| Hướng | Cổng | | Hướng | Cổng |
|---|---|---|---|---|
| in | `sample_in[15:0]`, `sample_valid` | | out | `spec_out[7:0]`, `spec_valid` |
| in | `spec_ready` (back-pressure) | | io | `hamming_rom_addr[6]/data[8]` |
| io | `twiddle_rom_addr[5]/data[32]` | | | |

> ⚠️ `hamming_window.v` và `magnitude_calc.v` tồn tại dạng module độc lập **chỉ** dùng trong
> `biomed_full_system` (study). Trong `stft_top` tổng hợp, hai khối này được **nội tuyến**.

#### `fft_radix2_64` — FFT radix-2 64 điểm
**Chức năng:** FFT 64 điểm, vào INT16, ra Re/Im INT32 nối tiếp theo bin.

```
windowed[64] ─► [bit-reverse] ─► [6 tầng butterfly × twiddle_rom] ─► re_out/im_out + bin_valid/frame_done
                                          ▲ twiddle_addr_out → twiddle_data
```
| in | `x_in[15:0]`,`x_valid`,`frame_start`,`twiddle_data[31:0]` |
| out | `re_out[31:0]`,`im_out[31:0]`,`bin_valid`,`frame_done`,`twiddle_addr_out[4:0]` |

#### `hamming_window` / `magnitude_calc` (module độc lập — dùng ở `biomed_full_system`)
| Module | in | out |
|---|---|---|
| `hamming_window` | `sample_in[16]`,`sample_valid`,`frame_start`,`rom_data[8]` | `windowed_out[16]`,`windowed_valid`,`rom_addr_out[6]` |
| `magnitude_calc` | `re_in[32]`,`im_in[32]`,`bin_valid`,`frame_start` | `mag_out[256]` (32×8),`frame_done` |

---

### 2.3 CNN (Tiny depthwise-separable, INT8)

#### `cnn_top` — điều phối CNN
**Chức năng:** nạp trọng số INT8 từ cache → chạy pipeline trên phổ 32×32 → argmax.

```mermaid
flowchart LR
    spec[/"spec_in[8]+valid+start"/] --> SBUF["spec_buf 1024×8"]:::mem
    SBUF --> DW1["conv2d_engine DW 3×3"]:::dsp --> R1["ReLU"] --> PW1["conv2d_engine PW 1→8"]:::dsp --> R2["ReLU"] --> MP1["MaxPool 32→16"]:::dsp
    MP1 --> DW2["conv2d DW 3×3 (8ch)"]:::dsp --> R3["ReLU"] --> PW2["conv2d PW 8→16"]:::dsp --> R4["ReLU"] --> MP2["MaxPool 16→8"]:::dsp
    MP2 --> GAP["global_maxpool (16)"]:::dsp --> FC["fc_layer 16→6 + argmax"]:::dsp --> out[/"class_out + class_valid"/]
    BS[/"bsram_addr/data<br/>(weight cache)"/] --> SBUF
    classDef mem fill:#DDF0DE,stroke:#196B24;
    classDef dsp fill:#DCE9F2,stroke:#156082;
```

| in | `spec_in[7:0]`,`spec_valid`,`spec_start`,`bsram_data[7:0]` |
| out | `class_out[CLASS_BITS]`,`class_valid`,`bsram_addr[8:0]` |
| **FSM** | `ST_LOAD`(nạp ~280 byte trọng số)→`ST_READY`→`ST_SPEC`(1024 byte)→`ST_INFER`→`ST_DONE` |
| **Con** | `conv2d_engine ×4` (dw1/pw1/dw2/pw2), `relu_unit ×33`, `maxpool_unit ×2`, `global_maxpool_unit`, `fc_layer` |

#### `conv2d_engine` — DW/PW convolution (pipeline 5 tầng)
**Chức năng:** `MODE="DW"` (3×3 depthwise, zero-pad) hoặc `"PW"` (1×1 pointwise, C_IN≤9).

```
x_in ─► STG-RA (đăng ký địa chỉ) ─► STG-RD (đọc line-RAM 3×3) ─► STG0 (mux biên→0)
     ─► STG1 (9 phép nhân INT8×INT16) ─► STG2 (3 tổng-thành-phần) ─► STG3 (tổng+bias)
     ─► STG4 (>>>SHIFT + bão hoà ±127) ─► y_out + y_valid
   4 line-buffer luân phiên (BSRAM) cho cửa sổ 3×3 (DW)
```
| in | `x_in[C_IN*16]`,`x_valid`,`frame_start`,`w[W_DEPTH*8]`,`b[C_OUT_EFF*32]` |
| out | `y_out[C_OUT_EFF*16]`,`y_valid` |

#### `fc_layer` — Fully-connected + argmax (pipeline MAC)
```
gap_in[16×16] ─► ST_FETCH (đăng ký w_sel/a_sel) ─► ST_MAC (acc += w×a)
            ─► ST_SHIFT (>>>shift) ─► ST_CLIP (±127 → logits) ─► ST_ARG_INIT/SCAN (argmax) ─► class_out
```
| in | `gap_in[C_IN*16]`,`gap_valid`,`shift[5]`,`w[C_OUT*C_IN*8]`,`b[C_OUT*32]` |
| out | `logits[C_OUT*8]`,`logits_valid`,`class_out[CLASS_BITS]` |

#### Khối lá CNN (tổ hợp/đơn giản)
| Module | in → out | Ghi chú |
|---|---|---|
| `mac_unit` | `weight[8],act[8],acc_in[32]` → `acc_out[32]` | nhân-cộng tổ hợp |
| `relu_unit` | `x_in[16]` → `y_out[16]` | ReLU + bão hoà [0,127] |
| `maxpool_unit` | `x_in[C*16]+valid+fs` → `y_out[C*16]+valid` | 2×2 → H/2×W/2 |
| `global_maxpool_unit` | `x_in[C*16]+valid+fs` → `gap_out[C*16]+valid` | max mỗi kênh |

---

### 2.4 Threshold & Decision

#### `threshold_proc` — phân ngưỡng vitals (tổ hợp thuần)
```
spo2_raw[8] ─► [ <90→2 | <95→1 | ≥95→0 ] ─► spo2_class[2]
temp_raw[8] ─► [ >78|<70→2 | >75|<72→1 | else→0 ] ─► temp_class[2]
```

#### `decision_layer` — gộp 5 nguồn (biểu quyết đa số)
```mermaid
flowchart LR
    e[/"eeg/ecg/emg_class[2]"/] --> MAX["combined = max(5 nguồn)"]:::ctl
    v[/"spo2/temp_class[2]"/] --> MAX
    MAX --> WIN["shift-reg cửa sổ 5 mẫu"]:::ctl --> CNT["đếm 0/1/2 → đa số<br/>(hoà → mức cao thắng)"]:::ctl
    CNT --> out[/"class_out[2], confidence[2]"/]
    e --> TRIG["triggered_sensors = {>0 mỗi nguồn}"]:::ctl --> out2[/"triggered_sensors[5]"/]
    classDef ctl fill:#EFE0EE,stroke:#A02B93;
```
| in | `eeg/ecg/emg/spo2/temp_class[1:0]`,`classes_valid` | out | `class_out[2]`,`triggered_sensors[5]`,`confidence[2]` |

---

### 2.5 Boot trọng số & Bộ nhớ

#### `weight_boot_loader` — parse ảnh + CRC32 + copy DDR3
```mermaid
flowchart LR
    fl[/"flash_data[8]+valid"/] --> HDR["parse header (magic/len)"]:::ctl
    HDR --> CRC["crc32 (kiểm payload)"]:::mem
    HDR --> TBL["parse bảng N entry"]:::ctl --> COPY["copy payload"]:::ctl
    COPY --> BW["ddr3_burst_writer<br/>byte→beat 256-bit + mask"]:::mem --> ddr[("DDR3")]:::mem
    CRC -->|sai| ERR["crc_error / error"]:::ctl
    classDef ctl fill:#EFE0EE,stroke:#A02B93;
    classDef mem fill:#DDF0DE,stroke:#196B24;
```
**FSM (10 tt):** `IDLE→HEADER→CHECK→TABLE→SKIP→START_WR→COPY→WAIT_WR→DONE/ERROR`.
**Con:** `crc32` (IEEE 802.3, poly 0xEDB88320), `ddr3_burst_writer` (FSM `IDLE→FILL→ISSUE→DONE`).

#### `ddr3_weight_prefetcher` — đọc 1 tile DDR3 → cache
```
start+base_addr ─► [CMD_READ 16 beat×256-bit = 512 B] ─► cache_wr_en/addr[9]/data[8]
   watchdog 0xFFFF chu kỳ → error (chống treo)
FSM: IDLE→ISSUE→WAIT→DRAIN→DONE/ERROR
```

#### Khối nhớ đơn giản
| Module | in → out | Ghi chú |
|---|---|---|
| `weight_cache_512x8` | `wr_en/addr[9]/data[8]`, `rd_addr[9]` → `rd_data[8]` | 512×8, đọc đăng ký 1 ck |
| `weight_image_rom` | `addr[12]` → `dout[8]` | 4096×8 ROM, `$readmemh` |
| `replay_rom` | `addr[13]` → `dout[16]` | 3×2048×16 self-test |
| `sync_fifo` | `WrEn/RdEn/Data[16]` → `Q[16]/Empty/Full` | 2048×16, 1-clock |

---

### 2.6 Sensor Ingress

```mermaid
flowchart LR
    rx[/"uart_rx_emg"/] --> UT["uart_top<br/>(uart_rx + uart_tx)"]:::io --> emg[/"emg_sample[16]+valid"/]
    spi[/"spi_sck/mosi/cs_n"/] --> SPI["spi_slave<br/>mode0, 16-bit"]:::io --> ee[/"rx_data[16]+valid+channel[2]"/]
    i2c[/"scl/sda"/] --> I2C["i2c_slave<br/>addr 0x48"]:::io --> vit[/"spo2_raw[8],temp_raw[8],data_updated"/]
    classDef io fill:#FCE3D4,stroke:#E97132;
```
| Module | Giao thức | FSM |
|---|---|---|
| `uart_top` → `uart_rx`,`uart_tx` | 8N1 @115200, frame `{0xAA,hi,lo,cksum}` | oversampling |
| `spi_slave` | Mode 0, 16-bit MSB `{type[4],sample[12]}`, `rx=sample−2048` | dịch bit theo sck |
| `i2c_slave` | Standard 100 kHz, addr 0x48, reg 0x00=spo2/0x01=temp | `IDLE→ADDR→ACK_A→REG→ACK_R→DATA→ACK_D` |

---

### 2.7 Display (pixel_clk)

```mermaid
flowchart LR
    VGA["vga_timing<br/>1280×720@60"]:::pix --> hv[/"hcount/vcount/de + hs/vs"/]
    hv --> WAVE["waveform_display<br/>3 sóng EEG/ECG/EMG"]:::pix
    WAVE --> wp[/"wave_pixel[24]"/] --> OSD["osd_overlay<br/>banner+thẻ+icon+CLUT"]:::pix
    OSD --- TXT["text_renderer<br/>font 8×16, scale 1×/2×"]:::pix
    OSD --> rgb[/"r/g/b[8]"/] --> DVI["DVI_TX_Top → TMDS"]:::pix
    classDef pix fill:#FCE3D4,stroke:#E97132;
```
| Module | in chính | out |
|---|---|---|
| `vga_timing` | `clk,rst` | `hs,vs,de,active_x[12],active_y[12]` |
| `waveform_display` | `eeg/ecg/emg_sample[8]+valid`,`hcount/vcount/de` | `pixel_out[24]` (CDC sys→pixel nội bộ) |
| `osd_overlay` | `class[2],triggered[5],conf[2],spo2[8],temp[8],wave_pixel[24]` | `r/g/b_out[8]` · `OSD_LATENCY=5` |
| `text_renderer` | `char_ascii[8],char_x/y[12],scale,fg/bg[24]` | `pixel_out[24],pixel_on` |

---

### 2.8 CDC & Common

```mermaid
flowchart LR
    subgraph CDC[Vượt miền clock sys→pixel]
        BUS["cdc_bus_handshake (WIDTH=9)<br/>toggle-handshake nguyên tử"]:::cdc
        S2["sync_2ff (×22)<br/>cờ + vitals từng bit"]:::cdc
    end
    BUS --- TG["sync_2ff (u_toggle_sync)"]:::cdc
    classDef cdc fill:#EFE0EE,stroke:#A02B93;
```
| Module | in → out | Ghi chú |
|---|---|---|
| `cdc_bus_handshake` | `src_data[W]+src_update` → `dst_data[W]+dst_update` | gói nguyên tử, dùng `sync_2ff` bên trong |
| `sync_2ff` | `async_in` → `sync_out` | 2 FF, async-assert/sync-release |
| `reset_sync` | `rst_async_n` → `rst_sync_n` | đồng bộ nhả reset |
| `crc32` | `data[8]+valid` → `crc[32]` | streaming, poly 0xEDB88320 |
| `clock_divider` | `clk_in` → `clk_out` | chia DIV |
| `sram_sp` | `addr/wdata/we/ce` → `rdata` | SRAM đơn cổng đọc đăng ký |

---

### 2.9 Vendor IP (Gowin — chỉ ranh giới)

| Module | Chức năng | Cổng tóm tắt |
|---|---|---|
| `gowin_pll_sys` | PLL 50→`sys_clk` 50 MHz | `clkin`→`clkout0,lock` |
| `TMDS_PLL` | pixel 73.33 + serial 366.67 | `clkin`→`clkout0/1,lock` |
| `Gowin_PLL` | DDR ~400 MHz | `clkin`→`clkout0/1/2,lock` |
| `DDR3MI` | Controller DDR3 native | cmd/wr/rd 256-bit + PHY pins |
| `DVI_TX_Top` | TMDS transmitter | RGB+hs/vs/de → TMDS clk/data |
| `gowin_bsram_hamming/twiddle/cnn_*` | ROM hệ số | `addr`→`dout` (đọc đăng ký) |

---

## Phụ lục — Trạng thái FSM theo module

| Module | FSM |
|---|---|
| `top_shared_ai` (boot) | `BOOT_RESET→LOAD_WEIGHTS→WAIT_CALIB→RUN` |
| `top_shared_ai` (replay) | `R_IDLE→R_ADDR→R_WRITE` |
| `biomed_shared_ai_system` | `PREFETCH→RESET→CNN_LOAD→COLLECT→WAIT→NEXT` |
| `stft_top` | `IDLE→HAMMING→FFT→MAG→NEXT→OUTPUT` |
| `cnn_top` | `LOAD→READY→SPEC→INFER→DONE` |
| `fc_layer` | `IDLE→FETCH→MAC→SHIFT→CLIP→ARG_INIT→ARG_SCAN` |
| `weight_boot_loader` | `IDLE→HEADER→CHECK→TABLE→SKIP→START_WR→COPY→WAIT_WR→DONE/ERROR` |
| `ddr3_weight_prefetcher` | `IDLE→ISSUE→WAIT→DRAIN→DONE/ERROR` |
| `ddr3_burst_writer` | `IDLE→FILL→ISSUE→DONE` |
| `i2c_slave` | `IDLE→ADDR→ACK_A→REG→ACK_R→DATA→ACK_D` |

> *Tài liệu sinh từ phân tích RTL trong `rtl/` (đối chiếu port/FSM/instantiation thực tế).
> NCKH/giáo dục — không phải thiết bị y tế được chứng nhận.*
