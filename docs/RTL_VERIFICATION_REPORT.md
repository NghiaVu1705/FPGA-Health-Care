# BÁO CÁO KIỂM THỬ RTL — FPGA HealthCare System

> ⚠️ **SNAPSHOT LỊCH SỬ — ĐÃ LỖI THỜI.** Báo cáo này chụp trạng thái cây làm việc
> ngày 2026-06-24, TRƯỚC Phase 1–5. Các con số "43 PASS · 1 FAIL", "135/137 bin",
> "84.3% line" ở dưới KHÔNG còn đúng: từ Phase 1 (fix test_severity_mapper +
> dọn bin stale) trạng thái 2026-07-13 là **55/55 PASS, functional 170/170 (100%),
> line coverage theo gate hiện hành** — xem `verification/reports/` và README gốc. Giữ file này
> chỉ để tra cứu lịch sử phân tích lỗi.

> Tạo tự động bởi RTL Verification Agent · Ngày chạy: 2026-06-24
> Simulator: Icarus Verilog 13.0 + Verilator 5.048 · cocotb 2.0.1 · Python 3.12.13
> Lệnh tái tạo ở §9. **Chạy trên cây làm việc có thay đổi chưa-commit của tác giả.**

---

## 0. Tóm tắt điều hành (TL;DR)

| Chỉ số | Kết quả | So với README |
|---|---|---|
| DUT / Test | 29 DUT · **44 test** | README ghi 43 |
| Pass / Fail | **43 PASS · 1 FAIL** (97.7%) | README ghi 43/43 ✗ |
| Functional coverage | **135/137 bin = 98.54%** | README ghi 100% ✗ |
| Line coverage (Verilator, owned RTL) | **84.3%** (1645/1952); lõi compute ~94.6% | README ghi ≥90% (một phần) |
| Lint blocker (syntax/elaboration) | **0** | — |
| Lint warning Verilator (lõi) | ~83 (width/style) + 2 SYNCASYNCNET + 1 CASEINCOMPLETE | — |

**Phát hiện chính:** Một thay đổi RTL chưa-commit thêm port mới `ddr_calib_ok` vào
`biomed_shared_ai_system` và dùng nó để *che* (mask) các wire severity. Unit
testbench `test_severity_mapper.py` **chưa được cập nhật** để drive port này →
`*_severity` ra `X` (Icarus) / `0` (Verilator) → **1 test FAIL** và kéo functional
coverage xuống 98.54%. Đây là regression do verification chưa theo kịp interface RTL,
**không phải lỗi logic thiết kế** (integration ở `top_shared_ai.v` đã wire đúng).

---

## 1. Phân tích tổng quan dự án

- **Mục đích dự án:** Hệ thống AI y sinh biên (edge-AI) thời gian thực chạy hoàn toàn
  trên một FPGA. Thu 5 kênh tín hiệu sinh học (EEG/ECG/EMG qua DSP, SpO₂/nhiệt độ qua
  ngưỡng), xử lý chuỗi **STFT → Tiny CNN (INT8) → gộp severity → quyết định 5 nguồn**,
  xuất cảnh báo mức độ + sóng trực tiếp lên HDMI/DVI 1280×720@60.

- **Công nghệ lõi:**
  - DSP: STFT 2048 mẫu → 32 hop × FFT radix-2 64 điểm → phổ 32×32, cửa sổ Hamming,
    magnitude alpha-max, chuẩn hoá bão hoà [0,127].
  - CNN: depthwise-separable INT8 (DW3×3 → PW1×1 → MaxPool ×2 → GlobalMaxPool → FC),
    `conv2d_engine` pipeline 5 tầng có **tách cây cộng để đóng timing** (phân tích slack
    trong header).
  - Kiến trúc **time-multiplex 1 lane** chia sẻ STFT+CNN cho EEG/ECG/EMG (round-robin),
    weight per-kênh stream từ DDR3 → giúp pipeline 3 kênh vừa FPGA tầm trung.
  - Boot weight: ROM ảnh → CRC32 (IEEE 802.3) → ghi DDR3 burst 256-bit → prefetch → cache.
  - **4 miền clock** (sys 50 MHz, pixel 73.33 MHz, serial 366.67 MHz, ddr ~400 MHz) với
    CDC an toàn: `cdc_bus_handshake` (toggle-handshake), `sync_2ff`, con trỏ Gray.
  - Ingress đa giao thức: UART (EMG), SPI (EEG/ECG), I²C (SpO₂/Temp).
  - Display: vga_timing + waveform + OSD overlay + text_renderer (font 8×16).

