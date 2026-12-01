"""Verify target filtering, selection and background process lifecycle."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import json
from pathlib import Path
import tempfile
import shutil
import subprocess
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PyQt5 import QtCore, QtGui, QtWidgets

from openWindow import StartQT5
from jtag_target_selector import JtagTargetSelector
from vivado_programmer import VivadoTools, parse_jtag_scan, scan_jtag_targets


class JtagTargetSelectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.widget = JtagTargetSelector(version_callback=lambda: '2024.1', log_dir=self.root / 'logs')
        self.addCleanup(self.widget.close)
        self.tools = VivadoTools(Path('/unused/vivado'), Path('/unused/hw_server'))

    def wait_until(self, predicate):
        deadline = time.monotonic() + 3
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.002)
        self.assertTrue(predicate())

    def start_stub(self, result, *, code=0, delay=.15):
        helper = self.root / 'vivado_programmer.py'
        helper.write_text(
            f'import time\ntime.sleep({delay!r})\n'
            f'print({"MINIDAQ_SCAN_RESULT " + json.dumps(result)!r}, flush=True)\n'
            f'raise SystemExit({code})\n'
        )
        with patch('jtag_target_selector.find_vivado_tools', return_value=self.tools), patch(
            'jtag_target_selector.__file__', str(self.root / 'jtag_target_selector.py')
        ):
            self.assertTrue(self.widget.scan())

    def test_background_scan_keeps_event_loop_responsive_and_filters_other_fpgas(self):
        self.start_stub({'targets': [
            {'uid': 'other', 'device': 'xc7k325t_0'},
            {'uid': 'minidaq', 'device': 'xcku035_0'},
        ]})
        self.assertTrue(self.widget.is_scanning())
        tick = []
        QtCore.QTimer.singleShot(0, lambda: tick.append(True))
        self.wait_until(lambda: bool(tick))
        self.wait_until(lambda: not self.widget.is_scanning())
        self.assertEqual(self.widget.combo.count(), 1)
        self.assertEqual(self.widget.selected_target(), {'uid': 'minidaq', 'device': 'xcku035_0'})
        self.assertFalse(self.widget.combo.isEditable())

    def test_multiple_boards_require_selection_and_restore_saved_device(self):
        result = {'targets': [
            {'uid': 'board-a', 'device': 'xcku035_0'},
            {'uid': 'board-b', 'device': 'xcku040_1'},
        ]}
        self.widget.apply_results(result)
        self.assertIsNone(self.widget.selected_target())
        self.widget.combo.setCurrentIndex(1)
        self.assertEqual(self.widget.selected_target()['uid'], 'board-b')
        self.widget.apply_results(result)
        self.assertEqual(self.widget.selected_target()['device'], 'xcku040_1')
        self.widget.apply_results({'targets': []})
        self.assertIsNone(self.widget.selected_target())

    def test_scan_failure_removes_previous_target(self):
        self.widget.apply_results({'targets': [{'uid': 'old', 'device': 'xcku035_0'}]})
        self.start_stub({'targets': []}, code=1)
        self.wait_until(lambda: not self.widget.is_scanning())
        self.assertIsNone(self.widget.selected_target())
        self.assertIn('failed', self.widget.combo.placeholderText())

    def test_window_close_cancels_scan_and_waits_for_cleanup(self):
        self.start_stub({'targets': []}, delay=5)
        window = SimpleNamespace(
            ui=SimpleNamespace(tab_express_inst=SimpleNamespace(jtag_targets=self.widget)), close=Mock(),
        )
        event = QtGui.QCloseEvent()
        with patch('openWindow.QtWidgets.QMessageBox.question', return_value=QtWidgets.QMessageBox.Yes):
            StartQT5.closeEvent(window, event)
        self.assertFalse(event.isAccepted())
        self.wait_until(lambda: not self.widget.is_scanning() and window.close.called)
        self.assertIn('cancelled', self.widget.combo.placeholderText())

    def test_parser_accepts_xcku_and_keeps_per_adapter_errors(self):
        def record(kind, uid, value):
            return f'MINIDAQ_SCAN_{kind} {uid.encode().hex()} {value.encode().hex()}'
        result = parse_jtag_scan('\n'.join([
            record('DEVICE', 'a', 'xc7k325t_0'),
            record('DEVICE', 'b', 'xcku035_0'),
            record('DEVICE', 'b', 'xcku035_0'),
            record('ERROR', 'c', 'Target locked'),
            'MINIDAQ_SCAN_DEVICE invalid hex',
        ]))
        self.assertEqual(result['targets'], [{'uid': 'b', 'device': 'xcku035_0'}])
        self.assertEqual(result['errors'], ['c: Target locked'])

    def test_scanner_executes_read_only_tcl_and_cleans_up_its_server(self):
        server, child = Mock(pid=100), Mock(pid=101)
        child.poll.return_value = 0

        def finished(**_kwargs):
            (self.root / 'jtag_scan.log').write_text(
                'MINIDAQ_SCAN_DEVICE ' + b'minidaq'.hex() + ' ' + b'xcku035_0'.hex() + '\n')
            return 0

        child.wait.side_effect = finished
        with patch('vivado_programmer._unused_local_port', return_value=45678), patch(
            'vivado_programmer._server_ready', return_value=True
        ), patch('vivado_programmer.subprocess.Popen', side_effect=[server, child]) as spawn, patch(
            'vivado_programmer._stop_process_group'
        ) as stop:
            result = scan_jtag_targets(tools=self.tools, work_dir=self.root)
        argv = spawn.call_args_list[1].args[0]
        self.assertTrue(any(arg.endswith('scan_minidaq_targets.tcl') for arg in argv))
        self.assertFalse(any(arg.endswith('program_minidaq.tcl') for arg in argv))
        self.assertEqual(result['targets'][0]['device'], 'xcku035_0')
        stop.assert_called_once_with(server)

    def test_scanner_prefers_xsdb_without_starting_full_vivado(self):
        xsdb = self.root / 'bin' / 'xsdb'
        xsdb.parent.mkdir()
        xsdb.write_text('#!/bin/sh\n')
        xsdb.chmod(0o755)
        tools = VivadoTools(xsdb.with_name('vivado'), xsdb.with_name('hw_server'))
        server, child = Mock(pid=100), Mock(pid=101)
        child.wait.return_value = child.poll.return_value = 0
        with patch('vivado_programmer._unused_local_port', return_value=45678), patch(
            'vivado_programmer._server_ready', return_value=True
        ), patch('vivado_programmer.subprocess.Popen', side_effect=[server, child]) as spawn, patch(
            'vivado_programmer._stop_process_group'
        ):
            scan_jtag_targets(tools=tools, work_dir=self.root)
        argv = spawn.call_args_list[1].args[0]
        self.assertEqual(argv[0], str(xsdb))
        self.assertTrue(argv[1].endswith('scan_minidaq_targets_xsdb.tcl'))
        self.assertNotIn('-mode', argv)

    @unittest.skipUnless(shutil.which('tclsh'), 'tclsh is unavailable')
    def test_xsdb_script_identifies_physical_xcku_devices_and_chain_positions(self):
        harness = self.root / 'xsdb_stub.tcl'
        harness.write_text('''
proc connect {args} {}
proc disconnect {} {}
proc jtag {args} {
    return {
        {level 0 jtag_cable_serial empty name cable state {error board power off}}
        {level 1 jtag_cable_serial other name xc7k325t target_ctx jsn-other-43651093-0}
        {level 1 jtag_cable_serial first name xcku035 target_ctx jsn-first-13823093-0}
        {level 1 jtag_cable_serial second name xcku040 target_ctx jsn-second-13824093-2}
        {level 2 jtag_cable_serial first name xcku035 target_ctx nested-debug}
        {level 1 jtag_cable_serial unknown name xcku035 target_ctx opaque-context}
    }
}
source $::env(TEST_SCAN_TCL)
''')
        script = Path(__file__).with_name('scan_minidaq_targets_xsdb.tcl')
        result = subprocess.run([shutil.which('tclsh'), str(harness), '3121'],
                                capture_output=True, text=True,
                                env={**os.environ, 'TEST_SCAN_TCL': str(script)})
        self.assertEqual(result.returncode, 0, result.stderr)
        found = parse_jtag_scan(result.stdout)
        self.assertEqual(found['targets'], [
            {'uid': 'first', 'device': 'xcku035_0'},
            {'uid': 'second', 'device': 'xcku040_2'},
        ])
        self.assertEqual(len(found['errors']), 2)


if __name__ == '__main__':
    unittest.main()
