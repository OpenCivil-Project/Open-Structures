import os
import math
import pandas as pd                                                                     
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, 
                             QListWidget, QPushButton, QFormLayout, QLineEdit, 
                             QDoubleSpinBox, QComboBox, QColorDialog, QMessageBox,
                             QGroupBox, QGridLayout, QWidget, QFrame, QStackedWidget,
                             QFileDialog, QAbstractItemView, QHeaderView,
                             QStyledItemDelegate, QTableWidget, QTableWidgetItem)
from PyQt6.QtCore import Qt, QRectF, QPointF
from PyQt6.QtGui import (QPainter, QColor, QPen, QBrush, QPainterPath, QPolygonF,
                         QFontMetrics, QTransform)
from core.units import unit_registry, LENGTH_SCALES
from core.properties import (RectangularSection, ISection, Material, 
                             GeneralSection, CircularSection, OctagonalSection,
                             PipeSection, TubeSection, TrapezoidalSection,
                             TeeSection, tee_geometry, ArbitrarySection,
                             NonprismaticSection)
from app.section_designer.section_designer_dialog import SectionDesignerDialog
from core.integrity_checks import (
    check_section_in_use,
    check_section_rename_allowed,
    check_section_material_change_allowed,
    is_duplicate_name,
)
from core.nonprismatic import is_nonprismatic_section
from app.dialogs.section_manager_dialog import ShapeCard, AddFrameSectionPropertyDialog
from app.ui.theme import (apply_dialog_style, COLORS, SIZES, section_map_palette,
                          on_theme_changed, off_theme_changed, ExpandableSearchBar)
from app.ui.details_panel import DetailsPanel
from app.dialogs.reinforcement_dialog import ReinforcementDialog
from core.properties import ReinforcementData
from core.reinforcement_geometry import (opensees_rectangular_bar_stations, rectangular_covers,
                                         section_tie_geometry, uses_longitudinal_bar_gaps)

        # Re-exported from core.units so existing callers keep working.

def _materials_for_category(model, category):
    """
    Material names allowed for a given section category ('concrete',
    'steel', 'other', or None for unfiltered). 'other'-type materials
    are always allowed alongside a concrete/steel filter, matching the
    Property Type picker's own 'Other' bucket. Rebar/Tendon materials
    never show here — they belong to the Reinforcement dialog, not the
    section's own base material.
    """
    names = []
    for name, mat in model.materials.items():
        mtype = getattr(mat, "mat_type", "").lower()
        if category is None or mtype == category or mtype == "other":
            names.append(name)
    return names

class SmartDoubleInput(QLineEdit):
    """A unit-aware line edit that handles unit suffixes and scientific notation."""
    def __init__(self, val=0.0, prop_type="length", current_unit="m", parent=None):
        super().__init__(parent)
        self.setProperty("prop_type", prop_type)
        self.unit = current_unit
        self._value = val
        self.editingFinished.connect(self._sync_text)
        self._render_text()
        
    def _get_suffix(self) -> str:
        prop = self.property("prop_type")
        if prop == "area": return f" {self.unit}²"
        if prop == "inertia": return f" {self.unit}⁴"
        if prop == "length": return f" {self.unit}"
        return ""

    def value(self) -> float:
        """Strips the suffix to parse the clean number from user input."""
        txt = self.text().replace(self._get_suffix(), "").strip()
        try:
            self._value = float(txt)
        except ValueError:
            pass
        return self._value

    def setValue(self, val: float):
        """Programmatically sets the value without re-reading the UI text."""
        self._value = val
        self._render_text()

    def setUnit(self, new_unit: str):
        """Updates the unit suffix and re-renders."""
        self.unit = new_unit
        self._render_text()

    def _sync_text(self):
        """Called when the user finishes typing."""
        self.value()
        self._render_text()

    def _render_text(self):
        v = self._value
        if abs(v) > 0 and (abs(v) < 1e-3 or abs(v) > 1e4):
            txt = f"{v:.4e}"
        else:
            txt = f"{v:.4f}"
        self.setText(txt + self._get_suffix())

class ExactLengthInput(SmartDoubleInput):
    """Keep newly added shape dimensions exact through selected-unit changes."""
    def _render_text(self):
        self.setText(f"{self._value:.17g}" + self._get_suffix())

