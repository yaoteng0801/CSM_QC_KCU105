# Arguments are data, including paths containing whitespace or Tcl punctuation.
if {$argc != 5} {
    puts stderr "ERROR: expected port, target UID, bitstream, optional probes path, and device"
    exit 1
}
lassign $argv port uid bitfile probes device_name
set failed [catch {
    puts "MINIDAQ_STAGE opening hardware manager"
    flush stdout
    open_hw_manager
    puts "MINIDAQ_STAGE connecting to hardware server localhost:$port"
    flush stdout
    connect_hw_server -url "localhost:$port" -allow_non_jtag
    puts "MINIDAQ_STAGE selecting JTAG adapter $uid"
    flush stdout
    set targets [get_hw_targets "*/$uid"]
    if {[llength $targets] != 1} {
        error "Expected one JTAG target for UID $uid; found [llength $targets]"
    }
    current_hw_target [lindex $targets 0]
    set_property PARAM.FREQUENCY 15000000 [lindex $targets 0]
    open_hw_target
    set devices [get_hw_devices $device_name]
    if {[llength $devices] != 1} {
        error "Expected one $device_name device; found [llength $devices]"
    }
    set device [lindex $devices 0]
    current_hw_device $device
    set_property PROGRAM.FILE $bitfile $device
    if {$probes ne "" && [file isfile $probes]} {
        set_property PROBES.FILE $probes $device
        set_property FULL_PROBES.FILE $probes $device
    }
    puts "MINIDAQ_STAGE programming MiniDAQ FPGA"
    flush stdout
    program_hw_devices $device
    puts "MINIDAQ_STAGE refreshing FPGA status"
    flush stdout
    refresh_hw_device $device
} problem]
catch {disconnect_hw_server}
catch {close_hw_manager}
if {$failed} {
    puts stderr "ERROR: MiniDAQ programming failed: $problem"
    exit 1
}
puts "MINIDAQ_PROGRAM_SUCCESS"
exit 0
