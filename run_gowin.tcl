# =============================================================================
# run_gowin.tcl — Luồng Synthesis + P&R + Bitstream tự động cho top_shared_ai
# =============================================================================
# Cách chạy (từ thư mục gốc repo, cần Gowin IDE V1.9.9+ / khuyến nghị V1.9.11):
#   macOS:                ./run_gowin_macos.sh
#   Linux/Windows:        gw_sh run_gowin.tcl
#   (gw_sh nằm trong Gowin_EDA/IDE/bin của bản Gowin IDE đã cài.)
#
# Kết quả:
#   build_gowin/healthcare/impl/gwsynthesis/healthcare.vg  — netlist synthesis
#   build_gowin/healthcare/impl/pnr/healthcare.fs           — bitstream
#   build_gowin/healthcare/impl/pnr/healthcare.rpt.txt      — tài nguyên
#   build_gowin/healthcare/impl/pnr/healthcare.tr.html      — timing (STA)
#
# Danh sách file phản chiếu ĐÚNG Gowin/Gowin.gprj hiện tại (top.v /
# top_full_arch.v / TMDS_60HZ.sdc bị disable trong .gprj nên KHÔNG add ở đây;
# top_full_arch vượt dung lượng DFF của GW5AST-138 — chỉ dùng cho mô phỏng).
# -----------------------------------------------------------------------------

set REPO [file dirname [file normalize [info script]]]
set RTL  $REPO/rtl

# ── 1. Tạo project ───────────────────────────────────────────────────────────
# GW5AST-LV138PG484AC1/I0, die version B — đúng part trên Sipeed Tang Mega 138K Pro.
create_project -name healthcare -dir $REPO/build_gowin \
    -pn GW5AST-LV138PG484AC1/I0 -device_version B -force

# ── 2. Thêm RTL (thứ tự không quan trọng với GowinSynthesis) ────────────────
# Dùng foreach (không truyền cả Tcl list làm 1 argument — add_file nhận <file...>).
foreach f [list \
    $RTL/common/sync_fifo.v \
    $RTL/common/cdc_bus_handshake.v \
    $RTL/common/clock_divider.v \
    $RTL/common/crc32.v \
    $RTL/common/reset_sync.v \
    $RTL/common/sram_sp.v \
    $RTL/common/sync_2ff.v \
    $RTL/display/osd_overlay.v \
    $RTL/display/text_renderer.v \
    $RTL/display/vga_timing.v \
    $RTL/display/waveform_display.v \
    $RTL/gowin_ip/ddr3_memory_interface/DDR3MI_400M.v \
    $RTL/gowin_ip/dvi_tx/DVI_TX_Top.v \
    $RTL/gowin_ip/gowin_bsram_cnn_ecg.v \
    $RTL/gowin_ip/gowin_bsram_cnn_eeg.v \
    $RTL/gowin_ip/gowin_bsram_cnn_emg.v \
    $RTL/gowin_ip/gowin_bsram_hamming.v \
    $RTL/gowin_ip/gowin_bsram_twiddle.v \
    $RTL/gowin_ip/gowin_pll/TMDS_PLL_60HZ.v \
    $RTL/gowin_ip/gowin_pll/TMDS_PLL_60HZ_mod.v \
    $RTL/gowin_ip/gowin_pll/gowin_pll_400M.v \
    $RTL/gowin_ip/gowin_pll/gowin_pll_400M_mod.v \
    $RTL/gowin_ip/gowin_pll_sys.v \
    $RTL/gowin_ip/pll_init.v \
    $RTL/healthcare_core/cnn_accelerator/cnn_top.v \
    $RTL/healthcare_core/cnn_accelerator/conv2d_engine.v \
    $RTL/healthcare_core/cnn_accelerator/fc_layer.v \
    $RTL/healthcare_core/cnn_accelerator/global_maxpool_unit.v \
    $RTL/healthcare_core/cnn_accelerator/mac_unit.v \
    $RTL/healthcare_core/cnn_accelerator/maxpool_unit.v \
    $RTL/healthcare_core/cnn_accelerator/relu_unit.v \
    $RTL/healthcare_core/decision/decision_layer.v \
    $RTL/healthcare_core/stft/fft_radix2_64.v \
    $RTL/healthcare_core/stft/hamming_window.v \
    $RTL/healthcare_core/stft/magnitude_calc.v \
    $RTL/healthcare_core/stft/stft_top.v \
    $RTL/healthcare_core/threshold/threshold_proc.v \
    $RTL/memory/ddr3_burst_writer.v \
    $RTL/memory/ddr3_weight_prefetcher.v \
    $RTL/memory/weight_boot_loader.v \
    $RTL/memory/weight_cache_512x8.v \
    $RTL/serial_comm/i2c_slave/i2c_slave.v \
    $RTL/serial_comm/spi_slave/spi_slave.v \
    $RTL/serial_comm/uart/uart_rx.v \
    $RTL/serial_comm/uart/uart_top.v \
    $RTL/serial_comm/uart/uart_tx.v \
    $RTL/system/biomed_full_system.v \
    $RTL/system/biomed_shared_ai_system.v \
    $RTL/top/top_shared_ai.v \
] {
    add_file -type verilog $f
}

