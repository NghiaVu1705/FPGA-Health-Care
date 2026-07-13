# FPGA HealthCare System

Hệ thống giám sát y sinh đa phương thức chạy hoàn toàn trên FPGA Gowin
GW5AST-138. Thiết kế thu nhận EEG, ECG, EMG, SpO2 và nhiệt độ; biến đổi ba
tín hiệu điện sinh học sang miền thời gian–tần số; phân loại bằng Tiny CNN
INT8; hợp nhất mức độ nghiêm trọng; và hiển thị waveform/cảnh báo trên HDMI
1280x720@60 Hz.

> Đây là dự án nghiên cứu và giáo dục, không phải thiết bị y tế được chứng
> nhận và không được dùng để đưa ra quyết định chẩn đoán hay điều trị.

## Kết quả đã sign-off

Build cuối được thực hiện bằng Gowin IDE V1.9.11.03 Education với top
`top_shared_ai` cho GW5AST-LV138PG484AC1/I0.

| Hạng mục | Kết quả |
|---|---:|
| Regression RTL | 55/55 test PASS, 29 DUT |
| Functional coverage | 170/170 bin (100%) |
| Line coverage | 2,138/2,222 dòng (96.2%) |
| Formal BMC | 4/4 harness PASS |
| Python/RTL parity | 30/30 frame byte-exact |
| Timing | TNS = 0; không có setup/hold violation |
| Worst setup/hold | +2.004 ns / +0.140 ns |
| `sys_clk` | 50 MHz constraint; Fmax 55.569 MHz |
| Công suất ước tính | 785.530 mW, vectorless toggle rate 0.125 |

Tài nguyên sau place-and-route:

| Resource | Used / Available | Utilization |
|---|---:|---:|
| Logic | 52,268 / 138,240 | 38% |
| Register | 48,222 / 139,095 | 35% |
| CLS | 51,462 / 69,120 | 75% |
| DSP | 229 / 298 | 77% |
| BSRAM | 98 / 340 | 29% |
| I/O | 94 / 297 | 32% |

Đánh giá INT8 tương đương phần cứng trên tập kiểm thử tổng hợp cân bằng:

| Modality | Accuracy | Macro-F1 | RTL parity |
|---|---:|---:|---:|
| EEG | 89.56% | 89.70% | 10/10 |
| ECG | 82.67% | 82.54% | 10/10 |
| EMG | 75.78% | 75.23% | 10/10 |

Các con số AI là benchmark nghiên cứu trên dữ liệu tổng hợp, không phải độ
chính xác lâm sàng.

## Kiến trúc

Ba kênh EEG/ECG/EMG dùng chung một lane STFT–CNN theo round-robin. Khi đến
lượt một kênh, scheduler nạp tile trọng số tương ứng từ DDR3 vào BSRAM, thu
đủ 2,048 mẫu, tạo spectrogram 32x32 rồi chạy Tiny CNN 6 lớp. SpO2 và nhiệt độ
được xử lý song song bằng ngưỡng cố định. Năm mức severity được hợp nhất bằng
majority vote trên cửa sổ 5 mẫu; trường hợp hòa ưu tiên mức nghiêm trọng hơn.

```text
SPI: EEG/ECG ─┐
UART: EMG ────┼─> FIFO ─> Shared STFT 64-point ─> Tiny CNN INT8 ─┐
I2C: SpO2/Temp┘                                                  ├─> Decision ─> CDC ─> HDMI OSD
                         ROM ─> CRC32 ─> DDR3 ─> Weight cache ───┘
```

CNN gồm hai khối depthwise-separable convolution, hai MaxPool, GlobalMaxPool
và fully-connected 16→6. Đường Conv2D được pipeline 5 tầng để đóng timing ở
50 MHz.

## Tài liệu bàn giao

