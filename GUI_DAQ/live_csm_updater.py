from TDC_config_low_level_function import *
from lpgbt_register_map_v1 import LpgbtRegisterMapV1
from updater_utils import *
from updater_utils import _LiveMeasurementDriver
from PyQt5.QtGui import QGuiApplication
from csv_filename_utils import chamber_output_directory, with_chamber_names
from lpgbt_calibration import calibration_for_chip

class _CSMLiveWorker(QtCore.QObject):
    data_ready = QtCore.pyqtSignal(dict)
    message_out = QtCore.pyqtSignal(str)

    def __init__(self, csm_tab, selected_specs, parent=None):
        super().__init__(parent)
        self.csm_tab = csm_tab
        self.eth = csm_tab.eth
        self.selected_specs = list(selected_specs)
        self._measurement_in_flight = False
        self._stop_requested = False
        self._trans_id = 0
        self._scan_index = 0
        self._log_every_n_scans = LIVE_LOG_EVERY_N_SCANS
        self.lpgbt_register = LpgbtRegisterMapV1()
        self.lpgbt_calibration_cache = {}
        self._adc_initialized_csm = set()
        self._lpgbt_vref_configured = set()
        self._lpgbt_vtrx_current_configured = set()
        self._conservative_mode = bool(globals().get('LIVE_CONSERVATIVE_MODE', True))
        self._sca_wait = float(globals().get('LIVE_SCA_WAIT_SECONDS', 0.001))
        self._force_reconfigure_each_scan = bool(
            globals().get('LIVE_FORCE_RECONFIG_EACH_SCAN', self._conservative_mode)
        )

    def _get_transID(self):
        self._trans_id = next_sca_trans_id(self._trans_id)
        return self._trans_id

    def _rotate_right_32(self, value, shift):
        shift %= 32
        return ((value >> shift) | ((value << (32 - shift)) & 0xffffffff)) & 0xffffffff

    def _read_lpgbt_reg_byte(self, which_csm, lpgbt_addr, reg_addr):
        data = lpgbt_read(
            self.eth,
            lpgbt_addr=lpgbt_addr,
            reg_addr=reg_addr,
            nb_to_be_read=1,
            verbose=False,
            which_csm=which_csm,
        )
        if not isinstance(data, list) or len(data) != 1:
            raise RuntimeError(f'bad readback from reg {reg_addr}: {data}')
        return data[0]

    def _read_lpgbt_u32(self, which_csm, lpgbt_addr, reg_addr_list):
        value = 0
        for reg_addr in reg_addr_list:
            value = (value << 8) | self._read_lpgbt_reg_byte(
                which_csm, lpgbt_addr, reg_addr
            )
        return value

    def _majority_vote_u32(self, values):
        values = [value for value in values if value is not None]
        if not values:
            return None
        vote = 0
        for bit in range(32):
            ones = sum((value >> bit) & 1 for value in values)
            if ones > len(values) / 2.0:
                vote |= 1 << bit
        return vote

    def _read_lpgbt_fuse_block(self, which_csm, lpgbt_addr, block_addr):
        control = self._read_lpgbt_reg_byte(
            which_csm, lpgbt_addr, self.lpgbt_register.FUSECONTROL.address
        )
        lpgbt_config_write(self.eth, reg_addr=self.lpgbt_register.FUSECONTROL.address, value_list=[control | 0x02], which_csm=which_csm, lpgbt_addr=lpgbt_addr, verbose=False)
        for _ in range(100):
            status = self._read_lpgbt_reg_byte(
                which_csm, lpgbt_addr, self.lpgbt_register.FUSESTATUS.address
            )
            if status & self.lpgbt_register.FUSESTATUS.FUSEDATAVALID.bit_mask:
                break
            time.sleep(0.001)
        else:
            raise RuntimeError(f'fuse data not valid for block 0x{block_addr:04X}')
        lpgbt_config_write(self.eth, reg_addr=self.lpgbt_register.FUSEBLOWADDH.address, value_list=[(block_addr >> 8) & 0xff], which_csm=which_csm, lpgbt_addr=lpgbt_addr, verbose=False)
        lpgbt_config_write(self.eth, reg_addr=self.lpgbt_register.FUSEBLOWADDL.address, value_list=[block_addr & 0xff], which_csm=which_csm, lpgbt_addr=lpgbt_addr, verbose=False)
        fuse_a = self._read_lpgbt_reg_byte(which_csm, lpgbt_addr, self.lpgbt_register.FUSEVALUESA.address)
        fuse_b = self._read_lpgbt_reg_byte(which_csm, lpgbt_addr, self.lpgbt_register.FUSEVALUESB.address)
        fuse_c = self._read_lpgbt_reg_byte(which_csm, lpgbt_addr, self.lpgbt_register.FUSEVALUESC.address)
        fuse_d = self._read_lpgbt_reg_byte(which_csm, lpgbt_addr, self.lpgbt_register.FUSEVALUESD.address)
        lpgbt_config_write(self.eth, reg_addr=self.lpgbt_register.FUSECONTROL.address, value_list=[control & ~0x02], which_csm=which_csm, lpgbt_addr=lpgbt_addr, verbose=False)
        return (fuse_d << 24) | (fuse_c << 16) | (fuse_b << 8) | fuse_a

    def _read_lpgbt_chipid(self, which_csm, lpgbt_addr):
        replica_defs = [
            ('A', [
                self.lpgbt_register.CHIPID0.address,
                self.lpgbt_register.CHIPID1.address,
                self.lpgbt_register.CHIPID2.address,
                self.lpgbt_register.CHIPID3.address,
            ], 0),
            ('B', [
                self.lpgbt_register.DACCAL0.address,
                self.lpgbt_register.DACCAL1.address,
                self.lpgbt_register.DACCAL2.address,
                self.lpgbt_register.ADCCAL0.address,
            ], 6),
            ('C', [
                self.lpgbt_register.ADCCAL1.address,
                self.lpgbt_register.ADCCAL2.address,
                self.lpgbt_register.ADCCAL3.address,
                self.lpgbt_register.ADCCAL4.address,
            ], 12),
            ('D', [
                self.lpgbt_register.ADCCAL5.address,
                self.lpgbt_register.ADCCAL6.address,
                self.lpgbt_register.ADCCAL7.address,
                self.lpgbt_register.ADCCAL8.address,
            ], 18),
            ('E', [
                self.lpgbt_register.ADCCAL9.address,
                self.lpgbt_register.ADCCAL10.address,
                self.lpgbt_register.ADCCAL11.address,
                self.lpgbt_register.ADCCAL12.address,
            ], 24),
        ]
        ram_candidates = {}
        for name, reg_addr_list, rotate_right in replica_defs:
            try:
                raw_value = self._read_lpgbt_u32(which_csm, lpgbt_addr, reg_addr_list)
                ram_candidates[name] = self._rotate_right_32(raw_value, rotate_right)
            except Exception:
                ram_candidates[name] = None
        fuse_candidates = {}
        for name, reg_addr_list, rotate_right in replica_defs:
            try:
                raw_value = self._read_lpgbt_fuse_block(
                    which_csm, lpgbt_addr, reg_addr_list[0]
                )
                fuse_candidates[name] = self._rotate_right_32(raw_value, rotate_right)
            except Exception:
                fuse_candidates[name] = None
        ram_chipid = self._majority_vote_u32(ram_candidates.values())
        fuse_chipid = self._majority_vote_u32(fuse_candidates.values())
        chipid = fuse_chipid if fuse_chipid not in (None, 0) else ram_chipid
        ram_text = ' '.join(
            f'{name}={value:08X}' if value is not None else f'{name}=----'
            for name, value in ram_candidates.items()
        )
        fuse_text = ' '.join(
            f'{name}={value:08X}' if value is not None else f'{name}=----'
            for name, value in fuse_candidates.items()
        )
        if chipid in (None, 0):
            self.message_out.emit(f'WARNING: CSM{which_csm} lpGBT{lpgbt_addr} CHIPID read failed (RAM {ram_text}; FUSE {fuse_text})')
            return None
        self.message_out.emit(f'CSM{which_csm} lpGBT{lpgbt_addr} CHIPID {chipid:08X} (RAM {ram_text}; FUSE {fuse_text})')
        return chipid

    def _get_lpgbt_calibration(self, which_csm, lpgbt_addr):
        """The chip's temperature calibration, looked up once per window (see lpgbt_calibration)."""
        key = (which_csm, lpgbt_addr)
        if key not in self.lpgbt_calibration_cache:
            calibration = calibration_for_chip(self._read_lpgbt_chipid(which_csm, lpgbt_addr))
            self.message_out.emit(f'CSM{which_csm} lpGBT{lpgbt_addr} {calibration.describe()}')
            self.lpgbt_calibration_cache[key] = calibration
        return self.lpgbt_calibration_cache[key]

    def _read_lpgbt_adc(self, write_lpgbt, which_csm, lpgbt_addr, monitor_index, adcmon):
        """One conversion of an lpGBT ADC input against VREF/2 at gain x2; return the 10-bit code."""
        write_lpgbt(self.lpgbt_register.ADCSELECT.address, [monitor_index * 16 + 15])
        if monitor_index == 14:
            write_lpgbt(self.lpgbt_register.ADCMON.address, [32])  # reset the temperature sensor
        write_lpgbt(self.lpgbt_register.ADCMON.address, [adcmon])
        write_lpgbt(self.lpgbt_register.ADCCONFIG.address, [0 + 4 + 0])
        write_lpgbt(self.lpgbt_register.ADCCONFIG.address, [128 + 4 + 0])
        adcvalue = lpgbt_wait_adc_result(
            self.eth,
            lpgbt_addr=lpgbt_addr,
            which_csm=which_csm,
        )
        write_lpgbt(self.lpgbt_register.ADCCONFIG.address, [0 + 4 + 0])
        return adcvalue

    def _estimate_lpgbt_temperature(self, write_lpgbt, which_csm, lpgbt_addr, calibration):
        """First temperature estimate, with VREF at its 0 degC code, so that VREF can be tuned."""
        try:
            write_lpgbt(self.lpgbt_register.VREFCNTR.address, [128])
            write_lpgbt(self.lpgbt_register.VREFTUNE.address, [calibration.vref_tune(0.0)])
            code = self._read_lpgbt_adc(write_lpgbt, which_csm, lpgbt_addr, 14, 0)
        except Exception as e:
            self.message_out.emit(f'CSM{which_csm} lpGBT{lpgbt_addr} temperature estimate failed: {e}')
            return
        finally:
            # VREFTUNE was changed: make the next step write the tuned value again.
            self._lpgbt_vref_configured = {
                key for key in self._lpgbt_vref_configured if key[:2] != (which_csm, lpgbt_addr)
            }
        estimate = calibration.uncalibrated_vref_temperature(code)
        if calibration.set_temperature(estimate):
            self.message_out.emit(f'CSM{which_csm} lpGBT{lpgbt_addr} first temperature estimate {estimate:.1f} C; '
                                  f'VREFTUNE {calibration.vref_tune()}')
        else:
            self.message_out.emit(f'CSM{which_csm} lpGBT{lpgbt_addr} implausible temperature estimate '
                                  f'{estimate:.1f} C (ADC {code}); will retry')

    def request_stop(self):
        self._stop_requested = True

    @QtCore.pyqtSlot()
    def stop(self):
        self._stop_requested = True

    def _should_stop(self):
        return self._stop_requested or self.thread().isInterruptionRequested()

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

    def _measure_csm_group(self, which_csm):
        if self._should_stop():
            return None
        result = {}
        self._ensure_sca_adc_ready(which_csm)

        labels = self.csm_tab.cell_list[which_csm].SCA_temp_label
        mappings = self.csm_tab.cell_list[which_csm].SCA_mapping
        inputs = self.csm_tab.cell_list[which_csm].SCA_ADC_input

        for j, label in enumerate(labels):
            if self._should_stop():
                return None
            try:
                adc = SCA_adc_read(
                    self.eth,
                    sca_enable=mappings[j],
                    which_csm=which_csm,
                    sca_address=0x00,
                    next_trans_id=self._get_transID,
                    mux_data=inputs[j],
                    settle_s=self._sca_wait,
                )
            except Exception as e:
                self.message_out.emit(f'CSM{which_csm} {label} read back error')
                self.message_out.emit(str(e))
                result[label] = np.nan
                continue

            if j < 2:
                display_value = adc / 4096.0 * 5.7
            else:
                voltage_mv = adc / 4096.0 * 1000.0
                display_value = (716.0 - voltage_mv) / 1.829
            result[label] = display_value
            unit = self.csm_tab.cell_list[which_csm].SCA_temp_unit[j]
            if self._log_every_n_scans <= 1 or self._scan_index <= 1 or (self._scan_index % self._log_every_n_scans) == 0:
                self.message_out.emit(f'CSM{which_csm} {label} {display_value:.3f} {unit}')

        return {
            'VDD2V5': result.get('VDD2V5', np.nan),
            'VDD1V2': result.get('VDD1V2', np.nan),
            'SCA0_Temp': result.get('SCA0_Temp', np.nan),
            'SCA1_Temp': result.get('SCA1_Temp', np.nan),
            'SCA2_Temp': result.get('SCA2_Temp', np.nan),
            'SCA3_Temp': result.get('SCA3_Temp', np.nan),
        }

    def _measure_lpgbt_group(self, which_csm, kind):
        if self._should_stop():
            return None
        result = {}
        lpgbt_index = 0 if kind == 'lpgbt_master' else 1
        lpgbt_cell = self.csm_tab.cell_list[which_csm].lpGBT_list[lpgbt_index]
        lpgbt_addr = lpgbt_cell.address
        lpgbt_calibration = self._get_lpgbt_calibration(which_csm, lpgbt_addr)

        def write_lpgbt(reg_addr, value_list):
            reply = lpgbt_config_write(self.eth, reg_addr=reg_addr, value_list=value_list, which_csm=which_csm, lpgbt_addr=lpgbt_addr, verbose=False)
            if not isinstance(reply, list) or len(reply) != len(value_list):
                raise RuntimeError(
                    f'lpGBT{lpgbt_addr} register {reg_addr} write failed: {reply}'
                )
            return reply

        if lpgbt_calibration is not None and lpgbt_calibration.temperature_c is None:
            self._estimate_lpgbt_temperature(write_lpgbt, which_csm, lpgbt_addr, lpgbt_calibration)
        # VREF tuned to 1 V for the chip's latest temperature.
        vref_tune = 128 if lpgbt_calibration is None else lpgbt_calibration.vref_tune()

        vref_key = (which_csm, lpgbt_addr, vref_tune)
        if self._force_reconfigure_each_scan or vref_key not in self._lpgbt_vref_configured:
            write_lpgbt(self.lpgbt_register.VREFCNTR.address, [128])
            write_lpgbt(self.lpgbt_register.VREFTUNE.address, [vref_tune])
            if not self._force_reconfigure_each_scan:
                self._lpgbt_vref_configured.add(vref_key)

        curdac_value = 200
        curdac_uA_per_code = 3.6
        vtrx_baseline_voltage = 0.0352

        for j, monitor_index in enumerate(lpgbt_cell.lpGBT_monitor_index):
            if self._should_stop():
                return None
            label = lpgbt_cell.lpGBT_monitor_label[j]
            unit = lpgbt_cell.lpGBT_monitor_unit[j]

            if monitor_index == 1:
                try:
                    current_key = (which_csm, lpgbt_addr, curdac_value)
                    if self._force_reconfigure_each_scan or current_key not in self._lpgbt_vtrx_current_configured:
                        write_lpgbt(self.lpgbt_register.DACCONFIGH.address, [0b01000000])
                        write_lpgbt(self.lpgbt_register.CURDACVALUE.address, [curdac_value])
                        write_lpgbt(self.lpgbt_register.CURDACCHN.address, [0b00000010])
                        if not self._force_reconfigure_each_scan:
                            self._lpgbt_vtrx_current_configured.add(current_key)
                except Exception as e:
                    self.message_out.emit(str(e))

            try:
                adcvalue = self._read_lpgbt_adc(
                    write_lpgbt, which_csm, lpgbt_addr, monitor_index, lpgbt_cell.lpGBT_monitor_ADCmon[j])
            except Exception as e:
                self.message_out.emit(str(e))
                result[label] = np.nan
                continue

            if monitor_index == 1:
                voltage = adcvalue / 1024.0
                delta_voltage = voltage - vtrx_baseline_voltage
                current_a = curdac_value * curdac_uA_per_code * 1.0e-6
                r_kohm = delta_voltage / current_a / 1000.0
                display_value = float('nan') if r_kohm <= 0 else 1.0 / (math.log(r_kohm / 1.0) / 3500.0 + 1.0 / 298.15) - 273.15
            elif monitor_index == 14:
                if lpgbt_calibration is not None:
                    # VREF is tuned, so use the calibrated ADC voltage; the result tunes VREF
                    # for the next scan.
                    display_value = lpgbt_calibration.temperature(adcvalue)
                    lpgbt_calibration.set_temperature(display_value)
                else:
                    voltage = adcvalue / 1024.0
                    display_value = (voltage - 0.448) / 0.00242
            elif monitor_index >= 10 and monitor_index <= 13:
                display_value = adcvalue / 1024.0 / 0.428
            else:
                display_value = adcvalue / 1024.0

            result[label] = display_value
            if self._log_every_n_scans <= 1 or self._scan_index <= 1 or (self._scan_index % self._log_every_n_scans) == 0:
                self.message_out.emit(f'CSM{which_csm} {label} {display_value:.3f} {unit}')

        return result

    @QtCore.pyqtSlot()
    def request_measurement(self):
        if self._should_stop():
            return
        if self._measurement_in_flight:
            return
        self._measurement_in_flight = True
        self._scan_index += 1
        if self._scan_index == 1 and self._conservative_mode:
            self.message_out.emit('CSM live conservative mode enabled (explicit SCA wait and per-scan reconfiguration)')
        aborted = False
        try:
            with ethernet_exclusive_session(self.eth):
                payload = {}
                for which_csm, kind in self.selected_specs:
                    if self._should_stop():
                        aborted = True
                        break
                    if kind == 'csm':
                        measured = self._measure_csm_group(which_csm)
                    else:
                        measured = self._measure_lpgbt_group(which_csm, kind)
                    if measured is None:
                        aborted = True
                        break
                    payload[(which_csm, kind)] = measured
                if not aborted:
                    self.data_ready.emit(payload)
        except Exception as e:
            self.message_out.emit(f'CSM live measurement failed: {e}')
        finally:
            self._measurement_in_flight = False


