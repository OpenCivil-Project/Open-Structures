"""Arbitrary response spectrum: piecewise expressions in T, or a (T, Sa) table."""
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView,
    QLabel, QMessageBox, QPushButton, QStackedWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget)

from core.units import unit_registry
from core.spectrum import G, ExprError
from app.dialogs.spectrum_dialog_base import (
    SpectrumDialogBase, CorrectionBox, ReductionBox, ParamTable, SegmentTable,
    parse_float, parse_pairs, fmt, hint_style)

# unit label -> factor to m/s^2
ORD_UNITS = {"g": G, "m/s²": 1.0, "mm/s²": 1e-3, "cm/s²": 1e-2,
             "ft/s²": 1 / 3.28084, "in/s²": 1 / 39.3701}


class ArbitrarySpectrumDialog(SpectrumDialogBase):
    TYPE = "Arbitrary"
    TITLE = "Arbitrary"

    def build_left(self, lay):
        grp_def = QGroupBox("Definition")
        form = QFormLayout(grp_def)
        self.combo_mode = QComboBox()
        self.combo_mode.addItems(["Segments (expressions)", "Table (T, Sa)"])
        form.addRow("Definition:", self.combo_mode)

        self.combo_unit = QComboBox()
        self.combo_unit.addItems(list(ORD_UNITS))
        cur = unit_registry.acceleration_unit
        self.combo_unit.setCurrentText(cur if cur in ORD_UNITS else "m/s²")
        self.combo_unit.setToolTip("Unit of the spectral ordinates you type in (expressions or table).")
        form.addRow("Ordinate unit:", self.combo_unit)
        form.addRow("Spectrum Direction:", self.combo_dir)
        lay.addWidget(grp_def)

        self.stack = QStackedWidget()
        lay.addWidget(self.stack)

        # ---- page 0: segments ----
        p0 = QWidget(); v0 = QVBoxLayout(p0); v0.setContentsMargins(0, 0, 0, 0)
        g_par = QGroupBox("Parameters"); vp = QVBoxLayout(g_par)
        self.params = ParamTable(); vp.addWidget(self.params)
        v0.addWidget(g_par)
        self.g_seg = g_seg = QGroupBox("Segments"); vs = QVBoxLayout(g_seg)
        self.segments = SegmentTable(); vs.addWidget(self.segments)
        fn = QLabel("Functions: sqrt exp ln log10 sin cos tan atan abs min max pow.  "
                    "Constants: pi e inf.  Powers: ** or ^.  T = period (s).  Click ? for details.")
        fn.setWordWrap(True); hint_style(fn); vs.addWidget(fn)
        v0.addWidget(g_seg)
        self.stack.addWidget(p0)

        # ---- page 1: table ----
        p1 = QWidget(); v1 = QVBoxLayout(p1); v1.setContentsMargins(0, 0, 0, 0)
        g_tab = QGroupBox("Tabulated spectrum"); vt = QVBoxLayout(g_tab)
        self.tbl_pts = QTableWidget(0, 2)
        self.tbl_pts.setHorizontalHeaderLabels(["Period (s)", "Sa"])
        self.tbl_pts.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_pts.verticalHeader().setVisible(False)
        self.tbl_pts.setMinimumHeight(220)
        self.tbl_pts.itemChanged.connect(self.schedule_refresh)
        vt.addWidget(self.tbl_pts)
        row = QHBoxLayout()
        for text, fn_ in (("Add", self._pts_add), ("Remove", self._pts_remove),
                          ("Paste", self._pts_paste), ("Import CSV...", self._pts_import)):
            b = QPushButton(text); b.setObjectName("secondary"); b.clicked.connect(fn_); row.addWidget(b)
        vt.addLayout(row)
        f2 = QFormLayout()
        self.combo_interp = QComboBox()
        self.combo_interp.addItems(["Linear", "Log-log"])
        self.combo_interp.currentTextChanged.connect(self.schedule_refresh)
        f2.addRow("Interpolation", self.combo_interp)
        vt.addLayout(f2)
        hint = QLabel("Periods outside the table hold the end value (the run log warns about it). "
                      "Paste accepts two columns from Excel or a text file.")
        hint.setWordWrap(True); hint_style(hint); vt.addWidget(hint)
        v1.addWidget(g_tab)
        self.stack.addWidget(p1)

        self.corr = CorrectionBox(); self.corr.changed.connect(self.schedule_refresh)
        lay.addWidget(self.corr)
        self.red = ReductionBox(hint="You can use T and the main parameters in these expressions.")
        self.red.changed.connect(self.schedule_refresh)
        lay.addWidget(self.red)

        self.combo_mode.currentIndexChanged.connect(self._on_mode)
        self.combo_unit.currentTextChanged.connect(self.schedule_refresh)
        self.combo_unit.currentTextChanged.connect(self._sync_units)
        self.params.changed.connect(self.schedule_refresh)
        self.segments.changed.connect(self.schedule_refresh)
        self._load_defaults()
        self._sync_units()

    def _sync_units(self, *_):
        unit = self.combo_unit.currentText()
        self.g_seg.setTitle(f"Segments  Sa(T) in {unit}")
        self.tbl_pts.setHorizontalHeaderLabels(["Period (s)", f"Sa ({unit})"])

    def _on_mode(self, i):
        self.stack.setCurrentIndex(i)
        self.schedule_refresh()

    def _load_defaults(self):
        unit = self.combo_unit.currentText()
        amax = 0.5 if unit == "g" else 5.0 / ORD_UNITS[unit]      # 5 m/s^2 in the chosen unit
        self.params.set_params({"Amax": amax, "Tc": 0.5})
        self.segments.set_segments([
            {"t_min": "0", "t_max": "Tc", "expr": "Amax*(0.4 + 0.6*T/Tc)"},
            {"t_min": "Tc", "t_max": "inf", "expr": "Amax*Tc/T"}])
        self._set_points([[0.0, 0.4 * amax], [0.5, amax], [1.0, amax * 0.5], [2.0, amax * 0.25]])

    # ---- table helpers ----
    def _set_points(self, rows):
        self.tbl_pts.blockSignals(True)
        self.tbl_pts.setRowCount(0)
        for t, s in rows:
            r = self.tbl_pts.rowCount()
            self.tbl_pts.insertRow(r)
            self.tbl_pts.setItem(r, 0, QTableWidgetItem(fmt(t)))
            self.tbl_pts.setItem(r, 1, QTableWidgetItem(fmt(s)))
        self.tbl_pts.blockSignals(False)
        self.schedule_refresh()

    def _get_points(self):
        rows = []
        for r in range(self.tbl_pts.rowCount()):
            a, b = self.tbl_pts.item(r, 0), self.tbl_pts.item(r, 1)
            ta, tb = (a.text().strip() if a else ""), (b.text().strip() if b else "")
            if not ta and not tb:
                continue
            rows.append([parse_float(ta, f"Table row {r + 1} period"),
                         parse_float(tb, f"Table row {r + 1} Sa")])
        return rows

    def _pts_add(self):
        self.tbl_pts.blockSignals(True)
        r = self.tbl_pts.rowCount()
        self.tbl_pts.insertRow(r)
        self.tbl_pts.setItem(r, 0, QTableWidgetItem(""))
        self.tbl_pts.setItem(r, 1, QTableWidgetItem(""))
        self.tbl_pts.blockSignals(False)

    def _pts_remove(self):
        r = self.tbl_pts.currentRow()
        if r >= 0:
            self.tbl_pts.removeRow(r)
            self.schedule_refresh()

    def _pts_paste(self):
        rows = parse_pairs(QApplication.clipboard().text())
        if not rows:
            QMessageBox.information(self, "Paste", "No (T, Sa) number pairs found in the clipboard.")
            return
        self._set_points(rows)

    def _pts_import(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import spectrum", "", "Text/CSV (*.csv *.txt *.dat);;All files (*)")
        if not path:
            return
        try:
            with open(path, "r", errors="ignore") as f:
                rows = parse_pairs(f.read())
        except OSError as exc:
            QMessageBox.critical(self, "Import failed", str(exc))
            return
        if not rows:
            QMessageBox.information(self, "Import", "No (T, Sa) number pairs found in the file.")
            return
        self._set_points(rows)

    # ---- data ----
    def get_data(self):
        d = self.common_data()
        unit = self.combo_unit.currentText()
        d["OrdinateUnit"] = unit
        d["OrdinateScale"] = ORD_UNITS[unit]
        if self.combo_mode.currentIndex() == 0:
            d["Mode"] = "Segments"
            d["Params"] = self.params.get_params()
            d["Segments"] = self.segments.get_segments()
        else:
            d["Mode"] = "Table"
            d["Table"] = self._get_points()
            d["Interp"] = "loglog" if self.combo_interp.currentText().startswith("Log") else "linear"
        return d

    def load_data(self, data):
        for w in (self.combo_mode, self.combo_unit):
            w.blockSignals(True)
        unit = data.get("OrdinateUnit", "m/s²")
        if unit not in ORD_UNITS:
            unit = "m/s²"
        self.combo_unit.setCurrentText(unit)
        mode = data.get("Mode", "Segments")
        self.combo_mode.setCurrentIndex(1 if mode == "Table" else 0)
        self.stack.setCurrentIndex(1 if mode == "Table" else 0)
        for w in (self.combo_mode, self.combo_unit):
            w.blockSignals(False)
        self._sync_units()
        if mode == "Table":
            self._set_points(data.get("Table", []))
            self.combo_interp.setCurrentText("Log-log" if str(data.get("Interp", "")).startswith("log") else "Linear")
        else:
            self.params.set_params(data.get("Params", {}))
            self.segments.set_segments(data.get("Segments", []))
        self.load_common(data)
        self.refresh()