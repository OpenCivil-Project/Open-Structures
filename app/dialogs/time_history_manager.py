"""Time history function library with lightweight record previews."""

from copy import deepcopy
import math
import os

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout, QHeaderView,
                             QLabel, QMessageBox, QPushButton, QStyledItemDelegate,
                             QTableWidget, QTableWidgetItem, QVBoxLayout)

from app.dialogs.time_history_function_dialog import TimeHistoryFunctionDialog
from app.ui.theme import (COLORS, apply_dialog_style, off_theme_changed,
                          on_theme_changed)


WAVEFORM_ROLE = Qt.ItemDataRole.UserRole + 1
WAVEFORM_META_ROLE = Qt.ItemDataRole.UserRole + 2


def _function_badge(data: dict) -> str:
    d = data or {}
    ftype = str(d.get("type", "FromFile"))
    params = d.get("params") or {}
    if ftype == "Pulse":
        shape = d.get("pulse_shape") or params.get("pulse_shape")
        return f"{shape} Pulse" if shape else "Pulse"
    if ftype == "RampHold":
        return "Ramp / Step"
    if ftype == "Sine":
        wave = d.get("wave") or params.get("wave") or "Sine"
        return f"{wave} Wave"
    if ftype == "UserPoints":
        return "User Points"
    return "Record"


def record_preview(data, buckets=240):
    """Return display-only extrema without discarding brief acceleration peaks."""
    try:
        values = np.asarray(data.get("values", []), dtype=float).reshape(-1)
    except (TypeError, ValueError):
        values = np.array([], dtype=float)
    if not len(values) or not np.isfinite(values).all():
        return (), 0, None
    pga = float(np.max(np.abs(values)))
    if len(values) <= buckets:
        extrema = tuple((float(v), float(v)) for v in values)
    else:
        edges = np.linspace(0, len(values), buckets + 1, dtype=int)
        extrema = tuple((float(values[a:b].min()), float(values[a:b].max()))
                        for a, b in zip(edges[:-1], edges[1:]))
    return extrema, len(values), pga


class WaveformDelegate(QStyledItemDelegate):
    """Paint cached min/max buckets; a table row never owns a plot canvas."""

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        extrema, _count, pga = index.data(WAVEFORM_ROLE) or ((), 0, None)
        if not extrema:
            return
        outer = option.rect.adjusted(10, 7, -10, -7)
        plot_rect = outer.adjusted(4, 6, -4, -6)
        if plot_rect.width() <= 4 or plot_rect.height() <= 4:
            return

        v_min = min(0.0, min(low for low, _ in extrema))
        v_max = max(0.0, max(high for _, high in extrema))
        span = v_max - v_min

        def map_y(v: float) -> float:
            if span <= 1e-15:
                return float(plot_rect.center().y())
            return float(plot_rect.bottom()) - ((v - v_min) / span) * float(plot_rect.height())

        painter.save()
        painter.setClipRect(outer)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        y0 = map_y(0.0)
        zero_pen = QPen(QColor(COLORS["border"]), 1.0, Qt.PenStyle.DashLine)
        painter.setPen(zero_pen)
        painter.drawLine(QPointF(plot_rect.left(), y0), QPointF(plot_rect.right(), y0))

        denominator = max(1, len(extrema) - 1)
        xs = [plot_rect.left() + plot_rect.width() * i / denominator for i in range(len(extrema))]
        mids = [QPointF(xs[i], map_y(0.5 * (low + high))) for i, (low, high) in enumerate(extrema)]

        accent = QColor(COLORS["accent"])
        if len(mids) >= 2:
            fill_color = QColor(accent)
            fill_color.setAlpha(38)
            poly = QPolygonF()
            poly.append(QPointF(xs[0], y0))
            for pt in mids:
                poly.append(pt)
            poly.append(QPointF(xs[-1], y0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(fill_color))
            painter.drawPolygon(poly)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        bucket_pen = QPen(accent, 1.0)
        curve_pen = QPen(accent, 1.8)
        curve_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        curve_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)

        has_buckets = any(low != high for low, high in extrema)
        if has_buckets:
            painter.setPen(bucket_pen)
            for i, (low, high) in enumerate(extrema):
                if low != high:
                    painter.drawLine(QPointF(xs[i], map_y(low)), QPointF(xs[i], map_y(high)))

        painter.setPen(curve_pen)
        if len(mids) == 1:
            painter.drawPoint(mids[0])
        else:
            painter.drawPolyline(QPolygonF(mids))

        badge = index.data(WAVEFORM_META_ROLE)
        if badge and outer.width() > 180:
            font = QFont(painter.font())
            font.setPointSize(max(7, font.pointSize() - 1))
            painter.setFont(font)
            badge_color = QColor(COLORS.get("text_secondary", COLORS["border"]))
            badge_color.setAlpha(185)
            painter.setPen(badge_color)
            painter.drawText(
                QRectF(outer.left(), outer.top(), outer.width() - 4, 16),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop,
                str(badge),
            )
        painter.restore()


