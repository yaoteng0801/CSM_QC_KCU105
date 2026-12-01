from pathlib import Path

from PyQt5 import QtWidgets
from PyQt5.QtCore import Qt

from csv_filename_utils import compose_csm_live_filename, read_chamber_names_from_capture_settings
from live_csm_updater import CSMLiveGroupWindow, _CSMLiveController


class pop_csm_live(QtWidgets.QDialog):
    def __init__(self, csm_tab, parent=None):
        super().__init__(parent)
        self.csm_tab = csm_tab
        self.active_windows = []
        self._live_controller = None
        self._active_specs = None
        self.setWindowFlags(
            Qt.Window
            | Qt.WindowTitleHint
            | Qt.WindowSystemMenuHint
        )
        self.setWindowTitle("CSM live monitor")
        self.setup_UI()
        self.resize(820, 360)

    def setup_UI(self):
        sectionLayout = QtWidgets.QVBoxLayout(self)
        sectionLayout.addSpacing(16)

        spinRow = QtWidgets.QHBoxLayout()
        spinRow.addWidget(QtWidgets.QLabel("Update frequency (s):"))

        self.update_spin = QtWidgets.QSpinBox()
        self.update_spin.setRange(1, 3600)
        self.update_spin.setValue(10)
        self.update_spin.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
        spinRow.addWidget(self.update_spin)
        spinRow.addStretch(1)

        sectionLayout.addLayout(spinRow)

        sectionLayout.addSpacing(12)

        buttonWindow = QtWidgets.QWidget()
        buttonWindow.setSizePolicy(QtWidgets.QSizePolicy.MinimumExpanding, QtWidgets.QSizePolicy.Preferred)
        self.gridLayout = QtWidgets.QGridLayout(buttonWindow)
        self.gridLayout.setHorizontalSpacing(14)
        self.gridLayout.setVerticalSpacing(10)

        self.component_boxes = []

        component_entries = [
            ("CSM0", [(0, "csm")], 0, 0),
            ("CSM1", [(1, "csm")], 1, 0),
            ("CSM0 LpGBT master", [(0, "lpgbt_master")], 0, 1),
            ("CSM0 LpGBT slave", [(0, "lpgbt_slave")], 1, 1),
            ("CSM1 LpGBT master", [(1, "lpgbt_master")], 0, 2),
            ("CSM1 LpGBT slave", [(1, "lpgbt_slave")], 1, 2),
        ]
        # map specs -> human label for CSV naming
        self.spec_label_map = {}
        for label, specs, row, column in component_entries:
            checkbox = QtWidgets.QCheckBox(label)
            checkbox.setChecked(True)
            self.gridLayout.addWidget(checkbox, row, column)
            self.component_boxes.append((checkbox, specs))
            for spec in specs:
                self.spec_label_map[spec] = label

        sectionLayout.addWidget(buttonWindow)
        sectionLayout.addSpacing(16)

        view_row = QtWidgets.QHBoxLayout()
        self.view_button = QtWidgets.QPushButton("View")
        self.view_button.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
        self.view_button.clicked.connect(self.open_selected_components)
        view_row.addWidget(self.view_button)
        sectionLayout.addLayout(view_row)

    def _selected_specs(self):
        selections = []
        for checkbox, group_specs in self.component_boxes:
            if checkbox.isChecked():
                for spec in group_specs:
                    selections.append((spec, checkbox.text()))
        return selections

    def _compose_csv_filename(self, selected_labels):
        chambers = read_chamber_names_from_capture_settings()
        return compose_csm_live_filename(chambers=chambers, component_labels=selected_labels)

    def open_selected_components(self):
        selections = self._selected_specs()
        if not selections:
            QtWidgets.QMessageBox.warning(self, "No component selected", "Please select at least one component.")
            return

        # Preserve checkbox UI order so paging order follows the intended grouping.
        ordered_unique = []
        seen = set()
        for spec, label in selections:
            key = (spec, label)
            if key in seen:
                continue
            seen.add(key)
            ordered_unique.append((spec, label))

        selected_specs = [spec for spec, _label in ordered_unique]
        selected_labels = [label for _spec, label in ordered_unique]
        if self._live_controller is not None:
            if self._active_specs != selected_specs:
                QtWidgets.QMessageBox.information(
                    self,
                    "Live monitor active",
                    "Close the current live windows before opening a different component set.",
                )
                return
            for window in self.active_windows:
                window.show()
                window.raise_()
                window.activateWindow()
            return

        self._active_specs = selected_specs
        self._live_controller = _CSMLiveController(self.csm_tab, selected_specs, self.update_spin.value(), parent=self)
        self._live_controller.start()
        csv_filename = self._compose_csv_filename(selected_labels)
        window = CSMLiveGroupWindow(selected_specs, selected_labels, self._live_controller, csv_filename, parent=self)
        window.setModal(False)
        window.setAttribute(Qt.WA_DeleteOnClose)
        window.finished.connect(lambda _result, win=window: self.on_live_window_closed(win))
        window.destroyed.connect(lambda _=None, win=window: self.on_live_window_closed(win))
        self.active_windows.append(window)
        window.show()
        self.raise_()
        self.activateWindow()

    def on_live_window_closed(self, window):
        if window in self.active_windows:
            self.active_windows.remove(window)
        if not self.active_windows:
            if self._live_controller is not None:
                self._live_controller.stop()
                self._live_controller = None
            self._active_specs = None

    def closeEvent(self, event):
        for window in list(self.active_windows):
            window.close()
        self.active_windows.clear()
        if self._live_controller is not None:
            self._live_controller.stop()
            self._live_controller = None
        self._active_specs = None
        event.accept()
