from pathlib import Path
import subprocess
f=Path('farm/shell/nm37_vu37p/fpga')
rtl=f/'sources/hdl/recorder/virtual_pcie_switch_proxy.v'
s=Path('../P4-20261226/build/d1.v').read_text()
r=subprocess.run(['patch','--silent','--output=-',str(Path('../P4-20261226/build/d1.v').resolve())],input=Path('../D3-20261225/offline/drain/switch.patch').read_text(),text=True,capture_output=True,check=True)
s=r.stdout
s=s[:s.index('    input wire gate_arm')]+s[s.index('    input  wire         clk,'):]
idle=s[s.index('wire core_idle='):s.index('wire stream_empty=')]
idle=idle[:idle.index('!mbx_aw_pending')]+'!intx_level;\n'
s=s[:s.index('// Single clock,')]+idle+"""// Local admission only. No claim about downstream PCIe completion.
reg [1:0] mode;
wire empty_boot=mode==2;
wire accepting=mode==1;
wire completing=accepting;
wire requests=s_ecam_axi_awvalid||s_ecam_axi_wvalid||s_ecam_axi_arvalid||
              s_mmio_axi_awvalid||s_mmio_axi_wvalid||s_mmio_axi_arvalid;
always @(posedge clk) begin
 if(rst)mode<=0;
 else if(mbx_aw_pending && mbx_w_pending && !s_mbx_axi_bvalid &&
         mbx_awaddr_hold[11:0]==12'h548 && mbx_wstrb_hold==4'hf && core_idle && !requests)begin
   case(mbx_wdata_hold)
    0:mode<=0;
    1:if(mode==0 && proxy_ctrl[1:0]==3)mode<=1;
    2:if(mode==0)mode<=2;
    default:;
   endcase
 end
end

"""+s[s.index('assign interrupt_out ='):]
for k in ('aw','w','ar'):
 i=s.index('assign s_ecam_axi_'+k+'ready'); j=s.index(';',i)
 s=s[:i]+s[i:j].replace('accepting','(accepting || empty_boot)')+s[j:]
s=s.replace('if (proxy_ctrl[PROXY_CTRL_ECAM_SHADOW_READY] &&','if (!empty_boot && proxy_ctrl[PROXY_CTRL_ECAM_SHADOW_READY] &&').replace('if (ecam_bdf_supported(ecam_bdf(ecam_awaddr_hold))) begin','if (!empty_boot && ecam_bdf_supported(ecam_bdf(ecam_awaddr_hold))) begin')
s=s.replace("12'h010: mbx_read32 = mbx_ack;", """12'h010: mbx_read32 = mbx_ack;
        12'h548: mbx_read32 = {30'b0,mode};
        12'h54c: mbx_read32 = 32'h53434d31;
        12'h550: mbx_read32 = {31'b0,core_idle && !requests};""")
s=s.replace("parameter MMIO_SIZE = 32'h1000_0000","parameter MMIO_SIZE = 32'h0100_0000")
assert all(t in s for t in ['ack_commit','cfg_transferred','next_seq','empty_boot',"64'h0000_0000_ffff_ffff"])
assert 'gate_' not in s
rtl.write_text(s)
t=f/'scripts/xiangshan.tcl'
s=t.read_text().replace('-range 0x10000000 -offset 0x50000000','-range 0x01000000 -offset 0x50000000')
t.write_text(s)
