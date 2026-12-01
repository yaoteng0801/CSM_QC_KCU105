import pandas as pd
from PyQt5.QtGui import QGuiApplication
from TDC_config_low_level_function import *
from updater_utils import *
from updater_utils import _LiveMeasurementDriver
from csv_filename_utils import chamber_output_directory, with_chamber_names

def legend_row(text, color):
    row = QHBoxLayout()
    row.addStretch()
    lbl = QLabel(text)
    dot = QLabel("●")
    dot.setStyleSheet(f"color: {color}; font-size: 16px;")
    row.addWidget(lbl)
    row.addWidget(dot)
    row.addStretch()
    return row

class mezz_cell(object):
    def __init__(self):
        self.AVDD_raw = 0
        self.AVDD_return = 0
        self.DVDD_raw = 0
        self.DVDD_return = 0
        self.temp_raw = 0
        self.temp_return = 0
        self.value_list = [self.AVDD_raw,self.AVDD_return,self.DVDD_raw,self.DVDD_return,self.temp_raw,self.temp_return]


class _SCALiveWorker(QtCore.QObject):
    data_ready = QtCore.pyqtSignal(dict, dict, dict)
    message_out = QtCore.pyqtSignal(str)

    def __init__(self, eth, selected_mezz, mezz_per_csm, csv_filename='', parent=None):
        super().__init__(parent)
        self.eth = eth
        self.selected_mezz = sorted(set(int(index) for index in selected_mezz))
        self.mezz_per_csm = int(mezz_per_csm)
        self.csv_filename = str(csv_filename).strip() if csv_filename else ''
        self._measurement_in_flight = False
        self._stop_requested = False
        self._trans_id = 0
        self._scan_index = 0
        self._log_every_n_scans = LIVE_LOG_EVERY_N_SCANS
        self._csv_flush_rows = LIVE_CSV_FLUSH_ROWS
        self._pending_csv_rows = []
        self._mux_list = ['AVDD', 'AVDD_GND', 'DVDD', 'DVDD_GND', 'TEMP', 'TEMP_GND']
        self._selected_by_csm = self._group_selected_mezz()
        self._mapping_cache = {}
        self._adc_initialized_csm = set()
        self._mapping_df = None
        self._conservative_mode = bool(globals().get('LIVE_CONSERVATIVE_MODE', True))
        self._sca_wait = float(globals().get('LIVE_SCA_WAIT_SECONDS', 0.001))
        self._force_reconfigure_each_scan = bool(
            globals().get('LIVE_FORCE_RECONFIG_EACH_SCAN', self._conservative_mode)
        )
        self._csv_fieldnames = self._build_csv_fieldnames()
        self._init_mapping()
        self._init_csv()

    def _group_selected_mezz(self):
        selected_by_csm = {}
        for mezz_index in self.selected_mezz:
            selected_by_csm.setdefault(mezz_index // self.mezz_per_csm, []).append(mezz_index)
        return {which_csm: sorted(mezz_list) for which_csm, mezz_list in selected_by_csm.items()}

    def _init_mapping(self):
        try:
            self._mapping_df = pd.read_csv('sca_mapping.csv', header=[0], index_col=[0])
            self.message_out.emit('sca_mapping.csv loaded successfully.')
        except Exception as e:
            self._mapping_df = None
            self.message_out.emit(f'Error loading sca_mapping.csv: {e}')

    def _get_transID(self):
        self._trans_id = next_sca_trans_id(self._trans_id)
        return self._trans_id

    def _csv_item_name(self, mezz_index, label):
        return f'CSM{mezz_index // self.mezz_per_csm}_Mezz{mezz_index}_{label}'

    def _build_csv_fieldnames(self):
        fieldnames = ['scan']
        for mezz_index in self.selected_mezz:
            for label, unit in [('AVDD', 'V'), ('DVDD', 'V'), ('Temp', 'C')]:
                item_name = self._csv_item_name(mezz_index, label)
                fieldnames.extend([f'{item_name}_raw_adc', f'{item_name}_display_{unit}'])
        return fieldnames

    def _build_csv_path(self):
        filename = self.csv_filename if self.csv_filename else 'sca_monitor.csv'
        csv_path = Path(with_chamber_names(filename)).expanduser()
        if csv_path.suffix == '':
            csv_path = csv_path.with_suffix('.csv')
        if not csv_path.is_absolute():
            output_dir = chamber_output_directory(Path(__file__).resolve().parent / 'sca_output')
            if csv_path.parts and csv_path.parts[0] == 'sca_output':
                csv_path = Path(__file__).resolve().parent / csv_path
            else:
                csv_path = output_dir / csv_path
        return csv_path

    def _init_csv(self):
        self._csv_path = self._build_csv_path()
        self._csv_path.parent.mkdir(parents=True, exist_ok=True)
        if not self._csv_path.exists() or self._csv_path.stat().st_size == 0:
            with self._csv_path.open('w', newline='') as csv_file:
                writer = csv.DictWriter(csv_file, fieldnames=self._csv_fieldnames)
                writer.writeheader()

    def _append_csv_row(self, row):
        with self._csv_path.open('a', newline='') as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=self._csv_fieldnames)
            writer.writerow({fieldname: row.get(fieldname, '') for fieldname in self._csv_fieldnames})

    def _flush_pending_csv_rows(self):
        if not self._pending_csv_rows:
            return
        with self._csv_path.open('a', newline='') as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=self._csv_fieldnames)
            for row in self._pending_csv_rows:
                writer.writerow({fieldname: row.get(fieldname, '') for fieldname in self._csv_fieldnames})
        self._pending_csv_rows.clear()

    def _queue_csv_row(self, row):
        self._pending_csv_rows.append(row)
        if len(self._pending_csv_rows) >= self._csv_flush_rows:
            self._flush_pending_csv_rows()

    def _emit_scan_debug(self, scan_index, text):
        if self._log_every_n_scans <= 1 or scan_index <= 1 or (scan_index % self._log_every_n_scans) == 0:
            self.message_out.emit(text)

    def _resolve_mapping(self, mezz_local_index):
        if mezz_local_index in self._mapping_cache:
            return self._mapping_cache[mezz_local_index]
        if self._mapping_df is None:
            return None
        column_key = str(mezz_local_index)
        if column_key not in self._mapping_df.columns:
            return None
        try:
            mapping = {
                'sca_enable': 2 ** int(self._mapping_df[column_key]['SCA']),
                'mux': {name: int(self._mapping_df[column_key][name]) for name in self._mux_list},
            }
            self._mapping_cache[mezz_local_index] = mapping
            return mapping
        except Exception:
            return None

    def _ensure_sca_adc_ready(self, which_csm):
        if not self._force_reconfigure_each_scan and which_csm in self._adc_initialized_csm:
            return
        SCA_connect(self.eth, sca_enable=0b1111, which_csm=which_csm, sca_address=0x00, verbose=0)
        SCA_config(
            self.eth,
            sca_enable=0b1111,
            which_csm=which_csm,
            sca_address=0x00,
            transID=self._get_transID(),
            channel=SCA_share.CR_CHANNEL,
            datalen=4,
            command=SCA_share.CTRL_W_CRD,
            data=SCA_share.ENADC_DATA,
            wait=self._sca_wait,
        )
        self._adc_initialized_csm.add(which_csm)

    def request_stop(self):
        self._stop_requested = True

    @QtCore.pyqtSlot()
    def stop(self):
        self._stop_requested = True
        try:
            self._flush_pending_csv_rows()
        except Exception:
            pass

    def _should_stop(self):
        return self._stop_requested or self.thread().isInterruptionRequested()

    @QtCore.pyqtSlot()
    def request_measurement(self):
        if self._should_stop():
            return
        if self._measurement_in_flight:
            return
        self._measurement_in_flight = True

        AVDD = {}
        DVDD = {}
        TEMP = {}
        row = {}
        scan_index = self._scan_index + 1
        row['scan'] = scan_index
        aborted = False

        try:
            with ethernet_exclusive_session(self.eth):
                self._request_measurement_locked(AVDD, DVDD, TEMP, row, scan_index)
        except Exception as e:
            self.message_out.emit(f'SCA live measurement failed: {e}')
        finally:
            self._measurement_in_flight = False

    def _request_measurement_locked(self, AVDD, DVDD, TEMP, row, scan_index):
        aborted = False
        try:
            if self._should_stop():
                aborted = True
            if aborted:
                return
            for which_csm in sorted(self._selected_by_csm):
                if self._should_stop():
                    aborted = True
                    break
                self._ensure_sca_adc_ready(which_csm)

                for mezz_index in self._selected_by_csm[which_csm]:
                    if self._should_stop():
                        aborted = True
                        break
                    mezz_local_index = mezz_index % self.mezz_per_csm
                    mapping = self._resolve_mapping(mezz_local_index)
                    if mapping is None:
                        self.message_out.emit(f'TDC{mezz_local_index} mapping missing')
                        continue

                    raw_values = [None] * len(self._mux_list)
                    voltage_values = [None] * len(self._mux_list)
                    for j, mux_name in enumerate(self._mux_list):
                        if self._should_stop():
                            aborted = True
                            break
                        try:
                            adc = SCA_adc_read(
                                self.eth,
                                sca_enable=mapping['sca_enable'],
                                which_csm=which_csm,
                                sca_address=0x00,
                                next_trans_id=self._get_transID,
                                mux_data=mapping['mux'][mux_name],
                                settle_s=self._sca_wait,
                            )
                        except Exception as e:
                            self.message_out.emit(f'TDC{mezz_local_index} {mux_name} read back error')
                            self.message_out.emit(str(e))
                            continue

                        raw_values[j] = adc
                        voltage = adc / 4096.0
                        voltage_values[j] = voltage
                        self._emit_scan_debug(scan_index, f'TDC{mezz_local_index} {mux_name}= {voltage:.3f} V')

                        if j == 1 and voltage_values[0] is not None:
                            cal = voltage_values[0] * 6.7 - voltage_values[1]
                            raw_adc = f'{raw_values[0]}/{raw_values[1]}'
                            AVDD[mezz_index] = cal
                            item_name = self._csv_item_name(mezz_index, 'AVDD')
                            row[f'{item_name}_raw_adc'] = raw_adc
                            row[f'{item_name}_display_V'] = format_csv_text(cal, 'V')

                        elif j == 3 and voltage_values[2] is not None:
                            cal = voltage_values[2] * 6.7 - voltage_values[3]
                            raw_adc = f'{raw_values[2]}/{raw_values[3]}'
                            DVDD[mezz_index] = cal
                            item_name = self._csv_item_name(mezz_index, 'DVDD')
                            row[f'{item_name}_raw_adc'] = raw_adc
                            row[f'{item_name}_display_V'] = format_csv_text(cal, 'V')

                        elif j == 5 and voltage_values[4] is not None:
                            cal = voltage_values[4] * 3.0 - voltage_values[5]
                            temp = (cal - 0.5) * 100.0
                            raw_adc = f'{raw_values[4]}/{raw_values[5]}'
                            TEMP[mezz_index] = temp
                            item_name = self._csv_item_name(mezz_index, 'Temp')
                            row[f'{item_name}_raw_adc'] = raw_adc
                            row[f'{item_name}_display_C'] = format_csv_text(temp, 'C')

                    if aborted:
                        break

                if aborted:
                    break

            if not aborted:
                self._scan_index += 1
                self._queue_csv_row(row)
                self.data_ready.emit(AVDD, DVDD, TEMP)
        finally:
            pass


