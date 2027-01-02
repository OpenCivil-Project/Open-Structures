"""Multi-document tab management for Open//Structures.

Design principle: a tab switch is an in-memory Open.
Each open project lives in a ``ProjectDocument`` holding only the small whitelist
of live per-project state that cannot be rebuilt from the model (the live
``StructuralModel``, its ``QUndoStack`` inside ``MainWindow.undo_group``, its
``ModelHistoryController``, its ``ResultMetadataCache``, view/camera/unit
settings, selection lists, view overrides, and results reference).

Switching tabs parks the active document, runs the exact same session teardown
used by File -> Open (``clear_project_session`` + ``_purge_results_and_visuals``),
and adopts the target document through one shared pipeline.
"""
from __future__ import annotations

import copy
import os
import subprocess
import sys
import uuid

from PyQt6.QtCore import QPoint, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QCursor, QUndoGroup, QUndoStack, QVector3D
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTabBar,
    QToolButton,
    QWidget,
)

from app.analysis_result_cache import ResultMetadataCache
from app.model_history_controller import ModelHistoryController
from app.project_session import (
    VIEW_SETTING_KEYS,
    apply_project_view_settings,
    can_change_project,
    clear_project_session,
    project_canvases,
)
from app.ui.theme import COLORS, on_theme_changed
from core.model import StructuralModel


SELECTION_ATTRS = (
    "selected_ids",
    "selected_node_ids",
    "selected_area_ids",
    "selected_link_ids",
    "selected_tendon_ids",
    "selected_cable_ids",
)

_APP_ONLY_GRAPHICS_KEYS = frozenset((
    "glass_strength",
    "glass_transparency",
    "ui_animations",
    "msaa_level",
    "fxaa_strength",
    "antialias",
    "background_color",
    "edge_color",
    "shell_edge_color",
    "ui_theme",
    "extrude_opacity",
))


def _norm_path(path: str | None) -> str | None:
    if not path:
        return None
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _empty_selection() -> dict[str, list]:
    return {attr: [] for attr in SELECTION_ATTRS}


def _empty_results_state() -> dict:
    return {
        "is_locked": False,
        "solver_input_path": None,
        "solver_output_path": None,
        "last_run_mode": None,
        "active_case_data": None,
        "view_deflected": False,
    }


def _filter_model_graphics(graphics: dict | None) -> dict:
    if not isinstance(graphics, dict):
        return {}
    return {
        k: copy.deepcopy(v)
        for k, v in graphics.items()
        if k not in _APP_ONLY_GRAPHICS_KEYS and not str(k).startswith("crosshair_")
    }


def capture_project_view_settings(window) -> dict:
    """Capture per-project viewport/graphics flags without mutating the model.

    Avoid injecting default-valued view keys that were not already present in
    ``window.graphics_settings`` so switching tabs never changes
    ``ModelHistoryController._live_fingerprint()``.
    """
    settings = _filter_model_graphics(getattr(window, "graphics_settings", None))
    cv = getattr(window, "canvas", None)
    if cv is None:
        return settings

    canvas_attr_defaults = (
        ("view_extruded", "view_extruded", False),
        ("show_slabs", "show_slabs", True),
        ("show_joints", "show_joints", True),
        ("show_supports", "show_supports", True),
        ("show_loads", "show_loads", True),
        ("show_local_axes", "show_local_axes", False),
        ("show_joint_local_axes", "show_joint_local_axes", False),
        ("show_area_local_axes", "show_area_local_axes", False),
        ("show_constraints", "show_constraints", True),
        ("show_releases", "show_releases", True),
        ("load_type_filter", "load_type_filter", "both"),
        ("visible_load_patterns", "visible_load_patterns", []),
        ("show_ghost_structure", "show_ghost_structure", True),
        ("show_hinges", "show_hinges", True),
        ("show_opensees_sections", "show_opensees_sections", False),
        ("opensees_section_case", "opensees_section_case", None),
        ("tributary_loads", "show_tributary_loads", False),
        ("tributary_heatmap", "show_tributary_heatmap", False),
        ("tributary_mesh", "show_tributary_mesh", False),
    )
    for key, attr, default in canvas_attr_defaults:
        if hasattr(cv, attr):
            val = getattr(cv, attr)
            if isinstance(val, (list, tuple)):
                val = list(val)
            if key in settings or val != default:
                settings[key] = val

    if getattr(cv, "reaction_diagram_active", False):
        grid_val = bool(getattr(cv, "_pre_reaction_was_grid", getattr(cv, "show_grid", True)))
    elif getattr(cv, "_pre_force_was_grid", False):
        grid_val = True
    else:
        grid_val = bool(getattr(cv, "show_grid", True))
    if "show_grid" in settings or grid_val is not True:
        settings["show_grid"] = grid_val
    return settings


def capture_canvas_camera(canvas) -> dict | None:
    """Capture camera opts, ArcballCamera targets, and 2D plane state."""
    if canvas is None or not hasattr(canvas, "opts"):
        return None
    cam = getattr(canvas, "camera", None)
    if cam is not None:
        anim = getattr(cam, "anim", None)
        if anim is not None:
            try:
                anim.stop()
            except RuntimeError:
                pass
    opts = canvas.opts
    center = opts.get("center", QVector3D(0.0, 0.0, 0.0))
    if isinstance(center, QVector3D):
        center_tuple = (float(center.x()), float(center.y()), float(center.z()))
    else:
        center_tuple = (float(center[0]), float(center[1]), float(center[2]))
    piv = getattr(cam, "pivot_point", None) if cam is not None else None
    if isinstance(piv, QVector3D):
        pivot_tuple = (float(piv.x()), float(piv.y()), float(piv.z()))
    elif piv is not None:
        pivot_tuple = (float(piv[0]), float(piv[1]), float(piv[2]))
    else:
        pivot_tuple = None
    return {
        "center": center_tuple,
        "pivot_point": pivot_tuple,
        "distance": float(opts.get("distance", 10.0)),
        "azimuth": float(opts.get("azimuth", -135.0)),
        "elevation": float(opts.get("elevation", 30.0)),
        "fov": float(opts.get("fov", 60.0)),
        "model_scale": getattr(cam, "_model_scale", None) if cam is not None else None,
        "view_mode": getattr(canvas, "_view_mode", "3D"),
        "grid_index": int(getattr(canvas, "_grid_index", 0)),
        "plane_state": int(getattr(canvas, "_plane_state", 0)),
        "active_view_plane": copy.deepcopy(getattr(canvas, "active_view_plane", None)),
        "show_ghost_structure": bool(getattr(canvas, "show_ghost_structure", True)),
    }


