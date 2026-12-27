// osd_overlay.v — OSD màn hình theo dõi y tế cho hiển thị 1280×720
//
// Bố cục:
//   hàng   0..599 : 3 làn dạng sóng (EEG/ECG/EMG), từ waveform_display.
//   hàng 600..655 : dải trạng thái -> [STATUS: x] [CONF: x] [AI READY]
//   hàng 656..719 : các thẻ cảm biến/chỉ số sinh tồn
//                   [EEG OK/TRIG][ECG ..][EMG ..][SPO2 nn%][TEMP nn.n C]
//
// Định thời: bộ tổng hợp (compositor) theo lớp, pipeline hoàn toàn (không có
// framebuffer). Chuỗi sâu hcount -> chọn-ký-tự -> ROM-font -> điểm ảnh được chia
// thành các tầng ngắn (xem ROM font BSRAM của text_renderer). Tra bảng màu cuối
// cùng có thanh ghi. Độ trễ OSD_LATENCY điểm ảnh; tín hiệu đồng bộ HDMI
// (hs/vs/de) bị làm trễ cùng một lượng trong top_shared_ai.
module osd_overlay #(
    parameter         REQUIRE_METADATA     = 1'b0,
    parameter integer ENABLE_CUSTOM_BANNER = 0
) (
    input  pixel_clk,
    input  rst_n,

    // Vị trí VGA
    input  [11:0] hcount,
    input  [11:0] vcount,
    input         de,

    // Dữ liệu sức khỏe (từ decision_layer + threshold_proc hoặc AE350 OSD mailbox)
    input  [1:0] class_out,           // 0=Bình thường, 1=Bất thường, 2=Nguy kịch
    input  [4:0] triggered_sensors,   // {EEG[4], ECG[3], EMG[2], SpO₂[1], Temp[0]}
    input  [1:0] confidence,          // 0=THẤP, 1=TRUNG BÌNH, 2=CAO
    input        ai_ready,            // current model path ready; independent of retained decision_valid
    input        ai_error,            // 1 = lỗi nạp/boot trọng số (ổn định) -> "AI ERROR"
    // Frame-stable metadata; top bundles these with the numerical fields.
    // 0BOOT 1WARMUP 2READY 3BUSY 4PARTIAL 5STALE 6ERROR 7DEMO.
    input [3:0] health_state,
    input decision_valid,
    input [4:0] source_valid, // {EEG,ECG,EMG,SpO2,Temp}; fresh validity
    input  [2:0] eeg_class,           // lớp CNN per-channel 0..5 (đã hybrid ở top)
    input  [2:0] ecg_class,
    input  [2:0] emg_class,
    input  [7:0] spo2_raw,            // UINT8 [0..100]
    input  [7:0] temp_raw,            // UINT8 0.5°C/LSB

    // Optional 16-char AE350 ASCII banner (little-endian: byte 0 in [7:0] .. byte 15 in [127:120])
    input  [127:0] custom_banner,
    input          custom_banner_en,

    // Đầu vào điểm ảnh dạng sóng (chuyển thẳng từ waveform_display)
    input  [23:0] wave_pixel,

    // Điểm ảnh đầu ra
    output reg [7:0] r_out,
    output reg [7:0] g_out,
    output reg [7:0] b_out
);

// ── Bảng màu ──────────────────────────────────────────────────────────────────
localparam [23:0]
    COLOR_NORMAL   = 24'h00CC44,   // xanh lá
    COLOR_ABNORMAL = 24'hFFAA00,   // hổ phách (vàng cam)
    COLOR_CRITICAL = 24'hFF2222,   // đỏ
    COLOR_WHITE    = 24'hFFFFFF,
    COLOR_GRAY     = 24'h444444,
    COLOR_BLACK    = 24'h000000,
    COLOR_ACTIVE   = 24'h00AAFF,   // xanh dương cho cảm biến đang hoạt động
    COLOR_DARK     = 24'h101820,   // nền của panel
    COLOR_FRAME    = 24'h0088CC,   // viền panel màu lục lam
    COLOR_TEXT_BG  = 24'hF8F8F8,
    COLOR_WAVE_BG  = 24'h111111,
    COLOR_WAVE_GRID= 24'h222222,
    COLOR_EEG      = 24'h00FF88,
    COLOR_ECG      = 24'hFF4444,
    COLOR_EMG      = 24'h4488FF;

localparam [4:0]
    IDX_BLACK    = 5'd0,
    IDX_NORMAL   = 5'd1,
    IDX_ABNORMAL = 5'd2,
    IDX_CRITICAL = 5'd3,
    IDX_WHITE    = 5'd4,
    IDX_GRAY     = 5'd5,
    IDX_ACTIVE   = 5'd6,
    IDX_DARK     = 5'd7,
    IDX_FRAME    = 5'd8,
    IDX_TEXT_BG  = 5'd9,
    IDX_WAVE_BG  = 5'd10,
    IDX_WAVE_GRID= 5'd11,
    IDX_EEG      = 5'd12,
    IDX_ECG      = 5'd13,
    IDX_EMG      = 5'd14;

// Current model availability is independent of the most recent valid decision.
// A frame may show a retained decision while the next model is loading.
localparam [1:0] AI_BOOT = 2'd0, AI_READY = 2'd1, AI_ERR = 2'd2;

