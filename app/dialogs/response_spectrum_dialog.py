import sys
import csv

import numpy as np
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel,
                             QLineEdit, QComboBox, QGroupBox, QTableWidget,
                             QTableWidgetItem, QPushButton, QHeaderView,
                             QFormLayout, QGridLayout, QMessageBox, QWidget,
                             QFileDialog, QAbstractItemView, QScrollArea, QFrame)
from PyQt6.QtCore import Qt

from core.solver.RSA.tsc2018_generator import TSC2018SpectrumGenerator
from core.spectrum.spectra import TSCSpectrum, G
from core.units import unit_registry
from app.ui.function_plot import FunctionPlot
from app.ui.fit_to_screen import fit_to_screen
from app.ui.theme import (apply_dialog_style, COLORS, plot_color,
                          on_theme_changed, off_theme_changed)


def flat_scroll(scroll, holder):
    """Make the scrollable settings column look like a plain panel (no dark viewport)."""
    scroll.setObjectName("flatScroll")
    scroll.setStyleSheet("#flatScroll { background: transparent; border: none; }"
                         "#flatScroll > QWidget > QWidget { background: transparent; }")
    scroll.viewport().setAutoFillBackground(False)
    holder.setAutoFillBackground(False)


def _form(group):
    """Same form look as the time history dialog; every field fills the column."""
    f = QFormLayout(group)
    f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    return f


