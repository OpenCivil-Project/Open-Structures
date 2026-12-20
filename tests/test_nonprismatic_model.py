import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from core.integrity_checks import (
    check_section_in_use,
    check_section_material_change_allowed,
    check_section_rename_allowed,
)
from core.model import StructuralModel, LoadCase
from core.nonprismatic import (
    NONPRISMATIC_LAYOUT_DOMAIN,
    get_cardinal_offset_from_bbox,
    interpolate_section_properties,
    is_nonprismatic_section,
    resolve_segments,
    validate_nonprismatic_segments,
)
from core.properties import Material, NonprismaticSection, NonprismaticSegment, RectangularSection
from app.commands import CmdAssignSection, CmdDrawFrame
from app.dialogs.assign_frame_section_dialog import AssignFrameSectionDialog
from app.dialogs.nonprismatic_section_dialog import NonprismaticSectionDialog
from core.solver.linear_static.data_manager import DataManager
from core.opensees_port.OS_OP import OpenCivilToOpenSees


_APP = QApplication.instance() or QApplication([])


def _make_base_model():
    model = StructuralModel("NPTest")
    mat = Material("C30", 3.2e10, 0.2, 24000.0, "Concrete")
    mat2 = Material("S355", 2.1e11, 0.3, 78500.0, "Steel")
    model.add_material(mat)
    model.add_material(mat2)
    s_big = RectangularSection("B_80x90", mat, 0.80, 0.90)
    s_mid = RectangularSection("B_80x70", mat, 0.80, 0.70)
    s_steel = RectangularSection("ST_40x40", mat2, 0.40, 0.40)
    model.add_section(s_big)
    model.add_section(s_mid)
    model.add_section(s_steel)
    return model, mat, mat2, s_big, s_mid, s_steel


