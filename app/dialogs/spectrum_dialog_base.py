"""
Shared pieces for the General and Arbitrary response-spectrum dialogs.

The TSC-2018 dialog (response_spectrum_dialog.py) does NOT use this module.

All new-type data is stored in SI (ordinates in m/s^2) and shown in the global
display units (unit_registry).
"""
import csv
import re

import numpy as np
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QComboBox, QGroupBox,
    QTableWidget, QTableWidgetItem, QPushButton, QHeaderView, QFormLayout,
    QMessageBox, QWidget, QFileDialog, QTabWidget, QAbstractItemView,
    QScrollArea, QFrame, QTextBrowser,
)

from core.units import unit_registry
from core.spectrum import build_spectrum, ExprError, G, CORRECTION_METHODS
from app.ui.function_plot import FunctionPlot
from app.ui.fit_to_screen import fit_to_screen, polish_panel
from app.ui.theme import (apply_dialog_style, COLORS, plot_color,
                          on_theme_changed, off_theme_changed)

HINT_STYLE = "color: gray; font-size: 11px;"     # legacy; prefer hint_style()


def hint_style(label):
    """Theme-aware hint text (same 'hint' look the time history dialog uses)."""
    label.setObjectName("hint")
    label.setWordWrap(True)
    return label


def flat_scroll(scroll, holder):
    """Make the scrollable settings column look like a plain panel (no dark viewport)."""
    scroll.setObjectName("flatScroll")
    scroll.setStyleSheet("#flatScroll { background: transparent; border: none; }"
                         "#flatScroll > QWidget > QWidget { background: transparent; }")
    scroll.viewport().setAutoFillBackground(False)
    holder.setAutoFillBackground(False)


def fmt(x):
    return f"{x:.8g}"


def parse_float(text, what):
    try:
        v = float(str(text).strip().replace(",", "."))
    except ValueError:
        raise ExprError(f"{what}: '{text}' is not a number.") from None
    if v != v or v in (float("inf"), float("-inf")):
        raise ExprError(f"{what}: value must be finite.")
    return v


EXPRESSION_HELP_HTML = """
<h3>Expression help</h3>
<p>Write the spectral ordinate as a formula in <b>T</b> (period, seconds) and your
named parameters. Result unit = the <i>Ordinate unit</i> you chose.</p>

<h4>Operators</h4>
<table cellpadding="3">
<tr><td><code>+  -  *  /</code></td><td>add, subtract, multiply, divide</td></tr>
<tr><td><code>**</code> or <code>^</code></td><td>power. <code>T^2</code>, <code>T**0.5</code>. Note: <code>a^b^c</code> means <code>a^(b^c)</code></td></tr>
<tr><td><code>%</code></td><td>remainder</td></tr>
<tr><td><code>( )</code></td><td>brackets</td></tr>
</table>

<h4>Functions</h4>
<table cellpadding="3">
<tr><td><code>sqrt(x)</code></td><td>square root</td></tr>
<tr><td><code>exp(x)</code></td><td>e to the power x</td></tr>
<tr><td><code>ln(x)</code>, <code>log(x)</code></td><td>natural logarithm</td></tr>
<tr><td><code>log10(x)</code></td><td>base-10 logarithm</td></tr>
<tr><td><code>sin(x)  cos(x)  tan(x)  atan(x)</code></td><td>trigonometry, angles in <b>radians</b></td></tr>
<tr><td><code>abs(x)</code></td><td>absolute value</td></tr>
<tr><td><code>min(a, b, ...)  max(a, b, ...)</code></td><td>smallest / largest</td></tr>
<tr><td><code>pow(a, b)</code></td><td>a to the power b</td></tr>
</table>

<h4>Constants and names</h4>
<table cellpadding="3">
<tr><td><code>T</code></td><td>the period (reserved)</td></tr>
<tr><td><code>pi</code>, <code>e</code></td><td>3.14159..., 2.71828... (a parameter with the same name overrides them)</td></tr>
<tr><td><code>inf</code></td><td>infinity (reserved). Use it in "To", or leave "To" blank</td></tr>
<tr><td>your parameters</td><td>any name from the Parameters table, e.g. <code>Amax</code>, <code>Tc</code>.
Letters, digits and _ only; cannot start with a digit. Also usable in the From / To cells.</td></tr>
</table>

<h4>Conditions</h4>
<p><code>value_if_true if T &lt; Tc else value_if_false</code><br>
Comparisons: <code>&lt;  &lt;=  &gt;  &gt;=  ==  !=</code></p>

<h4>Rules</h4>
<ul>
<li>Write the multiplication sign: <code>2*T</code>, not <code>2T</code>; <code>A*(1+T)</code>, not <code>A(1+T)</code>.</li>
<li>Decimal separator is a dot (a comma is accepted in parameter values).</li>
<li>Segments are chosen by their From value. Overlaps are errors, gaps and jumps are warnings.</li>
<li>Outside the defined range the nearest end value is held.</li>
</ul>

<h4>Examples</h4>
<p><code>Amax*(0.4 + 0.6*T/Tc)</code> &nbsp; rising ramp<br>
<code>Amax*Tc/T</code> &nbsp; 1/T decay<br>
<code>Amax*(Tc/T)**0.8</code> &nbsp; slower decay<br>
<code>0.5*exp(-0.3*T)</code> &nbsp; exponential decay<br>
<code>max(0.2, 1/T^2)</code> &nbsp; with a floor</p>
"""