function [23:0] palette_rgb;
    input [4:0] idx;
    begin
        case (idx)
            IDX_NORMAL:    palette_rgb = COLOR_NORMAL;
            IDX_ABNORMAL:  palette_rgb = COLOR_ABNORMAL;
            IDX_CRITICAL:  palette_rgb = COLOR_CRITICAL;
            IDX_WHITE:     palette_rgb = COLOR_WHITE;
            IDX_GRAY:      palette_rgb = COLOR_GRAY;
            IDX_ACTIVE:    palette_rgb = COLOR_ACTIVE;
            IDX_DARK:      palette_rgb = COLOR_DARK;
            IDX_FRAME:     palette_rgb = COLOR_FRAME;
            IDX_TEXT_BG:   palette_rgb = COLOR_TEXT_BG;
            IDX_WAVE_BG:   palette_rgb = COLOR_WAVE_BG;
            IDX_WAVE_GRID: palette_rgb = COLOR_WAVE_GRID;
            IDX_EEG:       palette_rgb = COLOR_EEG;
            IDX_ECG:       palette_rgb = COLOR_ECG;
            IDX_EMG:       palette_rgb = COLOR_EMG;
            default:       palette_rgb = COLOR_BLACK;
        endcase
    end
endfunction

function [4:0] wave_rgb_to_idx;
    input [23:0] rgb;
    begin
        case (rgb)
            COLOR_EEG:       wave_rgb_to_idx = IDX_EEG;
            COLOR_ECG:       wave_rgb_to_idx = IDX_ECG;
            COLOR_EMG:       wave_rgb_to_idx = IDX_EMG;
            COLOR_WAVE_GRID: wave_rgb_to_idx = IDX_WAVE_GRID;
            COLOR_WAVE_BG:   wave_rgb_to_idx = IDX_WAVE_BG;
            default:         wave_rgb_to_idx = IDX_WAVE_BG;
        endcase
    end
endfunction

(* syn_ramstyle = "block_ram" *) reg [23:0] clut_rom [0:31];
integer clut_i;
initial begin
    for (clut_i = 0; clut_i < 32; clut_i = clut_i + 1)
        clut_rom[clut_i] = COLOR_BLACK;
    clut_rom[IDX_NORMAL]    = COLOR_NORMAL;
    clut_rom[IDX_ABNORMAL]  = COLOR_ABNORMAL;
    clut_rom[IDX_CRITICAL]  = COLOR_CRITICAL;
    clut_rom[IDX_WHITE]     = COLOR_WHITE;
    clut_rom[IDX_GRAY]      = COLOR_GRAY;
    clut_rom[IDX_ACTIVE]    = COLOR_ACTIVE;
    clut_rom[IDX_DARK]      = COLOR_DARK;
    clut_rom[IDX_FRAME]     = COLOR_FRAME;
    clut_rom[IDX_TEXT_BG]   = COLOR_TEXT_BG;
    clut_rom[IDX_WAVE_BG]   = COLOR_WAVE_BG;
    clut_rom[IDX_WAVE_GRID] = COLOR_WAVE_GRID;
    clut_rom[IDX_EEG]       = COLOR_EEG;
    clut_rom[IDX_ECG]       = COLOR_ECG;
    clut_rom[IDX_EMG]       = COLOR_EMG;
end

// ── Hằng số bố cục ────────────────────────────────────────────────────────────
localparam [11:0] OSD_TOP       = 12'd600;   // thanh HUD bắt đầu ở hàng 600
localparam [11:0] BANNER_BOT    = 12'd656;   // dải banner = hàng 600..655
localparam [11:0] TEXT_Y_BANNER = 12'd612;   // chữ 16x32 (2x) căn giữa trong 600..655
localparam [11:0] TEXT_Y_CARDS  = 12'd680;   // chữ 8x16 (1x) căn giữa trong dải thẻ
localparam [11:0] TEXT_Y_EEG    = 12'd8;     // unused — waveform labels removed Phase 3
localparam [11:0] TEXT_Y_ECG    = 12'd208;   // unused
localparam [11:0] TEXT_Y_EMG    = 12'd408;   // unused

// Độ sâu pixel-pipeline từ (hcount,vcount,de) tới (r,g,b). top_shared_ai làm trễ
// tín hiệu đồng bộ HDMI (hs/vs/de) cùng lượng này; giữ hai bên đồng bộ với nhau.
localparam integer OSD_LATENCY = 5;

