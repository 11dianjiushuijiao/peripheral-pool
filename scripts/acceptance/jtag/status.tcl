open_hw_manager
connect_hw_server -url localhost:3121
set m [get_hw_targets -quiet */Digilent/210017614868A]
if {[llength $m]!=1} {error "Cable mismatch"}
set target [lindex $m 0]
current_hw_target $target
open_hw_target $target
set devs [get_hw_devices -quiet -of_objects $target]
if {[llength $devs]!=1 || [lindex $devs 0] ne "xcvu37p_0"} {error "device mismatch"}
set dev [lindex $devs 0]
current_hw_device $dev
if {[catch {refresh_hw_device -update_hw_probes false $dev} msg]} {puts "refresh $msg"}
foreach p [lsort [list_property $dev]] {
 if {[regexp -nocase {REGISTER\.(CONFIG_STATUS|BOOT_STATUS|WBSTAR|USR_ACCESS|IDCODE)|PROGRAM.IS_DONE|DONE|EOS} $p]} {puts "READBACK $p = [get_property $p $dev]"}
}
close_hw_target $target
disconnect_hw_server
close_hw_manager