def restore_canvas_camera(window, canvas, state: dict | None, is_active_canvas: bool = True) -> None:
    """Restore camera opts, ArcballCamera targets, and 2D plane state instantaneously."""
    if canvas is None or not state or not hasattr(canvas, "opts"):
        return
    cam = getattr(canvas, "camera", None)
    if cam is not None:
        anim = getattr(cam, "anim", None)
        if anim is not None:
            try:
                anim.stop()
            except RuntimeError:
                pass

    cx, cy, cz = state["center"]
    dist = float(state["distance"])
    az = float(state["azimuth"])
    el = float(state["elevation"])
    fov = float(state["fov"])

    canvas.opts["center"] = QVector3D(cx, cy, cz)
    canvas.opts["distance"] = dist
    canvas.opts["azimuth"] = az
    canvas.opts["elevation"] = el
    canvas.opts["fov"] = fov

    if cam is not None:
        cam._model_scale = state.get("model_scale")
        piv = state.get("pivot_point")
        if hasattr(cam, "set_pivot"):
            cam.set_pivot(QVector3D(*piv) if piv is not None else None)
        else:
            cam.pivot_point = QVector3D(*piv) if piv is not None else None
        cam.t_center = QVector3D(cx, cy, cz)
        cam.t_dist = dist
        cam.t_az = az
        cam.t_el = el
        cam.last_c_az = az
        cam.last_c_el = el
        cam.last_c_d = dist

    view_mode = state.get("view_mode", "3D")
    plane_state = int(state.get("plane_state", 0))
    canvas._view_mode = view_mode
    canvas._grid_index = int(state.get("grid_index", 0))
    canvas._plane_state = plane_state
    canvas.active_view_plane = copy.deepcopy(state.get("active_view_plane"))
    canvas.show_ghost_structure = bool(state.get("show_ghost_structure", True))
    canvas._zoom_hit_cache = None

    if is_active_canvas:
        reset_fn = getattr(window, "_reset_plane_buttons", None)
        if reset_fn is not None:
            reset_fn()
        canvas._plane_state = plane_state
        if view_mode in ("XY", "XZ", "YZ") and plane_state > 0:
            btn = getattr(window, f"btn_{view_mode.lower()}", None)
            if btn is not None:
                btn.setChecked(True)
            set_state = getattr(window, "_set_plane_button_state", None)
            if set_state is not None:
                set_state(view_mode, plane_state)

    try:
        canvas.update()
    except RuntimeError:
        pass


class ProjectDocument:
    """Per-tab document holding only live state that cannot be rebuilt from disk."""

    def __init__(
        self,
        window,
        model: StructuralModel,
        undo_group: QUndoGroup,
        file_path: str | None = None,
        unit_system: str | None = None,
        view_settings: dict | None = None,
    ):
        self.doc_id: str = uuid.uuid4().hex
        self.model: StructuralModel = model
        self.undo_stack: QUndoStack = QUndoStack(undo_group)
        undo_group.addStack(self.undo_stack)
        self.history_controller: ModelHistoryController = ModelHistoryController(window)
        self.result_metadata_cache: ResultMetadataCache = ResultMetadataCache()
        self.file_path: str | None = file_path if file_path is not None else getattr(model, "file_path", None)
        if self.file_path:
            self.model.file_path = self.file_path

        default_units = getattr(model, "saved_unit_system", None)
        if not default_units and hasattr(window, "combo_units"):
            default_units = window.combo_units.currentText()
        self.unit_system: str = unit_system or default_units or "kN, m, C"

        if view_settings is not None:
            self.view_settings: dict = copy.deepcopy(view_settings)
        else:
            self.view_settings = _filter_model_graphics(getattr(model, "graphics_settings", None))

        self.camera_state: dict | None = None
        self.selection: dict[str, list] = _empty_selection()
        self.prev_selection: dict[str, list] | None = None
        self.view_overrides: dict = {}
        self.results_state: dict = _empty_results_state()

        # Soft outdated-results tracking
        self.had_analysis_run: bool = False
        self.analysis_undo_index: int | None = None
        self.untracked_edit_since_analysis: bool = False
        self.banner_dismissed_at_index: int | None = None

        # Autosave / recovery tracking
        self.force_dirty: bool = False
        self.last_autosaved_undo_index: tuple[int, bool] | None = None

    def is_dirty(self) -> bool:
        try:
            return bool(self.force_dirty) or (not self.undo_stack.isClean())
        except RuntimeError:
            return bool(self.force_dirty)

    def is_untouched_untitled(self) -> bool:
        return (
            not self.file_path
            and not self.is_dirty()
            and self.undo_stack.count() == 0
            and not self.had_analysis_run
            and len(getattr(self.model, "elements", {}) or {}) == 0
            and len(getattr(self.model, "area_elements", {}) or {}) == 0
        )

    def base_title(self) -> str:
        if self.file_path:
            return os.path.basename(self.file_path)
        return getattr(self.model, "name", None) or "Untitled"

    def display_title(self) -> str:
        title = self.base_title()
        return f"{title}*" if self.is_dirty() else title

    def tooltip_text(self) -> str:
        if self.file_path:
            return self.file_path
        return f"{self.base_title()} (Unsaved)"

    def is_results_outdated(self) -> bool:
        if not self.had_analysis_run:
            return False
        if self.untracked_edit_since_analysis:
            return True
        return self.undo_stack.index() != self.analysis_undo_index


