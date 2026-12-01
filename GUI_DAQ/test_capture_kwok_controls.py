"""Exercise capture limits and monitor ownership without detector hardware."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PyQt5 import QtWidgets

from backend import Backend
from CaptureThread import CaptureThread
from DecodeThread import native_decoder_cpp
from native_decoder.benchmark_decoder import run_decoder, triggered_event, triggerless_event
from tab_capture import tab_capture, RUN_PROFILE_TRIGGERED_INTERNAL
from tab_monitor import tab_monitor


class CaptureKwokControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        for context in (
            patch('tab_capture.SETTINGS_FILE', str(self.folder / 'capture.ini')),
            patch('tab_capture.pcapy.findalldevs', return_value=['test0']),
        ):
            context.start()
            self.addCleanup(context.stop)
        self.host = QtWidgets.QWidget()
        self.addCleanup(self.host.close)
        self.backend = Backend()
        self.capture = tab_capture(self.host, backend=self.backend)

    def test_preferences_hv_and_internal_monitor_exclusion(self):
        capture = self.capture
        self.assertTrue(capture.limit_event_no.isChecked())
        self.assertEqual(capture.spin_event_limit.value(), 10000000)
        self.assertTrue(capture.check_status_record.isChecked())
        capture.spin_event_limit.setValue(7)
        capture.spin_status_record_interval.setValue(13)
        capture.high_v.setChecked(True)
        self.assertEqual(capture.high_voltage_state(), 'ON')
        capture.combo_acquisition_mode.setCurrentIndex(
            capture.combo_acquisition_mode.findData(RUN_PROFILE_TRIGGERED_INTERNAL))
        self.assertFalse(capture.check_status_record.isChecked())
        self.assertFalse(capture.check_status_record.isEnabled())
        self.assertEqual(capture.lab_internal_trigger_status.text(), 'Internal Trigger ON')
        capture.combo_acquisition_mode.setCurrentIndex(0)
        self.assertTrue(capture.check_status_record.isChecked())
        capture._save_settings()
        capture.settings.sync()
        host = QtWidgets.QWidget()
        self.addCleanup(host.close)
        restored = tab_capture(host)
        self.assertEqual(restored._trailer_capture_limit_config(), (True, 7))
        self.assertEqual(restored.spin_status_record_interval.value(), 13)
        self.assertEqual(restored.high_voltage_state(), 'ON')

    def test_monitor_owned_by_capture_only_and_interval_sync(self):
        monitor_host = QtWidgets.QWidget()
        self.addCleanup(monitor_host.close)
        monitor = tab_monitor(monitor_host, object())
        self.capture.set_combined_monitor(monitor)
        self.capture.spin_status_record_interval.setValue(17)
        self.assertEqual(monitor.interval.value(), 17)
        worker = object()
        monitor.worker = worker
        monitor.start_for_capture = Mock(return_value=True)
        monitor.get_csv_filename = Mock(return_value=str(self.folder / 'monitor.csv'))
        monitor.stop = Mock()
        self.assertTrue(self.capture._start_capture_monitor(str(self.folder / 'run.dat'), 9, '114'))
        monitor.start_for_capture.assert_called_once_with(9, '114')
        self.capture._stop_capture_monitor()
        monitor.stop.assert_called_once_with()
        monitor.stop.reset_mock()
        self.capture._capture_monitor_worker = worker
        monitor.worker = object()  # A different manually started run.
        self.capture._stop_capture_monitor()
        monitor.stop.assert_not_called()
        monitor.worker = None
        monitor.set_activity_locked('internal_capture', True)
        self.assertFalse(monitor.start_button.isEnabled())
        monitor.set_activity_locked('internal_capture', False)
        self.assertTrue(monitor.start_button.isEnabled())

    def test_start_forwards_limits_and_records_hv_then_unlocks(self):
        capture = self.capture
        capture.check_status_record.setChecked(False)
        capture.edit_outdir.setText(str(self.folder))
        capture.spin_event_limit.setValue(3)
        capture.high_v.setChecked(True)
        self.backend.start_capture = Mock()
        self.backend.stop_capture = Mock()
        with patch.object(capture, '_apply_rt_selection', return_value=True):
            capture.start()
        self.backend.start_capture.assert_called_once()
        arguments = self.backend.start_capture.call_args.kwargs
        self.assertEqual(arguments['trailer_limit_count'], 3)
        self.assertTrue(arguments['trailer_limit_enabled'])
        self.assertFalse(capture.spin_event_limit.isEnabled())
        self.assertFalse(capture.limit_event_no.isEnabled())
        self.assertEqual(self.backend._run_context['high_voltage'], 'ON')
        capture._on_run_finished()
        self.assertTrue(capture.spin_event_limit.isEnabled())
        self.assertTrue(capture.limit_event_no.isEnabled())

    def test_noise_scan_does_not_overwrite_monitor_preference(self):
        self.capture.check_status_record.setChecked(False)
        self.capture.noise_scan._set_controls(True)
        self.assertFalse(self.capture.check_status_record.isEnabled())
        self.capture.noise_scan._set_controls(False)
        self.assertTrue(self.capture.check_status_record.isEnabled())
        self.assertFalse(self.capture.check_status_record.isChecked())

    def test_empty_events_excluded_from_nonempty_counter_in_both_decoders(self):
        for mode, build in ((0, triggered_event), (1, triggerless_event)):
            data = b''.join(build(i, hits) for i, hits in enumerate((0, 2, 0, 3)))
            for native in ((False, True) if native_decoder_cpp is not None else (False,)):
                with self.subTest(mode=mode, native=native):
                    _, snapshot, _ = run_decoder(data, mode, 4, native)
                    self.assertEqual(snapshot.valid_events, 4)
                    self.assertEqual(snapshot.non_empty_events, 2)


class NativeCaptureTrailerLimitTests(unittest.TestCase):
    def test_saved_data_stops_exactly_at_requested_trailer(self):
        # The helper only reads this generated pcap; no interface is opened.
        helper = Path(os.environ.get('MINIDAQ_TEST_CAPTURE_HELPER',
                      Path(__file__).parent / 'native_capture' / 'minidaq_capture'))
        if CaptureThread._helper_supports_option(str(helper), '--max-trailers') is not True:
            self.skipTest('Build native_capture/minidaq_capture for trailer-limit support')
        events = [triggerless_event(i, 2) for i in range(5)]
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            pcap = folder / 'input.pcap'
            # Split events between frames, including a trailer in a later frame.
            payload = b''.join(events)
            with pcap.open('wb') as output:
                output.write(struct.pack('<IHHIIII', 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
                for seq, offset in enumerate(range(0, len(payload), 15)):
                    frame = b'\0' * 14 + payload[offset:offset+15] + b'\0\0' + struct.pack('>H', seq)
                    output.write(struct.pack('<IIII', seq, 0, len(frame), len(frame)))
                    output.write(frame)
            for limit in (None, 1, 3, 10):
                with self.subTest(limit=limit):
                    target = folder / 'output.dat'
                    command = [str(helper), '--input-pcap', str(pcap), '--output', str(target)]
                    if limit is not None:
                        command += ['--max-trailers', str(limit)]
                    result = subprocess.run(command, capture_output=True, check=True)
                    self.assertEqual(target.read_bytes(), b''.join(events[:limit]))
                    self.assertEqual(b'trailer_limit_reached' in result.stderr,
                                     limit is not None and limit <= len(events))


if __name__ == '__main__':
    unittest.main()
