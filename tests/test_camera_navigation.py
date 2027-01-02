"""Regression tests for node/midpoint/grid pivot zooming, orbiting, and fit gestures."""

from pathlib import Path
import math
import sys
import unittest
from types import SimpleNamespace

import numpy as np
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QMouseEvent, QVector3D
from PyQt6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
for path in (str(ROOT), str(ROOT / "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

from app.canvas import MCanvas3D
from app.project_tabs import capture_canvas_camera, restore_canvas_camera
from core.grid import GridLines
from core.model import StructuralModel


def _project_point(canvas, x, y, z):
    w, h = canvas.width(), canvas.height()
    full = (0, 0, w, h)
    mvp = np.array(
        (canvas.projectionMatrix(region=full, viewport=full) * canvas.viewMatrix()).data(),
        dtype=np.float64,
    ).reshape(4, 4).T
    clip = mvp @ np.array([x, y, z, 1.0], dtype=np.float64)
    assert clip[3] > 0.0
    sx = (clip[0] / clip[3] + 1.0) * (w * 0.5)
    sy = (1.0 - clip[1] / clip[3]) * (h * 0.5)
    return sx, sy


def _snap_view(canvas, mode):
    canvas.set_standard_view(mode)
    canvas.camera.anim.stop()
    canvas.opts["center"] = QVector3D(canvas.camera.t_center)
    canvas.opts["distance"] = canvas.camera.t_dist
    canvas.opts["azimuth"] = canvas.camera.t_az
    canvas.opts["elevation"] = canvas.camera.t_el
    canvas.camera.last_c_az = canvas.opts["azimuth"]
    canvas.camera.last_c_el = canvas.opts["elevation"]
    canvas.camera.last_c_d = canvas.opts["distance"]
    canvas.camera.t_center = None


def _settle_camera(canvas, max_ticks=120):
    for _ in range(max_ticks):
        canvas.camera._physics_tick()


class CameraNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _make_canvas(self, model):
        canvas = MCanvas3D()
        canvas.camera.smooth_timer.stop()
        canvas.resize(1200, 800)
        canvas.current_model = model
        canvas._zoom_coord_cache = None
        canvas._zoom_hit_cache = None
        return canvas

    def test_iso_ortho_zoom_and_orbit_locks_off_center_node(self):
        model = StructuralModel("portal")
        model.load_from_file(str(ROOT / "Example_Project" / "Example_File.mf"))
        canvas = self._make_canvas(model)
        _snap_view(canvas, "ISO")
        self.assertTrue(canvas.is_orthographic)

        node = max(model.nodes.values(), key=lambda n: (-n.x - n.y + n.z))
        sx, sy = _project_point(canvas, node.x, node.y, node.z)
        hit = canvas._find_zoom_target(sx, sy)
        self.assertIsNotNone(hit)
        self.assertAlmostEqual(hit.x(), node.x, places=4)
        self.assertAlmostEqual(hit.y(), node.y, places=4)
        self.assertAlmostEqual(hit.z(), node.z, places=4)

        for _ in range(6):
            canvas.camera.zoom(120, sx, sy, canvas.width(), canvas.height(), hit_point=hit)

        fwd = canvas.camera._view_direction(use_targets=True)
        depth_err = abs(QVector3D.dotProduct(hit - canvas.camera.t_center, fwd))
        self.assertLess(depth_err, 1e-5)

        _settle_camera(canvas)
        sx_before, sy_before = _project_point(canvas, node.x, node.y, node.z)
        self.assertLess(math.hypot(sx_before - sx, sy_before - sy), 0.5)

        canvas.camera.rotate(160, 40)
        for _ in range(25):
            canvas.camera._physics_tick()
            sx_mid, sy_mid = _project_point(canvas, node.x, node.y, node.z)
            self.assertLess(math.hypot(sx_mid - sx_before, sy_mid - sy_before), 0.05)

        _settle_camera(canvas)
        canvas.camera.rotate(560, -20)
        _settle_camera(canvas)
        sx_after, sy_after = _project_point(canvas, node.x, node.y, node.z)
        self.assertLess(math.hypot(sx_after - sx_before, sy_after - sy_before), 0.05)

    def test_3d_perspective_zoom_and_orbit_locks_off_center_node(self):
        model = StructuralModel("portal")
        model.load_from_file(str(ROOT / "Example_Project" / "Example_File.mf"))
        canvas = self._make_canvas(model)
        _snap_view(canvas, "3D")
        self.assertFalse(canvas.is_orthographic)

        node = max(model.nodes.values(), key=lambda n: (-n.x - n.y + n.z))
        sx, sy = _project_point(canvas, node.x, node.y, node.z)
        hit = canvas._find_zoom_target(sx, sy)
        self.assertIsNotNone(hit)

        for _ in range(6):
            canvas.camera.zoom(120, sx, sy, canvas.width(), canvas.height(), hit_point=hit)
        _settle_camera(canvas)

        sx_before, sy_before = _project_point(canvas, node.x, node.y, node.z)
        self.assertLess(math.hypot(sx_before - sx, sy_before - sy), 0.5)

        # Simultaneous zoom + rotate mid-smoothing should also keep the node pinned.
        canvas.camera.zoom(120, sx_before, sy_before, canvas.width(), canvas.height(), hit_point=hit)
        canvas.camera.rotate(160, 30)
        for _ in range(30):
            canvas.camera._physics_tick()
            sx_mid, sy_mid = _project_point(canvas, node.x, node.y, node.z)
            self.assertLess(math.hypot(sx_mid - sx_before, sy_mid - sy_before), 0.05)

        _settle_camera(canvas)
        canvas.camera.rotate(560, -30)
        _settle_camera(canvas)
        sx_after, sy_after = _project_point(canvas, node.x, node.y, node.z)
        self.assertLess(math.hypot(sx_after - sx_before, sy_after - sy_before), 0.05)

    def test_member_midpoint_pivot_selection_and_orbit(self):
        model = StructuralModel("beam")
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(4.0, 0.0, 0.0)
        model.add_element(n1, n2, None)
        canvas = self._make_canvas(model)
        _snap_view(canvas, "3D")

        mid = (2.0, 0.0, 0.0)
        sx, sy = _project_point(canvas, *mid)
        hit = canvas._find_zoom_target(sx, sy)
        self.assertIsNotNone(hit)
        self.assertAlmostEqual(hit.x(), mid[0], places=3)
        self.assertAlmostEqual(hit.y(), mid[1], places=3)
        self.assertAlmostEqual(hit.z(), mid[2], places=3)

        canvas.camera.zoom(120, sx, sy, canvas.width(), canvas.height(), hit_point=hit)
        _settle_camera(canvas)
        sx0, sy0 = _project_point(canvas, *mid)

        canvas.camera.rotate(240, 60)
        _settle_camera(canvas)
        sx1, sy1 = _project_point(canvas, *mid)
        self.assertLess(math.hypot(sx1 - sx0, sy1 - sy0), 0.05)

    def test_grid_intersections_and_outer_grid_edges_without_members(self):
        model = StructuralModel("grid_only")
        grid = GridLines()
        grid.x_grids = [0.0, 4.0, 8.0]
        grid.y_grids = [0.0, 6.0]
        grid.z_grids = [0.0, 3.0]
        model.grid = grid

        canvas = self._make_canvas(model)
        _snap_view(canvas, "3D")

        # 1. Grid intersection corner with zero nodes/elements in model
        corner = (8.0, 6.0, 3.0)
        sx, sy = _project_point(canvas, *corner)
        hit_corner = canvas._find_zoom_target(sx, sy)
        self.assertIsNotNone(hit_corner)
        self.assertAlmostEqual(hit_corner.x(), corner[0], places=3)
        self.assertAlmostEqual(hit_corner.y(), corner[1], places=3)
        self.assertAlmostEqual(hit_corner.z(), corner[2], places=3)

        # 2. Point along an outer grid edge away from intersections
        edge_pt = (2.2, 0.0, 0.0)
        ex, ey = _project_point(canvas, *edge_pt)
        hit_edge = canvas._find_zoom_target(ex, ey)
        self.assertIsNotNone(hit_edge)
        self.assertAlmostEqual(hit_edge.y(), 0.0, places=2)
        self.assertAlmostEqual(hit_edge.z(), 0.0, places=2)
        self.assertGreater(hit_edge.x(), 1.0)
        self.assertLess(hit_edge.x(), 3.5)

        # 3. Zoom close onto outer edge midpoint so both edge endpoints are off-screen
        canvas.opts["center"] = QVector3D(4.0, 0.0, 0.0)
        canvas.opts["distance"] = 1.2
        canvas.opts["azimuth"] = -90.0
        canvas.opts["elevation"] = 20.0
        canvas.camera.t_center = None
        sx_end0, _ = _project_point(canvas, 0.0, 0.0, 0.0)
        sx_end1, _ = _project_point(canvas, 8.0, 0.0, 0.0)
        self.assertTrue(sx_end0 < 0.0 and sx_end1 > canvas.width())

        mx, my = _project_point(canvas, 4.0, 0.0, 0.0)
        hit_mid_edge = canvas._find_zoom_target(mx, my)
        self.assertIsNotNone(hit_mid_edge)
        self.assertAlmostEqual(hit_mid_edge.x(), 4.0, places=2)
        self.assertAlmostEqual(hit_mid_edge.y(), 0.0, places=2)
        self.assertAlmostEqual(hit_mid_edge.z(), 0.0, places=2)

        canvas.camera.set_pivot(hit_mid_edge)
        canvas.camera.rotate(200, 40)
        _settle_camera(canvas)
        mx1, my1 = _project_point(canvas, hit_mid_edge.x(), hit_mid_edge.y(), hit_mid_edge.z())
        self.assertLess(math.hypot(mx1 - mx, my1 - my), 0.05)

    def test_front_joint_depth_priority_prevents_rear_hijack(self):
        model = StructuralModel("three_story")
        model.load_from_file(
            str(ROOT / "Example_Project" / "Staged_Three_Story_Demo" / "Staged_Three_Story_Demo.mf")
        )
        canvas = self._make_canvas(model)
        _snap_view(canvas, "3D")

        mvp, vr2, _, _ = canvas._camera_target_matrices()
        node_depths = []
        for n in model.nodes.values():
            z_eye = -(vr2[0] * n.x + vr2[1] * n.y + vr2[2] * n.z + vr2[3])
            node_depths.append((z_eye, n))
        node_depths.sort(key=lambda item: item[0])

        # Check the closest front-face nodes with small cursor offsets (4-5px).
        hijacks = 0
        checks = 0
        for z_eye, node in node_depths[:8]:
            sx, sy = _project_point(canvas, node.x, node.y, node.z)
            for dx, dy in ((4, 0), (-4, 0), (0, 4), (0, -4)):
                checks += 1
                hit = canvas._find_zoom_target(sx + dx, sy + dy)
                self.assertIsNotNone(hit)
                z_hit = -(vr2[0] * hit.x() + vr2[1] * hit.y() + vr2[2] * hit.z() + vr2[3])
                if z_hit - z_eye > 2.0:
                    hijacks += 1
        self.assertEqual(hijacks, 0, f"Rear geometry hijacked {hijacks}/{checks} front-joint picks")

    def test_direct_orbit_pan_clear_and_double_middle_fit(self):
        model = StructuralModel("portal")
        model.load_from_file(str(ROOT / "Example_Project" / "Example_File.mf"))
        canvas = self._make_canvas(model)
        _snap_view(canvas, "3D")

        nodes = list(model.nodes.values())
        n_a = nodes[0]
        n_b = nodes[-1]

        # Lock pivot onto n_a via zoom
        sxa, sya = _project_point(canvas, n_a.x, n_a.y, n_a.z)
        hit_a = canvas._find_zoom_target(sxa, sya)
        canvas.camera.zoom(120, sxa, sya, canvas.width(), canvas.height(), hit_point=hit_a)
        _settle_camera(canvas)
        self.assertIsNotNone(canvas.camera.pivot_point)

        # Empty-space strict target check returns None -> existing pivot stays intact
        canvas.show_grid = False
        canvas._zoom_coord_cache = None
        self.assertIsNone(canvas._find_zoom_target(5.0, 5.0, strict_only=True))
        canvas.show_grid = True
        canvas._zoom_coord_cache = None

        # Strict target check on n_b returns n_b -> direct orbit updates pivot
        sxb, syb = _project_point(canvas, n_b.x, n_b.y, n_b.z)
        hit_b = canvas._find_zoom_target(sxb, syb, strict_only=True)
        self.assertIsNotNone(hit_b)
        canvas.camera.set_pivot(hit_b)
        canvas.show_pivot_dot(True)
        dot_pos = canvas.pivot_dot.pos[0]
        self.assertAlmostEqual(float(dot_pos[0]), n_b.x, places=3)
        self.assertAlmostEqual(float(dot_pos[1]), n_b.y, places=3)
        self.assertAlmostEqual(float(dot_pos[2]), n_b.z, places=3)

        # Pan clears pivot
        canvas.camera.pan(25, -15, canvas.width(), canvas.height())
        self.assertIsNone(canvas.camera.pivot_point)

        # Double-middle-click fits selection when selected, setting pivot to selection center
        canvas.selected_node_ids = [n_b.id]
        ev = QMouseEvent(
            QMouseEvent.Type.MouseButtonDblClick,
            QPointF(100.0, 100.0),
            Qt.MouseButton.MiddleButton,
            Qt.MouseButton.MiddleButton,
            Qt.KeyboardModifier.NoModifier,
        )
        canvas.mouseDoubleClickEvent(ev)
        self.assertIsNotNone(canvas.camera.pivot_point)
        self.assertAlmostEqual(canvas.camera.t_center.x(), n_b.x, places=3)
        self.assertAlmostEqual(canvas.camera.t_center.y(), n_b.y, places=3)
        self.assertAlmostEqual(canvas.camera.t_center.z(), n_b.z, places=3)

        # Clear selection -> double-middle-click fits full model and clears pivot
        canvas.selected_node_ids = []
        canvas.mouseDoubleClickEvent(ev)
        self.assertIsNone(canvas.camera.pivot_point)
        expected_center, _, _ = canvas.compute_model_bbox(model)
        self.assertAlmostEqual(canvas.camera.t_center.x(), expected_center.x(), places=3)
        self.assertAlmostEqual(canvas.camera.t_center.y(), expected_center.y(), places=3)
        self.assertAlmostEqual(canvas.camera.t_center.z(), expected_center.z(), places=3)

    def test_project_tabs_camera_pivot_roundtrip(self):
        model = StructuralModel("portal")
        model.load_from_file(str(ROOT / "Example_Project" / "Example_File.mf"))
        canvas = self._make_canvas(model)
        _snap_view(canvas, "ISO")
        canvas.camera.set_pivot(QVector3D(1.5, 2.5, 3.5))

        captured = capture_canvas_camera(canvas)
        self.assertEqual(captured["pivot_point"], (1.5, 2.5, 3.5))

        canvas.camera.clear_pivot()
        restore_canvas_camera(SimpleNamespace(), canvas, captured, is_active_canvas=False)
        self.assertIsNotNone(canvas.camera.pivot_point)
        self.assertAlmostEqual(canvas.camera.pivot_point.x(), 1.5, places=5)
        self.assertAlmostEqual(canvas.camera.pivot_point.y(), 2.5, places=5)
        self.assertAlmostEqual(canvas.camera.pivot_point.z(), 3.5, places=5)


if __name__ == "__main__":
    unittest.main()
