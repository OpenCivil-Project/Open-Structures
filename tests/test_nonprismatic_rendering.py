import os
import sys
import unittest
import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "app"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from core.model import StructuralModel
from core.nonprismatic import (
    interpolate_section_polygon,
    sample_nonprismatic_profile_at,
)
from core.properties import (
    CircularSection,
    ISection,
    Material,
    NonprismaticSection,
    NonprismaticSegment,
    RectangularSection,
)
from app.canvas import MCanvas3D
from app.dialogs.section_viewer_dialog import CrossSectionViewerDialog


class _StubCanvas:
    """Minimal canvas stub exercising MCanvas3D nonprismatic loft methods without OpenGL."""

    def __init__(self):
        self.ex_vertices = []
        self.ex_faces = []
        self.ex_colors = []
        self.ex_normals = []
        self.ex_edges = []
        self.ex_edge_colors = []
        self.deflection_scale = 10.0
        self.anim_factor = 1.0
        self.contour_active = False
        self.current_model = None

    def _get_consistent_axes(self, el):
        return el.get_local_axes()

    def _get_frame_deflected_shape(self, el, p1, p2, res_i, res_j, v1, v2, v3, scale=1.0, num_points=21):
        p1 = np.asarray(p1, dtype=float)
        p2 = np.asarray(p2, dtype=float)
        out = []
        for k in range(num_points):
            s = k / (num_points - 1) if num_points > 1 else 0.0
            pos = (1.0 - s) * p1 + s * p2 + np.array([0.0, 0.0, -0.05 * scale * np.sin(np.pi * s)])
            out.append((pos, v1, 0.0))
        return out

    def update_inspection_dot(self, el, ratio):
        self._last_dot = (el.id, ratio)

    def hide_inspection_dot(self):
        pass

    _add_loft_segment = MCanvas3D._add_loft_segment
    _add_loft_to_arrays = MCanvas3D._add_loft_to_arrays
    _loft_nonprismatic_element = MCanvas3D._loft_nonprismatic_element


