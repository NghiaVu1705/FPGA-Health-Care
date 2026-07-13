# NCKH — Hệ thống AI Y sinh thời gian thực (FPGA / ASIC)

Edge-AI giám sát tín hiệu y sinh đa kênh **thời gian thực**, chạy trọn trên FPGA
**Gowin GW5AST-LV138** (Sipeed Tang Mega 138K), xuất cảnh báo + waveform ra HDMI;
có nhánh **ASIC** (ASAP7) dùng chung RTL.

Luồng: EEG/ECG/EMG → **STFT** (phổ 32×32) → **Tiny CNN** phân loại từng kênh +
SpO₂/nhiệt độ → **threshold** → **decision layer** gộp 5 nguồn → **OSD HDMI**.

## Tài liệu trong thư mục này
| File | Nội dung |
|---|---|
| `Spec.md` | Catalog module (tên · nằm trong · chức năng · thông số): top, ingress, STFT, CNN, threshold/decision, boot weight, display, CDC/common, IP Gowin + kết quả synth/verif |
| `Block Diagram.drawio` | Sơ đồ khối 4 trang: Top-Level · Shared-AI Core · Tiny CNN · STFT (mở bằng draw.io / app.diagrams.net) |
| `README.md` | File này |

## Trạng thái hiện tại
- **Target tổng hợp:** `top_shared_ai` (shared-AI 1 lane + DDR3 weight cache).
- **P&R MỚI NHẤT (2026-07-13, `../run_gowin_macos.sh`, place_option 1, DDR đúng
  memory_clk=CLKOUT2 400 MHz):** route sạch, bitstream OK, **TNS = 0 mọi domain**
  — sys_clk Fmax 55.569 (worst setup +2.004 ns), pixel 107.730, ddr_phy 127.171,
  hold +0.140; Logic 38%, CLS 75%, BSRAM 98, DSP 229. Artifact phát hành:
  `../artifacts/pnr/latest/` (kèm bitstream và SHA-256).
  CẢNH BÁO tái phát: nếu STA in "No timing paths to get frequency of clk_ddr!"
  → memory_clk đang nối nhầm CLKOUT0 (24 MHz) — regression này từng bị mất do
  revert nhầm; xem comment tại `u_ddr_pll` trong `../rtl/top/top_shared_ai.v`.
- **Artifact lịch sử (`../Gowin/impl/pnr/`):** `Final.*` 18-Jun (timing đẹp nhưng
  DDR clock SAI — TA1123); `Gowin.*` 22-Jun (DDR fix một phần, netlist thí nghiệm
  −5.6 ns đã revert). Chỉ dùng tra cứu, KHÔNG trích số làm kết quả.
- **Verification (cập nhật 2026-07-13):** 29 DUT / **55 test** cocotb PASS; functional
  coverage **100% (170/170 bin)**; line coverage 96.2% (2,138/2,222), 4 formal BMC PASS. Thêm
  `make coverage_code`, SVA (`make assertions`), multi-seed (`make regression_seeds`).

## Mã nguồn & build
- RTL chuẩn: `../rtl/`  · IP Gowin gom tại `../rtl/gowin_ip/` · top tại `../rtl/top/`.
- Project Gowin: `../Gowin/Gowin.gprj` (top `top_shared_ai`, device GW5AST-LV138PG484AC1/I0);
  hoặc batch: `gw_sh ../run_gowin.tcl`.
- ASIC/OpenROAD: **chưa có trong repo** (future work, mục tiêu 200 MHz ASAP7) —
  chưa có `asic/` lẫn tài liệu asic_readiness; đừng tham chiếu tới chúng.

```bash
# Verification (cocotb + icarus) — venv cũ trong repo đã hỏng (path Desktop/NCKH),
# dùng python3 hệ thống có sẵn cocotb, hoặc tạo venv mới: make -C ../verification setup
cd ../verification
make regression SIM=icarus WAVES=0

# Synthesis/P&R: mở Gowin/Gowin.gprj trong Gowin IDE (Top Module = top_shared_ai)
# hoặc chạy batch: gw_sh run_gowin.tcl  (từ thư mục gốc repo)
```

> Nghiên cứu/giáo dục (NCKH) — **không phải thiết bị y tế được chứng nhận**.
