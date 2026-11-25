"""Response spectrum function library with lightweight curve previews."""

from copy import deepcopy

import numpy as np
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QHBoxLayout,
                             QHeaderView, QLabel, QMessageBox, QPushButton,
                             QStyledItemDelegate, QTableWidget, QTableWidgetItem,
                             QVBoxLayout)

from core.spectrum.expr import ExprError
from core.spectrum.spectra import G, TSCSpectrum, build_spectrum
from core.units import unit_registry
from app.dialogs.spectrum_registry import ADD_TYPES, function_type, make_dialog
from app.ui.theme import (COLORS, apply_dialog_style, off_theme_changed,
                          on_theme_changed, plot_color)

CURVE_ROLE = Qt.ItemDataRole.UserRole + 1


# ----------------------------------------------------------------------
# Preview data
# ----------------------------------------------------------------------
def spectrum_curve(data):
    """Return (periods, design Sa in g) for any stored function, or None.

    Uses the same build_spectrum() factory as the RSA engine, so the preview
    is exactly what the solver will see (TSC-2018, General and Arbitrary).
    """
    try:
        spec = build_spectrum(data)
        periods, accels, _info = spec.curve()
        periods = np.asarray(periods, float)
        if isinstance(spec, TSCSpectrum) and spec.interp == "Exact":
            dense = np.arange(0.0, periods[-1] + 1e-9, 0.02)
            periods = np.unique(np.round(np.concatenate([periods, dense]), 6))
            accels = [spec.design_sa(float(t)) for t in periods]
        return periods, np.asarray(accels, float)
    except (ExprError, KeyError, TypeError, ValueError, IndexError):
        return None


PREVIEW_T_MAX = None    # s; None = whole curve. Set e.g. 4.0 to zoom the row previews on the short periods


def curve_preview(data, max_points=600):
    """Display-only (periods, accels, visible_peak, true_peak, direction) tuple, or () when there is no curve."""
    curve = spectrum_curve(data)
    if curve is None:
        return ()
    t, sa = curve
    keep = np.isfinite(t) & np.isfinite(sa)
    t, sa = t[keep], sa[keep]
    if len(t) < 2:
        return ()
    true_peak = float(sa.max())
    if PREVIEW_T_MAX is not None:
        shown = t <= PREVIEW_T_MAX
        if shown.sum() >= 2:
            t, sa = t[shown], sa[shown]
    if len(t) > max_points:
        idx = np.unique(np.linspace(0, len(t) - 1, max_points).astype(int))
        t, sa = t[idx], sa[idx]
    return (tuple(float(v) for v in t), tuple(float(v) for v in sa),
            float(max(sa)), true_peak, (data or {}).get("Direction", "Horizontal"))


class SpectrumDelegate(QStyledItemDelegate):
    """Paint the cached curve; a table row never owns a plot canvas."""

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        preview = index.data(CURVE_ROLE)
        if not preview:
            return
        periods, accels, peak, _true_peak, direction = preview
        t0, t1 = periods[0], periods[-1]
        if peak <= 0 or t1 <= t0:
            return
        rect = option.rect.adjusted(10, 10, -10, -9)
        color = QColor(COLORS["accent"] if direction == "Horizontal" else plot_color("vertical"))
        painter.save()
        painter.setClipRect(option.rect.adjusted(2, 2, -2, -2))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(COLORS["border"]), 0.8))
        painter.drawLine(QPointF(rect.left(), rect.bottom()),
                         QPointF(rect.right(), rect.bottom()))
        points = [QPointF(rect.left() + rect.width() * (t - t0) / (t1 - t0),
                          rect.bottom() - rect.height() * 0.98 * sa / peak)
                  for t, sa in zip(periods, accels)]
        # soft fill under the curve, then the line, then a dot on the peak
        area = QPainterPath(QPointF(points[0].x(), rect.bottom()))
        for point in points:
            area.lineTo(point)
        area.lineTo(QPointF(points[-1].x(), rect.bottom()))
        area.closeSubpath()
        fill = QColor(color)
        fill.setAlpha(40)
        painter.fillPath(area, fill)
        painter.setPen(QPen(color, 1.4))
        for a, b in zip(points, points[1:]):
            painter.drawLine(a, b)
        top = min(points, key=lambda q: q.y())
        painter.setBrush(color)
        painter.drawEllipse(top, 2.5, 2.5)
        painter.restore()


