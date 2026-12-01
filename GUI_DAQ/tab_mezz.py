# pop_mezz.py

from PyQt5 import QtCore, QtGui, QtWidgets

from TDC_config_low_level_function import *

from SCA_share import *
from TDCreg import *
from CSMreg import *
from pop_single_mezz import pop_single_mezz
from pop_mezz_setup import pop_mezz_setup
from pop_jtag_debug import JTAGDebugDialog
from sca_transaction_ids import next_sca_transaction_id
from SequentialWorker import SequentialManager
from mezz_yaml import apply_mezz_yaml, load_mezz_yaml
from sum_file_handler import sum_file_handler
from sync_utils import (
    ListenerSet,
    set_checkbox_checked,
    set_indicator_state,
    set_line_edit_text,
    set_widget_stylesheet,
)

import os
import time

CAPTURE_SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "capture_settings.ini")
REFERENCE_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "mdtphase2_ref"))


class tab_mezz(object):


    def __init__(self, MainWindow,eth):
        self.eth = eth
        self.transID = 1
        self.CSM_per_MiniDAQ = 2
        self.mezz_per_CSM = 20
        self.gpio_tdc_mapping = [10, 14, 1, 13, 17, 6, 26, 20, 12, 19, 23, 15, 27, 24, 21, 18, 28, 16, 25, 22]
        self.gpio_output_bit = self.gpio_tdc_mapping+[29]
        self.jtag_gen = JTAGTAPController()
        self.CSM_list = []
        for i in range(self.CSM_per_MiniDAQ):
            self.CSM_list.append(CSMreg())
        self._geometry_sync_callback = None
        self._geometry_load_callback = None
        self._scan_selection_method = "chamber-depend"
        self._csm_reload_callback = None
        self._suspend_geometry_sync = False
        self._last_mezz_scan_failed_checked = []
        self._one_tap_manager = None
        self._one_tap_buttons = []
        self._one_tap_enabled_states = {}
        self._one_tap_inputs_disabled = False
        self._tdc_input_restore_masks = {}
        self.spec_file = ""
        self.mezz_indicator_listeners = ListenerSet()
        self.checkbox_state_listeners = ListenerSet()
        self.checkbox_style_listeners = ListenerSet()
        self.check_all_state_listeners = ListenerSet()
        self.spec_file_listeners = ListenerSet()
        self.use_spec_listeners = ListenerSet()
        self.asd_main_thr_listeners = ListenerSet()
        
        

        self.setup_UI(MainWindow) 
        

        
    def setup_UI(self, MainWindow):
        sectionLayout = QtWidgets.QVBoxLayout(MainWindow)
        buttonWindow = QtWidgets.QWidget()
        buttonWindow.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
        self.gridLayout = QtWidgets.QGridLayout(buttonWindow)
        self.gridLayout.setHorizontalSpacing(12)

        # Create checkboxes linked to self.TDC_enable.
        self.csm_checkbox_list = []  # self.csm_checkbox_list[CSM][Mezz]
        self.csm_indicator_list = []
        # e.g. self.csm_indicator_list[CSM][Mezz][0] is TDC config status, [CSM][Mezz][1] is ASD status, 
        # [CSM][Mezz][2] is dline lock status
        self.check_all_checkboxes_list = []

        selection_group = QtWidgets.QGroupBox("Mezzanine Selection and Status")
        selection_layout = QtWidgets.QVBoxLayout(selection_group)
        selection_layout.setAlignment(QtCore.Qt.AlignTop)

        legend = QtWidgets.QGridLayout()
        legend.setHorizontalSpacing(18)
        legend.addWidget(
            QtWidgets.QLabel("<b>Indicators:</b> TDC config | ASD config | D-line lock"),
            0, 0,
        )
        legend.addWidget(
            QtWidgets.QLabel("Green = OK, red = error, gray = not checked"),
            0, 1,
        )
        legend.addWidget(
            QtWidgets.QLabel("Cyan mezz label = detected by Mezz Scan"),
            1, 0, 1, 2,
        )
        legend.setColumnStretch(1, 1)
        selection_layout.addLayout(legend)

        indicator_tooltips = (
            "TDC configuration/readback status",
            "ASD configuration/readback status",
            "D-line lock status",
        )

        for which_csm in range(self.CSM_per_MiniDAQ):
            single_csm_checkboxes = []
            single_csm_indicators = []

            first_mezz = which_csm * self.mezz_per_CSM
            last_mezz = first_mezz + self.mezz_per_CSM - 1
            csm_group = QtWidgets.QGroupBox(
                f"CSM{which_csm} — Mezz {first_mezz}–{last_mezz}"
            )
            csm_layout = QtWidgets.QGridLayout(csm_group)
            csm_layout.setHorizontalSpacing(8)
            csm_layout.setVerticalSpacing(6)

            check_all = QtWidgets.QCheckBox(f"Select all CSM{which_csm}")
            check_all.setChecked(
                all(bit == '1' for bit in self.CSM_list[which_csm].TDC_enable[0])
            )
            check_all.stateChanged.connect(
                lambda state, which_csm=which_csm:
                self.check_all_checkboxes(which_csm, state)
            )
            csm_layout.addWidget(check_all, 0, 0, 1, 10)
            self.check_all_checkboxes_list.append(check_all)
            self.check_all_checkbox = check_all

            for mezz in range(self.mezz_per_CSM):
                global_mezz = first_mezz + mezz
                mezz_widget = QtWidgets.QWidget()
                mezz_layout = QtWidgets.QVBoxLayout(mezz_widget)
                mezz_layout.setContentsMargins(2, 2, 2, 2)
                mezz_layout.setSpacing(3)

                checkbox = QtWidgets.QCheckBox(str(global_mezz))
                checkbox.setToolTip(f"Select Mezzanine {global_mezz}")
                checkbox.setChecked(self.CSM_list[which_csm].TDC_enable[0][mezz] == '1')
                checkbox.stateChanged.connect(
                    lambda state, which_csm=which_csm, idx=mezz:
                    self._on_checkbox_state_changed(which_csm, idx, state)
                )
                single_csm_checkboxes.append(checkbox)
                mezz_layout.addWidget(checkbox)

                indicator_layout = QtWidgets.QHBoxLayout()
                indicator_layout.setContentsMargins(0, 0, 0, 0)
                indicator_layout.setSpacing(5)
                color_indicators = []
                for tooltip in indicator_tooltips:
                    color_indicator = QtWidgets.QLabel()
                    color_indicator.setFixedSize(16, 16)
                    color_indicator.setToolTip(tooltip)
                    color_indicator.setStyleSheet("background-color: lightgray; border: 1px solid black;")
                    indicator_layout.addWidget(color_indicator)
                    color_indicators.append(color_indicator)
                indicator_layout.addStretch(1)
                mezz_layout.addLayout(indicator_layout)
                single_csm_indicators.append(color_indicators)

                grid_row = 1 + mezz // 10
                grid_column = mezz % 10
                csm_layout.addWidget(mezz_widget, grid_row, grid_column)
                csm_layout.setColumnStretch(grid_column, 1)

            self.csm_checkbox_list.append(single_csm_checkboxes)
            self.csm_indicator_list.append(single_csm_indicators)
            selection_layout.addWidget(csm_group)

        self.gridLayout.addWidget(selection_group, 0, 0)

        controls_widget = QtWidgets.QWidget()
        controls_widget.setMinimumWidth(270)
        controls_widget.setMaximumWidth(340)
        controls_layout = QtWidgets.QVBoxLayout(controls_widget)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(10)

        def action_button(text, slot):
            button = QtWidgets.QPushButton(text)
            button.setMinimumHeight(30)
            button.clicked.connect(slot)
            self._one_tap_buttons.append(button)
            return button

        yaml_group = QtWidgets.QGroupBox("TDC/ASD YAML Configuration")
        yaml_layout = QtWidgets.QGridLayout(yaml_group)
        self.use_spec = QtWidgets.QCheckBox("Use another TDC/ASD config")
        self.use_spec.toggled.connect(self._on_use_spec_toggled)
        yaml_layout.addWidget(self.use_spec, 0, 0, 1, 3)

        self.spec_file_box = QtWidgets.QLineEdit()
        self.spec_file_box.setPlaceholderText("Select a .yml or .yaml configuration")
        self.spec_file_box.textChanged.connect(self._on_spec_file_text_changed)
        yaml_layout.addWidget(self.spec_file_box, 1, 0, 1, 2)

        self.yml_browse = action_button("Browse…", self.open_yml_dialog)
        yaml_layout.addWidget(self.yml_browse, 1, 1)
        self.pushButton_apply_yaml = action_button(
            "Apply YAML settings", self.apply_selected_settings
        )
        yaml_layout.addWidget(self.pushButton_apply_yaml, 2, 0, 1, 3)
        controls_layout.addWidget(yaml_group)
        self._one_tap_buttons.extend((self.use_spec, self.spec_file_box))
        self._update_yaml_controls(False)

        control_group = QtWidgets.QGroupBox("Controls")
        control_layout = QtWidgets.QGridLayout(control_group)
        control_layout.addWidget(QtWidgets.QLabel("JTAG rate divider"), 0, 0)
        self.jtag_rate_spinbox = QtWidgets.QSpinBox()
        self.jtag_rate_spinbox.setValue(10)  # valid for mezz config, not FPGA bit files
        control_layout.addWidget(self.jtag_rate_spinbox, 0, 1)

        self.pushButton_reset_status = action_button(
            "Reset Selection and Status",
            self.reset_status,
        )
        control_layout.addWidget(self.pushButton_reset_status, 1, 0, 1, 2)

        self.pushButton_one_tap_setup = action_button(
            "one tap setup",
            self.oneTap_setup,
        )
        self.pushButton_one_tap_setup.setToolTip(
            "Scan and configure all detected mezzanines in a safe sequence."
        )
        control_layout.addWidget(self.pushButton_one_tap_setup, 2, 0, 1, 2)

        self.pushButton_scanID = action_button("Run Mezz Scan", self.mezz_scan)
        control_layout.addWidget(self.pushButton_scanID, 3, 0, 1, 2)

        self.pushButton_write_TDC_all = action_button(
            "Program Selected TDCs",
            self.write_TDC_all,
        )
        control_layout.addWidget(self.pushButton_write_TDC_all, 4, 0, 1, 2)

        self.pushButton_write_ASD_all = action_button(
            "Program Selected ASDs",
            self.write_ASD_all,
        )
        control_layout.addWidget(self.pushButton_write_ASD_all, 5, 0, 1, 2)

        self.pushButton_TDC_input_disable = action_button(
            "Disable TDC Inputs",
            lambda: self.TDC_input_config(False),
        )
        control_layout.addWidget(self.pushButton_TDC_input_disable, 6, 0, 1, 2)

        self.pushButton_global_reset = action_button(
            "Global Reset",
            self.fpga_global_reset,
        )
        control_layout.addWidget(self.pushButton_global_reset, 7, 0, 1, 2)

        self.pushButton_dline_status = action_button(
            "Update D-line Status",
            self.get_dline_status,
        )
        control_layout.addWidget(self.pushButton_dline_status, 8, 0, 1, 2)

        self.pushButton_TDC_input_enable = action_button(
            "Enable TDC Inputs",
            lambda: self.TDC_input_config(True, self._selected_yaml_path()),
        )
        control_layout.addWidget(self.pushButton_TDC_input_enable, 9, 0, 1, 2)

        self.pushButton_TDC_setup = action_button(
            "Open TDC/ASD Setup…",
            self.TDC_setup_dialog,
        )
        control_layout.addWidget(self.pushButton_TDC_setup, 10, 0, 1, 2)

        self.pushButton_ASD_disable_all = action_button(
            "Disable All ASD Channels",
            lambda: self.ASD_channel_mode_config(False),
        )

        self.pushButton_ASD_enable_all = action_button(
            "Enable All ASD Channels",
            lambda: self.ASD_channel_mode_config(True),
        )

        self.spinBox_ASD_main_thr = QtWidgets.QSpinBox()
        self.spinBox_ASD_main_thr.setRange(0, 255)
        self.spinBox_ASD_main_thr.setValue(114)
        self.spinBox_ASD_main_thr.setKeyboardTracking(False)
        self._set_all_asd_main_thr(self.spinBox_ASD_main_thr.value())
        self.spinBox_ASD_main_thr.valueChanged.connect(self._set_all_asd_main_thr)

        self.pushButton_jtag_debug = action_button("JTAG Debug Test…", self.jtag_debug_dialog)
        control_layout.addWidget(self.pushButton_jtag_debug, 11, 0, 1, 2)

        controls_layout.addWidget(control_group)
        controls_layout.addStretch(1)

        self.gridLayout.addWidget(controls_widget, 0, 1, alignment=QtCore.Qt.AlignTop)
        self.gridLayout.setColumnStretch(0, 1)

        sectionLayout.addWidget(buttonWindow)

    @staticmethod
    def _settings_directory():
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "Mezz_setup")

    def _is_csm_fully_checked(self, which_csm):
        if not 0 <= int(which_csm) < self.CSM_per_MiniDAQ:
            return False
        return all(bit == '1' for bit in self.CSM_list[which_csm].TDC_enable[0])

    def _on_checkbox_state_changed(self, which_csm, index, state):
        self.update_TDC_enable(which_csm, index, state)
        self.checkbox_state_listeners.notify(
            which_csm, index, state == QtCore.Qt.Checked
        )

    def set_checkbox_state(self, which_csm, index, checked, notify=True):
        try:
            checkbox = self.csm_checkbox_list[which_csm][index]
        except (IndexError, TypeError):
            return
        set_checkbox_checked(checkbox, checked)
        state = QtCore.Qt.Checked if checked else QtCore.Qt.Unchecked
        self.update_TDC_enable(which_csm, index, state)
        listeners = getattr(self, "checkbox_state_listeners", None)
        if notify and listeners is not None:
            listeners.notify(which_csm, index, bool(checked))

    def set_checkbox_style(self, which_csm, index, stylesheet, notify=True):
        try:
            checkbox = self.csm_checkbox_list[which_csm][index]
        except (IndexError, TypeError):
            return
        set_widget_stylesheet(checkbox, stylesheet)
        listeners = getattr(self, "checkbox_style_listeners", None)
        if notify and listeners is not None:
            listeners.notify(which_csm, index, stylesheet)

    def set_indicator_state_by_index(
        self, csm_idx, mezz_idx, status_idx, status_key, state, notify=True
    ):
        try:
            indicator = self.csm_indicator_list[csm_idx][mezz_idx][status_idx]
        except (IndexError, TypeError):
            return
        set_indicator_state(indicator, status_key, state)
        listeners = getattr(self, "mezz_indicator_listeners", None)
        if notify and listeners is not None:
            listeners.notify(
                csm_idx, mezz_idx, status_idx, status_key, state
            )

    def set_spec_file_path(self, path, notify=True):
        path = str(path or "")
        self.spec_file = path
        set_line_edit_text(self.spec_file_box, path)
        if notify:
            self.spec_file_listeners.notify(path)

    def set_use_spec_checked(self, checked, notify=True):
        set_checkbox_checked(self.use_spec, checked)
        self._update_yaml_controls(bool(checked))
        if notify:
            self.use_spec_listeners.notify(bool(checked))

    def _on_use_spec_toggled(self, checked):
        self._update_yaml_controls(checked)
        self.use_spec_listeners.notify(bool(checked))

    def _on_spec_file_text_changed(self, path):
        self.spec_file = str(path).strip()
        self.spec_file_listeners.notify(self.spec_file)

    def _update_yaml_controls(self, enabled):
        enabled = bool(enabled)
        if hasattr(self, "spec_file_box"):
            self.spec_file_box.setEnabled(enabled)
        if hasattr(self, "yml_browse"):
            self.yml_browse.setEnabled(enabled)
        if hasattr(self, "pushButton_apply_yaml"):
            self.pushButton_apply_yaml.setEnabled(enabled)

    def _selected_yaml_path(self):
        if not hasattr(self, "use_spec") or not self.use_spec.isChecked():
            return None
        path = self.spec_file_box.text().strip()
        return os.path.abspath(os.path.expanduser(path)) if path else None

    def open_yml_dialog(self):
        current = self.spec_file_box.text().strip()
        start_path = current if current else self._settings_directory()
        file_path, _ = QtWidgets.QFileDialog.getOpenFileName(
            None,
            "Select TDC/ASD Configuration",
            start_path,
            "YAML Files (*.yml *.yaml);;All Files (*)",
        )
        if file_path:
            self.spec_file_box.setText(file_path)
        return file_path

    def apply_selected_settings(self):
        return self.apply_settings_from_file(self._selected_yaml_path())

    def apply_settings_from_file(self, file_path, *, force=False):
        if (
            not force
            and (not hasattr(self, "use_spec") or not self.use_spec.isChecked())
        ):
            print("Use another TDC/ASD config is not checked; no YAML was applied.")
            return False
        try:
            count = apply_mezz_yaml(self.CSM_list, load_mezz_yaml(file_path))
        except Exception as error:
            print(f"Failed to apply TDC/ASD YAML: {error}")
            return False

        # Reflect a representative YAML threshold without overwriting per-mezz
        # threshold values that may intentionally differ in the file.
        try:
            threshold = int(self.CSM_list[0].TDC_list[0].ASD_list[0].main_thr[0], 2)
            blocker = QtCore.QSignalBlocker(self.spinBox_ASD_main_thr)
            self.spinBox_ASD_main_thr.setValue(threshold)
            del blocker
            self.asd_main_thr_listeners.notify(threshold)
        except Exception:
            pass
        self._notify_geometry_sync("TDC/ASD YAML configuration applied")
        print(f"Applied {count} TDC/ASD settings from {file_path}")
        return True



    def TDC_input_config(self, enable, filepath=None):
        specific_mezz_config = {}
        if enable and filepath:
            try:
                specific_mezz_config = load_mezz_yaml(filepath)
            except Exception as error:
                if not self._tdc_input_restore_masks:
                    print(f"Failed to load TDC channel masks from YAML: {error}")
                    return False
                print(
                    "Failed to reload TDC channel masks from YAML; "
                    f"using the in-memory masks saved before disable: {error}"
                )

        restore_masks = {}
        if enable:
            for j in range(self.CSM_per_MiniDAQ):
                for i in range(self.mezz_per_CSM):
                    mezz_key = f"mezz_{j * self.mezz_per_CSM + i}"
                    mezz_yaml = specific_mezz_config.get(mezz_key, {})
                    if not isinstance(mezz_yaml, dict):
                        print(f"Invalid YAML section for {mezz_key}.")
                        return False
                    tdc_yaml = mezz_yaml.get("TDC", {})
                    if not isinstance(tdc_yaml, dict):
                        print(f"Invalid YAML TDC section for {mezz_key}.")
                        return False
                    cached = self._tdc_input_restore_masks.get(
                        (j, i), (24 * "1", 24 * "1")
                    )
                    rising = tdc_yaml.get("channel_enable_r", cached[0])
                    falling = tdc_yaml.get("channel_enable_f", cached[1])
                    if any(
                        not isinstance(bits, str)
                        or len(bits) != 24
                        or set(bits) - {"0", "1"}
                        for bits in (rising, falling)
                    ):
                        print(f"Invalid channel enable mask in YAML for {mezz_key}.")
                        return False
                    restore_masks[(j, i)] = (rising, falling)

        for j in range(self.CSM_per_MiniDAQ):
            for i in range(self.mezz_per_CSM):
                tdc_inst = self.CSM_list[j].TDC_list[i]
                if enable:
                    rising, falling = restore_masks[(j, i)]
                    tdc_inst.channel_enable_r[0] = rising
                    tdc_inst.channel_enable_f[0] = falling
                    tdc_inst.enable_leading[0] = '0'
                    tdc_inst.enable_pair[0] = '1'
                else:
                    self._tdc_input_restore_masks.setdefault(
                        (j, i),
                        (
                            tdc_inst.channel_enable_r[0],
                            tdc_inst.channel_enable_f[0],
                        ),
                    )
                    tdc_inst.channel_enable_r[0]=24*'0'
                    tdc_inst.channel_enable_f[0]=24*'0'
                    tdc_inst.enable_leading[0] = '1'
                    tdc_inst.enable_pair[0] = '0'
                if self.CSM_list[j].TDC_enable[0][i]=='1':
                    self.Mezz_enable(i,which_csm=j)
                    self.config_single(SCA_share.TDC_SETUP0, tdc_inst, which_csm=j)
                    phase = "enable" if enable else "disable"
                    print(
                        f"Verifying TDC input {phase} for CSM{j}, Mezz{i}."
                    )
                    crc_valid = self.read_status0(tdc_inst,which_csm=j)
                    if crc_valid:
                        self.set_indicator_state_by_index(j, i, 0, "TDC_status", "ok")
                    else:
                        self.set_indicator_state_by_index(j, i, 0, "TDC_status", "error")
        if enable:
            print("All TDC input enabled.")
            self._tdc_input_restore_masks = {}
        else:
            print("All TDC input disabled.")
        self._notify_geometry_sync("TDC input configuration changed")
        return True


    def ASD_channel_mode_config(self, active):
        self._set_all_asd_channel_modes(active)
        try:
            self.write_ASD_all()
        finally:
            if active:
                print("All ASD channels enabled.")
            else:
                print("All ASD channels disabled.")
            self._notify_geometry_sync("ASD channel mode configuration changed")

    def _set_all_asd_channel_modes(self, active):
        mode = "10" if active else "01"
        for j in range(self.CSM_per_MiniDAQ):
            for i in range(self.mezz_per_CSM):
                tdc_inst = self.CSM_list[j].TDC_list[i]
                for asd in tdc_inst.ASD_list:
                    for ch in range(8):
                        getattr(asd, f"channel_{ch}_mode")[0] = mode

    def _set_all_asd_main_thr(self, value):
        value = max(0, min(255, int(value)))
        value_bits = format(value, '08b')
        for j in range(self.CSM_per_MiniDAQ):
            for i in range(self.mezz_per_CSM):
                tdc_inst = self.CSM_list[j].TDC_list[i]
                for asd in tdc_inst.ASD_list:
                    asd.main_thr[0] = value_bits
        self.asd_main_thr_listeners.notify(value)

    def asd_main_thr_value(self):
        return int(self.spinBox_ASD_main_thr.value())

    def set_asd_main_thr(self, value):
        value = max(0, min(255, int(value)))
        self._set_all_asd_main_thr(value)
        if hasattr(self, "spinBox_ASD_main_thr"):
            blocker = QtCore.QSignalBlocker(self.spinBox_ASD_main_thr)
            self.spinBox_ASD_main_thr.setValue(value)
            del blocker



    def check_all_checkboxes(self, which_csm, state):
        """Set all TDC checkboxes to checked or unchecked."""
        self._suspend_geometry_sync = True
        try:
            for checkbox in self.csm_checkbox_list[which_csm]:
                checkbox.setChecked(state == QtCore.Qt.Checked)
        finally:
            self._suspend_geometry_sync = False
        self._sync_select_all_checkbox(which_csm)
        for index, checkbox in enumerate(self.csm_checkbox_list[which_csm]):
            self.checkbox_state_listeners.notify(
                which_csm, index, checkbox.isChecked()
            )
        self._notify_geometry_sync("mezz selection changed")

    def update_TDC_enable(self, which_csm, index, state):
        """Update the corresponding bit in self.TDC_enable based on checkbox state."""
        tdc_enable_list = list(self.CSM_list[which_csm].TDC_enable[0])
        new_value = '1' if state == QtCore.Qt.Checked else '0'
        if tdc_enable_list[index] == new_value:
            return
        tdc_enable_list[index] = new_value
        self.CSM_list[which_csm].TDC_enable[0] = ''.join(tdc_enable_list)
        self._sync_select_all_checkbox(which_csm)
        self._notify_geometry_sync("mezz selection changed")

    def _sync_select_all_checkbox(self, which_csm):
        """Keep the CSM-level selector consistent with its mezz checkboxes."""
        if which_csm >= len(self.check_all_checkboxes_list):
            return
        select_all = self.check_all_checkboxes_list[which_csm]
        all_selected = all(
            bit == '1' for bit in self.CSM_list[which_csm].TDC_enable[0]
        )
        blocker = QtCore.QSignalBlocker(select_all)
        select_all.setChecked(all_selected)
        del blocker
        self.check_all_state_listeners.notify(which_csm, all_selected)

    def selected_mezz_indices(self):
        selected = []
        for which_csm in range(self.CSM_per_MiniDAQ):
            enable_bits = self.CSM_list[which_csm].TDC_enable[0]
            for mezz in range(self.mezz_per_CSM):
                if enable_bits[mezz] == '1':
                    selected.append((which_csm, mezz))
        return selected

    def selected_csm_indices(self):
        return [
            which_csm
            for which_csm in range(self.CSM_per_MiniDAQ)
            if '1' in self.CSM_list[which_csm].TDC_enable[0]
        ]

    def selected_noise_scan_channels(self, selected_mezz=None):
        selected_mezz = selected_mezz if selected_mezz is not None else self.selected_mezz_indices()
        active = {}
        for which_csm, mezz in selected_mezz:
            try:
                which_csm = int(which_csm)
                mezz = int(mezz)
                tdc_inst = self.CSM_list[which_csm].TDC_list[mezz]
            except Exception:
                continue

            tdc_global = which_csm * self.mezz_per_CSM + mezz
            active[tdc_global] = [
                ch for ch in range(24)
                if self._tdc_channel_enabled(tdc_inst, ch)
                and self._asd_channel_enabled(tdc_inst, ch)
            ]
        return active

    def selected_disabled_channels(self, selected_mezz=None):
        selected_mezz = selected_mezz if selected_mezz is not None else self.selected_mezz_indices()
        disabled = []
        for which_csm, mezz in selected_mezz:
            try:
                which_csm = int(which_csm)
                mezz = int(mezz)
                tdc_inst = self.CSM_list[which_csm].TDC_list[mezz]
            except Exception:
                continue

            tdc_global = which_csm * self.mezz_per_CSM + mezz
            for ch in range(24):
                sources = []
                reasons = []

                tdc_reasons = self._tdc_channel_disable_reasons(tdc_inst, ch)
                if tdc_reasons:
                    sources.append("TDC")
                    reasons.extend(f"TDC: {reason}" for reason in tdc_reasons)

                adc_reasons = self._adc_channel_disable_reasons(tdc_inst, ch)
                if adc_reasons:
                    sources.append("ADC")
                    reasons.extend(f"ADC: {reason}" for reason in adc_reasons)

                if not sources:
                    continue

                disabled.append({
                    "tdc_global": int(tdc_global),
                    "tdc_id": int(tdc_global),
                    "csm_id": int(which_csm),
                    "mezz": int(mezz),
                    "channel_id": int(ch),
                    "disabled_in": "+".join(sources),
                    "disabled_reason": "; ".join(reasons),
                    "location": f"CSM{which_csm}/Mezz{mezz}/TDC{tdc_global:02d}/CH{ch:02d}",
                })
        return disabled

    def configure_selected_asd_threshold(self, threshold, selected_mezz=None):
        threshold = max(0, min(255, int(threshold)))
        threshold_bits = format(threshold, '08b')
        return self._configure_selected_asd_field(
            "main_thr",
            threshold,
            threshold_bits,
            selected_mezz=selected_mezz,
        )

    def configure_selected_asd_hyst(self, hyst, selected_mezz=None):
        hyst = max(0, min(15, int(hyst)))
        hyst_bits = format(hyst, '04b')[::-1]
        return self._configure_selected_asd_field(
            "hyst",
            hyst,
            hyst_bits,
            selected_mezz=selected_mezz,
        )

    def _configure_selected_asd_field(self, field_name, value, value_bits, selected_mezz=None):
        selected = list(selected_mezz if selected_mezz is not None else self.selected_mezz_indices())
        if not selected:
            print("[NoiseScan] No selected mezz to configure.")
            return False

        print(f"[NoiseScan] Setting selected ASD {field_name} to {value} ({value_bits})")

        selected_by_csm = {}
        for which_csm, mezz in selected:
            selected_by_csm.setdefault(which_csm, []).append(mezz)

        readback_settings = {"threshold": [], "hyst": []}
        for which_csm, mezz_list in selected_by_csm.items():
            for mezz in mezz_list:
                try:
                    tdc_inst = self.CSM_list[which_csm].TDC_list[mezz]
                except Exception as e:
                    print(f"[NoiseScan] Failed to access CSM{which_csm}, Mezz{mezz}: {e}")
                    ok = False
                else:
                    ok = self._configure_asd_mezz_with_retries(
                        tdc_inst,
                        which_csm,
                        mezz,
                        field_name,
                        value_bits,
                    )

                if ok:
                    self._collect_asd_setting_values(tdc_inst, readback_settings)
                    print(f"[NoiseScan] ASD readback OK for CSM{which_csm}, Mezz{mezz}")
                    self.set_indicator_state_by_index(which_csm, mezz, 1, "ASD_status", "ok")
                else:
                    print(f"[NoiseScan] SCA/ASD configuration failed for CSM{which_csm}, Mezz{mezz}")
                    self.set_indicator_state_by_index(which_csm, mezz, 1, "ASD_status", "error")
                    return False

        return {
            "threshold": self._unique_asd_setting_value(readback_settings["threshold"]),
            "hyst": self._unique_asd_setting_value(readback_settings["hyst"]),
        }

    def _configure_asd_mezz_with_retries(
        self,
        tdc_inst,
        which_csm,
        mezz,
        field_name,
        value_bits,
        max_attempts=6,
    ):
        # Initial attempt plus five retries, each restarting SCA and ASD setup.
        max_attempts = int(max_attempts)
        for attempt in range(1, max_attempts + 1):
            try:
                print(
                    f"[NoiseScan] Configuring CSM{which_csm}, Mezz{mezz} ASDs "
                    f"(attempt {attempt}/{max_attempts})"
                )
                self._connect_mezz_scas(which_csm)
                SCA_clk_div(
                    eth=self.eth,
                    transID=self.get_transID(),
                    sca_enable=0b0010,
                    which_csm=which_csm,
                    data=self.jtag_rate_spinbox.value(),
                )
                self.SCA_GPIO_init(which_csm=which_csm)
                self.Mezz_enable(mezz, which_csm=which_csm)

                for asd in tdc_inst.ASD_list:
                    getattr(asd, field_name)[0] = value_bits

                ok = self._write_asd_once(tdc_inst, which_csm, mezz)
            except Exception as e:
                print(
                    f"[NoiseScan] SCA/ASD config attempt {attempt}/{max_attempts} "
                    f"failed for CSM{which_csm}, Mezz{mezz}: {e}"
                )
                ok = False

            if ok:
                if attempt > 1:
                    print(
                        f"[NoiseScan] ASD readback OK for CSM{which_csm}, Mezz{mezz} "
                        f"after {attempt} attempts"
                    )
                return True

            if attempt < max_attempts:
                print(
                    f"[NoiseScan] SCA/ASD config failed for CSM{which_csm}, Mezz{mezz}; "
                    f"retry {attempt + 1}/{max_attempts}"
                )

        return False

    def _write_asd_once(self, tdc_inst, which_csm, mezz):
        dr_value = self._asd_dr_value(tdc_inst)
        self.config_single(SCA_share.ASD_WRITE, tdc_inst, which_csm=which_csm)
        valid_tdi = self.config_single(SCA_share.ASD_READ, tdc_inst, which_csm=which_csm)
        if not valid_tdi:
            print(
                f"ASD readback is empty for CSM{which_csm}, Mezz{mezz}."
            )
            return False

        readback = valid_tdi[::-1]
        if dr_value == readback:
            print(
                f"ASD readback matches write value for "
                f"CSM{which_csm}, Mezz{mezz}."
            )
            return True

        mismatch = next(
            (
                index
                for index, (written, received) in enumerate(
                    zip(dr_value, readback)
                )
                if written != received
            ),
            min(len(dr_value), len(readback)),
        )
        print(
            f"ASD readback mismatch for CSM{which_csm}, Mezz{mezz}: "
            f"write_length={len(dr_value)}, read_length={len(readback)}, "
            f"first_mismatch_bit={mismatch}."
        )
        return False

    def _asd_dr_value(self, tdc_inst):
        dr_value = ''
        for asd_setup in (tdc_inst.ASD2.setup, tdc_inst.ASD1.setup, tdc_inst.ASD0.setup):
            for s in asd_setup:
                dr_value += ''.join(s)
        return dr_value

    def _collect_asd_setting_values(self, tdc_inst, out):
        for asd in tdc_inst.ASD_list:
            out["threshold"].append(int(asd.main_thr[0], 2))
            out["hyst"].append(int(asd.hyst[0][::-1], 2))

    @staticmethod
    def _unique_asd_setting_value(values):
        unique_values = sorted(set(values))
        if not unique_values:
            return None
        if len(unique_values) == 1:
            return unique_values[0]
        return "mixed"

    def debug_dump_effective_mezz_config(self):
        """Print the effective TDC/ASD channel configuration being loaded."""
        selected = self.selected_mezz_indices()
        if not selected:
            print("[ConfigDump] No enabled mezz selected.")
            return True

        print(
            f"[ConfigDump] Dumping effective config for {len(selected)} "
            "enabled mezz."
        )
        for which_csm, mezz in selected:
            try:
                tdc_inst = self.CSM_list[which_csm].TDC_list[mezz]
                enable_r = str(tdc_inst.channel_enable_r[0])
                enable_f = str(tdc_inst.channel_enable_f[0])
            except Exception as error:
                print(
                    f"[ConfigDump] CSM{which_csm} Mezz{mezz}: "
                    f"failed to read TDC fields: {error}"
                )
                continue

            tdc_r_count = sum(bit == "1" for bit in enable_r)
            tdc_f_count = sum(bit == "1" for bit in enable_f)
            asd_only = [
                channel
                for channel in range(24)
                if self._asd_channel_enabled(tdc_inst, channel)
            ]
            active = [
                channel
                for channel in range(24)
                if self._tdc_channel_enabled(tdc_inst, channel)
                and channel in asd_only
            ]

            asd_enabled = []
            for asd_idx in range(3):
                try:
                    asd_inst = tdc_inst.ASD_list[asd_idx]
                    enabled_count = sum(
                        str(getattr(asd_inst, f"channel_{channel}_mode")[0])
                        == "10"
                        for channel in range(8)
                    )
                except Exception:
                    enabled_count = -1
                asd_enabled.append(enabled_count)

            print(
                f"[ConfigDump] CSM{which_csm} Mezz{mezz} "
                f"TDC(r/f)={tdc_r_count}/{tdc_f_count} ASD={asd_enabled} "
                f"Combined={len(active)} ch_en_r={enable_r} ch_en_f={enable_f}"
            )
            if not active:
                print(
                    f"[ConfigDump][WARN] CSM{which_csm} Mezz{mezz}: "
                    "combined active channels are zero."
                )

        return True

    def set_geometry_sync_callback(self, callback):
        self._geometry_sync_callback = callback

    def set_geometry_load_callback(self, callback):
        self._geometry_load_callback = callback

    def set_scan_selection_method(self, method):
        if method not in ("auto", "chamber-depend", "manual"):
            raise ValueError(f"Unknown mezzanine selection method: {method}")
        self._scan_selection_method = method

    def load_geometry_for_setup(self):
        callback = self._geometry_load_callback
        if callback is None:
            print("No Express chamber geometry loader is bound; skipping geometry load.")
            return True
        return callback() is not False

    def set_csm_reload_callback(self, callback):
        self._csm_reload_callback = callback

    def _reload_selected_csms(self):
        selected_csms = tuple(self.selected_csm_indices())
        if not selected_csms:
            print("No selected CSM contains an enabled mezzanine; cannot reload CSM.")
            return False
        callback = getattr(self, "_csm_reload_callback", None)
        if not callable(callback):
            print("CSM reload is unavailable because no Express callback is bound.")
            return False
        print(
            "Reloading "
            + ", ".join(f"CSM{which_csm}" for which_csm in selected_csms)
            + " after repeated D-line failure."
        )
        try:
            result = callback(selected_csms)
        except Exception as error:
            print(f"CSM reload failed: {error}")
            return False
        return result is not False

    def _notify_geometry_sync(self, reason=""):
        if self._suspend_geometry_sync:
            return
        callback = getattr(self, "_geometry_sync_callback", None)
        if callback is None:
            return
        try:
            callback(reason=reason)
        except TypeError:
            callback()
        except Exception as e:
            print(f"[GeometrySync] Failed to synchronize geometry: {e}")

    def geometry_sync_state(self):
        """
        Return selected mezz slots using the current geometry convention.

        CSM number maps to chamber number. Within one CSM/chamber, even mezz
        numbers are ML0 and odd mezz numbers are ML1; the geometry slot is
        mezz//2. A disabled four-channel group removes one geometry column.
        """
        state = {}
        for which_csm in range(self.CSM_per_MiniDAQ):
            entries = []
            enable_bits = self.CSM_list[which_csm].TDC_enable[0]
            for mezz in range(self.mezz_per_CSM):
                if enable_bits[mezz] != '1':
                    continue

                try:
                    tdc_inst = self.CSM_list[which_csm].TDC_list[mezz]
                except Exception:
                    continue

                active_channels = [
                    ch for ch in range(24)
                    if self._tdc_channel_enabled(tdc_inst, ch)
                    and self._asd_channel_enabled(tdc_inst, ch)
                ]
                active_set = set(active_channels)
                disabled_columns = []
                for col in range(6):
                    column_channels = range(4 * col, 4 * col + 4)
                    if all(ch not in active_set for ch in column_channels):
                        disabled_columns.append(col)

                entries.append({
                    "which_csm": int(which_csm),
                    "mezz": int(mezz),
                    "tdc_id": int(which_csm) * int(self.mezz_per_CSM) + int(mezz),
                    "ml": int(mezz) % 2,
                    "slot": int(mezz) // 2,
                    "ncol": max(0, 6 - len(disabled_columns)),
                    "active_channels": active_channels,
                    "disabled_columns": disabled_columns,
                })
            state[int(which_csm)] = entries
        return state

    @staticmethod
    def _tdc_channel_enabled(tdc_inst, ch: int) -> bool:
        return not tab_mezz._tdc_channel_disable_reasons(tdc_inst, ch)

    @staticmethod
    def _tdc_channel_disable_reasons(tdc_inst, ch: int):
        reasons = []
        try:
            bit_index = 23 - int(ch)
            for attr in ("channel_enable_r", "channel_enable_f"):
                bits = str(getattr(tdc_inst, attr)[0])
                if bit_index < 0 or bit_index >= len(bits):
                    reasons.append(f"{attr}[{bit_index}]=missing")
                elif bits[bit_index] != '1':
                    reasons.append(f"{attr}[{bit_index}]={bits[bit_index]}")
        except Exception as e:
            reasons.append(f"channel_enable_r/f unreadable ({e})")
        return reasons

    @staticmethod
    def _asd_channel_enabled(tdc_inst, ch: int) -> bool:
        return not tab_mezz._adc_channel_disable_reasons(tdc_inst, ch)

    @staticmethod
    def _adc_channel_disable_reasons(tdc_inst, ch: int):
        try:
            asd_index = int(ch) // 8
            asd_channel = int(ch) % 8
            asd_inst = tdc_inst.ASD_list[asd_index]
            mode = getattr(asd_inst, f"channel_{asd_channel}_mode")[0]
            if str(mode) != "10":
                return [f"ASD{asd_index}.channel_{asd_channel}_mode={mode}"]
            return []
        except Exception as e:
            return [f"ASD/ADC channel mode unreadable ({e})"]

    # Helper function to create buttons
    def create_button(self, label, row, column, width, slot_function):
        button = QtWidgets.QPushButton(label)
        button.setFixedSize(150, 30)
        self.gridLayout.addWidget(button, row, column, 1, width)
        button.clicked.connect(slot_function)
        return button

    def _fpga_done_before_mezz_scan(self, which_csm):
        verification_ir = format(
            SCA_share.FPGA_IDCODE,
            'b',
        ).zfill(SCA_share.FPGA_IR_LEN)

        try:
            SCA_connect_checked(
                self.eth, self.get_transID, sca_enable=0b0001,
                which_csm=which_csm, sca_address=0,
            )
            SCA_clk_div(
                eth=self.eth,
                transID=self.get_transID(),
                sca_enable=0b0001,
                which_csm=which_csm,
                data=0,
            )
            ir_readback, _ = SCA_JTAG_go(
                self.eth,
                transID=self.get_transID(),
                sca_enable=0b0001,
                which_csm=which_csm,
                ir_value=verification_ir,
                dr_value=32*'0',
                isASD=False,
                capture_ir_readback=True,
            )
        except Exception as error:
            print(
                f"ERROR: CSM{which_csm} FPGA DONE check failed before "
                f"mezz scan: {error}"
            )
            return False

        if not isinstance(ir_readback, str) or len(ir_readback) != SCA_share.FPGA_IR_LEN:
            readback_length = len(ir_readback) if isinstance(ir_readback, str) else 0
            print(
                f"ERROR: CSM{which_csm} FPGA returned {readback_length} IR "
                f"bits; expected {SCA_share.FPGA_IR_LEN}. Skipping mezz scan."
            )
            return False

        try:
            captured_ir = int(ir_readback[::-1], 2)
        except ValueError:
            print(
                f"ERROR: CSM{which_csm} FPGA returned invalid IR readback "
                f"{ir_readback!r}. Skipping mezz scan."
            )
            return False

        ir_capture_signature = captured_ir & 0b11
        if ir_capture_signature != 0b01:
            print(
                f"ERROR: CSM{which_csm} invalid FPGA IR capture signature: "
                f"IR[1:0]={ir_capture_signature:02b}, expected 01. "
                "Skipping mezz scan."
            )
            return False

        done = (captured_ir >> 5) & 1
        print(f"CSM{which_csm} FPGA status before mezz scan: DONE={done}")
        return bool(done)

    def _set_mezz_scan_result(self, which_csm, mezz, success):
        self.set_checkbox_style(
            which_csm, mezz,
            "background-color: cyan;" if success else "background-color: lightgray;",
        )
        self.csm_checkbox_list[which_csm][mezz].setChecked(bool(success))

    def _scan_mezz_id(self, which_csm, mezz):
        try:
            self.Mezz_enable(mezz, which_csm=which_csm)
            valid_tdi = self.config_single(
                SCA_share.TDC_IDCODE, self.CSM_list[which_csm].TDC_list[mezz],
                which_csm=which_csm,
            )
            if not isinstance(valid_tdi, str) or len(valid_tdi) != 32:
                raise ValueError(f"invalid TDC ID readback: {valid_tdi!r}")
            readback = int(valid_tdi[::-1], 2)
            success = readback == 0xfadec001
            if not success:
                print(
                    f"Mezz scan ID mismatch for CSM{which_csm}, Mezz{mezz} "
                    f"(global {which_csm * self.mezz_per_CSM + mezz}): "
                    f"0x{readback:08x}, expected 0xfadec001"
                )
        except Exception as error:
            print(
                f"Mezz scan failed for CSM{which_csm}, Mezz{mezz} "
                f"(global {which_csm * self.mezz_per_CSM + mezz}): {error}"
            )
            success = False
        self._set_mezz_scan_result(which_csm, mezz, success)
        return success

    def _prepare_mezz_scan(self, which_csm):
        if not self._fpga_done_before_mezz_scan(which_csm):
            return False
        self._connect_mezz_scas(which_csm)
        SCA_clk_div(
            eth=self.eth, transID=self.get_transID(), sca_enable=0b0010,
            which_csm=which_csm, data=self.jtag_rate_spinbox.value(),
        )
        return self.SCA_GPIO_init(which_csm=which_csm) is not False

    def mezz_scan(self):
        self._mezz_scan_active = True
        try:
            expected = self._expected_mezz_by_csm()
            retry_only = None
            while True:
                self._mezz_scan_impl(expected, retry_only=retry_only)
                failed = self._expected_mezz_without_blue_label(expected)
                if not failed:
                    # Auto probes candidate slots; empty slots are normal.
                    # Only the explicit expected set requires recovery above.
                    if not self.selected_mezz_indices():
                        print("No mezzanines detected. Select candidate slots using Auto or Manual before setup.")
                        return False
                    return True
                choice = self._prompt_rescan_failed_mezz(failed, timeout_sec=10)
                if choice == "stop":
                    print("Expected mezzanines remain undetected; stopping setup.")
                    return False
                if choice == "continue":
                    print("Expected mezzanines remain undetected; continuing setup.")
                    return True
                retry_only = failed
        finally:
            self._mezz_scan_active = False

    def _expected_mezz_by_csm(self):
        """Snapshot the intended scan set for retries after failed boxes turn gray."""
        if getattr(self, "_scan_selection_method", "chamber-depend") == "auto":
            return {csm: set() for csm in range(self.CSM_per_MiniDAQ)}
        if getattr(self, "_scan_selection_method", "chamber-depend") != "chamber-depend":
            return {
                csm: {
                    mezz for mezz, bit in enumerate(self.CSM_list[csm].TDC_enable[0])
                    if bit == "1"
                }
                for csm in range(self.CSM_per_MiniDAQ)
            }
        settings = QtCore.QSettings(CAPTURE_SETTINGS_FILE, QtCore.QSettings.IniFormat)
        hv_on = str(settings.value("run/hv_status", "OFF", type=str) or "").strip().upper() == "ON"
        run_no = "00523966" if hv_on else "00523968"
        expected = {csm: set() for csm in range(self.CSM_per_MiniDAQ)}
        for csm in expected:
            chamber = str(settings.value(f"run/test_chamber_{csm + 1}", "", type=str) or "").strip().lower()
            if not chamber:
                continue
            if "bee1" in chamber and "bee1_" not in chamber:
                chamber = chamber.replace("bee1", "bee1_", 1)
            reference_path = os.path.join(
                REFERENCE_ROOT, run_no, f"run{run_no}_{chamber}.sum"
            )
            maximum = None
            if os.path.isfile(reference_path):
                try:
                    maximum = sum_file_handler(reference_path).maximum_mezz()
                except Exception as error:
                    print(f"[WARN] Could not read mezzanine maximum for CSM{csm}: {error}")
            if maximum is None:
                maximum = settings.value(f"run/chamber_{csm + 1}_mezz_num", None)
            try:
                maximum = int(maximum)
            except (TypeError, ValueError):
                print(f"[WARN] No mezzanine maximum available for CSM{csm} ({chamber}).")
                continue
            if not 0 <= maximum < self.mezz_per_CSM:
                print(f"[WARN] Invalid mezzanine maximum {maximum} for CSM{csm} ({chamber}).")
                continue
            expected[csm] = set(range(maximum + 1))
        return expected

    def _expected_mezz_without_blue_label(self, expected):
        return [
            csm * self.mezz_per_CSM + mezz
            for csm, indices in expected.items()
            for mezz in sorted(indices)
            if "background-color: cyan;" not in self.csm_checkbox_list[csm][mezz].styleSheet().lower()
        ]

    def _mezz_scan_impl(self, expected, *, retry_only=None):
        if retry_only is None:
            pending = {
                csm: {
                    mezz for mezz in range(self.mezz_per_CSM)
                    if self.CSM_list[csm].TDC_enable[0][mezz] == '1'
                } | set(expected.get(csm, ()))
                for csm in range(self.CSM_per_MiniDAQ)
            }
        else:
            pending = {csm: set() for csm in range(self.CSM_per_MiniDAQ)}
            for number in retry_only:
                csm, mezz = divmod(number, self.mezz_per_CSM)
                if csm in pending:
                    pending[csm].add(mezz)
        self._suspend_geometry_sync = True
        preparation_errors = {}
        try:
            for attempt in range(1, 4):
                if not any(pending.values()):
                    break
                for which_csm, unresolved in pending.items():
                    if not unresolved:
                        continue
                    try:
                        ready = self._prepare_mezz_scan(which_csm)
                    except Exception as error:
                        print(f"CSM{which_csm} mezz scan preparation failed: {error}")
                        preparation_errors[which_csm] = error
                        ready = False
                    if not ready:
                        print(
                            f"CSM{which_csm} mezz scan preparation failed "
                            f"(attempt {attempt}/3); unresolved: {sorted(unresolved)}"
                        )
                        continue
                    preparation_errors.pop(which_csm, None)
                    for mezz in sorted(unresolved):
                        if self._scan_mezz_id(which_csm, mezz):
                            unresolved.remove(mezz)
                if attempt < 3:
                    for which_csm, unresolved in pending.items():
                        if unresolved:
                            print(
                                f"CSM{which_csm} mezz scan retry {attempt + 1}/3; "
                                f"still unresolved: {sorted(unresolved)}"
                            )
            for which_csm, error in preparation_errors.items():
                if pending[which_csm]:
                    raise error
            self._last_mezz_scan_failed_checked = sorted(
                which_csm * self.mezz_per_CSM + mezz
                for which_csm, unresolved in pending.items()
                for mezz in unresolved
            )
            for which_csm, unresolved in pending.items():
                for mezz in unresolved:
                    self._set_mezz_scan_result(which_csm, mezz, False)
        finally:
            self._suspend_geometry_sync = False
        self._notify_geometry_sync("mezz scan completed")
        return True

    def mezz_scan_single(self, mezz_no):
        self._mezz_scan_active = True
        try:
            return self._mezz_scan_single_impl(mezz_no)
        finally:
            self._mezz_scan_active = False

    def _mezz_scan_single_impl(self, mezz_no):
        csm, mezz = divmod(mezz_no, self.mezz_per_CSM)
        self._suspend_geometry_sync = True
        try:
            try:
                if self._prepare_mezz_scan(csm):
                    return self._scan_mezz_id(csm, mezz)
            except Exception as error:
                print(f"Mezz recovery failed for CSM{csm}, Mezz{mezz}: {error}")
            self._set_mezz_scan_result(csm, mezz, False)
            return False
        finally:
            self._suspend_geometry_sync = False
            self._notify_geometry_sync("mezz recovery completed")

    def _prompt_rescan_failed_mezz(self, failed_mezz, timeout_sec=10):
        remaining = max(1, int(timeout_sec))
        names = ", ".join(
            f"CSM{number // self.mezz_per_CSM} Mezz{number % self.mezz_per_CSM}"
            for number in failed_mezz
        )
        box = QtWidgets.QMessageBox()
        box.setWindowTitle("Mezz Scan Failed")
        box.setIcon(QtWidgets.QMessageBox.Warning)
        box.setStandardButtons(QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
        stop_button = box.addButton("Stop", QtWidgets.QMessageBox.RejectRole)
        box.setDefaultButton(QtWidgets.QMessageBox.No)
        box.setEscapeButton(QtWidgets.QMessageBox.No)

        def update_text():
            box.setText(
                f"Expected mezzanines still grey after 3 scan attempts: {names}.\n"
                "Yes: rescan these mezzanines for up to 3 more attempts.\n"
                "No: continue setup with the mezzanines already detected.\n"
                "Stop: stop the mezz scan and setup.\n"
                f"No response will continue setup in {remaining} seconds."
            )

        timer = QtCore.QTimer(box)
        timer.setInterval(1000)

        def tick():
            nonlocal remaining
            remaining -= 1
            if remaining <= 0:
                box.done(QtWidgets.QMessageBox.No)
            else:
                update_text()

        timer.timeout.connect(tick)
        update_text()
        timer.start()
        result = box.exec_()
        timer.stop()
        if box.clickedButton() is stop_button:
            return "stop"
        return "rescan" if result == QtWidgets.QMessageBox.Yes else "continue"

    def _write_tdc_once(self, tdc_inst, which_csm):
        self.config_single(SCA_share.TDC_SETUP0,  tdc_inst, which_csm=which_csm)
        self.config_single(SCA_share.TDC_SETUP1,  tdc_inst, which_csm=which_csm)
        self.config_single(SCA_share.TDC_SETUP2,  tdc_inst, which_csm=which_csm)
        self.config_single(SCA_share.TDC_CONTROL0, tdc_inst, which_csm=which_csm)
        self.config_single(SCA_share.TDC_CONTROL1, tdc_inst, which_csm=which_csm)
        return self.read_status0(tdc_inst, which_csm=which_csm)

    def write_specific_TDC(self, mezz_no):
        """Retry TDC programming for one selected mezzanine."""
        which_csm, mezz = divmod(int(mezz_no), self.mezz_per_CSM)
        if (
            not 0 <= which_csm < self.CSM_per_MiniDAQ
            or not 0 <= mezz < self.mezz_per_CSM
            or self.CSM_list[which_csm].TDC_enable[0][mezz] != "1"
        ):
            return False

        max_attempts = 3
        try:
            self._connect_mezz_scas(which_csm)
            SCA_clk_div(
                eth=self.eth,
                transID=self.get_transID(),
                sca_enable=0b0010,
                which_csm=which_csm,
                data=self.jtag_rate_spinbox.value(),
            )
            self.SCA_GPIO_init(which_csm=which_csm)
        except Exception as error:
            print(f"TDC recovery setup failed for CSM{which_csm}: {error}")
            self.set_indicator_state_by_index(
                which_csm, mezz, 0, "TDC_status", "error"
            )
            return False

        tdc_inst = self.CSM_list[which_csm].TDC_list[mezz]
        for attempt in range(1, max_attempts + 1):
            try:
                print(
                    f"TDC recovery attempt {attempt}/{max_attempts} for "
                    f"CSM{which_csm}, Mezz{mezz}"
                )
                self.Mezz_enable(mezz, which_csm=which_csm)
                valid = self._write_tdc_once(tdc_inst, which_csm)
            except Exception as error:
                print(
                    f"TDC recovery attempt {attempt}/{max_attempts} failed for "
                    f"CSM{which_csm}, Mezz{mezz}: {error}"
                )
                valid = False
            if valid:
                self.set_indicator_state_by_index(
                    which_csm, mezz, 0, "TDC_status", "ok"
                )
                return True

        self.set_indicator_state_by_index(
            which_csm, mezz, 0, "TDC_status", "error"
        )
        print(f"[FATAL] TDC recovery failed for CSM{which_csm}, Mezz{mezz}.")
        return False

    def write_TDC_all(self):
        max_attempts = 3

        for j in self.selected_csm_indices():
            self._connect_mezz_scas(j)
            SCA_clk_div(eth=self.eth,transID=self.get_transID(),sca_enable=0b0010,which_csm=j,data=self.jtag_rate_spinbox.value())
            self.SCA_GPIO_init(which_csm=j)
            for i in range(self.mezz_per_CSM):
                if self.CSM_list[j].TDC_enable[0][i]=='1':
                    print("Start JTAG config for CSM%d, TDC%d"%(j,i))
                    crc_valid = False
                    for attempt in range(1, max_attempts + 1):
                        try:
                            print("TDC config attempt %d/%d for CSM%d, TDC%d"%(attempt,max_attempts,j,i))
                            self.Mezz_enable(i,which_csm=j)
                            crc_valid = self._write_tdc_once(self.CSM_list[j].TDC_list[i], which_csm=j)
                        except Exception as e:
                            print("TDC config attempt %d/%d failed for CSM%d, TDC%d"%(attempt,max_attempts,j,i))
                            print(e)
                            crc_valid = False

                        if crc_valid:
                            if attempt > 1:
                                print("TDC readback OK for CSM%d, TDC%d after %d attempts"%(j,i,attempt))
                            break

                        if attempt < max_attempts:
                            print("TDC config/readback failed for CSM%d, TDC%d; retry %d/%d"%(j,i,attempt + 1,max_attempts))

                    if crc_valid:
                        self.set_indicator_state_by_index(j, i, 0, "TDC_status", "ok")
                    else:
                        print("Error! TDC config/readback failed for CSM%d, TDC%d after %d attempts"%(j,i,max_attempts))
                        self.set_indicator_state_by_index(j, i, 0, "TDC_status", "error")
                        print("Stopping write_TDC_all due to failed readback.")
                        return False
                    print("JTAG config for CSM%d, TDC%d completed."%(j,i))
        return True


    def write_ASD_all(self):
        max_attempts = 3
        for j in self.selected_csm_indices():
            self._connect_mezz_scas(j)
            SCA_clk_div(eth=self.eth,transID=self.get_transID(),sca_enable=0b0010,which_csm=j,data=self.jtag_rate_spinbox.value())
            self.SCA_GPIO_init(which_csm=j)
            for i in range(self.mezz_per_CSM):
                if self.CSM_list[j].TDC_enable[0][i]=='1':
                    print("Start JTAG config for CSM%d, Mezz%d ASDs"%(j,i))
                    asd_valid = False
                    for attempt in range(1, max_attempts + 1):
                        try:
                            print("ASD config attempt %d/%d for CSM%d, Mezz%d"%(attempt,max_attempts,j,i))
                            self.Mezz_enable(i,which_csm=j)
                            asd_valid = self._write_asd_once(self.CSM_list[j].TDC_list[i], j, i)
                        except Exception as e:
                            print("ASD config attempt %d/%d failed for CSM%d, Mezz%d"%(attempt,max_attempts,j,i))
                            print(e)
                            asd_valid = False

                        if asd_valid:
                            if attempt > 1:
                                print("ASD readback OK for CSM%d, Mezz%d after %d attempts"%(j,i,attempt))
                            break

                        if attempt < max_attempts:
                            print("ASD config/readback failed for CSM%d, Mezz%d; retry %d/%d"%(j,i,attempt + 1,max_attempts))

                    if asd_valid:
                        print("ASD readback value same as write value")
                        self.set_indicator_state_by_index(j, i, 1, "ASD_status", "ok")
                    else:
                        print("Error! ASD config/readback failed for CSM%d, Mezz%d after %d attempts"%(j,i,max_attempts))
                        self.set_indicator_state_by_index(j, i, 1, "ASD_status", "error")
                        print("Stopping write_ASD_all due to failed readback.")
                        return False
        return True

    def write_specific_ASD(self, mezz_no):
        """Retry ASD programming for one selected mezzanine."""
        which_csm, mezz = divmod(int(mezz_no), self.mezz_per_CSM)
        if (
            not 0 <= which_csm < self.CSM_per_MiniDAQ
            or not 0 <= mezz < self.mezz_per_CSM
            or self.CSM_list[which_csm].TDC_enable[0][mezz] != "1"
        ):
            return False

        max_attempts = 3
        try:
            self._connect_mezz_scas(which_csm)
            SCA_clk_div(
                eth=self.eth,
                transID=self.get_transID(),
                sca_enable=0b0010,
                which_csm=which_csm,
                data=self.jtag_rate_spinbox.value(),
            )
            self.SCA_GPIO_init(which_csm=which_csm)
        except Exception as error:
            print(f"ASD recovery setup failed for CSM{which_csm}: {error}")
            self.set_indicator_state_by_index(
                which_csm, mezz, 1, "ASD_status", "error"
            )
            return False

        tdc_inst = self.CSM_list[which_csm].TDC_list[mezz]
        for attempt in range(1, max_attempts + 1):
            try:
                print(
                    f"ASD recovery attempt {attempt}/{max_attempts} for "
                    f"CSM{which_csm}, Mezz{mezz}"
                )
                self.Mezz_enable(mezz, which_csm=which_csm)
                valid = self._write_asd_once(
                    tdc_inst, which_csm, mezz
                )
            except Exception as error:
                print(
                    f"ASD recovery attempt {attempt}/{max_attempts} failed for "
                    f"CSM{which_csm}, Mezz{mezz}: {error}"
                )
                valid = False
            if valid:
                self.set_indicator_state_by_index(
                    which_csm, mezz, 1, "ASD_status", "ok"
                )
                return True

        self.set_indicator_state_by_index(
            which_csm, mezz, 1, "ASD_status", "error"
        )
        print(f"[FATAL] ASD recovery failed for CSM{which_csm}, Mezz{mezz}.")
        return False

    def check_all_TDC_status(self):
        """Retry each selected mezzanine whose TDC indicator is red."""
        print("Checking all selected TDC status indicators.")
        all_ok = True
        for which_csm, mezz in self._selected_indicator_errors(0, "TDC_status"):
            mezz_no = which_csm * self.mezz_per_CSM + mezz
            print(f"[ERROR] TDC {mezz_no} indicator is red; retrying write.")
            if not self.write_specific_TDC(mezz_no):
                all_ok = False
            QtCore.QCoreApplication.processEvents()
        return all_ok

    def check_all_ASD_status(self):
        """Retry each selected mezzanine whose ASD indicator is red."""
        print("Checking all selected ASD status indicators.")
        all_ok = True
        for which_csm, mezz in self._selected_indicator_errors(1, "ASD_status"):
            mezz_no = which_csm * self.mezz_per_CSM + mezz
            print(f"[ERROR] ASD {mezz_no} indicator is red; retrying write.")
            if not self.write_specific_ASD(mezz_no):
                all_ok = False
            QtCore.QCoreApplication.processEvents()
        return all_ok


    def read_status0(self,TDC_inst=0,which_csm=0):
        valid_tdi=self.config_single(SCA_share.TDC_STATUS0,TDC_inst=TDC_inst,which_csm=which_csm)
        try:
            CRC = format(int(valid_tdi[::-1][1:33],2),'08X')
        except Exception as e:
            print(e)
            return False
        else:
            print("Readback CRC = "+CRC)
            CRC_cal = crc_cal(TDC_inst)
            print("Calculated CRC = "+CRC_cal)
            if CRC == CRC_cal:
                print("TDC readback CRC same as calculated.")
                return True
            else:
                print("Error! TDC readback CRC different from calculated!")
                return False



    def get_transID(self):
        self.transID = next_sca_transaction_id(self.transID)
        return self.transID


    def SCA_GPIO_init(self,which_csm=0, verbose=True):
        channel, error, _ = SCA_config(
            self.eth, sca_enable=0b0100, which_csm=which_csm, sca_address=0x00,
            transID=self.get_transID(), channel=SCA_share.CR_CHANNEL,
            datalen=4, command=SCA_share.CTRL_W_CRB, data=SCA_share.ENGPIO_DATA,
        )
        if channel != SCA_share.CR_CHANNEL or error:
            raise RuntimeError(
                f"CSM{which_csm} GPIO enable failed: "
                f"channel={channel}, error={error}"
            )

        direction = sum(1 << bit for bit in self.gpio_output_bit)
        channel, error, _ = SCA_config(
            self.eth, sca_enable=0b0100, which_csm=which_csm, sca_address=0x00,
            transID=self.get_transID(), channel=SCA_share.GPIO_CHANNEL,
            datalen=4, command=SCA_share.GPIO_W_DIRECTION, data=direction,
        )
        if channel != SCA_share.GPIO_CHANNEL or error:
            raise RuntimeError(
                f"CSM{which_csm} GPIO direction write failed: "
                f"channel={channel}, error={error}"
            )
        channel, error, readback = SCA_config(
            self.eth, sca_enable=0b0100, which_csm=which_csm, sca_address=0x00,
            transID=self.get_transID(), channel=SCA_share.GPIO_CHANNEL,
            datalen=2, command=SCA_share.GPIO_R_DIRECTION, data=0xFFFFFFFF,
        )
        if channel != SCA_share.GPIO_CHANNEL or error or readback != direction:
            raise RuntimeError(
                f"CSM{which_csm} GPIO direction readback failed: "
                f"channel={channel}, error={error}, "
                f"wrote=0x{direction:08x}, read=0x{readback & 0xffffffff:08x}"
            )
        if verbose:
            print(f"CSM{which_csm} GPIO_R_DIRECTION = {readback:08x}")
            print(f"SCA GPIO init succeeds for CSM{which_csm}")
        return True

    def Mezz_enable(self, i, which_csm=0, verbose=True):
        data = (1 << SCA_share.GPIO_JTAG_RESET) | (1 << self.gpio_tdc_mapping[i])
        channel, error, _ = SCA_config(
            self.eth, sca_enable=0b0100, which_csm=which_csm, sca_address=0x00,
            transID=self.get_transID(), channel=SCA_share.GPIO_CHANNEL,
            datalen=4, command=SCA_share.GPIO_W_DATAOUT, data=data,
        )
        if channel != SCA_share.GPIO_CHANNEL or error:
            raise RuntimeError(
                f"CSM{which_csm} Mezz{i} GPIO selection failed: "
                f"channel={channel}, error={error}"
            )
        channel, error, readback = SCA_config(
            self.eth, sca_enable=0b0100, which_csm=which_csm, sca_address=0x00,
            transID=self.get_transID(), channel=SCA_share.GPIO_CHANNEL,
            datalen=2, command=SCA_share.GPIO_R_DATAOUT, data=data,
        )
        if channel != SCA_share.GPIO_CHANNEL or error or readback != data:
            raise RuntimeError(
                f"CSM{which_csm} Mezz{i} GPIO selection readback failed: "
                f"channel={channel}, error={error}, "
                f"wrote=0x{data:08x}, read=0x{readback & 0xffffffff:08x}"
            )
        if verbose:
            print(f"CSM{which_csm} GPIO_R_DATAOUT = {readback:08x}")
        return True



    def config_single(self, ir, TDC_inst,which_csm, raise_errors=False, verbose=True):
         # Mapping of IR values to corresponding TDC register data
        ir_to_dr_mapping = {
            SCA_share.TDC_SETUP0: TDC_inst.setup_0,
            SCA_share.TDC_SETUP1: TDC_inst.setup_1,
            SCA_share.TDC_SETUP2: TDC_inst.setup_2,
            SCA_share.TDC_CONTROL0: TDC_inst.control_0,
            SCA_share.TDC_CONTROL1: TDC_inst.control_1,
            SCA_share.TDC_IDCODE: TDC_inst.IDCODE,
            SCA_share.TDC_STATUS0: TDC_inst.status_0,
            SCA_share.TDC_STATUS1: TDC_inst.status_1, 
            SCA_share.ASD_WRITE: (TDC_inst.ASD2.setup,TDC_inst.ASD1.setup,TDC_inst.ASD0.setup),
            SCA_share.ASD_READ: (TDC_inst.ASD2.setup,TDC_inst.ASD1.setup,TDC_inst.ASD0.setup)
        }

        ir_value = format(ir, 'b').zfill(SCA_share.TDC_IR_LEN)
        dr_value = ''
        isASD = ir in (SCA_share.ASD_WRITE, SCA_share.ASD_READ)

        if ir in ir_to_dr_mapping:
            if isASD:
                # Handle ASD_WRITE and ASD_READ differently to add extra bit
                for ASD in ir_to_dr_mapping[ir]:
                    for s in ASD:
                        dr_value += ''.join(s)
                # print(self.dr_value)
                # print(len(self.dr_value))
                # print("ASD2 in DR seq: "+format(int(self.dr_value[0:55],2),'x'))
                # print("ASD1 in DR seq: "+format(int(self.dr_value[55:55*2],2),'x'))
                # print("ASD0 in DR seq: "+format(int(self.dr_value[55*2:55*3],2),'x'))

            else:
                for s in ir_to_dr_mapping[ir]:
                    dr_value += ''.join(s)
        else:
            print(f"Unsupported IR value: {ir}")
            return

        # print(self.dr_value)
        # print("TDO prepared to write: %d bits" %len(self.dr_value))
        # print("TDO DR seq: %x" %int(self.dr_value, 2))
        if verbose:
            print(f"Start to program IR={ir_value}, DR_length={len(dr_value)}")
        try:
            tdi=SCA_JTAG_go(self.eth,transID=self.get_transID(),sca_enable=0b0010,which_csm=which_csm,ir_value=ir_value,dr_value=dr_value,isASD=isASD,verbose=verbose)
        except Exception as e:
            if raise_errors:
                raise
            print("mezz config failed for CSM%d" %(which_csm))
            print(e)
        else:
            return tdi


    # def open_Mezz_config(self):
    #     # Create and show the TDC configuration popup window
    #     self.mezz_popup = pop_mezz(self.TDC_inst)
    #     self.mezz_popup.exec_()  # exec_() for modal behavior, show() for non-modal

    def jtag_debug_dialog(self):
        selected = self.selected_mezz_indices()
        if not selected:
            QtWidgets.QMessageBox.information(
                self.pushButton_jtag_debug, "JTAG Debug Test", "Select at least one mezzanine first."
            )
            return
        dialog = JTAGDebugDialog(self, selected, self.pushButton_jtag_debug.window())
        dialog.exec_()

    def TDC_setup_dialog(self):
        # Create and show the TDC configuration popup window
        self.TDC_setup_popup = pop_mezz_setup(
            self.CSM_list,
            asd_main_thr_changed_callback=self.set_asd_main_thr,
        )
        self.TDC_setup_popup.exec_()  # exec_() for modal behavior, show() for non-modal
        self._notify_geometry_sync("mezz configuration changed")

    @staticmethod
    def _decode_dline_status(bin_str):
        if (
            not isinstance(bin_str, str)
            or len(bin_str) != 160
            or set(bin_str) - {"0", "1"}
        ):
            raise ValueError("Invalid FPGA D-line status readback.")

        # Page 3 packs four uplinks as {dline1[9:0], dline0[9:0]},
        # followed by the 8-bit uplink and downlink status fields.
        dline0 = (
            bin_str[-86:-76]
            + bin_str[-66:-56]
            + bin_str[-46:-36]
            + bin_str[-26:-16]
        )
        dline1 = (
            bin_str[-96:-86]
            + bin_str[-76:-66]
            + bin_str[-56:-46]
            + bin_str[-36:-26]
        )
        combined = "".join(
            str(int(first) & int(second))
            for first, second in zip(dline0, dline1)
        )
        return dline0, dline1, combined[::-1]

    def _selected_dline_indices(self):
        return [
            j * self.mezz_per_CSM + i
            for j in range(self.CSM_per_MiniDAQ)
            for i in range(self.mezz_per_CSM)
            if self.csm_checkbox_list[j][i].isChecked()
        ]

    def _paint_dline_status(self, locked, selected, final=False):
        for mezz_no in selected:
            j, i = divmod(mezz_no, self.mezz_per_CSM)
            if locked[mezz_no] == "1":
                color = "green"
            elif final:
                color = "red"
            else:
                continue
            self.set_indicator_state_by_index(
                j, i, 2, "DLINE_status", "ok" if color == "green" else "error"
            )

    def get_dline_status(
        self,
        wait_for_lock=False,
        timeout_s=10.0,
        poll_interval_s=0.1,
    ):
        if not wait_for_lock:
            # Preserve the legacy manual status button: one snapshot updates
            # the indicators without gating any later setup operation.
            bin_str = fpga_readback(self.eth, 3)
            locked_dline0 = (
                bin_str[-86:-76]
                + bin_str[-66:-56]
                + bin_str[-46:-36]
                + bin_str[-26:-16]
            )
            locked_dline1 = (
                bin_str[-96:-86]
                + bin_str[-76:-66]
                + bin_str[-56:-46]
                + bin_str[-36:-26]
            )
            locked_dline = ''.join(
                str(int(first) & int(second))
                for first, second in zip(locked_dline0, locked_dline1)
            )
            locked_dline_reversed = locked_dline[::-1]
            print("locked_dline0=" + locked_dline0)
            print("locked_dline1=" + locked_dline1)
            print("locked_dline =" + locked_dline)
            for j in range(self.CSM_per_MiniDAQ):
                for i in range(self.mezz_per_CSM):
                    if self.csm_checkbox_list[j][i].isChecked():
                        self.set_indicator_state_by_index(
                            j,
                            i,
                            2,
                            "DLINE_status",
                            (
                                "ok"
                                if locked_dline_reversed[i + 20 * j] == '1'
                                else "error"
                            ),
                        )
            return True

        selected = self._selected_dline_indices()
        if not selected:
            print("No selected mezzanines; skipping D-line status.")
            return True

        deadline = time.monotonic() + max(0.0, float(timeout_s))
        previous_unlocked = None
        while True:
            try:
                dline0, dline1, locked = self._decode_dline_status(
                    fpga_readback(self.eth, 3)
                )
            except Exception as error:
                if time.monotonic() >= deadline:
                    self._paint_dline_status(
                        "0" * (self.CSM_per_MiniDAQ * self.mezz_per_CSM),
                        selected,
                        final=True,
                    )
                    print(f"D-line status read failed: {error}")
                    return False
                locked = "0" * (self.CSM_per_MiniDAQ * self.mezz_per_CSM)
                dline0 = dline1 = "unavailable"

            unlocked = [
                mezz_no for mezz_no in selected if locked[mezz_no] != "1"
            ]
            if not unlocked:
                self._paint_dline_status(locked, selected, final=True)
                print("locked_dline0=" + dline0)
                print("locked_dline1=" + dline1)
                print("All selected D-lines are locked.")
                return True

            if unlocked and unlocked != previous_unlocked:
                print(
                    "Waiting for D-line lock; currently unlocked: "
                    + ", ".join(map(str, unlocked))
                )
                previous_unlocked = unlocked
            if time.monotonic() >= deadline:
                self._paint_dline_status(locked, selected, final=True)
                print(
                    f"D-line lock timed out after {float(timeout_s):.1f}s; unlocked: "
                    + ", ".join(map(str, unlocked))
                )
                return False

            QtCore.QCoreApplication.processEvents()
            time.sleep(
                max(0.0, min(float(poll_interval_s), deadline - time.monotonic()))
            )

    def _set_one_tap_inputs(self, enable, filepath=None):
        # A disable can fail after changing only some TDCs.  Mark it first so
        # the finish handler always attempts to restore the YAML/cache masks.
        if not enable:
            self._one_tap_inputs_disabled = True
        result = self.TDC_input_config(enable, filepath if enable else None)
        if enable and result is not False:
            self._one_tap_inputs_disabled = False
        return result

    def _selected_indicator_errors(self, status_idx, status_key):
        """Return selected mezzanines whose requested status indicator is red."""
        failed = []
        for which_csm, mezz in self.selected_mezz_indices():
            try:
                indicator = self.csm_indicator_list[which_csm][mezz][status_idx]
            except (IndexError, TypeError):
                failed.append((which_csm, mezz))
                continue
            state = indicator.property(status_key)
            stylesheet = indicator.styleSheet().lower()
            if state == "error" or "background-color: red" in stylesheet:
                failed.append((which_csm, mezz))
        return failed

    def _program_for_one_tap(
        self,
        label,
        writer,
        status_idx,
        status_key,
        max_reloads=3,
    ):
        """Program once, then reload at most three times after a red status."""
        max_reloads = max(0, int(max_reloads))
        for reload_count in range(max_reloads + 1):
            result = writer()
            failed = self._selected_indicator_errors(status_idx, status_key)
            if result is not False and not failed:
                return True

            if reload_count >= max_reloads:
                failed_names = ", ".join(
                    f"CSM{which_csm} Mezz{mezz}" for which_csm, mezz in failed
                )
                suffix = f": {failed_names}" if failed_names else ""
                print(
                    f"{label} failed after the initial load and "
                    f"{max_reloads} reloads{suffix}. Stopping one-tap setup."
                )
                return False

            failed_names = ", ".join(
                f"CSM{which_csm} Mezz{mezz}" for which_csm, mezz in failed
            )
            suffix = f" ({failed_names})" if failed_names else ""
            print(
                f"{label} indicator is red{suffix}; reload "
                f"{reload_count + 1}/{max_reloads}."
            )

        return False

    def oneTap_setup(self, config_path=None):
        """Run mezzanine setup with bounded programming and D-line retries."""
        if self._one_tap_manager is not None:
            print("One-tap setup is already running.")
            return self._one_tap_manager

        self._one_tap_enabled_states = {
            button: button.isEnabled() for button in self._one_tap_buttons
        }
        for button in self._one_tap_buttons:
            button.setEnabled(False)
        explicit_config = bool(config_path)
        yaml_path = (
            os.path.abspath(os.path.expanduser(str(config_path)))
            if explicit_config
            else self._selected_yaml_path()
        )
        dline_failures = 0

        def scan_mezz_for_one_tap():
            result = self.mezz_scan()
            if result is False:
                return False
            if not any(
                checkbox.isChecked()
                for checkboxes in self.csm_checkbox_list
                for checkbox in checkboxes
            ):
                print("No mezzanines detected; stopping one-tap setup.")
                return False
            return True

        def wait_for_dline_lock():
            nonlocal dline_failures
            result = self.get_dline_status(
                wait_for_lock=True,
                timeout_s=10.0,
                poll_interval_s=0.1,
            )
            if result is not False or manager.cancelled:
                return result
            dline_failures += 1
            if dline_failures > 2:
                print(
                    "D-line lock is still failing after the CSM reload and "
                    "final mezzanine load. Stopping setup."
                )
                return False

            if dline_failures == 1:
                print(
                    "D-line lock failed (1/2); restarting the complete "
                    "one-tap setup."
                )
            else:
                print(
                    "D-line lock failed (2/2); reloading the selected CSM(s) "
                    "before the final complete mezzanine load."
                )

            # D-line checking happens while the input masks are temporarily
            # disabled. Restore them before restarting so the next attempt
            # begins from the intended YAML/cached masks.
            restart_steps = [
                (
                    "Restore TDC inputs before one-tap restart",
                    lambda path=yaml_path: self._set_one_tap_inputs(True, path),
                ),
            ]
            if dline_failures == 2:
                restart_steps.append(
                    ("Reload selected CSMs", self._reload_selected_csms)
                )
            restart_steps.extend(one_tap_attempt_steps())
            manager.work_queue.clear()
            manager.work_queue.extend(restart_steps)
            return True

        programming_steps = [
            (
                "Program selected TDCs",
                lambda: self._program_for_one_tap(
                    "TDC programming",
                    self.write_TDC_all,
                    0,
                    "TDC_status",
                ),
            ),
            (
                "Program selected ASDs",
                lambda: self._program_for_one_tap(
                    "ASD programming",
                    self.write_ASD_all,
                    1,
                    "ASD_status",
                ),
            ),
            ("Disable TDC inputs", lambda: self._set_one_tap_inputs(False)),
            ("Reset FPGA", self.fpga_global_reset),
            ("Wait for D-line lock", wait_for_dline_lock),
        ]

        def one_tap_attempt_steps():
            attempt_steps = [
                (
                    "Reset mezzanine status",
                    lambda: self.reset_status(preserve_selection=True),
                ),
                ("Load chamber geometry", self.load_geometry_for_setup),
                ("Scan mezzanines", scan_mezz_for_one_tap),
                *programming_steps,
                (
                    "Enable TDC inputs",
                    lambda path=yaml_path: self._set_one_tap_inputs(True, path),
                ),
                ("Dump effective mezzanine config", self.debug_dump_effective_mezz_config),
                ("Check all TDC status", self.check_all_TDC_status),
                ("Check all ASD status", self.check_all_ASD_status),
            ]
            if explicit_config or self.use_spec.isChecked():
                attempt_steps.insert(
                    0,
                    (
                        "Apply TDC/ASD YAML settings",
                        lambda path=yaml_path, force=explicit_config:
                        self.apply_settings_from_file(path, force=force),
                    ),
                )
            return attempt_steps

        steps = one_tap_attempt_steps()
        manager = SequentialManager(steps, delay_ms=1000)
        self._one_tap_manager = manager
        manager.finished.connect(
            lambda mgr=manager, path=yaml_path: self._finish_one_tap(mgr, path)
        )
        manager.main_run()
        return manager

    def _finish_one_tap(self, manager, restore_path=None):
        # Never leave inputs disabled after a later task fails or is cancelled.
        if self._one_tap_inputs_disabled:
            try:
                restored = self._set_one_tap_inputs(
                    True,
                    restore_path
                    if restore_path is not None
                    else self._selected_yaml_path(),
                )
                if restored is False:
                    print(
                        "Failed to verify TDC input restoration after one-tap setup."
                    )
            except Exception as error:
                print("Failed to restore TDC inputs after one-tap setup:", error)
        if self._one_tap_manager is manager:
            self._one_tap_manager = None
        for button, was_enabled in self._one_tap_enabled_states.items():
            button.setEnabled(was_enabled)
        self._one_tap_enabled_states = {}
    
    def reset_status(self, *, preserve_selection=False):
        self._last_mezz_scan_failed_checked = []
        self._suspend_geometry_sync = True
        try:
            for j in range(self.CSM_per_MiniDAQ):
                if not preserve_selection:
                    self.CSM_list[j].TDC_enable[0] = self.mezz_per_CSM * '1'
                for i in range(self.mezz_per_CSM):
                    if not preserve_selection:
                        self.csm_checkbox_list[j][i].setChecked(True)
                    self.set_checkbox_style(j, i, "")
                    for k in range(3):
                        status_key = ("TDC_status", "ASD_status", "DLINE_status")[k]
                        self.set_indicator_state_by_index(j, i, k, status_key, "off")
                self._sync_select_all_checkbox(j)
        finally:
            self._suspend_geometry_sync = False
        self._notify_geometry_sync("mezz status and selection reset")
        return True

    def fpga_global_reset(self):
        fpga_config(self.eth, 5, [1])
        fpga_config(self.eth, 5, [0])
        print("Glocal reset sent")
        return True

    def _connect_mezz_scas(self, which_csm):
        # SCA1 drives mezz JTAG; SCA2 selects the mezz via GPIO. Connect on
        # every setup attempt, including after a board reset or failed scan.
        SCA_connect_checked(
            self.eth, self.get_transID, sca_enable=0b0110,
            which_csm=which_csm, sca_address=0,
        )
