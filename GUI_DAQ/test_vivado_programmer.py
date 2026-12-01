"""Check tool discovery, paths, and Tcl failures without accessing JTAG."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from vivado_programmer import (
    VivadoTools, find_vivado_tools, program, resolve_bitstream,
    connected_digilent_uids, validate_jtag_uid, _local_server_filter, _run_xsdb, require_xsdb,
)


class VivadoProgrammerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def executable(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!/bin/sh\nexit 0\n')
        path.chmod(0o755)
        return path

    def programming_tools(self, folder='tools'):
        executable = self.executable(self.root / folder / 'bin/vivado')
        server = self.executable(executable.with_name('hw_server'))
        self.executable(executable.with_name('xsdb'))
        return VivadoTools(executable, server)

    def test_missing_xsdb_fails_before_starting_server(self):
        tools = self.programming_tools()
        tools.executable.with_name('xsdb').unlink()
        with patch('vivado_programmer.subprocess.Popen') as spawn:
            with self.assertRaisesRegex(FileNotFoundError, 'XSDB is required'):
                program(tools=tools, bitstream=Path('/tmp/test.bit'), probes=None,
                        uid='1234', port=3121, work_dir=self.root)
            spawn.assert_not_called()

    def test_missing_lab_version_falls_back_to_full_vivado(self):
        base = self.root / 'Vivado'
        executable = self.executable(base / '2024.1/bin/vivado')
        server = self.executable(executable.with_name('hw_server'))
        with patch('vivado_programmer.shutil.which', return_value=None):
            tools = find_vivado_tools('2019.2', roots=[base])
        self.assertEqual(tools, VivadoTools(executable, server))
        self.assertEqual(tools.version, '2024.1')

    def test_legacy_basename_selects_newer_implementation_and_explicit_path_is_respected(self):
        gui = self.root / 'phase2_MiniDAQ/GUI_DAQ'
        gui.mkdir(parents=True)
        build = self.root / 'firm_MiniDAQ'
        build.mkdir()
        old = build / 'design.bit'
        old.touch()
        os.utime(old, (10, 10))
        latest = build / 'firm_MiniDAQ.runs/impl_1/design.bit'
        latest.parent.mkdir(parents=True)
        latest.touch()
        self.assertEqual(resolve_bitstream(gui, 'design'), latest)
        self.assertEqual(resolve_bitstream(gui, old), old)
        with self.assertRaisesRegex(FileNotFoundError, 'not found'):
            resolve_bitstream(gui, self.root / 'missing/design.bit')

    def test_existing_server_is_reused_and_paths_are_arguments(self):
        tools = self.programming_tools('tools with spaces')
        bitfile = self.root / 'bit with spaces.bit'
        with patch('vivado_programmer._server_ready', return_value=True), patch(
            'vivado_programmer._local_server_filter', return_value='1234'
        ), patch(
            'vivado_programmer._run_xsdb', return_value=0
        ) as run, patch('vivado_programmer.subprocess.Popen') as spawn, patch('vivado_programmer.os.killpg') as kill:
            self.assertEqual(program(tools=tools, bitstream=bitfile, probes=None,
                                     uid='1234', port=3121, work_dir=self.root), 0)
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], str(tools.executable.with_name('xsdb')))
        self.assertTrue(argv[1].endswith('program_minidaq_xsdb.tcl'))
        self.assertEqual(argv[-2], str(bitfile))
        spawn.assert_not_called()
        kill.assert_not_called()

    def test_failed_program_cleans_up_only_the_server_it_started(self):
        tools = self.programming_tools()
        server = Mock(pid=12345)
        with patch('vivado_programmer._server_ready', side_effect=[False, True]), patch(
            'vivado_programmer.subprocess.Popen', return_value=server
        ), patch('vivado_programmer._run_xsdb', return_value=1), patch(
            'vivado_programmer.os.killpg'
        ) as kill:
            result = program(tools=tools, bitstream=Path('/tmp/test.bit'), probes=None,
                             uid='1234', port=3121, work_dir=self.root)
        self.assertEqual(result, 1)
        self.assertEqual(kill.call_args.args[0], 12345)
        server.wait.assert_called_once()

    def test_absent_digilent_uid_is_rejected_before_vivado(self):
        usb = self.root / 'usb'
        for serial in ('210299A573C5', '210299BBA3B2'):
            device = usb / serial
            device.mkdir(parents=True)
            (device / 'manufacturer').write_text('Digilent\n')
            (device / 'serial').write_text(serial + '\n')
        connected = connected_digilent_uids(usb)
        self.assertEqual(connected, ['210299A573C5', '210299BBA3B2'])
        with self.assertRaisesRegex(ValueError, '210299BBA354 is not connected'):
            validate_jtag_uid('210299BBA354', connected)
        validate_jtag_uid('210299A573C5', connected)

    def test_incompatible_server_filter_uses_private_port_without_stopping_existing_server(self):
        proc = self.root / 'proc' / '42'
        proc.mkdir(parents=True)
        (proc / 'cmdline').write_bytes(b'/tools/hw_server\0-s\0tcp::3121\0-e\0set jtag-port-filter 210299BBA354\0')
        self.assertEqual(_local_server_filter(3121, proc.parent), '210299BBA354')
        for fields in (
            [b'/tools/hw_server', b'-s', b'tcp::3121', b'-e',
             b'set', b'jtag-port-filter', b'210299BBA354'],
            [b'/bin/bash', b'/tools/hw_server', b'-s', b'tcp::3121', b'-e',
             b'set jtag-port-filter 210299BBA354'],
        ):
            (proc / 'cmdline').write_bytes(b'\0'.join(fields + [b'']))
            self.assertEqual(_local_server_filter(3121, proc.parent), '210299BBA354')
        tools = self.programming_tools()
        child = Mock(pid=12345)
        with patch('vivado_programmer._server_ready', side_effect=[True, True]), patch(
            'vivado_programmer._local_server_filter', return_value='210299BBA354'
        ), patch('vivado_programmer._unused_local_port', return_value=43210), patch(
            'vivado_programmer.subprocess.Popen', return_value=child
        ) as spawn, patch('vivado_programmer._run_xsdb', return_value=0) as run, patch(
            'vivado_programmer.os.killpg'
        ) as kill:
            program(tools=tools, bitstream=Path('/tmp/test.bit'), probes=None,
                    uid='210299BBA3B2', port=3121, work_dir=self.root)
        self.assertIn('tcp::43210', spawn.call_args.args[0])
        self.assertEqual(run.call_args.args[0][-4:-2], ['43210', '210299BBA3B2'])
        self.assertEqual(kill.call_args.args[0], 12345)

    def test_xsdb_timeout_terminates_only_its_own_process_group(self):
        child = Mock(pid=12345)
        child.wait.side_effect = [subprocess.TimeoutExpired('xsdb', 120), 0]
        with patch('vivado_programmer.subprocess.Popen', return_value=child), patch(
            'vivado_programmer.os.killpg'
        ) as kill, self.assertRaisesRegex(TimeoutError, '120 seconds'):
            _run_xsdb(['/tools/xsdb'], cwd=self.root, timeout_s=120)
        self.assertEqual(kill.call_args.args[0], 12345)

    def test_xsdb_batch_launch_never_inherits_gui_terminal_input(self):
        child = Mock()
        child.wait.return_value = 0
        with patch('vivado_programmer.subprocess.Popen', return_value=child) as spawn:
            self.assertEqual(_run_xsdb(['/tools/xsdb', 'program.tcl'],
                                       cwd=self.root, timeout_s=120), 0)
        self.assertEqual(spawn.call_args.kwargs['stdin'], subprocess.DEVNULL)
        self.assertTrue(spawn.call_args.kwargs['start_new_session'])

    @unittest.skipUnless(shutil.which('tclsh'), 'tclsh is unavailable')
    def test_xsdb_selects_exact_device_and_checks_configuration(self):
        harness = self.root / 'stub_xsdb.tcl'
        harness.write_text('''
proc connect {args} {}
proc disconnect {} {}
proc targets {args} {
    if {$args ne "-target-properties"} {puts "SELECT_DEBUG:$args"; return}
    set selected [dict create level 0 target_id 7 name xcku035 jtag_cable_serial 1234 jtag_device_index 1 jtag_device_ctx chosen]
    set other [dict replace $selected target_id 3 jtag_cable_serial 9999]
    set first [dict replace $selected target_id 4 jtag_device_index 0]
    set hub [dict replace $selected target_id 8 level 1 name {Legacy Debug Hub}]
    set result [list $other $first $hub]
    if {$::env(TEST_CASE) ne "missing"} {lappend result $selected}
    if {$::env(TEST_CASE) eq "duplicate"} {lappend result $selected}
    return $result
}
proc jtag {command args} {
    if {$command eq "targets" && $args eq "-target-properties"} {
        return [list [dict create target_ctx other node_id 9] [dict create target_ctx chosen node_id 10]]
    }
    puts "JTAG:$command $args"
}
proc fpga {args} {
    puts "FPGA:$args"
    if {$args eq "-state"} {
        if {$::env(TEST_CASE) eq "unconfigured"} {return "FPGA is not configured"}
        return "FPGA is configured"
    }
    if {$::env(TEST_CASE) eq "failure"} {error "simulated JTAG failure"}
    puts "BITFILE:[lindex $args 1]"
}
source $::env(TEST_PROGRAM_TCL)
''')
        bitfile = self.root / 'bit $literal [brackets].bit'
        bitfile.touch()
        for case in ('success', 'failure', 'unconfigured', 'missing', 'duplicate'):
            with self.subTest(case=case):
                result = subprocess.run(
                    [shutil.which('tclsh'), str(harness), '3121', '1234', str(bitfile), 'xcku035_1'],
                    capture_output=True, text=True,
                    env={**os.environ, 'TEST_PROGRAM_TCL': str(Path(__file__).with_name('program_minidaq_xsdb.tcl')),
                         'TEST_CASE': case},
                )
                self.assertEqual(result.returncode, 0 if case == 'success' else 1, result.stderr)
                self.assertEqual('MINIDAQ_PROGRAM_SUCCESS' in result.stdout, case == 'success')
                if case in ('missing', 'duplicate'):
                    self.assertNotIn('FPGA:', result.stdout)
                else:
                    self.assertIn('SELECT_DEBUG:7', result.stdout)
                    self.assertIn('JTAG:targets 10', result.stdout)
                    self.assertIn('JTAG:frequency 15000000', result.stdout)
                if case == 'success':
                    self.assertIn('BITFILE:' + str(bitfile), result.stdout)

    @unittest.skipUnless(shutil.which('tclsh'), 'tclsh is unavailable')
    def test_tcl_passes_literal_paths_and_returns_failure_on_program_error(self):
        harness = self.root / 'stub_hardware.tcl'
        harness.write_text('''
proc open_hw_manager {} {}
proc connect_hw_server {args} {}
proc get_hw_targets {args} {return target}
proc current_hw_target {args} {}
proc open_hw_target {} {}
proc get_hw_devices {args} {return device}
proc current_hw_device {args} {}
proc set_property {key value device} {puts "PROPERTY:$key=$value"}
proc program_hw_devices {device} {
    if {$::env(TEST_FAIL_PROGRAM) == "1"} {error "simulated JTAG failure"}
}
proc refresh_hw_device {args} {}
proc disconnect_hw_server {} {}
proc close_hw_manager {} {}
source $::env(TEST_PROGRAM_TCL)
''')
        script = Path(__file__).with_name('program_minidaq.tcl')
        bitfile = self.root / 'bit $literal [brackets].bit'
        for fail in ('0', '1'):
            with self.subTest(fail=fail):
                result = subprocess.run(
                    [shutil.which('tclsh'), str(harness), '3121', '1234', str(bitfile), '', 'xcku035_0'],
                    capture_output=True, text=True,
                    env={**os.environ, 'TEST_PROGRAM_TCL': str(script), 'TEST_FAIL_PROGRAM': fail},
                )
                self.assertIn('PROPERTY:PROGRAM.FILE=' + str(bitfile), result.stdout)
                self.assertEqual(result.returncode, int(fail))
                self.assertEqual('MINIDAQ_PROGRAM_SUCCESS' in result.stdout, fail == '0')


if __name__ == '__main__':
    unittest.main()
