"""Browse a frame's planned OpenSees mesh without building a solver domain."""

import copy
import math

from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton,
    QSizePolicy, QVBoxLayout,
)
from PyQt6.QtCore import Qt
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure

from app.dialogs.opensees_hinge_results_dialog import _build_geometry, draw_fiber_map
from app.ui.theme import (
    apply_dialog_style, COLORS, on_theme_changed, off_theme_changed,
    PlotNavigator, style_plot_axes,
)
from core.opensees_port.os_fiber_mesh import element_local_axes
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder
from core.units import UNIT_SYSTEMS, make_unit_converter, unit_registry


class OpenSeesPlannedMeshDialog(QDialog):
    """The current per-case settings applied to one selected model frame."""

    def __init__(self, raw_model, settings, parent=None):
        super().__init__(parent)
        self.raw = copy.deepcopy(raw_model)
        self.settings = copy.deepcopy(settings)
        self.nodes = {node["id"]: node for node in self.raw.get("nodes", [])}
        self.elements = {element["id"]: element for element in self.raw.get("elements", [])}
        self.sections = {section["name"]: section for section in self.raw.get("sections", [])}
        self.builder = None
        self.section = None
        self.geometry = None
        self._rendered = {}
        self._centroids = None
        self._theme_connected = False
        self.setWindowTitle("Planned OpenSees Fiber Mesh")
        apply_dialog_style(self)
        bounds = self.screen().availableGeometry()
        self.resize(min(900, int(bounds.width() * .9)), min(740, int(bounds.height() * .9)))
        root = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("Frame"))
        self.combo_frame = QComboBox()
        self.combo_frame.setMinimumContentsLength(24)
        self.combo_frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for element in self.elements.values():
            self.combo_frame.addItem(f"Frame {element['id']} — {element.get('sec_name', 'Unassigned section')}", element["id"])
        row.addWidget(self.combo_frame, 1)
        row.addWidget(QLabel("Units"))
        self.combo_units = QComboBox()
        self.combo_units.addItems(UNIT_SYSTEMS)
        self.combo_units.setCurrentText(self.raw.get("info", {}).get("units") or unit_registry.current_unit_label)
        row.addWidget(self.combo_units)
        root.addLayout(row)
        self.lbl_summary = QLabel()
        self.lbl_summary.setWordWrap(True)
        self.lbl_summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.lbl_summary)
        self.figure = Figure(figsize=(6, 5))
        self.canvas = FigureCanvas(self.figure)
        self.canvas.setMinimumSize(280, 280)
        self.canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.axes = self.figure.add_subplot(111)
        self.navigator = PlotNavigator(self.canvas, self.axes, pan_buttons=(2, 3))
        self.canvas.setToolTip("Mouse wheel: zoom | Right/middle-drag: pan | Double-click: reset view")
        root.addWidget(self.canvas, 1)
        controls = QHBoxLayout()
        self.btn_centroids = QPushButton("Show centroids")
        self.btn_centroids.setCheckable(True)
        self.btn_centroids.toggled.connect(self._centroids_toggled)
        controls.addWidget(self.btn_centroids)
        self.chk_ties = QCheckBox("Show ties")
        self.chk_ties.setChecked(True)
        self.chk_ties.toggled.connect(self._ties_toggled)
        controls.addWidget(self.chk_ties)
        controls.addStretch()
        root.addLayout(controls)
        self.lbl_policy = QLabel()
        self.lbl_policy.setWordWrap(True)
        self.lbl_policy.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.lbl_policy)
        buttons = QHBoxLayout()
        buttons.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        root.addLayout(buttons)
        self.combo_frame.currentIndexChanged.connect(self._frame_changed)
        self.combo_units.currentIndexChanged.connect(self._units_changed)
        self.combo_frame.setEnabled(bool(self.elements))
        try:
            self.builder = NonlinearSectionBuilder(
                self.raw, ops=None, fiber_size_ratio=self.settings.get("fiber_size_ratio", 16),
                fiber_mesh_mode=self.settings.get("fiber_mesh_mode", "grid"),
                strip_bending_depth=self.settings.get("strip_bending_depth", "local3"))
        except Exception as exc:
            self._unavailable(f"The planned fiber mesh could not be read: {exc}")
        self._frame_changed()
        on_theme_changed(self._theme_changed)
        self._theme_connected = True

    def _frame_changed(self, *_):
        self.section = None
        self.geometry = None
        if not self.elements:
            self._unavailable("No frames are defined in this model.")
            return
        if self.builder is None:
            return
        element = self.elements[self.combo_frame.currentData()]
        name = element.get("sec_name")
        try:
            if name not in self.sections:
                raise ValueError("this frame has no supported reinforced-concrete fiber section")
            ends = []
            for node_field, offset_field in (("n1_id", "off_i"), ("n2_id", "off_j")):
                node = self.nodes[element[node_field]]
                ends.append([float(node[axis]) + float(offset) for axis, offset in zip(
                    ("x", "y", "z"), element.get(offset_field, [0., 0., 0.]))])
            beta = float(element.get("beta", 0.)) - math.degrees(
                float(self.sections[name].get("properties", {}).get("theta_p", 0.)))
            axes = element_local_axes(ends[0], ends[1], beta)
            section = self.builder.preview_section(name, local_axes=axes)
            if section is None or not section.get("fibers"):
                raise ValueError("this section does not emit OpenSees concrete/rebar fibers")
            section["element_id"] = element["id"]
            self.section = section
            self.geometry = _build_geometry(None, section)
            mesh = section["fiber_mesh"]
            self.lbl_summary.setText(
                f"{name}: {mesh['concrete_count']} concrete fibers "
                f"({mesh['default_concrete_count']} in default grid), {mesh['fiber_count']} total.")
            self.lbl_policy.setText(mesh["policy"]["reason"])
            self._render()
        except Exception as exc:
            self._unavailable(f"Frame {element['id']} / {name or 'Unassigned section'}: {exc}.")

    def _unavailable(self, message):
        self.section = None
        self.geometry = None
        self._rendered = {}
        self._centroids = None
        self.lbl_summary.setText(message)
        self.lbl_policy.clear()
        self.btn_centroids.setEnabled(False)
        self.chk_ties.setEnabled(False)
        self.axes.clear()
        style_plot_axes(self.figure, self.axes)
        self.axes.set_axis_off()
        self.axes.text(.5, .5, "Fiber mesh unavailable", transform=self.axes.transAxes,
                       ha="center", va="center", color=COLORS["text_secondary"])
        self.canvas.draw_idle()

    def _render(self, preserve_view=False):
        if self.geometry is None:
            return
        limits = (self.axes.get_xlim(), self.axes.get_ylim()) if preserve_view else None
        converter = make_unit_converter(self.combo_units.currentText())
        self.axes.set_axis_on()
        self._rendered = draw_fiber_map(self.figure, self.axes, self.geometry,
                                        self.section["fibers"], converter.length_scale,
                                        self.chk_ties.isChecked())
        points = self._rendered["points"]
        self._centroids = self.axes.scatter(points[:, 0], points[:, 1], s=7,
            color=self._rendered["palette"]["ring"], edgecolors="none", zorder=6,
            visible=self.btn_centroids.isChecked())
        self.btn_centroids.setEnabled(True)
        self.chk_ties.setEnabled(bool(self._rendered["tie_artists"]))
        self.figure.subplots_adjust(left=.04, right=.96, bottom=.04, top=.85)
        if limits:
            self.axes.set_xlim(limits[0])
            self.axes.set_ylim(limits[1])
        else:
            self.navigator.mark_home()
            self.navigator.user_zoomed = False
        self.canvas.draw_idle()

    def _units_changed(self, *_):
        self._render()

    def _centroids_toggled(self, checked):
        if self._centroids is not None:
            self._centroids.set_visible(checked)
            self.canvas.draw_idle()

    def _ties_toggled(self, checked):
        for artist in self._rendered.get("tie_artists", []):
            artist.set_visible(checked)
        label = self._rendered.get("tie_legend_label")
        if label is not None:
            label.set_text("Ties" if checked else "Ties (hidden)")
        self.canvas.draw_idle()

    def _theme_changed(self, _name):
        apply_dialog_style(self)
        if self.geometry is not None:
            self._render(preserve_view=True)
        else:
            self._unavailable(self.lbl_summary.text())

    def _disconnect_theme(self):
        if self._theme_connected:
            off_theme_changed(self._theme_changed)
            self._theme_connected = False

    def closeEvent(self, event):
        self._disconnect_theme()
        super().closeEvent(event)

    def done(self, result):
        self._disconnect_theme()
        super().done(result)
