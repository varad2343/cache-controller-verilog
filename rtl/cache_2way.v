// -----------------------------------------------------------------------------
// cache_2way.v
// 2-way set-associative, write-back, write-allocate data cache with LRU
// replacement (Verilog-2001).
//
// Geometry (default): 16 sets x 2 ways x 16-byte lines (4 x 32-bit words)
//                     = 512 bytes of data.
// Address split     : [31 : 4+INDEX_W] tag | [4+INDEX_W-1 : 4] index |
//                     [3:2] word offset | [1:0] ignored (word accesses)
//
// CPU side  : valid/ready request (READ, WRITE with byte strobes, FLUSH),
//             one-cycle response pulse with read data and a hit flag.
// Memory side: one line-wide request at a time (valid/ready), answered by a
//             one-cycle mem_resp_valid pulse (read data for fills, plain
//             acknowledge for write-backs).
//
// Policies
//   * Hit           : 2-cycle latency (request accept, tag compare + respond).
//   * Miss          : victim = first invalid way (way 0 before way 1), else
//                     the LRU way. A dirty victim is written back, then the
//                     line is filled and the lookup repeats (it now hits).
//   * LRU           : one bit per set, updated on every completed access
//                     (hits and filled misses) to point at the other way.
//   * Write         : write-allocate; a write hit sets the dirty bit.
//   * FLUSH         : walks way 0 sets 0..N-1 then way 1 sets 0..N-1, writes
//                     back every dirty line and invalidates every line.
//   * Counters      : cnt_hit / cnt_miss count first lookups of READ/WRITE,
//                     cnt_evict counts replaced valid lines, cnt_writeback
//                     counts every dirty line written to memory (incl. FLUSH).
// -----------------------------------------------------------------------------
`timescale 1ns/1ps
module cache_2way #(
    parameter SETS    = 16,
    parameter INDEX_W = 4            // must equal log2(SETS)
)(
    input              clk,
    input              rst_n,
    // CPU request
    input              cpu_req_valid,
    output             cpu_req_ready,
    input      [1:0]   cpu_req_op,     // 0 READ, 1 WRITE, 2 FLUSH
    input      [31:0]  cpu_req_addr,
    input      [31:0]  cpu_req_wdata,
    input      [3:0]   cpu_req_wstrb,
    // CPU response
    output reg         cpu_resp_valid,
    output reg [31:0]  cpu_resp_rdata,
    output reg         cpu_resp_hit,
    // memory request
    output             mem_req_valid,
    input              mem_req_ready,
    output             mem_req_we,
    output     [31:0]  mem_req_addr,
    output     [127:0] mem_req_wdata,
    // memory response
    input              mem_resp_valid,
    input      [127:0] mem_resp_rdata,
    // performance counters
    output reg [31:0]  cnt_hit,
    output reg [31:0]  cnt_miss,
    output reg [31:0]  cnt_evict,
    output reg [31:0]  cnt_writeback
);

    localparam TAG_W = 32 - INDEX_W - 4;
    localparam [1:0] OP_READ = 2'd0, OP_WRITE = 2'd1, OP_FLUSH = 2'd2;

    localparam [2:0] S_IDLE      = 3'd0,
                     S_LOOKUP    = 3'd1,
                     S_WB_WAIT   = 3'd2,
                     S_FILL_WAIT = 3'd3,
                     S_FLUSH     = 3'd4,
                     S_FL_WAIT   = 3'd5;

    // ---------------- storage (entry index = {way, set}) ----------------
    reg [127:0]       data_arr [0:2*SETS-1];
    reg [TAG_W-1:0]   tag_arr  [0:2*SETS-1];
    reg [2*SETS-1:0]  valid;
    reg [2*SETS-1:0]  dirty;
    reg [SETS-1:0]    lru;        // lru[set] = way to replace next

    // ---------------- latched request ----------------
    reg [2:0]         state;
    reg [1:0]         r_op;
    reg [TAG_W-1:0]   r_tag;
    reg [INDEX_W-1:0] r_idx;
    reg [1:0]         r_off;
    reg [31:0]        r_wdata;
    reg [3:0]         r_wstrb;
    reg               r_miss;     // first lookup missed
    reg               victim;     // way being refilled
    reg [INDEX_W+1:0] fl_ptr;     // flush walk pointer {done, way, set}

    // ---------------- memory request registers ----------------
    reg               mreq_valid;
    reg               mreq_we;
    reg [31:0]        mreq_addr;
    reg [127:0]       mreq_wdata;

    assign mem_req_valid = mreq_valid;
    assign mem_req_we    = mreq_we;
    assign mem_req_addr  = mreq_addr;
    assign mem_req_wdata = mreq_wdata;
    assign cpu_req_ready = (state == S_IDLE);

    // ---------------- lookup ----------------
    wire [INDEX_W:0] e0   = {1'b0, r_idx};
    wire [INDEX_W:0] e1   = {1'b1, r_idx};
    wire             hit0 = valid[e0] && (tag_arr[e0] == r_tag);
    wire             hit1 = valid[e1] && (tag_arr[e1] == r_tag);
    wire             hit  = hit0 || hit1;
    wire             hway = hit1;
    wire [INDEX_W:0] he   = {hway, r_idx};
    // victim choice: invalid way first, otherwise LRU
    wire             vsel = !valid[e0] ? 1'b0 :
                            !valid[e1] ? 1'b1 : lru[r_idx];
    wire [INDEX_W:0] ve   = {vsel, r_idx};
    wire [INDEX_W:0] fe   = fl_ptr[INDEX_W:0];

    function [127:0] merge_word;
        input [127:0] line;
        input [1:0]   off;
        input [31:0]  wd;
        input [3:0]   ws;
        reg   [31:0]  m;
        begin
            m = {{8{ws[3]}}, {8{ws[2]}}, {8{ws[1]}}, {8{ws[0]}}};
            merge_word = line;
            merge_word[off*32 +: 32] = (line[off*32 +: 32] & ~m) | (wd & m);
        end
    endfunction

    // ---------------- control ----------------
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state          <= S_IDLE;
            valid          <= {2*SETS{1'b0}};
            dirty          <= {2*SETS{1'b0}};
            lru            <= {SETS{1'b0}};
            r_op           <= OP_READ;
            r_tag          <= {TAG_W{1'b0}};
            r_idx          <= {INDEX_W{1'b0}};
            r_off          <= 2'd0;
            r_wdata        <= 32'h0;
            r_wstrb        <= 4'h0;
            r_miss         <= 1'b0;
            victim         <= 1'b0;
            fl_ptr         <= {(INDEX_W+2){1'b0}};
            mreq_valid     <= 1'b0;
            mreq_we        <= 1'b0;
            mreq_addr      <= 32'h0;
            mreq_wdata     <= 128'h0;
            cpu_resp_valid <= 1'b0;
            cpu_resp_rdata <= 32'h0;
            cpu_resp_hit   <= 1'b0;
            cnt_hit        <= 32'h0;
            cnt_miss       <= 32'h0;
            cnt_evict      <= 32'h0;
            cnt_writeback  <= 32'h0;
        end else begin
            cpu_resp_valid <= 1'b0;
            // a memory request is dropped as soon as it is accepted
            if (mreq_valid && mem_req_ready) mreq_valid <= 1'b0;

            case (state)
                // ------------------------------------------------------------
                S_IDLE: begin
                    if (cpu_req_valid) begin
                        r_op    <= cpu_req_op;
                        r_tag   <= cpu_req_addr[31:4+INDEX_W];
                        r_idx   <= cpu_req_addr[4+INDEX_W-1:4];
                        r_off   <= cpu_req_addr[3:2];
                        r_wdata <= cpu_req_wdata;
                        r_wstrb <= cpu_req_wstrb;
                        r_miss  <= 1'b0;
                        fl_ptr  <= {(INDEX_W+2){1'b0}};
                        state   <= (cpu_req_op == OP_FLUSH) ? S_FLUSH : S_LOOKUP;
                    end
                end
                // ------------------------------------------------------------
                S_LOOKUP: begin
                    if (hit) begin
                        lru[r_idx] <= ~hway;
                        if (!r_miss) cnt_hit <= cnt_hit + 32'h1;
                        if (r_op == OP_WRITE) begin
                            data_arr[he]   <= merge_word(data_arr[he], r_off, r_wdata, r_wstrb);
                            dirty[he]      <= 1'b1;
                            cpu_resp_rdata <= 32'h0;
                        end else begin
                            cpu_resp_rdata <= data_arr[he][r_off*32 +: 32];
                        end
                        cpu_resp_hit   <= !r_miss;
                        cpu_resp_valid <= 1'b1;
                        state          <= S_IDLE;
                    end else begin
                        r_miss   <= 1'b1;
                        cnt_miss <= cnt_miss + 32'h1;
                        victim   <= vsel;
                        mreq_valid <= 1'b1;
                        if (valid[ve]) cnt_evict <= cnt_evict + 32'h1;
                        if (valid[ve] && dirty[ve]) begin
                            // write back the dirty victim first
                            cnt_writeback <= cnt_writeback + 32'h1;
                            mreq_we    <= 1'b1;
                            mreq_addr  <= {tag_arr[ve], r_idx, 4'b0000};
                            mreq_wdata <= data_arr[ve];
                            state      <= S_WB_WAIT;
                        end else begin
                            mreq_we    <= 1'b0;
                            mreq_addr  <= {r_tag, r_idx, 4'b0000};
                            state      <= S_FILL_WAIT;
                        end
                    end
                end
                // ------------------------------------------------------------
                S_WB_WAIT: begin
                    if (mem_resp_valid) begin
                        mreq_valid <= 1'b1;
                        mreq_we    <= 1'b0;
                        mreq_addr  <= {r_tag, r_idx, 4'b0000};
                        state      <= S_FILL_WAIT;
                    end
                end
                // ------------------------------------------------------------
                S_FILL_WAIT: begin
                    if (mem_resp_valid) begin
                        data_arr[{victim, r_idx}] <= mem_resp_rdata;
                        tag_arr[{victim, r_idx}]  <= r_tag;
                        valid[{victim, r_idx}]    <= 1'b1;
                        dirty[{victim, r_idx}]    <= 1'b0;
                        state                     <= S_LOOKUP;
                    end
                end
                // ------------------------------------------------------------
                S_FLUSH: begin
                    if (fl_ptr[INDEX_W+1]) begin
                        lru            <= {SETS{1'b0}};
                        cpu_resp_rdata <= 32'h0;
                        cpu_resp_hit   <= 1'b0;
                        cpu_resp_valid <= 1'b1;
                        state          <= S_IDLE;
                    end else if (valid[fe] && dirty[fe]) begin
                        cnt_writeback <= cnt_writeback + 32'h1;
                        mreq_valid    <= 1'b1;
                        mreq_we       <= 1'b1;
                        mreq_addr     <= {tag_arr[fe], fe[INDEX_W-1:0], 4'b0000};
                        mreq_wdata    <= data_arr[fe];
                        state         <= S_FL_WAIT;
                    end else begin
                        valid[fe] <= 1'b0;
                        dirty[fe] <= 1'b0;
                        fl_ptr    <= fl_ptr + 1'b1;
                    end
                end
                // ------------------------------------------------------------
                S_FL_WAIT: begin
                    if (mem_resp_valid) begin
                        valid[fe] <= 1'b0;
                        dirty[fe] <= 1'b0;
                        fl_ptr    <= fl_ptr + 1'b1;
                        state     <= S_FLUSH;
                    end
                end
                default: state <= S_IDLE;
            endcase
        end
    end

endmodule
