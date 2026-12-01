"""Exercise real startup/reply validation with transaction-zero link frames."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ethernet_control_protocol import SCA_COMMAND, SCA_CONNECT
from SCA_share import SCA_share
from tab_mezz import tab_mezz
from TDC_config_low_level_function import (
    SCA_connect, SCA_connect_checked, SCA_clk_div, SCAReplyMismatchError,
)


class StartupEthernet:
    def __init__(self, startup_acks=None, probe_error=0):
        self.startup_acks = startup_acks or {}
        self.remaining = {}
        self.probe_error = probe_error
        self.calls = []
        self.gpio_direction = {}

    def request(self, opcode, **kwargs):
        self.calls.append((opcode, kwargs))
        mask = kwargs["subtarget"]
        if opcode == SCA_CONNECT:
            self.remaining = {s: self.startup_acks.get(s, 0) for s in range(4) if mask & (1 << s)}
            return SimpleNamespace(data=bytes(9 * len(self.remaining)))
        assert opcode == SCA_COMMAND
        replies = bytearray()
        for sca in range(4):
            if not mask & (1 << sca):
                continue
            if self.remaining.get(sca, 0):
                self.remaining[sca] -= 1
                replies.extend(bytes(9))  # HDLC control frame, not a command reply.
            else:
                error = self.probe_error if kwargs["command"] == SCA_share.CTRL_R_CRD else 0
                value = int(kwargs.get("argument", 0))
                key = (kwargs["target"], sca)
                if kwargs["channel"] == SCA_share.GPIO_CHANNEL:
                    if kwargs["command"] == SCA_share.GPIO_W_DIRECTION:
                        self.gpio_direction[key] = value
                    elif kwargs["command"] == SCA_share.GPIO_R_DIRECTION:
                        value = self.gpio_direction.get(key, 0)
                replies.extend(bytes((0, kwargs["trans_id"], kwargs["channel"], error, 4)))
                replies.extend(value.to_bytes(4, "big"))
        return SimpleNamespace(data=bytes(replies))


class SCAConnectionStartupTests(unittest.TestCase):
    @staticmethod
    def controller(eth):
        controller = object.__new__(tab_mezz)
        controller.eth = eth
        controller.transID = 1
        controller.gpio_tdc_mapping = [10]
        controller.gpio_output_bit = [10, 29]
        return controller

    def test_connect_alone_reproduces_logged_mismatch_on_next_enable(self):
        eth = StartupEthernet({0: 1})
        controller = self.controller(eth)
        SCA_connect(eth, 1, 0, 0)
        with self.assertRaisesRegex(SCAReplyMismatchError, "received: transaction=0x00"):
            SCA_clk_div(eth, controller.get_transID(), 1, 0, 0, verbose=False)

    def test_real_mezz_setup_waits_for_each_link_before_jtag_and_gpio(self):
        for target in (0, 1):
            with self.subTest(target=target):
                eth = StartupEthernet({1: 2, 2: 1})
                controller = self.controller(eth)
                with patch("builtins.print"):
                    controller._connect_mezz_scas(target)
                    SCA_clk_div(eth, controller.get_transID(), 2, target, 10, verbose=False)
                    controller.SCA_GPIO_init(which_csm=target, verbose=False)
                    controller.Mezz_enable(0, which_csm=target, verbose=False)
                self.assertEqual([opcode for opcode, _ in eth.calls].count(SCA_CONNECT), 1)
                self.assertTrue(all(kwargs["target"] == target for _, kwargs in eth.calls))
                commands = [kwargs for opcode, kwargs in eth.calls if opcode == SCA_COMMAND]
                probes = commands[:5]
                self.assertEqual([p["subtarget"] for p in probes], [2, 2, 2, 4, 4])
                self.assertTrue(all(p["channel"] == 0 and p["command"] == SCA_share.CTRL_R_CRD
                                    for p in probes))
                self.assertEqual([p["trans_id"] for p in probes], [2, 3, 4, 5, 6])
                self.assertEqual(commands[5]["command"], SCA_share.CTRL_W_CRD)
                self.assertEqual(commands[5]["argument"], SCA_share.ENJTAG_DATA)

    def test_fpga_check_uses_real_probe_and_enable_after_connect(self):
        eth = StartupEthernet({0: 2})
        controller = self.controller(eth)
        capture = format(0b100001, f"0{SCA_share.FPGA_IR_LEN}b")[::-1]
        with patch("tab_mezz.SCA_JTAG_go", return_value=(capture, "0" * 32)), patch("builtins.print"):
            self.assertTrue(controller._fpga_done_before_mezz_scan(0))
        commands = [kwargs for opcode, kwargs in eth.calls if opcode == SCA_COMMAND]
        self.assertEqual([c["command"] for c in commands[:4]],
                         [SCA_share.CTRL_R_CRD] * 3 + [SCA_share.CTRL_W_CRD])

    def test_unverified_connection_stops_after_bounded_read_only_probes(self):
        eth = StartupEthernet({1: 100})
        controller = self.controller(eth)
        with patch("builtins.print"), self.assertRaisesRegex(SCAReplyMismatchError, "SCA1.*3 read probes"):
            SCA_connect_checked(eth, controller.get_transID, 2, 0, reply_attempts=3)
        commands = [kwargs for opcode, kwargs in eth.calls if opcode == SCA_COMMAND]
        self.assertEqual(len(commands), 3)
        self.assertTrue(all(c["channel"] == 0 and c["command"] == SCA_share.CTRL_R_CRD
                            for c in commands))

    def test_real_sca_error_is_not_ignored_or_retried(self):
        eth = StartupEthernet(probe_error=8)
        controller = self.controller(eth)
        with self.assertRaisesRegex(RuntimeError, "error=0x08"):
            SCA_connect_checked(eth, controller.get_transID, 2, 0)
        self.assertEqual(len(eth.calls), 2)

    def test_transport_failure_does_not_send_configuration_or_retry_connect(self):
        class FailedEthernet(StartupEthernet):
            def request(self, opcode, **kwargs):
                super().request(opcode, **kwargs)
                raise RuntimeError("transport timeout")
        eth = FailedEthernet()
        controller = self.controller(eth)
        with self.assertRaisesRegex(RuntimeError, "transport timeout"):
            SCA_connect_checked(eth, controller.get_transID, 2, 0)
        self.assertEqual(len(eth.calls), 1)


if __name__ == "__main__":
    unittest.main()
