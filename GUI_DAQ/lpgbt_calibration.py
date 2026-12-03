"""Per-chip calibration of the lpGBT internal temperature sensor.

Every lpGBT was calibrated during production testing, and CERN publishes the coefficients per chip
ID in lpgbt_calibration.db (SQLite) or lpgbt_calibration.csv (the same data). Put either file in
GUI_DAQ, or point LPGBT_CALIBRATION_FILE at it. The .db is preferred: a lookup takes a millisecond,
while the .csv is scanned line by line (a few seconds per chip; results are cached).

The procedure follows CERN's lpgbt_control_lib (lpgbt_calibrated.py):

1. Estimate the temperature with VREF at its 0 degC tuning code, round(VREF_OFFSET):
       T0 = code * TEMPERATURE_UNCALVREF_SLOPE + TEMPERATURE_UNCALVREF_OFFSET
2. Tune VREF to 1 V for that temperature:
       VREFTUNE = round(VREF_SLOPE * T + VREF_OFFSET)
3. Measure with the tuned VREF (ADC input 14 against VREF/2, gain x2):
       V = (ADC_X2_SLOPE + T * ADC_X2_SLOPE_TEMP) * code + ADC_X2_OFFSET + T * ADC_X2_OFFSET_TEMP
       T = V * TEMPERATURE_SLOPE + TEMPERATURE_OFFSET
   Each new reading becomes T for the next VREF tuning and ADC correction.

A chip that is not in the file, or whose ID could not be read, uses the average over all chips.
"""

import csv
import math
import os
import sqlite3
import threading
from pathlib import Path

CALIBRATION_FILE_ENV = "LPGBT_CALIBRATION_FILE"
CALIBRATION_FILE_NAMES = ("lpgbt_calibration.db", "lpgbt_calibration.csv")
DEFAULT_DIRECTORY = Path(__file__).resolve().parent

# Mean of each coefficient over all 306,287 chips in the calibration data (data version 2).
AVERAGE_COEFFICIENTS = {
    "VREF_SLOPE": -3.3595e-01,
    "VREF_OFFSET": 1.3471e02,
    "ADC_X2_SLOPE": 1.0418e-03,
    "ADC_X2_OFFSET": -3.2940e-02,
    "ADC_X2_SLOPE_TEMP": -2.5753e-09,
    "ADC_X2_OFFSET_TEMP": 1.3355e-06,
    "TEMPERATURE_SLOPE": 4.1057e02,
    "TEMPERATURE_OFFSET": -1.8402e02,
    "TEMPERATURE_UNCALVREF_SLOPE": 4.5608e-01,
    "TEMPERATURE_UNCALVREF_OFFSET": -2.1059e02,
}
REQUIRED_KEYS = tuple(AVERAGE_COEFFICIENTS)

# A reading outside this range is a bad conversion, not a temperature: it is shown but not used
# to tune VREF.
PLAUSIBLE_RANGE_C = (-60.0, 150.0)
VREFTUNE_MAX = 255


def find_calibration_file(directory=None):
    """Return the calibration file to use, or None if there is none."""
    override = os.environ.get(CALIBRATION_FILE_ENV, "").strip()
    if override:
        path = Path(override)
        return path if path.is_file() else None
    directory = Path(directory) if directory is not None else DEFAULT_DIRECTORY
    for name in CALIBRATION_FILE_NAMES:
        path = directory / name
        if path.is_file():
            return path
    return None


def _read_db(path, chipid):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        connection.row_factory = sqlite3.Row
        version = None
        try:
            row = connection.execute("SELECT value FROM metadata WHERE key='data_version'").fetchone()
            version = row[0] if row else None
        except sqlite3.Error:
            pass
        row = connection.execute("SELECT * FROM calibration_data WHERE CHIPID=?", (chipid,)).fetchone()
        if row is None:
            return None, version
        return {k: float(v) for k, v in dict(row).items() if k != "CHIPID" and v is not None}, version
    finally:
        connection.close()


def _read_csv(path, chipid):
    version, headers = None, None
    prefix = chipid + ","
    with open(path, "r", encoding="ascii", errors="replace") as handle:
        for line in handle:
            if line.startswith("#"):
                if "Data Version" in line:
                    version = line.split()[-1]
                continue
            if headers is None:
                headers = next(csv.reader([line]))
                continue
            if line.startswith(prefix):
                row = next(csv.reader([line]))
                return ({h: float(v) for h, v in zip(headers[1:], row[1:]) if v.strip()}, version)
    return None, version