# ── 3. Constraints: pin (.cst) + timing (.sdc) ───────────────────────────────
add_file -type cst $RTL/constraints/138K_DOCK.cst
add_file -type sdc $RTL/constraints/Final.sdc

# ── 4. Tùy chọn tổng hợp / P&R ───────────────────────────────────────────────
set_option -top_module top_shared_ai
set_option -verilog_std v2001
# $readmemh (biomed_weights.hex, test_*.hex, font8x16.hex) phân giải TƯƠNG ĐỐI
# với thư mục chứa file .v nguồn (rtl/top/, rtl/display/) — giữ nguyên các .hex
# ở đó, KHÔNG cần include path.
set_option -gen_text_timing_rpt 1      ;# xuất thêm báo cáo timing dạng text
set_option -show_all_warn 1
set_option -timing_driven 1            ;# placer ưu tiên timing (thiết kế sát ngưỡng)
set_option -ireg_in_iob 1
set_option -oreg_in_iob 1
# sys_clk đứng trên mép 50 MHz (dao động ±0.4-0.8 ns giữa các run trên họ path
# state->CE RAMREG của FFT). place_option 1 = thuật toán placement thay thế —
# nút vặn không-đụng-RTL để tìm điểm đặt chỗ đóng timing (đo được: option 0
# cho -0.392 ns với DDR wiring đúng).
set_option -place_option 1
# KHÔNG bật bit_compress khi nạp qua openFPGALoader cũ (một số bản không hỗ trợ).
# set_option -bit_compress 1

# ── 5. Chạy Synthesis rồi P&R (run all = syn + pnr + bitstream) ──────────────
run syn
run pnr

# ── 6. Nhắc kiểm tra sau khi chạy ────────────────────────────────────────────
# 1) build_gowin/healthcare/impl/pnr/healthcare.rpt.txt:
#      - "Clock Resource": PRIMARY/LW phải <= 8/8; nếu ERROR PR0004 (unrouted
#        nets) xem docs ghi chú regfile->BSRAM (thiết kế sát ngưỡng routing).
# 2) build_gowin/healthcare/impl/pnr/healthcare.tr.html + healthcare.timing_paths:
#      - block SETUP đầu tiên, dòng 2 = worst slack. Mục tiêu: >= 0 cho cả
#        sys_clk / clk_pixel / clk_tmds_5x / clk_ddr_phy.
#      - KHÔNG được còn WARN TA1123 (clk_ddr phải khớp CLKOUT2 của u_ddr_pll).
# 3) Nạp thử: programmer_cli --device GW5AST-138B --run 2 \
#        --fsFile build_gowin/healthcare/impl/pnr/healthcare.fs
puts "==== run_gowin.tcl DONE — check build_gowin/healthcare/impl/pnr/healthcare.rpt.txt ===="
