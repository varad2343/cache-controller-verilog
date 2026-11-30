// -----------------------------------------------------------------------------
// mem_model.v
// Behavioural line-wide main memory (LINES x 128 bit) for the cache testbench.
//
// * mem_req_ready is low with probability stall_pct (%) each cycle and is
//   always low while a request is being served (one outstanding request).
// * The response (read data or write acknowledge) is a one-cycle
//   resp_valid pulse 1 + 0..max_lat cycles after the request handshake.
// * Contents are preloaded by the testbench with $readmemh and compared at
//   the end of the run.
// -----------------------------------------------------------------------------
`timescale 1ns/1ps
module mem_model #(
    parameter LINES = 4096
)(
    input              clk,
    input              rst_n,
    input              req_valid,
    output reg         req_ready,
    input              req_we,
    input      [31:0]  req_addr,
    input      [127:0] req_wdata,
    output reg         resp_valid,
    output reg [127:0] resp_rdata
);

    reg [127:0] mem [0:LINES-1];

    integer     seed, stall_pct, max_lat;
    integer     wait_cnt;
    integer     n_reads, n_writes;
    reg         busy;
    reg         q_we;
    reg [31:0]  q_addr;
    reg [127:0] q_wdata;

    initial begin
        seed      = 1;
        stall_pct = 30;
        max_lat   = 6;
        n_reads   = 0;
        n_writes  = 0;
        busy      = 1'b0;
        wait_cnt  = 0;
    end

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            req_ready  <= 1'b0;
            resp_valid <= 1'b0;
            resp_rdata <= 128'h0;
            busy        = 1'b0;
        end else begin
            resp_valid <= 1'b0;
            if (req_valid && req_ready) begin
                busy     = 1'b1;
                q_we     = req_we;
                q_addr   = req_addr;
                q_wdata  = req_wdata;
                wait_cnt = {$random(seed)} % (max_lat + 1);
            end else if (busy) begin
                if (wait_cnt == 0) begin
                    if (q_we) begin
                        mem[q_addr[31:4]] = q_wdata;
                        n_writes = n_writes + 1;
                    end else begin
                        resp_rdata <= mem[q_addr[31:4]];
                        n_reads = n_reads + 1;
                    end
                    resp_valid <= 1'b1;
                    busy        = 1'b0;
                end else begin
                    wait_cnt = wait_cnt - 1;
                end
            end
            req_ready <= !busy && (({$random(seed)} % 100) >= stall_pct);
        end
    end

endmodule
