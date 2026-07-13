# Đặc Tả Kỹ Thuật — Hệ Thống AI Y Sinh Thời Gian Thực

Catalog module: **tên · nằm trong · chức năng · thông số**. Đối chiếu RTL.

---

## 1. Tổng quan hệ thống

Edge-AI đa kênh: EEG/ECG/EMG → STFT → Tiny CNN (6 lớp) → gập 3 mức severity +
threshold SpO₂/nhiệt độ → decision 5 nguồn → OSD + waveform HDMI/DVI.

| Hạng mục | Thông số |
|---|---|
| Device | Gowin GW5AST-LV138PG484AC1/I0 (Sipeed Tang Mega 138K) |
| Top triển khai | `top_shared_ai` (1 lane STFT+CNN, time-mux EEG/ECG/EMG, weight DDR3) |
| Clock vào | 50 MHz (board) |
| Clock nội | `sys_clk` 50 MHz · `clk_pixel` 73.333 MHz · `clk_tmds_5x` 366.667 MHz · `clk_ddr` ~400 MHz · `clk_ddr_phy` ~100 MHz |
| Sample rate | EEG 256 Hz · ECG 500 Hz · EMG 1000 Hz · SpO₂/Temp qua I²C |
| Đầu ra video | 1280×720@60, TMDS/DVI |
| Phân loại | CNN 6 lớp/kênh → 3 mức severity (Normal/Abnormal/Critical) |

---

## 2. Top-level

| Module | Nằm trong | Chức năng | Thông số |
|---|---|---|---|
| `top_shared_ai` | top FPGA (target Final) | Bọc lõi shared-AI + boot weight DDR3 + ingress + display | Ports: UART/SPI/I²C, DDR3 PHY (addr15/bank3/dq32/dqs4), TMDS (clk±, d±[2:0]), `weight_load_done/error`. Boot FSM 4 trạng thái. ROM ảnh weight 3607 B |
| `top` | top FPGA (thay thế, study-only, enable=0 ở Final) | Top cấu hình full/lite theo tham số. KHÔNG phải target build cuối cùng. Chỉ dùng cho simulation bring-up. | `ENABLE_FULL_AI_LANES`, `ENABLE_EEG_AI_LANE` (mặc định 0 = lite). Không dùng DDR3 (tie-off all pins). |
| `top_full_arch` | top FPGA (study-only, KHÔNG build được) | Top kiến trúc đầy đủ 3-lane song song. Vượt quá dung lượng DFF của GW5AST-138B; chỉ dùng cho mô phỏng full_instance. | Cùng bộ chân với `top_shared_ai`. **Study-only — NOT the Final build target.** |
| `biomed_shared_ai_system` | trong `top_shared_ai` | Lõi AI 1 lane time-mux EEG→ECG→EMG round-robin | `NUM_CLASSES=6`, `CLASS_BITS=3`. FSM 6 trạng thái (PREFETCH/RESET/CNN_LOAD/COLLECT/WAIT/NEXT). `PIPELINE_FLUSH=15`, `CNN_CACHE_LOAD=512`, `CNN_INFER_TIMEOUT=1e6` chu kỳ. Weight base EEG=0/ECG=4096/EMG=8192 |
| `biomed_full_system` | standalone (study-only, chỉ mô phỏng) | Wrapper 3 lane STFT+CNN song song. KHÔNG phải target build. Chỉ dùng cho test full_instance. | ROM/cache per-kênh đưa ra cổng; dùng cho mô phỏng full-instance. **Study-only — NOT the Final build target.** |
| `asic_top` | KHÔNG CÓ trong repo này (future work / external) | Phiên bản ASIC target 200 MHz trên ASAP7. File `asic/asic_top.v` và SRAM macro models chưa có trong snapshot repo này. Đã tài liệu hoá thiết kế trong `docs/asic_readiness_report.md` nhưng chưa triển khai file. | **NOT in this repo** — sẽ bổ sung trong tương lai. Không nằm trong phạm vi verification hiện tại. |

---

## 3. Sensor ingress

