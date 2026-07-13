//      // verilator_coverage annotation
        // biomed_shared_ai_system.v - lõi AI y sinh STFT/CNN ghép kênh theo thời gian.
        //
        // Đây là hướng vừa-khít-FPGA sau khi nhân bản đầy đủ 3 làn vượt quá
        // thiết bị GW5AST-138B. Một STFT và một bộ máy CNN duy nhất được dùng chung cho
        // EEG, ECG và EMG. Trọng số CNN theo từng kênh được prefetch từ DDR3 vào một
        // cache cục bộ 512 byte trước khi xử lý mỗi kênh.
        module biomed_shared_ai_system #(
            parameter integer NUM_CLASSES       = 6,
            parameter integer CLASS_BITS        = (NUM_CLASSES <= 2) ? 1 : $clog2(NUM_CLASSES),
            parameter [28:0] EEG_WEIGHT_BASE   = 29'd0,
            parameter [28:0] ECG_WEIGHT_BASE   = 29'd4096,
            parameter [28:0] EMG_WEIGHT_BASE   = 29'd8192,
            parameter [7:0]  EEG_NORMAL_CLASS  = 8'd0,
            parameter [7:0]  EEG_CRITICAL_CLASS = 8'd2,
            parameter [7:0]  ECG_NORMAL_CLASS  = 8'd0,
            parameter [7:0]  ECG_CRITICAL_CLASS = 8'd4,
            parameter [7:0]  EMG_NORMAL_CLASS  = 8'd0,
            parameter [7:0]  EMG_CRITICAL_CLASS = 8'd3,
            parameter [4:0]  PIPELINE_FLUSH_CYCLES = 5'd15,   // thời gian giữ ST_RESET, trước đây là hằng số 15
            parameter [9:0]  CNN_CACHE_LOAD_CYCLES = 10'd512, // số chu kỳ để cnn_top nạp trọng số cache
            parameter [23:0] CNN_INFER_TIMEOUT     = 24'd1_000_000  // số chu kỳ watchdog của ST_WAIT (~20ms@50MHz)
        )(
            input                  sys_clk,
            /* verilator lint_off SYNCASYNCNET */
            input                  rst_n,  // async-assert/sync-release: fans out to both async-reset and sync-reset blocks by design
            /* verilator lint_on SYNCASYNCNET */

            input      signed [15:0] eeg_sample,
            input                    eeg_valid,
            input                    eeg_frame_ready,
            output                   eeg_ready,

            input      signed [15:0] ecg_sample,
            input                    ecg_valid,
            input                    ecg_frame_ready,
            output                   ecg_ready,

            input      signed [15:0] emg_sample,
            input                    emg_valid,
            input                    emg_frame_ready,
            output                   emg_ready,

            input      [7:0]       spo2_raw,
            input      [7:0]       temp_raw,
            input                  vitals_updated,
            input                  ddr_calib_ok,    // 1 = DDR3 calib xong (prefetch trọng số thật);
                                                    // 0 = bỏ prefetch, chạy fallback (rút FIFO, vitals-only)

            output     [5:0]       hamming_rom_addr,
            input      [7:0]       hamming_rom_data,
            output     [4:0]       twiddle_rom_addr,
            input      [31:0]      twiddle_rom_data,

            input                  ddr_cmd_ready,
            output     [2:0]       ddr_cmd,
            output                 ddr_cmd_en,
            output     [28:0]      ddr_addr,
            input      [255:0]     ddr_rd_data,
            input                  ddr_rd_data_valid,
            input                  ddr_rd_data_end,

            output     [1:0]       active_channel,
            output                 ai_busy,
            output                 weights_ready,
            output                 weight_prefetch_error,
            output reg             cnn_timeout_error,   // watchdog của ST_WAIT đã kích hoạt

            output     [1:0]       final_class,
            output     [4:0]       triggered_sensors,
            output     [1:0]       confidence,
            // Lớp chẩn đoán THẬT theo từng kênh (6 lớp, sau xử lý CNN) cho hiển thị per-model.
            output [CLASS_BITS-1:0] eeg_class_out,
            output [CLASS_BITS-1:0] ecg_class_out,
            output [CLASS_BITS-1:0] emg_class_out,
            // Xung được bật một chu kỳ SAU khi decision_layer đã cập nhật đầu ra của nó.
            // Dùng nó làm `src_update` cho cdc_bus_handshake khi cầu nối gói
            // quyết định sang miền pixel_clk.
            output                 decision_update
        );

        localparam [1:0]
            CH_EEG = 2'd0,
            CH_ECG = 2'd1,
            CH_EMG = 2'd2;

        localparam [2:0]
            ST_PREFETCH = 3'd0,
            ST_RESET    = 3'd1,
            ST_CNN_LOAD = 3'd2,
            ST_COLLECT  = 3'd3,
            ST_WAIT     = 3'd4,
            ST_NEXT     = 3'd5;

        reg [2:0]  state;
        reg [1:0]  channel;
        reg [11:0] sample_count;
        reg [4:0]  reset_count;
        reg [9:0]  cnn_load_count;
        reg [23:0] wait_count;          // ST_WAIT watchdog
        reg        prefetch_started;
        reg        prefetch_start;

        wire prefetch_busy;
        wire prefetch_done;
        wire cache_wr_en;
        wire [8:0] cache_wr_addr;
        wire [7:0] cache_wr_data;
        wire [8:0] cache_rd_addr;
        wire [7:0] cache_rd_data;

        assign active_channel = channel;
        assign ai_busy = (state != ST_COLLECT);
        assign weights_ready = (state != ST_PREFETCH) && !prefetch_busy && !weight_prefetch_error;

 794180 function [28:0] weight_base_for_channel;
            input [1:0] ch;
 794180     begin
 794180         case (ch)
 315641             CH_EEG: weight_base_for_channel = EEG_WEIGHT_BASE;
 257282             CH_ECG: weight_base_for_channel = ECG_WEIGHT_BASE;
