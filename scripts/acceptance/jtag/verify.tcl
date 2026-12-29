connect -url tcp:127.0.0.1:3121
set p [jtag targets -target-properties -filter {jtag_cable_serial == "210017614868A" && level == 1}]
puts $p
if {[llength $p]!=1} {error "chain count"}
set chip [lindex $p 0]
if {[dict get $chip idcode] ne "14b79093" || [dict get $chip name] ne "xcvu37p" || [dict get $chip irlen]!=18} {error "ID mismatch"}
disconnect
puts P5_ID_OK
exit
