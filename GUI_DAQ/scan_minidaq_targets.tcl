# Read device identities only. This script never programs or resets an FPGA.
proc scan_record {kind uid value} {
    binary scan [encoding convertto utf-8 $uid] H* uid_hex
    binary scan [encoding convertto utf-8 $value] H* value_hex
    puts "MINIDAQ_SCAN_$kind $uid_hex $value_hex"
    flush stdout
}
lassign $argv port
set failed [catch {
    open_hw_manager
    connect_hw_server -url "localhost:$port" -allow_non_jtag
    foreach target [get_hw_targets] {
        set uid [lindex [split $target /] end]
        set target_failed [catch {
            current_hw_target $target
            open_hw_target
            foreach device [get_hw_devices] {
                scan_record DEVICE $uid $device
            }
        } problem]
        catch {close_hw_target}
        if {$target_failed} {scan_record ERROR $uid $problem}
    }
} problem]
catch {disconnect_hw_server}
catch {close_hw_manager}
if {$failed} {
    puts stderr "ERROR: JTAG discovery failed: $problem"
    exit 1
}
exit 0
