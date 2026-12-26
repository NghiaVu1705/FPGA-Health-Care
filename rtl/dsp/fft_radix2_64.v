`default_nettype none
// =============================================================================
// fft_radix2_64.v — 64-Point Radix-2 DIT FFT (Bit-Exact stft64-corrected-v2)
// =============================================================================
//
// Fixed-point contract (bit-exact with software/preprocess/stft_transform.py):
//   - Input:  64 signed INT16 windowed samples (bit-reversed on load)
//   - Twiddle: Q1.14 packed {Im[15:0], Re[15:0]} from external 1-cycle pROM
//   - Complex multiply: 32x16 signed full-width (48-bit) -> bits [45:14] (>>>14)
//   - Butterfly scaling: 32-bit signed sum/diff wrap before >>>1 per stage
//   - Output: 64 signed INT32 Re/Im bins streamed serially (bin 0..63),
//             frame_done asserted on the same cycle as bin 63's bin_valid.
//
// Hardware implementation:
//   - 2 single-write / single-read sdp_ram banks (ram_re, ram_im: 64x32 = 2 BSRAM)
//   - Zero reset on RAM arrays and datapath registers (sync reset on FSM only)
//   - Sequential 7-phase butterfly (192 * 7 + 64 + 65 = 1,473 cycles/frame)
//   - Registered RAM/ROM outputs before 4 DSP multipliers for >150 MHz Fmax.
// =============================================================================
module fft_radix2_64 (
    input  wire               sys_clk,
    input  wire               rst_n,

    // Input: 64 windowed INT16 samples, loaded serially after frame_start
    input  wire signed [15:0] x_in,
    input  wire               x_valid,
    input  wire               frame_start,

    // Output: 64 INT32 complex bins streamed serially
    output reg  signed [31:0] re_out,
    output reg  signed [31:0] im_out,
    output reg                bin_valid,
    output reg                frame_done,

    // External synchronous twiddle pROM interface (1-cycle latency)
    output wire [4:0]         twiddle_addr_out,
    input  wire [31:0]        twiddle_data
);

// ── Top FSM & butterfly phase encodings ───────────────────────────────────────
localparam [1:0]
    ST_IDLE = 2'd0,
    ST_LOAD = 2'd1,
    ST_FFT  = 2'd2,
    ST_COPY = 2'd3;

localparam [2:0]
    PH_FETCH_A = 3'd0,
    PH_FETCH_B = 3'd1,
    PH_CAP_B   = 3'd2,
    PH_MUL     = 3'd3,
    PH_SUM     = 3'd4,
    PH_WRITE_A = 3'd5,
    PH_WRITE_B = 3'd6;

// ── Control registers (synchronous reset) ─────────────────────────────────────
reg [1:0] state;
reg [2:0] bfly_phase;
reg [5:0] load_cnt;
reg [2:0] stage;
reg [4:0] group_i;
reg [4:0] pair_i;
reg [5:0] copy_cnt;
reg       copy_rd_active;
reg       copy_pipe_v;
reg       copy_pipe_last;
reg [4:0] twiddle_addr;

assign twiddle_addr_out = twiddle_addr;

// ── Datapath registers (NO reset — lowers fanout and packs into DSPs) ─────────
reg [5:0]         a_idx_r;
reg [5:0]         b_idx_r;
reg signed [31:0] a_re_r;
reg signed [31:0] a_im_r;
reg signed [31:0] b_re_r;
reg signed [31:0] b_im_r;
reg signed [15:0] w_re_r;
reg signed [15:0] w_im_r;
reg signed [47:0] p_bre_wre_r;
reg signed [47:0] p_bim_wim_r;
reg signed [47:0] p_bre_wim_r;
reg signed [47:0] p_bim_wre_r;
reg signed [31:0] t_re_r;
reg signed [31:0] t_im_r;

wire signed [15:0] w_re_in = $signed(twiddle_data[15:0]);
wire signed [15:0] w_im_in = $signed(twiddle_data[31:16]);

// ── 6-bit bit-reversal function ───────────────────────────────────────────────
function [5:0] bit_rev6;
    input [5:0] x;
    begin
        bit_rev6 = {x[0], x[1], x[2], x[3], x[4], x[5]};
    end
endfunction

// ── Stage-dependent butterfly address & twiddle index (multiplier-free) ───────
reg [5:0] a_idx_w;
reg [5:0] b_idx_w;
reg [4:0] tw_k_w;
reg       last_pair_w;
reg       last_group_w;

always @(*) begin
    case (stage)
        3'd0: begin
            a_idx_w      = {group_i[4:0], 1'b0};
            b_idx_w      = {group_i[4:0], 1'b1};
            tw_k_w       = 5'd0;
            last_pair_w  = 1'b1;
            last_group_w = (group_i == 5'd31);
        end
        3'd1: begin
            a_idx_w      = {group_i[3:0], 1'b0, pair_i[0]};
            b_idx_w      = {group_i[3:0], 1'b1, pair_i[0]};
            tw_k_w       = {pair_i[0], 4'd0};
            last_pair_w  = (pair_i[0] == 1'b1);
            last_group_w = (group_i[3:0] == 4'd15);
        end
        3'd2: begin
            a_idx_w      = {group_i[2:0], 1'b0, pair_i[1:0]};
            b_idx_w      = {group_i[2:0], 1'b1, pair_i[1:0]};
            tw_k_w       = {pair_i[1:0], 3'd0};
            last_pair_w  = (pair_i[1:0] == 2'd3);
            last_group_w = (group_i[2:0] == 3'd7);
        end
        3'd3: begin
            a_idx_w      = {group_i[1:0], 1'b0, pair_i[2:0]};
            b_idx_w      = {group_i[1:0], 1'b1, pair_i[2:0]};
            tw_k_w       = {pair_i[2:0], 2'd0};
            last_pair_w  = (pair_i[2:0] == 3'd7);
            last_group_w = (group_i[1:0] == 2'd3);
        end
        3'd4: begin
            a_idx_w      = {group_i[0], 1'b0, pair_i[3:0]};
            b_idx_w      = {group_i[0], 1'b1, pair_i[3:0]};
            tw_k_w       = {pair_i[3:0], 1'b0};
            last_pair_w  = (pair_i[3:0] == 4'd15);
            last_group_w = (group_i[0] == 1'b1);
        end
        default: begin
            a_idx_w      = {1'b0, pair_i[4:0]};
            b_idx_w      = {1'b1, pair_i[4:0]};
            tw_k_w       = pair_i[4:0];
            last_pair_w  = (pair_i[4:0] == 5'd31);
            last_group_w = 1'b1;
        end
    endcase
end

// ── Butterfly arithmetic (bit-exact with stft64-corrected-v2) ─────────────────
// 32-bit signed + 32-bit signed wraps to 32-bit signed before >>> 1.
wire signed [31:0] sum_re_a  = a_re_r + t_re_r;
wire signed [31:0] sum_im_a  = a_im_r + t_im_r;
wire signed [31:0] diff_re_b = a_re_r - t_re_r;
wire signed [31:0] diff_im_b = a_im_r - t_im_r;

wire signed [31:0] next_re_a = sum_re_a >>> 1;
wire signed [31:0] next_im_a = sum_im_a >>> 1;
wire signed [31:0] next_re_b = diff_re_b >>> 1;
wire signed [31:0] next_im_b = diff_im_b >>> 1;

/* verilator lint_off UNUSEDSIGNAL */
// Intentional fixed-point extraction: bits [45:14] implement exact >>>14 with 32-bit wrap.
wire signed [48:0] t_re_full_w = {p_bre_wre_r[47], p_bre_wre_r} - {p_bim_wim_r[47], p_bim_wim_r};
wire signed [48:0] t_im_full_w = {p_bre_wim_r[47], p_bre_wim_r} + {p_bim_wre_r[47], p_bim_wre_r};
/* verilator lint_on UNUSEDSIGNAL */

// ── Single-port-per-direction BSRAM banks (64x32 Re + 64x32 Im = 2 BSRAMs) ────
reg        ram_we;
reg  [5:0] ram_waddr;
reg  [31:0] ram_wdata_re;
reg  [31:0] ram_wdata_im;
reg        ram_re_en;
reg  [5:0] ram_raddr;
wire [31:0] ram_rdata_re_u;
wire [31:0] ram_rdata_im_u;

wire signed [31:0] ram_rdata_re = $signed(ram_rdata_re_u);
wire signed [31:0] ram_rdata_im = $signed(ram_rdata_im_u);

always @(*) begin
    ram_we       = 1'b0;
    ram_waddr    = 6'd0;
    ram_wdata_re = 32'd0;
    ram_wdata_im = 32'd0;
    ram_re_en    = 1'b0;
    ram_raddr    = 6'd0;

    if (!frame_start) begin
        case (state)
            ST_LOAD: begin
                if (x_valid) begin
                    ram_we       = 1'b1;
                    ram_waddr    = bit_rev6(load_cnt);
                    ram_wdata_re = {{16{x_in[15]}}, x_in};
                    ram_wdata_im = 32'd0;
                end
            end

            ST_FFT: begin
                case (bfly_phase)
                    PH_FETCH_A: begin
                        ram_re_en = 1'b1;
                        ram_raddr = a_idx_w;
                    end
                    PH_FETCH_B: begin
                        ram_re_en = 1'b1;
                        ram_raddr = b_idx_r;
                    end
                    PH_WRITE_A: begin
                        ram_we       = 1'b1;
                        ram_waddr    = a_idx_r;
                        ram_wdata_re = next_re_a;
                        ram_wdata_im = next_im_a;
                    end
                    PH_WRITE_B: begin
                        ram_we       = 1'b1;
                        ram_waddr    = b_idx_r;
                        ram_wdata_re = next_re_b;
                        ram_wdata_im = next_im_b;
                    end
                    default: ;
                endcase
            end

            ST_COPY: begin
                if (copy_rd_active) begin
                    ram_re_en = 1'b1;
                    ram_raddr = copy_cnt;
                end
            end

            default: ;
        endcase
    end
end

sdp_ram #(
    .DATA_W (32),
    .DEPTH  (64),
    .ADDR_W (6)
) u_ram_re (
    .clk   (sys_clk),
    .we    (ram_we),
    .waddr (ram_waddr),
    .wdata (ram_wdata_re),
    .re    (ram_re_en),
    .raddr (ram_raddr),
    .rdata (ram_rdata_re_u)
);

sdp_ram #(
    .DATA_W (32),
    .DEPTH  (64),
    .ADDR_W (6)
) u_ram_im (
    .clk   (sys_clk),
    .we    (ram_we),
    .waddr (ram_waddr),
    .wdata (ram_wdata_im),
    .re    (ram_re_en),
    .raddr (ram_raddr),
    .rdata (ram_rdata_im_u)
);

// ── Control FSM (synchronous reset only) ──────────────────────────────────────
always @(posedge sys_clk) begin
    if (!rst_n) begin
        state          <= ST_IDLE;
        bfly_phase     <= PH_FETCH_A;
        load_cnt       <= 6'd0;
        stage          <= 3'd0;
        group_i        <= 5'd0;
        pair_i         <= 5'd0;
        copy_cnt       <= 6'd0;
        copy_rd_active <= 1'b0;
        copy_pipe_v    <= 1'b0;
        copy_pipe_last <= 1'b0;
        twiddle_addr   <= 5'd0;
        bin_valid      <= 1'b0;
        frame_done     <= 1'b0;
    end else begin
        bin_valid  <= 1'b0;
        frame_done <= 1'b0;

        if (frame_start) begin
            state          <= ST_LOAD;
            load_cnt       <= 6'd0;
            copy_rd_active <= 1'b0;
            copy_pipe_v    <= 1'b0;
            copy_pipe_last <= 1'b0;
        end else begin
            case (state)
                ST_IDLE: ;

                ST_LOAD: begin
                    if (x_valid) begin
                        if (load_cnt == 6'd63) begin
                            state      <= ST_FFT;
                            load_cnt   <= 6'd0;
                            stage      <= 3'd0;
                            group_i    <= 5'd0;
                            pair_i     <= 5'd0;
                            bfly_phase <= PH_FETCH_A;
                        end else begin
                            load_cnt <= load_cnt + 6'd1;
                        end
                    end
                end

                ST_FFT: begin
                    case (bfly_phase)
                        PH_FETCH_A: begin
                            twiddle_addr <= tw_k_w;
                            bfly_phase   <= PH_FETCH_B;
                        end
                        PH_FETCH_B: bfly_phase <= PH_CAP_B;
                        PH_CAP_B:   bfly_phase <= PH_MUL;
                        PH_MUL:     bfly_phase <= PH_SUM;
                        PH_SUM:     bfly_phase <= PH_WRITE_A;
                        PH_WRITE_A: bfly_phase <= PH_WRITE_B;
                        PH_WRITE_B: begin
                            bfly_phase <= PH_FETCH_A;
                            if (last_pair_w) begin
                                pair_i <= 5'd0;
                                if (last_group_w) begin
                                    group_i <= 5'd0;
                                    if (stage == 3'd5) begin
                                        state          <= ST_COPY;
                                        copy_cnt       <= 6'd0;
                                        copy_rd_active <= 1'b1;
                                        copy_pipe_v    <= 1'b0;
                                        copy_pipe_last <= 1'b0;
                                    end else begin
                                        stage <= stage + 3'd1;
                                    end
                                end else begin
                                    group_i <= group_i + 5'd1;
                                end
                            end else begin
                                pair_i <= pair_i + 5'd1;
                            end
                        end
                        default: bfly_phase <= PH_FETCH_A;
                    endcase
                end

                ST_COPY: begin
                    if (copy_rd_active) begin
                        copy_pipe_v    <= 1'b1;
                        copy_pipe_last <= (copy_cnt == 6'd63);
                        if (copy_cnt == 6'd63) begin
                            copy_rd_active <= 1'b0;
                        end else begin
                            copy_cnt <= copy_cnt + 6'd1;
                        end
                    end else begin
                        copy_pipe_v    <= 1'b0;
                        copy_pipe_last <= 1'b0;
                    end

                    if (copy_pipe_v) begin
                        bin_valid <= 1'b1;
                        if (copy_pipe_last) begin
                            frame_done <= 1'b1;
                            state      <= ST_IDLE;
                        end
                    end
                end

                default: state <= ST_IDLE;
            endcase
        end
    end
end

// ── Datapath registers (no reset) ─────────────────────────────────────────────
// Explicit 48-bit signed product wires keep Verilator -Wall clean while
// presenting pure 32x16 signed multiplies to Gowin DSP inference.
wire signed [47:0] mul_bre_wre_w;
wire signed [47:0] mul_bim_wim_w;
wire signed [47:0] mul_bre_wim_w;
wire signed [47:0] mul_bim_wre_w;

/* verilator lint_off WIDTHEXPAND */
assign mul_bre_wre_w = b_re_r * w_re_r;
assign mul_bim_wim_w = b_im_r * w_im_r;
assign mul_bre_wim_w = b_re_r * w_im_r;
assign mul_bim_wre_w = b_im_r * w_re_r;
/* verilator lint_on WIDTHEXPAND */

always @(posedge sys_clk) begin
    if (state == ST_FFT) begin
        case (bfly_phase)
            PH_FETCH_A: begin
                a_idx_r <= a_idx_w;
                b_idx_r <= b_idx_w;
            end
            PH_FETCH_B: begin
                a_re_r <= ram_rdata_re;
                a_im_r <= ram_rdata_im;
            end
            PH_CAP_B: begin
                b_re_r <= ram_rdata_re;
                b_im_r <= ram_rdata_im;
                w_re_r <= w_re_in;
                w_im_r <= w_im_in;
            end
            PH_MUL: begin
                p_bre_wre_r <= mul_bre_wre_w;
                p_bim_wim_r <= mul_bim_wim_w;
                p_bre_wim_r <= mul_bre_wim_w;
                p_bim_wre_r <= mul_bim_wre_w;
            end
            PH_SUM: begin
                t_re_r <= t_re_full_w[45:14];
                t_im_r <= t_im_full_w[45:14];
            end
            default: ;
        endcase
    end

    if (state == ST_COPY && copy_pipe_v) begin
        re_out <= ram_rdata_re;
        im_out <= ram_rdata_im;
    end
end

endmodule
`default_nettype wire
