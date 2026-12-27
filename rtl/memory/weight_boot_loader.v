`default_nettype none
// =============================================================================
// weight_boot_loader.v — Strict BMEDWGT1 Container Parser, DDR3 Loader & CRC
// =============================================================================
//
// Validates BMEDWGT1 v5 container (Header64 + EntryTable 6x64, payload align 256,
// ROM depth 81,920 B = 80 KB for BioTF-MinGRU compact 26,624 B tiles):
//   - eeg_cnn    (kind=1, ddr=0x0000_0000, size=26624 B)
//   - ecg_cnn    (kind=1, ddr=0x0001_0000, size=26624 B)
//   - emg_cnn    (kind=1, ddr=0x0002_0000, size=26624 B)
//   - hamming    (kind=2, ddr=0x0003_0000, size=64 B)
//   - twiddle    (kind=2, ddr=0x0003_1000, size=128 B)
//   - image_meta (kind=4, ddr=0x0003_2000, size=1..256 B)
//
// Validates the ENTIRE entry table before any DDR3 write, checks streaming
// IEEE CRC-32 on every written entry, then reads back all 3 CNN tiles
// (832 x 32 B beats each) through DDR3 and verifies each readback IEEE CRC-32
// before raising `done` and `model_crc_valid`. Errors are sticky until rst_n.
// =============================================================================
module weight_boot_loader #(
    parameter integer MAX_ENTRIES          = 8,
    parameter [2:0]   CMD_WRITE            = 3'b000,
    parameter integer ENFORCE_CRC32        = 1,
    parameter integer EXPECTED_VERSION     = 5,
    parameter integer CNN_TILE_BYTES       = 26624,
    parameter integer ROM_DEPTH            = 81920,
    parameter integer REQUIRE_THREE_MODELS = 1,
    parameter integer TIMEOUT_CYCLES       = 65536
)(
    input  wire         sys_clk,
    input  wire         rst_n,

    input  wire         start,
    output reg          busy,
    output reg          done,
    output reg          error,
    output reg          crc_error,

    input  wire [7:0]   flash_data,
    input  wire         flash_valid,
    output wire         flash_ready,

    output reg          header_valid,
    output reg          entry_valid,
    output reg  [15:0]  entries_loaded,
    output reg  [15:0]  entry_count_out,
    output reg  [31:0]  image_len_out,
    output reg  [15:0]  entry_kind_out,
    output reg  [31:0]  entry_flash_offset_out,
    output reg  [28:0]  entry_ddr_addr_out,
    output reg  [31:0]  entry_size_out,
    output reg  [31:0]  entry_crc32_out,
    output wire [31:0]  current_entry_flash_offset,
    output wire [28:0]  current_entry_ddr_addr,
    output wire [31:0]  current_entry_size,

    input  wire [255:0] ddr_rd_data,
    input  wire         ddr_rd_data_valid,
    input  wire         ddr_rd_data_end,
    input  wire         ddr_cmd_ready,
    output wire [2:0]   ddr_cmd,
    output wire         ddr_cmd_en,
    output wire [28:0]  ddr_addr,

    input  wire         ddr_wr_data_rdy,
    output wire [255:0] ddr_wr_data,
    output wire         ddr_wr_data_en,
    output wire         ddr_wr_data_end,
    output wire [31:0]  ddr_wr_data_mask,

    // Expected CRCs from validated CNN table entries (valid when model_crc_valid)
    output reg  [31:0]  eeg_model_crc,
    output reg  [31:0]  ecg_model_crc,
    output reg  [31:0]  emg_model_crc,
    output wire         model_crc_valid
);

localparam [4:0]
    IDLE      = 5'd0,
    HEADER    = 5'd1,
    CHECK     = 5'd2,
    TABLE     = 5'd3,
    VALIDATE  = 5'd4,
    SKIP      = 5'd5,
    START_WR  = 5'd6,
    COPY      = 5'd7,
    WAIT_WR   = 5'd8,
    SELECT_RB = 5'd9,
    RB_CMD    = 5'd10,
    RB_WAIT   = 5'd11,
    RB_BYTES  = 5'd12,
    RB_CHECK  = 5'd13,
    DONE      = 5'd14,
    FAULT     = 5'd15,
    COMMIT    = 5'd16;

localparam integer IW             = (MAX_ENTRIES <= 1) ? 1 : $clog2(MAX_ENTRIES);
localparam integer CNN_RB_BEATS   = CNN_TILE_BYTES / 32;
localparam integer RB_BEAT_LAST_I = CNN_RB_BEATS - 1;
localparam [11:0]  RB_BEAT_LAST   = RB_BEAT_LAST_I[11:0];

localparam [31:0] EEG_DDR_ADDR  = 32'h0000_0000;
localparam [31:0] ECG_DDR_ADDR  = (EXPECTED_VERSION >= 4) ? 32'h0001_0000 : 32'h0000_1000;
localparam [31:0] EMG_DDR_ADDR  = (EXPECTED_VERSION >= 4) ? 32'h0002_0000 : 32'h0000_2000;
localparam [31:0] HAM_DDR_ADDR  = (EXPECTED_VERSION >= 4) ? 32'h0003_0000 : 32'h0001_0000;
localparam [31:0] TWI_DDR_ADDR  = (EXPECTED_VERSION >= 4) ? 32'h0003_1000 : 32'h0001_1000;
localparam [31:0] META_DDR_ADDR = (EXPECTED_VERSION >= 4) ? 32'h0003_2000 : 32'h0001_2000;

reg [4:0]    state;
reg [32:0]   previous_flash_end;
reg [159:0]  header_r;
reg          header_rsv_nz;
reg [287:0]  table_r;
reg          table_rsv_nz;
reg [5:0]    byte_idx;
reg [IW-1:0] table_idx;
(* syn_maxfan = 32 *) reg [IW-1:0] current_entry;
reg [15:0]   count_r;
reg [31:0]   image_len;
reg [31:0]   byte_offset;
reg [31:0]   payload_count;
reg [31:0]   timer;
reg [31:0]   active_entry_offset;

reg [31:0]   entry_offset [0:MAX_ENTRIES-1];
reg [28:0]   entry_addr   [0:MAX_ENTRIES-1];
reg [31:0]   entry_size   [0:MAX_ENTRIES-1];
reg [31:0]   entry_crc    [0:MAX_ENTRIES-1];
reg [15:0]   entry_kind   [0:MAX_ENTRIES-1];
reg [5:0]    seen;
reg          models_verified;

assign model_crc_valid = models_verified && !error;

wire [127:0] t_name   = table_r[127:0];
wire [15:0]  t_kind   = table_r[143:128];
wire [31:0]  t_offset = table_r[191:160];
wire [31:0]  t_addr   = table_r[223:192];
wire [31:0]  t_size   = table_r[255:224];
wire [31:0]  t_crc    = table_r[287:256];

reg [2:0] allowed_id;
reg       allowed;
reg       overlap;
integer   k;

always @(*) begin
    allowed    = 1'b0;
    allowed_id = 3'd0;
    if ((t_name == 128'h0000000000000000006e6e635f676565) && (t_kind == 16'd1) &&
        (t_addr == EEG_DDR_ADDR) && (t_size == CNN_TILE_BYTES[31:0])) begin
        allowed = 1'b1; allowed_id = 3'd0; // eeg_cnn
    end
    if ((t_name == 128'h0000000000000000006e6e635f676365) && (t_kind == 16'd1) &&
        (t_addr == ECG_DDR_ADDR) && (t_size == CNN_TILE_BYTES[31:0])) begin
        allowed = 1'b1; allowed_id = 3'd1; // ecg_cnn
    end
    if ((t_name == 128'h0000000000000000006e6e635f676d65) && (t_kind == 16'd1) &&
        (t_addr == EMG_DDR_ADDR) && (t_size == CNN_TILE_BYTES[31:0])) begin
        allowed = 1'b1; allowed_id = 3'd2; // emg_cnn
    end
    if ((t_name == 128'h000000000000000000676e696d6d6168) && (t_kind == 16'd2) &&
        (t_addr == HAM_DDR_ADDR) && (t_size == 32'd64)) begin
        allowed = 1'b1; allowed_id = 3'd3; // hamming
    end
    if ((t_name == 128'h000000000000000000656c6464697774) && (t_kind == 16'd2) &&
        (t_addr == TWI_DDR_ADDR) && (t_size == 32'd128)) begin
        allowed = 1'b1; allowed_id = 3'd4; // twiddle
    end
    if ((t_name == 128'h0000000000006174656d5f6567616d69) && (t_kind == 16'd4) &&
        (t_addr == META_DDR_ADDR) && (t_size >= 32'd1) && (t_size <= 32'd256)) begin
        allowed = 1'b1; allowed_id = 3'd5; // image_meta
    end

    overlap = 1'b0;
    for (k = 0; k < MAX_ENTRIES; k = k + 1) begin
        if ((k < {{(32-IW){1'b0}}, table_idx}) &&
            (({1'b0, t_addr} < ({4'b0, entry_addr[k]} + {1'b0, entry_size[k]})) &&
             ({4'b0, entry_addr[k]} < ({1'b0, t_addr} + {1'b0, t_size})))) begin
            overlap = 1'b1;
        end
    end
end

assign current_entry_flash_offset = entry_offset[current_entry];
assign current_entry_ddr_addr     = entry_addr[current_entry];
assign current_entry_size         = entry_size[current_entry];

reg          writer_start;
wire         writer_done;
wire         writer_error;
wire         writer_ready;
/* verilator lint_off UNUSEDSIGNAL */
wire         writer_busy_unused;
/* verilator lint_on UNUSEDSIGNAL */
wire [2:0]   w_cmd;
wire         w_en;
wire [28:0]  w_addr;
wire [255:0] w_data;
wire         w_data_en;
wire         w_data_end;
wire [31:0]  w_mask;

wire         rb_owner = (state == RB_CMD) || (state == RB_WAIT) || (state == RB_BYTES) || (state == RB_CHECK);
reg  [11:0]  rb_beat;
reg  [4:0]   rb_byte;
reg  [255:0] rb_data;
reg  [31:0]  crc_acc;

wire [28:0] rb_addr = entry_addr[current_entry] + {12'd0, rb_beat, 5'd0};

assign ddr_cmd          = rb_owner ? 3'b001 : w_cmd;
assign ddr_addr         = rb_owner ? rb_addr : w_addr;
assign ddr_cmd_en       = !error && ((state == RB_CMD) || (w_en && !rb_owner));
assign ddr_wr_data      = w_data;
assign ddr_wr_data_en   = w_data_en && !error && !rb_owner;
assign ddr_wr_data_end  = w_data_end && !error && !rb_owner;
assign ddr_wr_data_mask = w_mask;

assign flash_ready = !error && (
    (state == HEADER) || (state == TABLE) ||
    ((state == SKIP) && (byte_offset < active_entry_offset)) ||
    ((state == COPY) && writer_ready)
);

wire take_flash   = flash_ready && flash_valid;
wire rb_accept    = (state == RB_CMD) && ddr_cmd_en && ddr_cmd_ready;
wire bad_response = busy && ddr_rd_data_valid &&
                    (!((state == RB_WAIT) || rb_accept) || !ddr_rd_data_end);

function [31:0] crc_byte;
    input [31:0] acc;
    input [7:0]  data;
    reg [31:0] c;
    integer j;
    begin
        c = acc ^ {24'd0, data};
        for (j = 0; j < 8; j = j + 1) begin
            c = c[0] ? ((c >> 1) ^ 32'hedb88320) : (c >> 1);
        end
        crc_byte = c;
    end
endfunction

ddr3_burst_writer #(
    .CMD_WRITE      (CMD_WRITE),
    .TIMEOUT_CYCLES (TIMEOUT_CYCLES)
) u_writer (
    .sys_clk          (sys_clk),
    .rst_n            (rst_n),
    .start            (writer_start),
    .base_addr        (entry_addr[current_entry]),
    .byte_count       (entry_size[current_entry]),
    .busy             (writer_busy_unused),
    .done             (writer_done),
    .error            (writer_error),
    .stream_data      (flash_data),
    .stream_valid     ((state == COPY) && flash_valid && !error),
    .stream_ready     (writer_ready),
    .ddr_cmd_ready    (ddr_cmd_ready && !rb_owner && !error),
    .ddr_cmd          (w_cmd),
    .ddr_cmd_en       (w_en),
    .ddr_addr         (w_addr),
    .ddr_wr_data_rdy  (ddr_wr_data_rdy && !rb_owner && !error),
    .ddr_wr_data      (w_data),
    .ddr_wr_data_en   (w_data_en),
    .ddr_wr_data_end  (w_data_end),
    .ddr_wr_data_mask (w_mask)
);

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        header_r      <= 160'd0;
        header_rsv_nz <= 1'b0;
        table_r       <= 288'd0;
        table_rsv_nz  <= 1'b0;
    end else begin
        if ((state == IDLE) && start) begin
            header_r      <= 160'd0;
            header_rsv_nz <= 1'b0;
            table_rsv_nz  <= 1'b0;
        end
        if (!error && flash_valid && (state == HEADER)) begin
            if (byte_idx < 6'd20) begin
                header_r <= {flash_data, header_r[159:8]};
            end else if ((byte_idx >= 6'd24) && (flash_data != 8'd0)) begin
                header_rsv_nz <= 1'b1;
            end
        end
        if (!error && flash_valid && (state == TABLE)) begin
            if (byte_idx == 6'd0) begin
                table_rsv_nz <= 1'b0;
            end
            if (byte_idx < 6'd36) begin
                table_r <= {flash_data, table_r[287:8]};
            end else if (flash_data != 8'd0) begin
                table_rsv_nz <= 1'b1;
            end
        end
    end
end

integer i;
always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        for (i = 0; i < MAX_ENTRIES; i = i + 1) begin
            entry_offset[i] <= 32'd0;
            entry_addr[i]   <= 29'd0;
            entry_size[i]   <= 32'd0;
            entry_crc[i]    <= 32'd0;
            entry_kind[i]   <= 16'd0;
        end
        eeg_model_crc          <= 32'd0;
        ecg_model_crc          <= 32'd0;
        emg_model_crc          <= 32'd0;
        entry_kind_out         <= 16'd0;
        entry_flash_offset_out <= 32'd0;
        entry_ddr_addr_out     <= 29'd0;
        entry_size_out         <= 32'd0;
        entry_crc32_out        <= 32'd0;
    end else if ((state == COMMIT) && !writer_error && !(busy && ddr_rd_data_valid)) begin
        entry_offset[table_idx] <= t_offset;
        entry_addr[table_idx]   <= t_addr[28:0];
        entry_size[table_idx]   <= t_size;
        entry_crc[table_idx]    <= t_crc;
        entry_kind[table_idx]   <= t_kind;
        if (allowed_id == 3'd0) eeg_model_crc <= t_crc;
        if (allowed_id == 3'd1) ecg_model_crc <= t_crc;
        if (allowed_id == 3'd2) emg_model_crc <= t_crc;
        entry_kind_out          <= t_kind;
        entry_flash_offset_out  <= t_offset;
        entry_ddr_addr_out     <= t_addr[28:0];
        entry_size_out         <= t_size;
        entry_crc32_out        <= t_crc;
    end
end

reg  timer_limit_hit;
wire progress_evt = take_flash || writer_done || rb_accept || ddr_rd_data_valid ||
                    (w_en && ddr_cmd_ready) || (w_data_en && ddr_wr_data_rdy) ||
                    (state == RB_BYTES) || (state == COMMIT);

wire rb_capture_en = !error && ddr_rd_data_valid &&
                     ((state == RB_WAIT) || ((state == RB_CMD) && ddr_cmd_ready));
wire rb_shift_en   = !error && (state == RB_BYTES) &&
                     !(writer_error || bad_response || (busy && timer_limit_hit && !progress_evt));
always @(posedge sys_clk) begin
    if (rb_capture_en) begin
        rb_data <= ddr_rd_data;
    end else if (rb_shift_en) begin
        rb_data <= {8'd0, rb_data[255:8]};
    end
end

wire [2:0] seen_model_next = seen[2:0] |
                             ((allowed_id < 3'd3) ? (3'b001 << allowed_id[1:0]) : 3'b000);

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        state               <= IDLE;
        busy                <= 1'b0;
        done                <= 1'b0;
        error               <= 1'b0;
        crc_error           <= 1'b0;
        header_valid        <= 1'b0;
        entry_valid         <= 1'b0;
        models_verified     <= 1'b0;
        entries_loaded      <= 16'd0;
        entry_count_out     <= 16'd0;
        image_len_out       <= 32'd0;
        byte_idx            <= 6'd0;
        table_idx           <= {IW{1'b0}};
        current_entry       <= {IW{1'b0}};
        previous_flash_end  <= 33'd0;
        count_r             <= 16'd0;
        image_len           <= 32'd0;
        byte_offset         <= 32'd0;
        payload_count       <= 32'd0;
        timer               <= 32'd0;
        timer_limit_hit     <= (TIMEOUT_CYCLES == 1);
        active_entry_offset <= 32'd0;
        seen                <= 6'd0;
        writer_start        <= 1'b0;
        rb_beat             <= 12'd0;
        rb_byte             <= 5'd0;
        crc_acc             <= 32'hffffffff;
    end else begin
        done         <= 1'b0;
        header_valid <= 1'b0;
        entry_valid  <= 1'b0;
        writer_start <= 1'b0;

        if (progress_evt) begin
            timer           <= 32'd0;
            timer_limit_hit <= (TIMEOUT_CYCLES == 1);
        end else if (busy) begin
            timer           <= timer + 32'd1;
            timer_limit_hit <= (TIMEOUT_CYCLES == 1) || (timer == (TIMEOUT_CYCLES - 2));
        end

        if (writer_error || bad_response || (busy && timer_limit_hit && !progress_evt)) begin
            error <= 1'b1;
            busy  <= 1'b0;
            state <= FAULT;
        end else begin
            case (state)
                IDLE: begin
                    if (start) begin
                        busy               <= 1'b1;
                        previous_flash_end <= 33'd0;
                        byte_idx           <= 6'd0;
                        byte_offset        <= 32'd0;
                        seen               <= 6'd0;
                        timer              <= 32'd0;
                        timer_limit_hit    <= (TIMEOUT_CYCLES == 1);
                        models_verified    <= 1'b0;
                        entries_loaded     <= 16'd0;
                        state              <= HEADER;
                    end
                end

                HEADER: begin
                    if (take_flash) begin
                        byte_offset <= byte_offset + 32'd1;
                        if (byte_idx == 6'd63) begin
                            byte_idx <= 6'd0;
                            state    <= CHECK;
                        end else begin
                            byte_idx <= byte_idx + 6'd1;
                        end
                    end
                end

                CHECK: begin
                    if ((header_r[63:0] != 64'h3154475744454d42) ||
                        (header_r[79:64] != EXPECTED_VERSION[15:0]) ||
                        (header_r[95:80] == 16'd0) ||
                        ({16'd0, header_r[95:80]} > MAX_ENTRIES[31:0]) ||
                        (header_r[127:96] != (32'd64 + ({16'd0, header_r[95:80]} << 6))) ||
                        (header_r[159:128] < header_r[127:96]) ||
                        (header_r[159:128] > ROM_DEPTH[31:0]) ||
                        header_rsv_nz) begin
                        error <= 1'b1;
                        busy  <= 1'b0;
                        state <= FAULT;
                    end else begin
                        count_r         <= header_r[95:80];
                        image_len       <= header_r[159:128];
                        entry_count_out <= header_r[95:80];
                        image_len_out   <= header_r[159:128];
                        header_valid    <= 1'b1;
                        table_idx       <= {IW{1'b0}};
                        state           <= TABLE;
                    end
                end

                TABLE: begin
                    if (take_flash) begin
                        byte_offset <= byte_offset + 32'd1;
                        if (byte_idx == 6'd63) begin
                            byte_idx <= 6'd0;
                            state    <= VALIDATE;
                        end else begin
                            byte_idx <= byte_idx + 6'd1;
                        end
                    end
                end

                VALIDATE: begin
                    if (!allowed || seen[allowed_id] || overlap ||
                        (table_r[159:144] != 16'd0) || table_rsv_nz ||
                        (t_offset[7:0] != 8'd0) || (t_size == 32'd0) ||
                        (t_addr[4:0] != 5'd0) || (t_addr[31:29] != 3'd0) ||
                        (({{(16-IW){1'b0}}, table_idx} == (count_r - 16'd1)) &&
                         (({1'b0, t_offset} + {1'b0, t_size}) != {1'b0, image_len})) ||
                        (t_offset < header_r[127:96]) ||
                        (({1'b0, t_offset} + {1'b0, t_size}) > {1'b0, image_len}) ||
                        (({1'b0, t_addr} + {1'b0, t_size}) > 33'h020000000) ||
                        ((table_idx != {IW{1'b0}}) && ({1'b0, t_offset} < previous_flash_end))) begin
                        error <= 1'b1;
                        busy  <= 1'b0;
                        state <= FAULT;
                    end else begin
                        state <= COMMIT;
                    end
                end

                COMMIT: begin
                    previous_flash_end <= {1'b0, t_offset} + {1'b0, t_size};
                    seen[allowed_id]   <= 1'b1;
                    entry_valid        <= 1'b1;
                    if ({{(16-IW){1'b0}}, table_idx} == (count_r - 16'd1)) begin
                        if ((REQUIRE_THREE_MODELS != 0) && (seen_model_next != 3'b111)) begin
                            error <= 1'b1;
                            busy  <= 1'b0;
                            state <= FAULT;
                        end else begin
                            current_entry       <= {IW{1'b0}};
                            active_entry_offset <= (table_idx == {IW{1'b0}}) ? t_offset : entry_offset[0];
                            state               <= SKIP;
                        end
                    end else begin
                        table_idx <= table_idx + {{(IW-1){1'b0}}, 1'b1};
                        state     <= TABLE;
                    end
                end

                SKIP: begin
                    if (byte_offset == active_entry_offset) begin
                        state <= START_WR;
                    end else if (take_flash) begin
                        byte_offset <= byte_offset + 32'd1;
                    end
                end

                START_WR: begin
                    writer_start  <= 1'b1;
                    payload_count <= 32'd0;
                    crc_acc       <= 32'hffffffff;
                    state         <= COPY;
                end

                COPY: begin
                    if (take_flash) begin
                        byte_offset   <= byte_offset + 32'd1;
                        payload_count <= payload_count + 32'd1;
                        crc_acc       <= crc_byte(crc_acc, flash_data);
                        if (payload_count == (entry_size[current_entry] - 32'd1)) begin
                            state <= WAIT_WR;
                        end
                    end
                end

                WAIT_WR: begin
                    if (writer_done) begin
                        if ((ENFORCE_CRC32 != 0) && (~crc_acc != entry_crc[current_entry])) begin
                            error     <= 1'b1;
                            crc_error <= 1'b1;
                            busy      <= 1'b0;
                            state     <= FAULT;
                        end else begin
                            entries_loaded <= entries_loaded + 16'd1;
                            if ({{(16-IW){1'b0}}, current_entry} == (count_r - 16'd1)) begin
                                current_entry <= {IW{1'b0}};
                                state         <= SELECT_RB;
                            end else begin
                                current_entry       <= current_entry + {{(IW-1){1'b0}}, 1'b1};
                                active_entry_offset <= entry_offset[current_entry + {{(IW-1){1'b0}}, 1'b1}];
                                state               <= SKIP;
                            end
                        end
                    end
                end

                SELECT_RB: begin
                    if (entry_kind[current_entry] == 16'd1) begin
                        crc_acc <= 32'hffffffff;
                        rb_beat <= 12'd0;
                        state   <= RB_CMD;
                    end else if ({{(16-IW){1'b0}}, current_entry} == (count_r - 16'd1)) begin
                        state <= DONE;
                    end else begin
                        current_entry <= current_entry + {{(IW-1){1'b0}}, 1'b1};
                    end
                end

                RB_CMD: begin
                    if (rb_accept) begin
                        if (ddr_rd_data_valid) begin
                            rb_byte <= 5'd0;
                            state   <= RB_BYTES;
                        end else begin
                            state <= RB_WAIT;
                        end
                    end
                end

                RB_WAIT: begin
                    if (ddr_rd_data_valid) begin
                        rb_byte <= 5'd0;
                        state   <= RB_BYTES;
                    end
                end

                RB_BYTES: begin
                    crc_acc <= crc_byte(crc_acc, rb_data[7:0]);
                    if (rb_byte == 5'd31) begin
                        if (rb_beat == RB_BEAT_LAST) begin
                            state <= RB_CHECK;
                        end else begin
                            rb_beat <= rb_beat + 12'd1;
                            state   <= RB_CMD;
                        end
                    end else begin
                        rb_byte <= rb_byte + 5'd1;
                    end
                end

                RB_CHECK: begin
                    if (~crc_acc != entry_crc[current_entry]) begin
                        error     <= 1'b1;
                        crc_error <= 1'b1;
                        busy      <= 1'b0;
                        state     <= FAULT;
                    end else if ({{(16-IW){1'b0}}, current_entry} == (count_r - 16'd1)) begin
                        state <= DONE;
                    end else begin
                        current_entry <= current_entry + {{(IW-1){1'b0}}, 1'b1};
                        state         <= SELECT_RB;
                    end
                end

                DONE: begin
                    done            <= 1'b1;
                    busy            <= 1'b0;
                    models_verified <= (seen[2:0] == 3'b111);
                    state           <= IDLE;
                end

                FAULT: begin
                    busy <= 1'b0;
                end

                default: begin
                    error <= 1'b1;
                    busy  <= 1'b0;
                    state <= FAULT;
                end
            endcase
        end
    end
end

endmodule
`default_nettype wire
