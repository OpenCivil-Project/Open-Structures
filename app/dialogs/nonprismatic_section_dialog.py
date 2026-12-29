from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QGroupBox,
    QLabel, QLineEdit, QComboBox, QPushButton, QCheckBox, QTableWidget,
    QDoubleSpinBox, QHeaderView, QAbstractItemView, QColorDialog, QMessageBox,
    QPlainTextEdit, QFrame,
)
from PyQt6.QtCore import Qt, QPointF, QRectF
from PyQt6.QtGui import QPainter, QColor, QPen, QBrush, QPolygonF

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
from app.ui.theme import (
    apply_dialog_style,
    COLORS,
    section_map_palette,
    on_theme_changed,
    off_theme_changed,
)


def _rgba_to_qcolor(rgba, alpha_override: float | None = None) -> QColor:
    """Safely convert an (r, g, b[, a]) float tuple (0..1) or hex string to QColor."""
    if isinstance(rgba, QColor):
        c = QColor(rgba)
        if alpha_override is not None:
            c.setAlphaF(max(0.0, min(1.0, float(alpha_override))))
        return c
    if isinstance(rgba, str):
        c = QColor(rgba)
        if alpha_override is not None:
            c.setAlphaF(max(0.0, min(1.0, float(alpha_override))))
        return c
    vals = list(rgba) if rgba is not None else [0.18, 0.56, 0.84, 1.0]
    r = max(0.0, min(1.0, float(vals[0])))
    g = max(0.0, min(1.0, float(vals[1])))
    b = max(0.0, min(1.0, float(vals[2])))
    a = float(vals[3]) if len(vals) > 3 else 1.0
    if alpha_override is not None:
        a = float(alpha_override)
    return QColor.fromRgbF(r, g, b, max(0.0, min(1.0, a)))


def _draw_engineering_grid(painter: QPainter, w: int, h: int, pal: dict, step: int = 20):
    painter.fillRect(0, 0, w, h, QColor(pal["bg"]))
    grid_col = QColor(COLORS.get("border_light", COLORS["border"]))
    painter.setPen(QPen(grid_col, 1))
    for x in range(0, w, step):
        painter.drawLine(x, 0, x, h)
    for y in range(0, h, step):
        painter.drawLine(0, y, w, y)


class _ColorSwatch(QFrame):
    """Theme-safe color chip painted with QPainter."""

    def __init__(self, rgba=(0.18, 0.56, 0.84, 1.0), parent=None):
        super().__init__(parent)
        self.setFixedSize(48, 22)
        self._rgba = tuple(rgba)

    def set_rgba(self, rgba):
        self._rgba = tuple(rgba)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QBrush(_rgba_to_qcolor(self._rgba, 1.0)))
        p.setPen(QPen(QColor(COLORS["border"]), 1))
        p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 3.0, 3.0)
        p.end()