class _SCALiveController(QtCore.QObject):
    def __init__(self, selected_mezz, n_csm, n_mezz, eth, update_interval_s, csv_filename='', parent=None):
        super().__init__(parent)
        self.selected_mezz = sorted(set(int(index) for index in selected_mezz))
        self.n_csm = int(n_csm)
        self.mezz_per_CSM = int(n_mezz)
        self.n_channels = self.n_csm * self.mezz_per_CSM
        self.update_interval_ms = max(1000, int(float(update_interval_s) * 1000))
        self.csv_filename = csv_filename.strip() if csv_filename else ''

        self.thread = QThread(self)
        self.worker = _SCALiveWorker(
            eth=eth,
            selected_mezz=self.selected_mezz,
            mezz_per_csm=self.mezz_per_CSM,
            csv_filename=self.csv_filename,
        )
        self.worker.moveToThread(self.thread)
        self.driver = _LiveMeasurementDriver(self.worker, self.update_interval_ms)
        self.driver.moveToThread(self.thread)
        self.thread.started.connect(self.driver.start)
        self.thread.finished.connect(self.driver.deleteLater)
        self.thread.finished.connect(self.worker.deleteLater)

        self.data_ready = self.worker.data_ready
        self.message_out = self.worker.message_out

    def start(self):
        if not self.thread.isRunning():
            self.thread.start()

    def stop(self):
        if hasattr(self, 'worker') and self.worker is not None:
            self.worker.request_stop()
            if self.thread.isRunning():
                QMetaObject.invokeMethod(self.worker, 'stop', Qt.QueuedConnection)
        if hasattr(self, 'driver') and self.driver is not None:
            QMetaObject.invokeMethod(self.driver, 'stop', Qt.QueuedConnection)
        if self.thread.isRunning():
            self.thread.requestInterruption()
            self.thread.quit()
            self.thread.wait()

    def detach_window(self, window):
        if self.parent() is not None and hasattr(self.parent(), 'on_display_window_closed'):
            self.parent().on_display_window_closed(window)


