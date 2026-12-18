import math
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QFormLayout, QGroupBox,
    QLabel, QLineEdit, QComboBox, QPushButton, QCheckBox, QTableWidget,
    QDoubleSpinBox, QHeaderView, QAbstractItemView, QColorDialog, QMessageBox,
    QPlainTextEdit, QFrame, QWidget,
)
from PyQt6.QtCore import Qt, QPointF, QRectF
from PyQt6.QtGui import QPainter, QColor, QPen, QBrush, QPolygonF, QFont

from core.units import unit_registry, LENGTH_SCALES
from core.properties import NonprismaticSegment, NonprismaticSection
from core.integrity_checks import is_duplicate_name
from core.nonprismatic import (
    CARDINAL_POINT_LABELS,
    LENGTH_TYPES,
    VARIATION_TYPES,
    get_cardinal_offset_from_bbox,
    is_nonprismatic_section,
    resolve_preview_segments,
    validate_nonprismatic_segments,
)
from app.ui.theme import apply_dialog_style, COLORS, section_map_palette


class _ColorSwatch(QFrame):
    """Theme-safe color swatch painted with QPainter (no inline stylesheet needed)."""

    def __init__(self, rgba=(0.0, 1.0, 0.0, 1.0), parent=None):
        super().__init__(parent)
        self.setFixedSize(64, 22)
        self._rgba = tuple(rgba)

    def set_rgba(self, rgba):
        self._rgba = tuple(rgba)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        r, g, b = [max(0, min(255, int(c * 255))) for c in self._rgba[:3]]
        p.setBrush(QBrush(QColor(r, g, b)))
        p.setPen(QPen(QColor(COLORS["border"]), 1))
        p.drawRect(0, 0, self.width() - 1, self.height() - 1)


class _NotesDialog(QDialog):
    """Simple dialog for viewing/editing section notes."""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Frame Section Notes")
        self.resize(420, 260)
        layout = QVBoxLayout(self)
        self.editor = QPlainTextEdit(text)
        layout.addWidget(self.editor, 1)
        btns = QHBoxLayout()
        btns.addStretch()
        ok_btn = QPushButton("OK")
        ok_btn.setObjectName("primary")
        ok_btn.clicked.connect(self.accept)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        btns.addWidget(ok_btn)
        btns.addWidget(cancel_btn)
        layout.addLayout(btns)

    def notes_text(self) -> str:
        return self.editor.toPlainText()


