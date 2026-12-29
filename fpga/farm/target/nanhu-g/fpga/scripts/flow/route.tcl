route_design -directive Explore -tns_cleanup
write_checkpoint -force ${dcp_dir}/route.dcp
report_route_status -file ${impl_rpt_dir}/post_route_status.rpt
report_timing_summary -file ${impl_rpt_dir}/post_route_timing.rpt -delay_type min_max -report_unconstrained -check_timing_verbose -max_paths 50
report_utilization -file ${impl_rpt_dir}/post_route_util.rpt
report_drc -file ${impl_rpt_dir}/post_route_drc.rpt
report_bus_skew -file ${impl_rpt_dir}/post_route_skew.rpt
report_cdc -file ${impl_rpt_dir}/post_route_cdc.rpt
report_clock_interaction -file ${impl_rpt_dir}/post_route_clocks.rpt
