# XSDB reads the hardware server's JTAG inventory without loading Hardware Manager.
proc scan_record {kind uid value} {
    binary scan [encoding convertto utf-8 $uid] H* uid_hex
    binary scan [encoding convertto utf-8 $value] H* value_hex
    puts "MINIDAQ_SCAN_$kind $uid_hex $value_hex"
    flush stdout
}
lassign $argv port
set failed [catch {
    connect -url "tcp:127.0.0.1:$port"
    foreach target [jtag targets -target-properties] {
        if {![dict exists $target jtag_cable_serial]} {continue}
        set uid [dict get $target jtag_cable_serial]
        if {[dict get $target level] == 0} {
            if {[dict exists $target state] && [dict get $target state] ne ""} {
                scan_record ERROR $uid [dict get $target state]
            }
            continue
        }
        # Ignore nested debug hubs and scan physical XCKU devices only.
        set name [dict get $target name]
        if {[dict get $target level] != 1 || ![string match -nocase xcku* $name]} {continue}
        set context [dict get $target target_ctx]
        if {![regexp -- {-[0-9a-fA-F]{8}-([0-9]+)$} $context unused index]} {
            scan_record ERROR $uid "Cannot determine JTAG chain position for $name"
            continue
        }
        scan_record DEVICE $uid "${name}_${index}"
    }
} problem]
catch {disconnect}
if {$failed} {
    puts stderr "ERROR: XSDB JTAG discovery failed: $problem"
    exit 1
}
exit 0
