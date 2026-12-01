from pathlib import Path

from PyQt5 import QtCore, QtWidgets
from capture_settings_ini import sync_capture_settings
from PyQt5.QtCore import Qt
from csv_filename_utils import compose_sca_live_filename, read_chamber_names_from_capture_settings
from live_mezz_updater import SelectedMezzWindow, _SCALiveController
from sum_file_handler import sum_file_handler
from TDCreg import *


class pop_mezz_live(QtWidgets.QDialog):
    def __init__(self, sca_tab, parent=None):
        super().__init__(parent)
        self.sca_tab = sca_tab
        self.n_csm = sca_tab.CSM_count
        self.n_mezz = sca_tab.mezz_per_CSM
        self.eth = sca_tab.eth
        self.active_windows = []
        self._live_controller = None
        self._active_mezz = None
        self.csm_checkboxes = []
        self.setWindowFlags(
            Qt.Window
            | Qt.WindowTitleHint
            | Qt.WindowSystemMenuHint
        )
        self.setWindowTitle("Mezz live monitor")
        self.setup_UI()
        self.resize(800, 500)

    def setup_UI(self):
        sectionLayout = QtWidgets.QVBoxLayout(self)

        # --- Add some space at the very top ---
        sectionLayout.addSpacing(20)

        # --- Row 1: Label + Float input box side by side ---
        spinRow = QtWidgets.QHBoxLayout()
        label = QtWidgets.QLabel("Update frequency (s):")
        spinRow.addWidget(label)

        self.int_box = QtWidgets.QSpinBox()
        self.int_box.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
        # allow integer input only
        self.int_box.setRange(1, 3600)    # min and max values
        self.int_box.setSingleStep(1)      # step when clicking arrows
        self.int_box.setValue(10)           # default value
        spinRow.addWidget(self.int_box)

        for csm_index in range(self.n_csm):
            csm_checkbox = QtWidgets.QCheckBox(f"CSM{csm_index}")
            spinRow.addWidget(csm_checkbox)
            self.csm_checkboxes.append(csm_checkbox)

        self.select_mezz_button = QtWidgets.QPushButton("Select mezz")
        self.select_mezz_button.clicked.connect(self.select_mezz_from_reference)
        spinRow.addWidget(self.select_mezz_button)
        
        # keep label and box together
        spinRow.addStretch(1)
        sectionLayout.addLayout(spinRow)

        sectionLayout.addSpacing(20)

        # --- Checkbox grid window ---
        buttonWindow = QtWidgets.QWidget()
        buttonWindow.setSizePolicy(QtWidgets.QSizePolicy.MinimumExpanding,
                                QtWidgets.QSizePolicy.Preferred)
        self.gridLayout = QtWidgets.QGridLayout(buttonWindow)
        self.mezz_checkboxes = []

        row = 0
        column = 0
        for j in range(self.n_csm):
            for i in range(self.n_mezz):
                mezz_no = i + self.n_mezz * j
                checkbox = QtWidgets.QCheckBox(f'Mezz{mezz_no}')
                self.gridLayout.addWidget(checkbox, row, column)
                self.mezz_checkboxes.append((mezz_no, checkbox))
                column += 1
                if column == 10:
                    row += 1
                    column = 0

        for csm_index, csm_checkbox in enumerate(self.csm_checkboxes):
            start_mezz = csm_index * self.n_mezz
            end_mezz = start_mezz + self.n_mezz - 1
            csm_checkbox.toggled.connect(
                lambda checked, start=start_mezz, end=end_mezz: self._set_mezz_range_checked(start, end, checked)
            )

        # Add the button window under everything else
        sectionLayout.addWidget(buttonWindow)

        sectionLayout.addSpacing(20)

        view_row = QtWidgets.QHBoxLayout()
        self.view_button = QtWidgets.QPushButton("View")
        self.view_button.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
        self.view_button.clicked.connect(self.open_selected_mezz_window)
        view_row.addWidget(self.view_button)
        sectionLayout.addLayout(view_row)

    def _set_mezz_range_checked(self, start_mezz, end_mezz, checked):
        for mezz_no, checkbox in self.mezz_checkboxes:
            if start_mezz <= mezz_no <= end_mezz:
                checkbox.setChecked(checked)

    def _set_csm_mezz_selection(self, csm_index, maximum_mezz):
        """Select exactly local mezzanines 0..maximum_mezz for one CSM."""
        start_mezz = csm_index * self.n_mezz
        last_mezz = start_mezz + self.n_mezz - 1
        self._set_mezz_range_checked(start_mezz, last_mezz, False)

        maximum_mezz = min(int(maximum_mezz), self.n_mezz - 1)
        if maximum_mezz >= 0:
            self._set_mezz_range_checked(start_mezz, start_mezz + maximum_mezz, True)

        if 0 <= csm_index < len(self.csm_checkboxes):
            csm_checkbox = self.csm_checkboxes[csm_index]
            csm_checkbox.blockSignals(True)
            csm_checkbox.setChecked(maximum_mezz == self.n_mezz - 1)
            csm_checkbox.blockSignals(False)

    @staticmethod
    def _normalize_chamber_name(chamber_name):
        chamber_name = str(chamber_name or "").strip().lower()
        if "bee1" in chamber_name and "bee1_" not in chamber_name:
            chamber_name = chamber_name.replace("bee1", "bee1_", 1)
        return chamber_name

    def select_mezz_from_reference(self):
        """Read chamber reference files and apply their mezzanine ranges."""
        settings_path = Path(__file__).resolve().parent / "capture_settings.ini"
        settings = QtCore.QSettings(str(settings_path), QtCore.QSettings.IniFormat)
        chamber_names = [
            self._normalize_chamber_name(settings.value("run/test_chamber_1", "", type=str)),
            self._normalize_chamber_name(settings.value("run/test_chamber_2", "", type=str)),
        ]
        if not any(chamber_names):
            print("please enter chamber name in either CSM")
            return

        hv_status = settings.value("run/hv_status", "OFF", type=str).strip().upper()
        run_no = "00523966" if hv_status == "ON" else "00523968"
        reference_root = Path(__file__).resolve().parents[2] / "mdtphase2_ref" / run_no

        for csm_index, chamber_name in enumerate(chamber_names):
            setting_key = f"run/chamber_{csm_index + 1}_mezz_num"
            if not chamber_name:
                settings.remove(setting_key)
                continue

            reference_path = reference_root / f"run{run_no}_{chamber_name}.sum"
            if not reference_path.is_file():
                settings.remove(setting_key)
                print(f"reference data not found for CSM{csm_index}: {reference_path}")
                continue

            try:
                maximum_mezz = sum_file_handler(str(reference_path)).maximum_mezz()
            except Exception as error:
                settings.remove(setting_key)
                print(f"failed to read reference data for CSM{csm_index}: {error}")
                continue

            if maximum_mezz is None:
                settings.remove(setting_key)
                print(f"no Mezz data found for CSM{csm_index}: {reference_path}")
                continue

            settings.setValue(setting_key, maximum_mezz)
            self._set_csm_mezz_selection(csm_index, maximum_mezz)

        sync_capture_settings(settings)

    def update_labels(self):
        """Update all labels with current values from mezz_inst."""
        for var_name in self.widgets:
            binary_val = getattr(self.mezz_inst, var_name)
            self.widgets[var_name].setText(str(int(binary_val, 2)))  # Update label text

    def _compose_csv_filename(self, selected_mezz):
        if not selected_mezz:
            return 'sca_monitor.csv'
        chambers = read_chamber_names_from_capture_settings()
        return compose_sca_live_filename(chambers=chambers, mezz_numbers=selected_mezz)

    def open_selected_mezz_window(self):
        selected_mezz = [mezz_no for mezz_no, checkbox in self.mezz_checkboxes if checkbox.isChecked()]
        if not selected_mezz:
            QtWidgets.QMessageBox.warning(self, "No mezz selected", "Please select at least one mezz card.")
            return

        selected_mezz.sort()
        if self._live_controller is not None:
            if self._active_mezz != selected_mezz:
                QtWidgets.QMessageBox.information(
                    self,
                    "Live monitor active",
                    "Close the current live windows before opening a different mezz set.",
                )
                return
            for window in self.active_windows:
                window.show()
                window.raise_()
                window.activateWindow()
            return

        self._active_mezz = selected_mezz
        csv_filename = self._compose_csv_filename(selected_mezz)
        self._live_controller = _SCALiveController(
            selected_mezz,
            self.n_csm,
            self.n_mezz,
            self.eth,
            self.int_box.value(),
            csv_filename,
            parent=self,
        )
        self._live_controller.start()

        dialog = SelectedMezzWindow(
            selected_mezz,
            self._live_controller,
            None
        )
        dialog.setModal(False)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.finished.connect(lambda _result, dlg=dialog: self.on_display_window_closed(dlg))
        dialog.destroyed.connect(lambda _=None, dlg=dialog: self.on_display_window_closed(dlg))
        dialog.show()
        self.raise_()
        self.activateWindow()

        self.active_windows.append(dialog)

        # Clear the current selection after opening the display window.
        for mezz_no, checkbox in self.mezz_checkboxes:
            if mezz_no in selected_mezz:
                checkbox.setChecked(False)

    def on_display_window_closed(self, dialog):
        if dialog in self.active_windows:
            self.active_windows.remove(dialog)
        if not self.active_windows:
            if self._live_controller is not None:
                self._live_controller.stop()
                self._live_controller = None
            self._active_mezz = None

    def open_dialog(self, dialog_class, *args):
        # print(f"Opening dialog {dialog_class.__name__} with args: {args}")
        dialog = dialog_class(*args)
        dialog.exec_()
        return 0

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            child = self.childAt(event.pos())
            if not isinstance(child, (QtWidgets.QCheckBox, QtWidgets.QPushButton, QtWidgets.QSpinBox)):
                self.raise_()
                self.activateWindow()

        super().mousePressEvent(event)

    def closeEvent(self, event):
        for window in list(self.active_windows):
            window.close()
        self.active_windows.clear()
        if self._live_controller is not None:
            self._live_controller.stop()
            self._live_controller = None
        self._active_mezz = None
        event.accept()