class _NotesDialog(QDialog):
    """Modal editor for section notes."""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Section Notes")
        self.resize(420, 250)
        layout = QVBoxLayout(self)
        self.editor = QPlainTextEdit(text)
        self.editor.setPlaceholderText("Optional engineering notes for this nonprismatic section...")
        layout.addWidget(self.editor, 1)
        btns = QHBoxLayout()
        btns.addStretch()
        ok_btn = QPushButton("Save Notes")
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
    """Side-by-side Start (I) and End (J) 2-3 cross-section preview for the active segment."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(270, 155)
        self._sec_start = None
        self._sec_end = None
        self._cardinal = 10
        self._color = (0.18, 0.56, 0.84, 1.0)

    def set_state(self, sec_start, cardinal_point: int, sec_end=None, color=None):
        self._sec_start = sec_start
        self._sec_end = sec_end if sec_end is not None else sec_start
        self._cardinal = int(cardinal_point)
        if color is not None:
            self._color = tuple(color)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = section_map_palette()
        w, h = self.width(), self.height()

        _draw_engineering_grid(p, w, h, pal, step=20)

        if self._sec_start is None and self._sec_end is None:
            p.setPen(QColor(COLORS["text_secondary"]))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, "No section selected")
            p.setPen(QPen(QColor(COLORS["border"]), 1))
            p.drawRect(0, 0, w - 1, h - 1)
            p.end()
            return

        sections = [("Start (I)", self._sec_start), ("End (J)", self._sec_end)]
        max_span = 1e-6
        parsed = []
        for title, sec in sections:
            if sec is None:
                parsed.append((title, None, [], (0.0, 0.0, 0.0, 0.0)))
                continue
            coords = sec.get_shape_coords()
            bbox = sec.get_bbox_offsets()
            y_l, y_r, z_b, z_t = bbox
            if not coords:
                coords = [(y_r, z_t), (-y_l, z_t), (-y_l, -z_b), (y_r, -z_b)]
            ys = [pt[0] for pt in coords]
            zs = [pt[1] for pt in coords]
            max_span = max(max_span, max(ys) - min(ys), max(zs) - min(zs))
            parsed.append((title, sec, coords, bbox))

        half_w = w * 0.5
        avail_w = max(half_w - 28.0, 24.0)
        avail_h = max(h - 46.0, 24.0)
        scale = min(avail_w, avail_h) / max_span

        fill_brush = QBrush(_rgba_to_qcolor(self._color, 0.68))
        outline_pen = QPen(QColor(pal["outline"]), 1.6)

        p.setPen(QPen(QColor(COLORS["border"]), 1, Qt.PenStyle.DotLine))
        p.drawLine(int(half_w), 8, int(half_w), h - 8)

        for idx, (title, sec, coords, bbox) in enumerate(parsed):
            cell_x0 = idx * half_w
            cx_px = cell_x0 + half_w * 0.5
            cy_px = h * 0.5 + 4.0

            font = p.font()
            font.setBold(True)
            font.setPointSize(8)
            p.setFont(font)
            p.setPen(QColor(COLORS["text_secondary"]))
            sec_lbl = f"{title}: {sec.name}" if sec is not None else title
            p.drawText(
                QRectF(cell_x0 + 4, 4, half_w - 8, 16),
                Qt.AlignmentFlag.AlignCenter,
                sec_lbl,
            )

            if not coords:
                continue

            ys = [pt[0] for pt in coords]
            zs = [pt[1] for pt in coords]
            cx_m = 0.5 * (min(ys) + max(ys))
            cz_m = 0.5 * (min(zs) + max(zs))

            def to_px(y_val, z_val, _cx=cx_px, _cy=cy_px, _mx=cx_m, _mz=cz_m):
                return QPointF(_cx - (y_val - _mx) * scale, _cy - (z_val - _mz) * scale)

            poly = QPolygonF([to_px(y_val, z_val) for y_val, z_val in coords])
            p.setBrush(fill_brush)
            p.setPen(outline_pen)
            p.drawPolygon(poly)

            y_l, y_r, z_b, z_t = bbox
            ey, ez = get_cardinal_offset_from_bbox(self._cardinal, y_l, y_r, z_b, z_t)
            dot = to_px(-ey, -ez)
            p.setBrush(QBrush(QColor("#E53935")))
            p.setPen(QPen(QColor("#FFFFFF"), 1.1))
            p.drawEllipse(dot, 4.2, 4.2)

        # Corner 2-3 axes triad matching SectionPreviewWidget
        ox, oy, arm, head = w - 12, h - 12, 20, 4
        axis_col = QColor(pal["axis"])
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(axis_col, 1.5))
        p.drawLine(QPointF(ox, oy), QPointF(ox, oy - arm))
        p.drawLine(QPointF(ox, oy - arm), QPointF(ox - 3, oy - arm + head))
        p.drawLine(QPointF(ox, oy - arm), QPointF(ox + 3, oy - arm + head))
        p.drawLine(QPointF(ox, oy), QPointF(ox - arm, oy))
        p.drawLine(QPointF(ox - arm, oy), QPointF(ox - arm + head, oy - 3))
        p.drawLine(QPointF(ox - arm, oy), QPointF(ox - arm + head, oy + 3))
        p.drawText(QPointF(ox - 3, oy - arm - 4), "2")
        p.drawText(QPointF(ox - arm - 10, oy + 4), "3")

        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(COLORS["border"]), 1))
        p.drawRect(0, 0, w - 1, h - 1)
        p.end()


class NonprismaticElevationPreview(QFrame):
    """Longitudinal member profile preview aligned at the selected cardinal datum."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(165)
        self._segments = []
        self._sections_map = {}
        self._cardinal = 10
        self._current_row = -1
        self._only_current = False
        self._show_mode = "Side Elevation (1-2)"
        self._color = (0.18, 0.56, 0.84, 1.0)
        self._unit_label = "m"
        self._unit_scale = 1.0

    def set_state(
        self,
        segments,
        sections_map,
        cardinal: int,
        current_row: int,
        only_current: bool,
        show_mode: str,
        color=None,
        unit_label: str = "m",
        unit_scale: float = 1.0,
    ):
        self._segments = list(segments)
        self._sections_map = sections_map
        self._cardinal = int(cardinal)
        self._current_row = int(current_row)
        self._only_current = bool(only_current)
        self._show_mode = str(show_mode)
        if color is not None:
            self._color = tuple(color)
        self._unit_label = unit_label
        self._unit_scale = float(unit_scale) if unit_scale else 1.0
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = section_map_palette()
        w, h = self.width(), self.height()

        _draw_engineering_grid(p, w, h, pal, step=20)

        try:
            resolved = resolve_preview_segments(self._segments)
        except ValueError:
            resolved = []

        if not resolved:
            p.setPen(QColor(COLORS["text_secondary"]))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, "Add valid segments to preview member profile")
            p.setPen(QPen(QColor(COLORS["border"]), 1))
            p.drawRect(0, 0, w - 1, h - 1)
            p.end()
            return

        total_len = resolved[-1]["x1"]
        is_elev = "1-2" in self._show_mode or "Elevation" in self._show_mode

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
            polys.append((idx, item["x0"], item["x1"], lo_i, hi_i, lo_j, hi_j, seg))

        if not polys:
            p.setPen(QColor(COLORS["text_secondary"]))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, "Select a segment row to preview")
            p.setPen(QPen(QColor(COLORS["border"]), 1))
            p.drawRect(0, 0, w - 1, h - 1)
            p.end()
            return

        pad_left, pad_right = 46.0, 26.0
        pad_top, pad_bot = 24.0, 28.0
        x_start = polys[0][1] if self._only_current else 0.0
        x_end = polys[-1][2] if self._only_current else total_len
        x_span = max(x_end - x_start, 1e-6)
        v_span = max(max_v - min_v, 1e-6)

        draw_w = max(w - pad_left - pad_right, 40.0)
        draw_h = max(h - pad_top - pad_bot, 40.0)
        sx = draw_w / x_span
        sy = min(draw_h / v_span, sx * 4.0) if sx > 0 else (draw_h / v_span)
        sy = max(sy, min(draw_h * 0.45 / v_span, draw_h / v_span))
        v_mid = 0.5 * (min_v + max_v)
        cy_px = pad_top + 0.5 * draw_h

        def to_px(x_val, v_val):
            px = pad_left + (x_val - x_start) * sx
            py = cy_px - (v_val - v_mid) * sy
            return QPointF(px, py)

        # Reference cardinal datum line (v = 0)
        datum_y = to_px(x_start, 0.0).y()
        accent_col = QColor(COLORS.get("accent", "#2979FF"))
        p.setPen(QPen(QColor("#E53935"), 1.1, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(pad_left - 10, datum_y), QPointF(w - pad_right + 10, datum_y))

        # Draw unselected segments first, active segment on top
        ordered = sorted(polys, key=lambda rec: 1 if rec[0] == self._current_row else 0)
        for idx, x0, x1, lo_i, hi_i, lo_j, hi_j, seg in ordered:
            is_curr = (idx == self._current_row)
            poly = QPolygonF([
                to_px(x0, hi_i),
                to_px(x1, hi_j),
                to_px(x1, lo_j),
                to_px(x0, lo_i),
            ])
            fill_alpha = 0.85 if is_curr else 0.52
            p.setBrush(QBrush(_rgba_to_qcolor(self._color, fill_alpha)))
            pen_col = accent_col if is_curr else QColor(pal["outline"])
            p.setPen(QPen(pen_col, 2.3 if is_curr else 1.4))
            p.drawPolygon(poly)

            mid_px = 0.5 * (to_px(x0, 0.0).x() + to_px(x1, 0.0).x())
            seg_px_w = abs(to_px(x1, 0.0).x() - to_px(x0, 0.0).x())
            if seg_px_w >= 42.0:
                font = p.font()
                font.setBold(is_curr)
                font.setPointSize(8)
                p.setFont(font)
                p.setPen(accent_col if is_curr else QColor(COLORS["text_secondary"]))
                if seg.length_type == "Absolute":
                    tag = f"S{idx + 1}: {seg.length * self._unit_scale:.3g} {self._unit_label}"
                else:
                    tag = f"S{idx + 1}: Prop ({seg.length:.3g})"
                p.drawText(
                    QRectF(mid_px - seg_px_w * 0.5, h - 22, seg_px_w, 18),
                    Qt.AlignmentFlag.AlignCenter,
                    tag,
                )

        # Left-end cardinal insertion node dot + 1-2/3 triad
        orig = to_px(x_start, 0.0)
        arm, head = 24.0, 4.5
        axis_col = QColor(pal["axis"])
        font = p.font()
        font.setBold(True)
        font.setPointSize(8)
        p.setFont(font)

        p.setPen(QPen(QColor("#D92B2B"), 1.7))
        p.drawLine(orig, QPointF(orig.x() + arm, orig.y()))
        p.drawLine(QPointF(orig.x() + arm, orig.y()), QPointF(orig.x() + arm - head, orig.y() - 3))
        p.drawLine(QPointF(orig.x() + arm, orig.y()), QPointF(orig.x() + arm - head, orig.y() + 3))
        p.drawText(QPointF(orig.x() + arm + 3, orig.y() + 4), "1")

        p.setPen(QPen(axis_col, 1.7))
        p.drawLine(orig, QPointF(orig.x(), orig.y() - arm))
        p.drawLine(QPointF(orig.x(), orig.y() - arm), QPointF(orig.x() - 3, orig.y() - arm + head))
        p.drawLine(QPointF(orig.x(), orig.y() - arm), QPointF(orig.x() + 3, orig.y() - arm + head))
        p.drawText(QPointF(orig.x() - 10, orig.y() - arm + 4), "2" if is_elev else "3")

        p.setBrush(QBrush(QColor("#E53935")))
        p.setPen(QPen(QColor("#FFFFFF"), 1.0))
        p.drawEllipse(orig, 3.8, 3.8)

        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(COLORS["border"]), 1))
        p.drawRect(0, 0, w - 1, h - 1)
        p.end()