def show_expression_help(parent=None):
    dlg = QDialog(parent)
    dlg.setWindowTitle("Supported expressions")
    dlg.resize(640, 640)
    lay = QVBoxLayout(dlg)
    view = QTextBrowser()
    view.setHtml(EXPRESSION_HELP_HTML)
    lay.addWidget(view)
    row = QHBoxLayout(); row.addStretch()
    b = QPushButton("Close"); b.setObjectName("primary"); b.clicked.connect(dlg.accept)
    row.addWidget(b); lay.addLayout(row)
    dlg.exec()


def make_help_button(parent=None):
    b = QPushButton("?")
    b.setFixedWidth(30)
    b.setObjectName("secondary")
    b.setToolTip("Which functions and operators can I use?")
    b.clicked.connect(lambda: show_expression_help(b.window()))
    return b


# ---------------------------------------------------------------------------
# small reusable widgets
# ---------------------------------------------------------------------------
class ParamTable(QWidget):
    """Name / value table for user parameters."""
    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Name", "Value"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setMinimumHeight(90)
        self.table.itemChanged.connect(lambda *_: self.changed.emit())
        lay.addWidget(self.table)
        row = QHBoxLayout()
        b_add = QPushButton("Add"); b_add.setObjectName("secondary")
        b_del = QPushButton("Remove"); b_del.setObjectName("secondary")
        b_add.clicked.connect(self.add_row)
        b_del.clicked.connect(self.remove_row)
        row.addStretch(); row.addWidget(b_add); row.addWidget(b_del)
        lay.addLayout(row)

    def add_row(self, name="", value=""):
        if not isinstance(name, str):          # called from the button signal
            name, value = "", ""
        self.table.blockSignals(True)
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(name))
        self.table.setItem(r, 1, QTableWidgetItem(str(value)))
        self.table.blockSignals(False)
        self.changed.emit()

    def remove_row(self):
        r = self.table.currentRow()
        if r >= 0:
            self.table.removeRow(r)
            self.changed.emit()

    def set_params(self, params):
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.blockSignals(False)
        for k, v in (params or {}).items():
            self.add_row(str(k), fmt(v) if isinstance(v, (int, float)) else str(v))

    def get_params(self):
        out = {}
        for r in range(self.table.rowCount()):
            n_item, v_item = self.table.item(r, 0), self.table.item(r, 1)
            name = n_item.text().strip() if n_item else ""
            val = v_item.text().strip() if v_item else ""
            if not name and not val:
                continue
            if not name:
                raise ExprError(f"Parameter row {r + 1} has no name.")
            if name in out:
                raise ExprError(f"Parameter '{name}' is defined twice.")
            out[name] = parse_float(val, f"Parameter {name}")
        return out


