// waveform_display.v — Hiển thị dạng sóng cuộn, 3 kênh
// Vùng hiển thị: 1280×600 điểm ảnh, chia thành 3 dải ngang:
//   EEG:  hàng   0..199  (200 px)
//   ECG:  hàng 200..399  (200 px)
//   EMG:  hàng 400..599  (200 px)
//
// Mỗi kênh dùng một bộ đệm vòng 2048 mẫu để cuộn dạng sóng.
// Các mẫu được chuẩn hóa về chiều cao WAVE_H điểm ảnh.
module waveform_display #(parameter REQUIRE_METADATA = 0) (
    input  sys_clk,
    input  rst_n,
    input  pixel_clk,
    input  pixel_rst_n,
    input  flush, // sys domain: discard history; never clear BRAM contents
    input [31:0] acquisition_epoch, // sys domain mode/case provenance
    input [31:0] display_epoch, // pixel domain frame-latched mode/case provenance

    // Đầu vào mẫu (một cho mỗi kênh, một cờ valid cho mỗi mẫu)
    input  [7:0] eeg_sample,   // UINT8 [0..255], biên độ ADC đã chuẩn hóa
    input        eeg_valid,
    input  [7:0] ecg_sample,
    input        ecg_valid,
    input  [7:0] emg_sample,
    input        emg_valid,

    // Vị trí VGA
    input  [11:0] hcount,
    input  [11:0] vcount,
    input         de,

    // Điểm ảnh đầu ra
    output reg [23:0] pixel_out,
    (* syn_preserve = 1 *) output reg [31:0] waveform_drop_count // preserve the actual 32-bit register for future GAO
);

// Bố cục màn hình theo dõi y tế: 3 làn x 200 px ở hàng 0..599 (HUD nay chiếm 600..719).
localparam [11:0] WAVE_H  = 12'd200;   // chiều cao mỗi kênh
localparam [11:0] W_EEG_T = 12'd0;
localparam [11:0] W_ECG_T = 12'd200;
localparam [11:0] W_EMG_T = 12'd400;
localparam [11:0] WAVE_BOT = 12'd600;  // hàng đầu tiên ngay dưới vùng dạng sóng

localparam [23:0]
    COLOR_EEG  = 24'h00FF88,
    COLOR_ECG  = 24'hFF4444,
    COLOR_EMG  = 24'h4488FF,
    COLOR_BG   = 24'h111111,
    COLOR_GRID = 24'h222222;

// ── Bộ đệm dạng sóng (bộ đệm vòng sâu 2048, hiển thị đọc 1280 cột) ────────────
(* syn_ramstyle = "block_ram" *) reg [7:0]  eeg_buf [0:2047];
(* syn_ramstyle = "block_ram" *) reg [7:0]  ecg_buf [0:2047];
(* syn_ramstyle = "block_ram" *) reg [7:0]  emg_buf [0:2047];
reg [10:0] eeg_wr_ptr, ecg_wr_ptr, emg_wr_ptr;
wire [10:0] eeg_wr_ptr_next = eeg_wr_ptr + 1'b1;
wire [10:0] ecg_wr_ptr_next = ecg_wr_ptr + 1'b1;
wire [10:0] emg_wr_ptr_next = emg_wr_ptr + 1'b1;

