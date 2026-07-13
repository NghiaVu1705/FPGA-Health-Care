# KẾ HOẠCH CẢI THIỆN DỰ ÁN — FPGA HealthCare System

> **Kế hoạch lịch sử.** Baseline và checklist bên dưới ghi lại trạng thái
> 2026-06-24. Đợt sửa 2026-07-13 đã đạt 29/29 DUT, 55/55 test, functional
> coverage 170/170, lint sạch và 4 formal BMC; số P&R cuối cùng xem README và
> `artifacts/pnr/latest/`. Giữ tài liệu này để truy vết quyết định, không dùng
> các con số baseline làm trạng thái hiện tại.

> Mục tiêu: đưa dự án từ trạng thái hiện tại (43/44 PASS · functional 98.54% · line
> 84.3%) lên **mức hoàn thiện cao nhất** phù hợp công bố học thuật/đồ án nâng cao:
> **xanh hoàn toàn, coverage cao có gate, lint sạch, timing đóng & tài liệu nhất quán.**
>
> Căn cứ: `verification/reports/RTL_VERIFICATION_REPORT.md` (2026-06-24).
> Mã lỗi tham chiếu: C1, M1–M2, m1–m6 (xem §7 báo cáo).

---

## 0. Định nghĩa "Hoàn thiện cao nhất" (Definition of Done)

Một mục được coi là đạt khi thoả **toàn bộ** tiêu chí gate dưới đây:

| Hạng mục | Gate hiện tại | Gate mục tiêu |
|---|---|---|
| Test pass | 43/44 (97.7%) | **44/44 = 100%**, 0 fail, 0 skip không lý do |
| Functional coverage | 98.54% | **100%** (137/137, sau khi dọn bin stale) |
| Line coverage (owned RTL) | 84.3% | **≥95% toàn bộ**, không module nào <85% |
| Branch/FSM coverage | chưa đo | **đo & báo cáo**, FSM ≥90% |
| Lint Verilator `-Wall` | 0 error, ~86 warn | **0 error, 0 warning** (hoặc lint_off có lý do ghi chú) |
| Reset/CDC | 2 SYNCASYNCNET | **0**, có tài liệu chiến lược reset |
| Timing P&R | 0/0 (trước thay đổi) | **re-P&R sau thay đổi, 0/0**, lưu report |
| Tài liệu | lệch thực tế | **đồng bộ số liệu** (README/Spec = đo thực) |
| Tái lập | 3 venv hỏng | **1 lệnh `make setup` + CI xanh** |

---

## Lộ trình theo giai đoạn (ưu tiên giảm dần)

### 🔴 PHASE 1 — Khôi phục "xanh" & nhất quán (P0, ~0.5–1 ngày)

Mục tiêu: pass-rate 100%, functional 100%, tài liệu khớp. Đây là điều kiện cần
trước mọi việc khác.

| # | Việc | File | Tiêu chí đạt | Map |
|---|---|---|---|---|
| 1.1 | Drive `ddr_calib_ok=1` trong `_reset()` của severity_mapper TB | `verification/tests/unit/test_severity_mapper.py` | DUT pass; `severity.level_reached` được hit | C1 |
| 1.2 | Rà **mọi** TB dùng TOPLEVEL `biomed_shared_ai_system` để chắc đều drive port mới | `tests/**`, `models/shared_ai_full_pipeline_tb.v` | grep `ddr_calib_ok` xuất hiện ở tất cả; chạy lại 4 DUT đó PASS | C1 |
| 1.3 | Dọn bin coverage stale `display.osd_icon_content_REMOVED` | `verification/coverage/coverage_plan.json` | merge → 137/137 = 100% | m6 |
| 1.4 | Regression bền vững: bỏ `set -e` trong vòng lặp, tổng hợp PASS/FAIL cuối, trả exit≠0 nếu có fail | `verification/Makefile` (target `regression`) | 1 fail không che DUT sau; exit-code phản ánh đúng | m1 |
| 1.5 | Đồng bộ tài liệu sau khi 1.1–1.3 xong | `README.md` (badges), `docs/Spec.md §11` | "44/44 PASS · 100% functional" = số đo thực | doc |

**Kết quả Phase 1:** 44/44 PASS, functional 100%, regression không che lỗi, tài liệu khớp.

---

### 🟠 PHASE 2 — Nâng coverage & chất lượng test (P1, ~2–3 ngày)

Mục tiêu: line ≥95% mọi module, thêm branch/FSM, không còn "vùng tối".

