"""Bootstrap delivery alone must not pass an absent lpGBT in setup."""
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from tab_lpgbt import tab_lpgbt
from Worker_lpGBT import Worker_lpGBT


class LpgbtSetupVerificationTests(unittest.TestCase):
    def controller(self):
        controller = object.__new__(tab_lpgbt)
        controller.eth = object()
        controller._link_ready_timer = Mock()
        controller._link_ready_poll = None
        controller._set_uplink_text_ready = Mock()
        controller.fpga_physical_rx_reset = Mock()
        controller._wait_uplink_ready = Mock(return_value=False)
        controller.worker_lpGBT = Worker_lpGBT(controller.eth)
        return controller

    @staticmethod
    def missing_reply(_eth, **kwargs):
        kwargs['verification']['errors'] = ['MiniDAQ reply timeout']
        return -1

    def test_absent_master_never_passes_when_bootstrap_writes_have_no_reply(self):
        controller = self.controller()
        frame = pd.DataFrame([['000', '00'], ['001', '01']])
        with patch('Worker_lpGBT.pd.read_csv', return_value=frame), patch(
            'Worker_lpGBT.lpgbt_config_write', side_effect=self.missing_reply
        ), patch('tab_lpgbt.time.sleep'):
            self.assertFalse(controller.configure_lpgbt_link(1, True))
        self.assertFalse(controller.worker_lpGBT.last_config_verified)
        self.assertEqual(controller._wait_uplink_ready.call_count, 3)
        for call in controller._set_uplink_text_ready.call_args_list:
            self.assertEqual(call.args, (2, False))

    def test_cold_boot_master_passes_only_after_ready_and_verified_retry(self):
        controller = self.controller()
        controller._wait_uplink_ready.return_value = True
        controller.worker_lpGBT = Mock(last_config_verified=False)

        def write(**kwargs):
            controller.worker_lpGBT.last_config_verified = bool(kwargs['require_verified'])
            return True

        controller.worker_lpGBT.load_lpgbt_config.side_effect = write
        self.assertTrue(controller.configure_lpgbt_link(0, True))
        writes = controller.worker_lpGBT.load_lpgbt_config.call_args_list
        self.assertEqual([call.kwargs['require_verified'] for call in writes], [False, True])
        self.assertEqual(controller._wait_uplink_ready.call_count, 2)
        controller._set_uplink_text_ready.assert_called_with(0, True)

    def test_ready_master_still_fails_if_bootstrap_cannot_be_verified(self):
        controller = self.controller()
        controller._wait_uplink_ready.return_value = True
        controller.worker_lpGBT = Mock(last_config_verified=False)
        controller.worker_lpGBT.load_lpgbt_config.side_effect = (
            lambda **kwargs: not kwargs['require_verified']
        )
        with patch('tab_lpgbt.time.sleep'):
            self.assertFalse(controller.configure_lpgbt_link(0, True))
        self.assertTrue(all(call.args == (0, False)
                            for call in controller._set_uplink_text_ready.call_args_list))

    def test_ready_wait_requires_three_consecutive_valid_reads(self):
        for interruption in ('0' * 160, 'invalid readback'):
            with self.subTest(interruption=interruption):
                controller = self.controller()
                del controller._wait_uplink_ready  # Exercise the real reader.
                ready = format((1 << 2) << 8, '0160b')
                clock = [0.0]

                def advance(seconds):
                    clock[0] += seconds

                with patch('tab_lpgbt.fpga_readback', side_effect=[
                    ready, ready, interruption, ready, ready, ready,
                ]) as read, patch('tab_lpgbt.time.monotonic', side_effect=lambda: clock[0]), patch(
                    'tab_lpgbt.time.sleep', side_effect=advance
                ):
                    self.assertTrue(controller._wait_uplink_ready(2, 2))
                self.assertEqual(read.call_count, 6)

    def test_worker_distinguishes_delivery_from_verified_configuration(self):
        controller = self.controller()
        frame = pd.DataFrame([['000', '00']])
        with patch('Worker_lpGBT.pd.read_csv', return_value=frame), patch(
            'Worker_lpGBT.lpgbt_config_write', side_effect=self.missing_reply
        ):
            self.assertTrue(controller.worker_lpGBT.load_lpgbt_config(1, True))
            self.assertFalse(controller.worker_lpGBT.last_config_verified)
            self.assertFalse(controller.worker_lpGBT.load_lpgbt_config(1, True, require_verified=True))
        with patch('Worker_lpGBT.pd.read_csv', return_value=frame), patch(
            'Worker_lpGBT.lpgbt_config_write', return_value=[0]
        ):
            self.assertTrue(controller.worker_lpGBT.load_lpgbt_config(1, True, require_verified=True))
            self.assertTrue(controller.worker_lpGBT.last_config_verified)


if __name__ == '__main__':
    unittest.main()