class SegmentTable(QWidget):
    """From / To / Expression table."""
    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["From T (s)", "To T (s)", "Expression"])
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 80)
        self.table.setColumnWidth(1, 80)
        self.table.verticalHeader().setVisible(False)
        self.table.setMinimumHeight(130)
        self.table.itemChanged.connect(lambda *_: self.changed.emit())
        lay.addWidget(self.table)
        row = QHBoxLayout()
        hint = QLabel("To: blank or inf = no upper limit. Expression may use T and your parameters.")
        hint_style(hint); hint.setWordWrap(True)
        b_add = QPushButton("Add"); b_add.setObjectName("secondary")
        b_del = QPushButton("Remove"); b_del.setObjectName("secondary")
        b_add.clicked.connect(self.add_row)
        b_del.clicked.connect(self.remove_row)
        row.addWidget(hint, 1); row.addWidget(make_help_button()); row.addWidget(b_add); row.addWidget(b_del)
        lay.addLayout(row)

    def add_row(self, t_min="", t_max="", expr=""):
        if not isinstance(t_min, str):         # called from the button signal
            t_min, t_max, expr = "", "", ""
        self.table.blockSignals(True)
        r = self.table.rowCount()
        self.table.insertRow(r)
        for c, v in enumerate((t_min, t_max, expr)):
            self.table.setItem(r, c, QTableWidgetItem(str(v)))
        self.table.blockSignals(False)
        self.changed.emit()

    def remove_row(self):
        r = self.table.currentRow()
        if r >= 0:
            self.table.removeRow(r)
            self.changed.emit()

    def set_segments(self, segs):
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.blockSignals(False)
        for s in segs or []:
            tmax = s.get("t_max")
            tmax = "" if tmax in (None, "inf") else tmax
            self.add_row(str(s.get("t_min", "0")), str(tmax), str(s.get("expr", "")))

    def get_segments(self):
        segs = []
        for r in range(self.table.rowCount()):
            cells = []
            for c in range(3):
                it = self.table.item(r, c)
                cells.append(it.text().strip() if it else "")
            if not any(cells):
                continue
            segs.append({"t_min": cells[0] or "0", "t_max": cells[1] or "inf", "expr": cells[2]})
        return segs


class CorrectionBox(QGroupBox):
    """Damping correction method + xi0 (only visible when a method is chosen)."""
    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__("Damping correction", parent)
        form = QFormLayout(self)
        self.combo = QComboBox()
        self.combo.addItems(CORRECTION_METHODS)
        self.combo.setToolTip("None: the spectrum is used as it is.\n"
                              "Newmark-Hall / EC8: the spectrum is scaled by η(ζ)/η(ξ0), "
                              "where ζ is the damping of the load case.")
        form.addRow("Method", self.combo)
        self.lbl_xi = QLabel("Spectrum defined at ξ0")
        self.in_xi0 = QLineEdit("0.05")
        form.addRow(self.lbl_xi, self.in_xi0)
        self.hint = QLabel("Structural damping comes from the load case. "
                           "ξ0 is the damping ratio this spectrum was built for (0.05 = 5 %).")
        self.hint.setWordWrap(True); hint_style(self.hint)
        form.addRow(self.hint)
        self.combo.currentTextChanged.connect(self._sync)
        self.combo.currentTextChanged.connect(lambda *_: self.changed.emit())
        self.in_xi0.textChanged.connect(lambda *_: self.changed.emit())
        self._sync()

    def _sync(self):
        on = self.combo.currentText() != "None"
        self.lbl_xi.setVisible(on); self.in_xi0.setVisible(on); self.hint.setVisible(on)

    def get(self):
        method = self.combo.currentText()
        xi0 = parse_float(self.in_xi0.text(), "ξ0") if method != "None" else 0.05
        return method, xi0

    def set(self, method, xi0):
        self.combo.setCurrentText(method if method in CORRECTION_METHODS else "None")
        self.in_xi0.setText(fmt(xi0 if xi0 else 0.05))