| Module | Nằm trong | Chức năng | Thông số |
|---|---|---|---|
| `uart_top` | `top_shared_ai` | Thu EMG qua UART + debug TX | `CLK_FRE=50`, `BAUD=115200`, 8N1. Frame `{0xAA, hi, lo, cksum}`, `cksum=hi^lo` → `emg_sample[15:0]` + `emg_valid` |
| `uart_rx` | `uart_top` | Nhận byte UART | 8N1, oversampling theo `CLK_FRE/BAUD` |
| `uart_tx` | `uart_top` | Phát byte UART debug | 8N1, handshake `dbg_valid/dbg_ready` |
| `spi_slave` | `top_shared_ai` | Thu EEG/ECG qua SPI | Mode 0 (CPOL0/CPHA0), 16-bit MSB-first `{signal_type[3:0], sample[11:0]}`. `channel = bit15 = signal_type[3]` (EEG nibble 0x0, ECG 0x8). `rx_data = sample − 2048` (INT16) |
| `i2c_slave` | `top_shared_ai` | Thu SpO₂/nhiệt độ qua I²C | Standard-mode 100 kHz, addr 7-bit `0x48`. Reg `0x00`=spo2 (UINT8 %), `0x01`=temp (UINT8, 0.5 °C/LSB). Mặc định spo2=98, temp=72. Ghi → `data_updated` |

---

## 4. STFT

| Module | Nằm trong | Chức năng | Thông số |
|---|---|---|---|
| `stft_top` | `biomed_shared_ai_system` | Điều phối STFT: gom mẫu → 32 hop → phổ 32×32 | Vào INT16; gom 2048 mẫu → 32 hop ×64 (không chồng lấn). Ra phổ 32×32 UINT8 = 1024 B (1 byte/chu kỳ), handshake `spec_valid/ready`. FSM 6 trạng thái |
| `hamming_window` | `stft_top` | Nhân cửa sổ Hamming 64 điểm | `mẫu × hamming_rom >> 8`. ROM ngoài `addr[5:0]/data[7:0]` |
| `fft_radix2_64` | `stft_top` | FFT radix-2 64 điểm | Vào INT16, ra Re/Im INT32/bin, `bin_valid/frame_done`. Twiddle ROM `addr[4:0]/data[31:0]` |
| `magnitude_calc` | `stft_top` | Magnitude alpha-max + chuẩn hoá | `|max|+|min|/2`, 32 bin (0..31). Chuẩn hoá theo max hop, **bão hoà [0,127]** |

---

## 5. CNN (Tiny depthwise-separable)

Kiến trúc: **Block1** DW3×3(1ch,32×32)→ReLU→PW1×1(1→8)→ReLU→MaxPool(→16×16);
**Block2** DW3×3(8ch,16×16)→ReLU→PW1×1(8→16)→ReLU→MaxPool(→8×8);
GlobalMaxPool(16ch)→FC(16→6)→argmax.

| Module | Nằm trong | Chức năng | Thông số |
|---|---|---|---|
| `cnn_top` | `biomed_shared_ai_system` | Điều phối CNN: nạp weight → suy luận phổ 32×32 | `NUM_CLASSES` (mặc định module 3, **triển khai = 6**). Vào phổ 32×32 UINT8 + `spec_start`. Ra `class_out`/`class_valid`. Đọc weight cache 512×8 (`bsram_addr[8:0]/data[7:0]`) |
| `conv2d_engine` | `cnn_top` | Convolution DW (3×3) / PW (1×1) | `MODE="DW"/"PW"`, pipeline 5 tầng. Weight INT8, act INT16, bias INT32, `>>SHIFT`, bão hoà ±127. PW yêu cầu `C_IN≤9` |
| `mac_unit` | `conv2d_engine` | Nhân-cộng | Tổ hợp: INT8 × INT8 + acc INT32 |
| `relu_unit` | `cnn_top` | ReLU + bão hoà | Tổ hợp: vào INT16, ra `[0, 127]` |
| `maxpool_unit` | `cnn_top` | MaxPool 2×2 | `C` kênh, `H×W` → `H/2×W/2` |
| `global_maxpool_unit` | `cnn_top` | Global MaxPool | `C` kênh, `H×W` → `C` (max mỗi kênh) |
| `fc_layer` | `cnn_top` | Fully-connected + argmax | `C_IN=16`, `C_OUT=NUM_CLASSES`. Weight INT8, bias INT32, `>>shift`, ra logits + `class_out` (argmax) |

---

## 6. Threshold & Decision