// Metadata-enabled visualization transfers a coherent descriptor, not a Gray
// pointer independently of its initialized range/epoch. Count is 0..2048.
// Flush/reset clears pointers/counts only. A generation ACK must return from
// pixel after receipt of the new empty descriptor BEFORE new writes resume;
// this prevents new-epoch samples overwriting RAM under an old descriptor.
// Samples arriving during this handoff are deliberately omitted from waveform
// history only; the acquisition/AI queue is unaffected. This is not lossless.
reg [11:0] eeg_initialized, ecg_initialized, emg_initialized;
reg [31:0] wave_epoch, capture_generation;
wire clear_history = REQUIRE_METADATA && (flush || acquisition_epoch != wave_epoch);
wire capture_ready;
wire [10:0] eeg_descriptor_ptr,ecg_descriptor_ptr,emg_descriptor_ptr;
wire [11:0] eeg_descriptor_count,ecg_descriptor_count,emg_descriptor_count;
wire descriptor_epoch_match;
wire [10:0] eeg_wr_ptr_pixel, ecg_wr_ptr_pixel, emg_wr_ptr_pixel;
generate if (REQUIRE_METADATA) begin : g_metadata
    wire [132:0] descriptor_src={capture_generation,wave_epoch,
        eeg_initialized,ecg_initialized,emg_initialized,eeg_wr_ptr,ecg_wr_ptr,emg_wr_ptr};
    wire [132:0] descriptor_pix;
    wire descriptor_update_pix;
    reg [132:0] last_descriptor;
    reg descriptor_update;
    reg [7:0] refresh_count;
    wire [31:0] generation_pix,epoch_pix;
    wire [31:0] acknowledged_generation;
    wire generation_ack_pulse;
    // Periodic refresh is essential: pixel-only reset cancels the mailboxes,
    // but source pointers/counts and same-epoch RAM remain legitimate history.
    always @(posedge sys_clk or negedge rst_n) begin
        if (!rst_n) begin last_descriptor<=0;descriptor_update<=0;refresh_count<=0;end
        else begin
            refresh_count<=refresh_count+1'b1;
            descriptor_update<=0;
            if(descriptor_src!=last_descriptor || refresh_count==0 || !capture_ready)begin
                last_descriptor<=descriptor_src;descriptor_update<=1;
            end
        end
    end
    cdc_bus_handshake #(.WIDTH(133)) u_descriptor (
        .src_clk(sys_clk),.src_rst_n(rst_n),.src_data(last_descriptor),.src_update(descriptor_update),
        .dst_clk(pixel_clk),.dst_rst_n(pixel_rst_n),.dst_data(descriptor_pix),.dst_update(descriptor_update_pix));
    assign {generation_pix,epoch_pix,eeg_descriptor_count,ecg_descriptor_count,emg_descriptor_count,
        eeg_descriptor_ptr,ecg_descriptor_ptr,emg_descriptor_ptr}=descriptor_pix;
    cdc_bus_handshake #(.WIDTH(32)) u_generation_ack (
        .src_clk(pixel_clk),.src_rst_n(pixel_rst_n),.src_data(generation_pix),.src_update(descriptor_update_pix),
        .dst_clk(sys_clk),.dst_rst_n(rst_n),.dst_data(acknowledged_generation),.dst_update(generation_ack_pulse));
    assign capture_ready = acknowledged_generation==capture_generation;
    assign descriptor_epoch_match = epoch_pix==display_epoch;
    assign eeg_wr_ptr_pixel=eeg_descriptor_ptr;
    assign ecg_wr_ptr_pixel=ecg_descriptor_ptr;
    assign emg_wr_ptr_pixel=emg_descriptor_ptr;
