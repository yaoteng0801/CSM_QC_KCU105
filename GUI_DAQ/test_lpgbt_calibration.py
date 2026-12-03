"""Tests for the per-chip lpGBT temperature calibration (lpgbt_calibration.py) and its use in the
Monitor page reader and the CSM live window."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import math
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import lpgbt_calibration as cal
from lpgbt_register_map_v1 import LpgbtRegisterMapV1 as Reg

CHIP = 'D22DB821'
# Coefficients of a real chip (lpgbt_calibration.db, data version 2), the temperature subset.
CHIP_COEFFICIENTS = {
    'VREF_SLOPE': -0.2829, 'VREF_OFFSET': 142.8,
    'ADC_X2_SLOPE': 1.038e-03, 'ADC_X2_OFFSET': -2.898e-02,
    'ADC_X2_SLOPE_TEMP': 4.0e-09, 'ADC_X2_OFFSET_TEMP': 2.0e-06,
    'TEMPERATURE_SLOPE': 397.5, 'TEMPERATURE_OFFSET': -174.2,
    'TEMPERATURE_UNCALVREF_SLOPE': 0.4392, 'TEMPERATURE_UNCALVREF_OFFSET': -197.7,
}
COLUMNS = ['CHIPID'] + sorted(CHIP_COEFFICIENTS)


def write_db(path, rows, version='2'):
    connection = sqlite3.connect(path)
    connection.execute('CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)')
    connection.execute("INSERT INTO metadata VALUES ('data_version', ?)", (version,))
    connection.execute('CREATE TABLE calibration_data (CHIPID TEXT PRIMARY KEY, '
                       + ', '.join(f'"{c}" REAL' for c in COLUMNS[1:]) + ')')
    for chipid, values in rows.items():
        connection.execute(f'INSERT INTO calibration_data VALUES ({",".join("?" * len(COLUMNS))})',
                           [chipid] + [values[c] for c in COLUMNS[1:]])
    connection.commit()
    connection.close()


def write_csv(path, rows, version='2'):
    with open(path, 'w', encoding='ascii', newline='\n') as handle:
        handle.write('# lpGBTv2 Generated on: test\n')
        handle.write(f'# Data Version: {version}\n')
        handle.write(','.join(COLUMNS) + '\n')
        for chipid, values in rows.items():
            handle.write(','.join([chipid] + [f'{values[c]:.4e}' for c in COLUMNS[1:]]) + '\n')


def reference_temperature(c, code, temperature_c):
    """CERN lpgbt_control_lib: adc_get_vin (gain x2) followed by measure_temperature."""
    vin = ((c['ADC_X2_SLOPE'] + temperature_c * c['ADC_X2_SLOPE_TEMP']) * code
           + c['ADC_X2_OFFSET'] + temperature_c * c['ADC_X2_OFFSET_TEMP'])
    return vin * c['TEMPERATURE_SLOPE'] + c['TEMPERATURE_OFFSET']


class CalibrationFileTests(unittest.TestCase):
    def setUp(self):
        cal._cache.clear()
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name)
        other = {k: v * 1.01 for k, v in CHIP_COEFFICIENTS.items()}
        self.rows = {'00244200': other, CHIP: CHIP_COEFFICIENTS}

    def tearDown(self):
        cal._cache.clear()
        self.dir.cleanup()

    def test_db_and_csv_give_the_same_coefficients(self):
        write_db(self.path / 'lpgbt_calibration.db', self.rows)
        write_csv(self.path / 'lpgbt_calibration.csv', self.rows)
        from_db, db_version = cal.load_coefficients(self.path / 'lpgbt_calibration.db', CHIP)
        from_csv, csv_version = cal.load_coefficients(self.path / 'lpgbt_calibration.csv', CHIP)
        self.assertEqual((db_version, csv_version), ('2', '2'))
        for key, value in CHIP_COEFFICIENTS.items():
            self.assertAlmostEqual(from_db[key], value, places=9)
            self.assertAlmostEqual(from_csv[key] / value, 1.0, places=3)

    def test_db_is_preferred_and_env_overrides(self):
        write_db(self.path / 'lpgbt_calibration.db', self.rows)
        write_csv(self.path / 'lpgbt_calibration.csv', self.rows)
        with patch.dict(os.environ, {cal.CALIBRATION_FILE_ENV: ''}):
            self.assertEqual(cal.find_calibration_file(self.path).name, 'lpgbt_calibration.db')
        with patch.dict(os.environ, {cal.CALIBRATION_FILE_ENV: str(self.path / 'lpgbt_calibration.csv')}):
            self.assertEqual(cal.find_calibration_file(self.path).name, 'lpgbt_calibration.csv')
        with patch.dict(os.environ, {cal.CALIBRATION_FILE_ENV: str(self.path / 'missing.db')}):
            self.assertIsNone(cal.find_calibration_file(self.path))

    def test_known_chip_gets_its_own_coefficients(self):
        write_db(self.path / 'lpgbt_calibration.db', self.rows)
        result = cal.calibration_for_chip(0xD22DB821, self.path / 'lpgbt_calibration.db')
        self.assertTrue(result.per_chip)
        self.assertEqual(result.chipid, CHIP)
        self.assertEqual(result.coefficients['VREF_OFFSET'], 142.8)
        self.assertIn('per-chip temperature calibration, data version 2', result.describe())
        # Each call gives a separate object, so two readers keep separate temperatures.
        again = cal.calibration_for_chip(CHIP.lower(), self.path / 'lpgbt_calibration.db')
        self.assertIsNot(again, result)
        self.assertEqual(again.coefficients, result.coefficients)

    def test_unknown_chip_unread_id_and_missing_file_use_the_average(self):
        write_db(self.path / 'lpgbt_calibration.db', self.rows)
        unknown = cal.calibration_for_chip(0x12345678, self.path / 'lpgbt_calibration.db')
        self.assertFalse(unknown.per_chip)
        self.assertEqual(unknown.coefficients, cal.AVERAGE_COEFFICIENTS)
        self.assertIn('not in lpgbt_calibration.db', unknown.describe())
        self.assertIn('could not be read', cal.calibration_for_chip(None).describe())
        self.assertIn('could not be read', cal.calibration_for_chip(0).describe())
        with patch.object(cal, 'find_calibration_file', lambda: None):
            self.assertIn('no lpgbt_calibration.db', cal.calibration_for_chip(CHIP).describe())

    def test_unreadable_file_falls_back(self):
        bad = self.path / 'lpgbt_calibration.db'
        bad.write_bytes(b'not a database')
        result = cal.calibration_for_chip(CHIP, bad)
        self.assertFalse(result.per_chip)
        self.assertIn('cannot read', result.describe())


class FormulaTests(unittest.TestCase):
    def setUp(self):
        self.c = cal.LpgbtCalibration(CHIP, CHIP_COEFFICIENTS, 'database', '2')

    def test_first_estimate_uses_the_0_degree_vref_code(self):
        self.assertIsNone(self.c.temperature_c)
        self.assertEqual(self.c.vref_tune(), round(142.8))
        self.assertAlmostEqual(self.c.uncalibrated_vref_temperature(500), 500 * 0.4392 - 197.7)

    def test_vref_follows_the_temperature(self):
        self.c.set_temperature(30.0)
        self.assertEqual(self.c.vref_tune(), round(-0.2829 * 30 + 142.8))
        self.assertEqual(cal.LpgbtCalibration(coefficients={'VREF_OFFSET': 400.0}).vref_tune(), 255)
        self.assertEqual(cal.LpgbtCalibration(coefficients={'VREF_OFFSET': -5.0}).vref_tune(), 0)

    def test_temperature_matches_the_cern_formula(self):
        self.c.set_temperature(27.0)
        for code in (400, 470, 520, 600):
            self.assertAlmostEqual(self.c.temperature(code),
                                   reference_temperature(CHIP_COEFFICIENTS, code, 27.0), places=9)

    def test_implausible_readings_are_not_used(self):
        self.c.set_temperature(25.0)
        for bad in (float('nan'), float('inf'), -200.0, 400.0, None):
            self.assertFalse(self.c.set_temperature(bad))
        self.assertEqual(self.c.temperature_c, 25.0)


class FakeLpgbt:
    """Records register writes for one lpGBT and answers ADC conversions.

    The temperature sensor reads `code_at_0c` with VREF at its 0 degC code and `code_tuned` once
    VREF has been retuned.
    """

    def __init__(self, calibration, code_at_0c=520, code_tuned=505, other_code=400):
        self.calibration = calibration
        self.code_at_0c, self.code_tuned, self.other_code = code_at_0c, code_tuned, other_code
        self.writes = []
        self.regs = {}

    def code(self):
        if self.regs.get(Reg.ADCSELECT.address, 0) >> 4 != 14:
            return self.other_code
        at_0c = self.regs.get(Reg.VREFTUNE.address) == self.calibration.vref_tune(0.0)
        return self.code_at_0c if at_0c else self.code_tuned

    def config_write(self, eth, reg_addr, value_list, which_csm, lpgbt_addr, verbose=False):
        self.writes.append((reg_addr, list(value_list)))
        if reg_addr == Reg.ADCSTATUSH.address:  # monitor_readers reads the status this way
            code = self.code()
            return [Reg.ADCSTATUSH.ADCDONE.bit_mask | (code >> 8), code & 0xFF]
        self.regs[reg_addr] = value_list[0]
        return list(value_list)

    def vreftune_writes(self):
        return [values[0] for reg, values in self.writes if reg == Reg.VREFTUNE.address]


class ReaderIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt5 import QtWidgets
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def tab(self):
        def cell():
            return SimpleNamespace(
                SCA_temp_label=[], SCA_temp_unit=[], SCA_mapping=[], SCA_ADC_input=[],
                lpGBT_list=[SimpleNamespace(
                    address=address, lpGBT_monitor_index=[12, 14], lpGBT_monitor_ADCmon=[16, 0],
                    lpGBT_monitor_label=['VDD', 'Temp'], lpGBT_monitor_unit=['V', 'C'],
                ) for address in (115, 117)],
            )
        return SimpleNamespace(eth=object(), get_csv_filename=lambda: 'x.csv', get_scan_count=lambda: 1,
                               get_transID=lambda: 1, CSM_count=1,
                               checkbox_list=[SimpleNamespace(isChecked=lambda: True)],
                               cell_list=[cell()])

    def expected_first_two(self, calibration):
        """Readings of the first two scans: the estimate with VREF at the 0 degC code tunes VREF."""
        reference = cal.LpgbtCalibration(CHIP, CHIP_COEFFICIENTS, 'database')
        estimate = reference.uncalibrated_vref_temperature(520)
        first = reference_temperature(CHIP_COEFFICIENTS, 505, estimate)
        second = reference_temperature(CHIP_COEFFICIENTS, 505, first)
        return estimate, first, second

    def test_monitor_reader_tunes_vref_and_reports_calibrated_temperature(self):
        from monitor_readers import CSMMonitorReader
        reader = CSMMonitorReader(self.tab())
        messages = []
        reader.message_out.connect(messages.append)
        calibration = cal.LpgbtCalibration(CHIP, CHIP_COEFFICIENTS, 'database', '2')
        fake = FakeLpgbt(calibration)
        rows = []
        with patch('monitor_readers.lpgbt_config_write', fake.config_write), \
                patch.object(reader, 'read_lpgbt_chipid', lambda *a: 0xD22DB821), \
                patch('monitor_readers.calibration_for_chip',
                      lambda chipid: cal.LpgbtCalibration(CHIP, CHIP_COEFFICIENTS, 'database', '2')):
            for scan in range(2):
                reader.current_scan_row = {}
                reader.scan_csm(scan, 0)
                rows.append(dict(reader.current_scan_row))
        estimate, first, second = self.expected_first_two(calibration)
        temp_key = 'CSM0_lpGBT_master_115_Temp_display_C'
        self.assertAlmostEqual(float(rows[0][temp_key]), first, places=3)
        self.assertAlmostEqual(float(rows[1][temp_key]), second, places=3)
        # Master and slave keep their own estimate.
        master, slave = (reader.lpgbt_calibration_cache[(0, address)] for address in (115, 117))
        self.assertIsNot(master, slave)
        self.assertAlmostEqual(master.temperature_c, second, places=9)
        self.assertEqual(rows[0]['CSM0_lpGBT_master_115_Temp_raw_adc'], 505)
        # VREFTUNE: the 0 degC code for the estimate, then the code for the estimate, then for
        # the first calibrated reading. Both lpGBTs share the fake here.
        tune = fake.vreftune_writes()
        self.assertEqual(tune[:2], [round(142.8), round(-0.2829 * estimate + 142.8)])
        self.assertEqual(tune[-1], round(-0.2829 * first + 142.8))
        text = '\n'.join(messages)
        self.assertIn('CSM0 lpGBT115 CHIPID D22DB821', text)
        self.assertIn('per-chip temperature calibration, data version 2', text)
        self.assertIn('first temperature estimate', text)

    def test_live_window_tunes_vref_and_reports_calibrated_temperature(self):
        import live_csm_updater
        worker = live_csm_updater._CSMLiveWorker(self.tab(), [])
        worker._force_reconfigure_each_scan = False
        worker._log_every_n_scans = 1
        calibration = cal.LpgbtCalibration(CHIP, CHIP_COEFFICIENTS, 'database', '2')
        fake = FakeLpgbt(calibration)
        results = []
        with patch('live_csm_updater.lpgbt_config_write', fake.config_write), \
                patch('live_csm_updater.lpgbt_wait_adc_result', lambda *a, **k: fake.code()), \
                patch.object(worker, '_read_lpgbt_chipid', lambda *a: 0xD22DB821), \
                patch('live_csm_updater.calibration_for_chip', lambda chipid: calibration):
            for _scan in range(2):
                results.append(worker._measure_lpgbt_group(0, 'lpgbt_master'))
        estimate, first, second = self.expected_first_two(calibration)
        self.assertAlmostEqual(results[0]['Temp'], first, places=6)
        self.assertAlmostEqual(results[1]['Temp'], second, places=6)
        tune = fake.vreftune_writes()
        self.assertEqual(tune[:2], [round(142.8), round(-0.2829 * estimate + 142.8)])
        self.assertEqual(tune[-1], calibration.vref_tune())

    def test_failed_estimate_still_measures_and_retries(self):
        from monitor_readers import CSMMonitorReader
        reader = CSMMonitorReader(self.tab())
        calibration = cal.LpgbtCalibration(CHIP, CHIP_COEFFICIENTS, 'database')
        fake = FakeLpgbt(calibration, code_at_0c=1023)  # a full-scale reading: not a temperature
        messages = []
        reader.message_out.connect(messages.append)
        with patch('monitor_readers.lpgbt_config_write', fake.config_write), \
                patch.object(reader, 'read_lpgbt_chipid', lambda *a: None), \
                patch('monitor_readers.calibration_for_chip', lambda chipid: calibration):
            reader.current_scan_row = {}
            reader.scan_csm(0, 0)
            # The reading is still shown, but VREF stays at the 0 degC code and the next scan
            # estimates again.
            self.assertTrue(math.isfinite(float(reader.current_scan_row['CSM0_lpGBT_master_115_Temp_display_C'])))
            self.assertIsNone(calibration.temperature_c)
            self.assertEqual(set(fake.vreftune_writes()), {round(142.8)})
            self.assertIn('implausible temperature estimate', '\n'.join(messages))
            fake.code_at_0c = 520
            reader.current_scan_row = {}
            reader.scan_csm(1, 0)
        self.assertIsNotNone(calibration.temperature_c)
        self.assertNotEqual(fake.vreftune_writes()[-1], round(142.8))


@unittest.skipUnless(cal.find_calibration_file(), 'no lpgbt_calibration.db or .csv in GUI_DAQ')
class RealFileTests(unittest.TestCase):
    def test_our_csm_chips_are_in_the_file(self):
        cal._cache.clear()
        for chipid in ('32ADB57F', '92AB1523', 'F2AEA268', '5AA93C3F', 'D22DB821'):
            result = cal.calibration_for_chip(chipid)
            self.assertTrue(result.per_chip, result.describe())
        self.assertAlmostEqual(cal.calibration_for_chip('D22DB821').coefficients['VREF_OFFSET'], 142.8)


if __name__ == '__main__':
    unittest.main()