class NonprismaticSectionDialog(QDialog):
    """OpenCivil Nonprismatic Frame Section Definition Dialog."""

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
            else (0.18, 0.56, 0.84, 1.0)
        )
        self._notes = getattr(section_data, "notes", "") if section_data else ""

        title = "Modify Nonprismatic Section" if self._original_name else "Define Nonprismatic Section"
        self.setWindowTitle(title)
        self.resize(820, 680)
        self.setMinimumSize(700, 580)

        self._setup_ui()
        self._load_initial_data()
        self._refresh_previews()
        on_theme_changed(self._on_theme_changed)

    def _on_theme_changed(self, _name):
        apply_dialog_style(self)
        self.cross_preview.update()
        self.elev_preview.update()

    def done(self, result):
        off_theme_changed(self._on_theme_changed)
        super().done(result)

    def _setup_ui(self):
        root = QVBoxLayout(self)

        # --- Top Split: Section Metadata (left) + Active Segment End Cross-Sections (right) ---
        top_row = QHBoxLayout()

        meta_group = QGroupBox("Section Definition")
        meta_form = QFormLayout(meta_group)

        self.name_edit = QLineEdit()
        meta_form.addRow("Section Name:", self.name_edit)

        self.lbl_material = QLabel("—")
        meta_form.addRow("Shared Material:", self.lbl_material)

        color_row = QHBoxLayout()
        self.color_swatch = _ColorSwatch(self._selected_color)
        self.btn_color = QPushButton("Pick Color...")
        self.btn_color.setObjectName("secondary")
        self.btn_color.clicked.connect(self._pick_color)
        color_row.addWidget(self.color_swatch)
        color_row.addWidget(self.btn_color)
        color_row.addStretch()
        meta_form.addRow("Render Color:", color_row)

        self.btn_notes = QPushButton("Edit Notes...")
        self.btn_notes.setObjectName("secondary")
        self.btn_notes.clicked.connect(self._edit_notes)
        meta_form.addRow("Notes:", self.btn_notes)

        top_row.addWidget(meta_group, 5)

        cross_group = QGroupBox("Active Segment End Sections")
        cross_lay = QVBoxLayout(cross_group)
        cross_lay.setContentsMargins(8, 8, 8, 8)
        self.cross_preview = NonprismaticCrossSectionPreview()
        cross_lay.addWidget(self.cross_preview)
        top_row.addWidget(cross_group, 6)

        root.addLayout(top_row)

        # --- Middle Card: Longitudinal Member Profile ---
        prof_group = QGroupBox("Longitudinal Member Profile")
        prof_lay = QVBoxLayout(prof_group)

        ctrl_row = QHBoxLayout()
        ctrl_row.addWidget(QLabel("Projection:"))
        self.combo_show = QComboBox()
        self.combo_show.addItems(["Side Elevation (1-2)", "Top Plan (1-3)"])
        self.combo_show.currentIndexChanged.connect(self._refresh_previews)
        ctrl_row.addWidget(self.combo_show)

        ctrl_row.addSpacing(14)
        ctrl_row.addWidget(QLabel("Alignment Datum:"))
        self.combo_cardinal = QComboBox()
        for cp_id in range(1, 12):
            self.combo_cardinal.addItem(CARDINAL_POINT_LABELS[cp_id], cp_id)
        self.combo_cardinal.setCurrentIndex(9)  # 10 (Centroid)
        self.combo_cardinal.currentIndexChanged.connect(self._refresh_previews)
        ctrl_row.addWidget(self.combo_cardinal, 1)

        ctrl_row.addSpacing(10)
        self.chk_only_current = QCheckBox("Isolate Active Segment")
        self.chk_only_current.toggled.connect(self._refresh_previews)
        ctrl_row.addWidget(self.chk_only_current)
        prof_lay.addLayout(ctrl_row)

        self.elev_preview = NonprismaticElevationPreview()
        prof_lay.addWidget(self.elev_preview)
        root.addWidget(prof_group)

        # --- Bottom Card: Segment Schedule ---
        seg_group = QGroupBox("Span Segment Schedule")
        seg_lay = QVBoxLayout(seg_group)

        toolbar = QHBoxLayout()
        self.btn_add_row = QPushButton("+ Add Segment")
        self.btn_add_row.setObjectName("secondary")
        self.btn_add_row.clicked.connect(self._add_default_row)

        self.btn_copy_row = QPushButton("Duplicate Row")
        self.btn_copy_row.setObjectName("secondary")
        self.btn_copy_row.clicked.connect(self._copy_current_row)

        self.btn_del_row = QPushButton("Remove")
        self.btn_del_row.setObjectName("danger")
        self.btn_del_row.clicked.connect(self._delete_current_row)

        self.lbl_summary = QLabel("")

        self.btn_up = QPushButton("Move Up")
        self.btn_up.setObjectName("secondary")
        self.btn_up.clicked.connect(lambda: self._move_row(-1))
        self.btn_down = QPushButton("Move Down")
        self.btn_down.setObjectName("secondary")
        self.btn_down.clicked.connect(lambda: self._move_row(+1))

        toolbar.addWidget(self.btn_add_row)
        toolbar.addWidget(self.btn_copy_row)
        toolbar.addWidget(self.btn_del_row)
        toolbar.addSpacing(12)
        toolbar.addWidget(self.lbl_summary)
        toolbar.addStretch()
        toolbar.addWidget(self.btn_up)
        toolbar.addWidget(self.btn_down)
        seg_lay.addLayout(toolbar)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([
            "Start Section",
            "End Section",
            "Length Type",
            f"Length ({self._l_unit})",
            "EI33 Variation",
            "EI22 Variation",
        ])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        for col in range(6):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        self.table.currentCellChanged.connect(lambda *_: self._refresh_previews())
        seg_lay.addWidget(self.table, 1)

        root.addWidget(seg_group, 1)

        # --- Footer ---
        footer = QHBoxLayout()
        hint = QLabel("Segments lay out along the clear span; proportional rows share remaining length.")
        footer.addWidget(hint)
        footer.addStretch()
        self.btn_ok = QPushButton("Save Section")
        self.btn_ok.setObjectName("primary")
        self.btn_ok.clicked.connect(self._on_ok)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self.reject)
        footer.addWidget(self.btn_ok)
        footer.addWidget(self.btn_cancel)
        root.addLayout(footer)

    def _update_notes_button_label(self):
        has_notes = bool(self._notes and self._notes.strip())
        self.btn_notes.setText("Edit Notes (Saved)..." if has_notes else "Edit Notes...")

    def _load_initial_data(self):
        if self.section_data is not None:
            self.name_edit.setText(self.section_data.name)
            for seg in self.section_data.segments:
                self._append_row(seg)
        else:
            idx = 1
            while f"NPSEC{idx}" in self.model.sections:
                idx += 1
            self.name_edit.setText(f"NPSEC{idx}")
            self._add_default_row()

        self._update_notes_button_label()
        if self.table.rowCount() > 0:
            self.table.selectRow(0)

    def _pick_color(self):
        col = QColorDialog.getColor(_rgba_to_qcolor(self._selected_color, 1.0), self, "Select Section Color")
        if col.isValid():
            self._selected_color = (col.redF(), col.greenF(), col.blueF(), 1.0)
            self.color_swatch.set_rgba(self._selected_color)
            self._refresh_previews()

    def _edit_notes(self):
        dlg = _NotesDialog(self._notes, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._notes = dlg.notes_text()
            self._update_notes_button_label()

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
        spin_len.setKeyboardTracking(False)
        disp_len = seg.length * self._l_scale if seg.length_type == "Absolute" else seg.length
        spin_len.setValue(disp_len if disp_len > 0 else 1.0)

        cb_ltype.currentTextChanged.connect(lambda _t: self._refresh_previews())
        spin_len.valueChanged.connect(self._refresh_previews)

        cb_ei33 = self._make_choice_combo(VARIATION_TYPES, seg.ei33_variation)
        cb_ei33.setToolTip("Depth-driven bending stiffness variation (maps to OpenCivil I22)")
        cb_ei22 = self._make_choice_combo(VARIATION_TYPES, seg.ei22_variation)
        cb_ei22.setToolTip("Width-driven bending stiffness variation (maps to OpenCivil I33)")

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
        if spin_len is not None:
            spin_len.interpretText()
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

        mats = set()
        abs_sum = 0.0
        prop_count = 0
        for s in segs:
            if s.length_type == "Absolute":
                abs_sum += s.length * self._l_scale
            else:
                prop_count += 1
            for sname in (s.start_section, s.end_section):
                sec = self.model.sections.get(sname)
                mname = getattr(getattr(sec, "material", None), "name", None)
                if mname:
                    mats.add(mname)
        if len(mats) == 1:
            self.lbl_material.setText(next(iter(mats)))
        elif len(mats) > 1:
            self.lbl_material.setText(f"Mixed ({', '.join(sorted(mats))}) — must match")
        else:
            self.lbl_material.setText("—")

        parts = [f"{len(segs)} segment{'s' if len(segs) != 1 else ''}"]
        if abs_sum > 0:
            parts.append(f"Fixed: {abs_sum:.3g} {self._l_unit}")
        if prop_count > 0:
            parts.append(f"{prop_count} proportional")
        self.lbl_summary.setText(" · ".join(parts))

        cardinal = self.combo_cardinal.currentData() or 10
        start_sec = self.model.sections.get(segs[row].start_section) if (0 <= row < len(segs)) else None
        end_sec = self.model.sections.get(segs[row].end_section) if (0 <= row < len(segs)) else None
        self.cross_preview.set_state(start_sec, cardinal, sec_end=end_sec, color=self._selected_color)
        self.elev_preview.set_state(
            segs,
            self.model.sections,
            cardinal,
            row,
            self.chk_only_current.isChecked(),
            self.combo_show.currentText(),
            color=self._selected_color,
            unit_label=self._l_unit,
            unit_scale=self._l_scale,
        )

    def _on_ok(self):
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Missing Name", "Please enter a Section Name.")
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