- **Trình độ học thuật ước lượng: Thạc sĩ (Master) / đầu Tiến sĩ.** Lý do:
  - Thiết kế phức tạp, đa miền clock, có CDC bài bản, có pipeline tối ưu timing với
    phân tích critical-path/slack ghi trực tiếp trong code.
  - Verification chuyên nghiệp: cocotb directed + constrained-random multi-seed, golden
    model parity (scipy STFT, numpy CNN bit-exact), **SVA bind** (4 module), functional
    coverage plan có file JSON + merge tool, code coverage Verilator.
  - Đồng bộ phần mềm (PyTorch QAT) ↔ RTL bit-exact, tài liệu Spec/Block diagram đầy đủ,
    đã P&R đóng timing (0 setup/0 hold) trên thiết bị thật.
  - Trừ điểm để không lên hẳn "Tiến sĩ trưởng thành": một số module thiếu comment, còn
    width-warning, và quy trình verification để lọt 1 regression interface (đề tài
    NCKH/đồ án nâng cao là phù hợp nhất).

- **Tổng số module RTL (sở hữu, synthesizable):** ~38 (chưa kể ~9 wrapper IP Gowin).
- **Tổng số file RTL:** 51 · **~39,949 dòng** (gồm vendor IP).
- **Tổng số DUT verification:** 29 · **44 cocotb test** · 33 file test Python · 4 SVA module.

---

## 2. Kết quả Linting

### 2.1 Icarus (elaboration toàn bộ 29 DUT)
- **Lỗi nghiêm trọng cản trở biên dịch: 0.**
- Cảnh báo: 1 × `$readmemh(biomed_weights.hex): Not enough words ... range [0:4095]`
  tại `top_shared_ai.v:1049` — **mong đợi** (ảnh weight thực 3607 B nạp vào ROM 4096 B;
  phần dư = 0). Không phải lỗi.

### 2.2 Verilator `-Wall --lint-only` (lõi `biomed_shared_ai_system` + 13 file con)
| Loại cảnh báo | Số lượng | Mức | Ghi chú |
|---|---:|---|---|
| `WIDTHEXPAND` | 33 | Minor | Mở rộng độ rộng toán hạng; phổ biến trong style này, phần lớn lành tính |
| `WIDTHTRUNC` | 30 | Minor | Cắt bit khi gán; cần soát vài chỗ phép cộng/tích luỹ để chắc không mất MSB |
| `BLKSEQ` | 17 | Minor (style) | Gán blocking trong `always` tuần tự — nên dùng non-blocking cho thanh ghi |
| `SYNCASYNCNET` | 2 | **Major** | `rst_n` & `pipe_rst_n` (biomed_shared_ai_system.v:24, :183) vừa async vừa sync — rủi ro cây reset khi tổng hợp |
| `CASEINCOMPLETE` | 1 | Minor | `fft_radix2_64.v:164` case chưa phủ hết (vd 0x5); kiểm tra có `default` để tránh latch |

> Width-warning ở mức `-Wall` không cản trở tổng hợp và thường được vendor chấp nhận;
> tuy nhiên `SYNCASYNCNET` đáng review để đảm bảo reset đồng nhất.

---

## 3. Kết quả mô phỏng (regression đầy đủ, mỗi DUT chạy độc lập)

> Lưu ý: `make regression` dùng `set -e` nên **dừng ngay tại DUT fail đầu tiên**
> (severity_mapper, thứ 9/29) — chạy gộp sẽ che mất 20 DUT phía sau. Báo cáo này chạy
> **từng DUT độc lập** để có kết quả đầy đủ.