~257282             default: weight_base_for_channel = EMG_WEIGHT_BASE;
                endcase
            end
        endfunction

        ddr3_weight_prefetcher u_weight_prefetch (
            .sys_clk           (sys_clk),
            .rst_n             (rst_n),
            .start             (prefetch_start),
            .base_addr         (weight_base_for_channel(channel)),
            .busy              (prefetch_busy),
            .done              (prefetch_done),
            .error             (weight_prefetch_error),
            .ddr_cmd_ready     (ddr_cmd_ready),
            .ddr_cmd           (ddr_cmd),
            .ddr_cmd_en        (ddr_cmd_en),
            .ddr_addr          (ddr_addr),
            .ddr_rd_data       (ddr_rd_data),
            .ddr_rd_data_valid (ddr_rd_data_valid),
            .ddr_rd_data_end   (ddr_rd_data_end),
            .cache_wr_en       (cache_wr_en),
            .cache_wr_addr     (cache_wr_addr),
            .cache_wr_data     (cache_wr_data)
        );

        weight_cache_512x8 u_weight_cache (
            .clk    (sys_clk),
            .rst_n  (rst_n),
            .wr_en  (cache_wr_en),
            .wr_addr(cache_wr_addr),
            .wr_data(cache_wr_data),
            .rd_addr(cache_rd_addr),
            .rd_data(cache_rd_data)
        );

        wire channel_is_eeg = (channel == CH_EEG);
        wire channel_is_ecg = (channel == CH_ECG);
        wire channel_is_emg = (channel == CH_EMG);
        wire collecting = (state == ST_COLLECT) && (sample_count != 12'd2048);

        assign eeg_ready = collecting && channel_is_eeg;
        assign ecg_ready = collecting && channel_is_ecg;
        assign emg_ready = collecting && channel_is_emg;

        wire selected_valid = (channel_is_eeg && eeg_valid) ||
                              (channel_is_ecg && ecg_valid) ||
                              (channel_is_emg && emg_valid);

        // Một channel chỉ chiếm shared STFT khi đã có trọn một frame 2048 mẫu. Nếu
        // scheduler chờ từng mẫu của EEG trong 8 giây, FIFO ECG/EMG sẽ đầy và mất dữ
        // liệu. Top-level dùng cờ Full của từng FIFO 2048-sample làm frame_ready; core
        // quay vòng nhanh qua các channel chưa sẵn sàng và drain channel đầy ở 50 MHz.
        wire selected_frame_ready = (channel_is_eeg && eeg_frame_ready) ||
                                    (channel_is_ecg && ecg_frame_ready) ||
                                    (channel_is_emg && emg_frame_ready);

        wire signed [15:0] selected_sample =
 514564     channel_is_eeg ? eeg_sample :
~257282     channel_is_ecg ? ecg_sample :
~257282                      emg_sample;

        wire sample_fire = collecting && selected_valid;

        // Xóa pipeline đồng bộ cho các lõi STFT/CNN.
        // LƯU Ý: Đây là phép xóa chức năng có chủ đích (không phải reset bất đồng bộ thật).
        // Nó được điều khiển bởi trạng thái FSM đã ghi vào thanh ghi, nên không có nhiễu. Sau khi
        // prefetch DDR và một lần flush reset ngắn, ST_CNN_LOAD nhả cnn_top trong khi mẫu vẫn
        // đang bị giữ lại, cho nó thời gian sao chép cache vừa prefetch vào các thanh ghi trọng số
        // cục bộ trước khi STFT bắt đầu truyền các byte spectrogram.
        // LƯU Ý timing/routing (2026-06-22): đã thử register hoá phần điều kiện `state`
        // này (reg pipe_run) để rút net fanout lớn khỏi giải mã state đa-bit. KẾT QUẢ P&R:
        // 885 unrouted nets — thiết kế sát ngưỡng (PRIMARY/LW 8/8), nguồn net fanout-lớn
        // đã-register tranh tài nguyên global đã đầy -> KHÔNG route được. Đã hoàn nguyên về
        // dạng tổ hợp (route được, baseline -3.203). Đóng 50MHz phải dùng đòn bẩy congestion
        // (trim OSD / regfile->BSRAM), KHÔNG vá control-logic (làm lật routable<->unrouted).
        /* verilator lint_off SYNCASYNCNET */
        wire pipe_rst_n = rst_n && (state != ST_PREFETCH) && (state != ST_RESET);  // async-assert/sync-release: derived functional reset fans to both async (stft_top) and sync (fft_radix2_64) blocks
        /* verilator lint_on SYNCASYNCNET */

        wire [7:0] spec_shared;
        wire       spec_shared_valid;
        reg        spec_shared_valid_d;
        wire       spec_shared_start = spec_shared_valid & ~spec_shared_valid_d;

        stft_top u_shared_stft (
            .sys_clk         (sys_clk),
            .rst_n           (pipe_rst_n),
            .sample_in       (selected_sample),
            .sample_valid    (sample_fire),
            .spec_out        (spec_shared),
            .spec_valid      (spec_shared_valid),
            .spec_ready      (1'b1),
            .hamming_rom_addr(hamming_rom_addr),
            .hamming_rom_data(hamming_rom_data),
            .twiddle_rom_addr(twiddle_rom_addr),
            .twiddle_rom_data(twiddle_rom_data)
        );

        // CNN chẩn đoán bệnh. CLASS_BITS thành 3 với NUM_CLASSES=6 chính thức,
        // nên cnn_class / các thanh ghi lớp theo từng kênh bên dưới rộng 3 bit. Các
        // lớp chẩn đoán được gộp lại về 3 mức nghiêm trọng bởi các hàm
        // *_severity_map trước khi tới decision_layer (vốn không đổi).
        wire [CLASS_BITS-1:0] cnn_class;
        wire       cnn_class_valid;

        cnn_top #(.NUM_CLASSES(NUM_CLASSES), .CLASS_BITS(CLASS_BITS)) u_shared_cnn (
            .sys_clk    (sys_clk),
            .rst_n      (pipe_rst_n),
            .spec_in    (spec_shared),
            .spec_valid (spec_shared_valid),
            .spec_start (spec_shared_start),
            .class_out  (cnn_class),
            .class_valid(cnn_class_valid),
            .bsram_addr (cache_rd_addr),
            .bsram_data (cache_rd_data)
        );

        (* syn_keep = 1 *) wire [1:0] spo2_class;
        (* syn_keep = 1 *) wire [1:0] temp_class;

        threshold_proc u_threshold (
            .spo2_raw  (spo2_raw),
            .temp_raw  (temp_raw),
            .spo2_class(spo2_class),
            .temp_class(temp_class)
        );

        reg [CLASS_BITS-1:0] eeg_class_r;
        reg [CLASS_BITS-1:0] ecg_class_r;
        reg [CLASS_BITS-1:0] emg_class_r;

        // Xuất lớp chẩn đoán THẬT theo từng kênh (giá trị đã chốt sau mỗi lần CNN xong kênh).
        assign eeg_class_out = eeg_class_r;
        assign ecg_class_out = ecg_class_r;
        assign emg_class_out = emg_class_r;

~794178 wire [CLASS_BITS-1:0] eeg_class_dec = (cnn_class_valid && channel_is_eeg) ? cnn_class : eeg_class_r;
~794178 wire [CLASS_BITS-1:0] ecg_class_dec = (cnn_class_valid && channel_is_ecg) ? cnn_class : ecg_class_r;
~794178 wire [CLASS_BITS-1:0] emg_class_dec = (cnn_class_valid && channel_is_emg) ? cnn_class : emg_class_r;

        // ── Bộ ánh xạ mức nghiêm trọng: 6 lớp chẩn đoán -> 3 mức nghiêm trọng chuẩn hóa ─
        // Các mức: 0=Bình thường, 1=Bất thường, 2=Nguy kịch. decision_layer giữ nguyên
        // các đầu vào 2 bit và logic biểu quyết đa số / leo thang hoàn toàn không đổi; chỉ
        // các mã lớp theo từng kênh được ánh xạ lại tại đây. Bảng theo đặc tả dự án §3.2.
        //   EEG: 0->Bình thường; 2 (Co cứng-co giật)->Nguy kịch; {1,3,4,5}->Bất thường
        //   ECG: 0->Bình thường; 4 (Thiếu máu cơ tim)->Nguy kịch; {1,2,3,5}->Bất thường
        //   EMG: 0->Bình thường; 3 (ALS)->Nguy kịch; {1,2,4,5}->Bất thường
        localparam [1:0] SEVERITY_NORMAL   = 2'd0;
        localparam [1:0] SEVERITY_ABNORMAL = 2'd1;
        localparam [1:0] SEVERITY_CRITICAL = 2'd2;

 794183 function [1:0] eeg_severity_map;
            input [CLASS_BITS-1:0] c;
 794183     begin
 318995         if (c == EEG_NORMAL_CLASS[CLASS_BITS-1:0])
 318995             eeg_severity_map = SEVERITY_NORMAL;    // Nghỉ ngơi thức tỉnh bình thường
~514673         else if (c == EEG_CRITICAL_CLASS[CLASS_BITS-1:0])
~514673             eeg_severity_map = SEVERITY_CRITICAL;  // Động kinh co cứng-co giật
                else
~000029             eeg_severity_map = SEVERITY_ABNORMAL;  // Vắng ý thức / Alzheimer / Trầm cảm / Mất ngủ
            end
        endfunction

 794183 function [1:0] ecg_severity_map;
            input [CLASS_BITS-1:0] c;
 794183     begin
 536793         if (c == ECG_NORMAL_CLASS[CLASS_BITS-1:0])
 536793             ecg_severity_map = SEVERITY_NORMAL;    // Nhịp xoang bình thường
~257390         else if (c == ECG_CRITICAL_CLASS[CLASS_BITS-1:0])
~257390             ecg_severity_map = SEVERITY_CRITICAL;  // Thiếu máu cơ tim
                else
%000007             ecg_severity_map = SEVERITY_ABNORMAL;  // Rung nhĩ / Ngoại tâm thu thất / Block nhánh trái / Cuồng nhĩ
            end
        endfunction

 794183 function [1:0] emg_severity_map;
            input [CLASS_BITS-1:0] c;
 794183     begin
 794076         if (c == EMG_NORMAL_CLASS[CLASS_BITS-1:0])
 794076             emg_severity_map = SEVERITY_NORMAL;    // Bình thường
~000107         else if (c == EMG_CRITICAL_CLASS[CLASS_BITS-1:0])
~000107             emg_severity_map = SEVERITY_CRITICAL;  // ALS (Xơ cứng teo cơ một bên)
                else
%000007             emg_severity_map = SEVERITY_ABNORMAL;  // Nhược cơ / Loạn dưỡng cơ / Viêm đa cơ / Bệnh thần kinh
            end
        endfunction

        // Khi DDR chưa calib (fallback trên bo), trọng số CNN là rác -> CHE severity CNN = 0
        // để decision_layer chỉ dựa trên vitals. STATUS vẫn đúng theo từng case replay vì các
        // case được thiết kế sao cho vitals đã phản ánh đúng mức (case1 thường / case2 SpO2 bất
        // thường / case3 SpO2+Temp nguy kịch). Nhãn per-channel hiển thị dùng bảng kỳ vọng (hybrid ở top).
~794183 wire [1:0] eeg_severity = ddr_calib_ok ? eeg_severity_map(eeg_class_dec) : 2'd0;
~794183 wire [1:0] ecg_severity = ddr_calib_ok ? ecg_severity_map(ecg_class_dec) : 2'd0;
~794183 wire [1:0] emg_severity = ddr_calib_ok ? emg_severity_map(emg_class_dec) : 2'd0;

        // `classes_valid_w` điều khiển decision_layer; `decision_update` theo sau nó
        // 1 chu kỳ sys_clk để nó phát xung khi final_class/triggered_sensors/confidence
        // đã giữ giá trị sau cập nhật. Các cầu nối CDC bên ngoài dùng xung này.
        wire classes_valid_w = cnn_class_valid | vitals_updated;
        reg  classes_valid_d;
 156568 always @(posedge sys_clk or negedge rst_n) begin
 152842     if (!rst_n) classes_valid_d <= 1'b0;
 152842     else        classes_valid_d <= classes_valid_w;
        end
        assign decision_update = classes_valid_d;

        decision_layer u_decision (
            .sys_clk          (sys_clk),
            .rst_n            (rst_n),
            .eeg_class        (eeg_severity),
            .ecg_class        (ecg_severity),
            .emg_class        (emg_severity),
            .spo2_class       (spo2_class),
            .temp_class       (temp_class),
            .classes_valid    (classes_valid_w),
            .class_out        (final_class),
            .triggered_sensors(triggered_sensors),
            .confidence       (confidence)
        );

 156568 always @(posedge sys_clk or negedge rst_n) begin
 152842     if (!rst_n) begin
 003726         state               <= ST_PREFETCH;
 003726         channel             <= CH_EEG;
 003726         sample_count        <= 12'd0;
 003726         reset_count         <= 5'd0;
 003726         cnn_load_count      <= 10'd0;
 003726         wait_count          <= 24'd0;
 003726         cnn_timeout_error   <= 1'b0;
 003726         prefetch_started    <= 1'b0;
 003726         prefetch_start      <= 1'b0;
 003726         spec_shared_valid_d <= 1'b0;
 003726         eeg_class_r         <= {CLASS_BITS{1'b0}};
 003726         ecg_class_r         <= {CLASS_BITS{1'b0}};
 003726         emg_class_r         <= {CLASS_BITS{1'b0}};
 152842     end else begin
 152842         prefetch_start      <= 1'b0;
 152842         spec_shared_valid_d <= spec_shared_valid;

 152842         case (state)
 001711             ST_PREFETCH: begin
 001711                 sample_count <= 12'd0;
 001711                 reset_count  <= 5'd0;
 001711                 cnn_load_count <= 10'd0;
 001711                 wait_count   <= 24'd0;
%000001                 if (!ddr_calib_ok) begin
                            // DDR chưa calib (lỗi calib trên bo): BỎ prefetch, vào thẳng pipeline
                            // để vẫn RÚT FIFO (giữ waveform replay chạy) + tạo quyết định (vitals-only
                            // do severity CNN bị che ở trên). Tránh treo/loop chờ DDR không bao giờ tới.
%000001                     prefetch_started <= 1'b0;
%000001                     state            <= ST_RESET;
%000006                 end else if (!prefetch_started) begin
%000006                     prefetch_started <= 1'b1;
%000006                     prefetch_start   <= 1'b1;
%000003                 end else if (prefetch_done) begin
%000003                     prefetch_started <= 1'b0;
%000003                     state            <= ST_RESET;
~001704                 end else if (weight_prefetch_error) begin
%000000                     prefetch_started <= 1'b0;
%000000                     state            <= ST_NEXT;
                        end
                    end

 000064             ST_RESET: begin
 000064                 reset_count <= reset_count + 1'b1;
~000060                 if (reset_count == PIPELINE_FLUSH_CYCLES)
%000004                     state <= ST_CNN_LOAD;
                    end

 002052             ST_CNN_LOAD: begin
~002048                 if (cnn_load_count == CNN_CACHE_LOAD_CYCLES) begin
%000004                     cnn_load_count <= 10'd0;
%000004                     state <= ST_COLLECT;
 002048                 end else begin
 002048                     cnn_load_count <= cnn_load_count + 1'b1;
                        end
                    end

 006147             ST_COLLECT: begin
%000001                 if ((sample_count == 12'd0) && !selected_frame_ready) begin
                            // Không giữ lane trong lúc chờ acquisition. Sang channel kế
                            // và quay lại sau; không có dữ liệu một phần trong STFT.
%000001                     state <= ST_NEXT;
~006144                 end else if (sample_fire) begin
~006141                     if (sample_count == 12'd2047) begin
%000003                         sample_count <= 12'd2048;
%000003                         wait_count   <= 24'd0;
%000003                         state        <= ST_WAIT;
 006141                     end else begin
 006141                         sample_count <= sample_count + 1'b1;
                            end
                        end
                    end

 143394             ST_WAIT: begin
                        // Watchdog: nếu CNN không bao giờ báo class_valid trong vòng
                        // CNN_INFER_TIMEOUT chu kỳ, bật cnn_timeout_error và
                        // tiếp tục với giá trị lớp trước đó để tránh deadlock (bế tắc).
%000003                 if (cnn_class_valid) begin
%000003                     case (channel)
%000001                         CH_EEG: eeg_class_r <= cnn_class;
%000001                         CH_ECG: ecg_class_r <= cnn_class;
%000001                         default: emg_class_r <= cnn_class;
                            endcase
%000003                     state <= ST_NEXT;
~143391                 end else if (wait_count == CNN_INFER_TIMEOUT) begin
%000000                     cnn_timeout_error <= 1'b1;
%000000                     state             <= ST_NEXT;
 143391                 end else begin
 143391                     wait_count <= wait_count + 1'b1;
                        end
                    end

%000003             ST_NEXT: begin
%000002                 if (channel == CH_EMG)
%000001                     channel <= CH_EEG;
                        else
%000002                     channel <= channel + 1'b1;
%000003                 state <= ST_PREFETCH;
                    end

%000000             default: begin
%000000                 state <= ST_PREFETCH;
                    end
                endcase
            end
        end

        endmodule