class NonprismaticCrossSectionPreview(QFrame):
    """Top-right 2-3 cross-section preview with cardinal insertion point dot."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(190, 165)
        self._section = None
        self._cardinal = 10

    def set_state(self, section, cardinal_point: int):
        self._section = section
        self._cardinal = int(cardinal_point)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = section_map_palette()
        w, h = self.width(), self.height()

        p.fillRect(0, 0, w, h, QColor(pal["bg"]))
        p.setPen(QPen(QColor(COLORS["border"]), 1))
        p.drawRect(0, 0, w - 1, h - 1)

        if self._section is None:
            p.setPen(QColor(COLORS["text_secondary"]))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, "No section")
            return

        coords = self._section.get_shape_coords()
        y_l, y_r, z_b, z_t = self._section.get_bbox_offsets()
        if not coords:
            coords = [(y_r, z_t), (-y_l, z_t), (-y_l, -z_b), (y_r, -z_b)]

        ys = [pt[0] for pt in coords]
        zs = [pt[1] for pt in coords]
        span = max(max(ys) - min(ys), max(zs) - min(zs), 1e-6)
        scale = min(w - 50, h - 44) / span
        cx_m = 0.5 * (min(ys) + max(ys))
        cz_m = 0.5 * (min(zs) + max(zs))
        cx_px, cy_px = w * 0.5, h * 0.5

        # Local 2 (up) and 3 (left) in SAP2000/ETABS cross-section view:
        # screen_x = cx_px - (y - cx_m) * scale, screen_y = cy_px - (z - cz_m) * scale
        def to_px(y, z):
            return QPointF(cx_px - (y - cx_m) * scale, cy_px - (z - cz_m) * scale)

        poly = QPolygonF([to_px(y, z) for y, z in coords])
        p.setBrush(QBrush(QColor(pal["fill"])))
        p.setPen(QPen(QColor(pal["outline"]), 1.5))
        p.drawPolygon(poly)

        # Centroid axes 2 (up, green) & 3 (left, blue)
        origin = to_px(0.0, 0.0)
        arm = 28.0
        p.setPen(QPen(QColor(pal["axis2"]), 1.8))
        p.drawLine(origin, QPointF(origin.x(), origin.y() - arm))
        p.drawText(QPointF(origin.x() - 12, origin.y() - arm + 8), "2")

        p.setPen(QPen(QColor(pal["axis3"]), 1.8))
        p.drawLine(origin, QPointF(origin.x() - arm, origin.y()))
        p.drawText(QPointF(origin.x() - arm - 12, origin.y() + 4), "3")

        # Cardinal point dot: cardinal point lies at (-ey, -ez) from centroid
        ey, ez = get_cardinal_offset_from_bbox(self._cardinal, y_l, y_r, z_b, z_t)
        dot = to_px(-ey, -ez)
        p.setBrush(QBrush(QColor("#E52525")))
        p.setPen(QPen(QColor("#990000"), 1.0))
        p.drawEllipse(dot, 4.0, 4.0)


class NonprismaticElevationPreview(QFrame):
    """1-2 (or 1-3) elevation preview showing segments aligned at cardinal point."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(135)
        self._segments = []
        self._sections_map = {}
        self._cardinal = 10
        self._current_row = -1
        self._only_current = False
        self._show_mode = "Elevation (1-2 Axes)"

    def set_state(self, segments, sections_map, cardinal: int, current_row: int, only_current: bool, show_mode: str):
        self._segments = list(segments)
        self._sections_map = sections_map
        self._cardinal = int(cardinal)
        self._current_row = int(current_row)
        self._only_current = bool(only_current)
        self._show_mode = str(show_mode)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = section_map_palette()
        w, h = self.width(), self.height()

        p.fillRect(0, 0, w, h, QColor(pal["bg"]))
        p.setPen(QPen(QColor(COLORS["border"]), 1))
        p.drawRect(0, 0, w - 1, h - 1)

        try:
            resolved = resolve_preview_segments(self._segments)
        except ValueError:
            resolved = []

        if not resolved:
            p.setPen(QColor(COLORS["text_secondary"]))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, "Add valid segments to preview")
            return

        total_len = resolved[-1]["x1"]
        is_elev = self._show_mode.startswith("Elevation")

        def sec_span(sec):
            if sec is None:
                return (-0.25, 0.25)
            y_l, y_r, z_b, z_t = sec.get_bbox_offsets()
            ey, ez = get_cardinal_offset_from_bbox(self._cardinal, y_l, y_r, z_b, z_t)
            if is_elev:
                return (-z_b + ez, z_t + ez)
            return (-y_l + ey, y_r + ey)

        polys = []
        min_v, max_v = 0.0, 0.0
        for item in resolved:
            idx = item["index"]
            if self._only_current and idx != self._current_row:
                continue
            seg = item["segment"]
            sec_i = self._sections_map.get(seg.start_section)
            sec_j = self._sections_map.get(seg.end_section)
            lo_i, hi_i = sec_span(sec_i)
            lo_j, hi_j = sec_span(sec_j)
            min_v = min(min_v, lo_i, lo_j)
            max_v = max(max_v, hi_i, hi_j)
            polys.append((idx, item["x0"], item["x1"], lo_i, hi_i, lo_j, hi_j))

        if not polys:
            p.setPen(QColor(COLORS["text_secondary"]))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, "Select a row to preview")
            return

        pad_x, pad_y = 38.0, 18.0
        x_start = polys[0][1] if self._only_current else 0.0
        x_end = polys[-1][2] if self._only_current else total_len
        x_span = max(x_end - x_start, 1e-6)
        v_span = max(max_v - min_v, 1e-6)

        sx = (w - 2.0 * pad_x) / x_span
        sy = (h - 2.0 * pad_y) / v_span
        # Keep vertical scale legible without crushing slender beams completely.
        sy = min(sy, sx * 3.5) if sx > 0 else sy
        v_mid = 0.5 * (min_v + max_v)
        cy_px = 0.5 * h

        def to_px(x_val, v_val):
            px = pad_x + (x_val - x_start) * sx
            py = cy_px - (v_val - v_mid) * sy
            return QPointF(px, py)

        # Reference cardinal axis line (v = 0)
        p.setPen(QPen(QColor(COLORS["text_secondary"]), 1.0, Qt.PenStyle.DashLine))
        p.drawLine(to_px(x_start, 0.0), to_px(x_end, 0.0))

        # Draw unselected segments first, selected segment on top in magenta
        ordered = sorted(polys, key=lambda rec: 1 if rec[0] == self._current_row else 0)
        for idx, x0, x1, lo_i, hi_i, lo_j, hi_j in ordered:
            is_curr = (idx == self._current_row)
            poly = QPolygonF([
                to_px(x0, hi_i),
                to_px(x1, hi_j),
                to_px(x1, lo_j),
                to_px(x0, lo_i),
            ])
            p.setBrush(QBrush(QColor(pal["fill"])))
            pen_col = QColor("#E000E0") if is_curr else QColor(pal["outline"])
            p.setPen(QPen(pen_col, 2.0 if is_curr else 1.2))
            p.drawPolygon(poly)

        # Local 1 (right) and 2/3 (up) axes at origin
        orig = to_px(x_start, 0.0)
        arm = 28.0
        p.setPen(QPen(QColor("#D92B2B"), 1.8))
        p.drawLine(orig, QPointF(orig.x() + arm, orig.y()))
        p.drawText(QPointF(orig.x() + arm + 3, orig.y() + 4), "1")

        p.setPen(QPen(QColor(pal["axis2"] if is_elev else pal["axis3"]), 1.8))
        p.drawLine(orig, QPointF(orig.x(), orig.y() - arm))
        p.drawText(QPointF(orig.x() + 4, orig.y() - arm + 6), "2" if is_elev else "3")