# ----------------------------------------------------------------------
class ResponseSpectrumManagerDialog(QDialog):
    """Define reusable response spectra; only OK applies library edits."""

    def __init__(self, model, parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.model = model

        if not hasattr(self.model, 'functions'):
            self.model.functions = {}

        self._draft_functions = deepcopy(dict(self.model.functions))
        self._preview_cache = {}

        self.setWindowTitle("Define Response Spectrum Functions")
        self.resize(1100, 560)
        self.setMinimumSize(760, 380)

        layout = QVBoxLayout(self)
        actions = QHBoxLayout()
        self.combo_type = QComboBox()
        self.combo_type.addItems(ADD_TYPES)
        tips = ("Turkish Seismic Code TBDY-2018 (Ss, S1, site class, R/D/I)",
                "Code-family template: formulas are fixed, you enter the parameters",
                "Fully user-defined: expressions in T, or a (T, Sa) table")
        for i, tip in enumerate(tips[:self.combo_type.count()]):
            self.combo_type.setItemData(i, tip, Qt.ItemDataRole.ToolTipRole)
        self.btn_add = QPushButton("Add Function...")
        self.btn_add.clicked.connect(self.add_function)
        self.btn_mod = QPushButton("Modify/Show...")
        self.btn_mod.clicked.connect(self.modify_function)
        self.btn_del = QPushButton("Delete")
        self.btn_del.setObjectName("danger")
        self.btn_del.clicked.connect(self.delete_function)
        actions.addWidget(QLabel("Type:"))
        actions.addWidget(self.combo_type)
        actions.addWidget(self.btn_add)
        actions.addWidget(self.btn_mod)
        actions.addWidget(self.btn_del)
        actions.addStretch()
        layout.addLayout(actions)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([
            "Function", "Type", "Design spectrum",
            f"Peak Sa ({unit_registry.acceleration_unit})", "Periods shown (s)",
        ])
        self.table.horizontalHeaderItem(2).setToolTip(
            "Design spectrum (after reduction), each preview fitted to its own peak."
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(62)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for column in (3, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(0, 230)
        self.spectrum_delegate = SpectrumDelegate(self.table)
        self.table.setItemDelegateForColumn(2, self.spectrum_delegate)
        self.table.itemSelectionChanged.connect(self._update_actions)
        self.table.itemDoubleClicked.connect(lambda _item: self.modify_function())
        layout.addWidget(self.table, 1)

        self.lbl_empty = QLabel("No response spectrum functions. Add a function to define a spectrum.")
        self.lbl_empty.setWordWrap(True)
        layout.addWidget(self.lbl_empty)
        footer = QHBoxLayout()
        self.lbl_status = QLabel()
        footer.addWidget(self.lbl_status)
        footer.addStretch()
        self.btn_ok = QPushButton("OK")
        self.btn_ok.setObjectName("primary")
        self.btn_ok.clicked.connect(self.accept)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setObjectName("secondary")
        self.btn_cancel.clicked.connect(self.reject)
        footer.addWidget(self.btn_ok)
        footer.addWidget(self.btn_cancel)
        layout.addLayout(footer)

        self.refresh_list()
        on_theme_changed(self._on_theme_changed)

    # ------------------------------------------------------------------
    def _on_theme_changed(self, _name):
        apply_dialog_style(self)
        self.table.viewport().update()

    def done(self, result):
        off_theme_changed(self._on_theme_changed)
        super().done(result)

    def selected_names(self):
        return [self.table.item(index.row(), 0).data(Qt.ItemDataRole.UserRole)
                for index in self.table.selectionModel().selectedRows()]

    def _update_actions(self):
        selected = self.selected_names()
        self.btn_mod.setEnabled(len(selected) == 1)
        self.btn_del.setEnabled(bool(selected))
        count = len(self._draft_functions)
        self.lbl_status.setText(f"{count} function{'s' if count != 1 else ''}"
                                + (f" · {len(selected)} selected" if selected else ""))

    def _preview_for(self, name):
        if name not in self._preview_cache:
            self._preview_cache[name] = curve_preview(self._draft_functions[name])
        return self._preview_cache[name]

    def refresh_list(self, select_names=None):
        """Rebuild previews and retain selection after edits/deletions."""
        selected = set(self.selected_names() if select_names is None else select_names)
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for name, data in self._draft_functions.items():
            row = self.table.rowCount()
            self.table.insertRow(row)
            name_item = QTableWidgetItem(name)
            name_item.setData(Qt.ItemDataRole.UserRole, name)
            name_item.setToolTip(name)
            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, QTableWidgetItem(function_type(data)))

            preview = self._preview_for(name)
            curve = QTableWidgetItem("" if preview else "No preview")
            curve.setData(CURVE_ROLE, preview)
            self.table.setItem(row, 2, curve)

            if preview:
                periods, _accels, _vis_peak, peak, _direction = preview
                peak_disp = float(unit_registry.to_display_acceleration(np.asarray(peak * G)))
                texts = [f"{peak_disp:.4g}", f"{periods[0]:.3g} – {periods[-1]:.3g}"]
                curve.setToolTip(f"{len(periods)} points shown · {preview[4]}")
            else:
                texts = ["—", "—"]
            for column, text in enumerate(texts, start=3):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(row, column, item)

            if name in selected:
                for column in range(self.table.columnCount()):
                    self.table.item(row, column).setSelected(True)
        if self.table.rowCount() and not self.selected_names():
            self.table.selectRow(0)
        self.table.blockSignals(False)
        self.lbl_empty.setVisible(not self._draft_functions)
        self._update_actions()

    def _cases_using(self, func_name):
        """Names of load cases that reference this function."""
        cases = getattr(self.model, 'load_cases', {}) or {}
        items = cases.items() if isinstance(cases, dict) else [(getattr(c, 'name', '?'), c) for c in cases]
        used = []
        for cname, case in items:
            if isinstance(case, dict):
                loads = case.get("rsa_loads", []) or []
                legacy = case.get("function")
            else:
                loads = getattr(case, 'rsa_loads', []) or []
                legacy = None
            hit = legacy == func_name
            for entry in loads:
                if isinstance(entry, dict):
                    hit = hit or entry.get("function") == func_name
                elif len(entry) >= 2 and entry[1] == func_name:
                    hit = True
            if hit:
                used.append(str(cname))
        return used

    # ------------------------------------------------------------------
    def add_function(self):
        """Opens the editor for the chosen type with default values."""
        ftype = self.combo_type.currentText()

        idx = 1
        while f"FUNC{idx}" in self._draft_functions:
            idx += 1
        default_name = f"FUNC{idx}"

        data = None
        while True:
            dlg = make_dialog(ftype, self, data=data, default_name=default_name)
            if not dlg.exec():
                return
            data = dlg.get_data()
            new_name = data['name'].strip()
            data['name'] = new_name
            if not new_name:
                QMessageBox.warning(self, "Function Name", "Function name cannot be empty.")
                continue
            if new_name in self._draft_functions:
                QMessageBox.warning(self, "Function Name",
                                    f"Function '{new_name}' already exists.\nChoose another name.")
                continue
            break

        self._draft_functions[new_name] = data
        self._preview_cache.pop(new_name, None)
        self.refresh_list([new_name])

    def modify_function(self):
        """Opens the editor with existing values."""
        selected = self.selected_names()
        if len(selected) != 1:
            return
        func_name = selected[0]
        data = deepcopy(self._draft_functions[func_name])
        ftype = function_type(data)

        while True:
            dlg = make_dialog(ftype, self, data=data)
            if not dlg.exec():
                return
            new_data = dlg.get_data()
            new_name = new_data['name'].strip()
            new_data['name'] = new_name
            data = new_data                                    # keep the edits if we have to reopen
            if not new_name:
                QMessageBox.warning(self, "Function Name", "Function name cannot be empty.")
                continue
            if new_name != func_name:
                if new_name in self._draft_functions:
                    QMessageBox.warning(self, "Function Name",
                                        f"Function '{new_name}' already exists.\nChoose another name.")
                    continue
                used = self._cases_using(func_name)
                if used:
                    QMessageBox.warning(
                        self, "Cannot Rename",
                        f"'{func_name}' is used by these load cases:\n\n  " + "\n  ".join(used) +
                        "\n\nChange those load cases first, or keep the name.")
                    data['name'] = func_name
                    continue
            break

        # Replace at the same position so editing does not reorder the library.
        self._draft_functions = {
            (new_name if key == func_name else key): (new_data if key == func_name else value)
            for key, value in self._draft_functions.items()
        }
        self._preview_cache.pop(func_name, None)
        self._preview_cache.pop(new_name, None)
        self.refresh_list([new_name])

    def delete_function(self):
        selected = self.selected_names()
        if not selected:
            return
        used = [(name, self._cases_using(name)) for name in selected]
        used = [(name, cases) for name, cases in used if cases]
        if used:
            detail = "\n".join(f"{name}: {', '.join(cases)}" for name, cases in used)
            QMessageBox.warning(self, "Functions in Use",
                                "Remove these functions from the load cases before deleting:\n\n" + detail)
            return
        prompt = (f"Delete function '{selected[0]}'?" if len(selected) == 1
                  else f"Delete {len(selected)} selected functions?")
        reply = QMessageBox.question(self, "Delete Functions", prompt,
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            for name in selected:
                del self._draft_functions[name]
                self._preview_cache.pop(name, None)
            self.refresh_list()

    def accept(self):
        # Edit in place: other code may hold a reference to model.functions.
        self.model.functions.clear()
        self.model.functions.update(self._draft_functions)
        super().accept()