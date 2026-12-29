set p5_dir [file normalize [file dirname [info script]]]
set actual [get_property PART [current_design]]
if {![string equal -nocase $actual xcvu37p-fsvh2892-2L-e]} {error "Wrong implemented part $actual"}
puts "P5 FINAL PART $actual"
write_checkpoint -force $d/route_opt.dcp
report_route_status -file ${r}_status.rpt
report_timing_summary -file ${r}_timing.rpt -delay_type min_max -max_paths 50 -report_unconstrained -check_timing_verbose
report_drc -file ${r}_drc.rpt
report_bus_skew -file ${r}_skew.rpt
report_utilization -file ${r}_util.rpt
report_cdc -file ${r}_cdc.rpt
report_clock_interaction -file ${r}_clocks.rpt
report_power -file ${r}_power.rpt
if {[catch {exec python3 $p5_dir/signoff.py} summary]} {puts $summary; error "P5 SIGNOFF FAILED"}
puts "P5 SIGNOFF $summary"
foreach delay {max min} {
    if {[llength [get_timing_paths -quiet -delay_type $delay -slack_lesser_than 0]]} {error "Negative slack: $delay"}
}
write_bitstream $root/system.bit
set digest [lindex [exec sha256sum $root/system.bit] 0]
puts [exec python3 $p5_dir/check_image.py $root/system.bit $digest]
set fd [open $root/system.bit.sha256 w]
puts $fd "$digest  system.bit"
close $fd
puts "P5 IMAGE VERIFIED $digest"
