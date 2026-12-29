proc violations {label} {
    global r
    set paths [get_timing_paths -quiet -delay_type max -slack_lesser_than 0 -max_paths 5000 -nworst 1]
    set f [open ${r}_${label}_paths.rpt w]
    puts $f "slack_ns\tsource\tdestination"
    set reset 0
    set w 0
    set t 0
    foreach p $paths {
        set s [get_property SLACK $p]
        set a [get_property STARTPOINT_PIN $p]
        set b [get_property ENDPOINT_PIN $p]
        if {[string match */user_reset_reg/C $a]} {incr reset}
        puts $f "$s\t$a\t$b"
        set w [expr {min($w,$s)}]
        set t [expr {$t+$s}]
    }
    close $f
    puts "P5 $label: sampled=[llength $paths] WNS=$w sum=$t original_reset=$reset"
    flush stdout
    return $reset
}
proc try_phys {args} {
    puts "P5 phys_opt_design $args"
    if {[catch {phys_opt_design {*}$args} reason]} {
        puts "P5 unsupported or failed: $reason"
        return 0
    }
    return 1
}
if {[llength $cell] != 1 || [llength $q] != 1 || [llength $resetnet] != 1} {error "reset driver ambiguity"}
puts "P5 before: [get_property FLAT_PIN_COUNT $resetnet] pins"
set had [violations before]
if {$had > 0} {
    set remaining $had
    if {[try_phys -directive AggressiveFanoutOpt]} {
        set remaining [violations fanout]
    }
    set net [get_nets -of_objects [get_pins xiangshan_i/xdma_ep/inst/pcie4c_ip_i/inst/user_reset_reg/Q]]
    puts "P5 after fanout: [get_property FLAT_PIN_COUNT $net] pins"
    if {$remaining > 0 && [get_property FLAT_PIN_COUNT $net] > 500} {
        if {[try_phys -force_replication_on_nets $net]} {
            violations replicate
        }
    }
}
if {[llength [get_timing_paths -quiet -slack_lesser_than 0]]} {
    if {![try_phys -directive AggressiveExplore]} {phys_opt_design}
}
violations explore
if {[llength [get_timing_paths -quiet -slack_lesser_than 0]] ||
    [llength [get_nets -quiet -hier -filter {ROUTE_STATUS == PARTIAL || ROUTE_STATUS == UNROUTED}]]} {
    puts "P5 incremental route"
    route_design -eco
}
write_checkpoint -force $d/route_opt.dcp
report_route_status -file ${r}_status.rpt
report_timing_summary -file ${r}_timing.rpt -delay_type min_max -report_unconstrained -check_timing_verbose -max_paths 50
violations final
report_drc -file ${r}_drc.rpt
report_bus_skew -file ${r}_skew.rpt
report_utilization -file ${r}_util.rpt
report_cdc -file ${r}_cdc.rpt
report_clock_interaction -file ${r}_clocks.rpt
puts "P5 REPORTS COMPLETE"
if {[catch {exec python3 signoff.py} summary]} {
    puts "P5 not approved by report checks; bitstream skipped: $summary"
} else {
    puts "P5 $summary"
    if {[llength [get_timing_paths -quiet -delay_type max -slack_lesser_than 0]] || [llength [get_timing_paths -quiet -delay_type min -slack_lesser_than 0]]} {error "negative slack"}
    write_bitstream $root/system.bit
    puts "P5 BIT COMPLETE"
}
