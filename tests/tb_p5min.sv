`timescale 1ns/1ps
module tb_p5min;
    reg clk = 0;
    always #2 clk = ~clk;
    reg rst = 1;

    reg  [31:0] s_ecam_awaddr = 0, s_ecam_wdata = 0, s_ecam_araddr = 0;
    reg  [2:0]  s_ecam_awprot = 0, s_ecam_arprot = 0;
    reg  [3:0]  s_ecam_wstrb = 4'hf;
    reg         s_ecam_awvalid = 0, s_ecam_wvalid = 0, s_ecam_bready = 1;
    reg         s_ecam_arvalid = 0, s_ecam_rready = 1;
    wire        s_ecam_awready, s_ecam_wready, s_ecam_bvalid, s_ecam_arready, s_ecam_rvalid;
    wire [1:0]  s_ecam_bresp, s_ecam_rresp;
    wire [31:0] s_ecam_rdata;

    wire [31:0] m_sh_araddr;
    wire [2:0]  m_sh_arprot;
    wire        m_sh_arvalid, m_sh_rready;
    reg         m_sh_arready = 1, m_sh_rvalid = 0;
    reg  [31:0] m_sh_rdata = 32'h1234_5678;
    reg  [1:0]  m_sh_rresp = 0;
    integer     shadow_reads = 0;

    wire [31:0] m_sh_awaddr, m_sh_wdata;
    wire [2:0]  m_sh_awprot;
    wire [3:0]  m_sh_wstrb;
    wire        m_sh_awvalid, m_sh_wvalid, m_sh_bready;

    reg  [31:0] s_mbx_awaddr = 0, s_mbx_wdata = 0, s_mbx_araddr = 0;
    reg  [2:0]  s_mbx_awprot = 0, s_mbx_arprot = 0;
    reg  [3:0]  s_mbx_wstrb = 4'hf;
    reg         s_mbx_awvalid = 0, s_mbx_wvalid = 0, s_mbx_bready = 1;
    reg         s_mbx_arvalid = 0, s_mbx_rready = 1;
    wire        s_mbx_awready, s_mbx_wready, s_mbx_bvalid, s_mbx_arready, s_mbx_rvalid;
    wire [1:0]  s_mbx_bresp, s_mbx_rresp;
    wire [31:0] s_mbx_rdata;

    reg  [63:0] s_mmio_awaddr = 0, s_mmio_araddr = 0;
    reg  [127:0] s_mmio_wdata = 0;
    reg  [15:0] s_mmio_wstrb = 0;
    reg         s_mmio_awvalid = 0, s_mmio_wvalid = 0, s_mmio_wlast = 1, s_mmio_bready = 1;
    reg         s_mmio_arvalid = 0, s_mmio_rready = 1;
    wire        s_mmio_awready, s_mmio_wready, s_mmio_bvalid, s_mmio_arready, s_mmio_rvalid, s_mmio_rlast;
    wire [1:0]  s_mmio_bresp, s_mmio_rresp;
    wire [127:0] s_mmio_rdata;

    wire [511:0] c2h_tdata;
    wire [63:0]  c2h_tkeep;
    wire         c2h_tlast, c2h_tvalid, interrupt_out;
    reg          c2h_tready = 1;

    integer pkt_count = 0;
    integer ecam_b_count = 0;
    reg [1:0] last_ecam_bresp = 2'b11;
    reg [511:0] last_pkt = 0;
    reg [63:0]  last_tkeep = 0;
    reg         last_tlast = 0;

    virtual_pcie_switch_proxy dut (
        .clk(clk), .rst(rst),
        .s_ecam_axi_awaddr(s_ecam_awaddr), .s_ecam_axi_awprot(s_ecam_awprot),
        .s_ecam_axi_awvalid(s_ecam_awvalid), .s_ecam_axi_awready(s_ecam_awready),
        .s_ecam_axi_wdata(s_ecam_wdata), .s_ecam_axi_wstrb(s_ecam_wstrb),
        .s_ecam_axi_wvalid(s_ecam_wvalid), .s_ecam_axi_wready(s_ecam_wready),
        .s_ecam_axi_bresp(s_ecam_bresp), .s_ecam_axi_bvalid(s_ecam_bvalid), .s_ecam_axi_bready(s_ecam_bready),
        .s_ecam_axi_araddr(s_ecam_araddr), .s_ecam_axi_arprot(s_ecam_arprot),
        .s_ecam_axi_arvalid(s_ecam_arvalid), .s_ecam_axi_arready(s_ecam_arready),
        .s_ecam_axi_rdata(s_ecam_rdata), .s_ecam_axi_rresp(s_ecam_rresp),
        .s_ecam_axi_rvalid(s_ecam_rvalid), .s_ecam_axi_rready(s_ecam_rready),
        .m_ecam_shadow_axi_araddr(m_sh_araddr), .m_ecam_shadow_axi_arprot(m_sh_arprot),
        .m_ecam_shadow_axi_arvalid(m_sh_arvalid), .m_ecam_shadow_axi_arready(m_sh_arready),
        .m_ecam_shadow_axi_rdata(m_sh_rdata), .m_ecam_shadow_axi_rresp(m_sh_rresp),
        .m_ecam_shadow_axi_rvalid(m_sh_rvalid), .m_ecam_shadow_axi_rready(m_sh_rready),
        .m_ecam_shadow_axi_awaddr(m_sh_awaddr), .m_ecam_shadow_axi_awprot(m_sh_awprot),
        .m_ecam_shadow_axi_awvalid(m_sh_awvalid), .m_ecam_shadow_axi_awready(1'b1),
        .m_ecam_shadow_axi_wdata(m_sh_wdata), .m_ecam_shadow_axi_wstrb(m_sh_wstrb),
        .m_ecam_shadow_axi_wvalid(m_sh_wvalid), .m_ecam_shadow_axi_wready(1'b1),
        .m_ecam_shadow_axi_bresp(2'b00), .m_ecam_shadow_axi_bvalid(1'b0), .m_ecam_shadow_axi_bready(m_sh_bready),
        .s_mbx_axi_awaddr(s_mbx_awaddr), .s_mbx_axi_awprot(s_mbx_awprot),
        .s_mbx_axi_awvalid(s_mbx_awvalid), .s_mbx_axi_awready(s_mbx_awready),
        .s_mbx_axi_wdata(s_mbx_wdata), .s_mbx_axi_wstrb(s_mbx_wstrb),
        .s_mbx_axi_wvalid(s_mbx_wvalid), .s_mbx_axi_wready(s_mbx_wready),
        .s_mbx_axi_bresp(s_mbx_bresp), .s_mbx_axi_bvalid(s_mbx_bvalid), .s_mbx_axi_bready(s_mbx_bready),
        .s_mbx_axi_araddr(s_mbx_araddr), .s_mbx_axi_arprot(s_mbx_arprot),
        .s_mbx_axi_arvalid(s_mbx_arvalid), .s_mbx_axi_arready(s_mbx_arready),
        .s_mbx_axi_rdata(s_mbx_rdata), .s_mbx_axi_rresp(s_mbx_rresp),
        .s_mbx_axi_rvalid(s_mbx_rvalid), .s_mbx_axi_rready(s_mbx_rready),
        .s_mmio_axi_awaddr(s_mmio_awaddr), .s_mmio_axi_awlen(8'd0), .s_mmio_axi_awsize(3'd2),
        .s_mmio_axi_awburst(2'd1), .s_mmio_axi_awcache(4'd0), .s_mmio_axi_awlock(1'b0),
        .s_mmio_axi_awprot(3'd0), .s_mmio_axi_awqos(4'd0),
        .s_mmio_axi_awvalid(s_mmio_awvalid), .s_mmio_axi_awready(s_mmio_awready),
        .s_mmio_axi_wdata(s_mmio_wdata), .s_mmio_axi_wstrb(s_mmio_wstrb), .s_mmio_axi_wlast(s_mmio_wlast),
        .s_mmio_axi_wvalid(s_mmio_wvalid), .s_mmio_axi_wready(s_mmio_wready),
        .s_mmio_axi_bresp(s_mmio_bresp), .s_mmio_axi_bvalid(s_mmio_bvalid), .s_mmio_axi_bready(s_mmio_bready),
        .s_mmio_axi_araddr(s_mmio_araddr), .s_mmio_axi_arlen(8'd0), .s_mmio_axi_arsize(3'd2),
        .s_mmio_axi_arburst(2'd1), .s_mmio_axi_arcache(4'd0), .s_mmio_axi_arlock(1'b0),
        .s_mmio_axi_arprot(3'd0), .s_mmio_axi_arqos(4'd0),
        .s_mmio_axi_arvalid(s_mmio_arvalid), .s_mmio_axi_arready(s_mmio_arready),
        .s_mmio_axi_rdata(s_mmio_rdata), .s_mmio_axi_rresp(s_mmio_rresp),
        .s_mmio_axi_rlast(s_mmio_rlast), .s_mmio_axi_rvalid(s_mmio_rvalid), .s_mmio_axi_rready(s_mmio_rready),
        .m_axis_c2h_tdata(c2h_tdata), .m_axis_c2h_tkeep(c2h_tkeep),
        .m_axis_c2h_tlast(c2h_tlast), .m_axis_c2h_tvalid(c2h_tvalid), .m_axis_c2h_tready(c2h_tready),
        .interrupt_out(interrupt_out)
    );

    // Watchdog so simulation can never hang
    initial begin
        #20000;
        $display("FAIL WATCHDOG TIMEOUT");
        $fatal;
    end

    always @(posedge clk) begin
        if (rst) begin
            m_sh_rvalid <= 0;
        end else begin
            if (m_sh_arvalid && m_sh_arready) begin
                shadow_reads <= shadow_reads + 1;
                m_sh_rvalid <= 1;
            end else if (m_sh_rvalid && m_sh_rready) begin
                m_sh_rvalid <= 0;
            end
            if (c2h_tvalid && c2h_tready) begin
                pkt_count <= pkt_count + 1;
                last_pkt <= c2h_tdata;
                last_tkeep <= c2h_tkeep;
                last_tlast <= c2h_tlast;
            end
            if (s_ecam_bvalid && s_ecam_bready) begin
                ecam_b_count <= ecam_b_count + 1;
                last_ecam_bresp <= s_ecam_bresp;
            end
        end
    end

    task mbx_read(input [31:0] addr, output [31:0] val);
    begin
        @(negedge clk);
        s_mbx_araddr = addr; s_mbx_arvalid = 1;
        @(posedge clk);
        while (!s_mbx_arready) @(posedge clk);
        @(negedge clk); s_mbx_arvalid = 0;
        @(posedge clk);
        while (!s_mbx_rvalid) @(posedge clk);
        val = s_mbx_rdata;
    end
    endtask

    task mbx_write(input [31:0] addr, input [31:0] val);
        reg aw_done, w_done;
    begin
        aw_done = 0; w_done = 0;
        @(negedge clk);
        s_mbx_awaddr = addr; s_mbx_awvalid = 1;
        s_mbx_wdata = val; s_mbx_wvalid = 1; s_mbx_wstrb = 4'hf;
        while (!aw_done || !w_done) begin
            @(posedge clk);
            if (!aw_done && s_mbx_awready) aw_done = 1;
            if (!w_done && s_mbx_wready) w_done = 1;
            @(negedge clk);
            if (aw_done) s_mbx_awvalid = 0;
            if (w_done) s_mbx_wvalid = 0;
        end
        @(posedge clk);
        while (!s_mbx_bvalid) @(posedge clk);
    end
    endtask

    task ecam_read(input [31:0] addr, output [31:0] val, output [1:0] resp);
    begin
        @(negedge clk);
        s_ecam_araddr = addr; s_ecam_arvalid = 1;
        @(posedge clk);
        while (!s_ecam_arready) @(posedge clk);
        @(negedge clk); s_ecam_arvalid = 0;
        @(posedge clk);
        while (!s_ecam_rvalid) @(posedge clk);
        val = s_ecam_rdata; resp = s_ecam_rresp;
    end
    endtask

    task ecam_write_issue(input [31:0] addr, input [31:0] val);
        reg aw_done, w_done;
    begin
        aw_done = 0; w_done = 0;
        @(negedge clk);
        s_ecam_awaddr = addr; s_ecam_awvalid = 1;
        s_ecam_wdata = val; s_ecam_wvalid = 1; s_ecam_wstrb = 4'hf;
        while (!aw_done || !w_done) begin
            @(posedge clk);
            if (!aw_done && s_ecam_awready) aw_done = 1;
            if (!w_done && s_ecam_wready) w_done = 1;
            @(negedge clk);
            if (aw_done) s_ecam_awvalid = 0;
            if (w_done) s_ecam_wvalid = 0;
        end
    end
    endtask

    reg [31:0] v;
    reg [1:0]  r;
    reg [31:0] seq;
    integer cyc;

    initial begin
        repeat(5) @(posedge clk);
        @(negedge clk); rst = 0;
        repeat(3) @(posedge clk);

        $display("Step 1: sig/CLOSED/idle");
        mbx_read(32'h54c, v); if (v !== 32'h53434d31) begin $display("FAIL sig %h", v); $fatal; end
        mbx_read(32'h548, v); if (v !== 32'd0) begin $display("FAIL mode0 %h", v); $fatal; end
        mbx_read(32'h550, v); if (v !== 32'd1) begin $display("FAIL idle0 %h", v); $fatal; end
        if (s_ecam_arready || s_ecam_awready || s_mmio_arready || s_mmio_awready) begin
            $display("FAIL closed ready"); $fatal;
        end

        $display("Step 2: RUN blocked without proxy_ctrl");
        mbx_write(32'h548, 32'd1);
        mbx_read(32'h548, v); if (v !== 32'd0) begin $display("FAIL run_without_ready %h", v); $fatal; end

        $display("Step 3: empty_boot mode=2");
        mbx_write(32'h548, 32'd2);
        mbx_read(32'h548, v); if (v !== 32'd2) begin $display("FAIL empty_mode %h", v); $fatal; end
        ecam_read(32'h60000000, v, r);
        if (v !== 32'hffff_ffff || r !== 2'b00) begin $display("FAIL empty_rd0 %h %h", v, r); $fatal; end
        ecam_read(32'h60030000, v, r);
        if (v !== 32'hffff_ffff || r !== 2'b00) begin $display("FAIL empty_rd1 %h %h", v, r); $fatal; end
        ecam_write_issue(32'h60000004, 32'hdeadbeef);
        @(posedge clk);
        while (!s_ecam_bvalid) @(posedge clk);
        if (s_ecam_bresp !== 2'b00) begin $display("FAIL empty_wr resp %h", s_ecam_bresp); $fatal; end
        repeat(2) @(posedge clk);
        if (pkt_count !== 0 || shadow_reads !== 0) begin
            $display("FAIL empty_side_effects pkts=%0d sh=%0d", pkt_count, shadow_reads); $fatal;
        end
        mbx_write(32'h548, 32'd0);
        mbx_read(32'h548, v); if (v !== 32'd0) begin $display("FAIL empty_to_closed %h", v); $fatal; end

        $display("Step 4: RUN mode=1 shadow + CFG write + ACK");
        mbx_write(32'h030, 32'd3);
        mbx_write(32'h548, 32'd1);
        mbx_read(32'h548, v); if (v !== 32'd1) begin $display("FAIL run_mode %h", v); $fatal; end
        ecam_read(32'h60000000, v, r);
        if (v !== 32'h1234_5678 || r !== 2'b00 || shadow_reads !== 1) begin
            $display("FAIL run_shadow_rd %h %h sh=%0d", v, r, shadow_reads); $fatal;
        end
        ecam_write_issue(32'h60000004, 32'h00000006);
        cyc = 0;
        while (pkt_count == 0 && cyc < 50) begin @(posedge clk); cyc = cyc + 1; end
        if (pkt_count !== 1) begin $display("FAIL cfg_pkt"); $fatal; end
        if (last_tkeep !== 64'h0000_0000_ffff_ffff || !last_tlast) begin
            $display("FAIL tkeep=%h tlast=%b", last_tkeep, last_tlast); $fatal;
        end
        if (last_pkt[31:0] !== 32'h5844_504b || last_pkt[63:32] !== 32'd1 || last_pkt[127:96] !== 32'd32) begin
            $display("FAIL pkt hdr %h", last_pkt[127:0]); $fatal;
        end
        seq = last_pkt[159:128];
        if (seq !== 32'd1) begin $display("FAIL seq=%0d", seq); $fatal; end
        mbx_write(32'h010, seq + 1);
        repeat(4) @(posedge clk);
        if (ecam_b_count !== 1) begin $display("FAIL wrong_ack_completed bcnt=%0d", ecam_b_count); $fatal; end
        mbx_write(32'h010, seq);
        cyc = 0;
        while (ecam_b_count < 2 && cyc < 20) begin @(posedge clk); cyc = cyc + 1; end
        if (ecam_b_count !== 2 || last_ecam_bresp !== 2'b00) begin $display("FAIL cfg_bresp bcnt=%0d resp=%h", ecam_b_count, last_ecam_bresp); $fatal; end
        repeat(2) @(posedge clk);

        $display("Step 5: return to CLOSED");
        mbx_write(32'h548, 32'd0);
        mbx_read(32'h548, v); if (v !== 32'd0) begin $display("FAIL run_to_closed %h", v); $fatal; end
        mbx_read(32'h550, v); if (v !== 32'd1) begin $display("FAIL idle_end %h", v); $fatal; end

        $display("P5-MIN RTL PASS: sig=53434d31 CLOSED empty_boot(0xFFFFFFFF/OKAY/0pkts) RUN(shadow+32B_CFG+ACK seq=%0d) CLOSED", seq);
        $finish;
    end
endmodule
