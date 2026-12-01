from PyQt5 import QtCore, QtWidgets
from PyQt5.QtCore import QMetaObject, QThread, Qt
from PyQt5.QtWidgets import QLabel, QHBoxLayout, QVBoxLayout
from collections import deque
from pathlib import Path
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
import os,math,time,csv
import numpy as np


def _env_int(name, default, minimum=1):
    value = os.environ.get(name, str(default))
    try:
        parsed = int(str(value).strip())
    except Exception:
        parsed = int(default)
    return max(int(minimum), parsed)


def _env_flag(name, default=False):
    value = os.environ.get(name)
    if value is None:
        return bool(default)
    return str(value).strip().lower() not in {'0', 'false', 'no', 'off'}

def format_csv_text(value, unit):
    try:
        v = float(value)
    except Exception:
        return ''
    if math.isnan(v):
        return 'nan'
    if unit == 'C':
        return f'{v:.2f}'
    return f'{v:.3f}'


def sanitize_csv_name(text):
    return str(text).strip().replace(' ', '_')

def set_yAxis_move(ax, data):
    valid_data = [v for v in data if not np.isnan(v) and v < 1e3 and v > 0]
    if valid_data:
        vmin = min(valid_data)
        vmax = max(valid_data)
        if vmin == vmax:
            vmin *= 0.8
            vmax *= 1.2
        else:
            vmin *= 0.8
            vmax *= 1.4
        ax.set_ylim(vmin, vmax)


def sanitize_value(value, low, high):
    if value is None:
        return np.nan
    try:
        v = float(value)
    except (TypeError, ValueError):
        return np.nan
    if np.isnan(v) or np.isinf(v):
        return np.nan
    if v < low or v > high:
        return np.nan
    return v

LOW_LOAD_PROFILE = str(os.environ.get('MINIDAQ_LOW_LOAD', '1')).strip().lower() not in {'0', 'false', 'no'}
LIVE_USE_PRECISE_TIMER = _env_flag('MINIDAQ_LIVE_PRECISE_TIMER', default=not LOW_LOAD_PROFILE)
LIVE_HISTORY_POINTS = _env_int('MINIDAQ_LIVE_HISTORY_POINTS', 60 if LOW_LOAD_PROFILE else 100, minimum=20)
LIVE_CSV_FLUSH_ROWS = _env_int('MINIDAQ_LIVE_CSV_FLUSH_ROWS', 5 if LOW_LOAD_PROFILE else 1, minimum=1)
LIVE_REDRAW_DECIMATION = _env_int('MINIDAQ_LIVE_REDRAW_EVERY', 3 if LOW_LOAD_PROFILE else 1, minimum=1)
LIVE_LOG_EVERY_N_SCANS = _env_int('MINIDAQ_LIVE_LOG_EVERY_N_SCANS', 20 if LOW_LOAD_PROFILE else 1, minimum=1)
LIVE_UI_REFRESH_MS = _env_int('MINIDAQ_LIVE_UI_REFRESH_MS', 300 if LOW_LOAD_PROFILE else 200, minimum=50)

class _LiveMeasurementDriver(QtCore.QObject):
    def __init__(self, worker, update_interval_ms, parent=None):
        super().__init__(parent)
        self.worker = worker
        self.update_interval_ms = max(1, int(update_interval_ms))
        self._timer = None

    @QtCore.pyqtSlot()
    def start(self):
        if self._timer is None:
            self._timer = QtCore.QTimer(self)
            self._timer.setTimerType(QtCore.Qt.PreciseTimer if LIVE_USE_PRECISE_TIMER else QtCore.Qt.CoarseTimer)
            self._timer.timeout.connect(self.worker.request_measurement)
        if not self._timer.isActive():
            self._timer.start(self.update_interval_ms)
            QtCore.QTimer.singleShot(0, self.worker.request_measurement)

    @QtCore.pyqtSlot()
    def stop(self):
        if self._timer is not None and self._timer.isActive():
            self._timer.stop()