class TestNonprismaticModelPhase1(unittest.TestCase):
    def test_layout_domain_constant(self):
        self.assertEqual(NONPRISMATIC_LAYOUT_DOMAIN, "clear_span")

    def test_resolve_segments_absolute_and_proportional(self):
        segs = [
            NonprismaticSegment("B_80x90", "B_80x70", 1.0, "Absolute", "Cubic", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x70", 1.0, "Proportional", "Linear", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x70", 3.0, "Proportional", "Linear", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x90", 1.0, "Absolute", "Cubic", "Linear"),
        ]
        res = resolve_segments(segs, 10.0)
        self.assertEqual(len(res), 4)
        self.assertAlmostEqual(res[0]["length"], 1.0)
        self.assertAlmostEqual(res[1]["length"], 2.0)  # 25% of 8.0 m
        self.assertAlmostEqual(res[2]["length"], 6.0)  # 75% of 8.0 m
        self.assertAlmostEqual(res[3]["length"], 1.0)
        self.assertAlmostEqual(res[-1]["x1"], 10.0)

        with self.assertRaises(ValueError):
            resolve_segments(segs, 1.5)  # 2.0 m Abs > 1.5 m clear span
        with self.assertRaises(ValueError):
            resolve_segments(segs, 2.0)  # 0 m left for Proportional
        with self.assertRaises(ValueError):
            resolve_segments([NonprismaticSegment("B_80x70", "B_80x70", 2.0, "Absolute")], 4.0)

    def test_variation_laws_and_axis_mapping(self):
        model, mat, _, s_big, s_mid, _ = _make_base_model()
        pi = {"A": s_big.A, "A_gross": s_big.A, "J": s_big.J, "I22": s_big.I22, "I33": s_big.I33, "As2": s_big.Asy, "As3": s_big.Asz}
        pj = {"A": s_mid.A, "A_gross": s_mid.A, "J": s_mid.J, "I22": s_mid.I22, "I33": s_mid.I33, "As2": s_mid.Asy, "As3": s_mid.Asz}
        m_dict = {"E": mat.E, "G": mat.G, "rho": mat.density}

        mid_lin = interpolate_section_properties(pi, m_dict, pj, m_dict, 0.5, "Linear", "Linear")
        mid_par = interpolate_section_properties(pi, m_dict, pj, m_dict, 0.5, "Parabolic", "Linear")
        mid_cub = interpolate_section_properties(pi, m_dict, pj, m_dict, 0.5, "Cubic", "Linear")

        # Width b is identical (0.80) for both sections, depth h varies 0.90 -> 0.70.
        # In OpenCivil, I22 = b*h^3/12 (depth-driven = ETABS EI33).
        self.assertAlmostEqual(mid_lin["I22"], 0.5 * (s_big.I22 + s_mid.I22))
        expected_par = (0.5 * (s_big.I22 ** 0.5 + s_mid.I22 ** 0.5)) ** 2
        expected_cub = (0.5 * (s_big.I22 ** (1.0 / 3.0) + s_mid.I22 ** (1.0 / 3.0))) ** 3
        self.assertAlmostEqual(mid_par["I22"], expected_par)
        self.assertAlmostEqual(mid_cub["I22"], expected_cub)
        # Cubic depth interpolation at midpoint should match rectangular b * h_mid^3 / 12!
        h_mid = 0.80
        self.assertAlmostEqual(mid_cub["I22"], 0.80 * (h_mid ** 3) / 12.0, places=12)

        # Identical start/end returns exact section props for all laws
        for law in ("Linear", "Parabolic", "Cubic"):
            eq = interpolate_section_properties(pj, m_dict, pj, m_dict, 0.37, law, law)
            self.assertAlmostEqual(eq["I22"], s_mid.I22, places=14)
            self.assertAlmostEqual(eq["I33"], s_mid.I33, places=14)

    def test_validation_single_material_and_no_nesting(self):
        model, mat, _, s_big, s_mid, _ = _make_base_model()
        with self.assertRaises(ValueError):
            validate_nonprismatic_segments(
                [NonprismaticSegment("B_80x90", "ST_40x40", 1.0, "Proportional")],
                model.sections,
            )
        np_sec = NonprismaticSection(
            "NP1",
            mat,
            [NonprismaticSegment("B_80x90", "B_80x70", 1.0, "Proportional")],
            sections_map=model.sections,
        )
        model.add_section(np_sec)
        with self.assertRaises(ValueError):
            validate_nonprismatic_segments(
                [NonprismaticSegment("NP1", "B_80x70", 1.0, "Proportional")],
                model.sections,
            )

    def test_save_load_roundtrip_and_reverse_order(self):
        model, mat, _, s_big, s_mid, _ = _make_base_model()
        segs = [
            NonprismaticSegment("B_80x90", "B_80x70", 1.0, "Absolute", "Cubic", "Linear"),
            NonprismaticSegment("B_80x70", "B_80x70", 1.0, "Proportional", "Linear", "Linear"),
        ]
        np_sec = NonprismaticSection("HaunchBeam", mat, segs, color=(0.0, 1.0, 0.0, 1.0), notes="Test note", sections_map=model.sections)
        model.add_section(np_sec)

        n1 = model.add_node(0.0, 0.0, 0.0)
        n2 = model.add_node(6.0, 0.0, 0.0)
        el = model.add_element(n1, n2, np_sec)
        el.cardinal_point = 8

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "np_test.mf")
            model.save_to_file(path)

            # Verify JSON structure and reverse order resilience: move nonprismatic first in JSON
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            secs = raw["sections"]
            np_items = [s for s in secs if s.get("type") == "nonprismatic"]
            pr_items = [s for s in secs if s.get("type") != "nonprismatic"]
            self.assertEqual(len(np_items), 1)
            # Prismatic dicts must NOT contain nonprismatic-only keys
            for p in pr_items:
                self.assertNotIn("segments", p)
                self.assertNotIn("bbox_start", p)
            raw["sections"] = np_items + pr_items
            rev_path = os.path.join(tmp, "np_rev.mf")
            with open(rev_path, "w", encoding="utf-8") as f:
                json.dump(raw, f)

            reloaded = StructuralModel("Reloaded")
            reloaded.load_from_file(rev_path)
            self.assertIn("HaunchBeam", reloaded.sections)
            r_sec = reloaded.sections["HaunchBeam"]
            self.assertTrue(is_nonprismatic_section(r_sec))
            self.assertEqual(r_sec.notes, "Test note")
            self.assertEqual(len(r_sec.segments), 2)
            self.assertEqual(r_sec.segments[0].ei33_variation, "Cubic")
            self.assertEqual(reloaded.elements[el.id].section.name, "HaunchBeam")
            self.assertEqual(reloaded.elements[el.id].cardinal_point, 8)
            self.assertAlmostEqual(r_sec.get_bbox_offsets("start")[3], 0.45)
            self.assertAlmostEqual(r_sec.get_bbox_offsets("end")[3], 0.35)

    def test_old_mf_file_still_opens(self):
        fixture = os.path.abspath(os.path.join(os.path.dirname(__file__), "fixtures", "solid_existing_beam.mf"))
        self.assertTrue(os.path.exists(fixture))
        model = StructuralModel("Old")
        model.load_from_file(fixture)
        self.assertGreater(len(model.elements), 0)
        self.assertTrue(all(not is_nonprismatic_section(s) for s in model.sections.values()))

    def test_integrity_checks_and_divide_join_blocks(self):
        model, mat, _, s_big, s_mid, _ = _make_base_model()
        np_sec = NonprismaticSection(
            "NP1",
            mat,
            [NonprismaticSegment("B_80x90", "B_80x70", 1.0, "Proportional")],
            sections_map=model.sections,
        )
        model.add_section(np_sec)

        in_use, msg = check_section_in_use(model, "B_80x90")
        self.assertTrue(in_use)
        self.assertIn("NP1", msg)

        ok_ren, msg_ren = check_section_rename_allowed(model, "B_80x90", "B_Renamed")
        self.assertFalse(ok_ren)
        self.assertIn("NP1", msg_ren)

        ok_mat, msg_mat = check_section_material_change_allowed(model, "B_80x90", "S355")
        self.assertFalse(ok_mat)
        self.assertIn("NP1", msg_mat)

        n1 = model.add_node(0, 0, 0)
        n2 = model.add_node(4, 0, 0)
        n3 = model.add_node(8, 0, 0)
        e1 = model.add_element(n1, n2, np_sec)
        e2 = model.add_element(n2, n3, s_mid)
        with self.assertRaises(ValueError):
            model.divide_frame_by_number(e1.id, 2)
        with self.assertRaises(ValueError):
            model.join_frames([e1.id, e2.id], e1.id)

    def test_commands_and_cardinal_preservation(self):
        model, mat, _, s_big, s_mid, _ = _make_base_model()
        np_sec = NonprismaticSection(
            "NP1",
            mat,
            [NonprismaticSegment("B_80x90", "B_80x70", 1.0, "Proportional")],
            sections_map=model.sections,
        )
        model.add_section(np_sec)

        class _Win:
            def draw_both_canvases(self):
                pass

        win = _Win()
        # CmdDrawFrame preserves cardinal_point on nonprismatic
        cmd_draw = CmdDrawFrame(model, win, (0, 0, 0), (5, 0, 0), np_sec, cardinal_point=8)
        cmd_draw.redo()
        el = model.elements[cmd_draw.created_elem_id]
        self.assertEqual(el.cardinal_point, 8)
        self.assertEqual(tuple(el.joint_offset_i), (0.0, 0.0, 0.0))

        # CmdAssignSection switches section cleanly with undo/redo, preserving cardinal_point
        cmd_assign = CmdAssignSection(model, win, [el.id], s_mid)
        cmd_assign.redo()
        self.assertIs(el.section, s_mid)
        self.assertEqual(el.cardinal_point, 8)
        cmd_assign.undo()
        self.assertIs(el.section, np_sec)
        self.assertEqual(el.cardinal_point, 8)

    def test_phase2_solver_validation_and_nonlinear_guard(self):
        model, mat, _, s_big, s_mid, _ = _make_base_model()
        np_sec = NonprismaticSection(
            "NP1",
            mat,
            [NonprismaticSegment("B_80x90", "B_80x70", 1.0, "Proportional")],
            sections_map=model.sections,
        )
        model.add_section(np_sec)
        n1 = model.add_node(0, 0, 0)
        n2 = model.add_node(5, 0, 0)
        n1.restraints = [True] * 6
        model.add_element(n1, n2, np_sec)
        lc_nl = LoadCase("PUSH", "Nonlinear Static")
        lc_nl.loads = [("DEAD", 1.0)]
        model.load_cases["PUSH"] = lc_nl

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "valid_np.mf")
            model.save_to_file(path)

            # Native DataManager and OpenSees accept Linear Static on valid nonprismatic
            dm = DataManager(path)
            dm.process_all("DEAD")
            self.assertEqual(len(dm.elements), 1)
            self.assertTrue(dm.elements[0].get("is_nonprismatic"))

            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            conv = OpenCivilToOpenSees(raw)
            conv.build_model("DEAD")
            self.assertEqual(conv.unsupported, [])

            # OpenSees blocks Nonlinear Static on nonprismatic with E209
            conv_nl = OpenCivilToOpenSees(raw)
            with self.assertRaises(Exception) as ctx_os:
                conv_nl.build_model("PUSH")
            self.assertEqual(getattr(ctx_os.exception, "error_code", None), "E209")

            # Segment overflow blocks both native and OpenSees with E210
            np_bad = NonprismaticSection(
                "NP_OVER",
                mat,
                [NonprismaticSegment("B_80x90", "B_80x70", 10.0, "Absolute")],
                sections_map=model.sections,
            )
            model.add_section(np_bad)
            next(iter(model.elements.values())).section = np_bad
            bad_path = os.path.join(tmp, "over_np.mf")
            model.save_to_file(bad_path)

            dm_bad = DataManager(bad_path)
            with self.assertRaises(Exception) as ctx_bad:
                dm_bad.process_all("DEAD")
            self.assertEqual(getattr(ctx_bad.exception, "error_code", None), "E210")

            with open(bad_path, "r", encoding="utf-8") as f:
                raw_bad = json.load(f)
            conv_bad = OpenCivilToOpenSees(raw_bad)
            with self.assertRaises(Exception) as ctx_os_bad:
                conv_bad.build_model("DEAD")
            self.assertEqual(getattr(ctx_os_bad.exception, "error_code", None), "E210")

    def test_dialogs_smoke_offscreen(self):
        model, mat, _, s_big, s_mid, _ = _make_base_model()
        dlg = NonprismaticSectionDialog(model)
        dlg.name_edit.setText("NP_UI")
        dlg._copy_current_row()
        self.assertEqual(dlg.table.rowCount(), 2)
        dlg.combo_cardinal.setCurrentIndex(7)  # 8 (Top Center)
        dlg._refresh_previews()

        # Verify both preview widgets paint cleanly with visible beam/section geometry (no paintEvent crash)
        dlg.cross_preview.resize(320, 170)
        dlg.elev_preview.resize(640, 180)
        for widget in (dlg.cross_preview, dlg.elev_preview):
            img = widget.grab().toImage()
            self.assertFalse(img.isNull())
            unique_rgb = set()
            for y in range(0, img.height(), 4):
                for x in range(0, img.width(), 4):
                    unique_rgb.add(img.pixel(x, y))
            # Must contain background, grid, filled section/beam color, outline, and axes/datum
            self.assertGreaterEqual(len(unique_rgb), 4)

        dlg._on_ok()
        self.assertIn("NP_UI", model.sections)
        self.assertTrue(is_nonprismatic_section(model.sections["NP_UI"]))

        # Fake minimal main window for AssignFrameSectionDialog smoke test
        n1 = model.add_node(0, 0, 0)
        n2 = model.add_node(5, 0, 0)
        el = model.add_element(n1, n2, s_mid)
        cmds = []

        class _Win:
            def __init__(self, m):
                self.model = m
                self.selected_ids = [el.id]
            def add_command(self, c):
                c.redo()
                cmds.append(c)

        win = _Win(model)
        adlg = AssignFrameSectionDialog(win, preselected="NP_UI")
        adlg._on_ok()
        self.assertEqual(len(cmds), 1)
        self.assertEqual(el.section.name, "NP_UI")


if __name__ == "__main__":
    unittest.main()