class _ClosableTabBar(QTabBar):
    """QTabBar with middle-click-to-close and per-tab right-click context menu."""

    context_menu_requested = pyqtSignal(int, QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        # Opt out of interactions._TabPillOverlay so the active tab uses soft
        # toolbar-consistent colors and never paints over the close button.
        self.setProperty("tab_pill_glide", False)
        self.setExpanding(False)
        self.setMovable(True)
        self.setMouseTracking(True)
        self.setUsesScrollButtons(True)
        self.setDrawBase(False)
        self.setElideMode(Qt.TextElideMode.ElideMiddle)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)

    def tabInserted(self, index):
        super().tabInserted(index)
        btn = QToolButton(self)
        btn.setObjectName("tab_close_btn")
        btn.setFixedSize(16, 16)
        btn.setToolTip("Close Tab")
        btn.clicked.connect(lambda _=False, b=btn: self._close_from_button(b))
        self.setTabButton(index, QTabBar.ButtonPosition.RightSide, btn)

    def _close_from_button(self, btn):
        # Looked up at click time, so it stays correct after tabs are reordered.
        for i in range(self.count()):
            if self.tabButton(i, QTabBar.ButtonPosition.RightSide) is btn:
                self.tabCloseRequested.emit(i)
                return

    def set_dirty(self, index: int, dirty: bool):
        # Stored as tab data so the flag follows the tab when it is reordered.
        self.setTabData(index, dirty)
        self.tabLayoutChange()

    def _show_cross(self, hovered: int):
        for i in range(self.count()):
            btn = self.tabButton(i, QTabBar.ButtonPosition.RightSide)
            if btn is not None:
                # Blank rather than hidden, so tab widths never jump.
                idle = "\u25cf" if self.tabData(i) else ""
                btn.setText("\u2715" if i == hovered else idle)

    def tabLayoutChange(self):
        super().tabLayoutChange()
        pos = self.mapFromGlobal(QCursor.pos())
        self._show_cross(self.tabAt(pos) if self.underMouse() else -1)

    def mouseMoveEvent(self, event):
        self._show_cross(self.tabAt(event.position().toPoint()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._show_cross(-1)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            idx = self.tabAt(event.position().toPoint())
            if idx >= 0:
                self.tabCloseRequested.emit(idx)
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def _on_context_menu(self, pos: QPoint):
        idx = self.tabAt(pos)
        if idx >= 0:
            self.context_menu_requested.emit(idx, self.mapToGlobal(pos))


class ProjectTabStrip(QFrame):
    """AutoCAD / browser-style tab strip: [ Start ] [ Project Tabs... × ] [ + ]."""

    start_clicked = pyqtSignal()
    tab_selected = pyqtSignal(int)
    tab_close_requested = pyqtSignal(int)
    tab_moved = pyqtSignal(int, int)
    new_tab_clicked = pyqtSignal()
    tab_context_menu_requested = pyqtSignal(int, QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("project_tab_strip")
        self.setFixedHeight(32)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 3, 6, 0)
        layout.setSpacing(2)

        self.btn_start = QToolButton(self)
        self.btn_start.setObjectName("tab_strip_start_btn")
        self.btn_start.setText("Start")
        self.btn_start.setCheckable(True)
        self.btn_start.setChecked(True)
        self.btn_start.setToolTip("Start screen & recent projects")
        self.btn_start.setFixedHeight(28)
        self.btn_start.clicked.connect(self._on_start_clicked)
        layout.addWidget(self.btn_start)

        self.tab_bar = _ClosableTabBar(self)
        self.tab_bar.setObjectName("project_tab_bar")
        self.tab_bar.setFixedHeight(28)
        self.tab_bar.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.tab_bar.tabBarClicked.connect(self._on_tab_clicked)
        self.tab_bar.tabCloseRequested.connect(self.tab_close_requested.emit)
        self.tab_bar.tabMoved.connect(self.tab_moved.emit)
        self.tab_bar.context_menu_requested.connect(self.tab_context_menu_requested.emit)
        layout.addWidget(self.tab_bar)
        # An empty QTabBar still reserves width, which pushes "+" away from Start.
        self.tab_bar.hide()

        self.btn_new = QToolButton(self)
        self.btn_new.setObjectName("tab_strip_new_btn")
        self.btn_new.setText("+")
        self.btn_new.setToolTip("New Model (Ctrl+N)")
        self.btn_new.setFixedSize(26, 26)
        self.btn_new.clicked.connect(self.new_tab_clicked.emit)
        layout.addWidget(self.btn_new)

        spacer = QWidget(self)
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(spacer, 1)

        self.apply_theme()
        on_theme_changed(self._on_theme_changed)

    def _on_start_clicked(self):
        self.start_clicked.emit()

    def _on_tab_clicked(self, idx: int):
        if idx >= 0:
            self.tab_selected.emit(idx)

    def _on_theme_changed(self, _theme_name=None):
        try:
            self.apply_theme()
        except RuntimeError:
            pass

    def apply_theme(self):
        c = COLORS
        is_dark = QColor(c["bg_dialog"]).lightness() < 128
        if is_dark:
            strip_bg = c["bg_dialog"]
            active_bg = "#263849"
            active_border = "#3B5B7A"
            hover_bg = c["bg_btn_hover"]
            inactive_bg = "transparent"
            inactive_border = c["border_light"]
        else:
            strip_bg = "#F3F4F6"
            active_bg = "#D6E4F0"
            active_border = "#B3CCE6"
            hover_bg = "#E9ECEF"
            inactive_bg = "#F8F9FA"
            inactive_border = "#DDE2E7"
        self.setStyleSheet(f"""
            QFrame#project_tab_strip {{
                background-color: {strip_bg};
                border-bottom: 1px solid {c['border']};
            }}
            QToolButton#tab_strip_start_btn {{
                background-color: transparent;
                color: {c['text_secondary']};
                border: 1px solid transparent;
                border-radius: 4px;
                padding: 3px 11px;
                margin-bottom: 2px;
                font-weight: 600;
                font-size: 12px;
            }}
            QToolButton#tab_strip_start_btn:hover:!disabled {{
                background-color: {hover_bg};
                color: {c['text_primary']};
            }}
            QToolButton#tab_strip_start_btn:checked {{
                background-color: {active_bg};
                color: {c['text_primary']};
                border: 1px solid {active_border};
            }}
            QToolButton#tab_strip_new_btn {{
                background-color: transparent;
                color: {c['text_secondary']};
                border: 1px solid transparent;
                border-radius: 4px;
                font-size: 16px;
                font-weight: 600;
                margin-left: 2px;
                margin-bottom: 2px;
            }}
            QToolButton#tab_strip_new_btn:hover:!disabled {{
                background-color: {hover_bg};
                color: {c['text_primary']};
            }}
            QToolButton#tab_strip_new_btn:disabled,
            QToolButton#tab_strip_start_btn:disabled {{
                color: {c['text_disabled']};
            }}
            QTabBar#project_tab_bar {{
                background: transparent;
                border: none;
            }}
            QTabBar#project_tab_bar::tab {{
                background-color: {inactive_bg};
                color: {c['text_secondary']};
                border: 1px solid {inactive_border};
                border-bottom: none;
                border-top-left-radius: 4px;
                border-top-right-radius: 4px;
                padding: 4px 10px;
                margin: 0px 2px 0px 0px;
                min-width: 90px;
                max-width: 240px;
                font-size: 12px;
                font-weight: normal;
            }}
            QTabBar#project_tab_bar::tab:hover:!selected:!disabled {{
                background-color: {hover_bg};
                color: {c['text_primary']};
            }}
            QTabBar#project_tab_bar::tab:selected {{
                background-color: {active_bg};
                color: {c['text_primary']};
                font-weight: 600;
                border: 1px solid {active_border};
                border-bottom: none;
            }}
            QToolButton#tab_close_btn {{
                background: transparent;
                color: {c['text_secondary']};
                border: none;
                border-radius: 8px;
                padding: 0px;
                font-size: 10px;
            }}
            QToolButton#tab_close_btn:hover {{
                background-color: rgba(128, 128, 128, 0.25);
                color: {c['text_primary']};
            }}
            QTabBar#project_tab_bar::tab:disabled {{
                color: {c['text_disabled']};
            }}
        """)

    def set_locked(self, locked: bool) -> None:
        enabled = not locked
        self.btn_start.setEnabled(enabled)
        self.tab_bar.setEnabled(enabled)
        self.btn_new.setEnabled(enabled)


class StaleResultsBanner(QFrame):
    """Soft non-blocking banner shown when a model changed after its last analysis."""

    rerun_clicked = pyqtSignal()
    dismiss_clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("stale_results_banner")
        self.setVisible(False)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 4, 10, 4)
        layout.setSpacing(10)

        self.lbl_message = QLabel(
            "Model changed since last analysis — results on disk may be outdated.",
            self,
        )
        self.lbl_message.setObjectName("stale_banner_label")
        layout.addWidget(self.lbl_message)

        self.btn_rerun = QPushButton("Re-run (F5)", self)
        self.btn_rerun.setObjectName("stale_banner_rerun")
        self.btn_rerun.setFixedHeight(22)
        self.btn_rerun.clicked.connect(self.rerun_clicked.emit)
        layout.addWidget(self.btn_rerun)

        layout.addStretch(1)

        self.btn_dismiss = QToolButton(self)
        self.btn_dismiss.setObjectName("stale_banner_dismiss")
        self.btn_dismiss.setText("×")
        self.btn_dismiss.setToolTip("Dismiss until next change")
        self.btn_dismiss.setFixedSize(22, 22)
        self.btn_dismiss.clicked.connect(self.dismiss_clicked.emit)
        layout.addWidget(self.btn_dismiss)

        self.apply_theme()
        on_theme_changed(self._on_theme_changed)

    def _on_theme_changed(self, _theme_name=None):
        try:
            self.apply_theme()
        except RuntimeError:
            pass

    def apply_theme(self):
        c = COLORS
        is_dark = QColor(c["bg_dialog"]).lightness() < 128
        bg = "#3A2F14" if is_dark else "#FFF8E1"
        border = "#7A5B14" if is_dark else "#E6C66A"
        fg = "#FDE68A" if is_dark else "#664D03"
        self.setStyleSheet(f"""
            QFrame#stale_results_banner {{
                background-color: {bg};
                border-bottom: 1px solid {border};
            }}
            QLabel#stale_banner_label {{
                color: {fg};
                font-size: 12px;
                font-weight: 500;
                background: transparent;
            }}
            QPushButton#stale_banner_rerun {{
                background-color: {c['accent_bg']};
                color: {c['text_on_accent']};
                border: 1px solid {c['accent_border']};
                border-radius: 3px;
                padding: 2px 10px;
                font-size: 11px;
                font-weight: 600;
            }}
            QPushButton#stale_banner_rerun:hover {{
                background-color: {c['accent_bg_hover']};
                border-color: {c['accent']};
            }}
            QToolButton#stale_banner_dismiss {{
                background: transparent;
                color: {fg};
                border: none;
                font-size: 15px;
                font-weight: 600;
            }}
            QToolButton#stale_banner_dismiss:hover {{
                background-color: rgba(128, 128, 128, 0.2);
                border-radius: 3px;
            }}
        """)


class ProjectTabController:
    """Single source of truth for open documents and document adoption."""

    def __init__(self, window):
        self.window = window
        self.documents: list[ProjectDocument] = []
        self.active_doc: ProjectDocument | None = None
        self._syncing_strip: bool = False

        self.tab_strip = ProjectTabStrip(window)
        self.stale_banner = StaleResultsBanner(window)

        self.tab_strip.start_clicked.connect(self.switch_to_start)
        self.tab_strip.tab_selected.connect(self.switch_to_index)
        self.tab_strip.tab_close_requested.connect(self.close_tab)
        self.tab_strip.tab_moved.connect(self._on_tab_moved)
        self.tab_strip.new_tab_clicked.connect(window.on_new_model)
        self.tab_strip.tab_context_menu_requested.connect(self._show_tab_context_menu)

        self.stale_banner.rerun_clicked.connect(window.on_run_analysis_dialog)
        self.stale_banner.dismiss_clicked.connect(self._on_dismiss_stale_banner)

    # ------------------------------------------------------------------ lookup
    def find_by_path(self, filepath: str | None) -> int:
        key = _norm_path(filepath)
        if not key:
            return -1
        for idx, doc in enumerate(self.documents):
            if _norm_path(doc.file_path) == key:
                return idx
        return -1

    def active_index(self) -> int:
        if self.active_doc is None:
            return -1
        try:
            return self.documents.index(self.active_doc)
        except ValueError:
            return -1

    def set_locked(self, locked: bool) -> None:
        self.tab_strip.set_locked(locked)

    # ---------------------------------------------------------- park & adopt
    def park_active_document(self) -> None:
        doc = self.active_doc
        window = self.window
        if doc is None or window.model is None:
            return

        doc.model = window.model
        doc.file_path = getattr(window.model, "file_path", doc.file_path)
        if hasattr(window, "combo_units"):
            doc.unit_system = window.combo_units.currentText()
        doc.view_settings = capture_project_view_settings(window)

        canvas2 = getattr(window, "canvas2", None)
        doc.camera_state = {
            "canvas": capture_canvas_camera(window.canvas),
            "canvas2": capture_canvas_camera(canvas2),
            "canvas2_visible": bool(getattr(window, "canvas2_visible", False)),
            "active_is_canvas2": getattr(window, "active_canvas", None) is canvas2,
        }
        doc.selection = {attr: list(getattr(window, attr, [])) for attr in SELECTION_ATTRS}
        doc.view_overrides = copy.deepcopy(getattr(window, "_view_overrides", {}) or {})

        active_case_data = None
        combo = getattr(window, "combo_result_cases", None)
        if combo is not None and combo.isVisible():
            data = combo.currentData()
            if isinstance(data, dict):
                active_case_data = copy.deepcopy(data)

        doc.results_state = {
            "is_locked": bool(getattr(window, "is_locked", False)),
            "solver_input_path": getattr(window, "solver_input_path", None),
            "solver_output_path": getattr(window, "solver_output_path", None),
            "last_run_mode": getattr(window, "last_run_mode", None),
            "active_case_data": active_case_data,
            "view_deflected": bool(getattr(window.canvas, "view_deflected", False)),
        }

        # Detach per-document controllers before clear_project_session runs so
        # it does not wipe this parked document's history store or result cache.
        window._history_controller = None
        window._analysis_result_metadata_cache = None
        window._analysis_result_metadata_model = None

    def adopt_document(
        self,
        doc: ProjectDocument | None,
        progress=None,
        initial_view: str | None = None,
    ) -> None:
        window = self.window
        suspended_canvases = []
        previous_switching = getattr(window, "_switching_document", False)
        window._switching_document = True
        try:
            if self.active_doc is not None and self.active_doc is not doc:
                self.park_active_document()

            for canvas in project_canvases(window):
                suspended_canvases.append((canvas, canvas.updatesEnabled()))
                canvas.setUpdatesEnabled(False)

            clear_project_session(window)
            window._purge_results_and_visuals()
            self.active_doc = doc

            if doc is None:
                self._adopt_start_view()
            else:
                self._adopt_project_document(doc, progress=progress, initial_view=initial_view)
        finally:
            window._switching_document = previous_switching
            for canvas, updates_enabled in suspended_canvases:
                canvas.setUpdatesEnabled(updates_enabled)
                if updates_enabled:
                    canvas.update()

        self._sync_undo_actions()
        self.sync_tab_strip()
        self.update_stale_banner()

    def _adopt_start_view(self) -> None:
        window = self.window
        if getattr(window, "canvas2_visible", False):
            if hasattr(window, "btn_dual_view"):
                window.btn_dual_view.setChecked(False)
            window._toggle_dual_view(False)

        window.model = None
        window._history_controller = ModelHistoryController(window)
        window._analysis_result_metadata_cache = None
        window._analysis_result_metadata_model = None
        window.undo_group.setActiveStack(None)
        window.undo_stack = window._empty_undo_stack
        window.terminal_panel.set_model(None)

        empty_model = StructuralModel("Empty")
        for cvs in (getattr(window, "canvas", None), getattr(window, "canvas2", None)):
            if cvs is None:
                continue
            if hasattr(cvs, "_force_draw_model"):
                cvs._force_draw_model(empty_model)
            cvs.current_model = None
            cvs.update()

        window._nav_hint_armed = False
        window.set_interface_state(False)
        if hasattr(window, "welcome_overlay"):
            anim = getattr(window, "_welcome_anim", None)
            if anim is not None:
                try:
                    anim.stop()
                except RuntimeError:
                    pass
            if hasattr(window, "_welcome_opacity"):
                window._welcome_opacity.setOpacity(1.0)
            window.welcome_overlay.setVisible(True)
            window._reposition_welcome_overlay()

        window.model_tree.refresh()
        window.update_window_title()

    def _adopt_project_document(self, doc: ProjectDocument, progress=None, initial_view: str | None = None) -> None:
        window = self.window
        if hasattr(window, "welcome_overlay"):
            anim = getattr(window, "_welcome_anim", None)
            if anim is not None:
                try:
                    anim.stop()
                except RuntimeError:
                    pass
            window.welcome_overlay.setVisible(False)

        window.model = doc.model
        window._history_controller = doc.history_controller
        window._analysis_result_metadata_cache = doc.result_metadata_cache
        window._analysis_result_metadata_model = doc.model
        window.undo_stack = doc.undo_stack
        window.undo_group.setActiveStack(doc.undo_stack)
        window.terminal_panel.set_model(doc.model)

        desired_dual = bool(doc.camera_state.get("canvas2_visible", False)) if doc.camera_state else False
        current_dual = bool(getattr(window, "canvas2_visible", False))
        dual_newly_shown = desired_dual and not current_dual
        if current_dual != desired_dual:
            window.canvas2_visible = desired_dual
            if hasattr(window, "canvas_frame2"):
                window.canvas_frame2.setVisible(desired_dual)
            if hasattr(window, "btn_dual_view"):
                window.btn_dual_view.blockSignals(True)
                window.btn_dual_view.setChecked(desired_dual)
                window.btn_dual_view.blockSignals(False)
            if desired_dual:
                window.canvas2.display_config = window.graphics_settings
                bg_tuple = window.graphics_settings.get("background_color", (1.0, 1.0, 1.0, 1.0))
                bg_col = QColor()
                bg_col.setRgbF(bg_tuple[0], bg_tuple[1], bg_tuple[2], bg_tuple[3])
                window.canvas2.setBackgroundColor(bg_col)
                if getattr(window, "central_widget", None) is not None and window.central_widget.layout() is not None:
                    window.central_widget.layout().activate()
                if hasattr(window, "canvas_splitter"):
                    sw = window.canvas_splitter.width()
                    if sw > 0 and window.canvas2.width() <= 100:
                        window.canvas_splitter.setSizes([max(1, sw // 2), max(1, sw - sw // 2)])
                    if window.canvas_frame2.layout() is not None:
                        window.canvas_frame2.layout().activate()
                window.canvas2.makeCurrent()
                if not window.canvas2.vbo_manager.is_initialized:
                    window.canvas2.vbo_manager.init_gl()
            elif getattr(window, "active_canvas", None) is getattr(window, "canvas2", None):
                window._set_active_canvas(window.canvas)
            if hasattr(window, "_update_active_border"):
                window._update_active_border()

        apply_project_view_settings(window, doc.view_settings)

        if hasattr(window, "combo_units") and doc.unit_system:
            window.combo_units.blockSignals(True)
            window.combo_units.setCurrentText(doc.unit_system)
            window.combo_units.blockSignals(False)
            window.on_units_changed(0, redraw=False)

        window._view_overrides = copy.deepcopy(doc.view_overrides)
        for cvs in project_canvases(window):
            if hasattr(cvs, "set_view_overrides"):
                cvs.set_view_overrides(window._view_overrides)

        for attr in SELECTION_ATTRS:
            setattr(window, attr, list(doc.selection.get(attr, [])))

        # Restore camera & 2D plane state BEFORE draw_both_canvases() so that
        # 2D plane filtering, active-plane grids, and _screen_scale() support/mass
        # glyphs are built for the restored camera/projection rather than stale defaults.
        if doc.camera_state is not None:
            active_is_2 = bool(desired_dual and doc.camera_state.get("active_is_canvas2", False))
            restore_canvas_camera(window, window.canvas, doc.camera_state.get("canvas"), is_active_canvas=not active_is_2)
            if desired_dual and getattr(window, "canvas2", None) is not None:
                restore_canvas_camera(window, window.canvas2, doc.camera_state.get("canvas2"), is_active_canvas=active_is_2)
            target_canvas = window.canvas2 if active_is_2 else window.canvas
            window._set_active_canvas(target_canvas)
            for cvs in (window.canvas, getattr(window, "canvas2", None)):
                if cvs is not None:
                    cvs._last_support_rebuild_scale = None

        window.draw_both_canvases(progress=progress)
        window.update_yield_lines()

        if doc.camera_state is not None:
            active_is_2 = bool(desired_dual and doc.camera_state.get("active_is_canvas2", False))
            restore_canvas_camera(window, window.canvas, doc.camera_state.get("canvas"), is_active_canvas=not active_is_2)
            if desired_dual and getattr(window, "canvas2", None) is not None:
                restore_canvas_camera(window, window.canvas2, doc.camera_state.get("canvas2"), is_active_canvas=active_is_2)
            target_canvas = window.canvas2 if active_is_2 else window.canvas
            window._set_active_canvas(target_canvas)
        else:
            if hasattr(window, "_reset_plane_buttons"):
                window._reset_plane_buttons()
            window._set_active_canvas(window.canvas)
            window.canvas.set_standard_view(initial_view or "3D")

        if hasattr(window, "update_linked_planes"):
            window.update_linked_planes()
        if hasattr(window, "_update_active_border"):
            window._update_active_border()

        if dual_newly_shown:
            expected_model = doc.model
            def _post_layout_dual_sync():
                if (getattr(window, "canvas2_visible", False)
                        and getattr(window.canvas2, "current_model", None) is expected_model):
                    if hasattr(window.canvas2, "refresh_supports_only"):
                        window.canvas2.refresh_supports_only()
                    if hasattr(window, "update_linked_planes"):
                        window.update_linked_planes()
                    window.canvas2.update()
            QTimer.singleShot(0, _post_layout_dual_sync)

        rs = doc.results_state
        window.solver_input_path = rs.get("solver_input_path")
        window.solver_output_path = rs.get("solver_output_path")
        window.last_run_mode = rs.get("last_run_mode")

        restored_results = False
        if rs.get("is_locked") and window.solver_output_path and os.path.exists(window.solver_output_path):
            if isinstance(getattr(doc.model, "results", None), dict):
                doc.result_metadata_cache.seed(window.solver_output_path, doc.model.results)
            data = window.load_analysis_results()
            if data is not None:
                restored_results = True
                active_case = rs.get("active_case_data")
                if isinstance(active_case, dict) and active_case.get("path") and os.path.exists(active_case["path"]):
                    if window._apply_result_case(active_case):
                        window._select_statusbar_case(active_case)
                if not rs.get("view_deflected", True) and window.btn_deform.isChecked():
                    window.btn_deform.setChecked(False)
                    window._toolbar_toggle_deform(False)

        if not restored_results:
            window.set_interface_state(True)

        window.model_tree.refresh()
        window.model_tree.sync_selection(
            sel_nodes=window.selected_node_ids,
            sel_elems=window.selected_ids,
            sel_areas=window.selected_area_ids,
            sel_links=window.selected_link_ids,
            sel_tendons=window.selected_tendon_ids,
            sel_cables=window.selected_cable_ids,
        )
        window.update_window_title()

    def _sync_undo_actions(self) -> None:
        window = self.window
        stack = window.undo_group.activeStack()
        if hasattr(window, "undo_action"):
            can_undo = stack.canUndo() if stack is not None else False
            undo_txt = stack.undoText() if stack is not None else ""
            window.undo_action.setEnabled(can_undo)
            window.undo_action.setText(f"Undo {undo_txt}" if undo_txt else "Undo")
        if hasattr(window, "redo_action"):
            can_redo = stack.canRedo() if stack is not None else False
            redo_txt = stack.redoText() if stack is not None else ""
            window.redo_action.setEnabled(can_redo)
            window.redo_action.setText(f"Redo {redo_txt}" if redo_txt else "Redo")

    # ------------------------------------------------------- public operations
    def _register_document(self, doc: ProjectDocument, replace_index: int | None = None) -> ProjectDocument:
        doc.undo_stack.cleanChanged.connect(lambda _clean, d=doc: self.on_doc_clean_changed(d))
        if replace_index is not None and 0 <= replace_index < len(self.documents):
            old_doc = self.documents[replace_index]
            self.documents[replace_index] = doc
            if old_doc is self.active_doc:
                self.active_doc = None
            self.window.undo_group.removeStack(old_doc.undo_stack)
            autosave = getattr(self.window, "_autosave_manager", None)
            if autosave is not None:
                autosave.clear_document_autosave(old_doc.doc_id)
        else:
            self.documents.append(doc)
        return doc

    def focus_if_already_open(self, filepath: str | None) -> bool:
        idx = self.find_by_path(filepath)
        if idx < 0:
            return False
        target = self.documents[idx]
        if target is not self.active_doc:
            self.adopt_document(target)
        else:
            self.sync_tab_strip()
        self.window.status.showMessage(f"Switched to open tab: {os.path.basename(filepath)}")
        return True

    def open_loaded_model(
        self,
        candidate: StructuralModel,
        filepath: str | None,
        progress=None,
        force_dirty: bool = False,
        allow_duplicate: bool = False,
    ) -> ProjectDocument:
        if filepath and not allow_duplicate:
            existing_idx = self.find_by_path(filepath)
            if existing_idx >= 0:
                target = self.documents[existing_idx]
                if target is not self.active_doc:
                    self.adopt_document(target)
                return target

        if filepath:
            candidate.file_path = filepath
        unit_sys = getattr(candidate, "saved_unit_system", None)
        doc = ProjectDocument(
            self.window,
            candidate,
            self.window.undo_group,
            file_path=filepath,
            unit_system=unit_sys,
        )
        doc.force_dirty = bool(force_dirty)

        replace_idx = None
        if self.active_doc is not None and self.active_doc.is_untouched_untitled():
            replace_idx = self.active_index()

        self._register_document(doc, replace_index=replace_idx)
        self.adopt_document(doc, progress=progress, initial_view="3D")
        return doc

    def create_new_document(
        self,
        model: StructuralModel,
        selected_units: str,
        mark_dirty: bool = True,
    ) -> ProjectDocument:
        doc = ProjectDocument(
            self.window,
            model,
            self.window.undo_group,
            file_path=None,
            unit_system=selected_units,
        )
        self._register_document(doc)
        self.adopt_document(doc, initial_view="3D")
        if mark_dirty:
            doc.undo_stack.resetClean()
        self.sync_tab_strip()
        self.window.update_window_title()
        return doc

    def switch_to_index(self, idx: int) -> bool:
        if idx < 0 or idx >= len(self.documents):
            return False
        target = self.documents[idx]
        if target is self.active_doc:
            self.sync_tab_strip()
            return True
        if not can_change_project(self.window):
            self.sync_tab_strip()
            return False
        self.adopt_document(target)
        return True

    def switch_to_start(self) -> bool:
        if self.active_doc is None:
            self.sync_tab_strip()
            return True
        if not can_change_project(self.window):
            self.sync_tab_strip()
            return False
        self.adopt_document(None)
        return True

    def cycle_tabs(self, step: int) -> bool:
        if not self.documents:
            return False
        if not can_change_project(self.window):
            return False
        cur = self.active_index()
        if cur < 0:
            nxt = 0 if step > 0 else len(self.documents) - 1
        else:
            nxt = (cur + step) % len(self.documents)
        return self.switch_to_index(nxt)

    def close_tab(self, idx: int | None = None) -> bool:
        if not can_change_project(self.window):
            return False
        if idx is None:
            doc = self.active_doc
        else:
            if idx < 0 or idx >= len(self.documents):
                return False
            doc = self.documents[idx]
        if doc is None:
            return True

        doc_idx = self.documents.index(doc)
        if doc.is_dirty():
            reply = QMessageBox.question(
                self.window,
                "Unsaved Changes",
                f"Save changes to '{doc.base_title()}' before closing?",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Save,
            )
            if reply == QMessageBox.StandardButton.Cancel:
                return False
            if reply == QMessageBox.StandardButton.Save:
                if doc is not self.active_doc:
                    self.adopt_document(doc)
                if not self.window.on_save_model():
                    return False

        autosave = getattr(self.window, "_autosave_manager", None)
        if autosave is not None:
            autosave.clear_document_autosave(doc.doc_id)

        was_active = doc is self.active_doc
        self.documents.pop(doc_idx)
        self.window.undo_group.removeStack(doc.undo_stack)

        if was_active:
            self.active_doc = None
            next_doc = self.documents[min(doc_idx, len(self.documents) - 1)] if self.documents else None
            self.adopt_document(next_doc)
            if next_doc is None:
                self.window.status.showMessage("Project closed. Ready.")
        else:
            self.sync_tab_strip()
        return True

    def _prompt_unsaved_docs(self, docs: list[ProjectDocument], action_label: str) -> bool:
        dirty = [d for d in docs if d.is_dirty()]
        if not dirty:
            return True
        if len(dirty) == 1:
            doc = dirty[0]
            reply = QMessageBox.question(
                self.window,
                "Unsaved Changes",
                f"You have unsaved changes in '{doc.base_title()}'.\n"
                f"Do you want to save them before {action_label}?",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Save,
            )
            if reply == QMessageBox.StandardButton.Cancel:
                return False
            if reply == QMessageBox.StandardButton.Save:
                if doc is not self.active_doc:
                    self.adopt_document(doc)
                return bool(self.window.on_save_model())
            return True

        names = "\n".join(f"  \u2022 {d.base_title()}" for d in dirty)
        reply = QMessageBox.question(
            self.window,
            "Unsaved Changes",
            f"You have unsaved changes in {len(dirty)} open projects:\n\n{names}\n\n"
            f"Do you want to save all of them before {action_label}?",
            QMessageBox.StandardButton.SaveAll
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.SaveAll,
        )
        if reply == QMessageBox.StandardButton.Cancel:
            return False
        if reply == QMessageBox.StandardButton.SaveAll:
            for doc in dirty:
                if doc is not self.active_doc:
                    self.adopt_document(doc)
                if not self.window.on_save_model():
                    return False
        return True

    def close_other_tabs(self, keep_idx: int) -> bool:
        if not can_change_project(self.window):
            return False
        if keep_idx < 0 or keep_idx >= len(self.documents):
            return False
        keeper = self.documents[keep_idx]
        others = [d for d in self.documents if d is not keeper]
        if not others:
            return True
        if not self._prompt_unsaved_docs(others, "closing these tabs"):
            return False
        autosave = getattr(self.window, "_autosave_manager", None)
        for doc in others:
            if autosave is not None:
                autosave.clear_document_autosave(doc.doc_id)
            self.window.undo_group.removeStack(doc.undo_stack)
        self.documents = [keeper]
        if self.active_doc is not keeper:
            self.active_doc = None
            self.adopt_document(keeper)
        else:
            self.sync_tab_strip()
        return True

    def close_all_tabs(self) -> bool:
        if not can_change_project(self.window):
            return False
        if not self.documents:
            return True
        if not self._prompt_unsaved_docs(list(self.documents), "closing all tabs"):
            return False
        autosave = getattr(self.window, "_autosave_manager", None)
        for doc in list(self.documents):
            if autosave is not None:
                autosave.clear_document_autosave(doc.doc_id)
            self.window.undo_group.removeStack(doc.undo_stack)
        self.documents.clear()
        self.active_doc = None
        self.adopt_document(None)
        self.window.status.showMessage("All projects closed. Ready.")
        return True

    def prompt_unsaved_for_app_close(self) -> bool:
        if not self.documents:
            return True
        return self._prompt_unsaved_docs(list(self.documents), "closing")

    # ------------------------------------------------------- UI synchronization
    def on_doc_clean_changed(self, doc: ProjectDocument) -> None:
        try:
            self.sync_tab_strip()
            if doc is self.active_doc:
                self.window.update_window_title()
        except RuntimeError:
            pass

    def on_active_saved(self, filepath: str | None) -> None:
        doc = self.active_doc
        if doc is None:
            return
        doc.force_dirty = False
        if filepath:
            doc.file_path = filepath
        doc.last_autosaved_undo_index = None
        autosave = getattr(self.window, "_autosave_manager", None)
        if autosave is not None:
            autosave.clear_document_autosave(doc.doc_id)
        self.sync_tab_strip()

    def on_analysis_completed(self) -> None:
        doc = self.active_doc
        if doc is None:
            return
        doc.had_analysis_run = True
        doc.analysis_undo_index = doc.undo_stack.index()
        doc.untracked_edit_since_analysis = False
        doc.banner_dismissed_at_index = None
        self.update_stale_banner()

    def on_undo_index_changed(self, idx: int) -> None:
        doc = self.active_doc
        if doc is None:
            self.stale_banner.setVisible(False)
            return
        if doc.banner_dismissed_at_index is not None and idx != doc.banner_dismissed_at_index:
            doc.banner_dismissed_at_index = None
        self.update_stale_banner()
        self.sync_tab_strip()

    def on_history_checkout(self, candidate: StructuralModel, filepath: str | None) -> None:
        doc = self.active_doc
        if doc is None:
            return
        doc.model = candidate
        if filepath:
            doc.file_path = filepath
        doc.had_analysis_run = False
        doc.analysis_undo_index = None
        doc.untracked_edit_since_analysis = False
        doc.banner_dismissed_at_index = None
        doc.results_state = _empty_results_state()
        doc.force_dirty = False

    def _on_dismiss_stale_banner(self) -> None:
        doc = self.active_doc
        if doc is not None:
            doc.banner_dismissed_at_index = doc.undo_stack.index()
        self.stale_banner.setVisible(False)

    def update_stale_banner(self) -> None:
        doc = self.active_doc
        if doc is None or not doc.is_results_outdated():
            self.stale_banner.setVisible(False)
            return
        if doc.banner_dismissed_at_index == doc.undo_stack.index():
            self.stale_banner.setVisible(False)
            return
        self.stale_banner.setVisible(True)

    def sync_tab_strip(self) -> None:
        if self._syncing_strip:
            return
        self._syncing_strip = True
        try:
            bar = self.tab_strip.tab_bar
            bar.blockSignals(True)
            while bar.count() > len(self.documents):
                bar.removeTab(bar.count() - 1)
            for idx, doc in enumerate(self.documents):
                title = doc.base_title()
                tip = doc.tooltip_text()
                if idx < bar.count():
                    if bar.tabText(idx) != title:
                        bar.setTabText(idx, title)
                    if bar.tabToolTip(idx) != tip:
                        bar.setTabToolTip(idx, tip)
                else:
                    bar.addTab(title)
                    bar.setTabToolTip(idx, tip)
                bar.set_dirty(idx, doc.is_dirty())
            bar.setVisible(bar.count() > 0)
            active_idx = self.active_index()
            if active_idx >= 0:
                bar.setCurrentIndex(active_idx)
                self.tab_strip.btn_start.setChecked(False)
            else:
                bar.setCurrentIndex(-1)
                self.tab_strip.btn_start.setChecked(True)
            bar.blockSignals(False)
        except RuntimeError:
            pass
        finally:
            self._syncing_strip = False

    def _on_tab_moved(self, from_idx: int, to_idx: int) -> None:
        if self._syncing_strip:
            return
        if 0 <= from_idx < len(self.documents) and 0 <= to_idx < len(self.documents):
            doc = self.documents.pop(from_idx)
            self.documents.insert(to_idx, doc)

    def _show_tab_context_menu(self, idx: int, global_pos: QPoint) -> None:
        if idx < 0 or idx >= len(self.documents):
            return
        doc = self.documents[idx]
        menu = QMenu(self.tab_strip)

        act_save = menu.addAction("Save")
        act_save.triggered.connect(lambda: self._save_tab_at(idx, save_as=False))

        act_save_as = menu.addAction("Save As...")
        act_save_as.triggered.connect(lambda: self._save_tab_at(idx, save_as=True))

        menu.addSeparator()

        act_close = menu.addAction("Close Tab")
        act_close.triggered.connect(lambda: self.close_tab(idx))

        act_close_others = menu.addAction("Close Other Tabs")
        act_close_others.setEnabled(len(self.documents) > 1)
        act_close_others.triggered.connect(lambda: self.close_other_tabs(idx))

        act_close_all = menu.addAction("Close All Tabs")
        act_close_all.triggered.connect(self.close_all_tabs)

        menu.addSeparator()

        act_copy = menu.addAction("Copy File Path")
        act_copy.setEnabled(bool(doc.file_path))
        act_copy.triggered.connect(lambda: QApplication.clipboard().setText(doc.file_path or ""))

        act_reveal = menu.addAction("Show in Explorer")
        act_reveal.setEnabled(bool(doc.file_path and os.path.exists(doc.file_path)))
        act_reveal.triggered.connect(lambda: self._reveal_in_explorer(doc.file_path))

        menu.exec(global_pos)

    def _save_tab_at(self, idx: int, save_as: bool = False) -> None:
        if idx < 0 or idx >= len(self.documents):
            return
        doc = self.documents[idx]
        if doc is not self.active_doc:
            if not self.switch_to_index(idx):
                return
        if save_as:
            self.window.on_save_as_model()
        else:
            self.window.on_save_model()

    @staticmethod
    def _reveal_in_explorer(filepath: str | None) -> None:
        if not filepath or not os.path.exists(filepath):
            return
        if sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", os.path.normpath(filepath)])
        else:
            os.startfile(os.path.dirname(filepath))  # pragma: no cover