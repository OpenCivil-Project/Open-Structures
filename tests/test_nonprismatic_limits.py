import json
import os
import sys
import tempfile
import unittest
import warnings
from types import SimpleNamespace

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
LINEAR_STATIC_DIR = os.path.join(ROOT, "core", "solver", "linear_static")
if LINEAR_STATIC_DIR not in sys.path:
    sys.path.insert(0, LINEAR_STATIC_DIR)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from core.model import StructuralModel, LoadPattern, LoadCase, NodalLoad
from core.properties import (
    HingeProperty,
    Material,
    NonprismaticSection,
    NonprismaticSegment,
    RectangularSection,
)
from core.model_s2k import export_sap2000
from core.staged_analysis import new_stage, validate_staged_case
from core.solver.linear_static.data_manager import DataManager
from core.solver.linear_static.hinge_loader import build_hinge_elements
from core.solver.linear_static.nonlinear_engine import run_nonlinear_analysis
from core.solver.buckling.buckling_engine import run_buckling_analysis
from core.opensees_port.OS_OP import build_nonlinear_domain
from core.opensees_port.os_nonlinear import ConversionError, NonlinearSectionBuilder
from core.opensees_port.os_buckling import _prepare as os_buckling_prepare
from core.opensees_port.os_time_history import run_opensees_time_history
from core.opensees_port.python_export import export_opensees_package
from core.solver.solid_elements.solid_mesher import SolidMesher
from core.solver.solid_elements.hex8_mesher import _prism as hex8_prism
from core.api.adapter_families import FamilyRegistry
from core.api.gui_hooks.nvm_engine import compute_nvm_data as legacy_compute_nvm_data
from app.dialogs.hinge_dialog import HingePropertyDialog
from app.dialogs.frame_results_dialog import MemberAnalyzer as LegacyMemberAnalyzer
from app.section_designer.section_designer_dialog import SectionDesignerDialog


def _build_np_model():
    model = StructuralModel("LimitsNP")
    mat = Material("C30", 3.2e10, 0.2, 24000.0, "Concrete")
    model.add_material(mat)
    s_big = RectangularSection("B_80x90", mat, 0.80, 0.90)
    s_mid = RectangularSection("B_80x70", mat, 0.80, 0.70)
    model.add_section(s_big)
    model.add_section(s_mid)
    np_sec = NonprismaticSection(
        "NP_Haunch",
        mat,
        [NonprismaticSegment("B_80x90", "B_80x70", 1.0, "Proportional", "Cubic", "Linear")],
        sections_map=model.sections,
    )
    model.add_section(np_sec)

    n1 = model.add_node(0.0, 0.0, 0.0)
    n2 = model.add_node(5.0, 0.0, 0.0)
    n1.restraints = [True] * 6
    el = model.add_element(n1, n2, np_sec)

    model.load_patterns["DEAD"] = LoadPattern("DEAD", "Dead", self_weight_multiplier=1.0)
    model.loads.append(NodalLoad(n2.id, "DEAD", fz=-10000.0))

    lc_lin = LoadCase("DEAD", "Linear Static")
    lc_lin.loads = [("DEAD", 1.0)]
    model.load_cases["DEAD"] = lc_lin

    lc_nl = LoadCase("PUSH", "Nonlinear Static")
    lc_nl.loads = [("DEAD", 1.0)]
    model.load_cases["PUSH"] = lc_nl

    lc_buck = LoadCase("BUCK", "Buckling")
    lc_buck.loads = [("DEAD", 1.0)]
    model.load_cases["BUCK"] = lc_buck

    lc_th = LoadCase("TH1", "Time History")
    lc_th.loads = [("DEAD", 1.0)]
    model.load_cases["TH1"] = lc_th

    return model, mat, s_big, s_mid, np_sec, el