| Module | Nằm trong | Chức năng | Thông số |
|---|---|---|---|
| `threshold_proc` | `biomed_shared_ai_system` | Phân mức SpO₂ & nhiệt độ (tổ hợp thuần) | SpO₂: Normal ≥95, Abnormal 90–94, Critical <90. Temp (0.5°C/LSB): Normal 72–75, Abnormal <72\|>75, Critical <70\|>78. Critical ưu tiên |
| `decision_layer` | `biomed_shared_ai_system` | Gộp 5 nguồn (EEG/ECG/EMG/SpO₂/Temp) | Vào 5×`[1:0]`. Sliding window 5 mẫu, majority (hoà → severity cao thắng). Ra `class_out[1:0]`, `triggered_sensors[4:0]`, `confidence[1:0]` (HIGH ≥4, MEDIUM =3, LOW ≤2). Class 3 → fail-safe Critical |

**Severity map 6 lớp → 3 mức** (hàm trong `biomed_shared_ai_system`):

| Kênh | Normal (→0) | Critical (→2) | Còn lại (→1) |
|---|---|---|---|
| EEG | 0 | 2 | 1,3,4,5 |
| ECG | 0 | 4 | 1,2,3,5 |
| EMG | 0 | 3 | 1,2,4,5 |

---

## 7. Boot weight & Memory

Đường weight: ROM ảnh → `weight_boot_loader` (validate CRC32) → DDR3 → prefetch
→ cache → CNN. Base DDR3: EEG=0, ECG=4096, EMG=8192.

| Module | Nằm trong | Chức năng | Thông số |
|---|---|---|---|
| `weight_image_rom` | `top_shared_ai` | ROM byte chứa ảnh weight đóng gói | 4096×8, đọc đăng ký (1 chu kỳ). Ảnh thực 3607 B |
| `weight_boot_loader` | `top_shared_ai` | Parse ảnh + CRC32 + copy DDR3 | Header 64 B + bảng N×64 B + payload. Magic `BMEDWGT1` v1, `MAX_ENTRIES=16`, CRC32/payload, FSM 10 trạng thái |
| `ddr3_burst_writer` | `weight_boot_loader` | Phát lệnh ghi DDR3 native | Stream byte → beat 256-bit; byte-mask cho beat cuối |
| `ddr3_weight_prefetcher` | `biomed_shared_ai_system` | Đọc 1 tile weight từ DDR3 → cache | 16 beat × 256-bit = **512 B/tile**, `CMD_READ`, watchdog 0xFFFF chu kỳ |
| `weight_cache_512x8` | `biomed_shared_ai_system` | Cache weight local | 512×8, đọc **đăng ký (1 chu kỳ)** |
| `replay_rom` | `top_shared_ai` | ROM mẫu self-test (AB13) | 3 ca × 2048 mẫu × 16-bit/kênh, đọc đăng ký |

**Boot FSM** (`top_shared_ai`): `BOOT_RESET → BOOT_LOAD_WEIGHTS → BOOT_WAIT_CALIB → BOOT_RUN`
(chỉ ghi DDR3 sau `init_calib_complete`). Ảnh decode per-kênh = 481 B (N=6).

**Replay self-test (AB13):** nút cuộn `replay_case` 0→1→2→3→0 (0=live, 1–3=ca demo
Normal/Abnormal/Critical). Vitals giả lập: ca1 SpO₂98/36.0°C, ca2 92/36.0°C, ca3 88/40.0°C.

---

## 8. Display

| Module | Nằm trong | Chức năng | Thông số |
|---|---|---|---|
| `vga_timing` | `top_shared_ai` | Sinh timing video | 1280×720@60: H_FP110/H_SYNC40/H_BP220, V_FP5/V_SYNC5/V_BP20. Ra `hs/vs/de` + `active_x/y[11:0]` |
| `waveform_display` | `top_shared_ai` | Vẽ 3 sóng EEG/ECG/EMG | Vào 3× UINT8 (căn giữa 128) + valid; lái từ dòng ghi (live/replay). Ra `pixel_out[23:0]` |
| `osd_overlay` | `top_shared_ai` | Overlay cảnh báo + vitals + sóng | Vào (pixel_clk) class/triggers/conf/vitals/wave → RGB `r/g/b[7:0]`. `OSD_LATENCY=5` |
| `text_renderer` | `osd_overlay` | Render ký tự bitmap | Font 8×16, `char_ascii`, `scale`, `fg/bg_color[23:0]` |

---

## 9. CDC & Common