class ResponseSpectrumDialog(QDialog):
    """
    Editor for a single TSC-2018 (TBDY-2018) response spectrum function.
    Same layout as TimeHistoryFunctionDialog: settings on the left,
    plot on the right, OK / Cancel at the bottom.

    Saves data as:
        {
            "type": "TSC-2018", "name": "FUNC1",
            "Ss": 0.55, "S1": 0.22, "TL": 6.0,
            "R": 8.0, "D": 3.0, "I": 1.0,
            "SiteClass": "ZB", "Direction": "Horizontal",
            "Interpolation": "Linear" | "Exact", "Damping": 0.05
        }
    """

    # (data key, attribute name, must be strictly > 0)
    _PARAMS = (("Ss", "in_ss", False), ("S1", "in_s1", False),
               ("TL", "in_tl", True), ("R", "in_R", True),
               ("D", "in_D", True), ("I", "in_I", True))

    def __init__(self, parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Response Spectrum TSC-2018 Function Definition")
        fit_to_screen(self, 1100, 660, 860, 500)

        self.generator = TSC2018SpectrumGenerator()
        self._flagged = set()          # fields currently marked invalid

        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(12)
        body = QHBoxLayout()
        body.setSpacing(18)
        main_layout.addLayout(body, stretch=1)

        # ---------------- left: settings ----------------
        scroll = QScrollArea()                      # only shows a bar on very small screens
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(350)
        scroll.setMaximumWidth(420)
        settings = QWidget()
        left = QVBoxLayout(settings)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(12)
        scroll.setWidget(settings)
        flat_scroll(scroll, settings)
        body.addWidget(scroll)

        form_name = QFormLayout()
        self.input_name = QLineEdit("FUNC1")
        form_name.addRow("Function Name:", self.input_name)
        left.addLayout(form_name)

        grp_hazard = QGroupBox("Seismic Hazard")
        f_hazard = _form(grp_hazard)
        self.in_ss = self.create_input("0.55")
        self.in_s1 = self.create_input("0.22")
        self.in_tl = self.create_input("6.0")
        f_hazard.addRow("Ss  (0.2 s accel., g):", self.in_ss)
        f_hazard.addRow("S1  (1 s accel., g):", self.in_s1)
        f_hazard.addRow("TL  (transition, s):", self.in_tl)
        left.addWidget(grp_hazard)

        grp_site = QGroupBox("Site and Structural System")
        f_site = _form(grp_site)
        self.combo_site = QComboBox()
        self.combo_site.addItems(["ZA", "ZB", "ZC", "ZD", "ZE"])
        self.combo_site.setCurrentText("ZB")
        self.combo_site.currentTextChanged.connect(self.update_graph)
        f_site.addRow("Site Class:", self.combo_site)
        self.combo_dir = QComboBox()
        self.combo_dir.addItems(["Horizontal", "Vertical"])
        self.combo_dir.currentTextChanged.connect(self.update_graph)
        f_site.addRow("Spectrum Direction:", self.combo_dir)
        self.in_R = self.create_input("8.0")
        self.in_D = self.create_input("3.0")
        self.in_I = self.create_input("1.0")
        h_rdi = QHBoxLayout()
        for edit, tip in ((self.in_R, "R - response modification coefficient"),
                          (self.in_D, "D - system overstrength coefficient"),
                          (self.in_I, "I - occupancy importance factor")):
            edit.setToolTip(tip)
            h_rdi.addWidget(edit)
        f_site.addRow("R / D / I:", h_rdi)
        left.addWidget(grp_site)

        grp_opts = QGroupBox("Options")
        f_opts = _form(grp_opts)
        self.combo_interp = QComboBox()
        self.combo_interp.addItems(["Linear (Standard)", "Cubic / Exact (TBDY)"])
        self.combo_interp.setToolTip("Linear: Straight-line approximation.\n"
                                     "Exact: Uses the curved 1/R formula from TBDY-2018.\n"
                                     "The RSA engine uses the same choice.\n\n"
                                     "The TSC-2018 spectrum is defined at 5 % damping; "
                                     "structural damping is set in the load case.")
        self.combo_interp.currentTextChanged.connect(self.update_graph)
        f_opts.addRow("Interpolation:", self.combo_interp)
        self.in_tmax = QLineEdit("6.0")
        self.in_tmax.editingFinished.connect(self.update_graph)
        f_opts.addRow("Plot up to T (s):", self.in_tmax)
        left.addWidget(grp_opts)
        # fixed 5 % damping, kept for get_data / populate; not shown
        self.in_damp = QLineEdit("0.05", self)
        self.in_damp.hide()

        grp_calc = QGroupBox("Calculated")
        f_calc = _form(grp_calc)
        self.lbl_fs, self.lbl_f1 = QLabel("—"), QLabel("—")
        self.lbl_sds, self.lbl_sd1 = QLabel("—"), QLabel("—")
        self.lbl_ta, self.lbl_tb = QLabel("—"), QLabel("—")
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        for i, (text, label, tip) in enumerate((
                ("Fs", self.lbl_fs, "Short-period site coefficient Fs"),
                ("F1", self.lbl_f1, "1 s site coefficient F1"),
                ("SDS (g)", self.lbl_sds, "SDS = Fs · Ss"),
                ("SD1 (g)", self.lbl_sd1, "SD1 = F1 · S1"),
                ("TA (s)", self.lbl_ta, "TA = 0.2 · TB"),
                ("TB (s)", self.lbl_tb, "TB = SD1 / SDS"))):
            row, col = divmod(i, 2)
            caption = QLabel(text + ":")
            caption.setToolTip(tip)
            label.setToolTip(tip)
            grid.addWidget(caption, row, col * 2)
            grid.addWidget(label, row, col * 2 + 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        f_calc.addRow(grid)
        left.addWidget(grp_calc)
        left.addStretch()

        # ---------------- right: plot ----------------
        unit = unit_registry.acceleration_unit
        self.plot = FunctionPlot(self)
        self.plot.set_cursor_labels("T", "s", "Sa", unit)
        body.addWidget(self.plot, stretch=1)

        # Public attributes used by existing callers and probes.
        self.figure = self.plot.figure
        self.canvas = self.plot.canvas
        self.ax = self.plot.ax
        self.nav = self.plot.nav
        self.lbl_coords = self.plot.lbl_cursor
        self.input_name.textChanged.connect(self._update_plot_title)

        # The values table lives in its own small window (Values... button).
        self.table = QTableWidget()
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(
            ["Period (s)", f"Elastic ({unit})", f"Design ({unit})"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.values_dialog = QDialog(self)
        apply_dialog_style(self.values_dialog)
        self.values_dialog.setWindowTitle("Response Spectrum Values")
        QVBoxLayout(self.values_dialog).addWidget(self.table)
        fit_to_screen(self.values_dialog, 520, 560, 420, 360)

        # ---------------- bottom buttons ----------------
        h_btns = QHBoxLayout()
        self.btn_export = QPushButton("Export to CSV...")
        self.btn_export.setObjectName("secondary")
        self.btn_export.clicked.connect(self.export_spectrum)
        h_btns.addWidget(self.btn_export)
        self.btn_values = QPushButton("Values...")
        self.btn_values.setObjectName("secondary")
        self.btn_values.setToolTip("Show the period / elastic / design table")
        self.btn_values.clicked.connect(self._show_values)
        h_btns.addWidget(self.btn_values)
        h_btns.addStretch(1)
        self.btn_ok = QPushButton("OK")
        self.btn_ok.setObjectName("primary")
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self._on_ok)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setObjectName("secondary")
        self.btn_cancel.clicked.connect(self.reject)
        h_btns.addWidget(self.btn_ok)
        h_btns.addWidget(self.btn_cancel)
        main_layout.addLayout(h_btns)

        self.update_graph()
        on_theme_changed(self._on_theme_changed)

    # ------------------------------------------------------------------
    def _on_theme_changed(self, _name):
        apply_dialog_style(self)
        apply_dialog_style(self.values_dialog)

    def _show_values(self):
        self.values_dialog.show()
        self.values_dialog.raise_()

    def done(self, r):
        off_theme_changed(self._on_theme_changed)
        self.values_dialog.close()
        self.plot.dispose()
        super().done(r)

    def create_input(self, default_val):
        le = QLineEdit(default_val)
        le.editingFinished.connect(self.update_graph)
        return le

    def _update_plot_title(self, _text=None):
        self.plot.header_title.setText(self.input_name.text().strip() or "Response spectrum")

    # ------------------------------------------------------------------
    def get_float(self, line_edit):
        try:
            return float(line_edit.text())
        except ValueError:
            return 0.0

    def _read_params(self):
        """Validate the numeric fields. Returns (values, invalid_keys).
        Invalid fields get a red border so the problem is visible."""
        values, bad = {}, []
        for key, attr, strictly_positive in self._PARAMS:
            edit = getattr(self, attr)
            try:
                v = float(edit.text())
            except ValueError:
                v = None
            ok = (v is not None and np.isfinite(v)
                  and (v > 0 if strictly_positive else v >= 0))
            if not ok:
                edit.setStyleSheet(f"border: 1px solid {COLORS.get('danger', '#d64545')};")
                self._flagged.add(attr)
            elif attr in self._flagged:          # only touch the style of fields we marked
                edit.setStyleSheet("")
                self._flagged.discard(attr)
            if ok:
                values[key] = v
            else:
                bad.append(key)
        return values, bad

    def _tmax(self):
        try:
            return max(0.5, float(self.in_tmax.text()))
        except ValueError:
            return 6.0

    def _compute(self, values):
        """(periods, design Sa [g], elastic Sa [g], params). Honors the
        Interpolation option the same way the RSA engine does."""
        periods, accels, params = self.generator.generate_spectrum_curve(
            values["Ss"], values["S1"], self.combo_site.currentText(),
            values["R"], values["D"], values["I"], values["TL"],
            direction=self.combo_dir.currentText(), t_max=self._tmax(),
        )
        periods = np.asarray(periods, float)
        spec = TSCSpectrum(self.get_data())
        if "Linear" not in self.combo_interp.currentText():
            # Exact needs a dense grid so the 1/T and 1/T^2 branches stay curved.
            dense = np.arange(0.0, periods[-1] + 1e-9, 0.02)
            periods = np.unique(np.round(np.concatenate([periods, dense]), 6))
            accels = np.array([spec.design_sa(float(t)) for t in periods])
        elastic = np.array([spec.elastic_sa(float(t)) for t in periods])
        return periods, np.asarray(accels, float), elastic, params

    @staticmethod
    def _to_display(a_g):
        return unit_registry.to_display_acceleration(np.asarray(a_g, dtype=float) * G)

    # ------------------------------------------------------------------
    def get_data(self):
        return {
            "type": "TSC-2018",
            "name": self.input_name.text().strip(),
            "Ss": self.get_float(self.in_ss), "S1": self.get_float(self.in_s1),
            "TL": self.get_float(self.in_tl), "R": self.get_float(self.in_R),
            "D": self.get_float(self.in_D), "I": self.get_float(self.in_I),
            "SiteClass": self.combo_site.currentText(),
            "Direction": self.combo_dir.currentText(),
            "Interpolation": "Linear" if "Linear" in self.combo_interp.currentText() else "Exact",
            "Damping": self.get_float(self.in_damp),
        }

    def populate(self, data: dict):
        """Fill the dialog from a saved data dict (for Modify/Show)."""
        self.input_name.setText(data.get("name", "FUNC1"))
        for key, attr, _strict in self._PARAMS:
            if key in data:
                getattr(self, attr).setText(str(data[key]))
        self.combo_site.setCurrentText(data.get("SiteClass", "ZB"))
        self.combo_dir.setCurrentText(data.get("Direction", "Horizontal"))
        self.combo_interp.setCurrentIndex(0 if data.get("Interpolation", "Linear") == "Linear" else 1)
        self.in_damp.setText(str(data.get("Damping", 0.05)))
        self.update_graph()

    def _on_ok(self):
        if not self.input_name.text().strip():
            QMessageBox.warning(self, "Error", "Function name cannot be empty.")
            return
        _values, bad = self._read_params()
        if bad:
            self._show_invalid(bad)
            return
        self.accept()

    # ------------------------------------------------------------------
    def export_spectrum(self):
        """Exports the current spectrum curve to a CSV file"""
        values, bad = self._read_params()
        if bad:
            QMessageBox.warning(self, "Invalid Parameters",
                                "Fix these parameters before exporting: " + ", ".join(bad))
            return

        filepath, _ = QFileDialog.getSaveFileName(
            self, "Export Response Spectrum",
            f"{self.input_name.text().strip() or 'spectrum'}_spectrum.csv",
            "CSV Files (*.csv)"
        )
        if not filepath:
            return

        site_class = self.combo_site.currentText()
        direction = self.combo_dir.currentText()
        periods, design, elastic, params = self._compute(values)
        design, elastic = self._to_display(design), self._to_display(elastic)
        unit = unit_registry.acceleration_unit

        try:
            with open(filepath, 'w', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(['Response Spectrum - TBDY 2018'])
                writer.writerow(['Function Name:', self.input_name.text().strip()])
                writer.writerow(['Direction:', direction])
                writer.writerow(['Site Class:', site_class])
                writer.writerow(['Ss:', values["Ss"], 'S1:', values["S1"], 'TL:', values["TL"]])
                writer.writerow(['R:', values["R"], 'D:', values["D"], 'I:', values["I"]])
                writer.writerow(['SDS (g):', params['SDS'], 'SD1 (g):', params['SD1']])
                writer.writerow([])
                writer.writerow(['Period (s)', f'Elastic ({unit})', f'Design ({unit})'])
                for t, e, d in zip(periods, elastic, design):
                    writer.writerow([f'{t:.4f}', f'{e:.6g}', f'{d:.6g}'])
            QMessageBox.information(self, "Success", f"Spectrum exported to:\n{filepath}")
        except Exception as e:
            QMessageBox.critical(self, "Export Failed", f"Could not write file:\n{e}")

    # ------------------------------------------------------------------
    def _show_invalid(self, bad):
        """Like the time history dialog's empty state: message in the plot, OK disabled."""
        unit = unit_registry.acceleration_unit
        self.btn_ok.setEnabled(False)
        self.table.setRowCount(0)
        for label in (self.lbl_fs, self.lbl_f1, self.lbl_sds, self.lbl_sd1,
                      self.lbl_ta, self.lbl_tb):
            label.setText("—")
        self.plot.empty("Period (s)", f"Spectral acceleration ({unit})",
                        "Invalid parameters: " + ", ".join(bad))
        self._update_plot_title()

    def update_graph(self):
        values, bad = self._read_params()
        if bad:
            self._show_invalid(bad)
            return
        self.btn_ok.setEnabled(True)

        direction = self.combo_dir.currentText()
        unit = unit_registry.acceleration_unit
        periods, design_g, elastic_g, params = self._compute(values)
        design, elastic = self._to_display(design_g), self._to_display(elastic_g)

        self.lbl_fs.setText(f"{params['Fs']:.3f}")
        self.lbl_f1.setText(f"{params['F1']:.3f}")
        self.lbl_sds.setText(f"{params['SDS']:.3f}")
        self.lbl_sd1.setText(f"{params['SD1']:.3f}")
        self.lbl_ta.setText(f"{params['TA']:.3f}")
        self.lbl_tb.setText(f"{params['TB']:.3f}")

        self.plot.prepare("Period (s)", f"Spectral acceleration ({unit})")
        color = lambda: COLORS["accent"] if direction == "Horizontal" else plot_color("vertical")
        self.plot.finish(
            periods, design,
            title=self.input_name.text().strip() or "Response spectrum",
            subtitle=f"TSC-2018 · {direction} · 5 % damping", color=color, linewidth=2.0,
            stats=(f"Peak design Sa = {float(np.max(design)):.4g} {unit}    "
                   f"TA = {params['TA']:.3g} s    TB = {params['TB']:.3g} s"),
        )

        self.table.setRowCount(len(periods))
        for r, (t, e, d) in enumerate(zip(periods, elastic, design)):
            for c, text in enumerate((f"{t:.4f}", f"{e:.5g}", f"{d:.5g}")):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(r, c, item)


if __name__ == "__main__":
    from PyQt6.QtWidgets import QApplication
    app = QApplication(sys.argv)
    dlg = ResponseSpectrumDialog()
    dlg.show()
    sys.exit(app.exec())