| # | DUT | Test | Trạng thái | Ghi chú |
|---:|---|---:|---|---|
| 1 | threshold_proc | 1 | ✅ PASS | |
| 2 | decision_layer | 3 | ✅ PASS | gồm fail-safe 2'b11 |
| 3 | stft_top | 2 | ✅ PASS | golden scipy |
| 4 | stft_parity | 1 | ✅ PASS | byte-exact |
| 5 | cnn_top | 1 | ✅ PASS | parity numpy |
| 6 | cnn_submodules | 1 | ✅ PASS | |
| 7 | conv2d_engine_direct | 6 | ✅ PASS | DW/PW |
| 8 | fft_radix2_64 | 1 | ✅ PASS | impulse/DC/sine |
| 9 | **severity_mapper** | 1 | ❌ **FAIL** | `*_severity` = X (xem §7-C1) |
| 10 | uart_top | 1 | ✅ PASS | |
| 11 | spi_slave | 1 | ✅ PASS | |
| 12 | i2c_slave | 1 | ✅ PASS | |
| 13 | cdc_bus_handshake | 2 | ✅ PASS | |
| 14 | vga_timing | 1 | ✅ PASS | |
| 15 | waveform_display | 1 | ✅ PASS | |
| 16 | osd_overlay | 1 | ✅ PASS | test chưa phủ tính năng mới (xem §4) |
| 17 | text_renderer | 1 | ✅ PASS | |
| 18 | weight_boot_loader | 1 | ✅ PASS | |
| 19 | weight_boot_loader_crc | 2 | ✅ PASS | CRC pass+fail |
| 20 | ddr3_weight_prefetcher | 2 | ✅ PASS | |
| 21 | weight_cache | 1 | ✅ PASS | |
| 22 | shared_ai_system | 2 | ✅ PASS | (TB đã được cập nhật drive `ddr_calib_ok`) |
| 23 | shared_ai_timeout | 1 | ✅ PASS | watchdog |
| 24 | shared_ai_full_pipeline | 1 | ✅ PASS | |
| 25 | top_shared_ai_smoke | 4 | ✅ PASS | |
| 26 | vendor_boundary | 1 | ✅ PASS | |
| 27 | full_instance | 1 | ✅ PASS | 3-lane |
| 28 | top_lite | 1 | ✅ PASS | |
| 29 | top_full_lint | 1 | ✅ PASS | |
| | **TỔNG** | **44** | **43 PASS / 1 FAIL** | **97.7%** |

**Chi tiết test FAIL (severity_mapper):**
```
tests/unit/test_severity_mapper.py:57
ValueError: Can't convert LogicArray to int: it contains non-0/1 values   (Icarus)
AssertionError: EEG class 1: severity 0 != 1                              (Verilator)
```
Nguyên nhân: `eeg_severity = ddr_calib_ok ? eeg_severity_map(...) : 2'd0`
(`biomed_shared_ai_system.v:297`). TB không drive `ddr_calib_ok` → undriven →
X (Icarus) hoặc 0 (Verilator). Xem khuyến nghị §8.

---

## 4. Phân tích Coverage

### 4.1 Functional coverage (plan 137 bin)
- **Đạt: 135/137 = 98.54%** (giảm từ 100% do thay đổi gần đây).
- Bin còn thiếu:
  | Bin | DUT | Nguyên nhân |
  |---|---|---|
  | `severity.level_reached` | severity_mapper | Test FAIL trước khi tới `cover()` cuối ⇒ sửa C1 là phục hồi |
  | `display.osd_icon_content_REMOVED` | osd_overlay | Bin **cũ/stale** (tên có hậu tố `_REMOVED`); refactor OSD đã bỏ tính năng icon — cần **dọn khỏi `coverage_plan.json`** |

### 4.2 Code coverage (Verilator line, owned RTL)
- **Tổng: 1645/1952 = 84.3%.** Loại trừ `osd_overlay` (đang phát triển): **94.6%**.
- Phân bố (đầy đủ trong `reports/code_coverage/line_coverage.md`):

| File | % | File | % |
|---|---:|---|---:|
| conv2d_engine | 100 | fft_radix2_64 | 100 |
| maxpool_unit | 100 | global_maxpool_unit | 100 |
| waveform_display | 100 | spi_slave | 100 |
| text_renderer | 100 | threshold_proc | 100 |
| crc32 | 100 | weight_cache_512x8 | 100 |
| relu_unit | 100 | vga_timing | 97 |
| cnn_top | 96 | decision_layer | 96 |
| shared_ai_full_pipeline_tb | 95 | ddr3_burst_writer | 94 |
| ddr3_weight_prefetcher | 93 | biomed_shared_ai_system | 92 |
| weight_boot_loader | 91 | fc_layer | 89 |
| stft_top | 85 | **osd_overlay** | **31** ⬅ |

