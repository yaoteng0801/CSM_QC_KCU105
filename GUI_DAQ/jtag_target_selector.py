"""Asynchronous, read-only JTAG discovery and XCKU target selection."""
import json
from pathlib import Path
import re
import sys

from PyQt5 import QtCore, QtWidgets

try:
    from vivado_programmer import find_vivado_tools
except ImportError:
    # Upstream c374269 imports vivado_programmer.py but did not commit it. Until it
    # does, the rest of the GUI runs and only Vivado/XSDB programming and JTAG scans
    # report the missing file (callers already catch OSError).
    def _vivado_programmer_missing(*_args, **_kwargs):
        raise OSError("vivado_programmer.py is missing from GUI_DAQ (not in upstream c374269)")

    find_vivado_tools = _vivado_programmer_missing


class JtagTargetSelector(QtWidgets.QWidget):
    selection_changed = QtCore.pyqtSignal(str, str)
    message = QtCore.pyqtSignal(str)
    scan_finished = QtCore.pyqtSignal()
    state_changed = QtCore.pyqtSignal()

    def __init__(self, parent=None, *, version_callback, log_dir, can_scan=None):
        super().__init__(parent)
        self.version_callback = version_callback
        self.log_dir = Path(log_dir)
        self.can_scan = can_scan
        self._process = None
        self._log = None
        self._output = ''
        self._preferred = ('', 'xcku035_0')
        self._close_callback = None
        self._cancelled = False
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.combo = QtWidgets.QComboBox()
        self.combo.setMinimumWidth(290)
        self.combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
        self.combo.setPlaceholderText('Scanning required')
        self.combo.setToolTip('Select the JTAG adapter and XCKU FPGA to program.')
        layout.addWidget(self.combo, 1)
        self.scan_button = QtWidgets.QPushButton('Scan')
        self.scan_button.setToolTip('Read connected FPGA identities without programming.')
        layout.addWidget(self.scan_button)
        self.combo.currentIndexChanged.connect(self._selection_changed)
        self.scan_button.clicked.connect(self.scan)

    def is_scanning(self):
        return self._process is not None

    def selected_target(self):
        data = self.combo.currentData()
        return dict(data) if isinstance(data, dict) else None

    def set_preferred(self, uid, device='xcku035_0'):
        self._preferred = (str(uid or ''), str(device or 'xcku035_0'))

    def _selection_changed(self, _index):
        target = self.selected_target()
        if target:
            self._preferred = (target['uid'], target['device'])
            self.selection_changed.emit(*self._preferred)
        self.state_changed.emit()

    def apply_results(self, result):
        self.combo.blockSignals(True)
        self.combo.clear()
        seen = set()
        for target in result.get('targets', []):
            uid = str(target.get('uid', '')).strip()
            device = str(target.get('device', '')).strip()
            key = (uid, device)
            if not uid or key in seen or not re.fullmatch(r'xcku[0-9a-z]+_\d+', device, re.I):
                continue
            seen.add(key)
            self.combo.addItem(f'{uid} — {device}', {'uid': uid, 'device': device})
        selected = next((index for index in range(self.combo.count())
                         if tuple(self.combo.itemData(index)[key] for key in ('uid', 'device')) == self._preferred), -1)
        if selected < 0 and self.combo.count() == 1:
            selected = 0
        self.combo.setCurrentIndex(selected)
        self.combo.setPlaceholderText('Select an XCKU FPGA' if seen else 'No XCKU FPGA found')
        self.combo.blockSignals(False)
        self._selection_changed(selected)
        elapsed = result.get('elapsed_s')
        timing = f' in {elapsed:.1f} s' if isinstance(elapsed, (int, float)) else ''
        self.message.emit(f'Found {len(seen)} XCKU target(s){timing}.')
        for error in result.get('errors', []):
            self.message.emit(f'JTAG scan: {error}')

    def scan(self):
        if self.is_scanning():
            return False
        if self.can_scan is not None and not self.can_scan():
            self.message.emit('Finish the current setup before scanning JTAG targets.')
            return False
        try:
            tools = find_vivado_tools(self.version_callback())
            self.log_dir.mkdir(parents=True, exist_ok=True)
            stamp = QtCore.QDateTime.currentDateTime().toString('yyyyMMdd_HHmmss_zzz')
            self.scan_log_path = self.log_dir / f'jtag_scan_{stamp}.txt'
            self._log = self.scan_log_path.open('w', buffering=1)
        except (OSError, ValueError) as error:
            self.message.emit(f'JTAG scan could not start: {error}')
            return False
        self._output = ''
        self._cancelled = False
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.blockSignals(False)
        self.combo.setPlaceholderText('Scanning JTAG…')
        self.combo.setEnabled(False)
        self.scan_button.setEnabled(False)
        self.scan_button.setText('Scanning…')
        process = QtCore.QProcess(self)
        self._process = process
        self.state_changed.emit()
        process.setProcessChannelMode(QtCore.QProcess.MergedChannels)
        process.readyReadStandardOutput.connect(self._read_output)
        process.finished.connect(self._finished)
        process.errorOccurred.connect(self._process_error)
        process.setWorkingDirectory(str(self.log_dir))
        args = [str(Path(__file__).with_name('vivado_programmer.py')), '--scan',
                '--vivado', str(tools.executable), '--hw-server', str(tools.hw_server)]
        self.message.emit(f'Scanning JTAG adapters in the background. Log: {self.scan_log_path}')
        process.start(sys.executable, args)
        return True

    def _read_output(self):
        if self._process is None:
            return
        text = bytes(self._process.readAllStandardOutput()).decode('utf-8', errors='replace')
        if self._log is not None:
            self._log.write(text)
        self._output = (self._output + text)[-65536:]

    def _process_error(self, error):
        if error == QtCore.QProcess.FailedToStart:
            self._finished(-1, QtCore.QProcess.CrashExit)

    def _finished(self, code, _status):
        process = self._process
        if process is None:
            return
        self._read_output()
        self._process = None
        if self._log is not None:
            self._log.close()
            self._log = None
        self.combo.setEnabled(True)
        self.scan_button.setEnabled(True)
        self.scan_button.setText('Scan')
        result = None
        if code == 0:
            for line in self._output.splitlines():
                if line.startswith('MINIDAQ_SCAN_RESULT '):
                    try:
                        result = json.loads(line[len('MINIDAQ_SCAN_RESULT '):])
                    except (ValueError, TypeError):
                        pass
        if isinstance(result, dict):
            self.apply_results(result)
        else:
            self.combo.setPlaceholderText('Scan cancelled' if self._cancelled else 'Scan failed — retry')
            self.message.emit(f'JTAG scan {"cancelled" if self._cancelled else "failed"}. Log: {self.scan_log_path}')
        process.deleteLater()
        self.state_changed.emit()
        self.scan_finished.emit()
        callback, self._close_callback = self._close_callback, None
        if callback is not None:
            QtCore.QTimer.singleShot(0, callback)

    def cancel(self, on_finished=None):
        if not self.is_scanning():
            if on_finished is not None:
                QtCore.QTimer.singleShot(0, on_finished)
            return
        self._cancelled = True
        self._close_callback = on_finished
        process = self._process
        process.terminate()
        QtCore.QTimer.singleShot(8000, lambda: process.kill() if self._process is process else None)
