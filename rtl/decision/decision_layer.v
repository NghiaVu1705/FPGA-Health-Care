// decision_layer.v ↔ decision_layer.py
// Max severity across five sources per event, then majority of five temporal
// events (tie-high). REQUIRE_METADATA=1 excludes reset padding from warmup;
// default0 preserves the legacy numerical interface for compatibility tops.
//
// Pipeline mỗi chu kỳ clock (khi classes_valid phát xung):
//  1. triggered_sensors = {eeg>0, ecg>0, emg>0, spo2>0, temp>0}
//  2. combined = max(cả 5 lớp)  — leo thang mức độ nghiêm trọng
//  3. Đẩy combined vào thanh ghi dịch 5 phần tử
//  4. Đếm số lần xuất hiện của 0/1/2 trong cửa sổ
//  5. Xuất lớp đa số (phá hòa: mức nghiêm trọng cao hơn thắng)
//  6. confidence = CAO(4-5), TRUNG BÌNH(3), THẤP(1-2)
module decision_layer #(parameter REQUIRE_METADATA = 0) (
    input  sys_clk,
    input  rst_n,

    input  [1:0] eeg_class,
    input  [1:0] ecg_class,
    input  [1:0] emg_class,
    input  [1:0] spo2_class,
    input  [1:0] temp_class,
    input        classes_valid,    // xung 1 chu kỳ mỗi chu kỳ quyết định

    // Target metadata order {EEG,ECG,EMG,SpO2,Temp}; core owns age/provenance.
    // classes_valid is one atomic committed-source event, never a poll.
    input [4:0] source_valid,
    input [4:0] source_stale,
    input [4:0] source_error,
    input epoch_clear,
    output wire decision_valid,
    output reg decision_update,
    output reg [2:0] warmup_count,
    output reg invalid_code_fault,

    output reg [1:0] class_out,          // 0=Bình thường, 1=Bất thường, 2=Nguy kịch
    output reg [4:0] triggered_sensors,  // {EEG[4],ECG[3],EMG[2],SpO₂[1],Temp[0]}
    output reg [1:0] confidence          // 0=THẤP, 1=TRUNG BÌNH, 2=CAO
);

