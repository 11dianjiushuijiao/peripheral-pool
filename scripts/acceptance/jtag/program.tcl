set image [file normalize ../../farm/fpga/vivado_out/target_nanhu-g_proto_nm37_vu37p/system.bit]
proc guard {} {
    global image
    if {[file exists /sys/module/xdma] || [llength [glob -nocomplain /sys/bus/pci/devices/0000:3b:*]]} {error "Endpoint or XDMA present"}
    if {[exec cat /sys/bus/pci/devices/0000:3a:00.0/current_link_width] ne "0"} {error "Port not down"}
    if {[file exists started.txt]} {error "Prior attempt: no retry"}
    if {[lindex [exec sha256sum $image] 0] ne "9580cc4a583f12b5520a5a62faf6169d74aacc977222709ed4cfb0c105fe8071"} {error "Image mismatch"}
}
guard
open_hw_manager
connect_hw_server -url localhost:3121
set m [get_hw_targets -quiet */Digilent/210017614868A]
if {[llength $m]!=1} {error "Cable missing or ambiguous"}
set target [lindex $m 0]
current_hw_target $target
set_property PARAM.FREQUENCY 10000000 $target
open_hw_target $target
set devs [get_hw_devices -quiet -of_objects $target]
puts "P5 cable=$target devices=$devs"
if {[llength $devs]!=1 || [lindex $devs 0] ne "xcvu37p_0"} {error "Wrong device"}
set dev [lindex $devs 0]
current_hw_device $dev
set_property PROBES.FILE {} $dev
set_property FULL_PROBES.FILE {} $dev
set_property PROGRAM.FILE $image $dev
guard
set f [open started.txt {WRONLY CREAT EXCL}]
puts $f "[clock seconds] $target $dev $image"
close $f
program_hw_devices $dev
set f [open completed.txt {WRONLY CREAT EXCL}]
puts $f "[clock seconds] $target $dev program_hw_devices returned"
close $f
puts "P5_1B_PROGRAMMED"
close_hw_target $target
disconnect_hw_server
close_hw_manager
exit