class TestNonprismaticLimits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_hinge_assignment_and_hinge_dialog_and_loader_blocked(self):
        model, _, _, _, np_sec, el = _build_np_model()
        hp = HingeProperty("FH1")
        model.add_hinge_property(hp)

        # Model API blocks hinge assignment on nonprismatic, allows delete
        with self.assertRaises(ValueError):
            model.assign_frame_hinge(el.id, "FH1", 0.5, mode="replace")
        with self.assertRaises(ValueError):
            model.assign_frame_hinge(el.id, "FH1", 0.5, mode="add")
        model.assign_frame_hinge(el.id, "FH1", 0.5, mode="delete")

        # HingePropertyDialog excludes nonprismatic from preview section combo
        dlg = HingePropertyDialog(model)
        combo_items = [dlg.section_combo.itemText(i) for i in range(dlg.section_combo.count())]
        self.assertIn("B_80x90", combo_items)
        self.assertNotIn("NP_Haunch", combo_items)
        dlg._on_section_changed("NP_Haunch")
        self.assertFalse(dlg.calculate_btn.isEnabled())
        dlg.close()

        # hinge_loader blocks handcrafted raw .mf file with a hinge on a nonprismatic element
        with tempfile.TemporaryDirectory() as tmp:
            mf_path = os.path.join(tmp, "hinge_np.mf")
            model.save_to_file(mf_path)
            with open(mf_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            raw["frame_hinges"] = [{"id": 1, "element_id": el.id, "hinge_name": "FH1", "rel_dist": 0.5}]
            raw["hinge_properties"] = [{"name": "FH1", "hinge_length": 0.1, "hinge_length_relative": True,
                                        "fibers": [{"area": 0.01, "coord2": 0.0, "coord3": 0.0, "material": "C30"}]}]
            with open(mf_path, "w", encoding="utf-8") as f:
                json.dump(raw, f)
            dm = DataManager(mf_path)
            dm.process_all("DEAD")
            with self.assertRaises(Exception) as ctx:
                build_hinge_elements(dm)
            self.assertEqual(getattr(ctx.exception, "error_code", None), "E209")

    def test_native_nonlinear_and_buckling_blocked_with_E209(self):
        model, _, _, _, _, _ = _build_np_model()
        with tempfile.TemporaryDirectory() as tmp:
            mf_path = os.path.join(tmp, "nl_buck.mf")
            nl_out = os.path.join(tmp, "nl_out.json")
            bk_out = os.path.join(tmp, "bk_out.json")
            model.save_to_file(mf_path)

            run_nonlinear_analysis(mf_path, nl_out, "PUSH")
            with open(nl_out, "r", encoding="utf-8") as f:
                res_nl = json.load(f)
            self.assertEqual(res_nl.get("status"), "FAILED")
            self.assertIn("nonprismatic", str(res_nl.get("error", {}).get("title", "")).lower())
            self.assertIn("nonlinear", str(res_nl.get("error", {}).get("desc", "")).lower())

            run_buckling_analysis(mf_path, bk_out, nl_out, nl_out, case_name="BUCK")
            with open(bk_out, "r", encoding="utf-8") as f:
                res_bk = json.load(f)
            self.assertEqual(res_bk.get("status"), "FAILED")
            self.assertIn("nonprismatic", str(res_bk.get("error", {}).get("title", "")).lower())
            self.assertIn("buckling", str(res_bk.get("error", {}).get("desc", "")).lower())

    def test_staged_analysis_native_and_opensees_blocked(self):
        model, _, _, _, _, _ = _build_np_model()
        with tempfile.TemporaryDirectory() as tmp:
            mf_path = os.path.join(tmp, "staged_np.mf")
            model.save_to_file(mf_path)
            with open(mf_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            case = {
                "name": "STG1",
                "type": "Staged Analysis",
                "loads": [],
                "staged_initial_active": ["elements:1"],
                "stages": [new_stage("Stage 1")],
            }
            for backend in ("native", "opensees"):
                with self.assertRaises(ValueError) as ctx:
                    validate_staged_case(raw, case, backend=backend)
                self.assertIn("nonprismatic", str(ctx.exception).lower())

    def test_opensees_nonlinear_buckling_time_history_and_export_warning(self):
        model, _, _, _, _, _ = _build_np_model()
        with tempfile.TemporaryDirectory() as tmp:
            mf_path = os.path.join(tmp, "os_limits.mf")
            model.save_to_file(mf_path)
            with open(mf_path, "r", encoding="utf-8") as f:
                raw = json.load(f)

            # os_nonlinear._plan raises ConversionError & plan_section returns None with warning
            builder = NonlinearSectionBuilder(raw, ops=None)
            with self.assertRaises(ConversionError):
                builder._plan("NP_Haunch")
            self.assertIsNone(builder.plan_section("NP_Haunch"))
            self.assertTrue(any("nonprismatic" in w.lower() for w in builder.warnings))

            # OS_OP.build_nonlinear_domain raises E209
            with self.assertRaises(Exception) as ctx_nl:
                build_nonlinear_domain(raw, "PUSH", lambda m, p: None)
            self.assertEqual(getattr(ctx_nl.exception, "error_code", None), "E209")

            # os_buckling._prepare raises E209
            with self.assertRaises(Exception) as ctx_bk:
                os_buckling_prepare(raw, "BUCK")
            self.assertEqual(getattr(ctx_bk.exception, "error_code", None), "E209")

            # os_time_history writes INVALID status with E209 message
            th_out = os.path.join(tmp, "th_out.json")
            ok_th = run_opensees_time_history(raw, th_out, "TH1")
            self.assertFalse(ok_th)
            with open(th_out, "r", encoding="utf-8") as f:
                res_th = json.load(f)
            self.assertEqual(res_th.get("status"), "INVALID")
            self.assertIn("nonprismatic", str(res_th.get("error", "")).lower())

            # python_export AST _check_unsupported_data warns when a Nonlinear Static case is exported
            out_dir = os.path.join(tmp, "bundle_nl")
            manifest = export_opensees_package(raw, out_dir, case_names=["PUSH"])
            self.assertTrue(any("nonprismatic" in w.lower() for w in manifest["warnings"]))

    def test_solid_mesher_and_hex8_mesher_blocked(self):
        model, _, _, _, _, _ = _build_np_model()
        with tempfile.TemporaryDirectory() as tmp:
            mf_path = os.path.join(tmp, "solid_np.mf")
            model.save_to_file(mf_path)
            with open(mf_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            dm_stub = SimpleNamespace(raw=raw, nodes=[], materials={})

            mesher = SolidMesher(dm_stub)
            with self.assertRaises(ValueError) as ctx_tet:
                mesher.mesh_all()
            self.assertIn("nonprismatic", str(ctx_tet.exception).lower())

            with self.assertRaises(ValueError) as ctx_hex:
                hex8_prism(dm_stub, raw["elements"][0], 0.2)
            self.assertIn("nonprismatic", str(ctx_hex.exception).lower())

    def test_s2k_export_warns_and_skips_zero_general_row(self):
        model, _, _, _, _, _ = _build_np_model()
        with tempfile.TemporaryDirectory() as tmp:
            s2k_path = os.path.join(tmp, "out.s2k")
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                export_sap2000(model, s2k_path)
            self.assertTrue(any("nonprismatic" in str(w.message).lower() for w in caught))
            with open(s2k_path, "r", encoding="utf-8") as f:
                text = f.read()
            # Must NOT emit a fake General section property row for NP_Haunch
            sec_block = text.split("FRAME SECTION PROPERTIES 01 - GENERAL")[1].split("TABLE:")[0]
            self.assertIn("B_80x90", sec_block)
            self.assertNotIn("NP_Haunch", sec_block)

    def test_legacy_frame_results_section_designer_and_adapter_blocked(self):
        model, _, _, _, np_sec, el = _build_np_model()

        with self.assertRaises(ValueError):
            LegacyMemberAnalyzer(el, model)

        with self.assertRaises(ValueError):
            SectionDesignerDialog(model, section_data=np_sec)

        families = FamilyRegistry()
        self.assertEqual(families.writable_fields("sections", np_sec), set())

        # Legacy gui_hooks.nvm_engine.compute_nvm_data blocks nonprismatic frames
        fake_mat = {
            str(el.id): {
                "k": [[0.0] * 12 for _ in range(12)],
                "t": [[1.0 if i == j else 0.0 for j in range(12)] for i in range(12)],
                "fef": [0.0] * 12,
            }
        }
        with self.assertRaises(ValueError):
            legacy_compute_nvm_data(el.id, model, {"displacements": {}}, fake_mat)


if __name__ == "__main__":
    unittest.main()