| # | Việc | Đích cụ thể | Tiêu chí đạt | Map |
|---|---|---|---|---|
| 2.1 | **Test OSD đầy đủ** cho tính năng mới (+172 dòng): banner AI (ai_ready/ai_error/boot), nhãn class EEG/ECG/EMG theo severity, màu thẻ vitals 3 mức | `tests/unit/test_osd_overlay.py` | `osd_overlay` line cov **31% → ≥85%** | M2 |
| 2.2 | **STFT magnitude lớn**: thêm test biên độ cao để phủ LUT `norm_shift` 1..8 (hiện 0 hit, `stft_top.v` quanh dòng 36–43) | `tests/subsystem/test_stft_top.py` | `stft_top` **85% → ≥95%** | cov |
| 2.3 | `fc_layer` phủ nhánh argmax tie/bão hoà/shift auto-calib | `tests/subsystem/test_cnn_top.py` hoặc unit mới | `fc_layer` **89% → ≥95%** | cov |
| 2.4 | Bật & báo cáo **branch + FSM coverage** (Verilator `--coverage` line+toggle có chọn lọc, hoặc đếm FSM-state qua cover bins) | `Makefile` target mới `coverage_branch`; report md | Có số branch/FSM, FSM ≥90% | gate |
| 2.5 | Thêm **scoreboard/golden** cho integration shared_ai (so end-to-end class vs numpy ref) thay vì chỉ smoke-assert | `tests/integration/test_shared_ai_full_pipeline.py` | Kiểm tra giá trị, không chỉ "không treo" | depth |
| 2.6 | Mở rộng **multi-seed** sang nhiều DUT random hơn (thêm fft, fc, i2c, spi vào `SEED_DUTS`) | `Makefile` | 10 seed × DUT mở rộng đều PASS | robust |

**Kết quả Phase 2:** line ≥95% toàn bộ, có branch/FSM coverage, integration kiểm-giá-trị.

---

### 🟡 PHASE 3 — Lint sạch & vững chắc thiết kế (P1, ~1–2 ngày)

Mục tiêu: 0 warning Verilator `-Wall`, reset/CDC chuẩn, không latch ẩn.

| # | Việc | File:điểm | Tiêu chí đạt | Map |
|---|---|---|---|---|
| 3.1 | **Thống nhất chiến lược reset** cho `rst_n`/`pipe_rst_n` (chọn async-assert/sync-release nhất quán, hoặc `lint_off SYNCASYNCNET` kèm lý do) | `biomed_shared_ai_system.v:24,183` | 0 SYNCASYNCNET; ghi chú trong code + Spec §9 | M1 |
| 3.2 | Thêm `default` cho case FFT để loại CASEINCOMPLETE & chắc không infer latch | `fft_radix2_64.v:164` | 0 CASEINCOMPLETE | m2 |
| 3.3 | Soát **WIDTHTRUNC ×30** ở đường cộng/tích luỹ (CNN acc, magnitude, CRC) — sửa hoặc cast tường minh khi xác nhận an toàn | nhiều file | 0 WIDTHTRUNC hoặc cast có chủ đích | m3 |
| 3.4 | Chuẩn hoá **WIDTHEXPAND ×33** (literal đủ rộng, `'0`/`'1`) | nhiều file | 0 WIDTHEXPAND | m3 |
| 3.5 | Chuyển **BLKSEQ ×17** sang non-blocking cho thanh ghi tuần tự | các `always @(posedge)` | 0 BLKSEQ | m4 |
| 3.6 | Thêm target `make lint` (Verilator `-Wall --lint-only` toàn bộ owned RTL) làm gate | `Makefile` | `make lint` exit 0 | gate |

**Kết quả Phase 3:** `make lint` xanh, reset/CDC có tài liệu, không latch ẩn.

---

### 🟢 PHASE 4 — Verification nâng cao & tự động hoá (P2, ~3–5 ngày)

Mục tiêu: chiều sâu verification mức công bố + CI tái lập.

| # | Việc | Tiêu chí đạt |
|---|---|---|
| 4.1 | **Mở rộng SVA**: thêm checker cho stft_top FSM, cnn_top pipeline-count, uart frame, i2c addr/ack, cdc no-glitch | ≥8 module có SVA bind; `make assertions` xanh |
| 4.2 | **Assertion coverage** (cover property) báo cáo cùng functional | có số assertion-cov |
| 4.3 | **CI**: GitHub Actions chạy `make regression + coverage + lint + assertions` mỗi push; badge cập nhật tự động | workflow xanh, badge live |
| 4.4 | **`make setup`** dựng môi trường sạch (pyenv/venv mới, requirements pin) — sửa 3 `.venv` hỏng (shebang trỏ `Desktop/NCKH` cũ) | 1 lệnh dựng được, không phụ thuộc path cũ |
| 4.5 | **Coverage gate trong CI**: fail build nếu functional<100% hoặc line<95% | gate enforced |
| 4.6 | **Formal lite** (yosys SymbiYosys) cho module nhỏ trọng yếu: crc32, decision_layer, threshold_proc, cdc_bus_handshake | property chứng minh bounded |