| Module | Nằm trong | Chức năng | Thông số |
|---|---|---|---|
| `cdc_bus_handshake` | `top_shared_ai` | Bridge bus multi-bit qua clock | `WIDTH` param, toggle-handshake + latch quasi-static. Dùng cho bó decision 9-bit sys_clk→pixel_clk |
| `sync_2ff` | toàn cục | Đồng bộ 1-bit qua clock | `STAGES=2`, `INIT_VALUE`. Async-assert/sync-release |
| `reset_sync` | `top_shared_ai` | Reset synchronizer | `STAGES=2`, async-assert/sync-release |
| `crc32` | `weight_boot_loader` | CRC32 streaming byte | IEEE 802.3 reflected, poly `0xEDB88320`, init `0xFFFFFFFF` |
| `sync_fifo` | `top_shared_ai` | FIFO đệm mẫu sensor/replay | DEPTH/AW param (top dùng **2048×16**). **Đồng bộ 1 clock** (cổng `clk`); con trỏ nhị phân — chỉ dùng trong 1 clock domain |
| `clock_divider` | tiện ích | Chia clock | `DIV` param |
| `sram_sp` | tiện ích | SRAM đơn cổng | `DEPTH/DATA_W/ADDR_W` param, đọc đăng ký |

---

## 10. Vendor IP (Gowin)

| Module | Nằm trong | Chức năng | Thông số |
|---|---|---|---|
| `gowin_pll_sys` | `top_shared_ai` | PLL hệ thống | 50 MHz → `sys_clk` 50 MHz (ODIV0_SEL=18, VCO 900) |
| `TMDS_PLL` | `top_shared_ai` | PLL HDMI | pixel 73.333 MHz + serial 366.667 MHz (5×) |
| `Gowin_PLL` | `top_shared_ai` | PLL DDR | ~400 MHz |
| `DDR3MI` | `top_shared_ai` | Controller DDR3 (mã hoá v6.0) | Giao diện native cmd/wr/rd 256-bit; PHY addr15/bank3/dq32/dqs4 |
| `DVI_TX_Top` | `top_shared_ai` | TMDS transmitter (mã hoá v3.0) | Vào RGB 24-bit + hs/vs/de; ra TMDS clk±/data±[2:0] |
| `gowin_bsram_hamming` | `top_shared_ai` | ROM hệ số Hamming | 64×8 (`addr[5:0]`) |
| `gowin_bsram_twiddle` | `top_shared_ai` | ROM twiddle FFT | 32×32-bit (`addr[4:0]`) |
| `gowin_bsram_cnn_*` | (per-kênh, full system) | ROM weight CNN | 512×8 (`addr[8:0]`) |

---

## 11. Kết quả

**Synthesis & P&R Final** (top `top_shared_ai`, Gowin IDE V1.9.11.03,
re-P&R 2026-07-13, `place_option 1`; artifact và bitstream tại
`artifacts/pnr/latest/`):

| Tài nguyên | Sử dụng |
|---|---|
| Logic | 52,268/138,240 (38%) |
| Register | 48,222/139,095 (35%) |
| CLS | 51,462/69,120 (75%) |
| DSP | 229/298 (77%) |
| BSRAM | 98/340 (29%) |
| I/O | 94/297 (32%) |

**Timing:** 0 setup / 0 hold violation, TNS = 0 mọi domain; worst setup
+2.004 ns, worst hold +0.140 ns. `sys_clk` 50 MHz đạt Fmax 55.569 MHz;
`clk_pixel` đạt 107.730 MHz; `clk_ddr_phy` đạt 127.171 MHz. Bitstream
`healthcare.fs` OK, SHA-256 ghi trong artifact README.

**Verification (cocotb + icarus, 2026-07-13):** 29 DUT / 55 test PASS (0 fail),
functional coverage 100% (170/170 bin), 4 formal BMC PASS. Bổ sung: line code coverage Verilator
(`make coverage_code`, core RTL 96.2% = 2,138/2,222), SVA bind FSM/decision/prefetcher
(`make assertions`), random multi-seed (`make regression_seeds`).

---

## 12. Performance (estimated — analytical, pending hardware measurement)

> **ALL numbers below are analytical ESTIMATES derived from documented RTL cycle
> budgets and clock frequencies. They have NOT been measured on silicon.**
> Actual performance depends on DDR3 read latency, Gowin-specific P&R timing,
> and real-world sensor sample rates.

### 12.1 Cycle Budget per Channel (time-multiplexed shared-AI lane)

