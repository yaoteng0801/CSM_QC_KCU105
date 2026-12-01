"""Express integration uses real widgets and mocked hardware/task execution."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PyQt5 import QtWidgets

from MiniDAQ_reg import MiniDAQ_reg
from SequentialWorker import SequentialManager
from tab_capture import tab_capture
from tab_express import tab_express
from tab_lpgbt import tab_lpgbt
from tab_mezz import tab_mezz
from tab_monitor import tab_monitor
from mezz_yaml import save_mezz_yaml


class ExpressSetupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        settings = str(self.directory / 'capture.ini')
        for context in (
            patch('tab_express.SETTINGS_FILE', settings),
            patch('tab_capture.SETTINGS_FILE', settings),
            patch('tab_mezz.CAPTURE_SETTINGS_FILE', settings),
            patch('tab_capture.pcapy.findalldevs', return_value=['test0']),
        ):
            context.start()
            self.addCleanup(context.stop)
        self.hosts = [QtWidgets.QWidget() for _ in range(5)]
        self.addCleanup(self.close_widgets)
        self.eth = Mock()
        self.eth.request.side_effect = AssertionError('Unexpected hardware transaction')
        self.lpgbt = tab_lpgbt(self.hosts[0], self.eth)
        self.mezz = tab_mezz(self.hosts[1], self.eth)
        self.monitor = tab_monitor(self.hosts[2], self.eth)
        self.capture = tab_capture(self.hosts[3])
        self.capture.set_combined_monitor(self.monitor)
        self.monitor.mezz.combined_monitor = self.monitor
        self.monitor.csm.combined_monitor = self.monitor
        self.express = tab_express(
            self.hosts[4], self.eth,
            ethernet_device_callback=lambda: 'test0',
            lpgbt_tab=self.lpgbt, mezz_tab=self.mezz,
            sca_tab=self.monitor.mezz, csm_tab=self.monitor.csm,
            auto_scan=False,
        )
        self.capture.set_run_context_callbacks(
            test_chamber_1_callback=self.express.test_chamber_1_text,
            test_chamber_2_callback=self.express.test_chamber_2_text,
        )
        self.express.add_chamber_name_listener(self.capture.set_testing_chamber_display)

    def close_widgets(self):
        for controller in (getattr(self, 'monitor', None),):
            if controller is None:
                continue
            for owner in (controller.mezz, controller.csm):
                dialog = getattr(owner, '_live_selector_dialog', None)
                if dialog is not None:
                    dialog.close()
        for host in self.hosts:
            host.close()
        self.app.processEvents()

    def test_selection_threshold_yaml_and_progress_share_existing_controllers(self):
        self.express.csm_checkbox_list[1][3].setChecked(False)
        self.assertFalse(self.mezz.csm_checkbox_list[1][3].isChecked())
        self.assertEqual(self.mezz.CSM_list[1].TDC_enable[0][3], '0')
        self.mezz.set_checkbox_state(1, 3, True)
        self.assertTrue(self.express.csm_checkbox_list[1][3].isChecked())
        self.express.spin_asd_threshold_mv.setValue(-40)
        self.assertEqual(self.mezz.asd_main_thr_value(), 108)
        self.mezz.set_asd_main_thr(114)
        self.assertEqual(self.express.spin_asd_threshold_mv.value(), -28)
        path = str(self.directory / 'custom.yml')
        self.express.spec_file_box.setText(path)
        self.express.use_spec.setChecked(True)
        self.assertEqual(self.mezz.spec_file_box.text(), path)
        self.assertTrue(self.mezz.use_spec.isChecked())
        self.lpgbt.update_progress(1, 42)
        self.assertEqual(self.express.progress_bar_1.value(), 42)
        self.mezz.set_indicator_state_by_index(1, 3, 0, 'TDC_status', 'ok')
        self.assertIn('green', self.express.csm_indicator_list[1][3][0].styleSheet())
        self.eth.request.assert_not_called()

    def test_chamber_names_reach_capture_metadata_and_manual_selection_survives(self):
        self.express.test_chamber_1.setText('eos4c06')
        self.express.test_chamber_2.setText('eos6c08')
        self.express._on_testing_chamber_changed()
        self.assertEqual(self.capture.lab_test_chamber_1.text(), 'eos4c06')
        self.assertEqual(self.capture.test_chamber_2_text(), 'eos6c08')
        self.express.mezz_selection_method.setCurrentText('Manual')
        self.mezz.set_checkbox_state(0, 2, False)
        self.express.select_mezzanine()
        self.assertFalse(self.mezz.csm_checkbox_list[0][2].isChecked())
        self.eth.request.assert_not_called()

    def test_fpga_selection_is_independent_of_lpgbt_configuration_selection(self):
        for checkbox in self.express.lpgbt_checkbox_list:
            checkbox.setChecked(False)
        self.express.csm0_box.setChecked(False)
        self.express.csm1_box.setChecked(True)
        self.assertEqual(self.express._build_csm_tasks_selected(), [])
        self.assertEqual(self.express._selected_csm_indices_for_programming(), [1])
        with patch.object(self.express, 'read_fpga_id', return_value=True) as read_id, patch.object(
            self.express, 'load_fpga_bit', return_value=True
        ) as program:
            self.express.CSM_bit()
        self.assertEqual(read_id.call_args.kwargs['which_csm'], 1)
        program.assert_called_once_with(which_csm=1)
        self.eth.request.assert_not_called()

    def test_blank_chambers_preserve_detected_selection_before_scan(self):
        self.express.test_chamber_1.clear()
        self.express.test_chamber_2.clear()
        self.express.mezz_selection_method.setCurrentText('Chamber-depend')
        for csm in range(2):
            for mezz in range(20):
                self.mezz.set_checkbox_state(csm, mezz, csm == 0 and mezz < 4)
        self.express.settings.setValue('run/chamber_1_mezz_num', 19)
        self.express.select_mezzanine()
        self.assertEqual(self.mezz.selected_mezz_indices(), [(0, i) for i in range(4)])
        self.assertIsNone(self.express.settings.value('run/chamber_1_mezz_num'))
        self.eth.request.assert_not_called()

    def test_auto_scan_accepts_four_detected_boards_and_empty_slots(self):
        self.express.mezz_selection_method.setCurrentText('Auto')
        self.express.select_mezzanine()
        for mezz in range(20):
            self.mezz.set_checkbox_state(1, mezz, False)
        detected = format(0xFADEC001, '032b')[::-1]

        def read_id(_ir, tdc, which_csm):
            self.assertEqual(which_csm, 0)
            return detected if tdc in self.mezz.CSM_list[0].TDC_list[:4] else '0' * 32

        with patch.object(self.mezz, '_prepare_mezz_scan', return_value=True), patch.object(
            self.mezz, 'Mezz_enable'
        ), patch.object(self.mezz, 'config_single', side_effect=read_id), patch.object(
            self.mezz, '_prompt_rescan_failed_mezz'
        ) as prompt:
            self.assertTrue(self.mezz.mezz_scan())
        self.assertEqual(self.mezz.selected_mezz_indices(), [(0, i) for i in range(4)])
        self.assertEqual(self.mezz._last_mezz_scan_failed_checked, list(range(4, 20)))
        prompt.assert_not_called()
        self.eth.request.assert_not_called()

    def test_empty_selection_stops_full_setup_at_scan(self):
        for csm in range(2):
            for mezz in range(20):
                self.mezz.set_checkbox_state(csm, mezz, False)
        self.express._vivado_process = None
        self.express._vivado_status_ok = True
        self.express._minidaq_restore_status = True
        self.express._vivado_finished_at = time.time() - 10
        with patch('tab_express.SequentialManager') as manager:
            self.express._wait_for_vivado_then_run_full_setup()
        tasks = dict(manager.call_args.args[0])
        self.assertFalse(tasks['tab_express: mezz_scan']())
        self.eth.request.assert_not_called()

    def test_manual_scan_still_flags_missing_requested_board(self):
        self.mezz.set_scan_selection_method('manual')
        for csm in range(2):
            for mezz in range(20):
                self.mezz.set_checkbox_state(csm, mezz, csm == 0 and mezz == 0)
        with patch.object(self.mezz, '_prepare_mezz_scan', return_value=True), patch.object(
            self.mezz, 'Mezz_enable'
        ), patch.object(self.mezz, 'config_single', return_value='0' * 32), patch.object(
            self.mezz, '_prompt_rescan_failed_mezz', return_value='stop'
        ) as prompt:
            self.assertFalse(self.mezz.mezz_scan())
        prompt.assert_called_once_with([0], timeout_sec=10)
        self.eth.request.assert_not_called()

    def test_full_setup_task_order_waits_for_success_and_restored_parameters(self):
        express = self.express
        express._vivado_process = None
        express._vivado_status_ok = True
        express._minidaq_restore_status = True
        express._vivado_finished_at = time.time() - 10
        express._full_setup_selected_csms = (0,)
        express._full_setup_selected_lpgbts = (0, 1)
        with patch('tab_express.SequentialManager') as manager:
            express._wait_for_vivado_then_run_full_setup()
            tasks = manager.call_args.args[0]
        names = [name for name, _function in tasks]
        for first, second in (
            ('lpgbt_csm0_master', 'read_fpga_id_and_load_CSM_bit'),
            ('read_fpga_id_and_load_CSM_bit', 'mezz_scan'),
            ('write_ASD_all', 'switch_off_TDC_input'),
            ('switch_off_TDC_input', 'FPGA_reset'),
            ('FPGA_reset', 'DLINE_mode'),
            ('DLINE_mode', 'TDC_input'),
        ):
            self.assertLess(names.index('tab_express: ' + first), names.index('tab_express: ' + second))
        express._vivado_status_ok = False
        with patch('tab_express.SequentialManager') as manager:
            express._wait_for_vivado_then_run_full_setup()
            manager.assert_not_called()
        self.eth.request.assert_not_called()

    def test_yaml_round_trip_and_default_parameters_preserve_acquisition_defaults(self):
        path = self.directory / 'settings.yml'
        save_mezz_yaml(path, self.mezz.CSM_list)
        self.mezz.set_asd_main_thr(108)
        self.assertTrue(self.mezz.apply_settings_from_file(path, force=True))
        self.assertEqual(self.mezz.asd_main_thr_value(), 114)
        model = MiniDAQ_reg(self.directory / 'parameters.ini', load_saved=False)
        values = {name: value for _address, name, _width, value in model.register_table}
        self.assertEqual(values['window_cycles'], 20)
        self.assertEqual(values['hit_interval'], 40000)
        model.set_named_value('run_enable', 1)
        self.assertTrue(model.save_parameters())
        self.assertTrue(model.load_parameters())
        values = {name: value for _address, name, _width, value in model.register_table}
        self.assertEqual(values['run_enable'], 0)
        self.eth.request.assert_not_called()

    def test_live_monitor_selectors_open_without_starting_measurements(self):
        self.express._open_live_sca_monitor()
        self.monitor.csm.open_live_selector()
        self.assertIsNotNone(self.monitor.mezz._live_selector_dialog)
        self.assertIsNotNone(self.monitor.csm._live_selector_dialog)
        self.assertIsNone(self.monitor.mezz._live_selector_dialog._live_controller)
        self.assertIsNone(self.monitor.csm._live_selector_dialog._live_controller)
        self.eth.request.assert_not_called()

    def test_sequential_setup_stops_after_first_failed_step(self):
        calls = []
        manager = SequentialManager([
            ('start', lambda: calls.append('start')),
            ('fail', lambda: False),
            ('must not run', lambda: calls.append('late')),
        ], delay_ms=0)
        manager.main_run()
        deadline = time.monotonic() + 1
        while manager.running and time.monotonic() < deadline:
            self.app.processEvents()
        self.assertFalse(manager.running)
        self.assertEqual(calls, ['start'])
        self.assertFalse(manager.results['fail'])

    def test_vivado_launch_uses_resolved_tools_and_preserves_exit_status(self):
        from vivado_programmer import VivadoTools
        self.express.jtag_targets.apply_results({'targets': [
            {'uid': '210299BBA3B2', 'device': 'xcku035_0'},
        ]})
        bitfile = self.directory / 'firmware with spaces.bit'
        bitfile.touch()
        tools = VivadoTools(Path('/hdd/Xilinx/Vivado/2024.1/bin/vivado'),
                            Path('/hdd/Xilinx/Vivado/2024.1/bin/hw_server'))
        with patch('tab_express.find_vivado_tools', return_value=tools), patch(
            'tab_express.resolve_bitstream', return_value=bitfile
        ), patch('tab_express.validate_jtag_uid'), patch(
            'tab_express.require_xsdb', return_value=tools.executable.with_name('xsdb')
        ), patch(
            'tab_express.__file__', str(self.directory / 'tab_express.py')
        ), patch(
            'tab_express.subprocess.Popen'
        ) as spawn, patch('tab_express.QtCore.QTimer.singleShot'):
            self.assertEqual(self.express.load_vivado(), 0)
        argv = spawn.call_args.args[0]
        self.assertIn('vivado_programmer.py', argv[1])
        self.assertIn(str(bitfile), argv)
        self.assertEqual(argv[argv.index('--uid') + 1], '210299BBA3B2')
        self.assertEqual(argv[argv.index('--device') + 1], 'xcku035_0')
        self.assertNotIn('bash', argv)
        self.assertEqual(self.express.vivado_ver.text(), '2024.1')
        self.express._vivado_log_handle.close()

    def test_unverified_or_missing_jtag_target_cannot_start_programming(self):
        with patch('tab_express.subprocess.Popen') as spawn:
            self.assertIsNone(self.express.load_vivado())
            self.assertIsNone(self.express.mdt_full_setup())
            spawn.assert_not_called()

    def test_jtag_dropdown_saves_user_choice_and_preserves_it_when_scan_finds_nothing(self):
        self.express.jtag_targets.apply_results({'targets': [
            {'uid': 'first', 'device': 'xcku035_0'},
            {'uid': 'second', 'device': 'xcku040_1'},
        ]})
        self.express.jtag_targets.combo.setCurrentIndex(1)
        self.assertEqual(self.express.settings.value('last/minidaq_uid'), 'second')
        self.assertEqual(self.express.settings.value('last/minidaq_device'), 'xcku040_1')
        self.express.jtag_targets.apply_results({'targets': []})
        self.express._save_settings()
        self.assertEqual(self.express.settings.value('last/minidaq_uid'), 'second')

    def test_vivado_log_parser_ignores_echoed_error_commands_but_detects_errors(self):
        logfile = self.directory / 'vivado.txt'
        logfile.write_text('error "Expected one target"\n0 Errors\nMINIDAQ_PROGRAM_SUCCESS\n')
        self.assertFalse(self.express._log_has_error_or_fatal(logfile))
        logfile.write_text('ERROR: [Labtools 27-1] JTAG failed\n')
        self.assertTrue(self.express._log_has_error_or_fatal(logfile))

    def test_programming_requires_exit_success_and_verified_configuration_marker(self):
        logfile = self.directory / 'xsdb.txt'
        for code, text, expected in (
            (0, 'XSDB exited without confirmation\n', False),
            (1, 'MINIDAQ_PROGRAM_SUCCESS\n', False),
            (0, 'ERROR: JTAG failed\nMINIDAQ_PROGRAM_SUCCESS\n', False),
            (0, 'MINIDAQ_PROGRAM_SUCCESS\n', True),
        ):
            with self.subTest(code=code, text=text):
                logfile.write_text(text)
                self.express._vivado_process = Mock()
                self.express._vivado_process.poll.return_value = code
                self.express._vivado_logfile = str(logfile)
                self.express._vivado_log_handle = None
                with patch('tab_express.QtCore.QTimer.singleShot') as timer:
                    self.express._monitor_vivado_process()
                self.assertEqual(self.express._vivado_status_ok, expected)
                self.assertEqual(timer.called, expected)

    def test_selected_lpgbt_status_uses_fresh_readback_instead_of_stale_green(self):
        self.express._set_lpgbt_indicator(2, 'green', notify_lpgbt=False)
        self.lpgbt.update_status = Mock(return_value=0b0011)  # Only CSM0 is ready.
        self.assertFalse(self.express._verify_selected_lpgbt_status((2,)))
        self.assertIn('red', self.express.config_indicator_list[2].styleSheet())
        self.assertTrue(self.express._verify_selected_lpgbt_status((0, 1)))


if __name__ == '__main__':
    unittest.main()