class TimeHistoryManagerDialog(QDialog):
    """Define reusable accelerograms; only OK applies library edits."""

    def __init__(self, model, parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.model = model
        self._draft_functions = dict(getattr(model, "th_functions", {}))
        # Origins keep references attached to the same function through renames.
        self._origins = {name: name for name in self._draft_functions}
        self.setWindowTitle("Define Time History Functions")
        self.resize(1100, 560)
        self.setMinimumSize(760, 380)

        layout = QVBoxLayout(self)
        actions = QHBoxLayout()
        self.btn_add = QPushButton("Add Function...")
        self.btn_add.clicked.connect(self.add_function)
        self.btn_mod = QPushButton("Modify/Show...")
        self.btn_mod.clicked.connect(self.modify_function)
        self.btn_del = QPushButton("Delete")
        self.btn_del.setObjectName("danger")
        self.btn_del.clicked.connect(self.delete_function)
        self.btn_spectrum = QPushButton("Response Spectrum...")
        self.btn_spectrum.setObjectName("secondary")
        self.btn_spectrum.setToolTip("Compute elastic response spectrum Sa(T) from the selected ground motion.")
        self.btn_spectrum.clicked.connect(self.open_response_spectrum)
        actions.addWidget(self.btn_add)
        actions.addWidget(self.btn_mod)
        actions.addWidget(self.btn_del)
        actions.addWidget(self.btn_spectrum)
        actions.addStretch()
        layout.addLayout(actions)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([
            "Function", "Function waveform", "Time step (s)", "Duration (s)",
            "PGA",
        ])
        self.table.horizontalHeaderItem(1).setToolTip(
            "Preview fitted to each function's full amplitude range with zero baseline."
        )
        self.table.horizontalHeaderItem(4).setToolTip(
            "Peak absolute value (PGA for ground acceleration, peak factor for dynamic load functions)."
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(72)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column in (2, 3, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(0, 230)
        self.waveform_delegate = WaveformDelegate(self.table)
        self.table.setItemDelegateForColumn(1, self.waveform_delegate)
        self.table.itemSelectionChanged.connect(self._update_actions)
        self.table.itemDoubleClicked.connect(lambda _item: self.modify_function())
        layout.addWidget(self.table, 1)

        self.lbl_empty = QLabel(
            "No time history functions defined. Click 'Add Function...' to create a dynamic pulse, "
            "ramp, sine wave, user curve, or import a record."
        )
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
        self.btn_spectrum.setEnabled(bool(self._draft_functions))
        count = len(self._draft_functions)
        self.lbl_status.setText(f"{count} function{'s' if count != 1 else ''}"
                                + (f" · {len(selected)} selected" if selected else ""))

    def open_response_spectrum(self):
        from app.dialogs.ground_motion_spectrum_dialog import GroundMotionSpectrumDialog
        selected = self.selected_names()
        initial = selected[0] if selected else None
        dlg = GroundMotionSpectrumDialog(
            self.model, self,
            initial_function=initial,
            th_functions=self._draft_functions,
        )
        dlg.exec()

    def refresh_list(self, select_names=None):
        """Rebuild cached previews and retain selection after edits/deletions."""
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
            preview = record_preview(data)
            _extrema, count, pga = preview
            waveform = QTableWidgetItem("" if count else "No cached data")
            waveform.setData(WAVEFORM_ROLE, preview)
            waveform.setData(WAVEFORM_META_ROLE, _function_badge(data))
            path = data.get("file_path", "")
            waveform.setToolTip(f"{count:,} samples" + (f"\n{os.path.basename(path)}" if path else ""))
            self.table.setItem(row, 1, waveform)
            try:
                dt = float(data.get("dt", 0.005))
                valid_dt = math.isfinite(dt) and dt > 0
            except (ValueError, TypeError):
                dt, valid_dt = 0.0, False
            texts = [f"{dt:.6g}" if valid_dt else "—",
                     f"{(count - 1) * dt:.3f}" if count and valid_dt else "—",
                     f"{pga:.5g}" if pga is not None else "—"]
            for column, text in enumerate(texts, start=2):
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

    def add_function(self):
        idx = 1
        while f"THFUNC{idx}" in self._draft_functions:
            idx += 1
        dlg = TimeHistoryFunctionDialog(parent=self)
        dlg.input_name.setText(f"THFUNC{idx}")
        if dlg.exec():
            data = dlg.get_data()
            name = data["name"]
            if name in self._draft_functions:
                QMessageBox.warning(self, "Function Name", f"Function '{name}' already exists.")
                return
            self._draft_functions[name] = data
            self._origins[name] = None
            self.refresh_list([name])

    def modify_function(self):
        selected = self.selected_names()
        if len(selected) != 1:
            return
        name = selected[0]
        dlg = TimeHistoryFunctionDialog(parent=self)
        dlg.populate(deepcopy(self._draft_functions[name]))
        if dlg.exec():
            data = dict(self._draft_functions[name])
            data.update(dlg.get_data())
            new_name = data["name"]
            if new_name != name and new_name in self._draft_functions:
                QMessageBox.warning(self, "Function Name", f"Function '{new_name}' already exists.")
                return
            origin = self._origins.pop(name)
            # Replace at the same position so editing does not reorder the library.
            self._draft_functions = {
                (new_name if key == name else key): (data if key == name else value)
                for key, value in self._draft_functions.items()
            }
            self._origins[new_name] = origin
            self.refresh_list([new_name])

    def _referencing_cases(self, name):
        origin = self._origins.get(name)
        if origin is None:
            return []
        used = []
        for case_name, case in getattr(self.model, "load_cases", {}).items():
            for attr in ("ltha_loads", "th_loads", "th_pattern_loads"):
                if any(len(load) >= 2 and load[1] == origin for load in getattr(case, attr, []) or []):
                    used.append(case_name)
                    break
        return used

    def delete_function(self):
        selected = self.selected_names()
        if not selected:
            return
        references = [(name, self._referencing_cases(name)) for name in selected]
        used = [(name, cases) for name, cases in references if cases]
        if used:
            detail = "\n".join(f"{name}: {', '.join(cases)}" for name, cases in used)
            QMessageBox.warning(self, "Functions in Use",
                                "Change the function assignments in these load cases before deleting:\n\n" + detail)
            return
        prompt = (f"Delete function '{selected[0]}'?" if len(selected) == 1
                  else f"Delete {len(selected)} selected functions?")
        reply = QMessageBox.question(self, "Delete Functions", prompt,
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            for name in selected:
                del self._draft_functions[name]
                del self._origins[name]
            self.refresh_list()

    def accept(self):
        renames = {origin: name for name, origin in self._origins.items()
                   if origin is not None and origin != name}
        updates = []
        for case in getattr(self.model, "load_cases", {}).values():
            for attr in ("ltha_loads", "th_loads", "th_pattern_loads"):
                loads = getattr(case, attr, None)
                if not loads:
                    continue
                if any(len(load) >= 2 and load[1] in renames for load in loads):
                    replaced = []
                    for load in loads:
                        if len(load) >= 2 and load[1] in renames:
                            values = list(load)
                            values[1] = renames[load[1]]
                            replaced.append(tuple(values) if isinstance(load, tuple) else values)
                        else:
                            replaced.append(load)
                    updates.append((case, attr, loads, replaced))
        functions = getattr(self.model, "th_functions", None)
        if functions is None:
            self.model.th_functions = dict(self._draft_functions)
        else:
            functions.clear()
            functions.update(self._draft_functions)
        for case, attr, loads, replaced in updates:
            if isinstance(loads, list):
                loads[:] = replaced
            else:
                setattr(case, attr, replaced)
        super().accept()
