set_param general.maxThreads 8
set root [file normalize farm/fpga/vivado_out/target_nanhu-g_proto_nm37_vu37p]
set d "$root/dcp"
set r "$root/impl_rpt/post_route_opt"
puts [help phys_opt_design]
puts [help route_design]
open_checkpoint $d/route.dcp
set cell [get_cells xiangshan_i/xdma_ep/inst/pcie4c_ip_i/inst/user_reset_reg]
set q [get_pins -of_objects $cell -filter {REF_PIN_NAME == Q}]
set resetnet [get_nets -of_objects $q]
puts "P5 reset $q $resetnet"
report_property $cell
report_property $resetnet
while {![file exists opt_ready.tcl]} {after 2000}
source opt_ready.tcl