- **`osd_overlay` 31%** là điểm trừ chi phối: file vừa mở rộng +172 dòng (banner trạng
  thái AI, nhãn class per-channel EEG/ECG/EMG, màu thẻ vitals 3 mức) nhưng
  `test_osd_overlay.py` (62 dòng, 5 assert) chưa kích các nhánh mới.

### 4.3 So mục tiêu
| Loại | Mục tiêu (README) | Thực đo | Đạt? |
|---|---|---|---|
| Functional | 100% | 98.54% | ✗ (do C1) |
| Line (core) | ≥90% | 94.6% lõi / 84.3% gồm OSD | ⚠ (OSD kéo) |
| Test pass | 100% | 97.7% | ✗ (do C1) |

---

## 5. Đánh giá từng module (Scoring)

Thang 1–10. Tiêu chí RTL: **Code** (rõ ràng/comment/style) · **Synth** (latch/timing/
synthesizable) · **Test** (coverage + test riêng). Điểm tổng = trung bình có trọng số.

### 5.1 Module RTL lõi

| Module | Code | Synth | Test | Tổng | Nhận xét |
|---|:--:|:--:|:--:|:--:|---|
| conv2d_engine | 9 | 9 | 10 | **9.3** | Pipeline 5 tầng có phân tích slack; comment xuất sắc; line cov 100%, 6 directed test. |
| fft_radix2_64 | 8 | 8 | 10 | **8.7** | FFT radix-2 sạch, cov 100%; trừ 1 CASEINCOMPLETE (kiểm tra default). |
| decision_layer | 9 | 9 | 9 | **9.0** | Sliding-window majority + fail-safe 2'b11; có SVA bind; cov 96%. |
| threshold_proc | 9 | 10 | 9 | **9.3** | Tổ hợp thuần, comment 51%, cov 100%, biên đầy đủ. |
| stft_top | 8 | 8 | 8 | **8.0** | Orchestrator FSM tốt; cov 85% (vài nhánh timeout/backpressure chưa phủ). |
| cnn_top | 7 | 8 | 9 | **8.0** | Logic mạnh, parity numpy; comment thưa (5%); cov 96%. |
| fc_layer | 8 | 8 | 8 | **8.0** | FC + argmax; cov 89%. |
| maxpool/global_maxpool/relu/mac | 8 | 9 | 9 | **8.7** | Đơn vị nhỏ gọn, cov 100%; maxpool vừa refactor (sửa chưa-commit). |
| weight_boot_loader | 8 | 8 | 8 | **8.0** | FSM 10 trạng thái + CRC32; comment 4% (thấp); cov 91%, test CRC pass/fail. |
| ddr3_weight_prefetcher | 8 | 8 | 9 | **8.3** | Watchdog + burst đọc; SVA bind; cov 93%. |
| ddr3_burst_writer | 7 | 8 | 8 | **7.7** | Stream→beat 256-bit; comment 3% rất thấp; cov 94%. |
| weight_cache_512x8 | 8 | 9 | 8 | **8.3** | Cache đăng ký gọn; cov 100%. |
| biomed_shared_ai_system | 8 | 7 | 8 | **7.7** | Lõi time-mux phức tạp; cov 92%; **2 SYNCASYNCNET trên reset**; là nơi phát sinh regression C1. |
| crc32 | 9 | 9 | 9 | **9.0** | IEEE 802.3 chuẩn, cov 100%, comment tốt. |
| cdc_bus_handshake | 9 | 9 | 9 | **9.0** | CDC toggle-handshake, comment 42%, 2 test. |
| sync_2ff / reset_sync | 9 | 9 | 7 | **8.3** | Sơ cấp đồng bộ chuẩn; kiểm thử gián tiếp. |
| vga_timing | 9 | 9 | 8 | **8.7** | Timing 720p, comment 49%, cov 97%. |
| waveform_display | 8 | 9 | 9 | **8.7** | Cov 100%; comment vừa. |
| osd_overlay | 7 | 7 | 4 | **6.0** | **Đang phát triển:** +172 dòng tính năng mới chưa kiểm thử → **line cov 31%**. Điểm trừ nặng nhất. |
| text_renderer | 8 | 8 | 9 | **8.3** | Font 8×16; cov 100%. |
| spi_slave | 8 | 9 | 9 | **8.7** | Mode-0; cov 100%. |
| i2c_slave | 7 | 8 | 8 | **7.7** | Vừa fix; comment 12%; passes. |
| uart_top/rx/tx | 8 | 8 | 8 | **8.0** | 8N1, handshake; test khung+checksum. |
| sync_fifo | 7 | 8 | 7 | **7.3** | FIFO 1-clock (con trỏ nhị phân) — đúng spec dùng trong 1 domain. |
| top_shared_ai | 8 | 8 | 7 | **7.7** | Top Final 1053 dòng; boot FSM + ingress + display; wire `ddr_calib_ok` đúng; smoke 4 test. |

