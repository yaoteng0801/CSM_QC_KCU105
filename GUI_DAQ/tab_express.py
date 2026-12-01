from GUI_lowlevel import *
from TDC_config_low_level_function import *
from PyQt5 import QtCore, QtWidgets
from SequentialWorker import SequentialManager
from Worker_load_CSM_bit_ethernet import Worker_load_CSM_bit_ethernet
from Worker_read_CSM_idcode_ethernet import (
    EXPECTED_CSM_FPGA_IDCODE,
    Worker_read_CSM_idcode_ethernet,
)
from buttonLock import ButtonLocker
from sum_file_handler import sum_file_handler
from sync_utils import SyncGuard, set_checkbox_checked, set_indicator_color, set_indicator_state, set_line_edit_text, set_widget_stylesheet
from capture_settings_ini import sync_capture_settings
import os
import fnmatch
import subprocess
import sys
import re
from pathlib import Path
try:
    from vivado_programmer import find_vivado_tools, require_xsdb, resolve_bitstream, validate_jtag_uid
except ImportError:
    # Upstream c374269 imports vivado_programmer.py but did not commit it. Until it
    # does, the rest of the GUI runs and only Vivado/XSDB programming and JTAG scans
    # report the missing file (callers already catch OSError).
    def _vivado_programmer_missing(*_args, **_kwargs):
        raise OSError("vivado_programmer.py is missing from GUI_DAQ (not in upstream c374269)")

    find_vivado_tools = _vivado_programmer_missing
    require_xsdb = _vivado_programmer_missing
    resolve_bitstream = _vivado_programmer_missing
    validate_jtag_uid = _vivado_programmer_missing
from jtag_target_selector import JtagTargetSelector
import datetime
import time

SETTINGS_FILE = "capture_settings.ini"


TEAM_LEADER_NAMES = ("Tiesheng Dai", "Jiajin Ge", "Zhen Yan", "Emmett Salzer", "Edward Diehl", "Chihao Li", "Philipp Fleischmann", "others")