**Kết quả Phase 4:** mỗi commit được kiểm tự động, môi trường tái lập, có formal điểm chốt.

---

### 🔵 PHASE 5 — Hoàn thiện phạm vi & đóng gói công bố (P3, tuỳ chọn, ~1 tuần)

| # | Việc | Tiêu chí đạt |
|---|---|---|
| 5.1 | **Re-synthesis + re-P&R** sau toàn bộ thay đổi RTL; lưu report tài nguyên + timing | 0 setup/0 hold; bảng tài nguyên cập nhật trong README/Spec |
| 5.2 | Quyết định số phận `asic_top` (đang bị loại do thiếu `asic/` + SRAM macro): bổ sung file & model, hoặc gỡ khỏi Spec §5 | không còn tham chiếu "ma" |
| 5.3 | Hoàn thiện / verify nhánh **full 3-lane** (`top_full_arch`, `biomed_full_system`) hoặc đánh dấu rõ "study-only, không build" | trạng thái rõ ràng, có test tối thiểu |
| 5.4 | **Đo hiệu năng end-to-end** (latency/throughput mỗi kênh, mức tiêu thụ ước lượng) đưa vào paper | bảng số liệu trong `paper/` |
| 5.5 | **Tài liệu reproducibility** + script tái tạo mọi số liệu báo cáo | người ngoài chạy lại ra cùng kết quả |
| 5.6 | Nâng comment ở module thưa (`ddr3_burst_writer` 3%, `weight_boot_loader` 4%, `cnn_top` 5%, `top.v` 4%) | mỗi module có header chức năng + chú thích FSM/timing |

---

## Ma trận ưu tiên (impact × effort)

```
        HIGH IMPACT
            │  1.1 1.3 1.5 (P0, rẻ — làm ngay)
            │  2.1 2.2 (cov, vừa)        3.1 (reset)
   ─────────┼──────────────────────────────────  EFFORT →
            │  1.4 3.6 (gate, rẻ)        4.3 4.4 (CI)
            │  m5 comments               5.1 5.3 (P&R/scope)
        LOW IMPACT
```

**Đường tới hạn (critical path) để "xanh hoàn toàn":** 1.1 → 1.2 → 1.3 → 1.4 → 1.5.
Có thể hoàn tất trong nửa ngày và khôi phục mọi tuyên bố trong README.

---

## Thứ tự thực thi đề xuất (sprint)

1. **Sprint 0 (½ ngày):** Phase 1 trọn vẹn → repo xanh, tài liệu khớp. *(bắt buộc trước)*
2. **Sprint 1 (2–3 ngày):** Phase 2 (coverage) + Phase 3.1/3.2/3.6 (reset, FFT, `make lint`).
3. **Sprint 2 (2 ngày):** Phase 3 còn lại (width/blkseq) + Phase 4.1–4.2 (SVA/assert-cov).
4. **Sprint 3 (2 ngày):** Phase 4.3–4.6 (CI, setup, gate, formal lite).
5. **Sprint 4 (tuỳ chọn):** Phase 5 (re-P&R, scope, paper, comment).

---

## Rủi ro & lưu ý

- **Đang có thay đổi chưa-commit của tác giả** trên 13 file (OSD, maxpool, top,
  reset). Mọi việc sửa nên **đồng bộ với hướng thay đổi đó**, tránh ghi đè (xem memory
  `never-git-checkout-uncommitted`). Commit/branch trước khi sửa hàng loạt.
- **Không có Gowin/Vivado cục bộ** → Phase 5.1 (re-P&R) phải chạy trên máy có Gowin IDE;
  ở đây chỉ chuẩn bị RTL + constraint và lint/sim trước.
- Sửa **WIDTHTRUNC** cần cẩn trọng: một số là cố ý (bão hoà/cắt sau shift). Chỉ sửa khi
  xác nhận; chỗ cố ý thì cast tường minh + comment, **không** đổi hành vi đã verify.
- `make regression` đổi bỏ `set -e` cần giữ exit-code đúng để CI vẫn fail khi có lỗi.

---

## Theo dõi tiến độ (checklist gọn)

- [ ] P1: 44/44 PASS · functional 100% · regression không che lỗi · tài liệu khớp
- [ ] P2: line ≥95% mọi module · branch/FSM đo & đạt · integration kiểm-giá-trị
- [ ] P3: `make lint` 0 warning · reset 0 SYNCASYNCNET · 0 CASEINCOMPLETE
- [ ] P4: ≥8 SVA · CI xanh · `make setup` tái lập · coverage-gate enforced
- [ ] P5: re-P&R 0/0 lưu report · scope asic/3-lane rõ · paper số liệu · comment đủ

---
*Lập bởi RTL Verification Agent dựa trên báo cáo kiểm thử 2026-06-24. Cập nhật checklist
khi hoàn thành từng phase.*
