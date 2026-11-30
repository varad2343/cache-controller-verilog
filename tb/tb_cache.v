// -----------------------------------------------------------------------------
// tb_cache.v
// Self-checking testbench for cache_2way. All expected values come from the
// Python reference model (model/cache_model.py) through hex files:
//
//   +cnt=<file>    6 words: n_ops, n_writebacks, hits, misses, evictions,
//                  writebacks (counter values)
//   +trace=<file>  per op {op[3:0], addr[31:0], wdata[31:0], wstrb[3:0]}
//   +resp=<file>   per op {hit[3:0], rdata[31:0]}
//   +wb=<file>     per write-back {line_addr[31:0], data[127:0]} in order
//   +init=<file>   initial memory image (one 128-bit line per row)
//   +final=<file>  expected memory image after the trace (ends with FLUSH)
//   +dump=<file>   optional: memory image written at the end
//   +name=<str> +seed=N +max_gap=N +stall_pct=N +max_lat=N
//
// Checks
//   * every READ: hit flag and data; every WRITE: hit flag
//   * every memory write: address and line data, in order, and the total
//   * final memory image, all four performance counters
//   * CPU port: exactly one response per accepted request
//   * memory port: valid held until ready, stable payload, one outstanding
//     request, line-aligned in-range addresses, no X on valid
//   * watchdog against hangs
// Prints "ALL TESTS PASSED" only when everything matches.
// -----------------------------------------------------------------------------
`timescale 1ns/1ps
module tb_cache;

    localparam LINES   = 4096;      // 64 KB of memory
    localparam MAX_OPS = 65536;
    localparam MAX_WB  = 65536;

    reg clk = 1'b0;
    reg rst_n = 1'b0;
    always #5 clk = ~clk;

    reg          cpu_req_valid;
    reg  [1:0]   cpu_req_op;
    reg  [31:0]  cpu_req_addr, cpu_req_wdata;
    reg  [3:0]   cpu_req_wstrb;
    wire         cpu_req_ready, cpu_resp_valid, cpu_resp_hit;
    wire [31:0]  cpu_resp_rdata;
    wire         mem_req_valid, mem_req_ready, mem_req_we, mem_resp_valid;
    wire [31:0]  mem_req_addr;
    wire [127:0] mem_req_wdata, mem_resp_rdata;
    wire [31:0]  cnt_hit, cnt_miss, cnt_evict, cnt_writeback;

    cache_2way dut (
        .clk(clk), .rst_n(rst_n),
        .cpu_req_valid(cpu_req_valid), .cpu_req_ready(cpu_req_ready),
        .cpu_req_op(cpu_req_op), .cpu_req_addr(cpu_req_addr),
        .cpu_req_wdata(cpu_req_wdata), .cpu_req_wstrb(cpu_req_wstrb),
        .cpu_resp_valid(cpu_resp_valid), .cpu_resp_rdata(cpu_resp_rdata),
        .cpu_resp_hit(cpu_resp_hit),
        .mem_req_valid(mem_req_valid), .mem_req_ready(mem_req_ready),
        .mem_req_we(mem_req_we), .mem_req_addr(mem_req_addr),
        .mem_req_wdata(mem_req_wdata),
        .mem_resp_valid(mem_resp_valid), .mem_resp_rdata(mem_resp_rdata),
        .cnt_hit(cnt_hit), .cnt_miss(cnt_miss), .cnt_evict(cnt_evict),
        .cnt_writeback(cnt_writeback)
    );

    mem_model #(.LINES(LINES)) u_mem (
        .clk(clk), .rst_n(rst_n),
        .req_valid(mem_req_valid), .req_ready(mem_req_ready), .req_we(mem_req_we),
        .req_addr(mem_req_addr), .req_wdata(mem_req_wdata),
        .resp_valid(mem_resp_valid), .resp_rdata(mem_resp_rdata)
    );

    // ---------------- expected data ----------------
    reg [71:0]  trace    [0:MAX_OPS-1];
    reg [35:0]  exp_resp [0:MAX_OPS-1];
    reg [159:0] exp_wb   [0:MAX_WB-1];
    reg [127:0] exp_mem  [0:LINES-1];
    reg [31:0]  exp_cnt  [0:5];

    reg [8*256-1:0] f_cnt, f_trace, f_resp, f_wb, f_init, f_final, f_dump, name;
    integer n_ops, n_wb;

    // ---------------- bookkeeping ----------------
    integer errors;
    integer cyc;
    integer n_acc, n_resp;          // CPU handshakes / responses
    integer wb_seen;                // memory writes observed
    integer m_req, m_resp;          // memory handshakes / responses
    initial begin
        errors = 0; cyc = 0; n_acc = 0; n_resp = 0;
        wb_seen = 0; m_req = 0; m_resp = 0;
    end

    task fail;
        input [8*24-1:0] tag;
        input [8*64-1:0] msg;
        begin
            errors = errors + 1;
            if (errors <= 25)
                $display("[%0t] CHECK FAIL [%0s] %0s", $time, tag, msg);
        end
    endtask

    always @(posedge clk) cyc <= cyc + 1;

    // ---------------- CPU port monitor ----------------
    always @(posedge clk) begin
        if (rst_n) begin
            if (cpu_req_valid && cpu_req_ready) n_acc = n_acc + 1;
            if (cpu_resp_valid === 1'bx) fail("cpu_port", "X on cpu_resp_valid");
            if (cpu_resp_valid === 1'b1) begin
                n_resp = n_resp + 1;
                if (n_resp > n_acc) fail("cpu_port", "response without a request");
            end
        end
    end

    // ---------------- memory port monitor ----------------
    reg         p_valid, p_ready, p_we;
    reg [31:0]  p_addr;
    reg [127:0] p_wdata;
    initial begin p_valid = 1'b0; p_ready = 1'b0; end

    always @(posedge clk) begin
        if (rst_n) begin
            if (mem_req_valid === 1'bx) fail("mem_port", "X on mem_req_valid");
            if (p_valid && !p_ready) begin
                if (!mem_req_valid)
                    fail("mem_port", "mem_req_valid dropped before ready");
                else if (mem_req_addr !== p_addr || mem_req_we !== p_we ||
                         (p_we && mem_req_wdata !== p_wdata))
                    fail("mem_port", "request payload changed while stalled");
            end
            if (mem_req_valid && (m_req - m_resp) != 0)
                fail("mem_port", "new request while a response is pending");
            if (mem_req_valid && (mem_req_addr[3:0] != 4'h0 || mem_req_addr[31:4] >= LINES))
                fail("mem_port", "misaligned or out-of-range line address");
            if (mem_resp_valid) m_resp = m_resp + 1;
            if (mem_req_valid && mem_req_ready) begin
                m_req = m_req + 1;
                if (mem_req_we) begin
                    if (wb_seen >= n_wb) begin
                        fail("writeback", "unexpected extra write-back");
                        $display("    addr=%h", mem_req_addr);
                    end else if (mem_req_addr !== exp_wb[wb_seen][159:128] ||
                                 mem_req_wdata !== exp_wb[wb_seen][127:0]) begin
                        fail("writeback", "write-back address/data mismatch");
                        $display("    #%0d got %h:%h", wb_seen, mem_req_addr, mem_req_wdata);
                        $display("    #%0d exp %h:%h", wb_seen,
                                 exp_wb[wb_seen][159:128], exp_wb[wb_seen][127:0]);
                    end
                    wb_seen = wb_seen + 1;
                end
            end
        end
        p_valid = mem_req_valid; p_ready = mem_req_ready; p_we = mem_req_we;
        p_addr  = mem_req_addr;  p_wdata = mem_req_wdata;
    end

    // ---------------- watchdog ----------------
    integer timeout_cycles;
    initial begin
        timeout_cycles = 1000000;
        #2;
        repeat (timeout_cycles) @(posedge clk);
        fail("watchdog", "simulation timeout (hang)");
        $display("TEST FAILED: watchdog");
        $finish;
    end

    // ---------------- stimulus ----------------
    integer    seed, max_gap, cfg, i, k, gap, t0, lat, wb0, n_mem_err;
    integer    lat_hit_sum, lat_hit_n, lat_miss_sum, lat_miss_n, lat_dmiss_sum, lat_dmiss_n;
    integer    lat_hit_max, lat_miss_max, lat_dmiss_max, n_reads, n_writes, n_flush;
    reg [3:0]  t_op;
    reg [31:0] t_addr, t_wdata;
    reg [3:0]  t_wstrb;
    reg        e_hit;
    reg [31:0] e_rdata;
    reg        g_hit;
    reg [31:0] g_rdata;

    initial begin
        cpu_req_valid = 1'b0;
        cpu_req_op    = 2'd0;
        cpu_req_addr  = 32'h0;
        cpu_req_wdata = 32'h0;
        cpu_req_wstrb = 4'h0;
        lat_hit_sum = 0;  lat_hit_n = 0;  lat_hit_max = 0;
        lat_miss_sum = 0; lat_miss_n = 0; lat_miss_max = 0;
        lat_dmiss_sum = 0; lat_dmiss_n = 0; lat_dmiss_max = 0;
        n_reads = 0; n_writes = 0; n_flush = 0;

        if (!$value$plusargs("cnt=%s",   f_cnt))   begin $display("missing +cnt");   $finish; end
        if (!$value$plusargs("trace=%s", f_trace)) begin $display("missing +trace"); $finish; end
        if (!$value$plusargs("resp=%s",  f_resp))  begin $display("missing +resp");  $finish; end
        if (!$value$plusargs("wb=%s",    f_wb))    begin $display("missing +wb");    $finish; end
        if (!$value$plusargs("init=%s",  f_init))  begin $display("missing +init");  $finish; end
        if (!$value$plusargs("final=%s", f_final)) begin $display("missing +final"); $finish; end
        if (!$value$plusargs("name=%s",  name)) name = "trace";
        if (!$value$plusargs("seed=%d",  seed)) seed = 1;
        if (!$value$plusargs("max_gap=%d", max_gap)) max_gap = 2;

        $readmemh(f_cnt, exp_cnt);
        n_ops = exp_cnt[0];
        n_wb  = exp_cnt[1];
        timeout_cycles = 300 * n_ops + 20000;
        $readmemh(f_trace, trace, 0, n_ops - 1);
        $readmemh(f_resp, exp_resp, 0, n_ops - 1);
        if (n_wb > 0) $readmemh(f_wb, exp_wb, 0, n_wb - 1);
        $readmemh(f_init, u_mem.mem);
        $readmemh(f_final, exp_mem);

        #1;   // after the memory model's own initial block
        u_mem.seed = seed * 13 + 5;
        if ($value$plusargs("stall_pct=%d", cfg)) u_mem.stall_pct = cfg;
        if ($value$plusargs("max_lat=%d", cfg))   u_mem.max_lat   = cfg;
        $display("tb_cache: %0s ops=%0d writebacks=%0d seed=%0d max_gap=%0d stall_pct=%0d max_lat=%0d",
                 name, n_ops, n_wb, seed, max_gap, u_mem.stall_pct, u_mem.max_lat);

        repeat (4) @(posedge clk);
        rst_n <= 1'b1;
        repeat (2) @(posedge clk);

        for (i = 0; i < n_ops; i = i + 1) begin
            {t_op, t_addr, t_wdata, t_wstrb} = trace[i];
            e_hit   = exp_resp[i][32];
            e_rdata = exp_resp[i][31:0];
            gap = (max_gap > 0) ? ({$random(seed)} % (max_gap + 1)) : 0;
            repeat (gap) @(posedge clk);
            cpu_req_valid <= 1'b1;
            cpu_req_op    <= t_op[1:0];
            cpu_req_addr  <= t_addr;
            cpu_req_wdata <= t_wdata;
            cpu_req_wstrb <= t_wstrb;
            @(posedge clk);
            while (!cpu_req_ready) @(posedge clk);
            t0  = cyc;
            wb0 = wb_seen;
            cpu_req_valid <= 1'b0;
            cpu_req_addr  <= $random(seed);         // garbage while idle
            cpu_req_wdata <= $random(seed);
            @(posedge clk);
            while (cpu_resp_valid !== 1'b1) @(posedge clk);
            g_hit   = cpu_resp_hit;
            g_rdata = cpu_resp_rdata;
            lat     = cyc - t0;

            if (t_op == 4'd2) begin
                n_flush = n_flush + 1;
            end else begin
                if (t_op == 4'd0) n_reads = n_reads + 1;
                else              n_writes = n_writes + 1;
                if (g_hit !== e_hit) begin
                    fail("hit_flag", "hit/miss mismatch");
                    $display("    op#%0d %s addr=%h got hit=%b exp hit=%b", i,
                             (t_op == 4'd0) ? "RD" : "WR", t_addr, g_hit, e_hit);
                end
                if (t_op == 4'd0 && g_rdata !== e_rdata) begin
                    fail("read_data", "read data mismatch");
                    $display("    op#%0d RD addr=%h got=%h exp=%h", i, t_addr, g_rdata, e_rdata);
                end
                if (e_hit) begin
                    lat_hit_sum = lat_hit_sum + lat; lat_hit_n = lat_hit_n + 1;
                    if (lat > lat_hit_max) lat_hit_max = lat;
                end else if (wb_seen == wb0) begin
                    lat_miss_sum = lat_miss_sum + lat; lat_miss_n = lat_miss_n + 1;
                    if (lat > lat_miss_max) lat_miss_max = lat;
                end else begin
                    lat_dmiss_sum = lat_dmiss_sum + lat; lat_dmiss_n = lat_dmiss_n + 1;
                    if (lat > lat_dmiss_max) lat_dmiss_max = lat;
                end
            end
        end

        repeat (10) @(posedge clk);

        // ---------------- end-of-run checks ----------------
        if (n_resp != n_ops) fail("cpu_port", "response count != request count");
        if (wb_seen != n_wb) begin
            fail("writeback", "write-back count mismatch");
            $display("    got=%0d exp=%0d", wb_seen, n_wb);
        end
        if (cnt_hit !== exp_cnt[2] || cnt_miss !== exp_cnt[3] ||
            cnt_evict !== exp_cnt[4] || cnt_writeback !== exp_cnt[5]) begin
            fail("counters", "performance counter mismatch");
            $display("    got hit=%0d miss=%0d evict=%0d wb=%0d", cnt_hit, cnt_miss, cnt_evict, cnt_writeback);
            $display("    exp hit=%0d miss=%0d evict=%0d wb=%0d", exp_cnt[2], exp_cnt[3], exp_cnt[4], exp_cnt[5]);
        end
        n_mem_err = 0;
        for (k = 0; k < LINES; k = k + 1) begin
            if (u_mem.mem[k] !== exp_mem[k]) begin
                n_mem_err = n_mem_err + 1;
                if (n_mem_err <= 3)
                    $display("    line %0d (addr %h) got=%h exp=%h", k, k * 16, u_mem.mem[k], exp_mem[k]);
            end
        end
        if (n_mem_err != 0) begin
            fail("final_mem", "final memory image mismatch");
            $display("    %0d of %0d lines differ", n_mem_err, LINES);
        end
        if ($value$plusargs("dump=%s", f_dump)) $writememh(f_dump, u_mem.mem);

        $display("STATS %0s ops=%0d reads=%0d writes=%0d flushes=%0d hits=%0d misses=%0d evictions=%0d writebacks=%0d cycles=%0d hit_lat=%0.2f/%0d miss_lat=%0.2f/%0d dirty_miss_lat=%0.2f/%0d",
                 name, n_ops, n_reads, n_writes, n_flush, cnt_hit, cnt_miss, cnt_evict, cnt_writeback, cyc,
                 (lat_hit_n   > 0) ? 1.0 * lat_hit_sum   / lat_hit_n   : 0.0, lat_hit_max,
                 (lat_miss_n  > 0) ? 1.0 * lat_miss_sum  / lat_miss_n  : 0.0, lat_miss_max,
                 (lat_dmiss_n > 0) ? 1.0 * lat_dmiss_sum / lat_dmiss_n : 0.0, lat_dmiss_max);

        if (errors == 0) $display("ALL TESTS PASSED");
        else             $display("TEST FAILED: %0d check failures", errors);
        $finish;
    end

endmodule