| Phase | Cycles | Derivation |
|-------|--------|------------|
| PREFETCH | ~320 | 16 DDR3 reads × ~20 cycles/read (DDR3MI native interface, 1 beat = 32 B = 512 B total) |
| RESET (pipeline flush) | 15 | `PIPELINE_FLUSH_CYCLES` parameter in `biomed_shared_ai_system.v:19` |
| CNN_LOAD (cache→register copy) | 512 | `CNN_CACHE_LOAD_CYCLES` parameter in `biomed_shared_ai_system.v:20` |
| COLLECT (sample accumulation) | 2048 | 2048 samples per STFT frame, 1 sample/cycle |
| CNN INFERENCE (estimated) | ~8000 | See §12.2 below; watchdog capped at 1,000,000 cycles |
| NEXT (channel advance) | 1 | 1 cycle per transition |
| **Total per channel** | **~10,896** | Sum of above |
| **Time per channel @ 50 MHz** | **~218 μs** | 10,896 × 20 ns |

### 12.2 CNN Inference Latency Breakdown (estimated)

| Layer | Cycles | Formula |
|-------|--------|---------|
| DW1 (32×32×1, 3×3 kernel) | 1024 | H×W = 32×32 |
| PW1 (32×32, 1→8 channels) | 1024 | H×W×C_out_eff = 32×32 (8 parallel MACs) |
| MaxPool1 (16×16×8) | 2048 | (H/2)×(W/2)×C = 16×16×8 |
| DW2 (16×16×8, 3×3 kernel) | 2048 | H×W×C_in = 16×16×8 |
| PW2 (16×16, 8→16 channels) | 256 | H×W (16 parallel MACs) |
| MaxPool2 (8×8×16) | 1024 | (H/2)×(W/2)×C = 8×8×16 |
| GAP (8×8×16, GlobalMaxPool) | 64 | H×W = 8×8 |
| FC (16→6, fully-connected) | 96 | C_in × C_out = 16×6 |
| **Total CNN** | **~7584** | Sum; actual varies slightly with pipeline fill/drain |
| **Watchdog timeout** | 1,000,000 | `CNN_INFER_TIMEOUT` — safety ceiling only |

### 12.3 Per-Channel Throughput

| Channel | Sample Rate | Acquisition Time | Processing Time | Latency (end-to-end) |
|---------|------------|-----------------|-----------------|---------------------|
| EEG | 256 Hz | 2048 / 256 = **8.000 s** | ~218 μs | ~8.000 s |
| ECG | 500 Hz | 2048 / 500 = **4.096 s** | ~218 μs | ~4.096 s |
| EMG | 1000 Hz | 2048 / 1000 = **2.048 s** | ~218 μs | ~2.048 s |

> **Dominant factor:** The system is acquisition-bound, not compute-bound.
> Processing time (~218 μs) is negligible compared to sample collection time
> (seconds).  A full 3-channel round-robin cycle takes ≈ 14.144 s (sum of
> acquisition times + 3×218 μs).
>
> **Inferences per second (IPS):** ~4580 inferences/sec on a single channel
> given pre-collected data (50 MHz / 10,896 cycles). In time-multiplexed
> operation, throughput is determined by the slowest acquisition rate.

### 12.4 Display Pipeline

| Component | Latency | Notes |
|-----------|---------|-------|
| VGA timing | 0 (combinational) | Horizontal/vertical counters are free-running |
| Waveform | 0 | Pixel generated same-cycle from sample buffers |
| OSD overlay | 5 pixel_clk cycles | `OSD_LATENCY=5` in `osd_overlay.v` |
| CDC bus | 2 sys_clk + 3 pixel_clk | Toggle handshake quasi-static latch |
| Total pixel path | < 1 frame | Dominated by CDC sync + OSD pipeline |

### 12.5 Memory Bandwidth (estimated)

| Path | Bandwidth | Notes |
|------|-----------|-------|
| DDR3 write (boot) | 256 bits/beat × 50 MHz / 32 = **400 MB/s** | Theoretical peak; actual limited by DDR3 controller |
| DDR3 read (prefetch) | 256 bits/beat × 50 MHz / 32 = **400 MB/s** | 1 beat = 32 B; 16 beats = 512 B per prefetch |
| Weight ROM→loader | 1 B/cycle @ 50 MHz = **50 MB/s** | Bottleneck is flash_data stream |
| Spectrogram (STFT→CNN) | 1 B/cycle @ 50 MHz = **50 MB/s** | 1024 B per inference

> Nghiên cứu/giáo dục (NCKH) — không phải thiết bị y tế được chứng nhận.