end else begin : g_legacy
    // Compatibility-only Gray CDC. Metadata mode reads coherent descriptors
    // and must not elaborate preserved, unconsumed Gray synchronizer chains.
    reg [10:0] eeg_wr_ptr_gray, ecg_wr_ptr_gray, emg_wr_ptr_gray;

    function [10:0] bin2gray11;
        input [10:0] bin;
        begin
            bin2gray11 = bin ^ (bin >> 1);
        end
    endfunction

    function [10:0] gray2bin11;
        input [10:0] gray;
        integer i;
        begin
            gray2bin11[10] = gray[10];
            for (i = 9; i >= 0; i = i - 1)
                gray2bin11[i] = gray2bin11[i+1] ^ gray[i];
        end
    endfunction

    (* ASYNC_REG = "TRUE", syn_preserve = 1 *) reg [10:0] eeg_wr_ptr_gray_pix0, eeg_wr_ptr_gray_pix1;
    (* ASYNC_REG = "TRUE", syn_preserve = 1 *) reg [10:0] ecg_wr_ptr_gray_pix0, ecg_wr_ptr_gray_pix1;
    (* ASYNC_REG = "TRUE", syn_preserve = 1 *) reg [10:0] emg_wr_ptr_gray_pix0, emg_wr_ptr_gray_pix1;
    // Keep the original async system reset and next-write-pointer encoding.
    always @(posedge sys_clk or negedge rst_n) begin
        if (!rst_n) begin
            eeg_wr_ptr_gray<=0;ecg_wr_ptr_gray<=0;emg_wr_ptr_gray<=0;
        end else begin
            if (eeg_valid && capture_ready) eeg_wr_ptr_gray<=bin2gray11(eeg_wr_ptr_next);
            if (ecg_valid && capture_ready) ecg_wr_ptr_gray<=bin2gray11(ecg_wr_ptr_next);
            if (emg_valid && capture_ready) emg_wr_ptr_gray<=bin2gray11(emg_wr_ptr_next);
        end
    end
    // Pixel reset remains synchronous. Splitting this from S0 adds no cycle.
    always @(posedge pixel_clk) begin
        if (!pixel_rst_n) begin
            eeg_wr_ptr_gray_pix0<=0;eeg_wr_ptr_gray_pix1<=0;
            ecg_wr_ptr_gray_pix0<=0;ecg_wr_ptr_gray_pix1<=0;
            emg_wr_ptr_gray_pix0<=0;emg_wr_ptr_gray_pix1<=0;
        end else begin
            eeg_wr_ptr_gray_pix0<=eeg_wr_ptr_gray;
            eeg_wr_ptr_gray_pix1<=eeg_wr_ptr_gray_pix0;
            ecg_wr_ptr_gray_pix0<=ecg_wr_ptr_gray;
            ecg_wr_ptr_gray_pix1<=ecg_wr_ptr_gray_pix0;
            emg_wr_ptr_gray_pix0<=emg_wr_ptr_gray;
            emg_wr_ptr_gray_pix1<=emg_wr_ptr_gray_pix0;
        end
    end
    assign eeg_wr_ptr_pixel=gray2bin11(eeg_wr_ptr_gray_pix1);
    assign ecg_wr_ptr_pixel=gray2bin11(ecg_wr_ptr_gray_pix1);
    assign emg_wr_ptr_pixel=gray2bin11(emg_wr_ptr_gray_pix1);
    assign capture_ready=1'b1;
    assign descriptor_epoch_match=1'b1;
    assign eeg_descriptor_ptr=11'd0;
    assign ecg_descriptor_ptr=11'd0;
    assign emg_descriptor_ptr=11'd0;
    assign eeg_descriptor_count=12'd2048;
    assign ecg_descriptor_count=12'd2048;
    assign emg_descriptor_count=12'd2048;
end endgenerate