class ReductionBox(QGroupBox):
    """Optional reduction Ra(T): none, constant, or expression in T."""
    changed = pyqtSignal()
    MODES = ["None", "Constant", "Segments"]
    LABELS = ["None (Ra = 1)", "Constant Ra", "Ra(T) by expression"]

    def __init__(self, hint="", parent=None):
        super().__init__("Reduction (R / D / I)", parent)
        v = QVBoxLayout(self)
        form = QFormLayout()
        self.combo = QComboBox(); self.combo.addItems(self.LABELS)
        form.addRow("Mode", self.combo)
        self.lbl_const = QLabel("Ra")
        self.in_const = QLineEdit("1.0")
        form.addRow(self.lbl_const, self.in_const)
        v.addLayout(form)

        self.panel = QWidget()
        pv = QVBoxLayout(self.panel); pv.setContentsMargins(0, 0, 0, 0)
        l1 = QLabel("Extra parameters (e.g. R, D, I):"); pv.addWidget(l1)
        self.params = ParamTable(); pv.addWidget(self.params)
        l2 = QLabel("Ra(T) segments (the elastic spectrum is divided by Ra):"); pv.addWidget(l2)
        self.segments = SegmentTable(); pv.addWidget(self.segments)
        if hint:
            h = QLabel(hint); h.setWordWrap(True); hint_style(h); pv.addWidget(h)
        v.addWidget(self.panel)

        self.combo.currentIndexChanged.connect(self._on_mode)
        self.in_const.textChanged.connect(lambda *_: self.changed.emit())
        self.params.changed.connect(self.changed)
        self.segments.changed.connect(self.changed)
        self._sync()

    def _on_mode(self, _i):
        if self.MODES[self.combo.currentIndex()] == "Segments" and not self.segments.get_segments():
            self.params.set_params({"R": 8.0, "D": 3.0, "I": 1.0, "Tb": 0.5})
            self.segments.set_segments([
                {"t_min": "0", "t_max": "Tb", "expr": "D + (R/I - D)*T/Tb"},
                {"t_min": "Tb", "t_max": "inf", "expr": "R/I"}])
        self._sync()
        self.changed.emit()

    def _sync(self):
        m = self.MODES[self.combo.currentIndex()]
        self.lbl_const.setVisible(m == "Constant"); self.in_const.setVisible(m == "Constant")
        self.panel.setVisible(m == "Segments")

    def get(self):
        m = self.MODES[self.combo.currentIndex()]
        if m == "Constant":
            return {"Mode": "Constant", "Value": parse_float(self.in_const.text(), "Ra")}
        if m == "Segments":
            return {"Mode": "Segments", "Params": self.params.get_params(),
                    "Segments": self.segments.get_segments()}
        return {"Mode": "None"}

    def set(self, red):
        red = red or {"Mode": "None"}
        m = red.get("Mode", "None")
        self.combo.blockSignals(True)
        self.combo.setCurrentIndex(self.MODES.index(m) if m in self.MODES else 0)
        self.combo.blockSignals(False)
        self.in_const.setText(fmt(red.get("Value", 1.0)))
        self.params.set_params(red.get("Params", {}))
        self.segments.set_segments(red.get("Segments", []))
        self._sync()