class tab_express(object):

    CSM_TASK_DELAY_MS = 100
    FULL_SETUP_TASK_DELAY_MS = 100
    VIVADO_POST_SETTLE_S = 5

    def __init__(
        self,
        MainWindow,
        eth,
        *,
        ethernet_device_callback,
        lpgbt_tab,
        mezz_tab,
        sca_tab,
        csm_tab,
        rt_calibration_widgets=(),
        geometry_editors=(),
        auto_scan=True,
    ):
        self.eth = eth
        self._ethernet_device_callback = ethernet_device_callback
        self._ethernet_device = ""
        self.lpgbt_tab = lpgbt_tab
        self.mezz_tab = mezz_tab
        self.sca_tab = sca_tab
        self.csm_tab = csm_tab
        self._rt_calibration_widgets = tuple(rt_calibration_widgets)
        self._geometry_editors = tuple(geometry_editors)

        self.FPGA_jtag = JTAGTAPController()
        self._active_managers = []
        self.active_threads = []
        self.action_buttons = []
        self.button_locker = ButtonLocker(self.action_buttons)
        self._sync_guard = SyncGuard((
            "mezz_checkbox",
            "mezz_check_all",
            "mezz_indicator",
            "lpgbt_indicator",
            "spec_file",
            "use_spec",
        ))
        self._button_lock_count = 0
        self._idcode_read_running = False
        self._vivado_process = None
        self._vivado_logfile = None
        self._vivado_last_logfile = None
        self._vivado_log_handle = None
        self._vivado_finished_at = None
        self._vivado_exit_code = None
        self._vivado_status_ok = None
        self._minidaq_restore_status = None
        self._chamber_name_listeners = set()
        self.default_file = '../lpGBT_CSM_prod/firmware/lpgbtcsm_fpga_top.bit'
        self.default_yml = './Mezz_setup/bb5_settings_20260516.yml'
        settings_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), SETTINGS_FILE)
        self.settings = QtCore.QSettings(settings_path, QtCore.QSettings.IniFormat)
        self.thread_load_CSM_bit = None
        self.worker_load_CSM_bit = None
        self.thread_read_CSM_idcode = None
        self.worker_read_CSM_idcode = None
        self.setup_UI(MainWindow)
        self._load_settings()
        if hasattr(self.lpgbt_tab, "link_indicator_listeners"):
            self.lpgbt_tab.link_indicator_listeners.add(self._sync_lpgbt_indicator)
        self.lpgbt_tab.bind_express_tab(self)
        self.lpgbt_tab.fpga_progress_listeners.add(self._sync_fpga_progress)
        self.file_path_box.textChanged.connect(
            lambda path: set_line_edit_text(self.lpgbt_tab.file_path_box, path)
        )
        self.lpgbt_tab.file_path_box.textChanged.connect(
            lambda path: set_line_edit_text(self.file_path_box, path)
        )
        set_line_edit_text(self.lpgbt_tab.file_path_box, self.file_path_box.text())
        self.bind_mezz_tab(self.mezz_tab)
        if auto_scan:
            QtCore.QTimer.singleShot(0, self.jtag_targets.scan)

    def set_ethernet_client(self, eth):
        self.eth = eth
        self.lpgbt_tab.set_ethernet_client(eth)
        self.mezz_tab.eth = eth
        self.sca_tab.eth = eth
        self.csm_tab.eth = eth

    def set_ethernet_device(self, device):
        self._ethernet_device = str(device or "").strip()
        if hasattr(self, "ethernet_interface_label"):
            self.ethernet_interface_label.setText(
                "Ethernet: " + (self._ethernet_device or "No interface selected")
            )

    def current_ethernet_device(self):
        if callable(self._ethernet_device_callback):
            try:
                device = str(self._ethernet_device_callback() or "").strip()
            except Exception:
                device = ""
            if device:
                self._ethernet_device = device
        if hasattr(self, "ethernet_interface_label"):
            self.ethernet_interface_label.setText(
                "Ethernet: " + (self._ethernet_device or "No interface selected")
            )
        return self._ethernet_device

    def bind_mezz_tab(self, mezz_tab):
        old_mezz_tab = getattr(self, "mezz_tab", None)
        mezz_listeners = (
            ("mezz_indicator_listeners", self._sync_mezz_indicator),
            ("checkbox_state_listeners", self._on_express_checkbox_state_changed),
            ("checkbox_style_listeners", self._sync_mezz_checkbox_style),
            ("check_all_state_listeners", self._sync_check_all_state),
            ("spec_file_listeners", self._on_mezz_spec_file_changed),
            ("use_spec_listeners", self._on_mezz_use_spec_changed),
        )
        if old_mezz_tab is not None and old_mezz_tab is not mezz_tab:
            for listener_attr, callback in mezz_listeners:
                listener_set = getattr(old_mezz_tab, listener_attr, None)
                if listener_set is not None:
                    listener_set.remove(callback)
            if hasattr(old_mezz_tab, "set_csm_reload_callback"):
                old_mezz_tab.set_csm_reload_callback(None)
            if hasattr(old_mezz_tab, "set_geometry_load_callback"):
                old_mezz_tab.set_geometry_load_callback(None)

        self.mezz_tab = mezz_tab
        if hasattr(self.mezz_tab, "set_csm_reload_callback"):
            self.mezz_tab.set_csm_reload_callback(self._reload_csms_for_mezz)
        if hasattr(self.mezz_tab, "set_geometry_load_callback"):
            self.mezz_tab.set_geometry_load_callback(self.select_mezzanine)
        self._mirror_express_mezz_widgets_to_mezz_tab()

        for listener_attr, callback in mezz_listeners:
            listener_set = getattr(self.mezz_tab, listener_attr, None)
            if listener_set is not None:
                listener_set.add(callback)

        if hasattr(self, "check_all_box_list"):
            for which_csm in range(min(len(self.check_all_box_list), self.mezz_tab.CSM_per_MiniDAQ)):
                self._sync_check_all_state(which_csm, self.mezz_tab._is_csm_fully_checked(which_csm))

        if hasattr(self.mezz_tab, "spec_file_box"):
            self._on_mezz_spec_file_changed(self.mezz_tab.spec_file_box.text())
        if hasattr(self.mezz_tab, "use_spec"):
            self._on_mezz_use_spec_changed(self.mezz_tab.use_spec.isChecked())

    def _reload_csms_for_mezz(self, selected_csms):
        """Reload the CSM FPGA(s) requested by mezzanine recovery."""
        return self.CSM_bit(selected_csm=tuple(selected_csms))

    def bind_sca_tab(self, sca_tab):
        """Bind Express actions to the visible SCA tab instance."""
        self.sca_tab = sca_tab

    def _mirror_express_mezz_widgets_to_mezz_tab(self):
        """Allow mezz_tab logic to run against Express widgets when have_window=False."""
        if not hasattr(self, "mezz_tab"):
            return

        # Only mirror into headless mezz_tab instances. A full mezz tab already
        # owns its own widgets and should sync via listeners instead.
        if hasattr(self, "csm_checkbox_list") and not getattr(self.mezz_tab, "csm_checkbox_list", None):
            self.mezz_tab.csm_checkbox_list = self.csm_checkbox_list
        if hasattr(self, "csm_indicator_list") and not getattr(self.mezz_tab, "csm_indicator_list", None):
            self.mezz_tab.csm_indicator_list = self.csm_indicator_list
        if hasattr(self, "check_all_box_list") and not getattr(self.mezz_tab, "check_all_checkbox_list", None):
            self.mezz_tab.check_all_checkbox_list = self.check_all_box_list
            self.mezz_tab._check_all_state_cache = [
                box.isChecked() for box in self.check_all_box_list
            ]

        try:
            checkbox_count = sum(len(row) for row in self.mezz_tab.csm_checkbox_list)
            indicator_count = sum(len(row) for row in self.mezz_tab.csm_indicator_list)
            check_all_count = len(self.mezz_tab.check_all_checkbox_list)
            print(
                "[DEBUG] Express-Mezz UI binding ready: "
                f"checkboxes={checkbox_count}, indicators={indicator_count}, "
                f"check_all={check_all_count}"
            )
        except Exception as e:
            print(f"[DEBUG] Express-Mezz UI binding check failed: {e}")

    def _show_asd_threshold_mv(self, code):
        code = max(0, min(255, int(code)))
        voltage_mv = (code - 128) * 2
        blocker = QtCore.QSignalBlocker(self.spin_asd_threshold_mv)
        self.spin_asd_threshold_mv.setValue(voltage_mv)
        del blocker
        self.spin_asd_threshold_mv.setToolTip(f"Hardware ASD main threshold code: {code}")

    def _set_asd_threshold_mv(self, voltage_mv):
        code = max(0, min(255, round(0.5 * voltage_mv + 128)))
        self.mezz_tab.set_asd_main_thr(code)

    def _set_checkbox_checked(self, checkbox, checked):
        set_checkbox_checked(checkbox, checked)

    def _set_lpgbt_indicator(self, idx, color, notify_lpgbt=True):
        with self._sync_guard.enter("lpgbt_indicator") as active:
            if not active:
                return
            if 0 <= idx < len(self.config_indicator_list):
                set_indicator_color(self.config_indicator_list[idx], color)
            if notify_lpgbt and hasattr(self.lpgbt_tab, "_set_link_indicator"):
                self.lpgbt_tab._set_link_indicator(idx, color)

    def _apply_spec_file_path(self, path, notify_mezz=True):
        with self._sync_guard.enter("spec_file") as active:
            if not active:
                return
            if hasattr(self, "spec_file_box"):
                set_line_edit_text(self.spec_file_box, path)

            if notify_mezz and hasattr(self.mezz_tab, "set_spec_file_path"):
                self.mezz_tab.set_spec_file_path(path, notify=False)

    def _apply_use_spec_checked(self, checked, notify_mezz=True):
        with self._sync_guard.enter("use_spec") as active:
            if not active:
                return
            if hasattr(self, "use_spec"):
                self._set_checkbox_checked(self.use_spec, checked)

            if notify_mezz and hasattr(self.mezz_tab, "set_use_spec_checked"):
                self.mezz_tab.set_use_spec_checked(checked, notify=False)
    
    def setup_UI(self, MainWindow):
        sectionLayout = QtWidgets.QVBoxLayout(MainWindow)
        buttonWindow = QtWidgets.QWidget()
        buttonWindow.setSizePolicy(QtWidgets.QSizePolicy.MinimumExpanding, QtWidgets.QSizePolicy.Preferred)
        self.gridLayout = QtWidgets.QGridLayout(buttonWindow)
        self.config_indicator_list = []
        self.lpgbt_checkbox_list = []  # List to hold lpGBT module checkboxes
        self.csm_checkbox_list = []  # List to hold all TDC checkboxes. e.g.self.csm_checkbox_list[CSM][Mezz]
        self.csm_indicator_list = []  # List to hold all color indicators. 
        self.check_all_box_list = []
        single_csm_checkboxes = []
        single_csm_indicators = []
        self.mezz_container = QtWidgets.QWidget()
        self.mezz_grid = QtWidgets.QGridLayout(self.mezz_container)
        self.mezz_grid.setContentsMargins(0, 0, 0, 0)
        self.mezz_grid.setHorizontalSpacing(10)
        self.mezz_grid.setVerticalSpacing(6)

        row = 0
        column = 0
        team_panel = QtWidgets.QWidget()
        team_layout = QtWidgets.QHBoxLayout(team_panel)
        team_layout.setContentsMargins(0, 0, 0, 0)
        team_layout.addWidget(QtWidgets.QLabel("Leading user:"))
        self.team_leader_combo = QtWidgets.QComboBox()
        self.team_leader_combo.addItems(TEAM_LEADER_NAMES)
        self.team_leader_combo.setMinimumWidth(90)
        team_layout.addWidget(self.team_leader_combo)
        self.team_leader_other = QtWidgets.QLineEdit()
        self.team_leader_other.setPlaceholderText("Enter the user's name")
        self.team_leader_other.setMaximumWidth(240)
        self.team_leader_other.hide()
        team_layout.addWidget(self.team_leader_other)
        team_layout.addStretch(1)
        self.team_leader_combo.currentIndexChanged.connect(self._on_team_leader_changed)
        self.team_leader_other.editingFinished.connect(self._save_settings)
        self.gridLayout.addWidget(team_panel, row, column, 1, 5)

        row += 1
        uid_panel = QtWidgets.QWidget()
        uid_layout = QtWidgets.QHBoxLayout(uid_panel)
        uid_layout.setContentsMargins(0, 0, 0, 0)
        uid_layout.setSpacing(0)

        pushButton_load_vivado = create_button(
            "Load miniDAQ",
            slot_function=self.load_vivado,
            layout=uid_layout,
            button_locker=self.button_locker,
            action_buttons=self.action_buttons,
            use_sync_lock=False,
        )
        uid_layout.addSpacing(10)

        uid_pair = QtWidgets.QWidget()
        uid_pair.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
        uid_pair_outer = QtWidgets.QVBoxLayout(uid_pair)
        uid_pair_outer.setContentsMargins(0, 0, 0, 0)
        uid_pair_layout = QtWidgets.QHBoxLayout()
        uid_pair_outer.addLayout(uid_pair_layout)
        uid_pair_layout.setSpacing(8)

        vivado_label = QtWidgets.QLabel("Xilinx tools version:")
        vivado_label.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Preferred)
        uid_pair_layout.addWidget(vivado_label)

        self.vivado_ver = QtWidgets.QLineEdit()
        self.vivado_ver.setText("2019.2")
        self.vivado_ver.setMinimumWidth(50)
        self.vivado_ver.setMaximumWidth(90)
        self.vivado_ver.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Preferred)
        self.vivado_ver.editingFinished.connect(self._save_settings)
        uid_pair_layout.addWidget(self.vivado_ver)

        uid_label = QtWidgets.QLabel("UID:")
        uid_label.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Preferred)
        uid_pair_layout.addWidget(uid_label)

        self.jtag_targets = JtagTargetSelector(
            MainWindow, version_callback=self.vivado_ver.text,
            log_dir=Path(__file__).resolve().parent / 'vivado_log',
            can_scan=self._can_scan_jtag,
        )
        self.jtag_targets.selection_changed.connect(lambda _uid, _device: self._save_settings())
        self.jtag_targets.message.connect(print)
        self.action_buttons.append(self.jtag_targets.scan_button)
        uid_pair_layout.addWidget(self.jtag_targets)

        port_label = QtWidgets.QLabel("Port:")
        port_label.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Preferred)
        uid_pair_layout.addWidget(port_label)

        self.port_input = QtWidgets.QLineEdit()
        self.port_input.setText("3121")
        self.port_input.setMinimumWidth(40)
        self.port_input.setMaximumWidth(80)
        self.port_input.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Preferred)
        self.port_input.editingFinished.connect(self._save_settings)
        uid_pair_layout.addWidget(self.port_input)

        bitfile_row = QtWidgets.QHBoxLayout()
        bitfile_row.setSpacing(8)
        uid_pair_outer.addLayout(bitfile_row)
        bit_file_label = QtWidgets.QLabel("Bit file name:")
        bit_file_label.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Preferred)
        bitfile_row.addWidget(bit_file_label)

        self.bit_file_path = QtWidgets.QLineEdit()
        self.bit_file_path.setText("xcku035_10g24_top")
        self.bit_file_path.setMinimumWidth(160)
        self.bit_file_path.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
        self.bit_file_path.editingFinished.connect(self._save_settings)
        bitfile_row.addWidget(self.bit_file_path, 1)

        status_label = QtWidgets.QLabel("miniDAQ setup status")
        status_label.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Preferred)
        bitfile_row.addWidget(status_label)

        self.status_indicator = QtWidgets.QLabel()
        self.status_indicator.setFixedSize(20, 20)
        self.status_indicator.setStyleSheet("background-color: lightgrey; border: 1px solid black;")
        bitfile_row.addWidget(self.status_indicator)

        uid_layout.addWidget(uid_pair)
        uid_layout.addStretch(1)

        button_height = pushButton_load_vivado.sizeHint().height()
        self.jtag_targets.combo.setFixedHeight(button_height)
        self.port_input.setFixedHeight(button_height)
        self.vivado_ver.setFixedHeight(button_height)
        self.bit_file_path.setFixedHeight(button_height)

        self.gridLayout.addWidget(uid_panel, row, column, 1, 5)

        row += 1
        column = 0
        lpgbt_panel = QtWidgets.QWidget()
        lpgbt_panel.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
        lpgbt_layout = QtWidgets.QHBoxLayout(lpgbt_panel)
        lpgbt_layout.setContentsMargins(0, 0, 0, 0)

        # ------------------------------
        # Load CSM Section
        # ------------------------------
        self.pushButton_load_CSM_bit = create_button( "Load CSM", slot_function=self.load_CSM, layout=lpgbt_layout, button_locker=self.button_locker, action_buttons=self.action_buttons, use_sync_lock=False )
        lpgbt_layout.addStretch(1)

        # Status labels + indicators + checkboxes
        status_labels = ["CSM0 Master", "CSM0 Slave", "CSM1 Master", "CSM1 Slave"]

        for name in status_labels:
            # Checkbox for selecting this module
            checkbox = QtWidgets.QCheckBox(name)
            checkbox.setChecked(True)  # All checked by default
            lpgbt_layout.addWidget(checkbox)
            self.lpgbt_checkbox_list.append(checkbox)

            indicator = QtWidgets.QLabel()
            indicator.setFixedSize(20, 20)
            indicator.setStyleSheet("background-color: lightgrey; border: 1px solid black;")
            self.config_indicator_list.append(indicator)
            lpgbt_layout.addWidget(indicator)
            lpgbt_layout.addStretch(1)

        
        csm_cancel = create_button( "Cancel CSM bit", self.cancel_load_CSM_bit, layout=lpgbt_layout, button_locker=self.button_locker, action_buttons=self.action_buttons, use_sync_lock=False )
        self.pushButton_cancel_CSM_bit = csm_cancel
        self.pushButton_cancel_CSM_bit.setEnabled(False)

        lpgbt_layout.addStretch(1)  # Keep the pair centered as one compact group.

        self.gridLayout.addWidget(lpgbt_panel, row, column, 1, 5)

        row += 1
        csm_panel = QtWidgets.QWidget()
        csm_panel.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
        csm_layout = QtWidgets.QGridLayout(csm_panel)
        csm_layout.setContentsMargins(0, 0, 0, 0)

        self.csm0_box = QtWidgets.QCheckBox("CSM0 programming progress")
        self.csm0_box.setChecked(True)
        csm_layout.addWidget(self.csm0_box, 0, 0, 1, 1)

        self.progress_bar_0 = QtWidgets.QProgressBar()
        self.progress_bar_0.setValue(0)
        self.progress_bar_0.setMinimumWidth(500)
        csm_layout.addWidget(self.progress_bar_0, 0, 1, 1, 2)

        self.test_chamber_1 = QtWidgets.QLineEdit()
        self.test_chamber_1.setFixedWidth(100)
        self.test_chamber_1.setPlaceholderText("e.g. bil1a05")
        self.test_chamber_1.setToolTip("Testing chamber name used for run naming and summary")
        self.test_chamber_1.editingFinished.connect(self._on_testing_chamber_changed)

        chamber_panel_1 = QtWidgets.QWidget()
        chamber_layout_1 = QtWidgets.QHBoxLayout(chamber_panel_1)
        chamber_layout_1.setContentsMargins(0, 0, 0, 0)
        chamber_layout_1.setSpacing(4)
        chamber_layout_1.addWidget(QtWidgets.QLabel("Chamber:"))
        chamber_layout_1.addWidget(self.test_chamber_1)
        chamber_layout_1.addStretch(1)
        csm_layout.addWidget(chamber_panel_1, 0, 3, 1, 2)

        self.csm1_box = QtWidgets.QCheckBox("CSM1 programming progress")
        self.csm1_box.setChecked(True)
        csm_layout.addWidget(self.csm1_box, 2, 0, 1, 1)

        self.progress_bar_1 = QtWidgets.QProgressBar()
        self.progress_bar_1.setValue(0)
        self.progress_bar_1.setMinimumWidth(500)
        csm_layout.addWidget(self.progress_bar_1, 2, 1, 1, 2)

        self.test_chamber_2 = QtWidgets.QLineEdit()
        self.test_chamber_2.setFixedWidth(100)
        self.test_chamber_2.setPlaceholderText("e.g. eos6c08")
        self.test_chamber_2.setToolTip("Testing chamber name used for run naming and summary")
        self.test_chamber_2.editingFinished.connect(self._on_testing_chamber_changed)

        chamber_panel_2 = QtWidgets.QWidget()
        chamber_layout_2 = QtWidgets.QHBoxLayout(chamber_panel_2)
        chamber_layout_2.setContentsMargins(0, 0, 0, 0)
        chamber_layout_2.setSpacing(4)
        chamber_layout_2.addWidget(QtWidgets.QLabel("Chamber:"))
        chamber_layout_2.addWidget(self.test_chamber_2)
        chamber_layout_2.addStretch(1)
        csm_layout.addWidget(chamber_panel_2, 2, 3, 1, 2)

        # csm_layout.addStretch(1)
        self.gridLayout.addWidget(csm_panel, row, column, 1, 5)

        row += 1
        column = 1
        self.ethernet_interface_label = QtWidgets.QLabel("Ethernet: No interface selected")
        self.ethernet_interface_label.setToolTip(
            "Raw Ethernet interface selected on the Ethernet Capture tab"
        )
        self.gridLayout.addWidget(self.ethernet_interface_label, row, 0)
        self.file_path_box = QtWidgets.QLineEdit()
        self.file_path_box.setText(self.default_file)
        self.gridLayout.addWidget(self.file_path_box, row, column, 1, 2)

        column += 2
        create_button( "Browse", slot_function=self.open_file_dialog, layout=self.gridLayout, row=row, column=column, width=1, button_locker=self.button_locker, action_buttons=self.action_buttons )

        # Stack action buttons vertically on the right side of the setup controls.
        self.action_button_column = QtWidgets.QWidget()
        action_button_layout = QtWidgets.QVBoxLayout(self.action_button_column)
        action_button_layout.setContentsMargins(0, 0, 0, 0)

        # Keep JTAG readiness independent of the action lock: unlocking another
        # action must not enable Full setup while discovery is still running.
        self.full_setup_gate = QtWidgets.QWidget()
        full_setup_layout = QtWidgets.QVBoxLayout(self.full_setup_gate)
        full_setup_layout.setContentsMargins(0, 0, 0, 0)
        self.full_setup_button = create_button(
            "Full setup", slot_function=self.mdt_full_setup, layout=full_setup_layout,
            button_locker=self.button_locker, action_buttons=self.action_buttons,
            use_sync_lock=False,
        )
        action_button_layout.addWidget(self.full_setup_gate)
        self.jtag_targets.state_changed.connect(self._update_full_setup_availability)
        self._update_full_setup_availability()

        create_button( "lpGBT link status", slot_function=self.lpgbt_tab.update_status, layout=action_button_layout, button_locker=self.button_locker, action_buttons=self.action_buttons )

        self.tdcexpress = create_button( "TDC Setup", slot_function=self.mezz_tab.TDC_setup_dialog, layout=action_button_layout, button_locker=self.button_locker, action_buttons=self.action_buttons )

        self.live_sca_monitor_button = create_button(
            "Live SCA Monitor",
            slot_function=self._open_live_sca_monitor,
            layout=action_button_layout,
            button_locker=self.button_locker,
            action_buttons=self.action_buttons,
            use_sync_lock=False,
        )

        create_button( "Live CSM Monitor", slot_function=self.csm_tab.open_live_selector, layout=action_button_layout, button_locker=self.button_locker, action_buttons=self.action_buttons, use_sync_lock=False )

        create_button( "MiniDAQ_setup", slot_function=self._open_minidaq_setup_dialog, layout=action_button_layout, button_locker=self.button_locker, action_buttons=self.action_buttons, use_sync_lock=False )
        
        create_button( "Reset status", slot_function=self._reset_mezz_status, layout=action_button_layout, button_locker=self.button_locker, action_buttons=self.action_buttons )

        self.gridLayout.addWidget(self.action_button_column, 1, column+3, 4, 1)  # Align with the setup controls below Team leader.

        # ------------------------------
        # Load Mezzanine Section
        # ------------------------------

        row += 1
        asd_panel = QtWidgets.QWidget()
        asd_layout = QtWidgets.QHBoxLayout(asd_panel)
        asd_layout.setContentsMargins(0, 0, 0, 0)
        asd_layout.addWidget(self.mezz_tab.pushButton_ASD_enable_all)
        asd_layout.addWidget(self.mezz_tab.pushButton_ASD_disable_all)
        asd_layout.addSpacing(12)
        asd_layout.addWidget(QtWidgets.QLabel("ASD main threshold"))
        self.spin_asd_threshold_mv = QtWidgets.QSpinBox()
        self.spin_asd_threshold_mv.setRange(-256, 254)
        self.spin_asd_threshold_mv.setSingleStep(2)
        self.spin_asd_threshold_mv.setKeyboardTracking(False)
        self._show_asd_threshold_mv(self.mezz_tab.asd_main_thr_value())
        self.spin_asd_threshold_mv.valueChanged.connect(self._set_asd_threshold_mv)
        self.mezz_tab.asd_main_thr_listeners.add(self._show_asd_threshold_mv)
        asd_layout.addWidget(self.spin_asd_threshold_mv)
        asd_layout.addWidget(QtWidgets.QLabel("mV"))
        asd_layout.addStretch(1)
        self.gridLayout.addWidget(asd_panel, row, 0, 1, 5)

        row += 1
        selection_panel = QtWidgets.QWidget()
        selection_layout = QtWidgets.QHBoxLayout(selection_panel)
        selection_layout.setContentsMargins(0, 0, 0, 0)
        selection_layout.addWidget(QtWidgets.QLabel("Selection method"))
        self.mezz_selection_method = QtWidgets.QComboBox()
        self.mezz_selection_method.addItems(("Auto", "Chamber-depend", "Manual"))
        self.mezz_selection_method.setCurrentText("Chamber-depend")
        self.mezz_selection_method.currentTextChanged.connect(
            lambda method: self.mezz_tab.set_scan_selection_method(method.strip().lower())
        )
        self.mezz_selection_method.setToolTip(
            "Auto: all mezzanines; Chamber-depend: reference-file range; "
            "Manual: keep the checked mezzanines."
        )
        selection_layout.addWidget(self.mezz_selection_method)
        selection_layout.addStretch(1)
        self.gridLayout.addWidget(selection_panel, row, 0, 1, 5)

        row += 1
        column = 0

        # Add 'JTAG rate' spinbox
        mezz_row = 1
        for j in range(self.mezz_tab.CSM_per_MiniDAQ):
            # "Check All" box for each CSM
            check_all_box = QtWidgets.QCheckBox(f"All CSM{j}")
            check_all_box.setChecked(self.mezz_tab._is_csm_fully_checked(j))
            check_all_box.stateChanged.connect(
                lambda state, which_csm=j: self._on_express_check_all_changed(which_csm, state)
            )
            self.check_all_box_list.append(check_all_box)
            self.mezz_grid.addWidget(check_all_box, mezz_row, 0, 1, 5)
            mezz_row += 1

            # widget arrangement
            mezz_widget_base_row = mezz_row
            single_csm_checkboxes = []
            single_csm_indicators = []

            for i in range(self.mezz_tab.mezz_per_CSM):
                mezz_id = i + j*20
                checked = self.mezz_tab.CSM_list[j].TDC_enable[0][i] == '1'

                mezz_widget, checkbox, indicators = self.create_mezz_widget(
                    mezz_id=mezz_id,
                    checked=checked,
                    csm_id=j
                )

                single_csm_checkboxes.append(checkbox)
                single_csm_indicators.append(indicators)

                display_row = mezz_widget_base_row + (i % 2)
                display_col = i // 2
                self.mezz_grid.addWidget(mezz_widget, display_row, display_col)

            self.csm_checkbox_list.append(single_csm_checkboxes)
            self.csm_indicator_list.append(single_csm_indicators)

            # spacing between CSM0 and CSM1
            mezz_row = mezz_widget_base_row + 3

        column += 1
        self.use_spec = QtWidgets.QCheckBox("Use another TDC/ASD config")
        self.use_spec.setChecked(False)
        self.gridLayout.addWidget(self.use_spec, row, column, 1, 1)

        column -= 1
        mezz_setup = create_button( "Mezz Config", slot_function=self._run_mezz_setup, layout=self.gridLayout, row=row, column=column, width=1, button_locker=self.button_locker, action_buttons=self.action_buttons, use_sync_lock=False )
        self.pushButton_mezz_setup = mezz_setup
        
        column += 2
        self.spec_file_box = QtWidgets.QLineEdit()
        self.gridLayout.addWidget(self.spec_file_box, row, column, 1, 2)

        column += 2
        create_button( "Browse", slot_function=self.open_yml_dialog, layout=self.gridLayout, row=row, column=column, width=1, button_locker=self.button_locker, action_buttons=self.action_buttons, use_sync_lock=False)

        self.use_spec.toggled.connect(self._on_express_use_spec_changed)
        self.spec_file_box.textChanged.connect(self._on_express_spec_file_changed)
        
        mezz_setup_width = 2*mezz_setup.sizeHint().width()
        mezz_setup.setFixedWidth(mezz_setup_width)
        pushButton_load_vivado.setFixedWidth(mezz_setup_width)
        self.pushButton_load_CSM_bit.setFixedWidth(mezz_setup_width)
        csm_cancel.setFixedWidth(mezz_setup_width)

        # Add mezz panel into the main sectionLayout AFTER header
        sectionLayout.addWidget(buttonWindow)     # existing header/buttons
        sectionLayout.addWidget(self.mezz_container)  # NEW mezz block panel

    def _reset_mezz_status(self):
        """Clear indicators, then apply the selected mezzanine policy."""
        self.mezz_tab.reset_status(preserve_selection=True)
        return self.select_mezzanine()

    def select_mezzanine(self):
        """Load chamber geometry, then apply the Mezz Config selection method."""
        method = self.mezz_selection_method.currentText().strip().lower()
        self.mezz_tab.set_scan_selection_method(method)
        chamber_names = [
            self._normalize_chamber_name(self.test_chamber_1.text()),
            self._normalize_chamber_name(self.test_chamber_2.text()),
        ]
        self.test_chamber_1.setText(chamber_names[0])
        self.test_chamber_2.setText(chamber_names[1])
        # Save even blank names so a prior run's chamber cannot affect this scan.
        self._save_settings()

        if any(chamber_names):
            for widget in getattr(self, "_rt_calibration_widgets", ()):
                widget.apply_chamber_name_from_settings()
            self._load_chamber_geometries()
        else:
            print("No chamber name entered; skipping chamber geometry load.")

        if method == "auto":
            for csm_idx in range(self.mezz_tab.CSM_per_MiniDAQ):
                for mezz_idx in range(self.mezz_tab.mezz_per_CSM):
                    self.mezz_tab.set_checkbox_state(csm_idx, mezz_idx, True, notify=True)
        elif method == "chamber-depend":
            hv_status = self.settings.value("run/hv_status", "OFF", type=str).strip().upper()
            run_no = "00523966" if hv_status == "ON" else "00523968"
            for csm_idx in range(self.mezz_tab.CSM_per_MiniDAQ):
                chamber_name = chamber_names[csm_idx] if csm_idx < len(chamber_names) else ""
                setting_key = f"run/chamber_{csm_idx + 1}_mezz_num"
                if not chamber_name:
                    self.settings.remove(setting_key)
                    print(f"CSM{csm_idx}: no chamber specified; keeping current mezzanine selection.")
                    continue
                maximum_mezz = None
                if chamber_name:
                    filename = f"run{run_no}_{chamber_name}.sum"
                    reference_path = os.path.abspath(
                        os.path.join(os.path.dirname(__file__), "..", "..", "mdtphase2_ref", run_no, filename)
                    )
                    if os.path.isfile(reference_path):
                        try:
                            maximum_mezz = sum_file_handler(reference_path).maximum_mezz()
                        except Exception as error:
                            print(f"failed to read reference data for CSM{csm_idx}: {error}")
                    else:
                        print(f"reference data not found for CSM{csm_idx}: {reference_path}")
                if maximum_mezz is None:
                    self.settings.remove(setting_key)
                    self._select_mezz_range(csm_idx, -1)
                    continue
                try:
                    maximum_mezz = int(maximum_mezz)
                except (TypeError, ValueError):
                    print(f"invalid mezzanine maximum for CSM{csm_idx}: {maximum_mezz!r}")
                    self.settings.remove(setting_key)
                    self._select_mezz_range(csm_idx, -1)
                    continue
                if not 0 <= maximum_mezz < self.mezz_tab.mezz_per_CSM:
                    print(f"invalid mezzanine maximum for CSM{csm_idx}: {maximum_mezz}")
                    self.settings.remove(setting_key)
                    self._select_mezz_range(csm_idx, -1)
                    continue
                self.settings.setValue(setting_key, maximum_mezz)
                self._select_mezz_range(csm_idx, maximum_mezz)
            sync_capture_settings(self.settings)
        # Manual deliberately leaves both CSM checkbox selections untouched.

        if hasattr(self.sca_tab, "select_scanned_mezz"):
            self.sca_tab.select_scanned_mezz(self.mezz_tab.selected_mezz_indices())
        return True

    def _load_chamber_geometries(self):
        root = os.path.abspath(os.path.join(
            os.path.dirname(__file__), "..", "..", "mdtphase2_ref", "IIC_catalogues"
        ))
        for index, editor in enumerate(getattr(self, "_geometry_editors", ())):
            chamber = self.settings.value(f"run/test_chamber_{index + 1}", "", type=str).strip()
            if not chamber:
                continue
            side = chamber[:3].upper()
            pattern = f"{chamber}_online_*CSM{index + 1}.txt".lower()
            directories = [
                os.path.join(root, f"{side}online"),
                os.path.join(root, f"{side}_online"),
                os.path.join(root, "catalogue", f"{side}_online"),
            ]
            matches = []
            for directory in directories:
                if os.path.isdir(directory):
                    matches = sorted(
                        os.path.join(directory, name)
                        for name in os.listdir(directory)
                        if fnmatch.fnmatchcase(name.lower(), pattern)
                        and os.path.isfile(os.path.join(directory, name))
                    )
                    if matches:
                        break
            if len(matches) != 1:
                print(f"Geometry {index}: expected one file for {chamber} CSM{index + 1}, found {len(matches)}; geometry unchanged.")
                continue
            if editor._on_load(matches[0]):
                print(f"Geometry {index}: loaded {matches[0]}")
            else:
                print(f"Geometry {index}: failed to load {matches[0]}")

    def _open_live_sca_monitor(self):
        """Open the selector from the SCA tab currently bound to Express."""
        self.sca_tab.open_live_selector()

    def _select_mezz_range(self, csm_idx, maximum_mezz):
        """Select exactly the local mezzanine range 0..maximum_mezz for one CSM."""
        try:
            maximum_mezz = int(maximum_mezz)
        except (TypeError, ValueError):
            return

        for mezz_idx in range(self.mezz_tab.mezz_per_CSM):
            self.mezz_tab.set_checkbox_state(
                csm_idx,
                mezz_idx,
                0 <= mezz_idx <= maximum_mezz,
                notify=True,
            )

    def _save_settings(self):
        self.settings.setValue("last/leading_user", self.team_leader_text())
        self.settings.remove("run/team_leader")
        self.settings.remove("run/team_leader_other")
        self.settings.setValue("last/vivado_version", self.vivado_ver.text())
        self.settings.setValue("last/minidaq_port", self.port_input.text())
        target = self.jtag_targets.selected_target()
        if target is not None:
            self.settings.setValue("last/minidaq_uid", target['uid'])
            self.settings.setValue("last/minidaq_device", target['device'])
        self.settings.setValue("last/bit_file_name", self.bit_file_path.text())
        self.settings.setValue("run/test_chamber_1", self.test_chamber_1.text().strip())
        self.settings.setValue("run/test_chamber_2", self.test_chamber_2.text().strip())
        sync_capture_settings(self.settings)

    def _load_settings(self):
        vivado_ver = self.settings.value(
            "last/vivado_version", self.vivado_ver.text(), type=str
        )
        minidaq_port = self.settings.value(
            "last/minidaq_port", self.port_input.text(), type=str
        )
        minidaq_uid = self.settings.value(
            "last/minidaq_uid", "", type=str
        )
        bit_file_name = self.settings.value(
            "last/bit_file_name", self.bit_file_path.text(), type=str
        )
        test_chamber_1 = self.settings.value("run/test_chamber_1", "", type=str)
        test_chamber_2 = self.settings.value("run/test_chamber_2", "", type=str)
        leading_user = str(self.settings.value("last/leading_user", "", type=str) or "").strip()
        if not leading_user:
            old_choice = self.settings.value("run/team_leader", "a", type=str)
            leading_user = (
                self.settings.value("run/team_leader_other", "", type=str)
                if old_choice == "others" else old_choice
            ) or "a"

        self.team_leader_combo.blockSignals(True)
        self.team_leader_combo.setCurrentIndex(
            TEAM_LEADER_NAMES.index(leading_user)
            if leading_user in TEAM_LEADER_NAMES[:-1]
            else len(TEAM_LEADER_NAMES) - 1
        )
        self.team_leader_combo.blockSignals(False)
        self.team_leader_other.setText(
            "" if leading_user in TEAM_LEADER_NAMES[:-1] else leading_user
        )
        self.team_leader_other.setVisible(self.team_leader_combo.currentText() == "others")
        self.vivado_ver.setText(vivado_ver)
        self.port_input.setText(minidaq_port)
        self.jtag_targets.set_preferred(
            minidaq_uid, self.settings.value("last/minidaq_device", "xcku035_0", type=str)
        )
        self.bit_file_path.setText(bit_file_name)
        self.test_chamber_1.setText(str(test_chamber_1 or ""))
        self.test_chamber_2.setText(str(test_chamber_2 or ""))

    def _on_team_leader_changed(self):
        is_other = self.team_leader_combo.currentText() == "others"
        self.team_leader_other.setVisible(is_other)
        if is_other:
            self.team_leader_other.setFocus()
        self._save_settings()

    def team_leader_text(self) -> str:
        if self.team_leader_combo.currentText() == "others":
            return self.team_leader_other.text().strip()
        return self.team_leader_combo.currentText()

    @staticmethod
    def _normalize_chamber_name(name: str) -> str:
        name = str(name or "").strip().lower()
        if "bee1" in name and "bee1_" not in name:
            name = name.replace("bee1", "bee1_", 1)
        return name

    def testing_chamber_text(self) -> str:
        return self.test_chamber_1_text() or self.test_chamber_2_text()

    def test_chamber_1_text(self) -> str:
        return self._normalize_chamber_name(self.test_chamber_1.text())

    def test_chamber_2_text(self) -> str:
        return self._normalize_chamber_name(self.test_chamber_2.text())

    def add_chamber_name_listener(self, callback):
        if callable(callback):
            self._chamber_name_listeners.add(callback)
            callback(self.test_chamber_1.text().strip(), self.test_chamber_2.text().strip())

    def _on_testing_chamber_changed(self):
        self._save_settings()
        chamber_1 = self.test_chamber_1.text().strip()
        chamber_2 = self.test_chamber_2.text().strip()
        for callback in tuple(self._chamber_name_listeners):
            try:
                callback(chamber_1, chamber_2)
            except Exception as e:
                print(f"[WARN] Failed to update chamber-name listener: {e}")

    def _open_minidaq_setup_dialog(self):
        self.lpgbt_tab.miniDAQ_setup_dialog()

    def mdt_full_setup(self):
        if self.jtag_targets.is_scanning() or self.jtag_targets.selected_target() is None:
            print("Wait for the JTAG scan and select an XCKU target before Full setup.")
            return None
        selected_csms = tuple(self._selected_csm_indices_for_programming())
        selected_csm_set = set(selected_csms)
        selected_lpgbts = tuple(
            index
            for index, checkbox in enumerate(self.lpgbt_checkbox_list)
            if checkbox.isChecked() and (index // 2) in selected_csm_set
        )
        self._full_setup_selected_csms = selected_csms
        self._full_setup_selected_lpgbts = selected_lpgbts
        link_names = ("CSM0 Master", "CSM0 Slave", "CSM1 Master", "CSM1 Slave")
        print(
            "Full setup selection: CSM programming=%s; lpGBT=%s"
            % (
                ", ".join(f"CSM{index}" for index in selected_csms) or "none",
                ", ".join(link_names[index] for index in selected_lpgbts) or "none",
            )
        )
        self.button_locker._lock_action_buttons()

        status = self.load_vivado()

        # If load_vivado did not start a new process, still allow waiting for an
        # already-running Vivado process; otherwise fail early.
        if status is None and not (
            self._vivado_process is not None
            and self._vivado_process.poll() is None
        ):
            self.button_locker._unlock_action_buttons()
            return None

        QtCore.QTimer.singleShot(1000, self._wait_for_vivado_then_run_full_setup)
        return status

    def _update_full_setup_availability(self):
        ready = (not self.jtag_targets.is_scanning()
                 and self.jtag_targets.selected_target() is not None)
        self.full_setup_gate.setEnabled(ready)
        self.full_setup_button.setToolTip(
            "" if ready else "Wait for the JTAG scan to finish and select an XCKU FPGA."
        )

    def _wait_for_vivado_then_run_full_setup(self):
        vivado_proc = self._vivado_process
        if vivado_proc is not None:
            if vivado_proc.poll() is None:
                QtCore.QTimer.singleShot(1000, self._wait_for_vivado_then_run_full_setup)
                return
            # If Vivado has already exited, force status bookkeeping now so
            # the full setup flow can make a deterministic pass/fail decision.
            self._monitor_vivado_process()

        if self._vivado_status_ok is not True:
            logfile = self._vivado_last_logfile if self._vivado_last_logfile else "latest logfile"
            print(f"Skip full setup because miniDAQ programming failed. Please check {logfile} for the details")
            self.button_locker._unlock_action_buttons()
            return None

        remaining_wait_s = self._get_vivado_settle_remaining()
        if remaining_wait_s > 0:
            print(f"Waiting {remaining_wait_s:.1f}s for post-programming link stabilization before full setup...")
            QtCore.QTimer.singleShot(int(remaining_wait_s * 1000), self._wait_for_vivado_then_run_full_setup)
            return
        if self._minidaq_restore_status is None:
            QtCore.QTimer.singleShot(100, self._wait_for_vivado_then_run_full_setup)
            return
        if self._minidaq_restore_status is False:
            print("Skip full setup because fixed MiniDAQ parameters could not be restored.")
            self.button_locker._unlock_action_buttons()
            return

        spec_file = self.spec_file_box.text() if self.use_spec.isChecked() else None

        selected_csms = tuple(getattr(self, "_full_setup_selected_csms", ()))
        selected_lpgbts = tuple(getattr(self, "_full_setup_selected_lpgbts", ()))
        tasks = [
            ("tab_express: miniDAQ_setup_check", self._verify_minidaq_program_status),
        ] + self._build_csm_tasks_selected(selected_lpgbts) + [
            (
                "tab_express: verify_lpgbt_status",
                lambda links=selected_lpgbts: self._verify_selected_lpgbt_status(links),
            ),
            (
                "tab_express: read_fpga_id_and_load_CSM_bit",
                lambda csms=selected_csms: self.CSM_bit(selected_csm=csms),
            ),
        ]

        if self.use_spec.isChecked():
            tasks += [("tab_express: apply new TDC/ASD settings", lambda path=spec_file: self.mezz_tab.apply_settings_from_file(path))]

        tdc_inputs_disabled = False

        def set_tdc_inputs(enable):
            nonlocal tdc_inputs_disabled
            if not enable:
                # The operation may fail after changing only some mezzanines.
                tdc_inputs_disabled = True
            result = self.mezz_tab.TDC_input_config(enable, spec_file if enable else None)
            if enable and result is not False:
                tdc_inputs_disabled = False
            return result

        def restore_tdc_inputs_if_needed():
            if not tdc_inputs_disabled:
                return
            try:
                if set_tdc_inputs(True) is False:
                    print("[ERROR] Could not restore TDC inputs after full setup stopped.")
            except Exception as error:
                print(f"[ERROR] Could not restore TDC inputs after full setup stopped: {error}")

        tasks += [
            ("tab_express: reset status", lambda: self.mezz_tab.reset_status(preserve_selection=True)),
            ("tab_express: load geometry", self.select_mezzanine),
            ("tab_express: mezz_scan",                    self.mezz_tab.mezz_scan),
            ("tab_express: write_TDC_all", lambda: self.mezz_tab._program_for_one_tap(
                "TDC programming", self.mezz_tab.write_TDC_all, 0, "TDC_status"
            )),
            ("tab_express: write_ASD_all", lambda: self.mezz_tab._program_for_one_tap(
                "ASD programming", self.mezz_tab.write_ASD_all, 1, "ASD_status"
            )),
            ("tab_express: switch_off_TDC_input", lambda: set_tdc_inputs(False)),
            ("tab_express: FPGA_reset",                   self.mezz_tab.fpga_global_reset),
            ("tab_express: DLINE_mode", lambda: self.mezz_tab.get_dline_status(
                wait_for_lock=True, timeout_s=10.0, poll_interval_s=0.1
            )),
            ("tab_express: TDC_input", lambda: set_tdc_inputs(True)),
            ("tab_express: check_TDC_status", self.mezz_tab.check_all_TDC_status),
            ("tab_express: check_ASD_status", self.mezz_tab.check_all_ASD_status),
        ]

        try:
            setup_manager = SequentialManager(tasks, delay_ms=500)
            self._active_managers.append(setup_manager)

            setup_manager.finished.connect(restore_tdc_inputs_if_needed)
            setup_manager.finished.connect(lambda mgr=setup_manager: self._cleanup(mgr))
            setup_manager.finished.connect(self.button_locker._unlock_action_buttons)
            setup_manager.main_run()
        except Exception as e:
            print(e)
            self.button_locker._unlock_action_buttons()
            return None

        return 0

    def create_mezz_widget(self, mezz_id, checked, csm_id):
        """
        Creates a compact mezz widget with:
        [checkbox]
        [ind1][ind2][ind3]
        """
        widget = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(widget)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(3)

        # Checkbox on top
        checkbox = QtWidgets.QCheckBox(f"Mezz {mezz_id}")
        checkbox.setChecked(checked)
        checkbox.stateChanged.connect(
            lambda state, which_csm=csm_id, idx=mezz_id % 20:
                self._on_express_checkbox_state_changed(which_csm, idx, state)
        )
        layout.addWidget(checkbox)

        # Horizontal row for indicators
        indicator_row = QtWidgets.QHBoxLayout()
        indicator_row.setSpacing(2)

        indicators = []
        for i in range(3):
            ind = QtWidgets.QLabel()
            ind.setFixedSize(20, 20)
            ind.setStyleSheet("background-color: lightgray; border: 1px solid black;")
            if i == 0:
                ind.setProperty("TDC_status", "off")
            elif i == 1:
                ind.setProperty("ASD_status", "off")
            else:
                ind.setProperty("DLINE_status", "off")
            indicator_row.addWidget(ind)
            indicators.append(ind)

        layout.addLayout(indicator_row)

        # Prevent stretching
        widget.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)

        return widget, checkbox, indicators

    def load_CSM(self):
        remaining_wait_s = self._get_vivado_settle_remaining()
        if remaining_wait_s > 0:
            print(f"Waiting {remaining_wait_s:.1f}s for post-programming link stabilization before loading CSM...")
            QtCore.QTimer.singleShot(int(remaining_wait_s * 1000), self.load_CSM)
            return None

        print("Starting load procedure for selected CSMs…")
        selected_tasks = self._build_csm_tasks_selected()
        self.button_locker._lock_action_buttons()

        tasks = selected_tasks + [
            ("tab_express: verify_lpgbt_status", self._verify_selected_lpgbt_status),
            ("tab_express: read_fpga_id_and_load_CSM_bit", self.CSM_bit),
        ]

        try:
            manager = SequentialManager(tasks, self.CSM_TASK_DELAY_MS)
            self._active_managers.append(manager)

            manager.finished.connect(lambda: self._cleanup(manager))
            if self.button_locker is not None:
                manager.finished.connect(self.button_locker._unlock_action_buttons)
            manager.main_run()

        except Exception:
            self.button_locker._unlock_action_buttons()
            raise

        return 0

    def _run_mezz_setup(self):
        # Re-apply the Express values at dispatch time so the shared Mezz Config
        # controller is authoritative even if a value was changed
        # programmatically without emitting a Qt signal.
        self.mezz_tab.set_spec_file_path(
            self.spec_file_box.text(), notify=False
        )
        self.mezz_tab.set_use_spec_checked(
            self.use_spec.isChecked(), notify=False
        )
        print("Starting Ethernet mezzanine configuration...")
        self.button_locker._lock_action_buttons()

        try:
            manager = self.mezz_tab.oneTap_setup()
        except Exception:
            self.button_locker._unlock_action_buttons()
            raise

        if manager is None:
            self.button_locker._unlock_action_buttons()
            return None

        try:
            manager.finished.connect(self.button_locker._unlock_action_buttons)
        except Exception:
            self.button_locker._unlock_action_buttons()

        return manager

    def _verify_selected_lpgbt_status(self, selected_indices=None):
        failed_modules = []
        status_labels = ["CSM0 Master", "CSM0 Slave", "CSM1 Master", "CSM1 Slave"]
        selected = (
            {int(index) for index in selected_indices}
            if selected_indices is not None
            else {
                index
                for index, checkbox in enumerate(self.lpgbt_checkbox_list)
                if checkbox.isChecked()
            }
        )

        if not selected:
            return True
        try:
            ready_mask = self.lpgbt_tab.update_status()
        except Exception as error:
            print(f"[ERROR] Cannot verify selected lpGBT uplinks: {error}")
            ready_mask = None
        for idx in sorted(selected):
            if not (0 <= idx < len(self.config_indicator_list)):
                continue

            ready = ready_mask is not None and bool(ready_mask & (1 << idx))
            self._set_lpgbt_indicator(idx, "green" if ready else "red", notify_lpgbt=False)
            if not ready:
                failed_modules.append(status_labels[idx])

        if failed_modules:
            print("[FATAL] lpGBT load failed for selected module(s): " + ", ".join(failed_modules))
            return False

        return True

    def _program_lpgbt_ethernet(self, which_csm, is_master, indicator_index):
        """Run one selected Ethernet lpGBT programming task."""
        role = "master" if is_master else "slave"
        self._set_lpgbt_indicator(indicator_index, "lightgray", notify_lpgbt=False)
        print(f"Configuring CSM{which_csm} {role} lpGBT over Ethernet...")

        configured = self.lpgbt_tab.configure_lpgbt_link(
            which_csm, is_master, verify_slave=not bool(is_master)
        )
        if configured is False:
            self._set_lpgbt_indicator(indicator_index, "red", notify_lpgbt=False)
            print(f"CSM{which_csm} {role} lpGBT Ethernet configuration failed.")
            return False

        print(f"CSM{which_csm} {role} lpGBT Ethernet configuration completed.")
        return True
    
    # allow multiple inputs, no upper limit
    def release_buttons(self, *buttons): 
        for button in buttons:
            button.setEnabled(True)
        return 0

    def CSM_bit(self, selected_csm=None):
        self.button_locker._lock_action_buttons()
        try:
            self.csm0_box.setEnabled(False)
            self.csm1_box.setEnabled(False)

            if selected_csm is None:
                selected_csm = self._selected_csm_indices_for_programming()
            else:
                selected_csm = [int(which_csm) for which_csm in selected_csm]

            if not selected_csm:
                print("None chosen, please select a CSM board")
                return False

            for which_csm in selected_csm:
                print(f"Read CSM{which_csm} FPGA IDCODE")
                if not self.read_fpga_id(
                    which_csm=which_csm,
                    bypass_action_lock=True,
                    manage_action_lock=False,
                ):
                    return False

                print(f"Load CSM{which_csm} bit framework")
                if not self.load_fpga_bit(which_csm=which_csm):
                    return False
        except Exception as e:
            print(e)
            return False
        finally:
            self.enable_load_CSM_bit_button()
            self.button_locker._unlock_action_buttons()

        return 0

    def _selected_csm_indices_for_programming(self):
        """Return CSM boards selected for FPGA programming.

        The four lpGBT checkboxes select only lpGBT configuration tasks.  They
        must not prevent an independently selected CSM FPGA from being loaded.
        """
        progress_boxes = (self.csm0_box, self.csm1_box)
        return [
            which_csm
            for which_csm, progress_box in enumerate(progress_boxes)
            if progress_box.isChecked()
        ]

    def read_fpga_id(self, which_csm=0, state=None, bypass_action_lock=False, manage_action_lock=True):
        if state is not None and state != QtCore.Qt.Checked:
            return

        if (self.worker_load_CSM_bit is not None or self.worker_read_CSM_idcode is not None
                or self.lpgbt_tab.fpga_operation_busy()):
            print("An Ethernet CSM programming operation is already running.")
            return False

        device = self.current_ethernet_device()
        if not device or "ERROR" in device:
            print("No valid Ethernet interface is selected in the Ethernet Capture tab.")
            return False

        if manage_action_lock:
            self._idcode_read_running = True
            self.button_locker._lock_action_buttons()
            self.csm0_box.setEnabled(False)
            self.csm1_box.setEnabled(False)

        result = {"idcode": None, "configured": False}
        try:
            thread = QtCore.QThread()
            worker = Worker_read_CSM_idcode_ethernet(
                which_csm=which_csm,
                ethernet_device=device,
                target_sca=0,
            )
            self.thread_read_CSM_idcode = thread
            self.worker_read_CSM_idcode = worker
            worker.moveToThread(thread)
            thread.started.connect(worker.run)
            worker.message_out.connect(self.print_message)
            worker.idcode_signal.connect(
                lambda csm, idcode, configured: (
                    result.update(idcode=int(idcode), configured=bool(configured)),
                    self._on_fpga_idcode_result(csm, idcode, configured),
                )
            )
            worker.finished.connect(thread.quit)
            worker.finished.connect(worker.deleteLater)
            thread.finished.connect(thread.deleteLater)
            thread.start()
            loop = QtCore.QEventLoop()
            thread.finished.connect(loop.quit)
            loop.exec_()
            return result["idcode"] == EXPECTED_CSM_FPGA_IDCODE
        except Exception as error:
            print(f"CSM{which_csm} Ethernet IDCODE read failed: {error}")
            return False
        finally:
            self.worker_read_CSM_idcode = None
            self.thread_read_CSM_idcode = None
            if manage_action_lock:
                self.csm0_box.setEnabled(True)
                self.csm1_box.setEnabled(True)
                self._idcode_read_running = False
                self.button_locker._unlock_action_buttons()

    def _on_fpga_idcode_result(self, csm, _idcode, configured):
        if not configured:
            self.update_progress(csm, 0)
         

    def enable_load_CSM_bit_button(self):
        self.csm0_box.setEnabled(True)
        self.csm1_box.setEnabled(True)


    def update_progress(self, csm, value):
        self._sync_fpga_progress(csm, value)
        self.lpgbt_tab.update_progress(csm, value, notify=False)

    def _sync_fpga_progress(self, csm, value):
        if csm == 0:
            self.progress_bar_0.setValue(value)
        elif csm == 1:
            self.progress_bar_1.setValue(value)


    def print_message(self,str):
        print(str)

    def _set_load_CSM_bit_busy(self, busy):
        if hasattr(self, "pushButton_load_CSM_bit") and self.pushButton_load_CSM_bit is not None:
            self.pushButton_load_CSM_bit.setEnabled(not busy)
        if hasattr(self, "pushButton_cancel_CSM_bit") and self.pushButton_cancel_CSM_bit is not None:
            self.pushButton_cancel_CSM_bit.setEnabled(busy)

    def load_fpga_bit(self, which_csm=0):
        if (self.worker_load_CSM_bit is not None or self.worker_read_CSM_idcode is not None
                or self.lpgbt_tab.fpga_operation_busy()):
            print("An Ethernet CSM programming operation is already running.")
            return False

        device = self.current_ethernet_device()
        if not device or "ERROR" in device:
            print("No valid Ethernet interface is selected in the Ethernet Capture tab.")
            return False
        
        self._set_load_CSM_bit_busy(True)
        self.update_progress(which_csm, 0)
        programmed = {"ok": False}
        thread = QtCore.QThread()
        worker = Worker_load_CSM_bit_ethernet(
            which_csm=which_csm,
            file_name=self.file_path_box.text(),
            ethernet_device=device,
            target_sca=0,
        )
        self.thread_load_CSM_bit = thread
        self.worker_load_CSM_bit = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.message_out.connect(self.print_message)
        worker.progress_signal.connect(
            lambda value, csm=which_csm: self.update_progress(csm, value)
        )
        worker.programmed_signal.connect(lambda _csm: programmed.update(ok=True))
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.start()
        loop = QtCore.QEventLoop()
        thread.finished.connect(loop.quit)
        loop.exec_()
        self._finish_load_CSM_bit()
        return programmed["ok"]


    def cancel_load_CSM_bit(self):
        if self.worker_load_CSM_bit is None:
            return
        if hasattr(self, "pushButton_cancel_CSM_bit") and self.pushButton_cancel_CSM_bit is not None:
            self.pushButton_cancel_CSM_bit.setEnabled(False)
        self.worker_load_CSM_bit.request_cancel()
        print("Cancel requested for CSM bit load.")


    def _finish_load_CSM_bit(self):
        self.worker_load_CSM_bit = None
        self.thread_load_CSM_bit = None
        self._set_load_CSM_bit_busy(False)


    def cleanup_thread(self, thread, worker):
        if (thread, worker) in self.active_threads:
            self.active_threads.remove((thread, worker))

    def open_file_dialog(self):
        options = QtWidgets.QFileDialog.Options()
        file_path, _ = QtWidgets.QFileDialog.getOpenFileName(
            None,
            "Select a File",
            self.default_file,
            "Bitstream Files (*.bit);;All Files (*)",
            options=options,
        )

        if file_path:
            self.file_path_box.setText(file_path)

    def open_yml_dialog(self):
        options = QtWidgets.QFileDialog.Options()
        file_path, _ = QtWidgets.QFileDialog.getOpenFileName(
            None,
            "Select a File",
            self.default_yml,
            "YAML Files (*.yml *.yaml);;All Files (*)",
            options=options,
        )

        if file_path:
            self.spec_file_box.setText(file_path)

    def _can_scan_jtag(self):
        return (self.button_locker._button_lock_count == 0
                and (self._vivado_process is None or self._vivado_process.poll() is not None))

    def load_vivado(self):
        if self.jtag_targets.is_scanning():
            print("Wait for the JTAG scan before programming MiniDAQ.")
            return None
        if self._vivado_process is not None and self._vivado_process.poll() is None:
            print("MiniDAQ programming is already running. Please wait.")
            return None

        self._vivado_finished_at = None
        self._vivado_exit_code = None
        self._vivado_status_ok = None
        self._minidaq_restore_status = None
        self.status_indicator.setStyleSheet("background-color: lightgrey; border: 1px solid black;")

        target = self.jtag_targets.selected_target()
        if target is None:
            print("Scan JTAG adapters and select an XCKU FPGA before loading MiniDAQ.")
            return None
        uid, device = target['uid'], target['device']

        miniDAQ_port = self.port_input.text().strip()
        if miniDAQ_port == "":
            print("miniDAQ port is empty. Please enter a valid port before loading the miniDAQ board.")
            return None

        self.button_locker._lock_action_buttons()

        today_str = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        gui_dir = os.path.dirname(os.path.abspath(__file__))
        log_dir = os.path.join(gui_dir, "vivado_log")
        os.makedirs(log_dir, exist_ok=True)
        logfile = os.path.join(log_dir, f"log_xsdb_{today_str}.txt")

        # Get Vivado version from config
        vivado_version = self.vivado_ver.text().strip()
        minidaq_framework = self.bit_file_path.text().strip()

        try:
            port = int(miniDAQ_port)
            if not 1 <= port <= 65535:
                raise ValueError("Hardware server port must be between 1 and 65535")
            validate_jtag_uid(uid)
            tools = find_vivado_tools(vivado_version)
            xsdb = require_xsdb(tools)
            bitstream = resolve_bitstream(gui_dir, minidaq_framework)
            probes = bitstream.with_suffix(".ltx")
            work_dir = Path(logfile).with_suffix("")
            work_dir.mkdir(parents=True, exist_ok=True)
            cmd = [
                sys.executable, str(Path(gui_dir) / "vivado_programmer.py"),
                "--vivado", str(tools.executable), "--hw-server", str(tools.hw_server),
                "--bitstream", str(bitstream), "--uid", uid, "--port", str(port),
                "--device", device,
            ]
            if probes.is_file():
                cmd.extend(["--probes", str(probes)])
            if tools.version != vivado_version:
                print(f"Vivado {vivado_version} unavailable; using installed {tools.version} at {tools.executable}")
            print(f"MiniDAQ programmer: XSDB at {xsdb}")
            print(f"MiniDAQ bitstream: {bitstream}")
            self.vivado_ver.setText(tools.version)
            self.bit_file_path.setText(str(bitstream))
            self._save_settings()
        except (OSError, ValueError) as error:
            print(f"[ERROR] Cannot start MiniDAQ programming: {error}")
            self.button_locker._unlock_action_buttons()
            return None

        try:
            self._vivado_log_handle = open(logfile, "w", buffering=1)
            self._vivado_process = subprocess.Popen(
                cmd,
                cwd=str(work_dir),
                stdout=self._vivado_log_handle,
                stderr=subprocess.STDOUT,
            )
            self._vivado_logfile = logfile
            self._vivado_last_stage = None
            self._vivado_last_logfile = logfile
            QtCore.QTimer.singleShot(500, self._monitor_vivado_process)
        except Exception as e:
            print(f"Failed to start XSDB programming: {e}")
            self._vivado_process = None
            self._vivado_logfile = None
            if self._vivado_log_handle is not None:
                try:
                    self._vivado_log_handle.close()
                except Exception:
                    pass
            self._vivado_log_handle = None
            self.button_locker._unlock_action_buttons()
            return None

        print(f"XSDB programming started with UID {uid} and port {miniDAQ_port}. Log: {logfile}")
        return 0

    def _log_has_error_or_fatal(self, logfile):
        if not logfile:
            return True

        fail_signatures = (
            "/settings64.sh: no such file or directory",
            "bash: hw_server: command not found",
            "bash: vivado_lab: command not found",
        )

        try:
            with open(logfile, "r", errors="ignore") as f:
                for line in f:
                    line_lower = line.lower()
                    if (
                        re.match(r"^\s*(ERROR|FATAL)\s*[:\[]", line, re.IGNORECASE)
                        or "could not be found" in line_lower
                        or any(signature in line_lower for signature in fail_signatures)
                    ):
                        return True
        except Exception as e:
            print(f"Failed to parse programming logfile {logfile}: {e}")
            return True

        return False

    def _verify_minidaq_program_status(self):
        if (self._vivado_status_ok is True and self._vivado_exit_code == 0
                and self._minidaq_restore_status is True):
            return True

        logfile = self._vivado_last_logfile if self._vivado_last_logfile else "latest logfile"
        print(f"miniDAQ program fails, please check {logfile} for the details")
        return False

    def _monitor_vivado_process(self):
        if self._vivado_process is None:
            return

        try:
            with open(self._vivado_logfile, errors="replace") as stream:
                stages = [line.strip() for line in stream if line.startswith("MINIDAQ_STAGE ")]
            if stages and stages[-1] != getattr(self, "_vivado_last_stage", None):
                self._vivado_last_stage = stages[-1]
                print("XSDB: " + stages[-1].removeprefix("MINIDAQ_STAGE "))
        except (OSError, TypeError):
            pass
        ret = self._vivado_process.poll()
        if ret is None:
            QtCore.QTimer.singleShot(500, self._monitor_vivado_process)
            return

        logfile = self._vivado_logfile
        self._vivado_process = None
        self._vivado_logfile = None
        if self._vivado_log_handle is not None:
            try:
                self._vivado_log_handle.close()
            except Exception:
                pass
            self._vivado_log_handle = None

        has_error_or_fatal = self._log_has_error_or_fatal(logfile)

        try:
            with open(logfile, errors="replace") as stream:
                verified = any(line.strip() == "MINIDAQ_PROGRAM_SUCCESS" for line in stream)
        except (OSError, TypeError):
            verified = False

        if ret == 0 and not has_error_or_fatal and verified:
            self._vivado_finished_at = time.time()
            self._vivado_exit_code = 0
            self._vivado_status_ok = True
            self.status_indicator.setStyleSheet("background-color: khaki; border: 1px solid black;")
            print(f"miniDAQ program success; restoring fixed parameters after link stabilization. Log: {logfile}")
            finished_at = self._vivado_finished_at
            QtCore.QTimer.singleShot(
                int(self.VIVADO_POST_SETTLE_S * 1000),
                lambda: self._restore_minidaq_after_vivado(finished_at),
            )
            return

        self._vivado_finished_at = None
        self._vivado_exit_code = ret if ret != 0 else 1
        self._vivado_status_ok = False
        self.status_indicator.setStyleSheet("background-color: red; border: 1px solid black;")

        if ret != 0:
            print(f"XSDB programming exited with code {ret}. Check log: {logfile}")
        if ret == 0 and not verified:
            print(f"XSDB did not confirm successful FPGA configuration. Check log: {logfile}")
        if has_error_or_fatal:
            print(f"Detected ERROR or FATAL in programming logfile: {logfile}")

        print(f"miniDAQ program fails, please check {logfile} for the details")
        self.button_locker._unlock_action_buttons()

    def _restore_minidaq_after_vivado(self, finished_at):
        """Apply the fixed INI only after this XSDB programming run succeeds."""
        if self._vivado_status_ok is not True or self._vivado_finished_at != finished_at:
            return
        try:
            if not self.lpgbt_tab.miniDAQ_reg.load_parameters():
                raise RuntimeError("minidaq_parameters.ini is missing or invalid")
            self.lpgbt_tab.apply_saved_minidaq_parameters()
            self.settings.sync()
            run_mode = str(self.settings.value("run/run_mode", "", type=str) or "").strip()
            if not run_mode and self.settings.value("run/mode_profile", -1, type=int) == 4:
                run_mode = "Triggered_internal"  # older capture_settings.ini files
            if run_mode == "Triggered_internal":
                self.lpgbt_tab.set_run_modes(
                    0, 0, en_int_trigger=1, enable_hit=1,
                )
        except Exception as exc:
            self._minidaq_restore_status = False
            self.status_indicator.setStyleSheet("background-color: red; border: 1px solid black;")
            print(f"[ERROR] miniDAQ programmed, but fixed parameter restore failed: {exc}")
        else:
            self._minidaq_restore_status = True
            self.status_indicator.setStyleSheet("background-color: green; border: 1px solid black;")
            print("Fixed MiniDAQ parameters restored after programming.")
        finally:
            self.button_locker._unlock_action_buttons()

    def _get_vivado_settle_remaining(self):
        if self._vivado_finished_at is None:
            return 0.0

        elapsed_s = time.time() - self._vivado_finished_at
        remaining_s = self.VIVADO_POST_SETTLE_S - elapsed_s
        return remaining_s if remaining_s > 0 else 0.0

    def _build_csm_tasks_selected(self, selected_indices=None):
        """Build CSM tasks only for selected modules based on checkbox state."""
        tasks = []
        csm_configs = [
            ("tab_express: lpgbt_csm0_master", 0, 1, 0),
            ("tab_express: lpgbt_csm0_slave",  0, 0, 1),
            ("tab_express: lpgbt_csm1_master", 1, 1, 2),
            ("tab_express: lpgbt_csm1_slave",  1, 0, 3),
        ]
        
        selected = (
            {int(index) for index in selected_indices}
            if selected_indices is not None
            else {
                index
                for index, checkbox in enumerate(self.lpgbt_checkbox_list)
                if checkbox.isChecked()
            }
        )
        for i, (name, csm_idx, is_master, color_idx) in enumerate(csm_configs):
            if i in selected:
                tasks.append((
                    name,
                    lambda csm=csm_idx, master=is_master, indicator=color_idx:
                    self._program_lpgbt_ethernet(csm, master, indicator),
                ))
        
        return tasks

    def _on_express_checkbox_state_changed(self, which_csm, index, state):
        with self._sync_guard.enter("mezz_checkbox") as active:
            if not active:
                return
            checked = bool(state) if isinstance(state, bool) else (state == QtCore.Qt.Checked)
            try:
                checkbox = self.csm_checkbox_list[which_csm][index]
            except Exception:
                checkbox = None

            self._set_checkbox_checked(checkbox, checked)

            if hasattr(self.mezz_tab, "set_checkbox_state"):
                self.mezz_tab.set_checkbox_state(which_csm, index, checked, notify=True)
            else:
                state = QtCore.Qt.Checked if checked else QtCore.Qt.Unchecked
                self.mezz_tab.update_TDC_enable(which_csm, index, state)

    def _on_express_check_all_changed(self, which_csm, state):
        with self._sync_guard.enter("mezz_check_all") as active:
            if not active:
                return
            self.mezz_tab.check_all_checkboxes(which_csm, state)

    def _sync_check_all_state(self, which_csm, checked):
        if not hasattr(self, "check_all_box_list"):
            return
        if not (0 <= which_csm < len(self.check_all_box_list)):
            return
        with self._sync_guard.enter("mezz_check_all") as active:
            if not active:
                return
            checkbox = self.check_all_box_list[which_csm]
            self._set_checkbox_checked(checkbox, checked)

    def _sync_mezz_checkbox_style(self, which_csm, index, stylesheet):
        try:
            checkbox = self.csm_checkbox_list[which_csm][index]
        except Exception:
            return

        checkbox.setStyleSheet(stylesheet)

    def _sync_lpgbt_indicator(self, idx, color):
        if not (0 <= idx < len(self.lpgbt_checkbox_list)):
            return
        if not self.lpgbt_checkbox_list[idx].isChecked():
            return
        self._set_lpgbt_indicator(idx, color, notify_lpgbt=False)

    def _sync_mezz_indicator(self, csm_idx, mezz_idx, status_idx, status_key, state):
        with self._sync_guard.enter("mezz_indicator") as active:
            if not active:
                return
            try:
                indicator = self.csm_indicator_list[csm_idx][mezz_idx][status_idx]
            except Exception:
                return

            set_indicator_state(indicator, status_key, state)

    def _on_express_spec_file_changed(self, path):
        self._apply_spec_file_path(path, notify_mezz=True)

    def _on_mezz_spec_file_changed(self, path):
        self._apply_spec_file_path(path, notify_mezz=False)

    def _on_express_use_spec_changed(self, checked):
        self._apply_use_spec_checked(checked, notify_mezz=True)

    def _on_mezz_use_spec_changed(self, checked):
        self._apply_use_spec_checked(checked, notify_mezz=False)

    def _cleanup(self, manager):
        if manager in self._active_managers:
            self._active_managers.remove(manager)
