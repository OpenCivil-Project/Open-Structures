"""Pytest coverage for Mode Shape PNG Export (single mode + 2x2 multi-mode grid)."""

import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

_APP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QApplication, QWidget

from app.dialogs.deformed_shape_dialog import DeformedShapeDialog
from app.main import MainWindow
from app.mode_shape_export import (
    capture_canvas_or_offscreen,
    format_mode_title,
    get_modal_period_map,
    overlay_mode_title,
    render_mode_shape_offscreen,
    stitch_mode_grid,
)
from core.model import MassSource, StructuralModel
from core.properties import Material, RectangularSection
from core.solver.modal.modal_engine import run_modal_analysis


def _solve_2d_frame_modal(tmp_path):
    """Build and solve a 2-story, 2-bay 2D XZ frame yielding >= 4 distinct modes."""
    m = StructuralModel("ExportFrame")
    mat = Material("C30", E=30e9, nu=0.2, density=24000.0, mat_type="Concrete")
    sec = RectangularSection("S35", mat, b=0.35, h=0.35)
    m.add_material(mat)
    m.add_section(sec)

    # 3 columns x 3 levels (ground, story 1, story 2)
    nodes = {}
    for lvl, z in enumerate((0.0, 3.0, 6.0)):
        for bay, x in enumerate((0.0, 4.0, 8.0)):
            nd = m.add_node(x, 0.0, z)
            if lvl == 0:
                nd.restraints = [True] * 6
            nodes[(bay, lvl)] = nd

    for bay in range(3):
        m.add_element(nodes[(bay, 0)], nodes[(bay, 1)], sec)
        m.add_element(nodes[(bay, 1)], nodes[(bay, 2)], sec)
    for lvl in (1, 2):
        m.add_element(nodes[(0, lvl)], nodes[(1, lvl)], sec)
        m.add_element(nodes[(1, lvl)], nodes[(2, lvl)], sec)

    ms = MassSource("MS1")
    ms.include_self_mass = True
    ms.include_patterns = False
    ms.include_nodal_mass = False
    ms.consistent_mass = True
    m.mass_sources["MS1"] = ms
    m.load_cases["MODAL"].mass_source = "MS1"
    m.load_cases["MODAL"].num_modes = 4

    mf = tmp_path / "export_frame.mf"
    out = tmp_path / "export_frame_MODAL_results.json"
    m.save_to_file(mf)
    raw = json.loads(mf.read_text(encoding="utf-8"))
    raw["info"]["active_dofs"] = [True, False, True, False, True, False]
    mf.write_text(json.dumps(raw), encoding="utf-8")

    assert run_modal_analysis(str(mf), str(out), "MODAL") is True
    results = json.loads(out.read_text(encoding="utf-8"))
    assert results["status"] == "SUCCESS"
    m.results = results
    m.has_results = True
    return m, results


class _FakeCanvas:
    def __init__(self, use_live_grab=False):
        self.view_deflected = True
        self.view_shadow = True
        self.deflection_scale = 25.0
        self.auto_deflection_scale = 25.0
        self.anim_factor = 1.0
        self.animation_manager = SimpleNamespace(is_running=False)
        self._use_live_grab = use_live_grab
        self.grab_calls = 0

    def isVisible(self):
        return self._use_live_grab

    def repaint(self):
        pass

    def invalidate_deflection_cache(self):
        pass

    def grabFramebuffer(self):
        self.grab_calls += 1
        if not self._use_live_grab:
            return QImage()
        img = QImage(640, 480, QImage.Format.Format_ARGB32)
        # Tint slightly differently per call to verify live grab path is exercised
        img.fill(QColor(30 + 10 * (self.grab_calls % 5), 36, 48))
        return img


class _ExportHost(QWidget):
    """Minimal MainWindow-compatible host exercising MainWindow's actual export methods."""

    export_current_mode_shape_png = MainWindow.export_current_mode_shape_png
    export_modes_grid_png = MainWindow.export_modes_grid_png
    _resolve_modal_results_for_export = MainWindow._resolve_modal_results_for_export

    def __init__(self, model, canvas):
        super().__init__()
        self.model = model
        self.canvas = canvas
        self.active_canvas = canvas
        self._active_mode_key = "Mode 1"
        self.status = SimpleNamespace(showMessage=lambda *_a, **_k: None)
        self.switched_modes = []

    def draw_both_canvases(self):
        pass

    def switch_modal_view(self, mode_key):
        self.switched_modes.append(mode_key)
        self._active_mode_key = mode_key
        shapes = self.model.results["mode_shapes"]
        self.model.results["displacements"] = shapes[mode_key]
        # Compute simple auto-scale from max nodal displacement
        max_u = max(
            (np.linalg.norm(v[:3]) for v in shapes[mode_key].values()),
            default=1.0,
        )
        scale = 0.8 / max(max_u, 1e-9)
        self.canvas.auto_deflection_scale = scale
        self.canvas.deflection_scale = scale
        self.canvas.view_deflected = True
        self.canvas.anim_factor = 1.0