# ---------------------------------------------------------------------------
# dialog base
# ---------------------------------------------------------------------------
class SpectrumDialogBase(QDialog):
    TYPE = ""
    TITLE = ""
    DEFAULT_TMAX = "6.0"

    def __init__(self, parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle(f"Response Spectrum - {self.TITLE} Function Definition")
        fit_to_screen(self, 1100, 680, 880, 520)
        self._last = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh)

        self.root_layout = QVBoxLayout(self)
        self.root_layout.setSpacing(12)
        self.main_layout = QHBoxLayout()
        self.main_layout.setSpacing(18)
        self.root_layout.addLayout(self.main_layout, stretch=1)

        # ---- left (scrollable) ----
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(420)
        scroll.setMaximumWidth(480)
        holder = QWidget()
        self.left_panel = QVBoxLayout(holder)
        self.left_panel.setContentsMargins(0, 0, 8, 0)
        self.left_panel.setSpacing(12)
        scroll.setWidget(holder)
        flat_scroll(scroll, holder)
        self.main_layout.addWidget(scroll)

        form_name = QFormLayout()
        self.input_name = QLineEdit("FUNC1")
        form_name.addRow("Function Name:", self.input_name)
        self.left_panel.addLayout(form_name)
        self.input_name.textChanged.connect(self.schedule_refresh)

        self.combo_dir = QComboBox()
        self.combo_dir.addItems(["Horizontal", "Vertical"])
        self.combo_dir.setToolTip("Label used to warn about U1/U2/U3 mismatches in load cases.")
        self.combo_dir.currentTextChanged.connect(self.schedule_refresh)

        self.build_left(self.left_panel)

        grp_opts = QGroupBox("Options")
        f_opts = QFormLayout(grp_opts)
        f_opts.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.in_tmax = QLineEdit(self.DEFAULT_TMAX)
        self.in_tmax.textChanged.connect(self.schedule_refresh)
        f_opts.addRow("Plot up to T (s):", self.in_tmax)
        self.left_panel.addWidget(grp_opts)

        polish_panel(holder)
        self.left_panel.addStretch()

        # ---- right ----
        self.right_panel = QVBoxLayout()
        self.main_layout.addLayout(self.right_panel, stretch=2)

        top = QHBoxLayout()
        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setTextFormat(Qt.TextFormat.RichText)
        top.addWidget(self.lbl_status, 1)
        self.right_panel.addLayout(top)

        unit = unit_registry.acceleration_unit
        self.plot = FunctionPlot(self)
        self.plot.set_cursor_labels("T", "s", "Sa", unit)
        self.right_panel.addWidget(self.plot, stretch=1)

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
        fit_to_screen(self.values_dialog, 560, 560, 420, 360)
        self.input_name.textChanged.connect(self.plot.header_title.setText)

        # ---- buttons ----
        btn_box = QHBoxLayout()
        self.btn_ok = QPushButton("OK"); self.btn_ok.setObjectName("primary")
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self._on_ok)
        self.btn_cancel = QPushButton("Cancel"); self.btn_cancel.setObjectName("secondary")
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_export = QPushButton("Export to CSV..."); self.btn_export.setObjectName("secondary")
        self.btn_export.clicked.connect(self.export_spectrum)
        self.btn_values = QPushButton("Values..."); self.btn_values.setObjectName("secondary")
        self.btn_values.setToolTip("Show the period / elastic / design table")
        self.btn_values.clicked.connect(self._show_values)
        btn_box.addWidget(self.btn_export); btn_box.addWidget(self.btn_values); btn_box.addStretch()
        btn_box.addWidget(self.btn_ok); btn_box.addWidget(self.btn_cancel)
        self.root_layout.addLayout(btn_box)

        on_theme_changed(self._on_theme_changed)
        self.refresh()

    # ---- hooks for subclasses ----
    def build_left(self, layout):
        raise NotImplementedError

    def get_data(self):
        raise NotImplementedError

    def load_data(self, data):
        raise NotImplementedError

    def on_spectrum_built(self, spectrum):
        pass

    # ---- common helpers ----
    def common_data(self):
        """Keys shared by every new type. Subclass get_data() starts from this."""
        method, xi0 = self.corr.get()
        return {
            "type": self.TYPE,
            "name": self.input_name.text(),
            "Direction": self.combo_dir.currentText(),
            "Correction": method,
            "Xi0": xi0,
            "Reduction": self.red.get(),
        }

    def load_common(self, data):
        self.input_name.setText(data.get("name", ""))
        self.combo_dir.setCurrentText(data.get("Direction", "Horizontal"))
        self.corr.set(data.get("Correction", "None"), data.get("Xi0", 0.05))
        self.red.set(data.get("Reduction"))

    def _on_ok(self):
        if not self.input_name.text().strip():
            QMessageBox.warning(self, "Error", "Function name cannot be empty.")
            return
        self.accept()

    def set_preview(self, title):
        self.setWindowTitle(title)
        self.input_name.setReadOnly(True)
        self.btn_ok.setText("Close")
        self.btn_cancel.setVisible(False)

    def schedule_refresh(self, *_):
        self._timer.start()

    def _on_theme_changed(self, _name):
        apply_dialog_style(self)
        apply_dialog_style(self.values_dialog)

    def _show_values(self):
        self.values_dialog.show()
        self.values_dialog.raise_()

    def done(self, r):
        off_theme_changed(self._on_theme_changed)
        self._timer.stop()
        self.values_dialog.close()
        self.plot.dispose()
        super().done(r)

    # ---- refresh ----
    def _status(self, issues):
        if not issues:
            self.lbl_status.setText(f"<span style='color:{COLORS.get('success', '#3a9a5b')}'>✔ Spectrum is valid.</span>")
            return
        parts = []
        for level, msg in issues:
            col = COLORS.get("danger", "#d9534f") if level == "error" else COLORS.get("warning", "#d08a00")
            sym = "✖" if level == "error" else "⚠"
            parts.append(f"<span style='color:{col}'>{sym} {msg}</span>")
        self.lbl_status.setText("<br>".join(parts[:6]) + (f"<br>… and {len(parts) - 6} more" if len(parts) > 6 else ""))

    def refresh(self):
        self._timer.stop()
        try:
            data = self.get_data()
            sp = build_spectrum(data)
            issues = sp.validate()
            try:
                tmax = max(0.5, float(self.in_tmax.text()))
            except ValueError:
                tmax = float(self.DEFAULT_TMAX)
            T, S, info = sp.curve(tmax)
        except ExprError as exc:
            self._status([("error", str(exc)), ("warning", "The plot below still shows the last valid spectrum.")])
            self.btn_ok.setEnabled(False)
            return
        except Exception as exc:                             # never crash the dialog
            self._status([("error", f"{type(exc).__name__}: {exc}")])
            self.btn_ok.setEnabled(False)
            return

        self.btn_ok.setEnabled(not any(l == "error" for l, _ in issues))
        self._status(issues)
        self.on_spectrum_built(sp)

        conv = lambda a: unit_registry.to_display_acceleration(np.asarray(a, dtype=float) * G)
        unit = unit_registry.acceleration_unit
        design, elastic = conv(S), conv(info["elastic"])
        self._last = (data, T, elastic, design)

        direction = data.get("Direction", "Horizontal")
        color = (lambda: COLORS["accent"]) if direction == "Horizontal" else (lambda: plot_color("vertical"))
        self.plot.prepare("Period (s)", f"Spectral acceleration ({unit})")
        peak = float(np.max(design)) if len(design) else 0.0
        peak_t = float(T[int(np.argmax(design))]) if len(design) else 0.0
        self.plot.finish(T, design, title=self.input_name.text().strip() or "Response spectrum",
                         subtitle=f"{self.TITLE} · {direction}", color=color, linewidth=2.0,
                         stats=f"Peak design Sa = {peak:.4g} {unit} at T = {peak_t:.3g} s")

        self.table.setRowCount(len(T))
        for r, (t, e, d) in enumerate(zip(T, elastic, design)):
            for c, text in enumerate((f"{t:.4f}", f"{e:.5g}", f"{d:.5g}")):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(r, c, item)

    # ---- export ----
    def export_spectrum(self):
        if not self._last:
            QMessageBox.information(self, "Nothing to export", "The spectrum is not valid yet.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Response Spectrum", f"{self.input_name.text()}_spectrum.csv", "CSV Files (*.csv)")
        if not path:
            return
        data, T, elastic, design = self._last
        unit = unit_registry.acceleration_unit
        try:
            with open(path, "w", newline="") as f:
                w = csv.writer(f)
                w.writerow([f"Response Spectrum - {self.TITLE}"])
                w.writerow(["Function Name:", self.input_name.text()])
                w.writerow(["Direction:", data.get("Direction", "")])
                w.writerow(["Damping correction:", data.get("Correction", "None"), "xi0:", data.get("Xi0", "")])
                for k, v in (data.get("Params") or {}).items():
                    w.writerow([f"Param {k}:", v])
                w.writerow([])
                w.writerow(["Period (s)", f"Elastic ({unit})", f"Design ({unit})"])
                for t, e, d in zip(T, elastic, design):
                    w.writerow([f"{t:.4f}", f"{e:.6g}", f"{d:.6g}"])
            QMessageBox.information(self, "Success", f"Spectrum exported to:\n{path}")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", f"Could not write file:\n{exc}")


def parse_pairs(text):
    """Two numbers per line (tab / comma / semicolon / space separated). Non-numeric lines skipped."""
    rows = []
    for line in text.splitlines():
        parts = [p for p in re.split(r"[\s,;]+", line.strip()) if p]
        if len(parts) < 2:
            continue
        try:
            rows.append([float(parts[0]), float(parts[1])])
        except ValueError:
            continue
    return rows