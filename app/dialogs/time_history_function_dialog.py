import csv

import numpy as np
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel,
                             QLineEdit, QGroupBox, QPushButton, QFormLayout,
                             QMessageBox, QFileDialog, QSpinBox, QRadioButton,
                             QButtonGroup, QWidget)
from PyQt6.QtCore import QSignalBlocker, Qt
from app.ui.function_plot import FunctionPlot
from app.ui.theme import (apply_dialog_style,
                          on_theme_changed, off_theme_changed)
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
        left.addLayout(form_name)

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

        left.addWidget(grp_file)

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

        left.addWidget(grp_vals)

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
        left.addWidget(grp_trim)
        self.input_trim_start.textChanged.connect(self._update_graph)
        self.input_trim_end.textChanged.connect(self._update_graph)
        self.btn_reset_trim.clicked.connect(self._reset_trim)
        self.radio_time.toggled.connect(self._reload_and_plot)
        left.addStretch()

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

    def _update_graph(self):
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

    def get_data(self) -> dict:
        """Returns the data dict to store in model.th_functions."""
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
