"""Run the native capture end-to-end tests against the Windows Python port.

test_isolated_hits.NativeIsolationTests compiles native_capture/minidaq_capture.cpp
with g++/libpcap and checks the .dat bytes and MINIDAQ_STATS lines it produces.
Here the same cases run against ``python win_capture.py`` (CaptureEngine +
isolated_hit_filter.py), so the Windows path is held to the native behavior.
Runs on any OS; needs no capture driver (offline pcap input).
"""

import importlib.util
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

import test_isolated_hits as native_tests
from test_isolated_hits import event, hit

ROOT = Path(__file__).resolve().parent
HAVE_QT = importlib.util.find_spec("PyQt5") is not None


class WindowsCaptureParityTests(native_tests.NativeIsolationTests):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="minidaq_win_capture_test_")
        cls.root = Path(cls.temp.name)
        cls.mapping = cls.root / "neighbors.txt"
        cls.mapping.write_text("MINIDAQ_NEIGHBORS_V1\n"
                               "0 0 0 1 1\n1 0 1 1 0\n2 0 2 0\n3 0 0 1 1\n"
                               "640 1 3 1 4\n641 1 4 1 3\n")

    def capture(self, chunks, *, enabled=True, sequence=None, mapping=None):
        path, output = self.root / "test.pcap", self.root / "test.dat"
        with path.open("wb") as f:
            f.write(struct.pack("<IHHIIII", 0xa1b2c3d4, 2, 4, 0, 0, 65535, 1))
            for i, chunk in enumerate(chunks):
                seq = i if sequence is None else sequence[i]
                packet = bytes(14) + chunk + bytes(2) + struct.pack(">H", seq)
                f.write(struct.pack("<IIII", i, 0, len(packet), len(packet)))
                f.write(packet)
        cmd = [sys.executable, str(ROOT / "win_capture.py"), "--input-pcap", str(path),
               "--output", str(output), "--dispatch-limit", "1"]
        if enabled:
            cmd += ["--isolation-map", str(mapping or self.mapping)]
        result = subprocess.run(cmd, check=True, capture_output=True)
        data = output.read_bytes()
        self.assertEqual(data, result.stdout)  # live stream equals saved stream
        return data, result.stderr.decode()

    @unittest.skipUnless(HAVE_QT, "DecodeThread needs PyQt5")
    def test_filtered_stream_replays_in_python_and_native_decoders(self):
        from native_decoder.benchmark_decoder import run_decoder
        raw = event([hit(0), hit(2), hit(1)]) + event([hit(2)], 2)
        data, _ = self.capture([raw])
        natives = [False]
        if importlib.util.find_spec("native_decoder_cpp") is not None:
            natives.append(True)
        for native in natives:
            with self.subTest(native=native):
                snapshot = run_decoder(data, 1, 2, native)[1]
                self.assertEqual(snapshot.valid_events, 2)
                self.assertEqual(snapshot.hits_total, 2)


class CaptureEngineTests(unittest.TestCase):
    def test_idle_and_filler_words_are_dropped_and_loss_is_counted(self):
        from win_capture import CaptureEngine
        engine = CaptureEngine()
        data = hit(0) + b"\xff" * 5 + bytes([0x05, 0, 0, 0, 0]) + hit(1)
        engine.handle_packet(bytes(14) + data + bytes(2) + struct.pack(">H", 7), 14 + len(data) + 4)
        engine.handle_packet(bytes(14) + hit(2) + bytes(2) + struct.pack(">H", 10), 23)
        self.assertEqual(engine.take_batch(), hit(0) + hit(1) + hit(2))
        self.assertEqual(engine.lost_packets, 2)
        self.assertIn("packets=2 trailers=0 lost=2 bytes=15", engine.stats_line())


    @staticmethod
    def _packet(data, seq):
        return bytes(14) + data + bytes(2) + struct.pack(">H", seq)

    def test_trailer_limit_cuts_after_the_nth_trailer_and_ignores_later_packets(self):
        from win_capture import CaptureEngine
        engine = CaptureEngine(max_trailers=1)
        first, second = event([hit(0)], 1), event([hit(1)], 2)
        packet = self._packet(first + second, 0)
        engine.handle_packet(packet, len(packet))
        self.assertTrue(engine.trailer_limit_reached)
        packet = self._packet(event([hit(2)], 3), 1)
        engine.handle_packet(packet, len(packet))
        self.assertEqual(engine.take_batch() + engine.finish(), first)
        self.assertEqual(engine.total_packets, 1)
        self.assertIn("packets=1 trailers=1 lost=0", engine.stats_line())

    def test_trailers_are_counted_without_a_limit(self):
        from win_capture import CaptureEngine
        engine = CaptureEngine()
        for seq in range(3):
            packet = self._packet(event([hit(seq)], seq + 1), seq)
            engine.handle_packet(packet, len(packet))
        self.assertFalse(engine.trailer_limit_reached)
        self.assertEqual(engine.total_trailers, 3)

    def test_command_line_stops_at_the_trailer_limit(self):
        events = [event([hit(i)], i + 1) for i in range(3)]
        with tempfile.TemporaryDirectory() as folder:
            path, output = Path(folder) / "in.pcap", Path(folder) / "out.dat"
            with path.open("wb") as f:
                f.write(struct.pack("<IHHIIII", 0xa1b2c3d4, 2, 4, 0, 0, 65535, 1))
                for seq, data in enumerate(events):
                    packet = self._packet(data, seq)
                    f.write(struct.pack("<IIII", seq, 0, len(packet), len(packet)) + packet)
            result = subprocess.run(
                [sys.executable, str(ROOT / "win_capture.py"), "--input-pcap", str(path),
                 "--output", str(output), "--max-trailers", "2"],
                check=True, capture_output=True, text=True)
            self.assertEqual(output.read_bytes(), events[0] + events[1])
        self.assertIn("MINIDAQ_STATUS trailer_limit_reached total=2", result.stderr)
        self.assertIn("trailers=2", result.stderr)


if __name__ == "__main__":
    unittest.main()