- [`BlockDiagram.drawio`](docs/BlockDiagram.drawio): sơ đồ kiến trúc có thể chỉnh sửa.
- [`Spec.md`](docs/Spec.md): đặc tả module, giao thức, thuật toán, clock/CDC,
  kiểm chứng, quy trình build và giới hạn.
- [`Slide.pptx`](docs/Slide.pptx): slide bảo vệ/tổng kết dự án.
- [`paper.docx`](docs/paper.docx): bài báo học thuật tổng hợp thiết kế và kết quả.

## Cấu trúc mã nguồn

```text
docs/            đặc tả, sơ đồ, slide và paper bàn giao
rtl/             RTL synthesizable, constraint và Gowin vendor IP
verification/    cocotb, SVA, formal, coverage và mô hình Gowin IP
software/        huấn luyện, QAT, hardware-domain fine-tune, export weight
Gowin/           project Gowin IDE và dữ liệu khởi tạo cần cho build
artifacts/       benchmark ML, weight image và P&R sign-off artifact
```

Top build chính thức là `rtl/top/top_shared_ai.v`. `top_full_arch` và
`biomed_full_system` chỉ dùng nghiên cứu/mô phỏng vì kiến trúc ba lane song
song vượt ngân sách tài nguyên của thiết bị đích.

## Chạy kiểm chứng

Yêu cầu Python 3.12+, Icarus Verilog, Verilator, cocotb và SymbiYosys cho
formal.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r verification/requirements.txt

# Toàn bộ regression
make -C verification regression SIM=icarus WAVES=0

# Coverage, SVA và formal
make -C verification coverage_code
make -C verification assertions
make -C verification formal

# Tái lập báo cáo headline
bash verification/scripts/reproduce_report.sh
```

## Huấn luyện và xuất trọng số

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r software/requirements.txt

python software/train.py --device cpu --pretrain-epochs 30 --qat-epochs 15
python software/export_weights.py
python software/hardware_finetune.py --device auto --epochs 20
python software/inference.py --modalities all --parity-frames 10
python software/pack_weight_image.py
```

Ảnh trọng số `BMEDWGT1` dài 3,607 byte gồm header, bảng entry và payload có
CRC32 IEEE 802.3. Boot loader chỉ cấp quyền DDR cho lõi AI sau khi ảnh được
xác thực và DDR3 hoàn tất calibration.

## Build FPGA

Mở `Gowin/Gowin.gprj`, đặt top module `top_shared_ai`, sau đó chạy Synthesis,
Place & Route và Generate Bitstream. Trên macOS có thể chạy headless:

```bash
./run_gowin_macos.sh
```

Bitstream sign-off nằm tại `artifacts/pnr/latest/healthcare.fs`; checksum và
báo cáo STA/resource/power đi kèm trong cùng thư mục. Mọi thay đổi RTL, clock,
reset hoặc constraint đều phải chạy lại toàn bộ synthesis, P&R và STA vì cả
PRIMARY và LW clock network hiện đã sử dụng 8/8.

## Giới hạn

- Chưa có thử nghiệm lâm sàng hoặc đánh giá theo bệnh nhân trên MIT-BIH,
  CHB-MIT hay Ninapro.
- Chưa đo công suất, nhiệt độ và độ ổn định trực tiếp trên bo mạch; công suất
  hiện tại là ước tính vectorless của Gowin.
- Chưa thực hiện hardware-in-the-loop dài hạn, fault injection DDR3 hoặc
  kiểm tra tương thích điện từ.
- Kết quả HDMI, latency và throughput thực tế cần được đo lại trên silicon.
- Các cảnh báo vendor còn lại liên quan thuộc tính/IP được ghi nhận là không
  chặn build; sign-off dựa trên routing hoàn tất và STA không vi phạm.

## Giấy phép

Mã tự phát triển được phát hành theo MIT License. Gowin vendor IP và các file
được tạo bởi công cụ vẫn tuân theo điều khoản của nhà cung cấp.