class CSMLivePlotPane(QtWidgets.QWidget):
    MARKER_ONLY_POINTS = 30

    def __init__(self, csm_index, component_kind, pane_kind, controller, plot_title=None, parent=None):
        super().__init__(parent)
        self.csm_index = csm_index
        self.component_kind = component_kind
        self.pane_kind = pane_kind
        self.controller = controller
        self.plot_title = plot_title
        self.update_interval = max(1, int(controller.update_interval_ms)) / 1000.0
        self.N_POINTS = LIVE_HISTORY_POINTS
        self.current_time = 0.0
        self._closing = False
        self._sample_count = 0
        self._line_mode = False

        self.figure = Figure(figsize=(9, 4))
        self.canvas = FigureCanvas(self.figure)
        self.canvas.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self.series_defs = self._build_series_defs()
        self.time = deque([0.0] * self.N_POINTS, maxlen=self.N_POINTS)
        self.series_data = {
            series['label']: deque([np.nan] * self.N_POINTS, maxlen=self.N_POINTS)
            for series in self.series_defs
        }

        self.ax_left = None
        self.lines = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.canvas, 1)

        self.rebuild_plot()

    def _build_series_defs(self):
        if self.component_kind == 'csm':
            if self.pane_kind == 'voltage':
                return [
                    {'label': 'VDD2V5', 'unit': 'V', 'color': 'tab:blue'},
                    {'label': 'VDD1V2', 'unit': 'V', 'color': 'tab:orange'},
                ]
            return [
                {'label': 'SCA0_Temp', 'unit': 'C', 'color': 'tab:red'},
                {'label': 'SCA1_Temp', 'unit': 'C', 'color': 'tab:purple'},
                {'label': 'SCA2_Temp', 'unit': 'C', 'color': 'tab:brown'},
                {'label': 'SCA3_Temp', 'unit': 'C', 'color': 'tab:pink'},
            ]

        if self.pane_kind == 'voltage':
            return [
                {'label': 'VSSA', 'unit': 'V', 'color': 'tab:blue'},
                {'label': 'VDDTX', 'unit': 'V', 'color': 'tab:orange'},
                {'label': 'VDDRX', 'unit': 'V', 'color': 'tab:green'},
                {'label': 'VDD', 'unit': 'V', 'color': 'tab:cyan'},
                {'label': 'VDDA', 'unit': 'V', 'color': 'tab:olive'},
                {'label': 'VREF', 'unit': 'V', 'color': 'tab:purple'},
            ]

        temp_series = [
            {'label': 'Temp', 'unit': 'C', 'color': 'tab:red'},
        ]
        if self.component_kind == 'lpgbt_slave':
            temp_series.append({'label': 'VTRX_Temp', 'unit': 'C', 'color': 'tab:pink'})
        return temp_series

    def rebuild_plot(self):
        self.figure.clear()
        self.ax_left = self.figure.add_subplot(111)
        self.lines = {}

        for series in self.series_defs:
            line, = self.ax_left.plot(
                list(self.time),
                list(self.series_data[series['label']]),
                marker='o',
                linestyle='None',
                color=series['color'],
                markersize=3,
                label=series['label'],
            )
            self.lines[series['label']] = line

        self.ax_left.set_ylabel(self._pane_ylabel(), fontsize=9)
        _, time_label = self._time_axis_spec()
        self.ax_left.set_xlabel(time_label, fontsize=9)
        self.ax_left.tick_params(labelsize=8)
        self.ax_left.grid(True, alpha=0.3)
        self._update_legend()
        self.figure.tight_layout(pad=1.2)
        self._apply_line_mode(self._line_mode)
        self.canvas.draw_idle()

    def _pane_ylabel(self):
        return 'Volt (V)' if self.pane_kind == 'voltage' else 'Temp (C)'

    def _time_axis_spec(self):
        if self.current_time >= 3600.0:
            return 3600.0, 'Time (hrs)'
        if self.current_time >= 60.0:
            return 60.0, 'Time (min)'
        return 1.0, 'Time (s)'

    def _apply_line_mode(self, line_mode):
        linestyle = '-' if line_mode else 'None'
        marker = '' if line_mode else 'o'
        for line in self.lines.values():
            line.set_linestyle(linestyle)
            line.set_marker(marker)

    def _update_legend(self):
        handles, labels = self.ax_left.get_legend_handles_labels()
        if handles:
            self.ax_left.legend(handles, labels, loc='upper right', fontsize=7, frameon=True)

    def set_shared_y_label(self, is_label_owner):
        if is_label_owner:
            self.ax_left.set_ylabel(self._pane_ylabel(), fontsize=9)
            self.ax_left.tick_params(labelleft=True, left=True)
        else:
            self.ax_left.set_ylabel('')
            self.ax_left.tick_params(labelleft=False, left=False)

    def update_from_payload(self, payload, redraw=True):
        if self._closing:
            return

        values = payload.get((self.csm_index, self.component_kind))
        if values is None:
            return

        self.current_time += self.update_interval
        self._sample_count += 1
        use_line_mode = self._sample_count > self.MARKER_ONLY_POINTS
        if use_line_mode != self._line_mode:
            self._line_mode = use_line_mode
            self._apply_line_mode(self._line_mode)
        self.time.append(self.current_time)

        for series in self.series_defs:
            label = series['label']
            unit = series['unit']
            low, high = (-80.0, 180.0) if unit == 'C' else (-10.0, 10.0)
            value = sanitize_value(values.get(label, np.nan), low, high)
            self.series_data[label].append(value)

        if redraw:
            self.refresh_view()

    def refresh_view(self):
        if self._closing:
            return

        time_scale, time_label = self._time_axis_spec()
        self.ax_left.set_xlabel(time_label, fontsize=9)
        time_data = [t / time_scale for t in self.time]
        for series in self.series_defs:
            label = series['label']
            self.lines[label].set_xdata(time_data)
            self.lines[label].set_ydata(self.series_data[label])

        inlier_values = []
        for series in self.series_defs:
            inlier_values.extend(list(self.series_data[series['label']]))
        set_yAxis_move(self.ax_left, inlier_values)

        if self.current_time > self.N_POINTS * self.update_interval:
            self.ax_left.set_xlim(
                (self.current_time - self.N_POINTS * self.update_interval) / time_scale,
                self.current_time / time_scale
            )
        else:
            right = max(float(self.current_time), float(self.update_interval), 1.0e-6) / time_scale
            self.ax_left.set_xlim(0, right)
        self.canvas.draw_idle()

    def closeEvent(self, event):
        self._closing = True
        event.accept()