class AISCSelectionDialog(QDialog):
    """Dialog to select a specific shape from the loaded AISC list."""
    def __init__(self, shape_list, parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Select AISC Section")
        self.resize(300, 500)
        self.selected_row = None
        
        layout = QVBoxLayout(self)

        self.search_box = ExpandableSearchBar(
            placeholder="Search (e.g., W1100...)",
            header_text="Available Metric W-Shapes",
            parent=self,
        )
        self.search_box.textChanged.connect(self.filter_list)
        layout.addWidget(self.search_box)

        self.list_widget = QListWidget()
        self.shape_data = shape_list                       
        
        self.list_items = []
        for item in shape_list:
            name = item['name']
            self.list_widget.addItem(name)
            self.list_items.append(name)
            
        layout.addWidget(self.list_widget)
        
        btns = QHBoxLayout()
        btn_ok = QPushButton("Import")
        btn_ok.clicked.connect(self.accept_selection)
        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        btns.addWidget(btn_ok); btns.addWidget(btn_cancel)
        layout.addLayout(btns)

    def filter_list(self, text):
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            item.setHidden(text.lower() not in item.text().lower())

    def accept_selection(self):
        row = self.list_widget.currentRow()
        if row < 0: return
        selected_text = self.list_widget.currentItem().text()
        
        for data in self.shape_data:
            if data['name'] == selected_text:
                self.selected_row = data
                break
        
        self.accept()

PREVIEW_SPAN = 120.0     # px for the longest section dimension; leaves the corner free for the axes


class SectionPreviewWidget(QFrame):
    """Section drawing in the SAP2000 view: depth (t3) is along local 2 (up), width (t2) along local 3 (left)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(200, 200)
        self.params = {"type": "rect", "b": 0.3, "h": 0.5, "color": (0.7,0.7,0.7)}

    def update_params(self, params):
        self.params = params
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = section_map_palette()
        w, h = self.width(), self.height()
        painter.fillRect(self.rect(), QColor(pal["bg"]))
        painter.setPen(QPen(QColor(COLORS["border_light"]), 1))
        for i in range(0, w, 20):
            painter.drawLine(i, 0, i, h)
        for i in range(0, h, 20):
            painter.drawLine(0, i, w, i)
        self._paint_shape(painter, pal)
        self._paint_axes(painter, pal)          # last, so nothing can cover it
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(COLORS["border"]), 1))
        painter.drawRect(0, 0, w - 1, h - 1)
        painter.end()

    def _paint_axes(self, painter, pal):
        """Local 2 / local 3 triad as SAP2000 draws it: 2 up, 3 to the left."""
        ox, oy, arm, head = self.width() - 14, self.height() - 14, 24, 5
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(pal["axis"]), 1.6))
        painter.drawLine(QPointF(ox, oy), QPointF(ox, oy - arm))                      # 2, up
        painter.drawLine(QPointF(ox, oy - arm), QPointF(ox - 3, oy - arm + head))
        painter.drawLine(QPointF(ox, oy - arm), QPointF(ox + 3, oy - arm + head))
        painter.drawLine(QPointF(ox, oy), QPointF(ox - arm, oy))                      # 3, left
        painter.drawLine(QPointF(ox - arm, oy), QPointF(ox - arm + head, oy - 3))
        painter.drawLine(QPointF(ox - arm, oy), QPointF(ox - arm + head, oy + 3))
        font = painter.font()
        font.setBold(True)
        font.setPointSize(9)
        painter.setFont(font)
        painter.setPen(QColor(pal["axis"]))
        painter.drawText(QPointF(ox - 3, oy - arm - 5), "2")
        painter.drawText(QPointF(ox - arm - 12, oy + 4), "3")

    def _paint_shape(self, painter, pal):
        w, h = self.width(), self.height()
        cx, cy = w/2, h/2 - 12              # sit a little high: the axes triad lives in the corner
        p = self.params
        if p["type"] == "general":
                                                
            painter.setPen(QPen(Qt.GlobalColor.gray, 1, Qt.PenStyle.DashLine))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Custom Properties\n(Wireframe Only)")
            return
        rgb = [int(c * 255) for c in p.get("color", (0.5,0.5,0.5))[:3]]
        painter.setBrush(QBrush(QColor(*rgb)))
        painter.setPen(QPen(QColor(pal["outline"]), 2))
        
        if p["type"] == "rect":
            b, h_dim = p["b"], p["h"]
            max_dim = max(b, h_dim)
            if max_dim == 0: return
            scale = PREVIEW_SPAN / max_dim
            draw_w, draw_h = b*scale, h_dim*scale
            painter.drawRect(QRectF(cx - draw_w/2, cy - draw_h/2, draw_w, draw_h))
            
        elif p["type"] == "i_sec":
            H = p["H"]; w_top = p["w_top"]; w_bot = p["w_bot"]
            max_dim = max(H, w_top, w_bot)
            if max_dim == 0: return
            scale = PREVIEW_SPAN / max_dim
            
            sH = H * scale
            sw_top = w_top * scale; st_top = p["t_top"] * scale
            sw_bot = w_bot * scale; st_bot = p["t_bot"] * scale
            st_web = p["t_web"] * scale
            
            top_y = cy - sH/2
            bot_y = cy + sH/2
            
            painter.drawRect(QRectF(cx - sw_top/2, top_y, sw_top, st_top))
                           
            if sw_bot > 0 and st_bot > 0:
                painter.drawRect(QRectF(cx - sw_bot/2, bot_y - st_bot, sw_bot, st_bot))
                 
            web_h = sH - st_top - st_bot
            if web_h > 0:
                painter.drawRect(QRectF(cx - st_web/2, top_y + st_top, st_web, web_h))

        elif p["type"] == "circ":
            d = p["circ_d"]
            if d == 0: return
            scale = PREVIEW_SPAN / d
            draw_d = d * scale
            painter.drawEllipse(QRectF(cx - draw_d/2, cy - draw_d/2, draw_d, draw_d))
            
        elif p["type"] == "oct":
            from core.octagonal_geometry import octagon_vertices
            d = p["oct_d"]
            if d <= 0:
                return
            scale = PREVIEW_SPAN / d
            painter.drawPolygon(QPolygonF([QPointF(cx+y*scale, cy-z*scale)
                                            for y, z in octagon_vertices(d)]))

        elif p["type"] == "pipe":
            d = p["pipe_d"]
            t = p["pipe_t"]
            if d == 0: return
            scale = PREVIEW_SPAN / d
            draw_d = d * scale
            draw_t = t * scale
            
            path = QPainterPath()
            path.addEllipse(QRectF(cx - draw_d/2, cy - draw_d/2, draw_d, draw_d))
            if draw_d > 2 * draw_t:
                inner_d = draw_d - 2 * draw_t
                path.addEllipse(QRectF(cx - inner_d/2, cy - inner_d/2, inner_d, inner_d))
            
            path.setFillRule(Qt.FillRule.OddEvenFill)
            painter.drawPath(path)
            
        elif p["type"] == "tube":
            d = p["tube_d"]
            b = p["tube_b"]
            tf = p["tube_tf"]
            tw = p["tube_tw"]
            max_dim = max(d, b)
            if max_dim == 0: return
            scale = PREVIEW_SPAN / max_dim
            
            draw_d, draw_b = d * scale, b * scale
            draw_tf, draw_tw = tf * scale, tw * scale
            
            path = QPainterPath()
            path.addRect(QRectF(cx - draw_b/2, cy - draw_d/2, draw_b, draw_d))
            if draw_d > 2 * draw_tf and draw_b > 2 * draw_tw:
                inner_d = draw_d - 2 * draw_tf
                inner_b = draw_b - 2 * draw_tw
                path.addRect(QRectF(cx - inner_b/2, cy - inner_d/2, inner_b, inner_d))
                
            path.setFillRule(Qt.FillRule.OddEvenFill)
            painter.drawPath(path)
            
        elif p["type"] == "trap":
            d = p["trap_d"]
            btop = p["trap_btop"]
            bbot = p["trap_bbot"]
            max_dim = max(d, btop, bbot)
            if max_dim == 0: return
            scale = PREVIEW_SPAN / max_dim
            
            draw_d = d * scale
            draw_btop = btop * scale
            draw_bbot = bbot * scale
            
            top_y = cy - draw_d/2
            bot_y = cy + draw_d/2
            
            poly = QPolygonF([
                QPointF(cx - draw_btop/2, top_y),
                QPointF(cx + draw_btop/2, top_y),
                QPointF(cx + draw_bbot/2, bot_y),
                QPointF(cx - draw_bbot/2, bot_y)
            ])
            painter.drawPolygon(poly)

        elif p["type"] == "tee":
            try:
                g = tee_geometry(p["tee_h"], p["tee_bf"], p["tee_tf"], p["tee_bw"], p["tee_off"])
            except ValueError:
                return
            max_dim = max(g["b_flange"], g["h"])
            if max_dim <= 0:
                return
            scale = PREVIEW_SPAN / max_dim
            painter.drawPolygon(QPolygonF([
                QPointF(cx + y * scale, cy - z * scale) for y, z in g["outline"]
            ]))

        elif p["type"] == "arbitrary":
            verts = p.get("vertices", [])
            if not verts:
                painter.setPen(QPen(Qt.GlobalColor.gray, 1, Qt.PenStyle.DashLine))
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Arbitrary\n(No Preview)")
            else:
                ys = [v[0] for v in verts]
                zs = [v[1] for v in verts]
                span = max(max(ys) - min(ys), max(zs) - min(zs))
                if span > 0:
                    sc = PREVIEW_SPAN / span
                    cy_off = (min(ys) + max(ys)) / 2
                    cz_off = (min(zs) + max(zs)) / 2
                    poly = QPolygonF([
                        QPointF(cx + (v[0] - cy_off) * sc, cy - (v[1] - cz_off) * sc)
                        for v in verts
                    ])
                    painter.drawPolygon(poly)

        elif p["type"] == "tee":
            try:
                g = tee_geometry(p["tee_h"], p["tee_bf"], p["tee_tf"], p["tee_bw"], p["tee_off"])
            except ValueError:
                return
            max_dim = max(g["b_flange"], g["h"])
            if max_dim <= 0:
                return
            scale = PREVIEW_SPAN / max_dim
            painter.drawPolygon(QPolygonF([
                QPointF(cx + y * scale, cy - z * scale) for y, z in g["outline"]
            ]))

        # Coordinates use the same local-2/local-3 frame as the section and bars.
        # Draw transverse steel first so longitudinal bar centres stay visible.
        tie_geometry = p.get("tie_geometry", {})
        if p["type"] in ("rect", "circ", "oct"):
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(pal["tie"]), 1.6, Qt.PenStyle.DashLine))
            for path in tie_geometry.get("paths", []):
                painter.drawPolyline(QPolygonF([
                    QPointF(cx + y * scale, cy - z * scale) for y, z in path
                ]))
            for segment in tie_geometry.get("segments", []):
                painter.drawLine(
                    QPointF(cx + segment[0][0] * scale, cy - segment[0][1] * scale),
                    QPointF(cx + segment[1][0] * scale, cy - segment[1][1] * scale),
                )

        rebars = p.get("rebars", [])
        if rebars:
            painter.setBrush(QBrush(QColor(pal["bar"])))
            painter.setPen(QPen(QColor(pal["outline"]), 1))
            for ry, rz, r_dia in rebars:
                draw_y = cx + ry * scale
                draw_z = cy - rz * scale
                                                                                               
                draw_dia = max(4.0, r_dia * scale)
                painter.drawEllipse(QRectF(draw_y - draw_dia/2, draw_z - draw_dia/2, draw_dia, draw_dia))

        # centroid mark (neutral, so it is never mistaken for a bar)
        painter.setBrush(QColor(pal["axis"]))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(cx, cy), 2.5, 2.5)

class ReinforcementLegend(QWidget):
    """Symbol legend (bar dot, tie dash) in the same style as the results-map legend."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(150, 22)

    def paintEvent(self, event):
        pal = section_map_palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(COLORS["bg_panel"]))
        painter.setPen(QPen(QColor(COLORS["border"]), 1))
        painter.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 3, 3)
        font = painter.font()
        font.setPointSize(8)
        painter.setFont(font)
        fm = QFontMetrics(font)
        cy = self.height() / 2
        x = 12.0
        painter.setBrush(QColor(pal["bar"]))
        painter.setPen(QPen(QColor(pal["outline"]), 1))
        painter.drawEllipse(QPointF(x + 4, cy), 4, 4)
        painter.setPen(QColor(COLORS["text_primary"]))
        painter.drawText(QPointF(x + 14, cy + fm.ascent() / 2 - 1), "Bars")
        x = 82.0
        painter.setPen(QPen(QColor(pal["tie"]), 1.6, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(x, cy), QPointF(x + 16, cy))
        painter.setPen(QColor(COLORS["text_primary"]))
        painter.drawText(QPointF(x + 22, cy + fm.ascent() / 2 - 1), "Ties")
        painter.end()


class SectionModifiersDialog(QDialog):
    def __init__(self, current_modifiers, parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Property/Stiffness Modifiers")
        self.resize(350, 350)
        self.modifiers = current_modifiers.copy()
        
        layout = QVBoxLayout(self)
        gp = QGroupBox("Analysis Factors (Multipliers)")
        form = QFormLayout()
        
        self.inputs = {}
        labels = {
            "A": "Cross-section Area",
            "As2": "Shear Area (Local 2)",
            "As3": "Shear Area (Local 3)",
            "J": "Torsional Constant",
            "I2": "Moment of Inertia (Local 2)",
            "I3": "Moment of Inertia (Local 3)",
            "Mass": "Mass",
            "Weight": "Weight"
        }
        
        for key, text in labels.items():
            sb = QDoubleSpinBox()
            sb.setRange(0.0001, 1000.0)
            sb.setSingleStep(0.1)
            sb.setDecimals(4)
            sb.setValue(self.modifiers.get(key, 1.0))
            form.addRow(text, sb)
            self.inputs[key] = sb
            
        gp.setLayout(form)
        layout.addWidget(gp)
        
        btns = QHBoxLayout()
        btn_ok = QPushButton("OK"); btn_ok.clicked.connect(self.save)
        btn_cancel = QPushButton("Cancel"); btn_cancel.clicked.connect(self.reject)
        btns.addWidget(btn_ok); btns.addWidget(btn_cancel)
        layout.addLayout(btns)
        
    def save(self):
        for key, sb in self.inputs.items():
            self.modifiers[key] = sb.value()
        self.accept()

class SectionPropertiesInfoDialog(QDialog):
    def __init__(self, props, length_unit="m", parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Section Properties")
        self.resize(600, 400)
        
        layout = QVBoxLayout(self)
        grid = QGridLayout()
        grid.setSpacing(10)
        u = length_unit
        
        def add_row(row_idx, label, key, unit):
            val = props.get(key, 0.0)
            lbl = QLabel(f"{label} ({unit}):")
            lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            
            if abs(val) < 1e-3 and val != 0: txt = f"{val:.4e}"
            else: txt = f"{val:.4f}"
                
            line = QLineEdit(txt)
            line.setReadOnly(True)
            line.setStyleSheet("background-color: #f0f0f0; color: #333;")
            
            col = (row_idx % 3) * 2
            row = row_idx // 3
            grid.addWidget(lbl, row, col)
            grid.addWidget(line, row, col + 1)

        items = [
            ("Area", "A", f"{u}²"),           ("J (Torsion)", "J", f"{u}⁴"),         ("Mass", "Mass", "kg/m"),
            ("I33 (Major)", "I33", f"{u}⁴"),  ("S33 (Modulus)", "S33", f"{u}³"),     ("Z33 (Plastic)", "Z33", f"{u}³"),
            ("I22 (Minor)", "I22", f"{u}⁴"),  ("S22 (Modulus)", "S22", f"{u}³"),     ("Z22 (Plastic)", "Z22", f"{u}³"),
            ("As2 (Shear)", "As2", f"{u}²"),  ("r22 (Radius)", "r22", f"{u}"),       ("r33 (Radius)", "r33", f"{u}"),
            ("As3 (Shear)", "As3", f"{u}²"),
        ]

        for i, (lbl, key, unit) in enumerate(items):
            add_row(i, lbl, key, unit)
        
        layout.addLayout(grid)
        btn = QPushButton("Done")
        btn.clicked.connect(self.accept)
        layout.addWidget(btn)
        
class AddSectionDialog(QDialog):
                                                                      
    def __init__(self, model, parent=None, section_data=None, preselected_index=None, preselected_category=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Define Section")
                                   
        self.resize(700, 500)
        
        self.model = model
        self.section_data = section_data
        self.preselected_category = preselected_category
        
        self.selected_color = (0.259, 0.110, 0.749, 1.0)
        self.current_modifiers = {"A":1.0, "As2":1.0, "As3":1.0, "J":1.0, "I2":1.0, "I3":1.0, "Mass":1.0, "Weight":1.0}

        self.all_inputs = [] 
        self._l_scale = LENGTH_SCALES.get(unit_registry.length_unit_name, 1.0)
        self.pending_reinforcement = None                                                                     

        self.setup_ui()
        self.connect_signals()

        if preselected_index is not None:
            self.type_combo.setCurrentIndex(preselected_index)
            self.stack.setCurrentIndex(preselected_index)
            self.update_preview()

        if self.section_data:
            self.setWindowTitle("Modify Section Property")
            self.load_section_data()
        else:
            self.setWindowTitle("Add New Section Property")
            base_name = "SEC"
            idx = 1
            while f"{base_name}{idx}" in self.model.sections:
                idx += 1
            self.name_edit.setText(f"{base_name}{idx}")

        self.update_color_button()
        self.update_preview()
        
    def _material_category(self):
        """
        'concrete' / 'steel' / 'other' / None. When editing an existing
        section, the section's own material settles it — no category
        picker is involved on that path. When adding a new one, it comes
        from whichever Property Type card was clicked in
        AddFrameSectionPropertyDialog. None means unfiltered (only
        reachable if some future caller constructs this dialog without
        either signal).
        """
        if self.section_data is not None:
            mat = getattr(self.section_data, "material", None)
            return getattr(mat, "mat_type", "").lower() if mat else None
        return self.preselected_category

    def setup_ui(self):
        main_layout = QVBoxLayout(self)
        top = QHBoxLayout()
        form = QFormLayout()
        self.name_edit = QLineEdit("FSEC1")
        form.addRow("Section Name:", self.name_edit)
        
        self.type_combo = QComboBox()
        self.type_combo.addItems([
            "Rectangular", 
            "I-Section / T-Section", 
            "Circular", 
            "Pipe", 
            "Tube", 
            "Trapezoidal", 
            "General / Custom",
            "Regular Octagonal",
            "T / L Section (RC Flanged)",
        ])               
        form.addRow("Shape:", self.type_combo)

        self.btn_designer = QPushButton("Section Designer (Beta)…")
        self.btn_designer.clicked.connect(self._open_section_designer)
        form.addRow("", self.btn_designer)

        self.btn_color = QPushButton()
        self.btn_color.setFixedSize(50, 25)
        
        top.addLayout(form, 1)
        
        unit_group = QGroupBox("Input Units")
        unit_group.setToolTip("Dialog-only — project units are not affected")
        unit_layout = QHBoxLayout(unit_group)
        unit_layout.addWidget(QLabel("Length:"))
        
        self.combo_length = QComboBox()
        self.combo_length.addItems(list(LENGTH_SCALES.keys()))
        self.combo_length.setCurrentText(unit_registry.length_unit_name)
        self.combo_length.currentTextChanged.connect(self._on_unit_changed)
        
        unit_layout.addWidget(self.combo_length)
        unit_layout.addStretch()

        right_top_layout = QVBoxLayout()
        right_top_layout.addWidget(unit_group)
        
        color_layout = QHBoxLayout()
        color_layout.addWidget(QLabel("Color:"))
        color_layout.addWidget(self.btn_color)
        color_layout.addStretch()
        right_top_layout.addLayout(color_layout)
        
        top.addLayout(right_top_layout)
        main_layout.addLayout(top)

        mid = QHBoxLayout()
        input_grp = QGroupBox("Dimensions & Material")
        in_layout = QVBoxLayout()
        
        self.mat_combo = QComboBox()
        self.mat_combo.addItems(_materials_for_category(self.model, self._material_category()))
        in_layout.addWidget(QLabel("Material:"))
        in_layout.addWidget(self.mat_combo)
        
        self.stack = QStackedWidget()
        
        pg_rect = QWidget(); fr = QFormLayout()
        self.h_spin = self.mk_spin(0.5); fr.addRow("Depth (t3):", self.h_spin)
        self.b_spin = self.mk_spin(0.3); fr.addRow("Width (t2):", self.b_spin)
        self.btn_reinf_rect = QPushButton("Concrete Reinforcement...")
        self.btn_reinf_rect.clicked.connect(lambda: self._open_reinforcement_dialog("rectangular"))
        fr.addRow("", self.btn_reinf_rect)
        pg_rect.setLayout(fr)
        self.stack.addWidget(pg_rect)
        
        pg_i = QWidget(); fi = QFormLayout()
        self.i_h_spin = self.mk_spin(0.6); fi.addRow("Total Depth (H):", self.i_h_spin)
        self.i_wtop_spin = self.mk_spin(0.3); fi.addRow("Top Flange Width:", self.i_wtop_spin)
        self.i_ttop_spin = self.mk_spin(0.02); fi.addRow("Top Flange Thick:", self.i_ttop_spin)
        self.i_tw_spin = self.mk_spin(0.015); fi.addRow("Web Thickness:", self.i_tw_spin)
        self.i_wbot_spin = self.mk_spin(0.3); fi.addRow("Bot Flange Width:", self.i_wbot_spin)
        self.i_tbot_spin = self.mk_spin(0.02); fi.addRow("Bot Flange Thick:", self.i_tbot_spin)
        pg_i.setLayout(fi)
        self.stack.addWidget(pg_i)

        pg_circ = QWidget(); fc = QFormLayout()
        self.circ_d_spin = self.mk_spin(0.5); fc.addRow("Diameter (t3):", self.circ_d_spin)
        self.btn_reinf_circ = QPushButton("Concrete Reinforcement...")
        self.btn_reinf_circ.clicked.connect(lambda: self._open_reinforcement_dialog("circular"))
        fc.addRow("", self.btn_reinf_circ)
        pg_circ.setLayout(fc)
        self.stack.addWidget(pg_circ)

        pg_pipe = QWidget(); fp = QFormLayout()
        self.pipe_d_spin = self.mk_spin(0.5); fp.addRow("Outer Diameter (t3):", self.pipe_d_spin)
        self.pipe_t_spin = self.mk_spin(0.02); fp.addRow("Wall Thickness (tw):", self.pipe_t_spin)
        pg_pipe.setLayout(fp)
        self.stack.addWidget(pg_pipe)

        pg_tube = QWidget(); ft = QFormLayout()
        self.tube_d_spin = self.mk_spin(0.5); ft.addRow("Depth (t3):", self.tube_d_spin)
        self.tube_b_spin = self.mk_spin(0.3); ft.addRow("Width (t2):", self.tube_b_spin)
        self.tube_tf_spin = self.mk_spin(0.02); ft.addRow("Flange Thick (tf):", self.tube_tf_spin)
        self.tube_tw_spin = self.mk_spin(0.02); ft.addRow("Web Thick (tw):", self.tube_tw_spin)
        pg_tube.setLayout(ft)
        self.stack.addWidget(pg_tube)

        pg_trap = QWidget(); ftr = QFormLayout()
        self.trap_d_spin = self.mk_spin(0.5); ftr.addRow("Depth (t3):", self.trap_d_spin)
        self.trap_btop_spin = self.mk_spin(0.3); ftr.addRow("Top Width (t2):", self.trap_btop_spin)
        self.trap_bbot_spin = self.mk_spin(0.4); ftr.addRow("Bot Width (t2b):", self.trap_bbot_spin)
        self.btn_reinf_trap = QPushButton("Concrete Reinforcement...")
        self.btn_reinf_trap.clicked.connect(lambda: self._open_reinforcement_dialog("rectangular"))
        ftr.addRow("", self.btn_reinf_trap)
        pg_trap.setLayout(ftr)
        self.stack.addWidget(pg_trap)

        pg_gen = QWidget()
        fg = QGridLayout()                                 
        self.gen_a = self.mk_prop_spin("area");      fg.addWidget(QLabel("Area (A):"), 0, 0);   fg.addWidget(self.gen_a, 0, 1)
        self.gen_j = self.mk_prop_spin("inertia");   fg.addWidget(QLabel("Torsion (J):"), 1, 0); fg.addWidget(self.gen_j, 1, 1)
        self.gen_i33 = self.mk_prop_spin("inertia"); fg.addWidget(QLabel("I33 (Major):"), 2, 0); fg.addWidget(self.gen_i33, 2, 1)
        self.gen_i22 = self.mk_prop_spin("inertia"); fg.addWidget(QLabel("I22 (Minor):"), 3, 0); fg.addWidget(self.gen_i22, 3, 1)
        self.gen_as2 = self.mk_prop_spin("area");    fg.addWidget(QLabel("Shear Area 2:"), 4, 0); fg.addWidget(self.gen_as2, 4, 1)
        self.gen_as3 = self.mk_prop_spin("area");    fg.addWidget(QLabel("Shear Area 3:"), 5, 0); fg.addWidget(self.gen_as3, 5, 1)
        pg_gen.setLayout(fg)
        self.stack.addWidget(pg_gen)    
        
        pg_oct = QWidget(); fo = QFormLayout()
        self.oct_d_spin = ExactLengthInput(0.5 * self._l_scale, "length", self.combo_length.currentText())
        self.all_inputs.append(self.oct_d_spin)
        fo.addRow("Flat-to-flat depth (t3):", self.oct_d_spin)
        self.btn_reinf_oct = QPushButton("Concrete Reinforcement...")
        self.btn_reinf_oct.clicked.connect(lambda: self._open_reinforcement_dialog("circular"))
        fo.addRow("", self.btn_reinf_oct)
        self.lbl_oct_reason = QLabel("Regular octagon with circular hoop/spiral core and bars on a circle.")
        self.lbl_oct_reason.setWordWrap(True)
        fo.addRow("", self.lbl_oct_reason)
        pg_oct.setLayout(fo)
        self.stack.addWidget(pg_oct)

        pg_tee = QWidget(); ftee = QFormLayout()
        self.tee_h_spin = self.mk_spin(0.5); ftee.addRow("Total Depth (h):", self.tee_h_spin)
        self.tee_bw_spin = self.mk_spin(0.3); ftee.addRow("Web Width (bw):", self.tee_bw_spin)
        self.tee_bf_spin = self.mk_spin(1.2); ftee.addRow("Eff. Flange Width (bf):", self.tee_bf_spin)
        self.tee_tf_spin = self.mk_spin(0.12); ftee.addRow("Flange Thickness (tf):", self.tee_tf_spin)
        self.tee_off_spin = self.mk_spin(0.0); ftee.addRow("Flange Offset (0=T, ±=L):", self.tee_off_spin)
        self.btn_reinf_tee = QPushButton("Concrete Reinforcement...")
        self.btn_reinf_tee.clicked.connect(lambda: self._open_reinforcement_dialog("rectangular"))
        ftee.addRow("", self.btn_reinf_tee)
        pg_tee.setLayout(ftee)
        self.stack.addWidget(pg_tee)

        in_layout.addWidget(self.stack)
        input_grp.setLayout(in_layout)

        note_lbl = QLabel("Note: Enter standard decimals (5000) or scientific notation (5e3). Values dynamically convert when units change.")
        note_lbl.setStyleSheet("color: gray; font-size: 10px; font-style: italic;")
        note_lbl.setWordWrap(True)
        in_layout.addWidget(note_lbl)
        
        prev_layout = QVBoxLayout()
        self.preview_widget = SectionPreviewWidget()
        self.btn_props = QPushButton("Section Properties...")
        self.btn_mods = QPushButton("Property Modifiers...")
        
        prev_layout.addWidget(QLabel("Preview"), 0, Qt.AlignmentFlag.AlignCenter)
        prev_layout.addWidget(self.preview_widget, 0, Qt.AlignmentFlag.AlignCenter)
        self.preview_reinforcement_legend = ReinforcementLegend()
        prev_layout.addWidget(self.preview_reinforcement_legend, 0, Qt.AlignmentFlag.AlignCenter)
        self.preview_tie_note = QLabel()
        self.preview_tie_note.setWordWrap(True)
        self.preview_tie_note.setFixedWidth(235)
        prev_layout.addWidget(self.preview_tie_note, 0, Qt.AlignmentFlag.AlignCenter)
        self.preview_tie_details = DetailsPanel("Drawing details")
        self.preview_tie_details.setFixedWidth(235)
        prev_layout.addWidget(self.preview_tie_details, 0, Qt.AlignmentFlag.AlignCenter)
        prev_layout.addStretch()
        prev_layout.addWidget(self.btn_props)
        prev_layout.addWidget(self.btn_mods)
        
        mid.addWidget(input_grp, 1)
        mid.addLayout(prev_layout, 1)
        main_layout.addLayout(mid)
        
        btns = QHBoxLayout()
        self.btn_ok = QPushButton("OK"); self.btn_cancel = QPushButton("Cancel")
        btns.addStretch(); btns.addWidget(self.btn_ok); btns.addWidget(self.btn_cancel)
        main_layout.addLayout(btns)

    def mk_spin(self, val_meters):
        return self.mk_prop_spin("length", val_meters)

    def mk_prop_spin(self, prop_type="area", initial_si_val=0.0):
        current_unit = self.combo_length.currentText()
        
        if prop_type == "area":       scale = self._l_scale ** 2
        elif prop_type == "inertia":  scale = self._l_scale ** 4
        else:                         scale = self._l_scale
            
        inp = SmartDoubleInput(initial_si_val * scale, prop_type, current_unit)
        self.all_inputs.append(inp)
        return inp
        
    def mk_spin_length(self, val_meters):
        return self.mk_spin(val_meters)

    def _get_si(self, inp: SmartDoubleInput) -> float:
        """Safely reads the widget's pure value and converts it strictly back to SI base (meters)."""
        val = inp.value()                                     
            
        prop = inp.property("prop_type")
        if prop == "area":       
            return val / (self._l_scale ** 2)
        elif prop == "inertia":  
            return val / (self._l_scale ** 4)
        else:                    
            return val / self._l_scale

    def _on_unit_changed(self):
        old_scale = self._l_scale
        si_vals = {}
        
        for inp in self.all_inputs:
            val = inp.value()
                
            prop = inp.property("prop_type")
            if prop == "area":       si_vals[inp] = val / (old_scale ** 2)
            elif prop == "inertia":  si_vals[inp] = val / (old_scale ** 4)
            else:                    si_vals[inp] = val / old_scale
            
        self._l_scale = LENGTH_SCALES[self.combo_length.currentText()]
        new_unit = self.combo_length.currentText()
        
        for inp in self.all_inputs:
            prop = inp.property("prop_type")
            si_val = si_vals[inp]
            
            if prop == "area":       new_val = si_val * (self._l_scale ** 2)
            elif prop == "inertia":  new_val = si_val * (self._l_scale ** 4)
            else:                    new_val = si_val * self._l_scale
            
            inp.setUnit(new_unit)                         
            inp.setValue(new_val)                                              
            
        self.update_preview()

    def connect_signals(self):
        self.type_combo.currentIndexChanged.connect(self.on_type_changed)
        self.btn_ok.clicked.connect(self.save)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_color.clicked.connect(self.pick_color)
        self.btn_mods.clicked.connect(self.show_modifiers)
        self.btn_props.clicked.connect(self.show_properties)
        for s in [self.h_spin, self.b_spin, self.i_h_spin, self.i_wtop_spin, 
                  self.i_ttop_spin, self.i_tw_spin, self.i_wbot_spin, self.i_tbot_spin,
                  self.circ_d_spin, self.pipe_d_spin, self.pipe_t_spin, 
                  self.tube_d_spin, self.tube_b_spin, self.tube_tf_spin, self.tube_tw_spin,
                  self.trap_d_spin, self.trap_btop_spin, self.trap_bbot_spin, self.oct_d_spin,
                  self.tee_h_spin, self.tee_bw_spin, self.tee_bf_spin, self.tee_tf_spin, self.tee_off_spin]:
            s.editingFinished.connect(self.update_preview)

    def on_type_changed(self, idx):
        self.stack.setCurrentIndex(idx)
        self.update_preview()

    def _open_section_designer(self):
        existing = self.section_data if isinstance(self.section_data, ArbitrarySection) else None
        dlg = SectionDesignerDialog(self.model, section_data=existing, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.model.add_section(dlg.result_section)
            self.accept()

    def _open_reinforcement_dialog(self, config: str):
        """Open the Concrete Reinforcement dialog for the active Rectangular/
        Circular/Trapezoidal page. config is 'rectangular' or 'circular' —
        it locks which field set is shown, matching the shape it was opened from."""
        def current_tie_core():
            if config != "rectangular" or self.type_combo.currentIndex() != 0:
                return None
            c2, c3 = dlg.column_covers()
            diameter = next((bar["diameter"] for bar in self.model.rebar_sizes
                             if bar["id"] == dlg.col_tie_size.currentText()), 0.0)
            return (self.b_spin.value() / self._l_scale - 2.0 * c2 - diameter,
                    self.h_spin.value() / self._l_scale - 2.0 * c3 - diameter)

        material = self.model.materials.get(self.mat_combo.currentText())
        nonlinear = getattr(material, "nonlinear", None)
        dlg = ReinforcementDialog(self.model, config=config,
                                   reinforcement=self.pending_reinforcement, parent=self,
                                   core_dims=current_tie_core, rectangular_section=self.type_combo.currentIndex() == 0,
                                   confinement_model=getattr(nonlinear, "os_confinement_model", "Mander"),
                                   length_unit=self.combo_length.currentText(),
                                   flanged_beam=(self.type_combo.currentIndex() == 8))
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.pending_reinforcement = dlg.result_data
            self.update_preview()

    def update_preview(self):
        idx = self.type_combo.currentIndex()
        failed_depth = getattr(self, "_oct_unavailable_depth", None)
        if failed_depth is not None and (idx != 7 or self._get_si(self.oct_d_spin) != failed_depth):
            self._oct_unavailable_depth = None
            self.btn_ok.setEnabled(True)
            self.btn_props.setEnabled(True)
            self.lbl_oct_reason.setText("Regular octagon with circular hoop/spiral core and bars on a circle.")
        if idx == 0: st = "rect"
        elif idx == 1: st = "i_sec"
        elif idx == 2: st = "circ"
        elif idx == 3: st = "pipe"
        elif idx == 4: st = "tube"
        elif idx == 5: st = "trap"
        elif idx == 7: st = "oct"
        elif idx == 8: st = "tee"
        else: st = "general"                                              
        
        p = {
            "type": st, "color": self.selected_color,
            "b": self._get_si(self.b_spin), 
            "h": self._get_si(self.h_spin),
            "H": self._get_si(self.i_h_spin), 
            "w_top": self._get_si(self.i_wtop_spin),
            "t_top": self._get_si(self.i_ttop_spin), 
            "t_web": self._get_si(self.i_tw_spin),
            "w_bot": self._get_si(self.i_wbot_spin), 
            "t_bot": self._get_si(self.i_tbot_spin),
                                
            "circ_d": self._get_si(self.circ_d_spin),
            "oct_d": self._get_si(self.oct_d_spin),
            "pipe_d": self._get_si(self.pipe_d_spin), 
            "pipe_t": self._get_si(self.pipe_t_spin),
            "tube_d": self._get_si(self.tube_d_spin), 
            "tube_b": self._get_si(self.tube_b_spin),
            "tube_tf": self._get_si(self.tube_tf_spin), 
            "tube_tw": self._get_si(self.tube_tw_spin),
            "trap_d": self._get_si(self.trap_d_spin), 
            "trap_btop": self._get_si(self.trap_btop_spin),
            "trap_bbot": self._get_si(self.trap_bbot_spin),
            "tee_h": self._get_si(self.tee_h_spin),
            "tee_bw": self._get_si(self.tee_bw_spin),
            "tee_bf": self._get_si(self.tee_bf_spin),
            "tee_tf": self._get_si(self.tee_tf_spin),
            "tee_off": self._get_si(self.tee_off_spin),
        }

        rebars = []
        tie_geometry = {"paths": [], "segments": [], "layout": "", "note": ""}
        bar_note = ""
        if self.pending_reinforcement:
            reinf = self.pending_reinforcement
            
            def get_dia(bar_id, fallback):
                for r in getattr(self.model, "rebar_sizes", []):
                    if r["id"] == bar_id: return r.get("diameter") if st == "oct" else r["diameter"]
                return fallback
                
            long_dia = get_dia(reinf.long_bar_size, None if st == "oct" else 0.02)
            tie_dia = get_dia(reinf.tie_bar_size, None if st == "oct" else 0.01)
            oct_preview_available = (st != "oct" or all(
                isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(value) and value > 0 for value in (long_dia, tie_dia)))
            if st == "oct":
                cover, count = reinf.clear_cover, reinf.num_bars_circ
                oct_preview_available = (oct_preview_available and all(
                    isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
                    for value in (cover, count)) and cover >= 0 and count >= 2 and float(count).is_integer())
            if not oct_preview_available:
                tie_geometry["note"] = "Octagonal reinforcement preview requires explicit bar diameters, nonnegative cover and integer bar count."
                long_dia = tie_dia = 0.
            
            eff_cover = (reinf.clear_cover + tie_dia + (long_dia / 2.0)) if oct_preview_available else 0.
            
            if st == "rect" and reinf.config == "rectangular" and reinf.design_type == "column":
                b = self._get_si(self.b_spin)
                h = self._get_si(self.h_spin)
                
                opensees = str(getattr(self.model, "analysis_engine", "native")).lower() == "opensees"
                c2, c3 = rectangular_covers(reinf, opensees=opensees)
                eff2, eff3 = c2 + tie_dia + long_dia / 2, c3 + tie_dia + long_dia / 2
                y_min, y_max = -b/2 + eff2, b/2 - eff2
                z_min, z_max = -h/2 + eff3, h/2 - eff3
                # OpenSees assigns 2dir along width and 3dir along depth. Keep
                # the native generator's existing face-count interpretation.
                n_width, n_depth = ((reinf.num_bars_2dir, reinf.num_bars_3dir)
                                    if opensees else
                                    (reinf.num_bars_3dir, reinf.num_bars_2dir))
                if opensees and uses_longitudinal_bar_gaps(reinf):
                    try:
                        along2, along3 = opensees_rectangular_bar_stations(b, h, reinf, tie_dia, long_dia)
                        for y in along2:
                            rebars += [(y, along3[-1], long_dia), (y, along3[0], long_dia)]
                        for z in along3[1:-1]:
                            rebars += [(along2[0], z, long_dia), (along2[-1], z, long_dia)]
                    except ValueError as error:
                        bar_note = f"Invalid longitudinal bar spacing: {error}"
                elif n_width >= 2 and n_depth >= 2 and y_min < y_max and z_min < z_max:
                                                 
                    for i in range(n_width):
                        y = y_min + i * (y_max - y_min) / (n_width - 1)
                        rebars.append((y, z_max, long_dia))
                        rebars.append((y, z_min, long_dia))
                                                            
                    for i in range(1, n_depth - 1):
                        z = z_min + i * (z_max - z_min) / (n_depth - 1)
                        rebars.append((y_min, z, long_dia))
                        rebars.append((y_max, z, long_dia))
                        
            elif st in ("circ", "oct") and oct_preview_available and reinf.config == "circular" and reinf.design_type == "column":
                d = self._get_si(self.oct_d_spin if st == "oct" else self.circ_d_spin)
                n = int(reinf.num_bars_circ) if st == "oct" else reinf.num_bars_circ
                if n >= 2 and d > 2*eff_cover:
                    r_reinf = d/2 - eff_cover
                    for i in range(n):
                        theta = 2.0 * math.pi * i / n
                        rebars.append((r_reinf * math.cos(theta), r_reinf * math.sin(theta), long_dia))

            elif st == "tee" and reinf.design_type == "beam":
                try:
                    g = tee_geometry(p["tee_h"], p["tee_bf"], p["tee_tf"], p["tee_bw"], p["tee_off"])
                except ValueError:
                    g = None
                if g is not None:
                    h_t, tf_t, bw_t = g["h"], g["t_flange"], g["b_web"]
                    bl_t, br_t = g["b_left"], g["b_right"]
                    yc_t, zc_t = g["y_c"], g["z_c"]
                    y_lo, y_hi = -0.5 * bw_t + reinf.cover_side - yc_t, 0.5 * bw_t - reinf.cover_side - yc_t
                    for cnt, sz, z_ref in (
                        (reinf.top_bar_count, reinf.top_bar_size, h_t - reinf.cover_top),
                        (reinf.bottom_bar_count, reinf.bottom_bar_size, reinf.cover_bottom),
                    ):
                        if cnt > 0 and 0.0 < z_ref < h_t:
                            dia_b = get_dia(sz, 0.02)
                            if cnt == 1:
                                ys_b = [-yc_t]
                            elif y_hi >= y_lo:
                                ys_b = [y_lo + (y_hi - y_lo) * i / (cnt - 1) for i in range(cnt)]
                            else:
                                ys_b = []
                            for y_b in ys_b:
                                rebars.append((y_b, z_ref - zc_t, dia_b))
                    wings = []
                    if bl_t > 0.0:
                        wings.append((-0.5 * bw_t - bl_t, -0.5 * bw_t, bl_t))
                    if br_t > 0.0:
                        wings.append((0.5 * bw_t, 0.5 * bw_t + br_t, br_t))
                    if wings:
                        cs_top = reinf.cover_top if getattr(reinf, "slab_cover_top", None) is None else reinf.slab_cover_top
                        cs_bot = min(reinf.cover_top, 0.5 * tf_t) if getattr(reinf, "slab_cover_bottom", None) is None else reinf.slab_cover_bottom
                        for cnt, sz, z_ref in (
                            (getattr(reinf, "slab_top_bar_count", 0), getattr(reinf, "slab_top_bar_size", ""), h_t - cs_top),
                            (getattr(reinf, "slab_bottom_bar_count", 0), getattr(reinf, "slab_bottom_bar_size", ""), h_t - tf_t + cs_bot),
                        ):
                            if cnt <= 0 or not (h_t - tf_t < z_ref < h_t):
                                continue
                            dia_s = get_dia(sz, 0.012)
                            ivs = [(lo + min(reinf.cover_side, 0.25 * wlen), hi - min(reinf.cover_side, 0.25 * wlen), wlen)
                                   for lo, hi, wlen in wings]
                            if len(ivs) == 1:
                                lo, hi, _ = ivs[0]
                                ys_ref = [0.5 * (lo + hi)] if cnt == 1 else [lo + (hi - lo) * i / (cnt - 1) for i in range(cnt)]
                            else:
                                (lo_l, hi_l, len_l), (lo_r, hi_r, len_r) = ivs
                                if cnt == 1:
                                    lo, hi = (lo_r, hi_r) if len_r >= len_l else (lo_l, hi_l)
                                    ys_ref = [0.5 * (lo + hi)]
                                else:
                                    n_l = max(1, min(cnt - 1, round(cnt * len_l / (len_l + len_r))))
                                    n_r = cnt - n_l
                                    ys_l = [0.5 * (lo_l + hi_l)] if n_l == 1 else [lo_l + (hi_l - lo_l) * i / (n_l - 1) for i in range(n_l)]
                                    ys_r = [0.5 * (lo_r + hi_r)] if n_r == 1 else [lo_r + (hi_r - lo_r) * i / (n_r - 1) for i in range(n_r)]
                                    ys_ref = ys_l + ys_r
                            for y_ref in ys_ref:
                                rebars.append((y_ref - yc_t, z_ref - zc_t, dia_s))

            if ((st == "rect" and reinf.config == "rectangular") or
                    (st in ("circ", "oct") and oct_preview_available and reinf.config == "circular")):
                shape = ({"type": "rectangular", "b": p["b"], "h": p["h"]}
                         if st == "rect" else {"type": "octagonal" if st == "oct" else "circular",
                                                "d": p["oct_d"] if st == "oct" else p["circ_d"]})
                open_sees = str(getattr(self.model, "analysis_engine", "native")).lower() == "opensees"
                material = self.model.materials.get(self.mat_combo.currentText())
                default_law = None if open_sees and material is None else "Mander"
                tie_geometry = section_tie_geometry(
                    shape, reinf,
                    {bar["id"]: bar["diameter"] for bar in getattr(self.model, "rebar_sizes", [])},
                    opensees=open_sees,
                    confinement_model=getattr(getattr(material, "nonlinear", None), "os_confinement_model", default_law),
                )

        p["rebars"] = rebars
        p["tie_geometry"] = tie_geometry

        has_reinforcement = bool(rebars or tie_geometry["paths"] or tie_geometry["segments"])
        self.preview_reinforcement_legend.setVisible(has_reinforcement)
        drawing_note = bar_note or tie_geometry["note"]
        self.preview_tie_details.setText(drawing_note)
        self.preview_tie_details.setVisible(bool(drawing_note))
        actionable = (tie_geometry.get("stale") or
                      any(word in drawing_note.lower() for word in ("undefined", "invalid", "incomplete", "requires", "needs", "nonnegative")))
        if actionable:
            preview_note = drawing_note
        elif "nearest-integer" in drawing_note:
            preview_note = "Schematic ties; fractional leg counts."
        elif tie_geometry.get("ignored_paths"):
            preview_note = "Mander: stored hoop coordinates ignored."
        elif tie_geometry["segments"]:
            preview_note = "Schematic cross-ties."
        elif tie_geometry.get("custom"):
            preview_note = "Custom hoop centerlines."
        else:
            preview_note = ""
        self.preview_tie_note.setText(preview_note)
        self.preview_tie_note.setMinimumHeight(
            max(0, self.preview_tie_note.heightForWidth(self.preview_tie_note.width()))
            if preview_note else 0
        )
        self.preview_tie_note.setVisible(bool(preview_note))
        self.preview_widget.setToolTip(
            "Dashed lines show transverse reinforcement centerlines. " + tie_geometry["note"]
            if has_reinforcement else ""
        )

        self.preview_widget.update_params(p)

    def pick_color(self):
        r, g, b = [int(c*255) for c in self.selected_color[:3]]
        c = QColorDialog.getColor(QColor(r,g,b), self, "Select Color")
        if c.isValid():
            self.selected_color = (c.redF(), c.greenF(), c.blueF(), 1.0)
            self.update_color_button()

    def update_color_button(self):
        r, g, b = [int(c*255) for c in self.selected_color[:3]]
        self.btn_color.setStyleSheet(f"background-color: rgb({r},{g},{b}); border: 1px solid gray;")
        self.update_preview()

    def show_modifiers(self):
        d = SectionModifiersDialog(self.current_modifiers, self)
        if d.exec(): self.current_modifiers = d.modifiers

    def save(self):
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Error", "Please enter a Section Name.")
            return
        
        original_name = self.section_data.name if self.section_data else None
        if is_duplicate_name(name, self.model.sections, original_name):
            QMessageBox.warning(
                self,
                "Duplicate Name",
                f"A section named '{name}' already exists.\nPlease choose a different name.",
            )
            return

        mat_name = self.mat_combo.currentText()
        if not mat_name:
            QMessageBox.critical(self, "Material Missing", "No Material Selected!")
            return

        if original_name and original_name in self.model.sections:
            ok_ren, msg_ren = check_section_rename_allowed(self.model, original_name, name)
            if not ok_ren:
                QMessageBox.warning(self, "Section Referenced", msg_ren)
                return
            ok_mat, msg_mat = check_section_material_change_allowed(self.model, original_name, mat_name)
            if not ok_mat:
                QMessageBox.warning(self, "Material Change Blocked", msg_mat)
                return
        
        mat = self.model.materials[mat_name]
        
        exact_props = None
        if self.section_data:
            exact_props = {
                'A': self.section_data.A,
                'J': self.section_data.J,
                'I22': self.section_data.I22,
                'I33': self.section_data.I33,
                'As2': self.section_data.Asy,
                'As3': self.section_data.Asz
            }

        idx = self.type_combo.currentIndex()
        
        if idx == 0:               
            sec = RectangularSection(
                name, mat, 
                self._get_si(self.b_spin), 
                self._get_si(self.h_spin)
            )
        
        elif idx == 1:             
            sec = ISection(
                name, mat, 
                self._get_si(self.i_h_spin), 
                self._get_si(self.i_wtop_spin), 
                self._get_si(self.i_ttop_spin),
                self._get_si(self.i_wbot_spin), 
                self._get_si(self.i_tbot_spin), 
                self._get_si(self.i_tw_spin),
                props=exact_props
            )

        elif idx == 2:            
            sec = CircularSection(
                name, mat, 
                self._get_si(self.circ_d_spin)
            )
            
        elif idx == 3:        
            sec = PipeSection(
                name, mat, 
                self._get_si(self.pipe_d_spin), 
                self._get_si(self.pipe_t_spin)
            )
            
        elif idx == 4:        
            sec = TubeSection(
                name, mat, 
                self._get_si(self.tube_d_spin), 
                self._get_si(self.tube_b_spin), 
                self._get_si(self.tube_tf_spin), 
                self._get_si(self.tube_tw_spin)
            )
            
        elif idx == 5:               
            sec = TrapezoidalSection(
                name, mat, 
                self._get_si(self.trap_d_spin), 
                self._get_si(self.trap_btop_spin), 
                self._get_si(self.trap_bbot_spin)
            )

        elif idx == 6:           
            props = {
                'A':   self._get_si(self.gen_a),
                'J':   self._get_si(self.gen_j),
                'I33': self._get_si(self.gen_i33),
                'I22': self._get_si(self.gen_i22),
                'Asy': self._get_si(self.gen_as2),
                'Asz': self._get_si(self.gen_as3)
            }
            sec = GeneralSection(name, mat, props)
            
        elif idx == 7:
            try:
                sec = self._octagonal_section(name, mat)
            except (TypeError, ValueError) as exc:
                self._octagonal_unavailable(exc)
                return

        elif idx == 8:
            try:
                sec = TeeSection(
                    name, mat,
                    self._get_si(self.tee_h_spin),
                    self._get_si(self.tee_bf_spin),
                    self._get_si(self.tee_tf_spin),
                    self._get_si(self.tee_bw_spin),
                    flange_offset=self._get_si(self.tee_off_spin),
                )
            except ValueError as exc:
                QMessageBox.warning(self, "Invalid Dimensions", str(exc))
                return

        sec.color = self.selected_color
        sec.modifiers = self.current_modifiers.copy()

        if idx in (0, 2, 5, 7, 8):
            sec.reinforcement = self.pending_reinforcement

        self.model.add_section(sec)
        
        count = 0
        for element in self.model.elements.values():
            if element.section.name == name:
                element.section = sec
                count += 1
        for other_sec in self.model.sections.values():
            if is_nonprismatic_section(other_sec) and name in other_sec.referenced_section_names():
                other_sec.sync_summary(self.model.sections)
        if count > 0: print(f"Updated {count} elements.")

        self.accept()

    def show_properties(self):
        dummy_mat = Material("Temp", 1, 0.2, 7850, "steel")
        temp_name = self.name_edit.text() if self.name_edit.text() else "TempSec"
        
        idx = self.type_combo.currentIndex()
        
        exact_props = None
        if self.section_data:
            exact_props = {
                'A': self.section_data.A,
                'J': self.section_data.J,
                'I22': self.section_data.I22,
                'I33': self.section_data.I33,
                'As2': self.section_data.Asy,
                'As3': self.section_data.Asz
            }
                                                         
        if idx == 0:
            sec = RectangularSection(temp_name, dummy_mat, self._get_si(self.b_spin), self._get_si(self.h_spin))
        elif idx == 1:
            sec = ISection(temp_name, dummy_mat, 
                        self._get_si(self.i_h_spin), self._get_si(self.i_wtop_spin), 
                        self._get_si(self.i_ttop_spin), self._get_si(self.i_wbot_spin), 
                        self._get_si(self.i_tbot_spin), self._get_si(self.i_tw_spin),
                        props=exact_props)   
        elif idx == 2:
            sec = CircularSection(temp_name, dummy_mat, self._get_si(self.circ_d_spin))
        elif idx == 3:
            sec = PipeSection(temp_name, dummy_mat, self._get_si(self.pipe_d_spin), self._get_si(self.pipe_t_spin))
        elif idx == 4:
            sec = TubeSection(temp_name, dummy_mat, self._get_si(self.tube_d_spin), self._get_si(self.tube_b_spin), self._get_si(self.tube_tf_spin), self._get_si(self.tube_tw_spin))
        elif idx == 5:
            sec = TrapezoidalSection(temp_name, dummy_mat, self._get_si(self.trap_d_spin), self._get_si(self.trap_btop_spin), self._get_si(self.trap_bbot_spin))
        elif idx == 6:          
            props = {
                'A': self._get_si(self.gen_a), 'J': self._get_si(self.gen_j),
                'I33': self._get_si(self.gen_i33), 'I22': self._get_si(self.gen_i22),
                'Asy': self._get_si(self.gen_as2), 'Asz': self._get_si(self.gen_as3)
            }
            sec = GeneralSection(temp_name, dummy_mat, props)
            
        elif idx == 7:
            try:
                sec = self._octagonal_section(temp_name, dummy_mat)
            except (TypeError, ValueError) as exc:
                self._octagonal_unavailable(exc)
                return

        elif idx == 8:
            try:
                sec = TeeSection(
                    temp_name, dummy_mat,
                    self._get_si(self.tee_h_spin),
                    self._get_si(self.tee_bf_spin),
                    self._get_si(self.tee_tf_spin),
                    self._get_si(self.tee_bw_spin),
                    flange_offset=self._get_si(self.tee_off_spin),
                )
            except ValueError as exc:
                QMessageBox.warning(self, "Invalid Dimensions", str(exc))
                return

        u_len = self.combo_length.currentText()
        props = {
            "A": sec.A, 
            "J": sec.J, 
            "I33": sec.I33,                       
            "I22": sec.I22,                       
            "As2": sec.Asy,                                    
            "As3": sec.Asz,                                    
            "S33": sec.S33,                       
            "S22": sec.S22,                       
            "Z33": sec.Z33,                       
            "Z22": sec.Z22,                       
            "r33": sec.r33,                       
            "r22": sec.r22                        
        }
        SectionPropertiesInfoDialog(props, length_unit=u_len, parent=self).exec()

    def _octagonal_unavailable(self, exc):
        self._oct_unavailable_depth = self._get_si(self.oct_d_spin)
        self.lbl_oct_reason.setText(" ".join(str(exc).splitlines()))
        self.btn_ok.setEnabled(False)
        self.btn_props.setEnabled(False)

    def _octagonal_section(self, name, material):
        depth = self._get_si(self.oct_d_spin)
        saved = self.section_data
        props = None
        if isinstance(saved, OctagonalSection) and depth == saved.d:
            props = {"J": saved.J, "As2": saved.Asy, "As3": saved.Asz}
        return OctagonalSection(name, material, depth, props=props)

    def load_section_data(self):
        self.name_edit.setText(self.section_data.name)
        self.selected_color = self.section_data.color
        self.current_modifiers = self.section_data.modifiers.copy()
        
        idx = self.mat_combo.findText(self.section_data.material.name)
        if idx >= 0: self.mat_combo.setCurrentIndex(idx)
        
        scale = self._l_scale
        
        if isinstance(self.section_data, RectangularSection):
            self.type_combo.setCurrentIndex(0)
            self.b_spin.setValue(self.section_data.b * scale)
            self.h_spin.setValue(self.section_data.h * scale)
            
        elif isinstance(self.section_data, ISection):
            self.type_combo.setCurrentIndex(1)
            self.i_h_spin.setValue(self.section_data.h * scale)
            self.i_wtop_spin.setValue(self.section_data.w_top * scale)
            self.i_ttop_spin.setValue(self.section_data.t_top * scale)
            self.i_tw_spin.setValue(self.section_data.t_web * scale)
            self.i_wbot_spin.setValue(self.section_data.w_bot * scale)
            self.i_tbot_spin.setValue(self.section_data.t_bot * scale)

        elif isinstance(self.section_data, CircularSection):
            self.type_combo.setCurrentIndex(2)
            self.circ_d_spin.setValue(self.section_data.d * scale)
            
        elif isinstance(self.section_data, OctagonalSection):
            self.type_combo.setCurrentIndex(7)
            self.oct_d_spin.setValue(self.section_data.d * scale)

        elif isinstance(self.section_data, PipeSection):
            self.type_combo.setCurrentIndex(3)
            self.pipe_d_spin.setValue(self.section_data.d * scale)
            self.pipe_t_spin.setValue(self.section_data.t * scale)
            
        elif isinstance(self.section_data, TubeSection):
            self.type_combo.setCurrentIndex(4)
            self.tube_d_spin.setValue(self.section_data.d * scale)
            self.tube_b_spin.setValue(self.section_data.b * scale)
            self.tube_tf_spin.setValue(self.section_data.tf * scale)
            self.tube_tw_spin.setValue(self.section_data.tw * scale)
            
        elif isinstance(self.section_data, TrapezoidalSection):
            self.type_combo.setCurrentIndex(5)
            self.trap_d_spin.setValue(self.section_data.d * scale)
            self.trap_btop_spin.setValue(self.section_data.w_top * scale)
            self.trap_bbot_spin.setValue(self.section_data.w_bot * scale)

        elif isinstance(self.section_data, TeeSection):
            self.type_combo.setCurrentIndex(8)
            self.tee_h_spin.setValue(self.section_data.h * scale)
            self.tee_bw_spin.setValue(self.section_data.b_web * scale)
            self.tee_bf_spin.setValue(self.section_data.b_flange * scale)
            self.tee_tf_spin.setValue(self.section_data.t_flange * scale)
            self.tee_off_spin.setValue(self.section_data.flange_offset * scale)

        elif isinstance(self.section_data, ArbitrarySection):
            self.type_combo.setEnabled(False)
            self.stack.setEnabled(False)
            self.mat_combo.setEnabled(False)
            self.name_edit.setEnabled(False)
            self.btn_ok.setEnabled(False)
            self.btn_designer.setText("Open in Section Designer…")
            self.preview_widget.update_params({
                "type": "arbitrary",
                "color": self.selected_color,
                "vertices": self.section_data.get_shape_coords(),
            })
            return                            

        elif isinstance(self.section_data, GeneralSection):
            self.type_combo.setCurrentIndex(6)
            self.gen_a.setValue(getattr(self.section_data, 'A', 0.0) * (scale**2))
            self.gen_j.setValue(getattr(self.section_data, 'J', 0.0) * (scale**4))
            
            self.gen_i33.setValue(getattr(self.section_data, 'I33', 0.0) * (scale**4)) 
            self.gen_i22.setValue(getattr(self.section_data, 'I22', 0.0) * (scale**4)) 
            self.gen_as2.setValue(getattr(self.section_data, 'Asy', 0.0) * (scale**2)) 
            self.gen_as3.setValue(getattr(self.section_data, 'Asz', 0.0) * (scale**2))

        self.pending_reinforcement = getattr(self.section_data, "reinforcement", None)

SHAPE_ROLE = Qt.ItemDataRole.UserRole + 1


def _section_type_label(sec):
    for cls, label in ((NonprismaticSection, "Nonprismatic"),
                       (RectangularSection, "Rectangular"),
                       (TeeSection, "T / L Flanged"),
                       (ISection, "I / Wide Flange"),
                       (CircularSection, "Circular"),
                       (OctagonalSection, "Regular Octagonal"),
                       (PipeSection, "Pipe"),
                       (TubeSection, "Tube"),
                       (TrapezoidalSection, "Trapezoidal"),
                       (ArbitrarySection, "Section Designer"),
                       (GeneralSection, "General")):
        if isinstance(sec, cls):
            return label
    return type(sec).__name__


def section_outline(sec):
    """Display-only outline of a section as a QPainterPath, or None when it has no geometry.

    Drawn the same way as SectionPreviewWidget (width horizontal, depth vertical),
    then normalised so the longest side is 1.0 and the centre of its bounding box
    is the origin. The delegate only has to scale it into the cell.
    """
    try:
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.OddEvenFill)

        def poly(points):
            path.addPolygon(QPolygonF([QPointF(x, y) for x, y in points]))
            path.closeSubpath()

        if isinstance(sec, RectangularSection):
            path.addRect(QRectF(-sec.b / 2, -sec.h / 2, sec.b, sec.h))
        elif isinstance(sec, ISection):
            H, wt, wb = sec.h, sec.w_top, sec.w_bot
            tt, tb, tw = sec.t_top, sec.t_bot, sec.t_web
            poly([(-wt / 2, -H / 2), (wt / 2, -H / 2), (wt / 2, -H / 2 + tt),
                  (tw / 2, -H / 2 + tt), (tw / 2, H / 2 - tb), (wb / 2, H / 2 - tb),
                  (wb / 2, H / 2), (-wb / 2, H / 2), (-wb / 2, H / 2 - tb),
                  (-tw / 2, H / 2 - tb), (-tw / 2, -H / 2 + tt), (-wt / 2, -H / 2 + tt)])
        elif isinstance(sec, CircularSection):
            path.addEllipse(QPointF(0, 0), sec.d / 2, sec.d / 2)
        elif isinstance(sec, OctagonalSection):
            from core.octagonal_geometry import octagon_vertices
            poly([(y, -z) for y, z in octagon_vertices(sec.d)])
        elif isinstance(sec, PipeSection):
            path.addEllipse(QPointF(0, 0), sec.d / 2, sec.d / 2)
            if sec.d > 2 * sec.t:
                r = sec.d / 2 - sec.t
                path.addEllipse(QPointF(0, 0), r, r)
        elif isinstance(sec, TubeSection):
            path.addRect(QRectF(-sec.b / 2, -sec.d / 2, sec.b, sec.d))
            if sec.d > 2 * sec.tf and sec.b > 2 * sec.tw:
                bi, di = sec.b - 2 * sec.tw, sec.d - 2 * sec.tf
                path.addRect(QRectF(-bi / 2, -di / 2, bi, di))
        elif isinstance(sec, TrapezoidalSection):
            poly([(-sec.w_top / 2, -sec.d / 2), (sec.w_top / 2, -sec.d / 2),
                  (sec.w_bot / 2, sec.d / 2), (-sec.w_bot / 2, sec.d / 2)])
        elif isinstance(sec, TeeSection):
            poly([(v[0], -v[1]) for v in sec.get_shape_coords()])
        elif isinstance(sec, ArbitrarySection):
            verts = sec.get_shape_coords()
            if not verts:
                return None
            poly([(v[0], -v[1]) for v in verts])
        elif isinstance(sec, NonprismaticSection):
            poly([(-0.5, -0.32), (0.5, -0.32), (0.5, 0.32), (0.2, 0.16),
                  (-0.2, 0.16), (-0.5, 0.32)])
        else:
            return None

        box = path.boundingRect()
        span = max(box.width(), box.height())
        if not span > 0:
            return None
        tf = QTransform()
        tf.scale(1.0 / span, 1.0 / span)
        tf.translate(-box.center().x(), -box.center().y())
        return tf.map(path)
    except Exception:
        return None


class SectionShapeDelegate(QStyledItemDelegate):
    """Paint the cached outline; a table row never owns a preview widget."""

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        data = index.data(SHAPE_ROLE)
        if not data:
            return
        path, rgb = data
        rect = option.rect.adjusted(10, 8, -10, -8)
        pal = section_map_palette()
        painter.save()
        painter.setClipRect(option.rect.adjusted(2, 2, -2, -2))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if path is None:
            painter.setPen(QPen(QColor(COLORS["text_secondary"]), 1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(0, 2, 0, -2), 3, 3)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Properties only")
        else:
            side = min(rect.width(), rect.height())
            painter.translate(rect.center().x(), rect.center().y())
            painter.scale(side, side)
            fill = QColor(*rgb, 190)
            pen = QPen(QColor(pal["outline"]), 1.4)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.setBrush(QBrush(fill))
            painter.drawPath(path)
        painter.restore()


class SectionManagerDialog(QDialog):
    """Frame section library. Add/modify/delete apply to the model immediately."""

    def __init__(self, model, parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Frame Sections")
        self.resize(760, 520)
        self.setMinimumSize(560, 360)
        self.model = model

        layout = QVBoxLayout(self)
        actions = QHBoxLayout()
        self.btn_add = QPushButton("Add New...")
        self.btn_add.clicked.connect(self.add_section)
        self.btn_copy = QPushButton("Add Copy...")
        self.btn_copy.clicked.connect(self.copy_section)
        self.btn_mod = QPushButton("Modify/Show...")
        self.btn_mod.clicked.connect(self.modify_section)
        self.btn_del = QPushButton("Delete")
        self.btn_del.setObjectName("danger")
        self.btn_del.clicked.connect(self.delete_section)
        self.btn_assign = QPushButton("Assign to Selected...")
        self.btn_assign.setObjectName("secondary")
        self.btn_assign.clicked.connect(self.assign_section)
        for b in (self.btn_add, self.btn_copy, self.btn_mod, self.btn_del, self.btn_assign):
            actions.addWidget(b)
        actions.addStretch()
        layout.addLayout(actions)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Section", "Shape", "Type", "Material"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(62)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 230)
        self.table.setColumnWidth(1, 130)
        self.shape_delegate = SectionShapeDelegate(self.table)
        self.table.setItemDelegateForColumn(1, self.shape_delegate)
        self.table.itemSelectionChanged.connect(self._update_actions)
        self.table.itemDoubleClicked.connect(lambda _item: self.modify_section())
        layout.addWidget(self.table, 1)

        self.lbl_empty = QLabel("No frame sections. Add a new property to define one.")
        self.lbl_empty.setWordWrap(True)
        layout.addWidget(self.lbl_empty)

        footer = QHBoxLayout()
        self.lbl_status = QLabel()
        footer.addWidget(self.lbl_status)
        footer.addStretch()
        btn_ok = QPushButton("OK")
        btn_ok.setObjectName("primary")
        btn_ok.clicked.connect(self.accept)
        footer.addWidget(btn_ok)
        layout.addLayout(footer)

        self.refresh_list()
        on_theme_changed(self._on_theme_changed)

    def _on_theme_changed(self, _name):
        apply_dialog_style(self)
        self.table.viewport().update()

    def done(self, result):
        off_theme_changed(self._on_theme_changed)
        super().done(result)

    def selected_name(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        return self.table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)

    def _update_actions(self):
        has = self.selected_name() is not None
        self.btn_copy.setEnabled(has)
        self.btn_mod.setEnabled(has)
        self.btn_del.setEnabled(has)
        can_assign = (
            has
            and self.parent() is not None
            and hasattr(self.parent(), "selected_ids")
            and hasattr(self.parent(), "add_command")
        )
        self.btn_assign.setEnabled(can_assign)
        count = len(self.model.sections)
        self.lbl_status.setText(f"{count} section{'s' if count != 1 else ''}"
                                + (" \u00b7 1 selected" if has else ""))

    def refresh_list(self):
        keep_name = self.selected_name()
        keep_row = self.table.currentRow()
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for name, sec in self.model.sections.items():
            row = self.table.rowCount()
            self.table.insertRow(row)
            item = QTableWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setToolTip(name)
            self.table.setItem(row, 0, item)

            color = getattr(sec, "color", None) or (0.5, 0.5, 0.5)
            rgb = tuple(int(c * 255) for c in color[:3])
            shape = QTableWidgetItem("")
            shape.setData(SHAPE_ROLE, (section_outline(sec), rgb))
            self.table.setItem(row, 1, shape)

            self.table.setItem(row, 2, QTableWidgetItem(_section_type_label(sec)))
            material = getattr(getattr(sec, "material", None), "name", "\u2014")
            self.table.setItem(row, 3, QTableWidgetItem(material))

        names = list(self.model.sections)
        if keep_name in names:
            self.table.selectRow(names.index(keep_name))
        elif 0 <= keep_row < self.table.rowCount():
            self.table.selectRow(keep_row)
        elif self.table.rowCount():
            self.table.selectRow(0)
        self.table.blockSignals(False)
        self.lbl_empty.setVisible(not names)
        self._update_actions()

    def copy_section(self):
        """Duplicates the selected section and opens the editor."""
        original_name = self.selected_name()
        if not original_name: return
        original_sec = self.model.sections.get(original_name)
        if not original_sec: return

        import copy
        new_sec = copy.deepcopy(original_sec)

        base_name = original_name + "_Copy"
        idx = 1
        test_name = base_name
        while test_name in self.model.sections:
            test_name = f"{base_name}{idx}"
            idx += 1
        new_sec.name = test_name

        if is_nonprismatic_section(new_sec):
            from app.dialogs.nonprismatic_section_dialog import NonprismaticSectionDialog
            if NonprismaticSectionDialog(self.model, parent=self, section_data=new_sec).exec():
                self.refresh_list()
        elif AddSectionDialog(self.model, parent=self, section_data=new_sec).exec():
            self.refresh_list()

    def assign_section(self):
        parent = self.parent()
        if parent is None or not hasattr(parent, "selected_ids") or not hasattr(parent, "add_command"):
            return
        from app.dialogs.assign_frame_section_dialog import AssignFrameSectionDialog
        AssignFrameSectionDialog(parent, preselected=self.selected_name(), parent=self).exec()

    def add_section(self):
        if not self.model.materials:
            QMessageBox.warning(self, "No Materials", "You must define a Material before defining a Section.")
            return

        dlg = AddFrameSectionPropertyDialog(main_manager=self, parent=self)
        dlg.exec()

    def import_aisc_section(self):
        import sys
        
        if not self.model.materials:
            QMessageBox.warning(self, "No Materials", "You must define a Material before importing.")
            return
        if not any(getattr(m, "mat_type", "").lower() == "steel" for m in self.model.materials.values()):
            QMessageBox.warning(self, "No Steel Material",
                                 "AISC sections are Steel — define a Steel-type material before importing.")
            return

        start_dir = ""
        if getattr(sys, 'frozen', False):
            if hasattr(sys, '_MEIPASS'):
                start_dir = os.path.join(sys._MEIPASS, "resources")
            elif not start_dir:
                start_dir = os.path.join(os.path.dirname(sys.executable), "resources")
        else:
            start_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../resources")

        path, _ = QFileDialog.getOpenFileName(self, "Open Section Database", start_dir, "Excel/CSV Files (*.xlsx *.xls *.csv)")
        if not path: return
        
        try:
            if path.endswith('.csv'): df = pd.read_csv(path)
            else: df = pd.read_excel(path, sheet_name='Database v16.0')
            
            def get_val(row, col):
                return float(row[col]) if col in row else 0.0

            filtered_shapes = []
            
            for index, row in df.iterrows():
                if row.get('Type') == 'W':
                    shape_name = str(row['AISC_Manual_Label.1'])
                    
                    h = get_val(row, 'd.1') / 1000.0
                    bf = get_val(row, 'bf.1') / 1000.0
                    tf = get_val(row, 'tf.1') / 1000.0
                    tw = get_val(row, 'tw.1') / 1000.0
                    
                    shape_data = {
                        'name': shape_name,
                        'h': h, 'w_top': bf, 't_top': tf, 'w_bot': bf, 't_bot': tf, 't_web': tw,
                    }

                    props = {
                        'A': get_val(row, 'A.1') / 1e6,
                        'I22': get_val(row, 'Ix.1') * 1e-6, 
                        'I33': get_val(row, 'Iy.1') * 1e-6, 
                        'J': get_val(row, 'J.1') * 1e-9, 
                        'As3': (h * tw),
                        'As2': (5/6) * (2 * bf * tf) 
                    }
                    
                    shape_data['props'] = props
                    filtered_shapes.append(shape_data)

            sel_dlg = AISCSelectionDialog(filtered_shapes, self)
            if sel_dlg.exec():
                data = sel_dlg.selected_row
                dummy_mat = next(
                    m for m in self.model.materials.values()
                    if getattr(m, "mat_type", "").lower() == "steel"
                )
                
                temp_section = ISection(
                    data['name'], dummy_mat,
                    data['h'], data['w_top'], data['t_top'],
                    data['w_bot'], data['t_bot'], data['t_web'],
                    props=data['props']                                  
                )
                
                if AddSectionDialog(self.model, parent=self, section_data=temp_section).exec():
                    self.refresh_list()

        except Exception as e:
            QMessageBox.critical(self, "Import Error", f"Failed to read file:\n{str(e)}")
            
    def modify_section(self):
        name = self.selected_name()
        if not name: return
        sec = self.model.sections.get(name)
        if not sec: return

        if isinstance(sec, ArbitrarySection):
            dlg = SectionDesignerDialog(self.model, section_data=sec, parent=self)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                result = dlg.result_section
                self.model.sections[result.name] = result
                for el in self.model.elements.values():
                    if el.section.name == name:
                        el.section = result
                for other_sec in self.model.sections.values():
                    if is_nonprismatic_section(other_sec) and result.name in other_sec.referenced_section_names():
                        other_sec.sync_summary(self.model.sections)
                self.refresh_list()
        elif is_nonprismatic_section(sec):
            from app.dialogs.nonprismatic_section_dialog import NonprismaticSectionDialog
            if NonprismaticSectionDialog(self.model, parent=self, section_data=sec).exec():
                self.refresh_list()
        elif AddSectionDialog(self.model, parent=self, section_data=sec).exec():
            self.refresh_list()

    def delete_section(self):
        name = self.selected_name()
        if not name: return

        in_use, msg = check_section_in_use(self.model, name)
        if in_use:
            QMessageBox.warning(self, "Section In Use", msg)
            return

        if QMessageBox.question(self, 'Delete', f"Delete section '{name}'?", 
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            del self.model.sections[name]
            self.refresh_list()