def test_mode_title_and_offscreen_render_and_stitch(tmp_path):
    app = QApplication.instance() or QApplication([])
    model, results = _solve_2d_frame_modal(tmp_path)
    pmap = get_modal_period_map(results)
    assert len(pmap) == 4

    title_1 = format_mode_title(1, pmap["Mode 1"]["T"], pmap["Mode 1"]["f"])
    assert title_1.startswith("Mode 1 \u2014 T = ")
    assert " s, f = " in title_1 and title_1.endswith(" Hz")

    img1 = render_mode_shape_offscreen(model, results["mode_shapes"]["Mode 1"], scale_factor=15.0, width=600, height=450)
    assert not img1.isNull() and img1.width() == 600 and img1.height() == 450

    titled = overlay_mode_title(img1, title_1)
    assert titled.width() == 600 and titled.height() == 450
    # Overlay banner modifies top-strip pixels compared to bare image
    assert titled != img1

    # Stitch 4 panels -> 2x2 grid
    panels = [
        overlay_mode_title(
            render_mode_shape_offscreen(model, results["mode_shapes"][f"Mode {i}"], scale_factor=15.0, width=400, height=300),
            format_mode_title(i, pmap[f"Mode {i}"]["T"], pmap[f"Mode {i}"]["f"]),
        )
        for i in range(1, 5)
    ]
    grid = stitch_mode_grid(panels, header_text="ExportFrame — Mode Shapes 1–4")
    assert not grid.isNull()
    assert grid.width() >= 2 * 400
    assert grid.height() >= 2 * 300
    app.processEvents()


def test_deformed_shape_dialog_single_and_grid_png_export(tmp_path):
    app = QApplication.instance() or QApplication([])
    model, results = _solve_2d_frame_modal(tmp_path)

    # 1. Test offscreen fallback path via DeformedShapeDialog buttons
    canvas_off = _FakeCanvas(use_live_grab=False)
    host = _ExportHost(model, canvas_off)
    with patch.object(DeformedShapeDialog, "_load_prefs"):
        dlg = DeformedShapeDialog(parent=host, current_scale=25.0, auto_scale=25.0, is_active=True)

    try:
        assert dlg.spin_export_modes_n.value() == 4
        single_png = tmp_path / "mode1.png"
        saved_single = dlg.on_export_mode_png(out_path=str(single_png))
        assert saved_single == str(single_png)
        assert single_png.exists() and single_png.stat().st_size > 2000
        loaded_single = QImage(str(single_png))
        assert not loaded_single.isNull()
        assert loaded_single.width() == 1200 and loaded_single.height() == 900

        # Grid export (default N = 4 -> 2x2 stitched figure)
        host._active_mode_key = "Mode 2"
        canvas_off.deflection_scale = 42.0
        grid_png = tmp_path / "modes_grid.png"
        saved_grid = dlg.on_export_modes_grid_png(out_path=str(grid_png))
        assert saved_grid == str(grid_png)
        assert grid_png.exists() and grid_png.stat().st_size > 5000
        loaded_grid = QImage(str(grid_png))
        assert not loaded_grid.isNull()
        assert loaded_grid.width() >= 2 * 1200
        assert loaded_grid.height() >= 2 * 900
        assert host.switched_modes[-4:] == ["Mode 1", "Mode 2", "Mode 3", "Mode 4"]
        # Prior active mode and scale must be restored after grid export
        assert host._active_mode_key == "Mode 2"
        assert canvas_off.deflection_scale == 42.0
    finally:
        dlg.close()
        dlg.deleteLater()
        host.deleteLater()
        app.processEvents()

    # 2. Test live canvas.grabFramebuffer() path
    canvas_live = _FakeCanvas(use_live_grab=True)
    host_live = _ExportHost(model, canvas_live)
    try:
        live_png = tmp_path / "live_mode1.png"
        out_live = host_live.export_current_mode_shape_png(out_path=str(live_png))
        assert out_live == str(live_png)
        assert canvas_live.grab_calls == 1
        img_live = QImage(str(live_png))
        assert not img_live.isNull()
        assert img_live.width() == 640 and img_live.height() == 480
    finally:
        host_live.deleteLater()
        app.processEvents()