def load_coefficients(path, chipid):
    """Return (coefficients, data_version) for a chip, with coefficients None if it is not listed."""
    path = Path(path)
    if path.suffix.lower() == ".db":
        return _read_db(path, chipid)
    if path.suffix.lower() == ".csv":
        return _read_csv(path, chipid)
    raise ValueError(f"Unsupported calibration file {path} (must be .db or .csv)")


class LpgbtCalibration:
    """Coefficients of one lpGBT and the latest estimate of its junction temperature."""

    def __init__(self, chipid=None, coefficients=None, source="average", data_version=None,
                 note=""):
        self.chipid = chipid
        self.coefficients = dict(AVERAGE_COEFFICIENTS)
        if coefficients:
            self.coefficients.update(coefficients)
        self.source = source  # "database" or "average"
        self.data_version = data_version
        self.note = note
        self.temperature_c = None

    @property
    def per_chip(self):
        return self.source == "database"

    def vref_tune(self, temperature_c=None):
        """VREFTUNE code that gives VREF = 1 V at a temperature (default: the latest estimate)."""
        if temperature_c is None:
            temperature_c = self.temperature_c if self.temperature_c is not None else 0.0
        c = self.coefficients
        code = round(c["VREF_SLOPE"] * temperature_c + c["VREF_OFFSET"])
        return max(0, min(VREFTUNE_MAX, int(code)))

    def uncalibrated_vref_temperature(self, adc_code):
        """Temperature from a reading taken with VREFTUNE = vref_tune(0.0)."""
        c = self.coefficients
        return adc_code * c["TEMPERATURE_UNCALVREF_SLOPE"] + c["TEMPERATURE_UNCALVREF_OFFSET"]

    def adc_voltage(self, adc_code):
        """Calibrated ADC input voltage (gain x2, VREF tuned)."""
        c = self.coefficients
        t = self.temperature_c if self.temperature_c is not None else 0.0
        return ((c["ADC_X2_SLOPE"] + t * c["ADC_X2_SLOPE_TEMP"]) * adc_code
                + c["ADC_X2_OFFSET"] + t * c["ADC_X2_OFFSET_TEMP"])

    def temperature(self, adc_code):
        """Temperature from a reading of the sensor taken with VREFTUNE = vref_tune()."""
        c = self.coefficients
        return self.adc_voltage(adc_code) * c["TEMPERATURE_SLOPE"] + c["TEMPERATURE_OFFSET"]

    def set_temperature(self, temperature_c):
        """Use a reading as the new estimate; return False and keep the old one if implausible."""
        low, high = PLAUSIBLE_RANGE_C
        if temperature_c is None or not math.isfinite(temperature_c) or not low <= temperature_c <= high:
            return False
        self.temperature_c = float(temperature_c)
        return True

    def describe(self):
        chip = f"CHIPID {self.chipid}" if self.chipid else "CHIPID unknown"
        if self.per_chip:
            version = f", data version {self.data_version}" if self.data_version else ""
            return f"{chip}: per-chip temperature calibration{version}"
        reason = f" ({self.note})" if self.note else ""
        return f"{chip}: average temperature calibration{reason}"


_cache = {}
_cache_lock = threading.Lock()


def calibration_for_chip(chipid, path=None):
    """Return a new LpgbtCalibration for a chip ID (int, hex string or None).

    The file lookup is cached per process; each call returns its own object, so every reader keeps
    its own temperature estimate.
    """
    chipid_text = None
    if isinstance(chipid, int):
        chipid_text = f"{chipid & 0xFFFFFFFF:08X}" if chipid else None
    elif chipid:
        chipid_text = str(chipid).strip().upper()
    if not chipid_text:
        return LpgbtCalibration(None, note="chip ID could not be read")

    if path is None:
        path = find_calibration_file()
    if path is None:
        return LpgbtCalibration(chipid_text, note="no lpgbt_calibration.db or .csv in GUI_DAQ")

    key = (str(path), chipid_text)
    with _cache_lock:
        cached = _cache.get(key)
    if cached is None:
        try:
            coefficients, version = load_coefficients(path, chipid_text)
        except (OSError, sqlite3.Error, ValueError) as error:
            return LpgbtCalibration(chipid_text, note=f"cannot read {Path(path).name}: {error}")
        missing = [k for k in REQUIRED_KEYS if not coefficients or k not in coefficients]
        if coefficients is not None and missing:
            note = f"{Path(path).name} lacks {', '.join(missing)}"
            coefficients = None
        else:
            note = f"not in {Path(path).name}"
        cached = (coefficients, version, note)
        with _cache_lock:
            _cache[key] = cached
    coefficients, version, note = cached
    if coefficients is None:
        return LpgbtCalibration(chipid_text, data_version=version, note=note)
    return LpgbtCalibration(chipid_text, coefficients, "database", version)