localparam WINDOW = 5;
(* syn_keep = 1 *) wire valid_and_fresh = (&source_valid) && !(|source_stale);
(* syn_keep = 1 *) wire no_src_err      = !(|source_error);
wire metadata_ok = !REQUIRE_METADATA || (valid_and_fresh && no_src_err);
wire invalid_code = (eeg_class == 2'd3) || (ecg_class == 2'd3) ||
                    (emg_class == 2'd3) || (spo2_class == 2'd3) ||
                    (temp_class == 2'd3);
wire eligible = metadata_ok && (!REQUIRE_METADATA || !invalid_code);
// Live qualification drops validity on a stale/fault transition without a new
// decision event. History is preserved until explicit epoch_clear; no polling
// refresh. Sticky invalid code fault clears only at reset/epoch cancellation.
assign decision_valid = (warmup_count == 3'd5) && metadata_ok &&
                        (!REQUIRE_METADATA ||
                         (!epoch_clear && !invalid_code && !invalid_code_fault));

// ── Thanh ghi dịch cho cửa sổ trượt ──────────────────────────────────────────
reg [1:0] win [0:WINDOW-1];

// ── Các hàm trợ giúp tổ hợp ───────────────────────────────────────────────────
function [1:0] safe_class;
    input [1:0] class_in;
    begin
        case (class_in)
            2'd0: safe_class = 2'd0;
            2'd1: safe_class = 2'd1;
            2'd2: safe_class = 2'd2;
            default: safe_class = 2'd2;
        endcase
    end
endfunction

wire [1:0] eeg_class_safe  = safe_class(eeg_class);
wire [1:0] ecg_class_safe  = safe_class(ecg_class);
wire [1:0] emg_class_safe  = safe_class(emg_class);
wire [1:0] spo2_class_safe = safe_class(spo2_class);
wire [1:0] temp_class_safe = safe_class(temp_class);

wire [1:0] max01  = (eeg_class_safe  >= ecg_class_safe)  ? eeg_class_safe  : ecg_class_safe;
wire [1:0] max23  = (emg_class_safe  >= spo2_class_safe) ? emg_class_safe  : spo2_class_safe;
wire [1:0] max012 = (max01      >= max23)       ? max01      : max23;
wire [1:0] combined = (max012   >= temp_class_safe)  ? max012     : temp_class_safe;

// ── Logic tuần tự ─────────────────────────────────────────────────────────────
// LƯU Ý: cnt0/cnt1/cnt2/best_cnt bên dưới là các biến tạm tổ hợp CỐ Ý
// được tính bằng gán blocking trong khối có clock này (đọc lại ngay trong
// cùng một lần đánh giá). Chỉ các đầu ra flip-flop (class_out/confidence/win) dùng
// gán non-blocking. Đừng "sửa" các gán blocking — việc đếm phụ thuộc vào nó.
always @(posedge sys_clk or negedge rst_n) begin : seq
    integer k;
    reg [2:0] cnt0, cnt1, cnt2;
    reg [2:0] best_cnt;

    if (!rst_n) begin
        for (k = 0; k < WINDOW; k = k+1)
            win[k] <= 2'd0;
        class_out         <= 2'd0;
        triggered_sensors <= 5'd0;
        confidence        <= 2'd0;
        warmup_count      <= 3'd0;
        decision_update   <= 1'b0;
        invalid_code_fault <= 1'b0;
    end else if (REQUIRE_METADATA && epoch_clear) begin
        for (k = 0; k < WINDOW; k = k+1) win[k] <= 2'd0;
        class_out <= 2'd0;
        triggered_sensors <= 5'd0;
        confidence <= 2'd0;
        warmup_count <= 3'd0;
        decision_update <= 1'b0;
        invalid_code_fault <= 1'b0;
    end else begin
        decision_update <= 1'b0;
        if (classes_valid && invalid_code) invalid_code_fault <= 1'b1;
        if (classes_valid && eligible) begin
            decision_update <= 1'b1;
            if (warmup_count < 3'd5) warmup_count <= warmup_count + 1'b1;
            // 1. triggered_sensors (kết quả tổ hợp được ghi vào thanh ghi tại đây)
            triggered_sensors <= {(eeg_class_safe  > 2'd0),
                                   (ecg_class_safe  > 2'd0),
                                   (emg_class_safe  > 2'd0),
                                   (spo2_class_safe > 2'd0),
                                   (temp_class_safe > 2'd0)};

            // 2. Dịch cửa sổ: bỏ phần tử cũ nhất, đẩy combined vào
            for (k = WINDOW-1; k >= 1; k = k-1)
                win[k] <= win[k-1];
            win[0] <= combined;

            // 3. Đếm cửa sổ mới = {combined, old_win[0..3]}
            // Phép dịch non-blocking chưa có hiệu lực, nên win[k] = giá trị cũ.
            // Cửa sổ mới sau khi dịch: [combined, win[0], win[1], win[2], win[3]]
            cnt0 = 3'd0; cnt1 = 3'd0; cnt2 = 3'd0;
            for (k = 0; k < WINDOW-1; k = k+1) begin  // đếm win[0..3] cũ
                if (!REQUIRE_METADATA || k < warmup_count) case (win[k])
                    2'd0: cnt0 = cnt0 + 3'd1;
                    2'd1: cnt1 = cnt1 + 3'd1;
                    2'd2: cnt2 = cnt2 + 3'd1;
                    default: cnt2 = cnt2 + 3'd1;
                endcase
            end
            case (combined)  // thêm đầu vào hiện tại (win[0] mới)
                2'd0: cnt0 = cnt0 + 3'd1;
                2'd1: cnt1 = cnt1 + 3'd1;
                2'd2: cnt2 = cnt2 + 3'd1;
                default: cnt2 = cnt2 + 3'd1;
            endcase

            // 4. Đa số (phá hòa: mức nghiêm trọng cao hơn thắng)
            if (cnt2 >= cnt1 && cnt2 >= cnt0) begin
                class_out <= 2'd2; best_cnt = cnt2;
            end else if (cnt1 >= cnt0) begin
                class_out <= 2'd1; best_cnt = cnt1;
            end else begin
                class_out <= 2'd0; best_cnt = cnt0;
            end

            // 5. Độ tin cậy (confidence)
            confidence <= (best_cnt >= 3'd4) ? 2'd2 :
                          (best_cnt == 3'd3) ? 2'd1 : 2'd0;
        end else if (classes_valid && metadata_ok && invalid_code) begin
            // Preserve specified severity-3 -> Critical fallback as a clearly
            // invalid provisional result, without contaminating vote history.
            class_out <= combined;
            confidence <= 2'd0;
            triggered_sensors <= {(eeg_class_safe > 0), (ecg_class_safe > 0),
                                  (emg_class_safe > 0), (spo2_class_safe > 0),
                                  (temp_class_safe > 0)};
        end
    end
end

endmodule