class CSMLiveGroupWindow(QtWidgets.QDialog):
    SECTIONS_PER_PAGE = 2

    def __init__(self, selected_specs, selected_labels, controller, csv_filename='', parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.Window
            | Qt.WindowTitleHint
            | Qt.WindowSystemMenuHint
        )
        self.selected_specs = list(selected_specs)
        self.selected_labels = list(selected_labels)
        self.controller = controller
        self._closing = False
        self._scan_index = 0
        self._sections = []
        self._csv_filename = csv_filename.strip() if csv_filename else ''
        self._csv_flush_rows = LIVE_CSV_FLUSH_ROWS
        self._pending_csv_rows = []
        self._draw_skip_counter = 0
        self._redraw_every_n = LIVE_REDRAW_DECIMATION
        self._page = 0

        self.setWindowTitle(self._window_title())
        self._build_ui()
        self._init_csv()
        self._reflow_sections()

    def _window_title(self):
        if not self.selected_labels:
            return 'CSM live monitor'
        return 'CSM live monitor - ' + ', '.join(self.selected_labels)

    def _build_csv_path(self):
        base_name = self._csv_filename
        if not base_name:
            joined = '_'.join(sanitize_csv_name(label) for label in self.selected_labels) or 'csm_live'
            base_name = f'{joined}_monitor.csv'

        path = Path(with_chamber_names(base_name)).expanduser()
        if path.suffix == '':
            path = path.with_suffix('.csv')
        if not path.is_absolute():
            output_dir = chamber_output_directory(Path(__file__).resolve().parent / 'csm_output')
            if path.parts and path.parts[0] == 'csm_output':
                path = Path(__file__).resolve().parent / path
            else:
                path = output_dir / path
        return path

    def _build_ui(self):
        self._main_layout = QVBoxLayout(self)
        self._main_layout.setContentsMargins(8, 8, 8, 8)

        self._grid_container = QtWidgets.QWidget(self)
        self._grid_container.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self._grid_layout = QtWidgets.QGridLayout(self._grid_container)
        self._grid_layout.setContentsMargins(0, 0, 0, 0)
        self._grid_layout.setHorizontalSpacing(24)
        self._grid_layout.setVerticalSpacing(16)
        self._main_layout.addWidget(self._grid_container)

        self._common_time_label = QLabel('Time (s)')
        self._common_time_label.setAlignment(QtCore.Qt.AlignCenter)
        self._main_layout.addWidget(self._common_time_label)

        nav_row = QHBoxLayout()
        self._main_layout.addLayout(nav_row)
        self.lab_status = QtWidgets.QLabel('')
        nav_row.addWidget(self.lab_status, 1)
        self.lab_page = QtWidgets.QLabel('Page 1/1')
        self.lab_page.setMinimumWidth(110)
        self.lab_page.setAlignment(QtCore.Qt.AlignCenter)

        style = self.style()
        self.btn_prev = QtWidgets.QPushButton()
        self.btn_prev.setIcon(style.standardIcon(QtWidgets.QStyle.SP_ArrowLeft))
        self.btn_next = QtWidgets.QPushButton()
        self.btn_next.setIcon(style.standardIcon(QtWidgets.QStyle.SP_ArrowRight))
        self.btn_prev.clicked.connect(self.prev_page)
        self.btn_next.clicked.connect(self.next_page)

        nav_row.addWidget(self.lab_page)
        nav_row.addWidget(self.btn_prev)
        nav_row.addWidget(self.btn_next)

        for spec, label in zip(self.selected_specs, self.selected_labels):
            csm_index, component_kind = spec
            section_widget = QtWidgets.QWidget(self._grid_container)
            section_layout = QVBoxLayout(section_widget)
            section_layout.setContentsMargins(6, 6, 6, 6)
            section_layout.setSpacing(6)

            section_title = QLabel(label)
            section_title.setStyleSheet('font-weight: bold;')
            section_layout.addWidget(section_title)

            voltage_pane = CSMLivePlotPane(csm_index, component_kind, 'voltage', self.controller, parent=section_widget)
            temperature_pane = CSMLivePlotPane(csm_index, component_kind, 'temp', self.controller, parent=section_widget)
            section_layout.addWidget(voltage_pane, 1)
            section_layout.addWidget(temperature_pane, 1)

            self._sections.append({
                'spec': spec,
                'label': label,
                'widget': section_widget,
                'panes': [voltage_pane, temperature_pane],
            })

        self.controller.data_ready.connect(self.update_from_payload)
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(1400, 850)
        else:
            available = screen.availableGeometry()
            self.resize(
                max(800, min(1400, int(available.width() * 0.90))),
                max(560, min(900, int(available.height() * 0.85))),
            )
        self.setMinimumSize(800, 560)
        self._clamp_page()

    def _clear_grid(self):
        while self._grid_layout.count():
            item = self._grid_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()

    def _max_pages(self):
        total = len(self._sections)
        return max(1, (total + self.SECTIONS_PER_PAGE - 1) // self.SECTIONS_PER_PAGE)

    def _current_page_sections(self):
        start = self._page * self.SECTIONS_PER_PAGE
        end = start + self.SECTIONS_PER_PAGE
        return self._sections[start:end]

    def _time_axis_label_for_seconds(self, seconds):
        if seconds >= 3600.0:
            return 'Time (hrs)'
        if seconds >= 60.0:
            return 'Time (min)'
        return 'Time (s)'

    def _clamp_page(self):
        max_pages = self._max_pages()
        self._page = max(0, min(self._page, max_pages - 1))
        self.lab_page.setText(f'Page {self._page + 1}/{max_pages}')
        self.btn_prev.setEnabled(self._page > 0)
        self.btn_next.setEnabled(self._page < max_pages - 1)

    def prev_page(self):
        self._page -= 1
        self._clamp_page()
        self._reflow_sections()

    def next_page(self):
        self._page += 1
        self._clamp_page()
        self._reflow_sections()

    def _reflow_sections(self):
        if not hasattr(self, '_grid_layout'):
            return
        self._clamp_page()
        for section in self._sections:
            section['widget'].hide()
        self._clear_grid()

        for idx in range(max(6, self.SECTIONS_PER_PAGE + 2)):
            self._grid_layout.setColumnStretch(idx, 0)
            self._grid_layout.setRowStretch(idx, 0)

        for col, section in enumerate(self._current_page_sections()):
            self._grid_layout.addWidget(section['widget'], 0, col)
            section['widget'].show()
            for pane in section['panes']:
                # Every CSM/component pane owns a visible y axis; adjacent
                # sections can use different live ranges.
                pane.set_shared_y_label(True)
                pane.refresh_view()
            self._grid_layout.setColumnStretch(col, 1)
        self._grid_layout.setRowStretch(0, 1)
        self._refresh_common_time_label()

    def _refresh_visible_page(self):
        if self._closing or not self.isVisible():
            return
        for section in self._current_page_sections():
            for pane in section['panes']:
                pane.refresh_view()
        self._refresh_common_time_label()

    def _refresh_common_time_label(self):
        max_seconds = 0.0
        for section in self._current_page_sections():
            for pane in section['panes']:
                max_seconds = max(max_seconds, float(pane.current_time))
        self._common_time_label.setText(self._time_axis_label_for_seconds(max_seconds))

    def _init_csv(self):
        self.csv_path = self._build_csv_path()
        self.csv_path.parent.mkdir(parents=True, exist_ok=True)

        self._csv_columns = ['scan', 'time_s']
        for section in self._sections:
            section_prefix = sanitize_csv_name(section['label'])
            for pane in section['panes']:
                for series in pane.series_defs:
                    self._csv_columns.append(
                        f'{section_prefix}_{pane.pane_kind}_{series["label"]}_display_{series["unit"]}'
                    )

        if not self.csv_path.exists() or self.csv_path.stat().st_size == 0:
            with open(self.csv_path, 'w', newline='') as fh:
                csv.writer(fh).writerow(self._csv_columns)

    def _append_csv_row(self, payload):
        self._scan_index += 1
        time_s = 0.0
        for section in self._sections:
            if section['panes']:
                time_s = section['panes'][0].current_time
                break

        row = [self._scan_index, f'{time_s:.6f}']
        for section in self._sections:
            values = payload.get(section['spec'], {})
            for pane in section['panes']:
                for series in pane.series_defs:
                    value = values.get(series['label'], np.nan)
                    row.append(format_csv_text(value, series['unit']))

        self._pending_csv_rows.append(row)
        if len(self._pending_csv_rows) >= self._csv_flush_rows:
            self._flush_csv_rows()

    def _flush_csv_rows(self):
        if not self._pending_csv_rows:
            return
        with open(self.csv_path, 'a', newline='') as fh:
            writer = csv.writer(fh)
            writer.writerows(self._pending_csv_rows)
        self._pending_csv_rows.clear()

    def update_from_payload(self, payload):
        if self._closing or not self.isVisible():
            return

        self._draw_skip_counter += 1
        should_draw = (self._draw_skip_counter % self._redraw_every_n) == 0

        for section in self._sections:
            for pane in section['panes']:
                pane.update_from_payload(payload, redraw=should_draw)
        try:
            self._append_csv_row(payload)
        except Exception as e:
            print(f'CSV append failed for CSM live monitor: {e}')

        self._refresh_common_time_label()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow_sections()

    def closeEvent(self, event):
        self._closing = True
        try:
            self._flush_csv_rows()
        except Exception:
            pass
        if hasattr(self, 'controller') and self.controller is not None:
            self.controller.detach_window(self)
        event.accept()


class _CSMLiveController(QtCore.QObject):
    def __init__(self, csm_tab, selected_specs, update_interval_s, parent=None):
        super().__init__(parent)
        self.csm_tab = csm_tab
        self.selected_specs = list(selected_specs)
        self.update_interval_ms = max(1000, int(update_interval_s * 1000))
        self.thread = QThread(self)
        self.worker = _CSMLiveWorker(csm_tab, self.selected_specs)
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
        if self.parent() is not None and hasattr(self.parent(), 'on_live_window_closed'):
            self.parent().on_live_window_closed(window)
