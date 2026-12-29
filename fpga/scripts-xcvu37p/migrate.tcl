set_param general.maxThreads 8
set part xcvu37p-fsvh2892-2L-e
set src [file normalize ../P5-min-20261226/farm/fpga/vivado_out/target_nanhu-g_proto_nm37_vu37p/dcp/route_opt.dcp]
set root [file normalize farm/fpga/vivado_out/target_nanhu-g_proto_nm37_vu37p]
set d $root/dcp
set r $root/impl_rpt/post_route_opt
open_checkpoint -part $part $src
puts "P5 MIGRATION ACTUAL PART [get_property PART [current_design]]"
if {![string equal -nocase [get_property PART [current_design]] $part]} {error "part mismatch"}
report_route_status -file ${r}_status.rpt
set f [open ${r}_status.rpt]
set route [read $f]
close $f
puts $route
if {![regexp {fully routed nets\.+\s*:\s*1331994\s*:} $route] || ![regexp {nets with routing errors\.+\s*:\s*0\s*:} $route]} {error "route not preserved"}
puts "P5 MIGRATION ROUTED"
source final.tcl
