//      // verilator_coverage annotation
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
        module osd_overlay (
            input  pixel_clk,
            input  rst_n,
        
            // Vị trí VGA
            input  [11:0] hcount,
            input  [11:0] vcount,
            input         de,
        
            // Dữ liệu sức khỏe (từ decision_layer + threshold_proc)
            input  [1:0] class_out,           // 0=Bình thường, 1=Bất thường, 2=Nguy kịch
            input  [4:0] triggered_sensors,   // {EEG[4], ECG[3], EMG[2], SpO₂[1], Temp[0]}
            input  [1:0] confidence,          // 0=THẤP, 1=TRUNG BÌNH, 2=CAO
            input        ai_ready,            // 1 = nạp trọng số xong (ổn định) -> "AI READY"
            input        ai_error,            // 1 = lỗi nạp/boot trọng số (ổn định) -> "AI ERROR"
            input  [2:0] eeg_class,           // lớp CNN per-channel 0..5 (đã hybrid ở top)
            input  [2:0] ecg_class,
            input  [2:0] emg_class,
            input  [7:0] spo2_raw,            // UINT8 [0..100]
            input  [7:0] temp_raw,            // UINT8 0.5°C/LSB
        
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
        
        // Trạng thái AI hiển thị trên banner (suy ra từ ai_ready/ai_error, đều ổn định)
        localparam [1:0] AI_BOOT = 2'd0, AI_READY = 2'd1, AI_ERR = 2'd2;
        
 1404042 function [23:0] palette_rgb;
            input [4:0] idx;
 1404042     begin
 1404042         case (idx)
~002326             IDX_NORMAL:    palette_rgb = COLOR_NORMAL;
~006757             IDX_ABNORMAL:  palette_rgb = COLOR_ABNORMAL;
~003684             IDX_CRITICAL:  palette_rgb = COLOR_CRITICAL;
 702021             IDX_WHITE:     palette_rgb = COLOR_WHITE;
~000580             IDX_GRAY:      palette_rgb = COLOR_GRAY;
%000000             IDX_ACTIVE:    palette_rgb = COLOR_ACTIVE;
 702021             IDX_DARK:      palette_rgb = COLOR_DARK;
%000000             IDX_FRAME:     palette_rgb = COLOR_FRAME;
%000000             IDX_TEXT_BG:   palette_rgb = COLOR_TEXT_BG;
%000000             IDX_WAVE_BG:   palette_rgb = COLOR_WAVE_BG;
%000000             IDX_WAVE_GRID: palette_rgb = COLOR_WAVE_GRID;
%000000             IDX_EEG:       palette_rgb = COLOR_EEG;
%000000             IDX_ECG:       palette_rgb = COLOR_ECG;
%000000             IDX_EMG:       palette_rgb = COLOR_EMG;
~001885             default:       palette_rgb = COLOR_BLACK;
                endcase
            end
        endfunction
        
 353315 function [4:0] wave_rgb_to_idx;
            input [23:0] rgb;
 353315     begin
 353315         case (rgb)
~000029             COLOR_EEG:       wave_rgb_to_idx = IDX_EEG;
~000029             COLOR_ECG:       wave_rgb_to_idx = IDX_ECG;
~000029             COLOR_EMG:       wave_rgb_to_idx = IDX_EMG;
 017626             COLOR_WAVE_GRID: wave_rgb_to_idx = IDX_WAVE_GRID;
 335689             COLOR_WAVE_BG:   wave_rgb_to_idx = IDX_WAVE_BG;
~000060             default:         wave_rgb_to_idx = IDX_WAVE_BG;
                endcase
            end
        endfunction
        
        (* syn_ramstyle = "block_ram" *) reg [23:0] clut_rom [0:31];
        integer clut_i;
%000001 initial begin
~000032     for (clut_i = 0; clut_i < 32; clut_i = clut_i + 1)
 000032         clut_rom[clut_i] = COLOR_BLACK;
%000001     clut_rom[IDX_NORMAL]    = COLOR_NORMAL;
%000001     clut_rom[IDX_ABNORMAL]  = COLOR_ABNORMAL;
%000001     clut_rom[IDX_CRITICAL]  = COLOR_CRITICAL;
%000001     clut_rom[IDX_WHITE]     = COLOR_WHITE;
%000001     clut_rom[IDX_GRAY]      = COLOR_GRAY;
%000001     clut_rom[IDX_ACTIVE]    = COLOR_ACTIVE;
%000001     clut_rom[IDX_DARK]      = COLOR_DARK;
%000001     clut_rom[IDX_FRAME]     = COLOR_FRAME;
%000001     clut_rom[IDX_TEXT_BG]   = COLOR_TEXT_BG;
%000001     clut_rom[IDX_WAVE_BG]   = COLOR_WAVE_BG;
%000001     clut_rom[IDX_WAVE_GRID] = COLOR_WAVE_GRID;
%000001     clut_rom[IDX_EEG]       = COLOR_EEG;
%000001     clut_rom[IDX_ECG]       = COLOR_ECG;
%000001     clut_rom[IDX_EMG]       = COLOR_EMG;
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
 701919 wire [4:0] class_idx = (class_out == 2'd2) ? IDX_CRITICAL :
~701919                        (class_out == 2'd1) ? IDX_ABNORMAL : IDX_NORMAL;
 475458 wire [4:0] conf_idx  = (confidence == 2'd2) ? IDX_NORMAL :
 248795                        (confidence == 2'd1) ? IDX_ABNORMAL : IDX_GRAY;
        
        // Trạng thái AI cho banner: ưu tiên lỗi > sẵn sàng > đang boot
~015938 wire [1:0] ai_state     = ai_error ? AI_ERR       : ai_ready ? AI_READY  : AI_BOOT;
~015938 wire [4:0] ai_state_idx = ai_error ? IDX_CRITICAL : ai_ready ? IDX_NORMAL : IDX_GRAY;
        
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
~563882 wire [4:0] spo2_card_idx = (spo2_cls==2'd2) ? IDX_CRITICAL : (spo2_cls==2'd1) ? IDX_ABNORMAL : IDX_DARK;
~563882 wire [4:0] temp_card_idx = (temp_cls==2'd2) ? IDX_CRITICAL : (temp_cls==2'd1) ? IDX_ABNORMAL : IDX_DARK;
        // Màu CHỮ nhãn lớp EEG/ECG/EMG theo mức nghiêm trọng (mirror map lõi, spec §3.2):
        //   EEG crit=class2, ECG crit=class4, EMG crit=class3; class0 = Normal; còn lại = Abnormal.
~014140 wire [4:0] eeg_cls_idx = (eeg_class==3'd0) ? IDX_NORMAL : (eeg_class==3'd2) ? IDX_CRITICAL : IDX_ABNORMAL;
~014140 wire [4:0] ecg_cls_idx = (ecg_class==3'd0) ? IDX_NORMAL : (ecg_class==3'd4) ? IDX_CRITICAL : IDX_ABNORMAL;
~014139 wire [4:0] emg_cls_idx = (emg_class==3'd0) ? IDX_NORMAL : (emg_class==3'd3) ? IDX_CRITICAL : IDX_ABNORMAL;
        
        wire [8:0]  char_col   = hcount[11:3];   // 1x: 1280/8 = 160 cột (thẻ)
        wire [11:0] char_x     = {char_col, 3'b000};
        wire [7:0]  char_col_b = hcount[11:4];   // 2x: 1280/16 = 80 cột (banner)
        wire [11:0] char_x_b   = {char_col_b, 4'b0000};
        
        // Chọn (kênh, lớp, chỉ-số-ô-trong-zone) dùng CHUNG cho 3 vùng nhãn EEG/ECG/EMG để
        // gọi chan_label_char/class_name8 MỘT lần (1 mux 64-bit thay vì 3) — giảm LUT/CLS,
        // hiển thị y hệt từng pixel. Chỉ dùng khi char_col<96 (vùng nhãn lớp per-channel).
 590535 wire [1:0] lbl_ch  = (char_col < 9'd32) ? 2'd0 :
 481625                      (char_col < 9'd64) ? 2'd1 : 2'd2;
 590535 wire [2:0] lbl_cls = (char_col < 9'd32) ? eeg_class :
 481625                      (char_col < 9'd64) ? ecg_class : emg_class;
        /* verilator lint_off WIDTHEXPAND */
        /* verilator lint_off WIDTHTRUNC */
 590535 wire [4:0] lbl_li  = (char_col < 9'd32) ? char_col[4:0] :
 481625                      (char_col < 9'd64) ? (char_col - 9'd32) : (char_col - 9'd64);
        // char_col range [0..95] in labels zone; subtraction fits in 5 bits, truncation safe.
        /* verilator lint_on WIDTHTRUNC */
        /* verilator lint_on WIDTHEXPAND */
        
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
        
        // ── Hàm trợ giúp ASCII ────────────────────────────────────────────────────────
~000551 function [7:0] digit_tens_0_99;
            input [7:0] value;
~000551     begin
~000116         if      (value >= 8'd90) digit_tens_0_99 = "9";
~000058         else if (value >= 8'd80) digit_tens_0_99 = "8";
~000029         else if (value >= 8'd70) digit_tens_0_99 = "7";
~000029         else if (value >= 8'd60) digit_tens_0_99 = "6";
~000029         else if (value >= 8'd50) digit_tens_0_99 = "5";
~000058         else if (value >= 8'd40) digit_tens_0_99 = "4";
~000145         else if (value >= 8'd30) digit_tens_0_99 = "3";
~000029         else if (value >= 8'd20) digit_tens_0_99 = "2";
~000029         else if (value >= 8'd10) digit_tens_0_99 = "1";
~000029         else                     digit_tens_0_99 = "0";
            end
        endfunction
        
~000551 function [7:0] digit_ones_0_99;
            input [7:0] value;
~000551     reg [7:0] rem;
~000551     begin
~000116         if      (value >= 8'd90) rem = value - 8'd90;
~000058         else if (value >= 8'd80) rem = value - 8'd80;
~000029         else if (value >= 8'd70) rem = value - 8'd70;
~000029         else if (value >= 8'd60) rem = value - 8'd60;
~000029         else if (value >= 8'd50) rem = value - 8'd50;
~000058         else if (value >= 8'd40) rem = value - 8'd40;
~000145         else if (value >= 8'd30) rem = value - 8'd30;
~000029         else if (value >= 8'd20) rem = value - 8'd20;
~000029         else if (value >= 8'd10) rem = value - 8'd10;
~000029         else                     rem = value;
                /* verilator lint_off WIDTHEXPAND */
~000551         digit_ones_0_99 = 8'h30 + rem[3:0];  // rem[3:0] (4-bit) zero-extends to 8-bit safely
                /* verilator lint_on WIDTHEXPAND */
            end
        endfunction
        
~001479 function [7:0] status_char;
            input [4:0] idx;
            input [1:0] cls;
~001479     begin
~001479         case (idx)
~000174             5'd0: status_char = "S";
~000087             5'd1: status_char = "T";
~000087             5'd2: status_char = "A";
~000087             5'd3: status_char = "T";
~000087             5'd4: status_char = "U";
~000087             5'd5: status_char = "S";
~000087             5'd6: status_char = ":";
~000087             5'd7: status_char = " ";
~000087             5'd8:  status_char = (cls == 2'd2) ? "C" : (cls == 2'd1) ? "A" : "N";
~000087             5'd9:  status_char = (cls == 2'd2) ? "R" : (cls == 2'd1) ? "B" : "O";
~000087             5'd10: status_char = (cls == 2'd2) ? "I" : (cls == 2'd1) ? "N" : "R";
~000087             5'd11: status_char = (cls == 2'd2) ? "T" : (cls == 2'd1) ? "O" : "M";
~000087             5'd12: status_char = (cls == 2'd2) ? "I" : (cls == 2'd1) ? "R" : "A";
~000087             5'd13: status_char = (cls == 2'd2) ? "C" : (cls == 2'd1) ? "M" : "L";
~000087             5'd14: status_char = (cls == 2'd2) ? "A" : (cls == 2'd1) ? "A" : " ";
~000087             5'd15: status_char = (cls == 2'd2) ? "L" : (cls == 2'd1) ? "L" : " ";
%000000             default: status_char = " ";
                endcase
            end
        endfunction
        
~000957 function [7:0] confidence_char;
            input [4:0] idx;
            input [1:0] conf;
~000957     begin
~000957         case (idx)
~000174             5'd0: confidence_char = "C";
~000087             5'd1: confidence_char = "O";
~000087             5'd2: confidence_char = "N";
~000087             5'd3: confidence_char = "F";
~000087             5'd4: confidence_char = ":";
~000087             5'd5: confidence_char = " ";
~000087             5'd6: confidence_char = (conf == 2'd2) ? "H" : (conf == 2'd1) ? "M" : "L";
~000087             5'd7: confidence_char = (conf == 2'd2) ? "I" : (conf == 2'd1) ? "E" : "O";
~000087             5'd8: confidence_char = (conf == 2'd2) ? "G" : (conf == 2'd1) ? "D" : "W";
~000087             5'd9: confidence_char = (conf == 2'd2) ? "H" : " ";
%000000             default: confidence_char = " ";
                endcase
            end
        endfunction
        
~000783 function [7:0] ai_char;       // "AI READY" / "AI ERROR" / "AI BOOT" — 8 ký tự
            input [2:0] idx;
            input [1:0] st;           // AI_ERR / AI_READY / AI_BOOT
~000783     begin
~000783         case (idx)
~000174             3'd0: ai_char = "A";
~000087             3'd1: ai_char = "I";
~000087             3'd2: ai_char = " ";
~000087             3'd3: ai_char = (st==AI_ERR) ? "E" : (st==AI_READY) ? "R" : "B";
~000087             3'd4: ai_char = (st==AI_ERR) ? "R" : (st==AI_READY) ? "E" : "O";
~000087             3'd5: ai_char = (st==AI_ERR) ? "R" : (st==AI_READY) ? "A" : "O";
~000087             3'd6: ai_char = (st==AI_ERR) ? "O" : (st==AI_READY) ? "D" : "T";
~000087             3'd7: ai_char = (st==AI_ERR) ? "R" : (st==AI_READY) ? "Y" : " ";
%000000             default: ai_char = " ";
                endcase
            end
        endfunction
        
~002059 function [7:0] spo2_value_char;
            input [4:0] idx;
            input [7:0] value;
~002059     reg [7:0] clipped;
~002059     begin
~002059         clipped = (value > 8'd100) ? 8'd100 : value;
~002059         case (idx)
~000116             5'd0: spo2_value_char = "S";
~000377             5'd1: spo2_value_char = "P";
~000116             5'd2: spo2_value_char = "O";
~000116             5'd3: spo2_value_char = "2";
~000116             5'd4: spo2_value_char = ":";
~000116             5'd5: spo2_value_char = " ";
~000435             5'd6: spo2_value_char = (clipped >= 8'd100) ? "1" : digit_tens_0_99(clipped);
~000435             5'd7: spo2_value_char = (clipped >= 8'd100) ? "0" : digit_ones_0_99(clipped);
~000116             5'd8: spo2_value_char = (clipped >= 8'd100) ? "0" : "%";
~000116             5'd9: spo2_value_char = (clipped >= 8'd100) ? "%" : " ";
%000000             default: spo2_value_char = " ";
                endcase
            end
        endfunction
        
~001457 function [7:0] temp_value_char;
            input [5:0] idx;
            input [7:0] raw;
~001457     reg [7:0] temp_c;
~001457     begin
~001457         temp_c = {1'b0, raw[7:1]};
~001457         case (idx)
~000087             6'd0: temp_value_char = "T";
~000384             6'd1: temp_value_char = "E";
~000087             6'd2: temp_value_char = "M";
~000087             6'd3: temp_value_char = "P";
~000087             6'd4: temp_value_char = ":";
~000087             6'd5: temp_value_char = " ";
~000145             6'd6: temp_value_char = digit_tens_0_99(temp_c);
~000145             6'd7: temp_value_char = digit_ones_0_99(temp_c);
~000087             6'd8: temp_value_char = ".";
~000087             6'd9: temp_value_char = raw[0] ? "5" : "0";
~000087             6'd10: temp_value_char = " ";
~000087             6'd11: temp_value_char = "C";
%000000             default: temp_value_char = " ";
                endcase
            end
        endfunction
        
        // ── Nhãn lớp chẩn đoán per-channel (tên viết tắt 8 ký tự) ─────────────────────
        // Tên theo software/datasets/generate_data.py::CLASS_NAMES (viết tắt cho vừa màn hình).
~007431 function [63:0] class_name8;   // 8 ký tự đóng gói, byte cao = ký tự đầu
            input [1:0] ch;            // 0=EEG, 1=ECG, 2=EMG
            input [2:0] cls;
~007431     begin
~007431         case ({ch, cls})
~000406             {2'd0,3'd0}: class_name8 = "NORMAL  ";
~000406             {2'd0,3'd1}: class_name8 = "ABSENCE ";
~000435             {2'd0,3'd2}: class_name8 = "SEIZURE ";
~000406             {2'd0,3'd3}: class_name8 = "ALZHEIM ";
~000406             {2'd0,3'd4}: class_name8 = "DEPRESS ";
~000406             {2'd0,3'd5}: class_name8 = "INSOMNIA";
~000406             {2'd1,3'd0}: class_name8 = "NSR     ";
~000406             {2'd1,3'd1}: class_name8 = "AFIB    ";
~000406             {2'd1,3'd2}: class_name8 = "VPC     ";
~000406             {2'd1,3'd3}: class_name8 = "LBBB    ";
~000435             {2'd1,3'd4}: class_name8 = "ISCHEMIA";
~000406             {2'd1,3'd5}: class_name8 = "AFLUTTER";
~000441             {2'd2,3'd0}: class_name8 = "NORMAL  ";
~000406             {2'd2,3'd1}: class_name8 = "MYASTHEN";
~000406             {2'd2,3'd2}: class_name8 = "DYSTROPH";
~000436             {2'd2,3'd3}: class_name8 = "ALS     ";
~000406             {2'd2,3'd4}: class_name8 = "POLYMYOS";
~000406             {2'd2,3'd5}: class_name8 = "NEUROPAT";
%000000             default:     class_name8 = "??????? ";
                endcase
            end
        endfunction
        
~007431 function [7:0] chan_label_char;   // "Exx: <ABBR>" cho 1 ô trong zone 32 ô
            input [4:0] li;               // chỉ số ô trong zone
            input [1:0] ch;
            input [2:0] cls;
~007431     reg [63:0] nm;
~007431     begin
~007431         nm = class_name8(ch, cls);
~007431         case (li)
~001167             5'd0:  chan_label_char = "E";
~000522             5'd1:  chan_label_char = (ch==2'd0) ? "E" : (ch==2'd1) ? "C" : "M";
~000522             5'd2:  chan_label_char = "G";
~000522             5'd3:  chan_label_char = ":";
~000522             5'd4:  chan_label_char = " ";
~000522             5'd5:  chan_label_char = nm[63:56];
~000522             5'd6:  chan_label_char = nm[55:48];
~000522             5'd7:  chan_label_char = nm[47:40];
~000522             5'd8:  chan_label_char = nm[39:32];
~000522             5'd9:  chan_label_char = nm[31:24];
~000522             5'd10: chan_label_char = nm[23:16];
~000522             5'd11: chan_label_char = nm[15:8];
~000522             5'd12: chan_label_char = nm[7:0];
%000000             default: chan_label_char = " ";
                endcase
            end
        endfunction
        
~000957 function [7:0] sev_tag_char;   // " NORM"/" ABN "/" CRIT" — nhãn lớp cho SpO2/Temp
            input [2:0] li;
            input [1:0] sev;           // 0=Normal,1=Abnormal,2=Critical
~000957     begin
~000957         case (li)
~000174             3'd0: sev_tag_char = " ";
~000174             3'd1: sev_tag_char = (sev==2'd2) ? "C" : (sev==2'd1) ? "A" : "N";
~000174             3'd2: sev_tag_char = (sev==2'd2) ? "R" : (sev==2'd1) ? "B" : "O";
~000174             3'd3: sev_tag_char = (sev==2'd2) ? "I" : (sev==2'd1) ? "N" : "R";
~000174             3'd4: sev_tag_char = (sev==2'd2) ? "T" : (sev==2'd1) ? " " : "M";
~000087             default: sev_tag_char = " ";
                endcase
            end
        endfunction
        
        // ── Chọn ký tự văn bản + màu (một tầng tổ hợp, đưa vào thanh ghi ở tầng kế)
        reg [7:0]  char_ascii;
        reg [4:0]  text_fg_idx;
        reg [4:0]  text_bg_idx;
        reg        text_scale;
        reg [11:0] char_x_sel;
        reg [11:0] char_y_sel;
        
        wire [23:0] text_fg_color = palette_rgb(text_fg_idx);
        wire [23:0] text_bg_color = palette_rgb(text_bg_idx);
        
        /* verilator lint_off WIDTHTRUNC */
        // Function argument width truncation: char_col/char_col_b are bounded
        // by enclosing if-conditions; the subtractions produce values that
        // always fit within the function parameter widths.
 702021 always @(*) begin
 702021     char_ascii    = " ";
 702021     text_fg_idx   = IDX_WHITE;
 702021     text_bg_idx   = IDX_DARK;
 702021     text_scale    = 1'b0;
 702021     char_x_sel    = char_x;
 702021     char_y_sel    = TEXT_Y_CARDS;
        
~003219     if (in_banner_text) begin
~003219         text_scale = 1'b1;
~003219         char_x_sel = char_x_b;
~003219         char_y_sel = TEXT_Y_BANNER;
~001479         if (char_col_b < 8'd25) begin                     // vùng STATUS (px 0..399)
~001479             char_ascii    = (char_col_b < 8'd16) ? status_char(char_col_b[4:0], class_out) : " ";
~001479             text_bg_idx   = class_idx;
~001479             text_fg_idx   = (class_out == 2'd1) ? IDX_BLACK : IDX_WHITE;
~000957         end else if (char_col_b < 8'd50) begin            // vùng CONF (px 400..799)
~000957             char_ascii    = ((char_col_b - 8'd25) < 8'd10) ?
~000957                             confidence_char(char_col_b - 8'd25, confidence) : " ";
~000957             text_bg_idx   = conf_idx;
~000957             text_fg_idx   = (confidence == 2'd1) ? IDX_BLACK : IDX_WHITE;
~000783         end else begin                                    // vùng AI <state> (px 800..1279)
~000783             char_ascii    = ((char_col_b - 8'd50) < 8'd8) ? ai_char(char_col_b - 8'd50, ai_state) : " ";
~000783             text_bg_idx   = IDX_DARK;
~000783             text_fg_idx   = ai_state_idx;
                end
~702021     end else if (in_cards_text) begin
~011962         text_scale = 1'b0;
~011962         char_x_sel = char_x;
~011962         char_y_sel = TEXT_Y_CARDS;
~007431         if (char_col < 9'd96) begin                        // nhãn lớp EEG/ECG/EMG (px 0..767)
                    // MỘT lần gọi cho cả 3 vùng (1 mux class_name8 thay vì 3); màu chữ vẫn
                    // theo từng kênh. Kết quả hiển thị y hệt bản 3-nhánh trước đó.
~007431             char_ascii    = chan_label_char(lbl_li, lbl_ch, lbl_cls);
~007431             text_fg_idx   = (char_col < 9'd32) ? eeg_cls_idx :
~002501                             (char_col < 9'd64) ? ecg_cls_idx : emg_cls_idx;
~007431             text_bg_idx   = IDX_DARK;
~002610         end else if (char_col < 9'd128) begin              // thẻ SpO2: giá trị + nhãn lớp
~002059             if ((char_col - 9'd96) < 9'd10)
~002059                 char_ascii = spo2_value_char(char_col - 9'd96, spo2_raw);
~000522             else if ((char_col - 9'd96) < 9'd16)
~000522                 char_ascii = sev_tag_char(char_col - 9'd107, spo2_cls);
                    else
~000029                 char_ascii = " ";
~002610             text_bg_idx   = spo2_card_idx;
~002610             text_fg_idx   = (spo2_card_idx == IDX_ABNORMAL) ? IDX_BLACK : IDX_WHITE;
~001921         end else begin                                    // thẻ TEMP: giá trị + nhãn lớp
~001457             if ((char_col - 9'd128) < 9'd12)
~001457                 char_ascii = temp_value_char(char_col - 9'd128, temp_raw);
~000435             else if ((char_col - 9'd128) < 9'd18)
~000435                 char_ascii = sev_tag_char(char_col - 9'd141, temp_cls);
                    else
~000029                 char_ascii = " ";
~001921             text_bg_idx   = temp_card_idx;
~001921             text_fg_idx   = (temp_card_idx == IDX_ABNORMAL) ? IDX_BLACK : IDX_WHITE;
                end
            end
        end
        /* verilator lint_on WIDTHTRUNC */
        
        // ── Lớp tổng hợp nền (tổ hợp, đánh chỉ số theo bảng màu) ─────────────────────
        reg [4:0] osd_idx;
 702021 always @(*) begin
 348706     if (!de) begin
 348706         osd_idx = IDX_BLACK;
~000406     end else if (hud_frame) begin
~000406         osd_idx = IDX_FRAME;
~003291     end else if (in_banner) begin
~001566         if (hcount < 12'd400)      osd_idx = class_idx;   // banner STATUS
~000964         else if (hcount < 12'd800) osd_idx = conf_idx;    // CONF
~000761         else                       osd_idx = IDX_DARK;    // AI
~353315     end else if (in_cards) begin
~007431         if (hcount < 12'd768)       osd_idx = IDX_DARK;       // nền nhãn lớp EEG/ECG/EMG
~002755         else if (hcount < 12'd1024) osd_idx = spo2_card_idx;  // thẻ SpO2 (3 mức)
~002015         else                        osd_idx = temp_card_idx;  // thẻ Temp (3 mức)
 353315     end else begin
 353315         osd_idx = wave_rgb_to_idx(wave_pixel);   // màu bảng màu của vùng dạng sóng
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
        reg [23:0] fg_s1, bg_s1;
        reg [4:0]  fg_idx_s1, fg_idx_s2, fg_idx_s3;
        reg [4:0]  osd_bg_s1, osd_bg_s2, osd_bg_s3;
        reg        scale_s1;
        
 138136 always @(posedge pixel_clk or negedge rst_n) begin
~138128     if (!rst_n) begin
~000034         char_ascii_s1 <= 8'h20;
~000034         char_x_s1 <= 12'd0; char_y_s1 <= TEXT_Y_CARDS;
~000034         hcount_s1 <= 12'd0; vcount_s1 <= 12'd0;
~000034         fg_s1 <= 24'd0; bg_s1 <= 24'd0;
~000034         fg_idx_s1 <= IDX_WHITE; fg_idx_s2 <= IDX_WHITE; fg_idx_s3 <= IDX_WHITE;
~000034         osd_bg_s1 <= IDX_BLACK; osd_bg_s2 <= IDX_BLACK; osd_bg_s3 <= IDX_BLACK;
~000034         scale_s1 <= 1'b0;
 138128     end else begin
 138128         char_ascii_s1 <= char_ascii;
 138128         char_x_s1     <= char_x_sel;
 138128         char_y_s1     <= char_y_sel;
 138128         hcount_s1     <= hcount;
 138128         vcount_s1     <= vcount;
 138128         fg_s1         <= text_fg_color;
 138128         bg_s1         <= text_bg_color;
 138128         fg_idx_s1     <= text_fg_idx;
 138128         fg_idx_s2     <= fg_idx_s1;
 138128         fg_idx_s3     <= fg_idx_s2;
 138128         osd_bg_s1     <= osd_idx;
 138128         osd_bg_s2     <= osd_bg_s1;
 138128         osd_bg_s3     <= osd_bg_s2;
 138128         scale_s1      <= text_scale;
            end
        end
        
        wire [23:0] text_pixel;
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
            .fg_color(fg_s1),
            .bg_color(bg_s1),
            .bg_en(1'b1),
            .pixel_out(text_pixel),
            .pixel_on(text_cell_on)
        );
        
        // ── Tổng hợp cuối: text > nền (đều căn ở +3), rồi CLUT ──────────────────────
        reg [4:0] composite_idx_s4;
        
 138136 always @(posedge pixel_clk or negedge rst_n) begin
~000034     if (!rst_n) begin
~000034         composite_idx_s4 <= IDX_BLACK;
~138128     end else if (text_cell_on) begin
%000000         composite_idx_s4 <= fg_idx_s3;
 138128     end else begin
 138128         composite_idx_s4 <= osd_bg_s3;
            end
        end
        
 138136 always @(posedge pixel_clk or negedge rst_n) begin
~138128     if (!rst_n) begin
~000034         r_out <= 8'd0; g_out <= 8'd0; b_out <= 8'd0;
 138128     end else begin
 138128         {r_out, g_out, b_out} <= clut_rom[composite_idx_s4];
            end
        end
        
        endmodule
        
