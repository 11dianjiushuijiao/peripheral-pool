connect -url tcp:127.0.0.1:3121
set p [jtag targets -target-properties -filter {jtag_cable_serial == "210017614868A" && level <= 1}]
puts "CURRENT $p"
disconnect
exit
