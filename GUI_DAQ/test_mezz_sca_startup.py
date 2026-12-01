"""Mezz setup must work with disconnected SCAs, without starting monitoring."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from SCA_share import SCA_share
from pop_jtag_debug import JTAGDebugWorker
from tab_mezz import tab_mezz


class MezzSCAStartupTests(unittest.TestCase):
    def controller(self, target):
        controller = object.__new__(tab_mezz)
        controller.eth = object()
        controller.CSM_per_MiniDAQ = 2
        controller.mezz_per_CSM = 1
        controller.get_transID = Mock(return_value=1)
        controller.jtag_rate_spinbox = SimpleNamespace(value=lambda: 10)
        controller.CSM_list = [
            SimpleNamespace(
                TDC_enable=["1" if csm == target else "0"],
                TDC_list=[SimpleNamespace(ASD_list=[SimpleNamespace(threshold=["old"])])],
            ) for csm in range(2)
        ]
        controller.csm_indicator_list = [
            [[SimpleNamespace(setStyleSheet=Mock()) for _ in range(3)]] for _ in range(2)
        ]
        controller.csm_checkbox_list = [
            [SimpleNamespace(setStyleSheet=Mock(), setChecked=Mock())] for _ in range(2)
        ]
        controller._notify_geometry_sync = Mock()
        controller._suspend_geometry_sync = False
        controller.Mezz_enable = Mock()
        controller._write_tdc_once = Mock(return_value=True)
        controller._write_asd_once = Mock(return_value=True)
        controller.config_single = Mock(return_value=format(0xFADEC001, "032b")[::-1])
        controller._fpga_done_before_mezz_scan = Mock(side_effect=lambda csm: csm == target)
        connected = {}

        def connect(*args, **kwargs):
            csm = kwargs["which_csm"]
            connected[csm] = connected.get(csm, 0) | kwargs["sca_enable"]

        def require_link(csm, mask):
            self.assertEqual(csm, target, "setup touched another CSM")
            self.assertEqual(connected.get(csm, 0) & mask, mask,
                             "SCA command issued before connecting its link")

        def clock(**kwargs):
            require_link(kwargs["which_csm"], kwargs["sca_enable"])

        controller.SCA_GPIO_init = Mock(
            side_effect=lambda which_csm, verbose=True: require_link(which_csm, 4)
        )
        return controller, connect, clock

    def test_cold_start_scan_and_writes_connect_jtag_and_gpio_on_correct_csm(self):
        for target in (0, 1):
            for operation in ("mezz_scan", "write_TDC_all", "write_ASD_all"):
                with self.subTest(target=target, operation=operation):
                    controller, connect, clock = self.controller(target)
                    with patch("tab_mezz.SCA_connect_checked", side_effect=connect) as start, patch(
                        "tab_mezz.SCA_clk_div", side_effect=clock
                    ), patch("builtins.print"):
                        getattr(controller, operation)()
                    start.assert_called_once_with(
                        controller.eth, controller.get_transID, sca_enable=0b0110,
                        which_csm=target, sca_address=0,
                    )
                    controller.SCA_GPIO_init.assert_called_once_with(which_csm=target)
                    controller.Mezz_enable.assert_called_once_with(0, which_csm=target)
                    if operation == "mezz_scan":
                        self.assertFalse(controller._suspend_geometry_sync)
                        controller.config_single.assert_called_once()
                    elif operation == "write_TDC_all":
                        controller._write_tdc_once.assert_called_once()
                    else:
                        controller._write_asd_once.assert_called_once()

    def test_fpga_done_check_connects_only_sca0_before_jtag(self):
        for target in (0, 1):
            with self.subTest(target=target):
                controller, connect, clock = self.controller(target)
                capture = format(0b100001, f"0{SCA_share.FPGA_IR_LEN}b")[::-1]
                with patch("tab_mezz.SCA_connect_checked", side_effect=connect) as start, patch(
                    "tab_mezz.SCA_clk_div", side_effect=clock
                ), patch("tab_mezz.SCA_JTAG_go", return_value=(capture, "0"*32)), patch("builtins.print"):
                    self.assertTrue(tab_mezz._fpga_done_before_mezz_scan(controller, target))
                start.assert_called_once_with(
                    controller.eth, controller.get_transID, sca_enable=0b0001,
                    which_csm=target, sca_address=0,
                )

    def test_failed_connection_prevents_configuration_commands(self):
        for operation in ("mezz_scan", "write_TDC_all", "write_ASD_all"):
            with self.subTest(operation=operation):
                controller, _, _ = self.controller(1)
                with patch("tab_mezz.SCA_connect_checked", side_effect=RuntimeError("connect timeout")), patch(
                    "tab_mezz.SCA_clk_div"
                ) as clock, patch("builtins.print"):
                    with self.assertRaisesRegex(RuntimeError, "connect timeout"):
                        getattr(controller, operation)()
                clock.assert_not_called()
                controller.SCA_GPIO_init.assert_not_called()
                controller.Mezz_enable.assert_not_called()
                self.assertFalse(controller._suspend_geometry_sync)

    def test_noise_scan_reconnects_when_first_connection_fails(self):
        controller, connect, clock = self.controller(1)
        attempts = 0

        def retry_connect(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("connect timeout")
            return connect(*args, **kwargs)

        with patch("tab_mezz.SCA_connect_checked", side_effect=retry_connect), patch(
            "tab_mezz.SCA_clk_div", side_effect=clock
        ) as set_clock, patch("builtins.print"):
            self.assertTrue(controller._configure_asd_mezz_with_retries(
                controller.CSM_list[1].TDC_list[0], 1, 0, "threshold", "10011000"
            ))
        self.assertEqual(attempts, 2)
        set_clock.assert_called_once()
        controller._write_asd_once.assert_called_once()

    def test_jtag_debug_connects_before_clock_gpio_and_register_access(self):
        for target in (0, 1):
            with self.subTest(target=target):
                controller, connect, clock = self.controller(target)
                worker = JTAGDebugWorker(controller, [(target, 0)], 10)
                # Stop at the first register access, after testing the complete
                # startup sequence against the disconnected-link guard.
                controller.config_single.side_effect = RuntimeError("register access")
                with patch("tab_mezz.SCA_connect_checked", side_effect=connect) as start, patch(
                    "pop_jtag_debug.SCA_clk_div", side_effect=clock
                ):
                    with self.assertRaisesRegex(RuntimeError, "register access"):
                        worker._test(controller.CSM_list[target].TDC_list[0], target, 0, "TDC")
                start.assert_called_once_with(
                    controller.eth, controller.get_transID, sca_enable=0b0110,
                    which_csm=target, sca_address=0,
                )


if __name__ == "__main__":
    unittest.main()