class SelectedMezzWindow(QtWidgets.QDialog):
    MIN_PLOT_WIDTH = 500
    # The gap between columns must contain two complete y axes: the right-side
    # temperature axis of one plot and the left-side voltage axis of the next.
    COLUMN_LABEL_PAD = 7.0
    MARKER_ONLY_POINTS = 30
    MEZZ_PER_PAGE = 6

    def __init__(self, selected_mezz, controller, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.Window
            | Qt.WindowTitleHint
            | Qt.WindowSystemMenuHint
        )

        self.selected_mezz = sorted(selected_mezz)
        self.controller = controller
        self.mezz_per_CSM = controller.mezz_per_CSM
        self.n_channels = controller.n_channels
        self.update_interval = max(1, int(controller.update_interval_ms)) / 1000.0
        self.N_POINTS = LIVE_HISTORY_POINTS
        self.N_SELECTED = len(self.selected_mezz)
        self.controller.data_ready.connect(self.on_sca_data)

        self.cell_list = [[], []]
        self.AVDD = {}
        self.DVDD = {}
        self.TEMP = {}

        self.axes = []
        self.axes_r = []
        self.dvdd_lines = []
        self.avdd_lines = []
        self.temperature_lines = []
        self._plot_grid = (None, None)
        self._manual_columns = None
        self._visible_global_indices = []
        self._page = 0
        self.current_time = 0.0
        self._closing = False
        self._draw_skip_counter = 0
        self._redraw_every_n = LIVE_REDRAW_DECIMATION
        self._sample_count = 0
        self._line_mode = False

        fig_width = max(8, min(30, 6 * min(self.N_SELECTED, 5)))
        fig_height = max(6, 3 * ((self.N_SELECTED + 3) // 4))
        self.figure = Figure(figsize=(fig_width, fig_height))
        self.canvas = FigureCanvas(self.figure)

        self.setWindowTitle("Selected Mezz Live Monitor")

        self.init_data()
        self.setup_UI()
        self._fit_to_top_third_of_screen()
        QtCore.QTimer.singleShot(0, self.rebuild_plots)
        self.init_timer()

    def _fit_to_top_third_of_screen(self):
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(1500, 850)
            return

        geometry = screen.availableGeometry()
        width = max(900, min(1600, int(geometry.width() * 0.90)))
        height = max(650, min(950, int(geometry.height() * 0.82)))
        self.setGeometry(
            geometry.x() + max(0, (geometry.width() - width) // 2),
            geometry.y() + max(0, (geometry.height() - height) // 3),
            width,
            height,
        )

    def init_data(self):
        self.time = deque([0.0] * self.N_POINTS, maxlen=self.N_POINTS)

        self.dvdd_data = [
            deque([np.nan] * self.N_POINTS, maxlen=self.N_POINTS)
            for _ in range(self.N_SELECTED)
        ]

        self.avdd_data = [
            deque([np.nan] * self.N_POINTS, maxlen=self.N_POINTS)
            for _ in range(self.N_SELECTED)
        ]

        self.temperature_data = [
            deque([np.nan] * self.N_POINTS, maxlen=self.N_POINTS)
            for _ in range(self.N_SELECTED)
        ]

        return 0

    def setup_UI(self):
        sectionLayout = QHBoxLayout(self)

        plot_side = QVBoxLayout()

        control_row = QHBoxLayout()
        control_row.addWidget(QLabel("Plots per row:"))

        self.layout_mode = QtWidgets.QComboBox()
        self.layout_mode.setFixedWidth(110)
        self.layout_mode.addItem("Auto", None)
        for columns in range(1, 7):
            self.layout_mode.addItem(str(columns), columns)
        self.layout_mode.currentIndexChanged.connect(self.on_layout_mode_changed)
        control_row.addWidget(self.layout_mode)

        control_row.addStretch(1)
        self.page_label = QLabel('Page 1/1')
        self.page_label.setMinimumWidth(95)
        self.page_label.setAlignment(Qt.AlignCenter)
        control_row.addWidget(self.page_label)

        self.btn_prev = QtWidgets.QPushButton()
        self.btn_prev.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_ArrowLeft))
        self.btn_prev.clicked.connect(self.prev_page)
        control_row.addWidget(self.btn_prev)

        self.btn_next = QtWidgets.QPushButton()
        self.btn_next.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_ArrowRight))
        self.btn_next.clicked.connect(self.next_page)
        control_row.addWidget(self.btn_next)

        plot_side.addLayout(control_row)
        plot_side.addWidget(self.canvas)

        # add a block to show different colour dots for DVDD, AVDD, TEMP, act as a legend
        legend_layout = QVBoxLayout()

        legend_layout.addStretch()

        label = QLabel("Colour Legend:")
        legend_layout.addWidget(label)

        legend_layout.addLayout(legend_row("DVDD", "blue"))
        legend_layout.addLayout(legend_row("AVDD", "orange"))
        legend_layout.addLayout(legend_row("TEMP", "red"))

        legend_layout.addStretch()

        sectionLayout.addLayout(plot_side)
        sectionLayout.addLayout(legend_layout)

        for i in range(self.n_channels):
            self.cell_list[i // 20].append(mezz_cell())

        self._clamp_page()

    def _max_pages(self):
        return max(1, math.ceil(self.N_SELECTED / float(self.MEZZ_PER_PAGE)))

    def _current_page_global_indices(self):
        start = self._page * self.MEZZ_PER_PAGE
        end = min(start + self.MEZZ_PER_PAGE, self.N_SELECTED)
        return list(range(start, end))

    def _clamp_page(self):
        max_pages = self._max_pages()
        self._page = max(0, min(self._page, max_pages - 1))
        self.page_label.setText(f'Page {self._page + 1}/{max_pages}')
        self.btn_prev.setEnabled(self._page > 0)
        self.btn_next.setEnabled(self._page < max_pages - 1)

    def prev_page(self):
        self._page -= 1
        self._clamp_page()
        self.rebuild_plots(force=True)

    def next_page(self):
        self._page += 1
        self._clamp_page()
        self.rebuild_plots(force=True)

    def get_plot_columns(self):
        page_count = len(self._current_page_global_indices())
        if page_count == 0:
            return 0

        canvas_width = max(1, self.canvas.width())
        usable_width = max(1, canvas_width - 20)
        max_cols_by_width = max(1, usable_width // self.MIN_PLOT_WIDTH)
        manual_columns = self.layout_mode.currentData()
        if manual_columns is not None:
            return max(
                1,
                min(page_count, int(manual_columns), max_cols_by_width),
            )
        return max(1, min(page_count, max_cols_by_width))

    def _time_axis_spec(self):
        if self.current_time >= 3600.0:
            return 3600.0, "Time (hrs)"
        if self.current_time >= 60.0:
            return 60.0, "Time (min)"
        return 1.0, "Time (s)"

    def on_layout_mode_changed(self, *args):
        self.rebuild_plots(force=True)

    def rebuild_plots(self, force=False):
        self._clamp_page()
        self._visible_global_indices = self._current_page_global_indices()
        n_visible = len(self._visible_global_indices)
        if n_visible == 0:
            return

        n_cols = self.get_plot_columns()
        n_rows = math.ceil(n_visible / n_cols)

        if not force and self._plot_grid == (n_rows, n_cols):
            return

        self._plot_grid = (n_rows, n_cols)

        self.figure.clear()
        self.axes = []
        self.axes_r = []
        self.dvdd_lines = []
        self.avdd_lines = []
        self.temperature_lines = []

        print(f"Initializing selected mezz plots with {n_cols} column(s) and {n_rows} row(s)...")

        def is_bottom_row(plot_index):
            return plot_index // n_cols == n_rows - 1

        for plot_idx, global_idx in enumerate(self._visible_global_indices):
            mezz_no = self.selected_mezz[global_idx]
            ax = self.figure.add_subplot(n_rows, n_cols, plot_idx + 1)
            ax_r = ax.twinx()
            time_scale, _ = self._time_axis_spec()
            scaled_time = [t / time_scale for t in self.time]

            dvdd_line, = ax.plot(
                scaled_time, list(self.dvdd_data[global_idx]),
                marker='o', linestyle='None', color='blue', markersize=3
            )

            avdd_line, = ax.plot(
                scaled_time, list(self.avdd_data[global_idx]),
                marker='o', linestyle='None', color='orange', markersize=3
            )

            temp_line, = ax_r.plot(
                scaled_time, list(self.temperature_data[global_idx]),
                marker='o', linestyle='None', color='red', markersize=3
            )

            x_right = max(10.0, self.current_time if self.current_time > 0 else 10.0) / time_scale
            ax.set_xlim(0, x_right)

            # Each small plot owns both of its y axes.  Do not suppress labels
            # based on grid position: adjacent mezz plots can have different
            # ranges and must remain readable independently.
            ax.tick_params(labelleft=True, left=True)
            ax_r.tick_params(labelright=True, right=True)
            ax.set_ylabel("Volt (V)", fontsize=8, labelpad=2)
            ax_r.set_ylabel("Temp (C)", fontsize=8, labelpad=2)
            ax.grid(True, alpha=0.25)

            if is_bottom_row(plot_idx):
                ax.tick_params(labelbottom=True, bottom=True)
            else:
                ax.tick_params(labelbottom=False, bottom=False)

            ax.set_title(f"Mezz {mezz_no}", fontsize=9, pad=3)

            ax.tick_params(labelsize=7)
            ax_r.tick_params(labelsize=7)

            self.axes.append(ax)
            self.axes_r.append(ax_r)
            self.dvdd_lines.append(dvdd_line)
            self.avdd_lines.append(avdd_line)
            self.temperature_lines.append(temp_line)

        self.figure.tight_layout(
            pad=1.1,
            w_pad=self.COLUMN_LABEL_PAD,
            h_pad=1.8,
            rect=(0.01, 0.06, 0.99, 0.99),
        )
        _, time_label = self._time_axis_spec()
        self.figure.supxlabel(time_label, fontsize=9, y=0.01)
        self._apply_line_mode(self._line_mode)
        self._refresh_visible_page_from_buffers(force_draw=True)

    def _refresh_visible_page_from_buffers(self, force_draw=False):
        if self._closing or not self.isVisible() or not self._visible_global_indices:
            return

        time_scale, time_label = self._time_axis_spec()
        time_data = [t / time_scale for t in self.time]

        for line_idx, global_idx in enumerate(self._visible_global_indices):
            self.dvdd_lines[line_idx].set_xdata(time_data)
            self.dvdd_lines[line_idx].set_ydata(self.dvdd_data[global_idx])

            self.avdd_lines[line_idx].set_xdata(time_data)
            self.avdd_lines[line_idx].set_ydata(self.avdd_data[global_idx])

            self.temperature_lines[line_idx].set_xdata(time_data)
            self.temperature_lines[line_idx].set_ydata(self.temperature_data[global_idx])

            set_yAxis_move(self.axes[line_idx], list(self.dvdd_data[global_idx]) + list(self.avdd_data[global_idx]))
            set_yAxis_move(self.axes_r[line_idx], self.temperature_data[global_idx])

        for ax in self.axes:
            if self.current_time > self.N_POINTS * self.update_interval:
                ax.set_xlim(
                    (self.current_time - self.N_POINTS * self.update_interval) / time_scale,
                    self.current_time / time_scale
                )
            else:
                right = max(
                    float(self.current_time),
                    float(self.update_interval),
                    1.0e-6,
                ) / time_scale
                ax.set_xlim(0, right)

        self.figure.supxlabel(time_label, fontsize=9, y=0.01)

        if force_draw:
            self.canvas.draw()
        else:
            self.canvas.draw_idle()

    def _apply_line_mode(self, line_mode):
        linestyle = '-' if line_mode else 'None'
        marker = '' if line_mode else 'o'
        for line in self.dvdd_lines + self.avdd_lines + self.temperature_lines:
            line.set_linestyle(linestyle)
            line.set_marker(marker)

    def init_plots(self):
        self.rebuild_plots()

    def init_timer(self):
        if hasattr(self, 'controller') and self.controller is not None:
            self.controller.start()

    def on_sca_data(self, AVDD, DVDD, TEMP):
        if self._closing or not self.isVisible():
            return

        self.AVDD = AVDD
        self.DVDD = DVDD
        self.TEMP = TEMP

        self.current_time += self.update_interval
        self._sample_count += 1
        use_line_mode = self._sample_count > self.MARKER_ONLY_POINTS
        if use_line_mode != self._line_mode:
            self._line_mode = use_line_mode
            self._apply_line_mode(self._line_mode)
        self.time.append(self.current_time)

        for idx, mezz_no in enumerate(self.selected_mezz):
            dvdd = sanitize_value(DVDD.get(mezz_no, np.nan), -10.0, 10.0)
            avdd = sanitize_value(AVDD.get(mezz_no, np.nan), -10.0, 10.0)
            temp = sanitize_value(TEMP.get(mezz_no, np.nan), -80.0, 180.0)

            self.dvdd_data[idx].append(dvdd)
            self.avdd_data[idx].append(avdd)
            self.temperature_data[idx].append(temp)

        self._draw_skip_counter += 1
        if (self._draw_skip_counter % self._redraw_every_n) == 0:
            self._refresh_visible_page_from_buffers()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._closing:
            self.rebuild_plots()

    def closeEvent(self, event):
        print("SelectedMezzWindow closing...")

        self._closing = True

        if hasattr(self, 'controller') and self.controller is not None:
            self.controller.detach_window(self)

        event.accept()