wire [2:0] omitted_samples={2'd0,eeg_valid}+{2'd0,ecg_valid}+{2'd0,emg_valid};
always @(posedge sys_clk or negedge rst_n) begin
    if(!rst_n)waveform_drop_count<=0;
    else if(REQUIRE_METADATA && (clear_history || !capture_ready) && omitted_samples!=0)begin
        if((32'hffffffff-waveform_drop_count)<{29'd0,omitted_samples})waveform_drop_count<=32'hffffffff;
        else waveform_drop_count<=waveform_drop_count+{29'd0,omitted_samples};
    end
end

// Ghi: tăng con trỏ ghi và lưu mẫu (miền sys_clk)

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        eeg_initialized<=0;ecg_initialized<=0;emg_initialized<=0;
        wave_epoch<=0;capture_generation<=1;
        eeg_wr_ptr      <= 11'd0;
        ecg_wr_ptr      <= 11'd0;
        emg_wr_ptr      <= 11'd0;
    end else if (clear_history) begin
        eeg_initialized<=0;ecg_initialized<=0;emg_initialized<=0;
        eeg_wr_ptr<=0;ecg_wr_ptr<=0;emg_wr_ptr<=0;
        wave_epoch<=acquisition_epoch;
        // Zero is reserved for a cancelled/unreceived mailbox descriptor.
        capture_generation <= (capture_generation==32'hffffffff) ? 32'd1 : capture_generation+1'b1;
    end else begin
        if (eeg_valid && capture_ready) begin
            if(eeg_initialized<2048)eeg_initialized<=eeg_initialized+1'b1;
            eeg_buf[eeg_wr_ptr] <= eeg_sample;
            eeg_wr_ptr <= eeg_wr_ptr_next;
        end
        if (ecg_valid && capture_ready) begin
            if(ecg_initialized<2048)ecg_initialized<=ecg_initialized+1'b1;
            ecg_buf[ecg_wr_ptr] <= ecg_sample;
            ecg_wr_ptr <= ecg_wr_ptr_next;
        end
        if (emg_valid && capture_ready) begin
            if(emg_initialized<2048)emg_initialized<=emg_initialized+1'b1;
            emg_buf[emg_wr_ptr] <= emg_sample;
            emg_wr_ptr <= emg_wr_ptr_next;
        end
    end
end

// ── Sinh điểm ảnh (miền pixel_clk) ───────────────────────────────────────────
// Ánh xạ cột → chỉ số bộ đệm vòng
wire [11:0] eeg_rd_sum = {1'b0, eeg_wr_ptr_pixel} + {1'b0, hcount[10:0]} + 12'd1;
wire [11:0] ecg_rd_sum = {1'b0, ecg_wr_ptr_pixel} + {1'b0, hcount[10:0]} + 12'd1;
wire [11:0] emg_rd_sum = {1'b0, emg_wr_ptr_pixel} + {1'b0, hcount[10:0]} + 12'd1;
wire [10:0] eeg_rd_idx = eeg_rd_sum[10:0];
wire [10:0] ecg_rd_idx = ecg_rd_sum[10:0];
wire [10:0] emg_rd_idx = emg_rd_sum[10:0];

// Modular age from LAST initialized location, 0=newest, 2047=oldest.
// A full count2048 permits every location; count0 permits none. RAM read during
// concurrent overwrite is still a streaming-display implementation boundary:
// there is no frame-frozen waveform or vendor cross-port collision proof here.
wire [10:0] eeg_read_age=eeg_wr_ptr_pixel-11'd1-eeg_rd_idx;
// Modulo-2048 identity: (wr_ptr - 1 - (wr_ptr + hcount + 1)) mod 2048 == (2046 - hcount) mod 2048.
// Eliminates two 11-bit subtractors and removes `u_descriptor/dst_has_data` from the ECG/EMG age cones.
wire [10:0] ecg_read_age=11'd2046-hcount[10:0];
wire [10:0] emg_read_age=11'd2046-hcount[10:0];
wire eeg_read_initialized=descriptor_epoch_match && {1'b0,eeg_read_age}<eeg_descriptor_count;
wire ecg_read_initialized=descriptor_epoch_match && {1'b0,ecg_read_age}<ecg_descriptor_count;
wire emg_read_initialized=descriptor_epoch_match && {1'b0,emg_read_age}<emg_descriptor_count;
reg [2:0] initialized_s0,initialized_s1,initialized_s2;
// Initialization/provenance follows exactly the existing S0/S1/S2 pipeline;
// drawing at S3 and color at S4 retain the five-register pixel latency.
always @(posedge pixel_clk) begin
    if(!pixel_rst_n)begin initialized_s0<=0;initialized_s1<=0;initialized_s2<=0;end
    else begin
        initialized_s0<={eeg_read_initialized,ecg_read_initialized,emg_read_initialized};
        initialized_s1<=initialized_s0;initialized_s2<=initialized_s1;
    end
end

// ── Pipeline điểm ảnh (miền pixel_clk) ───────────────────────────────────────
// Sửa định thời: thiết kế cũ thực hiện đọc-BRAM → tỉ lệ ×220 → dịch dọc →
// so sánh tia → mux màu trong một chu kỳ (đường tệ nhất, slack -4.139 ns).
// Nay đã thành pipeline 5 tầng; các tín hiệu điều khiển VGA (hcount/vcount/de)
// được làm trễ đồng bộ để mỗi tầng so sánh dữ liệu đã căn theo thời gian. Kết quả
// Exact latency: five registers from sampled coordinates to pixel_out.
// OSD must consume coordinates/DE delayed by five matching registers.
// Wide lower-bound comparison avoids unsigned underflow at y=0/1 (clip).
//
//   S0  đọc mẫu BRAM         -> eeg_val / ecg_val / emg_val
//   S1  tỉ lệ (× WAVE_H)      -> eeg_sy1 / ...           (1 phép nhân)
//   S2  dịch dải theo chiều dọc -> eeg_y2  / ...         (1 phép trừ)
//   S3  so sánh tia + lưới + nền -> draw_*3 / grid3 / bg3 (các phép so sánh)
//   S4  mux màu theo ưu tiên  -> pixel_out

// Đầu ra S0
reg [11:0] hcount_r,  vcount_r;
reg        de_r;
reg [7:0]  eeg_val, ecg_val, emg_val;

// Đầu ra S1 (biên độ đã tỉ lệ, 0..WAVE_H-1)
reg [11:0] hcount_r1, vcount_r1;
reg        de_r1;
reg [11:0] eeg_sy1, ecg_sy1, emg_sy1;

// Đầu ra S2 (vị trí điểm ảnh theo chiều dọc trong dải kênh)
reg [11:0] hcount_r2, vcount_r2;
reg        de_r2;
reg [11:0] eeg_y2, ecg_y2, emg_y2;

// Đầu ra S3 (quyết định vẽ / lưới / nền đã được đưa vào thanh ghi)
reg        draw_eeg3, draw_ecg3, draw_emg3;
reg        grid3, bg3;

// ---- S0: đọc mẫu BRAM (legacy Gray CDC is in g_legacy) ----
// Gate each channel's BSRAM read port (`SDPB.CEB`) to its active 200-row vertical
// display band (`de == 1`), cutting waveform BSRAM read clocks by 79.3%.
wire eeg_rd_en = de && (vcount < W_ECG_T);
wire ecg_rd_en = de && (vcount >= W_ECG_T) && (vcount < W_EMG_T);
wire emg_rd_en = de && (vcount >= W_EMG_T) && (vcount < WAVE_BOT);

always @(posedge pixel_clk) begin
    if (eeg_rd_en) eeg_val <= eeg_buf[eeg_rd_idx];
    if (ecg_rd_en) ecg_val <= ecg_buf[ecg_rd_idx];
    if (emg_rd_en) emg_val <= emg_buf[emg_rd_idx];
end

always @(posedge pixel_clk) begin
    if (!pixel_rst_n) begin
        hcount_r <= 12'd0;
        vcount_r <= 12'd0;
        de_r     <= 1'b0;
    end else begin
        hcount_r <= hcount;
        vcount_r <= vcount;
        de_r     <= de;
    end
end

// ---- S1: tỉ lệ [0..255] → [0..WAVE_H-1] (=0..199 với WAVE_H=200) ----
wire [23:0] eeg_scaled_full = {16'd0, eeg_val} * WAVE_H;
wire [23:0] ecg_scaled_full = {16'd0, ecg_val} * WAVE_H;
wire [23:0] emg_scaled_full = {16'd0, emg_val} * WAVE_H;
always @(posedge pixel_clk) begin
    if (!pixel_rst_n) begin
        hcount_r1 <= 12'd0; vcount_r1 <= 12'd0; de_r1 <= 1'b0;
        eeg_sy1   <= 12'd0; ecg_sy1   <= 12'd0; emg_sy1 <= 12'd0;
    end else begin
        hcount_r1 <= hcount_r; vcount_r1 <= vcount_r; de_r1 <= de_r;
        if (de_r && (vcount_r < W_ECG_T))                           eeg_sy1 <= eeg_scaled_full[19:8];
        if (de_r && (vcount_r >= W_ECG_T) && (vcount_r < W_EMG_T))  ecg_sy1 <= ecg_scaled_full[19:8];
        if (de_r && (vcount_r >= W_EMG_T) && (vcount_r < WAVE_BOT)) emg_sy1 <= emg_scaled_full[19:8];
    end
end

// ---- S2: vị trí dọc = đỉnh_dải + WAVE_H - 1 - biên_độ_đã_tỉ_lệ ----
wire [12:0] eeg_y_full = {1'b0, W_EEG_T} + {1'b0, WAVE_H} - 13'd1 - {1'b0, eeg_sy1};
wire [12:0] ecg_y_full = {1'b0, W_ECG_T} + {1'b0, WAVE_H} - 13'd1 - {1'b0, ecg_sy1};
wire [12:0] emg_y_full = {1'b0, W_EMG_T} + {1'b0, WAVE_H} - 13'd1 - {1'b0, emg_sy1};
always @(posedge pixel_clk) begin
    if (!pixel_rst_n) begin
        hcount_r2 <= 12'd0; vcount_r2 <= 12'd0; de_r2 <= 1'b0;
        eeg_y2    <= 12'd0; ecg_y2    <= 12'd0; emg_y2 <= 12'd0;
    end else begin
        hcount_r2 <= hcount_r1; vcount_r2 <= vcount_r1; de_r2 <= de_r1;
        eeg_y2    <= eeg_y_full[11:0];
        ecg_y2    <= ecg_y_full[11:0];
        emg_y2    <= emg_y_full[11:0];
    end
end

// ---- S3: so sánh tia (±2 px), lưới và nền (đều có thanh ghi) ----
/* verilator lint_off UNSIGNED */
wire draw_eeg_c = initialized_s2[2] && (vcount_r2 >= W_EEG_T) && (vcount_r2 < W_ECG_T) &&
// W_EEG_T=12'd0 makes the >= check a constant true; intentional (first zone).
                  ({1'b0, vcount_r2} + 13'd2 >= {1'b0, eeg_y2}) && (vcount_r2 <= eeg_y2 + 12'd2);
wire draw_ecg_c = initialized_s2[1] && (vcount_r2 >= W_ECG_T) && (vcount_r2 < W_EMG_T) &&
                  ({1'b0, vcount_r2} + 13'd2 >= {1'b0, ecg_y2}) && (vcount_r2 <= ecg_y2 + 12'd2);
wire draw_emg_c = initialized_s2[0] && (vcount_r2 >= W_EMG_T) && (vcount_r2 < WAVE_BOT) &&
                  ({1'b0, vcount_r2} + 13'd2 >= {1'b0, emg_y2}) && (vcount_r2 <= emg_y2 + 12'd2);
wire grid_h_c = (vcount_r2 == W_EEG_T) || (vcount_r2 == W_ECG_T) ||
                (vcount_r2 == W_EMG_T) || (vcount_r2 == WAVE_BOT - 12'd1) ||
                (vcount_r2 == W_EEG_T + (WAVE_H >> 1)) ||
                (vcount_r2 == W_ECG_T + (WAVE_H >> 1)) ||
                (vcount_r2 == W_EMG_T + (WAVE_H >> 1));
wire grid_v_c = (hcount_r2[4:0] == 0);   // đường dọc mỗi 32 điểm ảnh
always @(posedge pixel_clk) begin
    if (!pixel_rst_n) begin
        draw_eeg3 <= 1'b0; draw_ecg3 <= 1'b0; draw_emg3 <= 1'b0;
        grid3     <= 1'b0; bg3       <= 1'b0;
    end else begin
        draw_eeg3 <= draw_eeg_c;
        draw_ecg3 <= draw_ecg_c;
        draw_emg3 <= draw_emg_c;
        grid3     <= grid_h_c || grid_v_c;
        bg3       <= (!de_r2) || (vcount_r2 >= WAVE_BOT);
    end
end

// ---- S4: mux màu theo ưu tiên ----
always @(posedge pixel_clk) begin
    if (!pixel_rst_n) begin
        pixel_out <= 24'd0;
    end else begin
        if (bg3)            pixel_out <= COLOR_BG;
        else if (draw_eeg3) pixel_out <= COLOR_EEG;
        else if (draw_ecg3) pixel_out <= COLOR_ECG;
        else if (draw_emg3) pixel_out <= COLOR_EMG;
        else if (grid3)     pixel_out <= COLOR_GRID;
        else                pixel_out <= COLOR_BG;
    end
end

endmodule
