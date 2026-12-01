
import configparser
import os

import numpy as np


class sum_file_handler:
    """
    Parse MiniDAQ *.sum reference files and convert them into arrays usable by
    the CH Hits plotting path.

    Expected table columns in the file:
    Mezz Ch NumberHits NoiseRate(KHz) ASDNoise(KHz) ...
    """

    def __init__(self, file_path):
        self.file_path = file_path
        self._rows_cache = None

    @staticmethod
    def _parse_table_line(line, hv_status):
        # Data lines have at least 5 numeric columns before Row/Tube/MLLayer.
        parts = line.strip().split()
        if len(parts) < 5:
            return None

        try:
            mezz = int(parts[0])
            ch = int(parts[1])
            number_hits = float(parts[2])
        except ValueError:
            return None

        if hv_status:
            if len(parts) < 6:
                return None
            try:
                efficiency = float(parts[3]) * 100.0
                noise_rate_khz = float(parts[4])
                asd_noise_khz = float(parts[5])
            except ValueError:
                return None
            return {
                "Mezz": mezz,
                "Ch": ch,
                "NumberHits": number_hits,
                "Efficiency": efficiency,
                "rate": noise_rate_khz + asd_noise_khz,
                "NoiseRate(KHz)": noise_rate_khz,
                "ASDNoise(KHz)": asd_noise_khz,
            }
        else:
            try:
                noise_rate_khz = float(parts[3])
                asd_noise_khz = float(parts[4])
            except ValueError:
                return None
            return {
                "Mezz": mezz,
                "Ch": ch,
                "NumberHits": number_hits,
                "rate": noise_rate_khz + asd_noise_khz,
                "NoiseRate(KHz)": noise_rate_khz,
                "ASDNoise(KHz)": asd_noise_khz,
            }


    @staticmethod
    def _capture_settings_candidates():
        here = os.path.dirname(os.path.abspath(__file__))
        return (
            os.path.join(here, "capture_settings.ini"),
            os.path.join(os.getcwd(), "capture_settings.ini"),
        )

    @classmethod
    def _hv_enabled_from_settings(cls) -> bool:
        parser = configparser.ConfigParser()
        for path in cls._capture_settings_candidates():
            if not os.path.isfile(path):
                continue
            try:
                parser.read(path)
                hv_status = parser.get("run", "hv_status", fallback="")
            except Exception:
                hv_status = ""
            if str(hv_status or "").strip().upper() in ("ON", "TRUE", "1", "YES"):
                return True
            if str(hv_status or "").strip().upper() in ("OFF", "FALSE", "0", "NO"):
                return False
        return False

    def parse_rows(self):
        """
        Returns list[dict] with keys:
        Mezz, Ch, NumberHits, rate, NoiseRate(KHz), ASDNoise(KHz)
        When capture_settings.ini has run/hv_status=ON, rows also include
        Efficiency in percent.
        """
        if self._rows_cache is not None:
            return list(self._rows_cache)

        hv = self._hv_enabled_from_settings()
        rows = []
        in_data_table = False
        with open(self.file_path, "r") as file:
            for raw in file:
                line = raw.strip()
                if not line:
                    continue

                if line.startswith("Mezz Ch NumberHits"):
                    in_data_table = True
                    continue

                if not in_data_table:
                    continue

                parsed = self._parse_table_line(line, hv)
                if parsed is not None:
                    rows.append(parsed)

        self._rows_cache = rows
        return list(rows)

    def to_plot_arrays(self, n_tdcs=40, n_channels=24, rate_unit="Hz"):
        """
        Convert parsed rows to tab_channel_hits_base-compatible arrays.

        Returns dict with:
        - "rate": np.ndarray shape (n_tdcs, n_channels), float64
        - "NumberHits": np.ndarray shape (n_tdcs, n_channels), float64

        Mapping:
        - Mezz -> tdc index
        - Ch   -> channel/bin index

        rate_unit:
        - "Hz": convert kHz to Hz (x1000)
        - "kHz": keep original file units
        """
        rate_scale = 1000.0 if str(rate_unit).lower() == "hz" else 1.0

        rate = np.zeros((int(n_tdcs), int(n_channels)), dtype=np.float64)
        number_hits = np.zeros((int(n_tdcs), int(n_channels)), dtype=np.float64)
        efficiency = np.zeros((int(n_tdcs), int(n_channels)), dtype=np.float64)

        for row in self.parse_rows():
            tdc = int(row["Mezz"])
            ch = int(row["Ch"])
            if 0 <= tdc < rate.shape[0] and 0 <= ch < rate.shape[1]:
                rate[tdc, ch] = float(row["rate"]) * rate_scale
                number_hits[tdc, ch] = float(row["NumberHits"])
                if "Efficiency" in row:
                    efficiency[tdc, ch] = float(row["Efficiency"])

        return {"rate": rate, "NumberHits": number_hits, "Efficiency": efficiency}

    def maximum_mezz(self):
        """Return the largest Mezz value in the parsed table, or None if empty."""
        mezz_values = [int(row["Mezz"]) for row in self.parse_rows() if "Mezz" in row]
        return max(mezz_values) if mezz_values else None

    def to_tab_channel_hits_payload(self, n_tdcs=40, n_channels=24, rate_unit="Hz"):
        """
        Build a payload shaped like fields consumed by tab_channel_hits_base.

        Returned dict keys:
        - acquisition_mode: 1 (triggerless path)
        - noise_counters: >0 when parsed rows exist
        - noise_counter_rate: (n_tdcs, n_channels) float64
        - raw_hit_ch_count: (n_tdcs, n_channels) int64
        """
        arrays = self.to_plot_arrays(n_tdcs=n_tdcs, n_channels=n_channels, rate_unit=rate_unit)
        rate = arrays["rate"]
        number_hits = arrays["NumberHits"]
        return {
            "acquisition_mode": 1,
            "noise_counters": int(np.count_nonzero(rate) > 0),
            "noise_counter_rate": rate,
            "raw_hit_ch_count": np.rint(number_hits).astype(np.int64),
        }

    def sum_file(self):
        """
        Backward-compatible entrypoint.
        Returns the total of column `rate` (NoiseRate + ASDNoise) in kHz.
        """
        return float(sum(row["rate"] for row in self.parse_rows()))