### 5.2 Module Verification

| Module | Tái sử dụng | Phủ chức năng | Code | Tổng | Nhận xét |
|---|:--:|:--:|:--:|:--:|---|
| functional_coverage (infra) | 9 | 9 | 9 | **9.0** | Plan JSON + merge tool + report md/json; rất bài bản. |
| test_conv2d_engine_direct | 9 | 9 | 9 | **9.0** | 6 test DW/PW, 270 dòng, có cover. |
| test_stft_top / test_stft_parity | 8 | 9 | 8 | **8.3** | Golden scipy + byte-exact parity. |
| test_cnn_top | 8 | 8 | 8 | **8.0** | Parity numpy bit-exact. |
| test_decision_layer | 8 | 9 | 8 | **8.3** | 16 cover, fail-safe. |
| SVA (4 module) | 9 | 8 | 9 | **8.7** | Bind sạch, RTL không bẩn; chỉ Verilator. |
| test_top_shared_ai_smoke | 8 | 8 | 8 | **8.0** | 25 assert, 10 cover, smoke top. |
| test_full_instance | 8 | 8 | 8 | **8.0** | 29 assert, 3-lane. |
| **test_severity_mapper** | 6 | 7 | 5 | **6.0** | Ý tưởng tốt (18 mapping) nhưng **phụ thuộc tín hiệu nội bộ & chưa drive `ddr_calib_ok`** → FAIL. Cần sửa. |
| test_osd_overlay | 6 | 4 | 7 | **5.7** | Chưa theo kịp tính năng mới của DUT (cov 31%). |

---

## 6. Đánh giá mức độ hoàn thiện và Tiến độ

- **Theo plan kiểm thử:** 135/137 bin chức năng đạt (98.54%). 1 bin do regression C1
  (phục hồi được ngay), 1 bin stale cần dọn.
- **Module coverage cao (≥95%):** conv2d, fft, maxpool, decision, cnn_top, vga,
  waveform, threshold, crc, spi, text, weight_cache. Khối DSP/CNN rất chắc.
- **Module coverage thấp cần bổ sung test:** `osd_overlay` (31%), `stft_top` (85% —
  nhánh timeout/backpressure), `fc_layer` (89%).
- **Tiến độ tổng thể:** Phần lõi tính toán (STFT/CNN/decision/memory/CDC) **đã hoàn
  thiện và đóng timing** (P&R 0 setup/0 hold theo README). Đang dở **lớp hiển thị OSD**
  (nâng cấp banner AI + nhãn class + vitals) và **đồng bộ interface `ddr_calib_ok`** giữa
  RTL ↔ unit TB. Ước lượng khối lượng kiểm thử hoàn thành ≈ **95%**; còn lại chủ yếu là
  (a) sửa 1 test interface, (b) viết test cho tính năng OSD mới, (c) dọn bin stale.

---

## 7. Danh sách lỗi & cảnh báo chi tiết

### Critical (làm fail test / sai số liệu công bố)
- **C1 — `test_severity_mapper` FAIL.** `biomed_shared_ai_system.v:297-299` gate
  `*_severity` bằng port mới `ddr_calib_ok`; `tests/unit/test_severity_mapper.py`
  không drive port này → X/0. Kéo theo functional coverage 100%→98.54% và pass-rate
  100%→97.7%. **Tài liệu (README badges, Spec §11) đang nói quá so với thực tế hiện tại.**

### Major
- **M1 — SYNCASYNCNET ×2** (`biomed_shared_ai_system.v:24` `rst_n`, `:183` `pipe_rst_n`):
  reset dùng cả async (sensitivity) lẫn sync. Review để thống nhất chiến lược reset,
  tránh cây reset không đồng nhất khi tổng hợp.
- **M2 — `osd_overlay` line coverage 31%.** Tính năng mới (+172 dòng) chưa có test ⇒
  rủi ro hồi quy hiển thị không bị bắt.