class NonprismaticSectionDialog(QDialog):
    """ETABS-style Nonprismatic Frame Section Property Data dialog."""

    def __init__(self, model, parent=None, section_data: NonprismaticSection | None = None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.model = model
        self.section_data = section_data
        self._original_name = section_data.name if (section_data and section_data.name in model.sections) else None

        self._prismatic_names = [
            name for name, sec in model.sections.items()
            if not is_nonprismatic_section(sec)
        ]
        self._l_scale = LENGTH_SCALES.get(unit_registry.length_unit_name, 1.0)
        self._l_unit = unit_registry.length_unit_name
        self._selected_color = (
            tuple(section_data.color) if (section_data and getattr(section_data, "color", None))
            else (0.0, 1.0, 0.0, 1.0)
        )
        self._notes = getattr(section_data, "notes", "") if section_data else ""

        self.setWindowTitle("Frame Section Property Data")
        self.resize(780, 650)
        self.setMinimumSize(680, 560)

        self._setup_ui()
        self._load_initial_data()
        self._refresh_previews()

    def _setup_ui(self):
        root = QVBoxLayout(self)

        # --- Top Row: General Data + Cross-Section Preview ---
        top_row = QHBoxLayout()

        gen_group = QGroupBox("General Data")
        gen_form = QFormLayout(gen_group)
        self.name_edit = QLineEdit()
        gen_form.addRow("Property Name", self.name_edit)

        color_row = QHBoxLayout()
        self.color_swatch = _ColorSwatch(self._selected_color)
        self.btn_color = QPushButton("Change...")
        self.btn_color.setObjectName("secondary")
        self.btn_color.clicked.connect(self._pick_color)
        color_row.addWidget(self.color_swatch)
        color_row.addWidget(self.btn_color)
        color_row.addStretch()
        gen_form.addRow("Display Color", color_row)

        self.btn_notes = QPushButton("Modify/Show Notes...")
        self.btn_notes.setObjectName("secondary")
        self.btn_notes.clicked.connect(self._edit_notes)
        gen_form.addRow("Notes", self.btn_notes)

        top_row.addWidget(gen_group, 3)

        self.cross_preview = NonprismaticCrossSectionPreview()
        top_row.addWidget(self.cross_preview, 2)
        root.addLayout(top_row)

        # --- Middle Row: Shape + Show Current Segment Only ---
        mid_row = QHBoxLayout()
        shape_group = QGroupBox("Shape")
        shape_form = QFormLayout(shape_group)
        self.shape_combo = QComboBox()
        self.shape_combo.addItems(["Nonprismatic"])
        self.shape_combo.setEnabled(False)
        shape_form.addRow("Section Shape", self.shape_combo)
        mid_row.addWidget(shape_group, 3)

        chk_wrap = QWidget()
        chk_lay = QHBoxLayout(chk_wrap)
        chk_lay.setContentsMargins(8, 12, 0, 0)
        self.chk_only_current = QCheckBox("Show Current Segment Only")
        self.chk_only_current.toggled.connect(self._refresh_previews)
        chk_lay.addWidget(self.chk_only_current)
        chk_lay.addStretch()
        mid_row.addWidget(chk_wrap, 2)
        root.addLayout(mid_row)

        # --- Bottom Group: Segments Preview + Table ---
        seg_group = QGroupBox("Nonprismatic Section Segments")
        seg_lay = QVBoxLayout(seg_group)

        self.elev_preview = NonprismaticElevationPreview()
        seg_lay.addWidget(self.elev_preview)

        ctrl_row = QHBoxLayout()
        ctrl_row.addWidget(QLabel("Show"))
        self.combo_show = QComboBox()
        self.combo_show.addItems(["Elevation (1-2 Axes)", "Plan (1-3 Axes)"])
        self.combo_show.currentIndexChanged.connect(self._refresh_previews)
        ctrl_row.addWidget(self.combo_show)
        ctrl_row.addSpacing(18)
        ctrl_row.addWidget(QLabel("Show Aligned at This Cardinal Point"))
        self.combo_cardinal = QComboBox()
        for cp_id in range(1, 12):
            self.combo_cardinal.addItem(CARDINAL_POINT_LABELS[cp_id], cp_id)
        self.combo_cardinal.setCurrentIndex(9)  # 10 (Centroid)
        self.combo_cardinal.currentIndexChanged.connect(self._refresh_previews)
        ctrl_row.addWidget(self.combo_cardinal, 1)
        seg_lay.addLayout(ctrl_row)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([
            "Start Section",
            "End Section",
            "Length Type",
            f"Length, {self._l_unit}",
            "EI33 Variation",
            "EI22 Variation",
        ])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        for col in range(6):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        self.table.currentCellChanged.connect(lambda *_: self._refresh_previews())
        seg_lay.addWidget(self.table, 1)

        row_btns = QHBoxLayout()
        self.btn_add_row = QPushButton("Add Segment")
        self.btn_add_row.setObjectName("secondary")
        self.btn_add_row.clicked.connect(self._add_default_row)

        self.btn_copy_row = QPushButton("Copy Current Row and Paste Append")
        self.btn_copy_row.setObjectName("secondary")
        self.btn_copy_row.clicked.connect(self._copy_current_row)

        self.btn_del_row = QPushButton("Delete Row")
        self.btn_del_row.setObjectName("danger")
        self.btn_del_row.clicked.connect(self._delete_current_row)

        self.btn_up = QPushButton("▲")
        self.btn_up.setFixedWidth(36)
        self.btn_up.clicked.connect(lambda: self._move_row(-1))
        self.btn_down = QPushButton("▼")
        self.btn_down.setFixedWidth(36)
        self.btn_down.clicked.connect(lambda: self._move_row(+1))

        row_btns.addWidget(self.btn_add_row)
        row_btns.addWidget(self.btn_copy_row)
        row_btns.addWidget(self.btn_del_row)
        row_btns.addStretch()
        row_btns.addWidget(self.btn_up)
        row_btns.addWidget(self.btn_down)
        seg_lay.addLayout(row_btns)

        root.addWidget(seg_group, 1)

        # --- Footer OK / Cancel ---
        footer = QHBoxLayout()
        footer.addStretch()
        self.btn_ok = QPushButton("OK")
        self.btn_ok.setObjectName("primary")
        self.btn_ok.clicked.connect(self._on_ok)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self.reject)
        footer.addWidget(self.btn_ok)
        footer.addWidget(self.btn_cancel)
        root.addLayout(footer)

    def _load_initial_data(self):
        if self.section_data is not None:
            self.name_edit.setText(self.section_data.name)
            for seg in self.section_data.segments:
                self._append_row(seg)
        else:
            idx = 1
            while f"FSec{idx}" in self.model.sections:
                idx += 1
            self.name_edit.setText(f"FSec{idx}")
            self._add_default_row()

        if self.table.rowCount() > 0:
            self.table.selectRow(0)

    def _pick_color(self):
        r, g, b = [max(0, min(255, int(c * 255))) for c in self._selected_color[:3]]
        col = QColorDialog.getColor(QColor(r, g, b), self, "Select Display Color")
        if col.isValid():
            self._selected_color = (col.redF(), col.greenF(), col.blueF(), 1.0)
            self.color_swatch.set_rgba(self._selected_color)

    def _edit_notes(self):
        dlg = _NotesDialog(self._notes, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._notes = dlg.notes_text()

    def _make_section_combo(self, selected: str) -> QComboBox:
        cb = QComboBox()
        cb.addItems(self._prismatic_names)
        idx = cb.findText(selected)
        if idx >= 0:
            cb.setCurrentIndex(idx)
        cb.currentIndexChanged.connect(self._refresh_previews)
        return cb

    def _make_choice_combo(self, items, selected: str) -> QComboBox:
        cb = QComboBox()
        cb.addItems(list(items))
        idx = cb.findText(selected)
        if idx >= 0:
            cb.setCurrentIndex(idx)
        cb.currentIndexChanged.connect(self._refresh_previews)
        return cb

    def _append_row(self, seg: NonprismaticSegment):
        row = self.table.rowCount()
        self.table.insertRow(row)

        cb_start = self._make_section_combo(seg.start_section)
        cb_end = self._make_section_combo(seg.end_section)
        cb_ltype = self._make_choice_combo(LENGTH_TYPES, seg.length_type)

        spin_len = QDoubleSpinBox()
        spin_len.setDecimals(4)
        spin_len.setRange(0.0001, 1e6)
        disp_len = seg.length * self._l_scale if seg.length_type == "Absolute" else seg.length
        spin_len.setValue(disp_len if disp_len > 0 else 1.0)

        def _on_ltype_changed(new_type, s=spin_len):
            self._refresh_previews()

        cb_ltype.currentTextChanged.connect(_on_ltype_changed)
        spin_len.valueChanged.connect(self._refresh_previews)

        cb_ei33 = self._make_choice_combo(VARIATION_TYPES, seg.ei33_variation)
        cb_ei33.setToolTip("Depth-driven bending (maps to OpenCivil internal I22)")
        cb_ei22 = self._make_choice_combo(VARIATION_TYPES, seg.ei22_variation)
        cb_ei22.setToolTip("Width-driven bending (maps to OpenCivil internal I33)")

        for col, w in enumerate((cb_start, cb_end, cb_ltype, spin_len, cb_ei33, cb_ei22)):
            self.table.setCellWidget(row, col, w)

    def _add_default_row(self):
        default_sec = self._prismatic_names[0] if self._prismatic_names else ""
        if self.table.rowCount() > 0:
            prev = self._read_row(self.table.rowCount() - 1)
            default_sec = prev.end_section or default_sec
        seg = NonprismaticSegment(
            start_section=default_sec,
            end_section=default_sec,
            length=1.0,
            length_type="Proportional" if self.table.rowCount() == 0 else "Absolute",
            ei33_variation="Linear",
            ei22_variation="Linear",
        )
        self._append_row(seg)
        self.table.selectRow(self.table.rowCount() - 1)
        self._refresh_previews()

    def _read_row(self, row: int) -> NonprismaticSegment:
        cb_start = self.table.cellWidget(row, 0)
        cb_end = self.table.cellWidget(row, 1)
        cb_ltype = self.table.cellWidget(row, 2)
        spin_len = self.table.cellWidget(row, 3)
        cb_ei33 = self.table.cellWidget(row, 4)
        cb_ei22 = self.table.cellWidget(row, 5)

        ltype = cb_ltype.currentText() if cb_ltype else "Absolute"
        raw_val = spin_len.value() if spin_len else 1.0
        length_si = (raw_val / self._l_scale) if ltype == "Absolute" else raw_val

        return NonprismaticSegment(
            start_section=cb_start.currentText() if cb_start else "",
            end_section=cb_end.currentText() if cb_end else "",
            length=float(length_si),
            length_type=ltype,
            ei33_variation=cb_ei33.currentText() if cb_ei33 else "Linear",
            ei22_variation=cb_ei22.currentText() if cb_ei22 else "Linear",
        )

    def _read_all_segments(self) -> list[NonprismaticSegment]:
        return [self._read_row(r) for r in range(self.table.rowCount())]

    def _copy_current_row(self):
        row = self.table.currentRow()
        if row < 0 and self.table.rowCount() > 0:
            row = self.table.rowCount() - 1
        if row < 0:
            return
        seg = self._read_row(row)
        self._append_row(seg)
        self.table.selectRow(self.table.rowCount() - 1)
        self._refresh_previews()

    def _delete_current_row(self):
        row = self.table.currentRow()
        if row < 0 or self.table.rowCount() <= 1:
            if self.table.rowCount() <= 1:
                QMessageBox.information(self, "Segment Required", "At least one segment is required.")
            return
        self.table.removeRow(row)
        self.table.selectRow(min(row, self.table.rowCount() - 1))
        self._refresh_previews()

    def _move_row(self, delta: int):
        row = self.table.currentRow()
        target = row + delta
        if row < 0 or target < 0 or target >= self.table.rowCount():
            return
        segs = self._read_all_segments()
        segs[row], segs[target] = segs[target], segs[row]
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for seg in segs:
            self._append_row(seg)
        self.table.blockSignals(False)
        self.table.selectRow(target)
        self._refresh_previews()

    def _refresh_previews(self):
        segs = self._read_all_segments()
        row = self.table.currentRow()
        if row < 0 and segs:
            row = 0
        cardinal = self.combo_cardinal.currentData() or 10
        start_sec = self.model.sections.get(segs[row].start_section) if (0 <= row < len(segs)) else None
        self.cross_preview.set_state(start_sec, cardinal)
        self.elev_preview.set_state(
            segs,
            self.model.sections,
            cardinal,
            row,
            self.chk_only_current.isChecked(),
            self.combo_show.currentText(),
        )

    def _on_ok(self):
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Missing Name", "Please enter a Property Name.")
            return
        if is_duplicate_name(name, self.model.sections, self._original_name):
            QMessageBox.warning(
                self,
                "Duplicate Name",
                f"A frame section named '{name}' already exists.",
            )
            return

        segs = self._read_all_segments()
        try:
            mat_name = validate_nonprismatic_segments(segs, self.model.sections, self_name=self._original_name)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Nonprismatic Segments", str(exc))
            return

        mat = self.model.materials.get(mat_name)
        sec = NonprismaticSection(
            name=name,
            material=mat,
            segments=segs,
            color=self._selected_color,
            notes=self._notes,
            sections_map=self.model.sections,
        )

        # Preserve modifiers when editing an existing nonprismatic section.
        if self.section_data is not None and getattr(self.section_data, "modifiers", None):
            sec.modifiers = dict(self.section_data.modifiers)

        if self._original_name and self._original_name != name and self._original_name in self.model.sections:
            del self.model.sections[self._original_name]

        self.model.add_section(sec)
        if self._original_name:
            for el in self.model.elements.values():
                if getattr(el, "section", None) is not None and el.section.name == self._original_name:
                    el.section = sec

        self.result_section = sec
        self.accept()
