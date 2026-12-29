import csv

import numpy as np
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel,
                             QLineEdit, QGroupBox, QPushButton, QFormLayout,
                             QMessageBox, QFileDialog, QSpinBox, QRadioButton,
                             QButtonGroup, QWidget, QComboBox, QStackedWidget,
                             QTableWidget, QTableWidgetItem, QHeaderView)
from PyQt6.QtCore import QSignalBlocker, Qt
from app.ui.function_plot import FunctionPlot
from app.ui.theme import (apply_dialog_style,
                          on_theme_changed, off_theme_changed)
from core.time_history_functions import (
    generate_function_samples, make_synthetic_function_dict, sample_curve_uniform,
)
from core.time_history_window import first_sample_at_or_after, sample_interval, trim_window

class TimeHistoryFunctionDialog(QDialog):
    """
    Editor for a single Time History accelerogram function.
    Mirrors the layout/pattern of ResponseSpectrumDialog.

    Saves data as:
        {
            "type":       "FromFile",
            "name":       "THFUNC1",
            "file_path":  "/path/to/accel.csv",
            "dt":         0.005,
            "header_skip": 0,
            "accel_col":  0,          # 0-based column index
            "trim_start_s": None,     # optional bounds in the original record
            "trim_end_s":   None,
            "values":     [...]       # only the selected acceleration samples
        }
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Time History Function Definition")
        self.resize(1200, 720)
        self.setMinimumSize(900, 540)

        self._full_values = np.array([], dtype=float)
        self._source_path = ""
        self._first_sample = 0
        self._cached_end = False

        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(12)
        body = QHBoxLayout()
        body.setSpacing(18)
        main_layout.addLayout(body, stretch=1)

        settings = QWidget()
        settings.setMinimumWidth(350)
        settings.setMaximumWidth(420)
        left = QVBoxLayout(settings)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(12)
        body.addWidget(settings)

        form_name = QFormLayout()
        self.input_name = QLineEdit("THFUNC1")
        form_name.addRow("Function Name:", self.input_name)
        self.combo_source = QComboBox()
        self.combo_source.addItem("From File", "FromFile")
        self.combo_source.addItem("Ramp / Step / Release", "RampHold")
        self.combo_source.addItem("Pulse (Rect / Tri / Half-Sine)", "Pulse")
        self.combo_source.addItem("Harmonic (Sine / Cosine)", "Sine")
        self.combo_source.addItem("User Points (t, value)", "UserPoints")
        form_name.addRow("Function Type:", self.combo_source)
        left.addLayout(form_name)

        self.source_stack = QStackedWidget()
        left.addWidget(self.source_stack, stretch=1)

        page_file = QWidget()
        file_lay = QVBoxLayout(page_file)
        file_lay.setContentsMargins(0, 0, 0, 0)
        file_lay.setSpacing(10)

        grp_file = QGroupBox("Function File")
        f_file = QFormLayout(grp_file)

        h_browse = QHBoxLayout()
        self.input_path = QLineEdit()
        self.input_path.setReadOnly(True)
        self.input_path.setPlaceholderText("No file specified or file not found.")
        self.btn_browse = QPushButton("Browse...")
        self.btn_browse.setObjectName("secondary")
        self.btn_browse.setFixedWidth(80)
        self.btn_browse.clicked.connect(self._browse_file)
        h_browse.addWidget(self.input_path)
        h_browse.addWidget(self.btn_browse)
        f_file.addRow("File Name:", h_browse)

        self.lbl_loaded = QLabel("No file specified or file not found.")
        self.lbl_loaded.setWordWrap(True)
        self.lbl_loaded.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._style_loaded(False)
        f_file.addRow("File Loaded From:", self.lbl_loaded)

        self.spin_header = QSpinBox()
        self.spin_header.setRange(0, 100)
        self.spin_header.setValue(0)
        self.spin_header.valueChanged.connect(self._reload_and_plot)
        f_file.addRow("Header Lines to Skip:", self.spin_header)

        self.spin_col = QSpinBox()
        self.spin_col.setRange(0, 20)
        self.spin_col.setValue(0)
        self.spin_col.setToolTip("0-based column index for acceleration values")
        self.spin_col.valueChanged.connect(self._reload_and_plot)
        f_file.addRow("Acceleration Column (0-based):", self.spin_col)

        file_lay.addWidget(grp_file)

        grp_vals = QGroupBox("Values are:")
        f_vals = QVBoxLayout(grp_vals)

        self.radio_equal = QRadioButton("Values at Equal Intervals of")
        self.radio_time  = QRadioButton("Time and Function Values (col 0 = time)")
        self.radio_equal.setChecked(True)
        bg = QButtonGroup(self)
        bg.addButton(self.radio_equal)
        bg.addButton(self.radio_time)

        h_dt = QHBoxLayout()
        h_dt.addWidget(self.radio_equal)
        self.input_dt = QLineEdit("0.005")
        self.input_dt.setFixedWidth(90)
        self.input_dt.textChanged.connect(self._update_graph)
        h_dt.addWidget(self.input_dt)
        h_dt.addWidget(QLabel("s"))
        h_dt.addStretch()
        f_vals.addLayout(h_dt)
        f_vals.addWidget(self.radio_time)

        file_lay.addWidget(grp_vals)

        grp_trim = QGroupBox("Time Window (Optional Trim)")
        f_trim = QFormLayout(grp_trim)
        self.input_trim_start = QLineEdit()
        self.input_trim_start.setPlaceholderText("0 (start)")
        self.input_trim_end = QLineEdit()
        self.input_trim_end.setPlaceholderText("Full duration")
        f_trim.addRow("Start Time (s):", self.input_trim_start)
        f_trim.addRow("End Time (s):", self.input_trim_end)
        self.btn_reset_trim = QPushButton("Reset Full Record")
        self.btn_reset_trim.setObjectName("secondary")
        self.btn_reset_trim.setAutoDefault(False)
        f_trim.addRow("", self.btn_reset_trim)
        f_trim.setAlignment(self.btn_reset_trim, Qt.AlignmentFlag.AlignLeft)
        file_lay.addWidget(grp_trim)
        file_lay.addStretch()
        self.input_trim_start.textChanged.connect(self._update_graph)
        self.input_trim_end.textChanged.connect(self._update_graph)
        self.btn_reset_trim.clicked.connect(self._reset_trim)
        self.radio_time.toggled.connect(self._reload_and_plot)
        self.source_stack.addWidget(page_file)

        # Page 1: Ramp / Step / Release
        page_ramp = QWidget()
        ramp_lay = QVBoxLayout(page_ramp)
        ramp_lay.setContentsMargins(0, 0, 0, 0)
        grp_ramp = QGroupBox("Ramp / Hold / Release Parameters")
        f_ramp = QFormLayout(grp_ramp)
        self.rh_t_start = QLineEdit("0.0")
        self.rh_t_rise = QLineEdit("0.5")
        self.rh_t_hold = QLineEdit("1.0")
        self.rh_t_fall = QLineEdit("0.0")
        self.rh_t_tail = QLineEdit("2.0")
        self.rh_amp = QLineEdit("1.0")
        self.rh_dt = QLineEdit("0.005")
        f_ramp.addRow("Start Time (s):", self.rh_t_start)
        f_ramp.addRow("Rise Time (s, 0 = step):", self.rh_t_rise)
        f_ramp.addRow("Hold Duration (s):", self.rh_t_hold)
        f_ramp.addRow("Release / Fall Time (s, 0 = instant):", self.rh_t_fall)
        f_ramp.addRow("Free-Vibration Tail (s):", self.rh_t_tail)
        f_ramp.addRow("Amplitude:", self.rh_amp)
        f_ramp.addRow("Nominal Time Step (s):", self.rh_dt)
        self.btn_rh_to_pts = QPushButton("Convert to Editable Points...")
        self.btn_rh_to_pts.setObjectName("secondary")
        self.btn_rh_to_pts.clicked.connect(self._convert_current_to_user_points)
        f_ramp.addRow("", self.btn_rh_to_pts)
        for w in (self.rh_t_start, self.rh_t_rise, self.rh_t_hold, self.rh_t_fall,
                  self.rh_t_tail, self.rh_amp, self.rh_dt):
            w.textChanged.connect(self._update_graph)
        ramp_lay.addWidget(grp_ramp)
        ramp_lay.addStretch()
        self.source_stack.addWidget(page_ramp)

        # Page 2: Pulse
        page_pulse = QWidget()
        pulse_lay = QVBoxLayout(page_pulse)
        pulse_lay.setContentsMargins(0, 0, 0, 0)
        grp_pulse = QGroupBox("Pulse Parameters")
        f_pulse = QFormLayout(grp_pulse)
        self.pulse_shape = QComboBox()
        self.pulse_shape.addItems(["Rectangular", "Triangular", "Half-Sine"])
        self.pulse_t_start = QLineEdit("0.0")
        self.pulse_dur = QLineEdit("0.5")
        self.pulse_amp = QLineEdit("1.0")
        self.pulse_tail = QLineEdit("2.0")
        self.pulse_dt = QLineEdit("0.005")
        f_pulse.addRow("Shape:", self.pulse_shape)
        f_pulse.addRow("Start Time (s):", self.pulse_t_start)
        f_pulse.addRow("Pulse Duration td (s):", self.pulse_dur)
        f_pulse.addRow("Amplitude:", self.pulse_amp)
        f_pulse.addRow("Free-Vibration Tail (s):", self.pulse_tail)
        f_pulse.addRow("Nominal Time Step (s):", self.pulse_dt)
        self.btn_pulse_to_pts = QPushButton("Convert to Editable Points...")
        self.btn_pulse_to_pts.setObjectName("secondary")
        self.btn_pulse_to_pts.clicked.connect(self._convert_current_to_user_points)
        f_pulse.addRow("", self.btn_pulse_to_pts)
        self.pulse_shape.currentTextChanged.connect(self._update_graph)
        for w in (self.pulse_t_start, self.pulse_dur, self.pulse_amp, self.pulse_tail, self.pulse_dt):
            w.textChanged.connect(self._update_graph)
        pulse_lay.addWidget(grp_pulse)
        pulse_lay.addStretch()
        self.source_stack.addWidget(page_pulse)

        # Page 3: Harmonic (Sine / Cosine)
        page_sine = QWidget()
        sine_lay = QVBoxLayout(page_sine)
        sine_lay.setContentsMargins(0, 0, 0, 0)
        grp_sine = QGroupBox("Harmonic Parameters")
        f_sine = QFormLayout(grp_sine)
        self.sine_wave = QComboBox()
        self.sine_wave.addItems(["Sine", "Cosine"])
        self.sine_t_start = QLineEdit("0.0")
        self.sine_freq = QLineEdit("1.0")
        self.sine_cycles = QLineEdit("5.0")
        self.sine_amp = QLineEdit("1.0")
        self.sine_phase = QLineEdit("0.0")
        self.sine_tail = QLineEdit("0.0")
        self.sine_dt = QLineEdit("0.005")
        f_sine.addRow("Wave:", self.sine_wave)
        f_sine.addRow("Start Time (s):", self.sine_t_start)
        f_sine.addRow("Frequency (Hz):", self.sine_freq)
        f_sine.addRow("Number of Cycles:", self.sine_cycles)
        f_sine.addRow("Amplitude:", self.sine_amp)
        f_sine.addRow("Phase (deg):", self.sine_phase)
        f_sine.addRow("Free-Vibration Tail (s):", self.sine_tail)
        f_sine.addRow("Nominal Time Step (s):", self.sine_dt)
        self.btn_sine_to_pts = QPushButton("Convert to Editable Points...")
        self.btn_sine_to_pts.setObjectName("secondary")
        self.btn_sine_to_pts.clicked.connect(self._convert_current_to_user_points)
        f_sine.addRow("", self.btn_sine_to_pts)
        self.sine_wave.currentTextChanged.connect(self._update_graph)
        for w in (self.sine_t_start, self.sine_freq, self.sine_cycles, self.sine_amp,
                  self.sine_phase, self.sine_tail, self.sine_dt):
            w.textChanged.connect(self._update_graph)
        sine_lay.addWidget(grp_sine)
        sine_lay.addStretch()
        self.source_stack.addWidget(page_sine)

        # Page 4: User Points (t, value)
        page_pts = QWidget()
        pts_lay = QVBoxLayout(page_pts)
        pts_lay.setContentsMargins(0, 0, 0, 0)
        grp_pts = QGroupBox("Piecewise-Linear (Time, Value) Points")
        v_pts = QVBoxLayout(grp_pts)
        h_pdt = QHBoxLayout()
        h_pdt.addWidget(QLabel("Nominal Time Step (s):"))
        self.pts_dt = QLineEdit("0.005")
        self.pts_dt.setFixedWidth(90)
        self.pts_dt.textChanged.connect(self._update_graph)
        h_pdt.addWidget(self.pts_dt)
        h_pdt.addStretch()
        v_pts.addLayout(h_pdt)

        self.table_points = QTableWidget(0, 2)
        self.table_points.setHorizontalHeaderLabels(["Time (s)", "Value"])
        self.table_points.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_points.itemChanged.connect(self._update_graph)
        v_pts.addWidget(self.table_points, stretch=1)
        self._set_user_points([(0.0, 0.0), (0.5, 1.0), (1.5, 1.0), (1.5, 0.0), (3.5, 0.0)])

        h_pbtns = QHBoxLayout()
        btn_add_pt = QPushButton("Add Row")
        btn_del_pt = QPushButton("Delete Row")
        btn_add_pt.clicked.connect(self._add_point_row)
        btn_del_pt.clicked.connect(self._del_point_row)
        h_pbtns.addStretch()
        h_pbtns.addWidget(btn_add_pt)
        h_pbtns.addWidget(btn_del_pt)
        v_pts.addLayout(h_pbtns)
        pts_lay.addWidget(grp_pts)
        self.source_stack.addWidget(page_pts)

        self.combo_source.currentIndexChanged.connect(self._on_source_changed)

        self.plot = FunctionPlot(self)
        self.plot.set_cursor_labels("t", "s", "a", "")
        body.addWidget(self.plot, stretch=1)
        # Keep the public attributes used by existing callers and probes.
        self.figure = self.plot.figure
        self.canvas_mpl = self.plot.canvas
        self.ax = self.plot.ax
        self.nav = self.plot.nav
        self.lbl_cursor = self.plot.lbl_cursor
        self.lbl_stats = self.plot.lbl_stats
        self.btn_reset_view = self.plot.btn_fit
        self._t = np.array([])
        self._a = np.array([])
        self.input_name.textChanged.connect(self._update_plot_title)
        self._draw_empty()

        h_btns = QHBoxLayout()
        h_btns.addStretch(1)
        self.btn_ok = QPushButton("OK")
        self.btn_ok.setObjectName("primary")
        self.btn_ok.setDefault(True)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setObjectName("secondary")
        self.btn_ok.clicked.connect(self._on_ok)
        self.btn_cancel.clicked.connect(self.reject)
        h_btns.addWidget(self.btn_ok)
        h_btns.addWidget(self.btn_cancel)
        main_layout.addLayout(h_btns)

        on_theme_changed(self._on_theme_changed)

    def _on_theme_changed(self, _name):
        apply_dialog_style(self)

    def _update_plot_title(self, _text=None):
        self.plot.header_title.setText(self.input_name.text().strip() or "Time history")

    def _on_mouse_move(self, ev):
        if ev.inaxes is not self.ax or ev.xdata is None or len(self._t) == 0:
            self.lbl_cursor.setText("")
            return
        i = int(np.clip(np.searchsorted(self._t, ev.xdata), 0, len(self._t) - 1))
        if i > 0 and abs(self._t[i - 1] - ev.xdata) < abs(self._t[i] - ev.xdata):
            i -= 1
        self.lbl_cursor.setText(f"t = {self._t[i]:.3f} s    a = {self._a[i]:.5g}")

    def done(self, r):
        off_theme_changed(self._on_theme_changed)
        self.plot.dispose()
        super().done(r)

    def _style_loaded(self, has_file):
        self.lbl_loaded.setObjectName("" if has_file else "hint")
        font = self.lbl_loaded.font()
        font.setItalic(not has_file)
        self.lbl_loaded.setFont(font)
        self.lbl_loaded.style().unpolish(self.lbl_loaded)
        self.lbl_loaded.style().polish(self.lbl_loaded)
        self.lbl_loaded.setToolTip(self.input_path.text())
        self.input_path.setToolTip(self.input_path.text())

    def _draw_empty(self, message="No acceleration data loaded"):
        self.plot.empty("Time (s)", "Acceleration", message)
        self._update_plot_title()
        self._t = np.array([])
        self._a = np.array([])

    def _browse_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Accelerogram File", "",
            "Accelerogram Files (*.csv *.txt *.dat *.inp);;All Files (*)"
        )
        if not path:
            return
        self.input_path.setText(path)
        self._reload_and_plot()

    def _read_file(self):
        """
        Return the samples for the current file settings, or None if unavailable.
        """
        path = self.input_path.text().strip()
        if not path:
            return None

        header_skip = self.spin_header.value()
        col_idx     = self.spin_col.value()
        use_time_col = self.radio_time.isChecked()

        values = []
        try:
            with open(path, 'r') as f:
                sample = f.read(2048)
                f.seek(0)
                if '\t' in sample:
                    reader = csv.reader(f, delimiter='\t')
                elif ',' in sample:
                    reader = csv.reader(f, delimiter=',')
                else:
                    reader = (line.split() for line in f)

                for row_i, row in enumerate(reader):
                    if row_i < header_skip:
                        continue
                    if not row:
                        continue

                    target_col = col_idx
                    if use_time_col and target_col == 0:
                        target_col = 1                                      

                    if len(row) <= target_col:
                        continue
                    try:
                        values.append(float(row[target_col]))
                    except ValueError:
                        continue
        except (OSError, UnicodeError, csv.Error):
            return None

        return values

    def _reload_and_plot(self, *, saved=None):
        path = self.input_path.text().strip()
        values = self._read_file()
        has_file = values is not None
        if has_file or saved is not None or path != self._source_path:
            self._source_path = path
            self._first_sample = 0
            self._cached_end = False
            if not has_file:
                # Saved values are already trimmed. Keep their original sample
                # coordinates so reopening or narrowing never trims them twice.
                saved = saved or {}
                values = saved.get("values")
                if values is None:
                    values = []
                if len(values):
                    if saved.get("trim_start_s"):
                        try:
                            self._first_sample = first_sample_at_or_after(
                                saved["trim_start_s"], sample_interval(saved.get("dt", 0.005)))
                        except ValueError:
                            pass  # The editable fields show the validation error in the plot.
                    self._cached_end = bool(saved.get("trim_end_s"))
            self._full_values = np.asarray(values, dtype=float)

        message = path if has_file else "No file specified or file not found."
        partial_cache = bool(self._first_sample or self._cached_end)
        if not has_file and self._full_values.size:
            message = ("Source file unavailable. Browse for it to restore the full record."
                       if partial_cache else "Source file unavailable. Using saved samples.")
        self.lbl_loaded.setText(message)
        self._style_loaded(has_file)
        self.btn_reset_trim.setEnabled(not partial_cache)
        self._update_graph()

    def _reset_trim(self):
        with QSignalBlocker(self.input_trim_start):
            self.input_trim_start.clear()
        with QSignalBlocker(self.input_trim_end):
            self.input_trim_end.clear()
        self._update_graph()

    def _window(self):
        dt = sample_interval(self.input_dt.text())
        selection, start, end = trim_window(
            len(self._full_values), dt, self.input_trim_start.text(), self.input_trim_end.text(),
            first_sample=self._first_sample, trimmed_end=self._cached_end)
        return dt, selection, start, end

    def _current_source_type(self):
        return self.combo_source.currentData() or "FromFile"

    def _on_source_changed(self, idx):
        self.source_stack.setCurrentIndex(idx)
        is_file = self._current_source_type() == "FromFile"
        self.plot.set_cursor_labels("t", "s", "a" if is_file else "f", "")
        self._update_graph()

    def _set_user_points(self, points):
        with QSignalBlocker(self.table_points):
            self.table_points.setRowCount(0)
            for t_v, f_v in points:
                r = self.table_points.rowCount()
                self.table_points.insertRow(r)
                self.table_points.setItem(r, 0, QTableWidgetItem(f"{float(t_v):g}"))
                self.table_points.setItem(r, 1, QTableWidgetItem(f"{float(f_v):g}"))

    def _read_user_points(self):
        pts = []
        for r in range(self.table_points.rowCount()):
            ti = self.table_points.item(r, 0)
            vi = self.table_points.item(r, 1)
            if ti is None or vi is None:
                continue
            ts, vs = ti.text().strip(), vi.text().strip()
            if not ts and not vs:
                continue
            pts.append([float(ts), float(vs)])
        return pts

    def _add_point_row(self):
        r = self.table_points.rowCount()
        last_t = 0.0
        if r > 0 and self.table_points.item(r - 1, 0):
            try:
                last_t = float(self.table_points.item(r - 1, 0).text()) + 0.5
            except ValueError:
                last_t = float(r) * 0.5
        with QSignalBlocker(self.table_points):
            self.table_points.insertRow(r)
            self.table_points.setItem(r, 0, QTableWidgetItem(f"{last_t:g}"))
            self.table_points.setItem(r, 1, QTableWidgetItem("0"))
        self._update_graph()

    def _del_point_row(self):
        r = self.table_points.currentRow()
        if r >= 0:
            self.table_points.removeRow(r)
            self._update_graph()

    def _synthetic_params(self, ftype):
        if ftype == "RampHold":
            return {
                "t_start": float(self.rh_t_start.text()),
                "t_rise": float(self.rh_t_rise.text()),
                "t_hold": float(self.rh_t_hold.text()),
                "t_fall": float(self.rh_t_fall.text()),
                "t_tail": float(self.rh_t_tail.text()),
                "amplitude": float(self.rh_amp.text()),
                "dt": float(self.rh_dt.text()),
            }
        if ftype == "Pulse":
            return {
                "pulse_shape": self.pulse_shape.currentText(),
                "t_start": float(self.pulse_t_start.text()),
                "pulse_duration": float(self.pulse_dur.text()),
                "amplitude": float(self.pulse_amp.text()),
                "t_tail": float(self.pulse_tail.text()),
                "dt": float(self.pulse_dt.text()),
            }
        if ftype == "Sine":
            return {
                "wave": self.sine_wave.currentText(),
                "t_start": float(self.sine_t_start.text()),
                "frequency_hz": float(self.sine_freq.text()),
                "cycles": float(self.sine_cycles.text()),
                "amplitude": float(self.sine_amp.text()),
                "phase_deg": float(self.sine_phase.text()),
                "t_tail": float(self.sine_tail.text()),
                "dt": float(self.sine_dt.text()),
            }
        if ftype == "UserPoints":
            return {
                "points": self._read_user_points(),
                "dt": float(self.pts_dt.text()),
            }
        return {}

    def _convert_current_to_user_points(self):
        ftype = self._current_source_type()
        try:
            params = self._synthetic_params(ftype)
            t, v, dt = generate_function_samples({"type": ftype, **params})
        except ValueError as err:
            QMessageBox.warning(self, "Invalid Parameters", str(err))
            return
        self._set_user_points(list(zip(t.tolist(), v.tolist())))
        with QSignalBlocker(self.pts_dt):
            self.pts_dt.setText(f"{dt:g}")
        idx = self.combo_source.findData("UserPoints")
        if idx >= 0:
            self.combo_source.setCurrentIndex(idx)

    def _update_graph(self):
        ftype = self._current_source_type()
        if ftype != "FromFile":
            try:
                params = self._synthetic_params(ftype)
                t, v, dt = generate_function_samples({"type": ftype, **params})
            except ValueError as error:
                self.plot.empty("Time (s)", "Function Value", str(error))
                self._update_plot_title()
                self._t, self._a = np.array([]), np.array([])
                return
            self.plot.prepare("Time (s)", "Function Value")
            self._t, self._a = t, v
            peak = float(np.max(np.abs(v))) if len(v) else 0.0
            self.plot.finish(
                t, v,
                title=self.input_name.text().strip() or "Time history",
                subtitle=f"{self.combo_source.currentText()}",
                stats=f"{len(v)} points    Duration: {t[-1]:.3f} s    Peak |f|: {peak:.4g}",
                linewidth=1.4,
                zero_line=True,
            )
            return

        try:
            dt, selection, start, end = self._window()
        except ValueError as error:
            self._draw_empty(str(error))
            return
        a = self._full_values[selection]
        if not len(a):
            self._draw_empty()
            return

        self.plot.prepare("Time (s)", "Acceleration")
        t = np.arange(len(a)) * dt
        subtitle = "Acceleration record"
        if start is not None or end is not None:
            first = self._first_sample + selection.start
            last = self._first_sample + selection.stop - 1
            subtitle += f" (trimmed {first * dt:.2f} s – {last * dt:.2f} s)"

        self._t, self._a = t, a
        pga = float(np.max(np.abs(a)))
        self.plot.finish(
            t, a,
            title=self.input_name.text().strip() or "Time history",
            subtitle=subtitle,
            stats=f"{len(a)} points    Duration: {t[-1]:.2f} s    PGA: {pga:.4f}",
            linewidth=1.0,
            zero_line=True,
        )

    def populate(self, data: dict):
        """Fill the dialog from a saved data dict (for Modify/Show)."""
        self.input_name.setText(data.get("name", "THFUNC1"))
        ftype = data.get("type") or ("UserPoints" if data.get("points") or data.get("times") else "FromFile")
        idx = self.combo_source.findData(ftype)
        if idx < 0:
            idx = 0
            ftype = "FromFile"
        with QSignalBlocker(self.combo_source):
            self.combo_source.setCurrentIndex(idx)
        self.source_stack.setCurrentIndex(idx)
        self.plot.set_cursor_labels("t", "s", "a" if ftype == "FromFile" else "f", "")

        if ftype == "FromFile":
            self.input_path.setText(data.get("file_path", ""))
            # Read and draw once, after all file settings and both bounds are restored.
            with (QSignalBlocker(self.input_dt), QSignalBlocker(self.spin_header),
                  QSignalBlocker(self.spin_col), QSignalBlocker(self.radio_time),
                  QSignalBlocker(self.input_trim_start), QSignalBlocker(self.input_trim_end)):
                self.input_dt.setText(str(data.get("dt", 0.005)))
                self.spin_header.setValue(data.get("header_skip", 0))
                self.spin_col.setValue(data.get("accel_col", 0))
                (self.radio_time if data.get("time_col_mode") else self.radio_equal).setChecked(True)
                self.input_trim_start.setText(str(data.get("trim_start_s") or ""))
                self.input_trim_end.setText(str(data.get("trim_end_s") or ""))
            self._reload_and_plot(saved=data)
            return

        if ftype == "RampHold":
            for w, k, d in (
                (self.rh_t_start, "t_start", 0.0), (self.rh_t_rise, "t_rise", 0.5),
                (self.rh_t_hold, "t_hold", 1.0), (self.rh_t_fall, "t_fall", 0.0),
                (self.rh_t_tail, "t_tail", 0.0), (self.rh_amp, "amplitude", 1.0),
                (self.rh_dt, "dt", 0.005),
            ):
                with QSignalBlocker(w):
                    w.setText(f"{float(data.get(k, d)):g}")
        elif ftype == "Pulse":
            with QSignalBlocker(self.pulse_shape):
                self.pulse_shape.setCurrentText(str(data.get("pulse_shape", "Rectangular")))
            for w, k, d in (
                (self.pulse_t_start, "t_start", 0.0), (self.pulse_dur, "pulse_duration", 0.5),
                (self.pulse_amp, "amplitude", 1.0), (self.pulse_tail, "t_tail", 0.0),
                (self.pulse_dt, "dt", 0.005),
            ):
                with QSignalBlocker(w):
                    w.setText(f"{float(data.get(k, d)):g}")
        elif ftype == "Sine":
            with QSignalBlocker(self.sine_wave):
                self.sine_wave.setCurrentText(str(data.get("wave", "Sine")))
            for w, k, d in (
                (self.sine_t_start, "t_start", 0.0), (self.sine_freq, "frequency_hz", 1.0),
                (self.sine_cycles, "cycles", 5.0), (self.sine_amp, "amplitude", 1.0),
                (self.sine_phase, "phase_deg", 0.0), (self.sine_tail, "t_tail", 0.0),
                (self.sine_dt, "dt", 0.005),
            ):
                with QSignalBlocker(w):
                    w.setText(f"{float(data.get(k, d)):g}")
        elif ftype == "UserPoints":
            with QSignalBlocker(self.pts_dt):
                self.pts_dt.setText(f"{float(data.get('dt', 0.005)):g}")
            pts = data.get("points")
            if not pts and data.get("times") and data.get("values"):
                pts = list(zip(data["times"], data["values"]))
            self._set_user_points(pts or [(0.0, 0.0), (1.0, 1.0)])
        self._update_graph()

    def get_data(self) -> dict:
        """Returns the data dict to store in model.th_functions."""
        ftype = self._current_source_type()
        if ftype != "FromFile":
            return make_synthetic_function_dict(
                self.input_name.text().strip(), ftype, self._synthetic_params(ftype)
            )
        dt, selection, start, end = self._window()
        return {
            "type":          "FromFile",
            "name":          self.input_name.text().strip(),
            "file_path":     self.input_path.text().strip(),
            "dt":            dt,
            "header_skip":   self.spin_header.value(),
            "accel_col":     self.spin_col.value(),
            "time_col_mode": self.radio_time.isChecked(),
            "trim_start_s":  start,
            "trim_end_s":    end,
            "values":        self._full_values[selection].tolist(),
        }

    def _on_ok(self):
        name = self.input_name.text().strip()
        if not name:
            QMessageBox.warning(self, "Error", "Function name cannot be empty.")
            return

        ftype = self._current_source_type()
        if ftype != "FromFile":
            try:
                make_synthetic_function_dict(name, ftype, self._synthetic_params(ftype))
            except ValueError as error:
                QMessageBox.warning(self, "Invalid Function", str(error))
                return
            self.accept()
            return

        if not self._full_values.size and self.input_path.text().strip():
            self._reload_and_plot()
        try:
            _, selection, start, end = self._window()
            if self._full_values.size and (start is not None or end is not None):
                if selection.stop - selection.start < 2:
                    raise ValueError("Select a time window with at least two acceleration samples.")
        except ValueError as error:
            QMessageBox.warning(self, "Time Window", str(error))
            return

        if not self._full_values.size:
            reply = QMessageBox.question(
                self, "No Data",
                "No acceleration data could be read from the file.\n"
                "Save anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            if reply == QMessageBox.StandardButton.No:
                return

        self.accept()
