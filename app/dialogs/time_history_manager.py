"""Time history function library with lightweight record previews."""

from copy import deepcopy
import math
import os

import numpy as np
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout, QHeaderView,
                             QLabel, QMessageBox, QPushButton, QStyledItemDelegate,
                             QTableWidget, QTableWidgetItem, QVBoxLayout)

from app.dialogs.time_history_function_dialog import TimeHistoryFunctionDialog
from app.ui.theme import (COLORS, apply_dialog_style, off_theme_changed,
                          on_theme_changed)


WAVEFORM_ROLE = Qt.ItemDataRole.UserRole + 1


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
        rect = option.rect.adjusted(10, 9, -10, -9)
        painter.save()
        painter.setClipRect(rect)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        mid_y = rect.center().y()
        painter.setPen(QPen(QColor(COLORS["border"]), 0.8))
        painter.drawLine(QPointF(rect.left(), mid_y), QPointF(rect.right(), mid_y))
        painter.setPen(QPen(QColor(COLORS["accent"]), 1.0))
        scale = (rect.height() / 2.0) / pga if pga else 0.0
        previous = None
        denominator = max(1, len(extrema) - 1)
        for i, (low, high) in enumerate(extrema):
            x = rect.left() + rect.width() * i / denominator
            bottom = QPointF(x, mid_y - low * scale)
            top = QPointF(x, mid_y - high * scale)
            if low != high:
                painter.drawLine(bottom, top)
            center = QPointF(x, mid_y - (low + high) * 0.5 * scale)
            if previous is not None:
                painter.drawLine(previous, center)
            else:
                painter.drawPoint(center)
            previous = center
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
            "Function", "Acceleration record", "Time step (s)", "Duration (s)",
            "PGA",
        ])
        self.table.horizontalHeaderItem(1).setToolTip(
            "Each preview is fitted to its record's peak acceleration."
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
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column in (2, 3, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(0, 230)
        self.waveform_delegate = WaveformDelegate(self.table)
        self.table.setItemDelegateForColumn(1, self.waveform_delegate)
        self.table.itemSelectionChanged.connect(self._update_actions)
        self.table.itemDoubleClicked.connect(lambda _item: self.modify_function())
        layout.addWidget(self.table, 1)

        self.lbl_empty = QLabel("No time history functions. Add a function to import an acceleration record.")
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
        return [case_name for case_name, case in getattr(self.model, "load_cases", {}).items()
                if any(len(load) >= 2 and load[1] == origin
                       for load in getattr(case, "ltha_loads", []))]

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
            loads = getattr(case, "ltha_loads", [])
            if any(len(load) >= 2 and load[1] in renames for load in loads):
                replaced = []
                for load in loads:
                    if len(load) >= 2 and load[1] in renames:
                        values = list(load)
                        values[1] = renames[load[1]]
                        replaced.append(tuple(values) if isinstance(load, tuple) else values)
                    else:
                        replaced.append(load)
                updates.append((case, loads, replaced))
        functions = getattr(self.model, "th_functions", None)
        if functions is None:
            self.model.th_functions = dict(self._draft_functions)
        else:
            functions.clear()
            functions.update(self._draft_functions)
        for case, loads, replaced in updates:
            if isinstance(loads, list):
                loads[:] = replaced
            else:
                case.ltha_loads = replaced
        super().accept()