### Minor
- **m1 — `regression` dùng `set -e`** → 1 fail che 20 DUT phía sau (sai lệch nhận thức
  trạng thái). Nên chạy tiếp & tổng hợp cuối (xem §8).
- **m2 — CASEINCOMPLETE** `fft_radix2_64.v:164`: xác nhận có `default` để không infer latch.
- **m3 — WIDTHTRUNC ×30 / WIDTHEXPAND ×33:** soát các phép cộng/tích luỹ rộng để chắc
  không cắt MSB ngoài ý muốn.
- **m4 — BLKSEQ ×17:** gán blocking trong `always` tuần tự — chuyển sang non-blocking.
- **m5 — comment rất thấp** ở `ddr3_burst_writer` (3%), `weight_boot_loader` (4%),
  `cnn_top` (5%), `top.v` (4%).
- **m6 — bin coverage stale** `display.osd_icon_content_REMOVED` còn trong plan.

---

## 8. Khuyến nghị

1. **Sửa C1 (ưu tiên cao, ~5 phút):** trong `_reset()` của `test_severity_mapper.py`,
   thêm `dut.ddr_calib_ok.value = 1` (giống `test_shared_ai_system.py` đã được cập nhật).
   Việc này phục hồi pass-rate 100% và bin `severity.level_reached`.
2. **Viết test OSD mới (M2):** mở rộng `test_osd_overlay.py` phủ banner AI
   (ai_ready/ai_error), nhãn class EEG/ECG/EMG theo severity, màu thẻ vitals 3 mức —
   nâng line cov OSD từ 31% lên ≥80%.
3. **Dọn plan coverage (m6):** xoá bin `display.osd_icon_content_REMOVED` khỏi
   `coverage/coverage_plan.json` (tính năng đã bỏ).
4. **Review reset (M1):** thống nhất async-assert/sync-release cho `rst_n`/`pipe_rst_n`,
   hoặc khoanh `lint_off SYNCASYNCNET` kèm lý do nếu là chủ đích.
5. **Regression bền vững (m1):** đổi target `regression` sang chạy-tiếp-khi-fail rồi
   tổng hợp PASS/FAIL ở cuối (bỏ `set -e` cho vòng lặp, trả exit-code != 0 nếu có fail),
   để 1 fail không che phần còn lại.
6. **Cập nhật tài liệu:** sau khi sửa C1, đồng bộ lại badge README (44 test) và Spec §11;
   nếu chưa sửa thì badge "43/43 PASS, 100%" đang **không khớp** trạng thái cây làm việc.
7. **Lint sạch dần (m2–m4):** thêm `default` cho case FFT, soát WIDTHTRUNC ở đường tích
   luỹ, chuyển BLKSEQ sang non-blocking để nâng chất lượng tổng hợp.

---

## 9. Phụ lục — tái tạo

```bash
cd verification
# Regression đầy đủ, từng DUT độc lập (không che fail):
for d in $(awk -F'?=' '/^DUTS \?=/{$1="";print}' Makefile); do \
  make run_test DUT=$d SIM=icarus WAVES=0; done
# Functional coverage:
python -m coverage.functional_coverage merge \
  --plan coverage/coverage_plan.json --reports reports
# Line coverage (loại severity_mapper đang fail để chạy trọn bộ):
make coverage_code COV_DUTS="threshold_proc decision_layer fft_radix2_64 stft_top \
  cnn_top cnn_submodules weight_boot_loader ddr3_weight_prefetcher weight_cache \
  shared_ai_system shared_ai_full_pipeline osd_overlay text_renderer \
  waveform_display spi_slave"
# Lint:
verilator --lint-only -Wall <filelist sources>
```

Tạo phẩm:
- Log mô phỏng từng DUT: `verification/logs/<dut>_icarus.log`
- Kết quả JUnit: `verification/reports/<dut>_icarus_results.xml`
- Functional coverage: `verification/reports/functional_coverage.{md,json}`
- Line coverage: `verification/reports/code_coverage/line_coverage.md` + `annotated/`

---
*RTL Verification Agent · môi trường: iverilog 13.0 · verilator 5.048 · cocotb 2.0.1 ·
pyenv Python 3.12.13. Báo cáo phản ánh cây làm việc tại 2026-06-24 (có thay đổi chưa-commit).*
