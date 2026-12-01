# Arguments are data, including paths containing whitespace or Tcl punctuation.
if {$argc != 4} {
    puts stderr "ERROR: expected port, target UID, bitstream, and device"
    exit 1
}
lassign $argv port uid bitfile device_name
set failed [catch {
    if {![file isfile $bitfile]} {error "Bitstream does not exist: $bitfile"}
    if {![regexp -nocase {^(xcku[0-9a-z]+)_([0-9]+)$} $device_name unused part index]} {
        error "Invalid XCKU device name: $device_name"
    }
    puts "MINIDAQ_STAGE connecting XSDB to hardware server localhost:$port"
    flush stdout
    connect -url "tcp:127.0.0.1:$port"
    puts "MINIDAQ_STAGE selecting JTAG adapter $uid / $device_name"
    flush stdout
    set matches {}
    foreach target [targets -target-properties] {
        # Select the physical FPGA debug target, excluding its debug hub/CPUs.
        if {![dict exists $target jtag_cable_serial] ||
            ![dict exists $target jtag_device_index] ||
            ![dict exists $target jtag_device_ctx]} {continue}
        if {[dict get $target level] == 0 &&
            [dict get $target jtag_cable_serial] eq $uid &&
            [string equal -nocase [dict get $target name] $part] &&
            [dict get $target jtag_device_index] == $index} {
            lappend matches $target
        }
    }
    if {[llength $matches] != 1} {
        error "Expected one $device_name FPGA on UID $uid; found [llength $matches]"
    }
    set selected [lindex $matches 0]
    targets [dict get $selected target_id]
    set jtag_matches {}
    foreach target [jtag targets -target-properties] {
        if {[dict get $target target_ctx] eq [dict get $selected jtag_device_ctx]} {
            lappend jtag_matches $target
        }
    }
    if {[llength $jtag_matches] != 1} {error "Cannot resolve the selected FPGA's JTAG node"}
    jtag targets [dict get [lindex $jtag_matches 0] node_id]
    jtag frequency 15000000
    puts "MINIDAQ_STAGE programming MiniDAQ FPGA with XSDB"
    flush stdout
    fpga -file $bitfile
    puts "MINIDAQ_STAGE verifying FPGA configuration status"
    flush stdout
    set state [fpga -state]
    if {$state ne "FPGA is configured"} {error "FPGA configuration verification failed: $state"}
} problem]
catch {disconnect}
if {$failed} {
    puts stderr "ERROR: MiniDAQ XSDB programming failed: $problem"
    exit 1
}
puts "MINIDAQ_PROGRAM_SUCCESS"
exit 0