// ── Trạng thái dẫn xuất ───────────────────────────────────────────────────────
wire full_valid = !REQUIRE_METADATA || (decision_valid && !ai_error && health_state != 4'd6);
wire [3:0] display_health = ai_error ? 4'd6 : health_state;
wire [4:0] class_idx = !full_valid ? IDX_GRAY : (class_out == 2'd2) ? IDX_CRITICAL :
                       (class_out == 2'd1) ? IDX_ABNORMAL : IDX_NORMAL;
wire [4:0] conf_idx  = !full_valid ? IDX_GRAY : (confidence == 2'd2) ? IDX_NORMAL :
                       (confidence == 2'd1) ? IDX_ABNORMAL : IDX_GRAY;

// Trạng thái AI cho banner: ưu tiên lỗi > sẵn sàng > đang boot
wire [1:0] ai_state     = ai_error ? AI_ERR       : ai_ready ? AI_READY  : AI_BOOT;
wire [4:0] ai_state_idx = ai_error ? IDX_CRITICAL : ai_ready ? IDX_NORMAL : IDX_GRAY;

wire eeg_trig  = triggered_sensors[4];
wire ecg_trig  = triggered_sensors[3];
wire emg_trig  = triggered_sensors[2];
wire spo2_trig = triggered_sensors[1];
wire temp_trig = triggered_sensors[0];

wire spo2_low = (spo2_raw < 8'd95);
wire temp_err = (temp_raw < 8'd72) || (temp_raw > 8'd75);

// ── Lớp ngưỡng SpO2/Temp ở miền pixel: tái dùng threshold_proc (thuần tổ hợp) ───
wire [1:0] spo2_cls;
wire [1:0] temp_cls;
threshold_proc u_thr_osd (
    .spo2_raw  (spo2_raw),
    .temp_raw  (temp_raw),
    .spo2_class(spo2_cls),
    .temp_class(temp_cls)
);
// Màu thẻ sinh tồn 3 mức (Normal=tối, Abnormal=hổ phách, Critical=đỏ)
wire [4:0] spo2_card_idx = (REQUIRE_METADATA && !source_valid[1]) ? IDX_GRAY : (spo2_cls==2'd2) ? IDX_CRITICAL : (spo2_cls==2'd1) ? IDX_ABNORMAL : IDX_DARK;
wire [4:0] temp_card_idx = (REQUIRE_METADATA && !source_valid[0]) ? IDX_GRAY : (temp_cls==2'd2) ? IDX_CRITICAL : (temp_cls==2'd1) ? IDX_ABNORMAL : IDX_DARK;
// Honest real-world clinical & physiological label color coding:
//   - EEG (HMC-151 + Sleep-EDF-78 0..4): physiological sleep stages -> Normal (green); 7 (ABSTAIN) -> Abnormal (amber).
//   - ECG (250 Hz Rhythm/Arrhythmia): 0:NORM -> Normal (green); 1:AFIB AFL -> Critical (red); 2..4 (BRADY/TACHY/ECTOPIC) & 7 (ABSTAIN) -> Abnormal (amber).
//   - EMG (4-ch GRABMyo gestures): 0:REST -> Normal (green); 1..5 motor gestures -> Active (cyan); 7 (ABSTAIN) -> Abnormal (amber).
wire [4:0] eeg_cls_idx = (eeg_class==3'd7) ? IDX_ABNORMAL : (eeg_class<=3'd4) ? IDX_NORMAL : IDX_GRAY;
wire [4:0] ecg_cls_idx = (ecg_class==3'd0) ? IDX_NORMAL   : (ecg_class==3'd1) ? IDX_CRITICAL :
                         ((ecg_class<=3'd4) || (ecg_class==3'd7)) ? IDX_ABNORMAL : IDX_GRAY;
wire [4:0] emg_cls_idx = (emg_class==3'd7) ? IDX_ABNORMAL : (emg_class==3'd0) ? IDX_NORMAL :
                         (emg_class<=3'd5) ? IDX_ACTIVE   : IDX_GRAY;

wire [8:0]  char_col   = hcount[11:3];   // 1x: 1280/8 = 160 cột (thẻ)
wire [11:0] char_x     = {char_col, 3'b000};
wire [7:0]  char_col_b = hcount[11:4];   // 2x: 1280/16 = 80 cột (banner)
wire [11:0] char_x_b   = {char_col_b, 4'b0000};

// Chọn (kênh, lớp, chỉ-số-ô-trong-zone) dùng CHUNG cho 3 vùng nhãn EEG/ECG/EMG để
// gọi chan_label_char/class_name8 MỘT lần (1 mux 64-bit thay vì 3) — giảm LUT/CLS,
// hiển thị y hệt từng pixel. Chỉ dùng khi char_col<96 (vùng nhãn lớp per-channel).
wire [1:0] lbl_ch  = (char_col < 9'd32) ? 2'd0 :
                     (char_col < 9'd64) ? 2'd1 : 2'd2;
wire [2:0] lbl_cls = (char_col < 9'd32) ? eeg_class :
                     (char_col < 9'd64) ? ecg_class : emg_class;
// Mỗi vùng nhãn rộng 32 ô, nên 5 bit thấp chính là chỉ số cục bộ.
wire [4:0] lbl_li  = char_col[4:0];

// ── Giải mã vùng ──────────────────────────────────────────────────────────────
wire in_osd    = (vcount >= OSD_TOP) && de;
wire in_banner = in_osd && (vcount <  BANNER_BOT);
wire in_cards  = in_osd && (vcount >= BANNER_BOT);

wire in_banner_text = in_banner && (vcount >= TEXT_Y_BANNER) && (vcount < TEXT_Y_BANNER + 12'd32);
wire in_cards_text  = in_cards  && (vcount >= TEXT_Y_CARDS)  && (vcount < TEXT_Y_CARDS  + 12'd16);

// Khung panel (viền y tế): biên trên, vạch phân tách banner/thẻ, các vách ngăn.
wire on_top_border = in_osd    && (vcount < OSD_TOP + 12'd2);
wire on_band_sep   = in_osd    && (vcount >= BANNER_BOT - 12'd2) && (vcount < BANNER_BOT);
wire on_banner_div = in_banner && ( (hcount >= 12'd400  && hcount < 12'd402)  ||
                                    (hcount >= 12'd800  && hcount < 12'd802) );
wire on_cards_div  = in_cards  && (hcount >= 12'd1024 && hcount < 12'd1026);
wire hud_frame = on_top_border || on_band_sep || on_banner_div || on_cards_div;

// ── Hàm trợ giúp ASCII (cây nhị phân 3 tầng thay chuỗi if/else 9 tầng cho 74.25 MHz) ─
function [7:0] digit_tens_0_99;
    input [7:0] value;
    begin
        if (value >= 8'd50) begin
            if (value >= 8'd70) begin
                if      (value >= 8'd90) digit_tens_0_99 = "9";
                else if (value >= 8'd80) digit_tens_0_99 = "8";
                else                     digit_tens_0_99 = "7";
            end else begin
                if      (value >= 8'd60) digit_tens_0_99 = "6";
                else                     digit_tens_0_99 = "5";
            end
        end else begin
            if (value >= 8'd30) begin
                if      (value >= 8'd40) digit_tens_0_99 = "4";
                else                     digit_tens_0_99 = "3";
            end else begin
                if      (value >= 8'd20) digit_tens_0_99 = "2";
                else if (value >= 8'd10) digit_tens_0_99 = "1";
                else                     digit_tens_0_99 = "0";
            end
        end
    end
endfunction

function [7:0] digit_ones_0_99;
    input [7:0] value;
    reg [7:0] rem;
    begin
        if (value >= 8'd50) begin
            if (value >= 8'd70) begin
                if      (value >= 8'd90) rem = value - 8'd90;
                else if (value >= 8'd80) rem = value - 8'd80;
                else                     rem = value - 8'd70;
            end else begin
                if      (value >= 8'd60) rem = value - 8'd60;
                else                     rem = value - 8'd50;
            end
        end else begin
            if (value >= 8'd30) begin
                if      (value >= 8'd40) rem = value - 8'd40;
                else                     rem = value - 8'd30;
            end else begin
                if      (value >= 8'd20) rem = value - 8'd20;
                else if (value >= 8'd10) rem = value - 8'd10;
                else                     rem = value;
            end
        end
        /* verilator lint_off WIDTHEXPAND */
        digit_ones_0_99 = 8'h30 + rem[3:0];  // rem[3:0] (4-bit) zero-extends to 8-bit safely
        /* verilator lint_on WIDTHEXPAND */
    end
endfunction

function [7:0] status_char;
    input [4:0] idx;
    input [1:0] cls;
    begin
        case (idx)
            5'd0: status_char = "S";
            5'd1: status_char = "T";
            5'd2: status_char = "A";
            5'd3: status_char = "T";
            5'd4: status_char = "U";
            5'd5: status_char = "S";
            5'd6: status_char = ":";
            5'd7: status_char = " ";
            5'd8:  status_char = (cls == 2'd2) ? "C" : (cls == 2'd1) ? "A" : "N";
            5'd9:  status_char = (cls == 2'd2) ? "R" : (cls == 2'd1) ? "B" : "O";
            5'd10: status_char = (cls == 2'd2) ? "I" : (cls == 2'd1) ? "N" : "R";
            5'd11: status_char = (cls == 2'd2) ? "T" : (cls == 2'd1) ? "O" : "M";
            5'd12: status_char = (cls == 2'd2) ? "I" : (cls == 2'd1) ? "R" : "A";
            5'd13: status_char = (cls == 2'd2) ? "C" : (cls == 2'd1) ? "M" : "L";
            5'd14: status_char = (cls == 2'd2) ? "A" : (cls == 2'd1) ? "A" : " ";
            5'd15: status_char = (cls == 2'd2) ? "L" : (cls == 2'd1) ? "L" : " ";
            default: status_char = " ";
        endcase
    end
endfunction

// Health is independent of clinical/demo severity. Never label missing input
// NORMAL. The producer derives health from readiness/fault/freshness and freezes
// the complete bundle for the displayed frame.
function [7:0] health_char;
    input [4:0] idx;
    input [3:0] state_code;
    reg [63:0] tail8;
    begin
        case (state_code)
            4'd0: tail8 = "BOOT    ";
            4'd1: tail8 = "WARMUP  ";
            4'd2: tail8 = "READY   ";
            4'd3: tail8 = "BUSY    ";
            4'd4: tail8 = "PARTIAL ";
            4'd5: tail8 = "STALE   ";
            4'd6: tail8 = "ERROR   ";
            4'd7: tail8 = "DEMO    ";
            4'd8: tail8 = "ABSTAIN ";
            default: tail8 = "UNAVAIL ";
        endcase
        case (idx)
            5'd0:  health_char = "S";
            5'd1:  health_char = "T";
            5'd2:  health_char = "A";
            5'd3:  health_char = "T";
            5'd4:  health_char = "U";
            5'd5:  health_char = "S";
            5'd6:  health_char = ":";
            5'd7:  health_char = " ";
            5'd8:  health_char = tail8[63:56];
            5'd9:  health_char = tail8[55:48];
            5'd10: health_char = tail8[47:40];
            5'd11: health_char = tail8[39:32];
            5'd12: health_char = tail8[31:24];
            5'd13: health_char = tail8[23:16];
            5'd14: health_char = tail8[15:8];
            5'd15: health_char = tail8[7:0];
            default: health_char = " ";
        endcase
    end
endfunction

function [7:0] availability_char;
    input [4:0] idx;
    input ready_flag;
    input error_flag;
    input demo_flag;
    reg [167:0] av_text;
    begin
        if (error_flag)                   av_text = "AI ERROR             ";
        else if (demo_flag && !ready_flag) av_text = "DEMO / AI UNAVAILABLE";
        else if (!ready_flag)             av_text = "AI UNAVAILABLE       ";
        else if (demo_flag)               av_text = "DEMO / AI READY      ";
        else                              av_text = "AI READY             ";
        case (idx)
            5'd0:  availability_char = av_text[167:160];
            5'd1:  availability_char = av_text[159:152];
            5'd2:  availability_char = av_text[151:144];
            5'd3:  availability_char = av_text[143:136];
            5'd4:  availability_char = av_text[135:128];
            5'd5:  availability_char = av_text[127:120];
            5'd6:  availability_char = av_text[119:112];
            5'd7:  availability_char = av_text[111:104];
            5'd8:  availability_char = av_text[103:96];
            5'd9:  availability_char = av_text[95:88];
            5'd10: availability_char = av_text[87:80];
            5'd11: availability_char = av_text[79:72];
            5'd12: availability_char = av_text[71:64];
            5'd13: availability_char = av_text[63:56];
            5'd14: availability_char = av_text[55:48];
            5'd15: availability_char = av_text[47:40];
            5'd16: availability_char = av_text[39:32];
            5'd17: availability_char = av_text[31:24];
            5'd18: availability_char = av_text[23:16];
            5'd19: availability_char = av_text[15:8];
            5'd20: availability_char = av_text[7:0];
            default: availability_char = " ";
        endcase
    end
endfunction

function [7:0] confidence_char;
    input [4:0] idx;
    input [1:0] conf;
    begin
        case (idx)
            5'd0: confidence_char = "C";
            5'd1: confidence_char = "O";
            5'd2: confidence_char = "N";
            5'd3: confidence_char = "F";
            5'd4: confidence_char = ":";
            5'd5: confidence_char = " ";
            5'd6: confidence_char = (conf == 2'd2) ? "H" : (conf == 2'd1) ? "M" : "L";
            5'd7: confidence_char = (conf == 2'd2) ? "I" : (conf == 2'd1) ? "E" : "O";
            5'd8: confidence_char = (conf == 2'd2) ? "G" : (conf == 2'd1) ? "D" : "W";
            5'd9: confidence_char = (conf == 2'd2) ? "H" : " ";
            default: confidence_char = " ";
        endcase
    end
endfunction

function [7:0] ai_char;       // "AI READY" / "AI ERROR" / "AI BOOT" — 8 ký tự
    input [2:0] idx;
    input [1:0] st;           // AI_ERR / AI_READY / AI_BOOT
    begin
        case (idx)
            3'd0: ai_char = "A";
            3'd1: ai_char = "I";
            3'd2: ai_char = " ";
            3'd3: ai_char = (st==AI_ERR) ? "E" : (st==AI_READY) ? "R" : "B";
            3'd4: ai_char = (st==AI_ERR) ? "R" : (st==AI_READY) ? "E" : "O";
            3'd5: ai_char = (st==AI_ERR) ? "R" : (st==AI_READY) ? "A" : "O";
            3'd6: ai_char = (st==AI_ERR) ? "O" : (st==AI_READY) ? "D" : "T";
            3'd7: ai_char = (st==AI_ERR) ? "R" : (st==AI_READY) ? "Y" : " ";
            default: ai_char = " ";
        endcase
    end
endfunction

function [7:0] spo2_value_char;
    input [4:0] idx;
    input [7:0] value;
    reg [7:0] clipped;
    begin
        clipped = (value > 8'd100) ? 8'd100 : value;
        case (idx)
            5'd0: spo2_value_char = "S";
            5'd1: spo2_value_char = "P";
            5'd2: spo2_value_char = "O";
            5'd3: spo2_value_char = "2";
            5'd4: spo2_value_char = ":";
            5'd5: spo2_value_char = " ";
            5'd6: spo2_value_char = (clipped >= 8'd100) ? "1" : digit_tens_0_99(clipped);
            5'd7: spo2_value_char = (clipped >= 8'd100) ? "0" : digit_ones_0_99(clipped);
            5'd8: spo2_value_char = (clipped >= 8'd100) ? "0" : "%";
            5'd9: spo2_value_char = (clipped >= 8'd100) ? "%" : " ";
            default: spo2_value_char = " ";
        endcase
    end
endfunction

function [7:0] temp_value_char;
    input [5:0] idx;
    input [7:0] raw;
    reg [7:0] temp_c;
    begin
        temp_c = {1'b0, raw[7:1]};
        case (idx)
            6'd0: temp_value_char = "T";
            6'd1: temp_value_char = "E";
            6'd2: temp_value_char = "M";
            6'd3: temp_value_char = "P";
            6'd4: temp_value_char = ":";
            6'd5: temp_value_char = " ";
            6'd6: temp_value_char = digit_tens_0_99(temp_c);
            6'd7: temp_value_char = digit_ones_0_99(temp_c);
            6'd8: temp_value_char = ".";
            6'd9: temp_value_char = raw[0] ? "5" : "0";
            6'd10: temp_value_char = " ";
            6'd11: temp_value_char = "C";
            default: temp_value_char = " ";
        endcase
    end
endfunction

// ── Per-channel honest real-world clinical & physiological 8-char labels ──────
//   ch=0 EEG (64 Hz Sleep Staging):    WAKE, STAGE N1, STAGE N2, STAGE N3, REM, RESERVED (+7:ABSTAIN)
//   ch=1 ECG (250 Hz Rhythm):          NORM, AFIB AFL, BRADY, TACHY, ECTOPIC, RESERVED (+7:ABSTAIN)
//   ch=2 EMG (4-ch Forearm Gestures):  REST, WRST EXT, WRST FLX, SUPINAT, HND OPEN, HND CLOS (+7:ABSTAIN)
function [63:0] class_name8;   // 8 ASCII chars packed MSB-first
    input [1:0] ch;            // 0=EEG, 1=ECG, 2=EMG
    input [2:0] cls;
    begin
        case ({ch, cls})
            {2'd0,3'd0}: class_name8 = "WAKE    ";
            {2'd0,3'd1}: class_name8 = "STAGE N1";
            {2'd0,3'd2}: class_name8 = "STAGE N2";
            {2'd0,3'd3}: class_name8 = "STAGE N3";
            {2'd0,3'd4}: class_name8 = "REM     ";
            {2'd0,3'd5}: class_name8 = "RESERVED";
            {2'd0,3'd7}: class_name8 = "ABSTAIN ";
            {2'd1,3'd0}: class_name8 = "NORM    ";
            {2'd1,3'd1}: class_name8 = "AFIB AFL";
            {2'd1,3'd2}: class_name8 = "BRADY   ";
            {2'd1,3'd3}: class_name8 = "TACHY   ";
            {2'd1,3'd4}: class_name8 = "ECTOPIC ";
            {2'd1,3'd5}: class_name8 = "RESERVED";
            {2'd1,3'd7}: class_name8 = "ABSTAIN ";
            {2'd2,3'd0}: class_name8 = "REST    ";
            {2'd2,3'd1}: class_name8 = "WRST EXT";
            {2'd2,3'd2}: class_name8 = "WRST FLX";
            {2'd2,3'd3}: class_name8 = "SUPINAT ";
            {2'd2,3'd4}: class_name8 = "HND OPEN";
            {2'd2,3'd5}: class_name8 = "HND CLOS";
            {2'd2,3'd7}: class_name8 = "ABSTAIN ";
            default:     class_name8 = "UNAVAIL ";
        endcase
    end
endfunction

function [7:0] chan_word_char; // "Exx: <8-char-name>" indexed solely by local cell `li` (0..31)
    input [4:0]  li;
    input [7:0]  mid_ch;
    input [63:0] nm;
    begin
        case (li)
            5'd0:  chan_word_char = "E";
            5'd1:  chan_word_char = mid_ch;
            5'd2:  chan_word_char = "G";
            5'd3:  chan_word_char = ":";
            5'd4:  chan_word_char = " ";
            5'd5:  chan_word_char = nm[63:56];
            5'd6:  chan_word_char = nm[55:48];
            5'd7:  chan_word_char = nm[47:40];
            5'd8:  chan_word_char = nm[39:32];
            5'd9:  chan_word_char = nm[31:24];
            5'd10: chan_word_char = nm[23:16];
            5'd11: chan_word_char = nm[15:8];
            5'd12: chan_word_char = nm[7:0];
            default: chan_word_char = " ";
        endcase
    end
endfunction

function [7:0] sev_tag_char;   // " NORM"/" ABN "/" CRIT" — nhãn lớp cho SpO2/Temp
    input [2:0] li;
    input [1:0] sev;           // 0=Normal,1=Abnormal,2=Critical
    begin
        case (li)
            3'd0: sev_tag_char = " ";
            3'd1: sev_tag_char = (sev==2'd2) ? "C" : (sev==2'd1) ? "A" : "N";
            3'd2: sev_tag_char = (sev==2'd2) ? "R" : (sev==2'd1) ? "B" : "O";
            3'd3: sev_tag_char = (sev==2'd2) ? "I" : (sev==2'd1) ? "N" : "R";
            3'd4: sev_tag_char = (sev==2'd2) ? "T" : (sev==2'd1) ? " " : "M";
            default: sev_tag_char = " ";
        endcase
    end
endfunction

// ── Chọn ký tự văn bản + màu (một tầng tổ hợp nông cho >100 MHz pixel_clk) ────
reg [7:0]  char_ascii;
reg [4:0]  text_fg_idx;
reg [4:0]  text_bg_idx;
reg        text_scale;
reg [11:0] char_x_sel;
reg [11:0] char_y_sel;

wire [7:0] banner_rel = char_col_b - 8'd50;
wire [7:0] conf_rel   = char_col_b - 8'd25;

// Pre-compute frame-static SpO2 & Temp ASCII digits off the `hcount` critical path.
wire [7:0] spo2_clipped_w = (spo2_raw > 8'd100) ? 8'd100 : spo2_raw;
wire       spo2_ge100_w   = (spo2_raw >= 8'd100);
wire [7:0] spo2_d6_w      = spo2_ge100_w ? "1" : digit_tens_0_99(spo2_clipped_w);
wire [7:0] spo2_d7_w      = spo2_ge100_w ? "0" : digit_ones_0_99(spo2_clipped_w);
wire [7:0] spo2_d8_w      = spo2_ge100_w ? "0" : "%";
wire [7:0] spo2_d9_w      = spo2_ge100_w ? "%" : " ";

wire [7:0] temp_int_w     = {1'b0, temp_raw[7:1]};
wire [7:0] temp_d6_w      = digit_tens_0_99(temp_int_w);
wire [7:0] temp_d7_w      = digit_ones_0_99(temp_int_w);
wire [7:0] temp_d9_w      = temp_raw[0] ? "5" : "0";

// Pre-evaluate the three 64-bit channel diagnosis strings directly from the
// VSYNC-latched frame-constant `eeg_class`/`ecg_class`/`emg_class` inputs so
// `class_name8` is 100% off the `hcount` (`osd_x_pipe[4]`) critical path!
wire [63:0] eeg_nm_w       = (REQUIRE_METADATA && !source_valid[4]) ? "UNAVAIL " : class_name8(2'd0, eeg_class);
wire [63:0] ecg_nm_w       = (REQUIRE_METADATA && !source_valid[3]) ? "UNAVAIL " : class_name8(2'd1, ecg_class);
wire [63:0] emg_nm_w       = (REQUIRE_METADATA && !source_valid[2]) ? "UNAVAIL " : class_name8(2'd2, emg_class);
wire [4:0]  eeg_card_fg_w  = (REQUIRE_METADATA && !source_valid[4]) ? IDX_GRAY   : eeg_cls_idx;
wire [4:0]  ecg_card_fg_w  = (REQUIRE_METADATA && !source_valid[3]) ? IDX_GRAY   : ecg_cls_idx;
wire [4:0]  emg_card_fg_w  = (REQUIRE_METADATA && !source_valid[2]) ? IDX_GRAY   : emg_cls_idx;
wire [7:0]  eeg_lbl_char_w = chan_word_char(char_col[4:0], "E", eeg_nm_w);
wire [7:0]  ecg_lbl_char_w = chan_word_char(char_col[4:0], "C", ecg_nm_w);
wire [7:0]  emg_lbl_char_w = chan_word_char(char_col[4:0], "M", emg_nm_w);

wire spo2_inv_w = REQUIRE_METADATA && !source_valid[1];
reg [7:0] spo2_card_char_w;
always @(*) begin
    case (char_col[4:0])
        5'd0:  spo2_card_char_w = "S";
        5'd1:  spo2_card_char_w = "P";
        5'd2:  spo2_card_char_w = "O";
        5'd3:  spo2_card_char_w = "2";
        5'd4:  spo2_card_char_w = ":";
        5'd5:  spo2_card_char_w = " ";
        5'd6:  spo2_card_char_w = spo2_inv_w ? "-" : spo2_d6_w;
        5'd7:  spo2_card_char_w = spo2_inv_w ? "-" : spo2_d7_w;
        5'd8:  spo2_card_char_w = spo2_inv_w ? "-" : spo2_d8_w;
        5'd9:  spo2_card_char_w = spo2_inv_w ? "-" : spo2_d9_w;
        5'd12: spo2_card_char_w = spo2_inv_w ? " " : sev_tag_char(3'd1, spo2_cls);
        5'd13: spo2_card_char_w = spo2_inv_w ? " " : sev_tag_char(3'd2, spo2_cls);
        5'd14: spo2_card_char_w = spo2_inv_w ? " " : sev_tag_char(3'd3, spo2_cls);
        5'd15: spo2_card_char_w = spo2_inv_w ? " " : sev_tag_char(3'd4, spo2_cls);
        default: spo2_card_char_w = " ";
    endcase
end

wire temp_inv_w = REQUIRE_METADATA && !source_valid[0];
reg [7:0] temp_card_char_w;
always @(*) begin
    case (char_col[4:0])
        5'd0:  temp_card_char_w = "T";
        5'd1:  temp_card_char_w = "E";
        5'd2:  temp_card_char_w = "M";
        5'd3:  temp_card_char_w = "P";
        5'd4:  temp_card_char_w = ":";
        5'd5:  temp_card_char_w = " ";
        5'd6:  temp_card_char_w = temp_inv_w ? "-" : temp_d6_w;
        5'd7:  temp_card_char_w = temp_inv_w ? "-" : temp_d7_w;
        5'd8:  temp_card_char_w = temp_inv_w ? "-" : ".";
        5'd9:  temp_card_char_w = temp_inv_w ? "-" : temp_d9_w;
        5'd10: temp_card_char_w = temp_inv_w ? "-" : " ";
        5'd11: temp_card_char_w = temp_inv_w ? "-" : "C";
        5'd14: temp_card_char_w = temp_inv_w ? " " : sev_tag_char(3'd1, temp_cls);
        5'd15: temp_card_char_w = temp_inv_w ? " " : sev_tag_char(3'd2, temp_cls);
        5'd16: temp_card_char_w = temp_inv_w ? " " : sev_tag_char(3'd3, temp_cls);
        5'd17: temp_card_char_w = temp_inv_w ? " " : sev_tag_char(3'd4, temp_cls);
        default: temp_card_char_w = " ";
    endcase
end

/* verilator lint_off WIDTHTRUNC */
always @(*) begin
    char_ascii    = " ";
    text_fg_idx   = IDX_WHITE;
    text_bg_idx   = IDX_DARK;
    text_scale    = 1'b0;
    char_x_sel    = char_x;
    char_y_sel    = TEXT_Y_CARDS;

    if (in_banner_text) begin
        text_scale = 1'b1;
        char_x_sel = char_x_b;
        char_y_sel = TEXT_Y_BANNER;
        if (char_col_b < 8'd25) begin                     // vùng STATUS (px 0..399)
            char_ascii    = (char_col_b < 8'd16) ? ((REQUIRE_METADATA && (!full_valid || display_health != 4'd2)) ?
                health_char(char_col_b[4:0], display_health) : status_char(char_col_b[4:0], class_out)) : " ";
            text_bg_idx   = class_idx;
            text_fg_idx   = (class_idx == IDX_ABNORMAL) ? IDX_BLACK : IDX_WHITE;
        end else if (char_col_b < 8'd50) begin            // vùng CONF (px 400..799)
            char_ascii    = (conf_rel < 8'd10) ?
                            ((REQUIRE_METADATA && !full_valid && char_col_b >= 8'd31) ? "-" :
                            confidence_char(conf_rel[4:0], confidence)) : " ";
            text_bg_idx   = conf_idx;
            text_fg_idx   = (conf_idx == IDX_ABNORMAL) ? IDX_BLACK : IDX_WHITE;
        end else begin                                    // vùng AI <state> / AE350 banner (px 800..1279)
            if ((ENABLE_CUSTOM_BANNER != 0) && custom_banner_en) begin
                char_ascii = (banner_rel < 8'd16) ?
                             custom_banner[{banner_rel[3:0], 3'b000} +: 8] : " ";
            end else begin
                char_ascii = REQUIRE_METADATA ? availability_char(banner_rel[4:0],
                             ai_ready, ai_error || display_health == 4'd6, display_health == 4'd7) :
                             ((banner_rel < 8'd8) ? ai_char(banner_rel[2:0], ai_state) : " ");
            end
            text_bg_idx   = IDX_DARK;
            text_fg_idx   = ai_state_idx;
        end
    end else if (in_cards_text) begin
        text_scale = 1'b0;
        char_x_sel = char_x;
        char_y_sel = TEXT_Y_CARDS;
        case (char_col[8:5])
            4'd0: begin
                char_ascii  = eeg_lbl_char_w;
                text_fg_idx = eeg_card_fg_w;
                text_bg_idx = IDX_DARK;
            end
            4'd1: begin
                char_ascii  = ecg_lbl_char_w;
                text_fg_idx = ecg_card_fg_w;
                text_bg_idx = IDX_DARK;
            end
            4'd2: begin
                char_ascii  = emg_lbl_char_w;
                text_fg_idx = emg_card_fg_w;
                text_bg_idx = IDX_DARK;
            end
            4'd3: begin
                char_ascii  = spo2_card_char_w;
                text_bg_idx = spo2_card_idx;
                text_fg_idx = (spo2_card_idx == IDX_ABNORMAL) ? IDX_BLACK : IDX_WHITE;
            end
            default: begin
                char_ascii  = temp_card_char_w;
                text_bg_idx = temp_card_idx;
                text_fg_idx = (temp_card_idx == IDX_ABNORMAL) ? IDX_BLACK : IDX_WHITE;
            end
        endcase
    end
end
/* verilator lint_on WIDTHTRUNC */

// ── Lớp tổng hợp nền (tổ hợp, đánh chỉ số theo bảng màu) ─────────────────────
reg [4:0] osd_idx;
always @(*) begin
    if (!de) begin
        osd_idx = IDX_BLACK;
    end else if (hud_frame) begin
        osd_idx = IDX_FRAME;
    end else if (in_banner) begin
        if (hcount < 12'd400)      osd_idx = class_idx;   // banner STATUS
        else if (hcount < 12'd800) osd_idx = conf_idx;    // CONF
        else                       osd_idx = IDX_DARK;    // AI
    end else if (in_cards) begin
        if (hcount < 12'd768)       osd_idx = IDX_DARK;       // nền nhãn lớp EEG/ECG/EMG
        else if (hcount < 12'd1024) osd_idx = spo2_card_idx;  // thẻ SpO2 (3 mức)
        else                        osd_idx = temp_card_idx;  // thẻ Temp (3 mức)
    end else begin
        osd_idx = wave_rgb_to_idx(wave_pixel);   // màu bảng màu của vùng dạng sóng
    end
end

// ── Lớp biểu tượng (icon) ─────────────────────────────────────────────────────
// ĐÃ GỠ BỎ để giảm CLS (Phase 3 trim OSD). Toàn bộ icon_rom, pipeline icon,
// và nhánh icon trong composite đã được xoá.
//
// ── Pipeline điểm ảnh (an toàn định thời; tổng độ trễ = OSD_LATENCY = 5) ───────
//   S1     : đưa vào thanh ghi chọn-ký-tự + vị trí + ảnh chụp nền (osd_bg_s1)
//   u_text : dựng glyph 2 chu kỳ (ROM font BSRAM có thanh ghi) -> text @ +3
//   s2/s3  : căn nền với text_pixel                            -> osd_bg @ +3
//   S4     : mux ưu tiên (text/nền)           -> chỉ số màu
//   S5     : tra CLUT có thanh ghi                             -> r/g/b
reg [7:0]  char_ascii_s1;
reg [11:0] char_x_s1, char_y_s1, hcount_s1, vcount_s1;
reg [4:0]  fg_idx_s1, fg_idx_s2, fg_idx_s3;
reg [4:0]  osd_bg_s1, osd_bg_s2, osd_bg_s3;
reg        scale_s1;

always @(posedge pixel_clk or negedge rst_n) begin
    if (!rst_n) begin
        char_ascii_s1 <= 8'h20;
        char_x_s1 <= 12'd0; char_y_s1 <= TEXT_Y_CARDS;
        hcount_s1 <= 12'd0; vcount_s1 <= 12'd0;
        fg_idx_s1 <= IDX_WHITE; fg_idx_s2 <= IDX_WHITE; fg_idx_s3 <= IDX_WHITE;
        osd_bg_s1 <= IDX_BLACK; osd_bg_s2 <= IDX_BLACK; osd_bg_s3 <= IDX_BLACK;
        scale_s1 <= 1'b0;
    end else begin
        char_ascii_s1 <= char_ascii;
        char_x_s1     <= char_x_sel;
        char_y_s1     <= char_y_sel;
        hcount_s1     <= hcount;
        vcount_s1     <= vcount;
        fg_idx_s1     <= text_fg_idx;
        fg_idx_s2     <= fg_idx_s1;
        fg_idx_s3     <= fg_idx_s2;
        osd_bg_s1     <= osd_idx;
        osd_bg_s2     <= osd_bg_s1;
        osd_bg_s3     <= osd_bg_s2;
        scale_s1      <= text_scale;
    end
end

/* verilator lint_off UNUSEDSIGNAL */
wire [23:0] text_pixel;
/* verilator lint_on UNUSEDSIGNAL */
wire        text_cell_on;

text_renderer u_text (
    .pixel_clk(pixel_clk),
    .rst_n(rst_n),
    .hcount(hcount_s1),
    .vcount(vcount_s1),
    .char_ascii(char_ascii_s1),
    .char_x(char_x_s1),
    .char_y(char_y_s1),
    .scale(scale_s1),
    .fg_color(24'd0),
    .bg_color(24'd0),
    .bg_en(1'b0),
    .pixel_out(text_pixel),
    .pixel_on(text_cell_on)
);

// ── Tổng hợp cuối: text > nền (đều căn ở +3), rồi CLUT ──────────────────────
reg [4:0] composite_idx_s4;

always @(posedge pixel_clk or negedge rst_n) begin
    if (!rst_n) begin
        composite_idx_s4 <= IDX_BLACK;
    end else if (text_cell_on) begin
        composite_idx_s4 <= fg_idx_s3;
    end else begin
        composite_idx_s4 <= osd_bg_s3;
    end
end

always @(posedge pixel_clk or negedge rst_n) begin
    if (!rst_n) begin
        r_out <= 8'd0; g_out <= 8'd0; b_out <= 8'd0;
    end else begin
        {r_out, g_out, b_out} <= clut_rom[composite_idx_s4];
    end
end

endmodule