class TestNonprismaticRendering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.mat = Material("C30", 3.2e10, 0.2, 24000.0, "Concrete")
        self.s_big = RectangularSection("B_80x90", self.mat, 0.80, 0.90)
        self.s_mid = RectangularSection("B_80x70", self.mat, 0.80, 0.70)
        self.s_circ = CircularSection("C_60", self.mat, 0.60)
        self.s_i1 = ISection("I_1", self.mat, 0.50, 0.25, 0.02, 0.012, 0.25, 0.02)
        self.s_i2 = ISection("I_2", self.mat, 0.80, 0.30, 0.025, 0.015, 0.30, 0.025)

    def test_interpolate_section_polygon_same_and_mismatched_shapes(self):
        # Rect -> Rect midpoint
        pts_rect = interpolate_section_polygon(self.s_big, self.s_mid, 0.5)
        self.assertEqual(len(pts_rect), 4)
        zs = [p[1] for p in pts_rect]
        self.assertAlmostEqual(max(zs) - min(zs), 0.80, places=9)

        # ISection -> ISection keeps exact I-shape vertex count
        pts_i = interpolate_section_polygon(self.s_i1, self.s_i2, 0.5)
        self.assertEqual(len(pts_i), len(self.s_i1.get_shape_coords()))
        zs_i = [p[1] for p in pts_i]
        self.assertAlmostEqual(max(zs_i) - min(zs_i), 0.65, places=9)

        # Mismatched Rect -> Circle falls back cleanly to interpolated 4-gon bounding box
        pts_mix = interpolate_section_polygon(self.s_big, self.s_circ, 0.5)
        self.assertEqual(len(pts_mix), 4)
        ys_m = [p[0] for p in pts_mix]
        zs_m = [p[1] for p in pts_mix]
        self.assertAlmostEqual(max(ys_m) - min(ys_m), 0.70, places=9)  # avg(0.80, 0.60)
        self.assertAlmostEqual(max(zs_m) - min(zs_m), 0.75, places=9)  # avg(0.90, 0.60)

    def test_sample_profile_clear_span_rigid_zones_and_top_center_flush(self):
        model = StructuralModel("RenderNP")
        model.add_material(self.mat)
        model.add_section(self.s_big)
        model.add_section(self.s_mid)
        segs = [
            NonprismaticSegment("B_80x90", "B_80x70", 1.0, "Absolute", "Cubic", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x70", 1.0, "Proportional", "Linear", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x90", 1.0, "Absolute", "Cubic", "Linear"),
        ]
        np_sec = NonprismaticSection("Haunch", self.mat, segs, sections_map=model.sections)
        model.add_section(np_sec)

        L_total = 8.0
        off_i, off_j, rz = 0.5, 0.5, 1.0  # clear span [0.5, 7.5], haunches [0.5,1.5] and [6.5,7.5]

        # Every station along [0, L_total] keeps top face strictly flush at z = 0 for cardinal 8
        for x in np.linspace(0.0, L_total, 41):
            coords, (ys, zs) = sample_nonprismatic_profile_at(
                np_sec, model.sections, L_total, off_i, off_j, rz, float(x), cardinal_point=8
            )
            self.assertEqual(len(coords), 4)
            self.assertAlmostEqual(ys, 0.0, places=9)
            z_top_world = max(p[1] + zs for p in coords)
            self.assertAlmostEqual(z_top_world, 0.0, places=9)

        # Rigid zone x=0.25 -> full 0.90 depth
        c_rz, _ = sample_nonprismatic_profile_at(np_sec, model.sections, L_total, off_i, off_j, rz, 0.25, 8)
        self.assertAlmostEqual(max(p[1] for p in c_rz) - min(p[1] for p in c_rz), 0.90, places=9)
        # Halfway along i-haunch x=1.0 -> 0.80 depth
        c_h, _ = sample_nonprismatic_profile_at(np_sec, model.sections, L_total, off_i, off_j, rz, 1.0, 8)
        self.assertAlmostEqual(max(p[1] for p in c_h) - min(p[1] for p in c_h), 0.80, places=9)
        # Midspan x=4.0 -> 0.70 depth
        c_m, _ = sample_nonprismatic_profile_at(np_sec, model.sections, L_total, off_i, off_j, rz, 4.0, 8)
        self.assertAlmostEqual(max(p[1] for p in c_m) - min(p[1] for p in c_m), 0.70, places=9)

    def test_tapered_loft_segment_and_arrays(self):
        stub = _StubCanvas()
        sh_a = self.s_big.get_shape_coords()
        sh_b = self.s_mid.get_shape_coords()
        v2 = np.array([0.0, 1.0, 0.0])
        v3 = np.array([0.0, 0.0, 1.0])
        col = np.array([0.5, 0.5, 0.5, 0.5], dtype=np.float32)
        edge_c = np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32)

        stub._add_loft_segment(
            np.array([0.0, 0.0, -0.45]), np.array([1.0, 0.0, -0.35]),
            v2, v3, v2, v3, sh_a, col, True, edge_c,
            draw_start_ring=True, draw_end_ring=True, draw_caps=True, shape_b=sh_b,
        )
        verts = np.asarray(stub.ex_vertices)
        # Start plane (x=0): z spans [-0.90, 0.0]; End plane (x=1): z spans [-0.70, 0.0]
        va = verts[np.isclose(verts[:, 0], 0.0)]
        vb = verts[np.isclose(verts[:, 0], 1.0)]
        self.assertAlmostEqual(float(va[:, 2].max()), 0.0, places=6)
        self.assertAlmostEqual(float(va[:, 2].min()), -0.90, places=6)
        self.assertAlmostEqual(float(vb[:, 2].max()), 0.0, places=6)
        self.assertAlmostEqual(float(vb[:, 2].min()), -0.70, places=6)
        self.assertGreater(len(stub.ex_edges), 0)

        # Also test _add_loft_to_arrays with shape_b
        ev, ef, ec, ee, eec = [], [], [], [], []
        stub._add_loft_to_arrays(
            np.array([0.0, 0.0, -0.45]), np.array([1.0, 0.0, -0.35]),
            v2, v3, v2, v3, sh_a, col, True, edge_c,
            draw_start_ring=True, draw_end_ring=True,
            ex_vertices=ev, ex_faces=ef, ex_colors=ec, ex_edges=ee, ex_edge_colors=eec,
            draw_caps=True, shape_b=sh_b,
        )
        arr = np.asarray(ev)
        self.assertAlmostEqual(float(arr[:4, 2].min()), -0.90, places=6)
        self.assertAlmostEqual(float(arr[4:, 2].min()), -0.70, places=6)
        self.assertAlmostEqual(float(arr[:, 2].max()), 0.0, places=6)

    def test_loft_nonprismatic_element_undeformed_deflected_and_overflow_fallback(self):
        model = StructuralModel("LoftNP")
        model.add_material(self.mat)
        model.add_section(self.s_big)
        model.add_section(self.s_mid)
        segs = [
            NonprismaticSegment("B_80x90", "B_80x70", 1.0, "Absolute", "Cubic", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x70", 1.0, "Proportional", "Linear", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x90", 1.0, "Absolute", "Cubic", "Linear"),
        ]
        np_sec = NonprismaticSection("Haunch", self.mat, segs, sections_map=model.sections)
        model.add_section(np_sec)
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(8.0, 0.0, 0.0)
        el = model.add_element(n1, n2, np_sec)
        el.end_offset_i = 0.5
        el.end_offset_j = 0.5
        el.rigid_zone_factor = 1.0
        el.cardinal_point = 8  # Top Center

        # Undeformed loft: 3 clear-span intervals (seg1, seg2, seg3) on [0.5, 7.5];
        # end-offset zones [0, 0.5) and (7.5, 8.0] disappear just like normal frames
        # for BOTH rigid_zone_factor = 1.0 AND rigid_zone_factor = 0.0!
        for rz_val in (1.0, 0.0):
            el.rigid_zone_factor = rz_val
            stub = _StubCanvas()
            fb_pos, fb_col = [], []
            stub._loft_nonprismatic_element(
                model, el, np_sec, True, False, {}, False, 0.0, 1.0,
                0.5, True, np.array([0, 0, 0, 1], dtype=np.float32),
                [], [], [], fb_pos, fb_col,
            )
            self.assertEqual(len(fb_pos), 0)
            verts = np.asarray(stub.ex_vertices)
            self.assertAlmostEqual(float(verts[:, 0].min()), 0.5, places=6)
            self.assertAlmostEqual(float(verts[:, 0].max()), 7.5, places=6)
            self.assertAlmostEqual(float(verts[:, 2].max()), 0.0, places=6)
            self.assertAlmostEqual(float(verts[:, 2].min()), -0.90, places=6)
            # Midspan segment boundary vertices at x=1.5 and x=6.5 span [-0.70, 0.0]
            v_mid = verts[(verts[:, 0] >= 1.49) & (verts[:, 0] <= 6.51)]
            self.assertGreater(len(v_mid), 0)
            self.assertAlmostEqual(float(v_mid[:, 2].min()), -0.70, places=6)

        # Deflected loft also remains trimmed to [0.5, 7.5]
        el.rigid_zone_factor = 1.0
        stub_def = _StubCanvas()
        disps = {str(n1.id): [0.0] * 6, str(n2.id): [0.0] * 6}
        stub_def._loft_nonprismatic_element(
            model, el, np_sec, True, True, disps, False, 0.0, 1.0,
            0.5, True, np.array([0, 0, 0, 1], dtype=np.float32),
            [], [], [], [], [],
        )
        self.assertGreater(len(stub_def.ex_vertices), 0)
        self.assertGreater(len(stub_def.ex_faces), 0)
        v_def = np.asarray(stub_def.ex_vertices)
        self.assertAlmostEqual(float(v_def[:, 0].min()), 0.5, places=6)
        self.assertAlmostEqual(float(v_def[:, 0].max()), 7.5, places=6)

        # Overflowing layout falls back gracefully to centerline (no crash)
        el.end_offset_i = 3.5
        el.end_offset_j = 3.5  # L_clear = 1.0 < 2.0 absolute haunches
        stub_fb = _StubCanvas()
        fb_pos2, fb_col2 = [], []
        stub_fb._loft_nonprismatic_element(
            model, el, np_sec, True, False, {}, False, 0.0, 1.0,
            0.5, True, np.array([0, 0, 0, 1], dtype=np.float32),
            [], [], [], fb_pos2, fb_col2,
        )
        self.assertEqual(len(stub_fb.ex_vertices), 0)
        self.assertEqual(len(fb_pos2), 2)

    def test_section_viewer_dialog_samples_station(self):
        model = StructuralModel("ViewerNP")
        model.add_material(self.mat)
        model.add_section(self.s_big)
        model.add_section(self.s_mid)
        segs = [
            NonprismaticSegment("B_80x90", "B_80x70", 1.0, "Absolute", "Cubic", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x70", 1.0, "Proportional", "Linear", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x90", 1.0, "Absolute", "Cubic", "Linear"),
        ]
        np_sec = NonprismaticSection("Haunch", self.mat, segs, sections_map=model.sections)
        model.add_section(np_sec)
        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(6.0, 0.0, 0.0)
        el = model.add_element(n1, n2, np_sec)
        el.cardinal_point = 8

        stub = _StubCanvas()
        stub.current_model = model
        dlg = CrossSectionViewerDialog(model, stub, [el])
        dlg.draw_2d_section(el, 0.0, 0.0)
        item_end = dlg.plot.listDataItems()[0]
        y_end = item_end.getData()[1]
        h_end = float(np.max(y_end) - np.min(y_end))

        dlg.draw_2d_section(el, 3.0, 0.5)
        item_mid = dlg.plot.listDataItems()[0]
        y_mid = item_mid.getData()[1]
        h_mid = float(np.max(y_mid) - np.min(y_mid))

        self.assertGreater(h_end, h_mid)
        dlg.close()


if __name__ == "__main__":
    unittest.main()
