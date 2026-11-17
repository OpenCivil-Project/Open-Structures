"""Effective transverse-steel quantities must not move physical supports."""
from __future__ import annotations

import copy
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT / "tests", ROOT / "validation/peer"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from PyQt6.QtWidgets import QApplication, QMessageBox
from app.dialogs.material_dialog import ManderDataDialog, NonlinearMaterialDialog
from app.dialogs.reinforcement_dialog import ReinforcementDialog
from core import mander_model as mm
from core.model import StructuralModel
from core.opensees_port import os_confinement as osc
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder, build_mander_for_section
from core.properties import ManderConfinementData, NonlinearMaterialData, ReinforcementData
from core.reinforcement_geometry import section_tie_geometry
from test_opensees_confinement_integration import column_data, dispatch, manual_geometry
import build_peer_models_v2 as importer


AREAS = {"L": .0003, "T": .0001}
DIAMETERS = {"L": .02, "T": .01}


def geometry(**updates):
    data = ManderConfinementData(
        mander_type="Confined_Rect", x_leg_spacing=.4, y_leg_spacing=.6,
        num_x_legs=3, num_y_legs=4, num_long_x=4, num_long_y=5,
        bar_size="T", long_bar_size_rect="L", tie_spacing=.1,
        confinement_fyh=400e6,
    )
    for name, value in updates.items():
        setattr(data, name, value)
    return data


class EffectiveSteelQuantityTests(unittest.TestCase):
    def test_integer_mander_matches_frozen_existing_oracle_and_native(self):
        geo = geometry()
        expected = {
            "fcc_ratio": 1.3359041622918248, "fl": 1775935.5094822017,
            "fl_x": 1183957.0063214682, "fl_y": 2367914.0126429354,
            "ke": .591978503160734, "rho_s": .015,
        }
        self.assertEqual(mm.solve_confinement(geo, 30e6, AREAS), expected)
        self.assertEqual(mm.solve_confinement(geo, 30e6, AREAS, effective_legs=True), expected)
        curve, result = mm.generate_mander_curve(
            30e6, .002, .005, -.1, 30e9, geo, n=24, area_lookup=AREAS,
            effective_legs=True)
        self.assertEqual(result, expected)
        self.assertEqual(hashlib.sha256(json.dumps(curve, separators=(",", ":")).encode()).hexdigest(),
                         "0f9fe6e3112beac02c3e623adcb19d91a2a125e0ee58b2d8c8674ccde4c467f6")
        for nx, ny in ((0, 0), (1, 2), (2, 2), (3, 5), (6, 4)):
            with self.subTest(counts=(nx, ny)):
                geo.num_x_legs, geo.num_y_legs = nx, ny
                self.assertEqual(mm.get_control_points(30e6, .002, .005, -.1, 30e9, geo, AREAS),
                                 mm.get_control_points(30e6, .002, .005, -.1, 30e9, geo, AREAS,
                                                       effective_legs=True))

    def test_fractional_mander_steel_changes_pressure_but_not_support_gaps(self):
        geo = geometry(num_x_legs=3, num_y_legs=3)
        baseline = mm.solve_confinement(geo, 30e6, AREAS)
        geo.num_x_legs, geo.num_y_legs = 3.4, 2.7
        result = mm.solve_confinement(geo, 30e6, AREAS, effective_legs=True)
        self.assertEqual(result["ke"], baseline["ke"])
        self.assertAlmostEqual(result["fl_x"], baseline["fl_x"] * 3.4 / 3)
        self.assertAlmostEqual(result["fl_y"], baseline["fl_y"] * 2.7 / 3)
        native_truncated = copy.deepcopy(geo)
        native_truncated.num_x_legs, native_truncated.num_y_legs = 3, 2
        self.assertEqual(mm.solve_confinement(geo, 30e6, AREAS),
                         mm.solve_confinement(native_truncated, 30e6, AREAS))
        rounded = copy.deepcopy(geo)
        rounded.num_x_legs, rounded.num_y_legs = 4, 3
        geo.num_x_legs, geo.num_y_legs = 3.6, 2.7
        self.assertEqual(mm.solve_confinement(geo, 30e6, AREAS, effective_legs=True)["ke"],
                         mm.solve_confinement(rounded, 30e6, AREAS)["ke"])

    def test_real_counts_reach_independent_steel_ratios_and_integer_sr_supports(self):
        geo = geometry(num_x_legs=3, num_y_legs=3, num_long_x=5, num_long_y=5)
        mk = osc.calculate_confinement("ModifiedKentPark", 30e6, geo, AREAS, DIAMETERS)
        sr = osc.calculate_confinement("SaatciogluRazvi", 30e6, geo, AREAS, DIAMETERS)
        self.assertEqual(mk["fcc"], 35000000.0)
        self.assertEqual(sr["fcc"], 38422220.76070988)
        geo.num_x_legs, geo.num_y_legs = 3.4, 2.7
        for calculator in ("ModifiedKentPark", "SaatciogluRazvi"):
            with self.subTest(calculator=calculator):
                result = osc.calculate_confinement(calculator, 30e6, geo, AREAS, DIAMETERS)
                self.assertEqual(result["rho_x"], 3.4 * AREAS["T"] / (.1 * .6))
                self.assertEqual(result["rho_y"], 2.7 * AREAS["T"] / (.1 * .4))
                if calculator == "SaatciogluRazvi":
                    self.assertEqual(result["sl_x"], sr["sl_x"])
                    self.assertEqual(result["sl_y"], sr["sl_y"])
                    self.assertEqual(result["supported_x"], [0, 2, 4])
                    self.assertEqual(result["supported_y"], [0, 2, 4])

    def test_explicit_and_ro_steel_volume_stay_authoritative(self):
        for layout in ("rect_octagonal", "rect_interlocking"):
            geo = geometry(tie_layout=layout, num_long_x=5, num_long_y=5,
                           num_x_legs=3, num_y_legs=3)
            if layout == "rect_interlocking":
                geo.tie_paths = [[[0, 0], [.4, 0], [.4, .6], [0, .6]]]
                geo.tie_supported_x = geo.tie_supported_y = [0, 2, 4]
            for calculator in ("ModifiedKentPark", "SaatciogluRazvi"):
                baseline = osc.calculate_confinement(calculator, 30e6, geo, AREAS, DIAMETERS)
                geo.num_x_legs, geo.num_y_legs = 3.4, 2.7
                self.assertEqual(osc.calculate_confinement(calculator, 30e6, geo, AREAS, DIAMETERS),
                                 baseline)
                geo.num_x_legs, geo.num_y_legs = 3, 3

    def test_invalid_fractional_inputs_fail_without_default_substitution(self):
        for value in ("", "invalid", True, math.nan, math.inf, 1.9, -2.1):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "finite.*>= 2"):
                mm.effective_leg_count(value)
        geo = geometry(num_x_legs=1.9)
        with self.assertRaises(ValueError):
            mm.solve_confinement(geo, 30e6, AREAS, effective_legs=True)

    def test_section_manual_context_and_reference_envelope_use_same_real_quantity(self):
        for law in ("Concrete04", "ConfinementEnvelope"):
            data = column_data("Mander", law)
            data["sections"][0]["reinforcement"].update(num_ties_3dir=3.4, num_ties_2dir=3.4)
            before = copy.deepcopy(data)
            plan = NonlinearSectionBuilder(data).plan_section(data["sections"][0]["name"])
            ctx = plan.concrete["core"]["params"]
            section = data["sections"][0]
            steel = next(mat for mat in data["materials"] if mat["name"] == section["reinforcement"]["tie_bar_material"])
            geo = build_mander_for_section(section, ReinforcementData.from_dict(section["reinforcement"]),
                                           {bar["id"]: bar["diameter"] for bar in data["rebar_sizes"]},
                                           steel, NonlinearMaterialData.from_dict(steel["nonlinear"]), [])
            self.assertEqual(ctx, dispatch(data, geo))
            area = {bar["id"]: bar["area"] for bar in data["rebar_sizes"]}
            _, expected = mm.get_control_points(30e6, .002, .005, -.1, 30e9, geo, area,
                                                effective_legs=True)
            self.assertEqual(ctx["confinement"], expected)
            if law == "ConfinementEnvelope":
                self.assertAlmostEqual(min(stress for _, stress in ctx["envelope_points"]), ctx["fpc"],
                                       delta=.001 * abs(ctx["fpc"]))
            self.assertEqual(data, before)

    def test_shear_and_integer_tie_drawing_keep_physical_convention(self):
        data = column_data("Mander")
        reinf = data["sections"][0]["reinforcement"]
        reinf.update(num_ties_3dir=3.4, num_ties_2dir=3.4)
        fractional = NonlinearSectionBuilder(data).derive_shear_spring(data["sections"][0]["name"], 3.)
        reinf.update(num_ties_3dir=3, num_ties_2dir=3)
        integer = NonlinearSectionBuilder(data).derive_shear_spring(data["sections"][0]["name"], 3.)
        self.assertEqual(fractional, integer)
        shape = {"type": "rectangular", "b": .4, "h": .6}
        r = ReinforcementData(clear_cover=.03, tie_bar_size="T", long_bar_size="L",
                              num_bars_3dir=5, num_bars_2dir=5,
                              num_ties_3dir=3, num_ties_2dir=3)
        integer_drawing = section_tie_geometry(shape, r, DIAMETERS)
        r.num_ties_3dir, r.num_ties_2dir = 3.4, 2.7
        real_drawing = section_tie_geometry(shape, r, DIAMETERS)
        self.assertEqual(real_drawing["paths"], integer_drawing["paths"])
        self.assertEqual(real_drawing["segments"], integer_drawing["segments"])
        self.assertIn("nearest-integer", real_drawing["note"])

    def test_diagonal_specimen_reported_3p4_changes_fcc_with_identical_ke(self):
        folder = ROOT / "validation/peer/Zhou et al. 1987, No. 124-08 (Rectangular)"
        spec = importer.load_specimen(folder)
        self.assertEqual(spec["tie_legs"], 3.4)
        area = {"T": math.pi * spec["tie_d"]**2 / 4,
                "L": math.pi * spec["long_d"]**2 / 4}
        geo = geometry(x_leg_spacing=spec["b"] - 2 * spec["cover"] - spec["tie_d"],
                       y_leg_spacing=spec["h"] - 2 * spec["cover"] - spec["tie_d"],
                       tie_spacing=spec["tie_spacing"], confinement_fyh=spec["tie_fy"],
                       num_long_x=spec["n3"], num_long_y=spec["n2"],
                       num_x_legs=3, num_y_legs=3)
        before = mm.solve_confinement(geo, spec["fc"], area, effective_legs=True)
        geo.num_x_legs = geo.num_y_legs = spec["tie_legs"]
        after = mm.solve_confinement(geo, spec["fc"], area, effective_legs=True)
        self.assertEqual(before["ke"], .5548036080667696)
        self.assertEqual(after["ke"], before["ke"])
        self.assertEqual(spec["fc"] * before["fcc_ratio"], 37410589.63160851)
        self.assertAlmostEqual(spec["fc"] * after["fcc_ratio"], 39123775.8373635, places=7)

    def test_37_reported_records_parse_without_rewriting_or_building_batches(self):
        audit = ROOT / "docs/PEER_I04_FRACTIONAL_LEGS.csv"
        with audit.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 37)
        for row in rows:
            with self.subTest(id=row["specimen_id"]):
                path = ROOT / row["metadata_path"]
                raw = path.read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), row["metadata_sha256"])
                ties = importer.metadata_sections(raw.decode("utf-8-sig"))["Transverse Reinforcement"]
                self.assertEqual(importer.reported_effective_legs(ties), 3.4)
                self.assertEqual(path.read_bytes(), raw)

    def test_project_save_load_preserves_real_section_and_material_quantities(self):
        data = column_data("Mander")
        data["grid"] = {"x": [0.], "y": [0.], "z": [0., 3.]}
        for load in data["loads"]:
            for key in ("fx", "fy", "fz", "mx", "my", "mz"):
                load.setdefault(key, 0.)
        data["sections"][0]["reinforcement"].update(num_ties_3dir=3.4, num_ties_2dir=2.7)
        data["materials"][0]["nonlinear"]["mander"] = manual_geometry(data).to_dict()
        with tempfile.TemporaryDirectory() as folder:
            original = Path(folder) / "source.mf"
            saved = Path(folder) / "saved.mf"
            original.write_text(json.dumps(data))
            model = StructuralModel()
            model.load_from_file(str(original))
            model.save_to_file(str(saved))
            restored = StructuralModel()
            restored.load_from_file(str(saved))
        section = restored.sections[data["sections"][0]["name"]]
        self.assertEqual(section.reinforcement.num_ties_3dir, 3.4)
        self.assertEqual(section.reinforcement.num_ties_2dir, 2.7)
        material = restored.materials["Concrete"]
        self.assertEqual(material.nonlinear.mander.num_x_legs, 3.4)
        self.assertEqual(material.nonlinear.mander.num_y_legs, 2.7)


class EffectiveLegDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def model(self, engine="opensees"):
        return SimpleNamespace(analysis_engine=engine, sections={},
                               materials={"Rebar": SimpleNamespace(mat_type="rebar")},
                               rebar_sizes=[{"id": "T", "area": AREAS["T"], "diameter": DIAMETERS["T"]},
                                            {"id": "L", "area": AREAS["L"], "diameter": DIAMETERS["L"]}])

    def owned(self, dialog):
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        return dialog

    def test_general_reinforcement_accepts_reals_and_retains_integer_native(self):
        reinf = ReinforcementData(long_bar_material="Rebar", tie_bar_material="Rebar",
                                  long_bar_size="L", tie_bar_size="T", num_bars_3dir=3,
                                  num_bars_2dir=3, num_ties_3dir=3, num_ties_2dir=3)
        editor = self.owned(ReinforcementDialog(self.model(), "rectangular", reinf))
        editor.col_ties3.setText("3.4")
        editor.col_ties2.setText("2.7")
        editor._save()
        self.assertEqual(editor.result_data.num_ties_3dir, 3.4)
        self.assertEqual(editor.result_data.num_ties_2dir, 2.7)
        self.assertEqual(reinf.num_ties_3dir, 3)
        reopened = self.owned(ReinforcementDialog(self.model(), "rectangular", editor.result_data))
        self.assertEqual(reopened.col_ties3.text(), "3.4")
        self.assertIn("Fractional", reopened.col_geometry_note.text())
        self.assertIn("2 + sqrt(2)", reopened.col_geometry_details.text())
        self.assertIn("nearest integer", reopened.col_ties3.toolTip())
        native = self.owned(ReinforcementDialog(self.model("native"), "rectangular", reinf))
        native.col_ties3.setText("3")
        native.col_ties2.setText("4")
        native._save()
        self.assertIs(type(native.result_data.num_ties_3dir), int)

    def test_material_geometry_reals_apply_reopen_and_cancel_transactionally(self):
        geo = geometry()
        before = geo.to_dict()
        editor = self.owned(ManderDataDialog(self.model(), geo, 30e6, "MPa", 1e-6,
                                            "mm", 1000., confinement_model="Mander"))
        editor.edit_num_x_legs.setText("3.4")
        editor.edit_num_y_legs.setText("2.7")
        editor._pull_into_data()
        self.assertEqual((geo.num_x_legs, geo.num_y_legs), (3.4, 2.7))
        reopened = self.owned(ManderDataDialog(self.model(), copy.deepcopy(geo), 30e6,
                                              "MPa", 1e-6, "mm", 1000.))
        self.assertEqual(reopened.edit_num_x_legs.text(), "3.4")
        editor._on_cancel()
        self.assertEqual(geo.to_dict(), before)
        native = self.owned(ManderDataDialog(self.model("native"), geometry(), 30e6,
                                            "MPa", 1e-6, "mm", 1000.))
        native.edit_num_x_legs.setText("3.4")
        native._pull_into_data()
        self.assertEqual(native.data.num_x_legs, 3)

    def test_invalid_real_text_does_not_replace_material_geometry(self):
        for text in ("invalid", "NaN", "inf", "1.9", ""):
            with self.subTest(text=text):
                geo = geometry()
                editor = self.owned(ManderDataDialog(self.model(), geo, 30e6,
                                                    "MPa", 1e-6, "mm", 1000.))
                before = geo.to_dict()
                editor.edit_num_x_legs.setText(text)
                with self.assertRaises(ValueError):
                    editor._pull_into_data()
                self.assertEqual(geo.to_dict(), before)
                reinf = self.owned(ReinforcementDialog(self.model(), "rectangular"))
                reinf.col_ties3.setText(text)
                with patch.object(QMessageBox, "critical") as warning:
                    reinf._save()
                warning.assert_called_once()
                self.assertIsNone(reinf.result_data)

    def test_opensees_material_table_uses_real_count_context(self):
        geo = geometry(num_x_legs=3.4, num_y_legs=2.7)
        data = NonlinearMaterialData(mander=geo)
        editor = self.owned(NonlinearMaterialDialog(self.model(), "Concrete", "Concrete",
                                                    30e6, 30e9, 0., data, "MPa", 1e-6,
                                                    "mm", 1000.))
        editor._repopulate_user_defined(40)
        peak = next(stress for _, stress, label in editor._pull_table_points_display() if label == "-C")
        _, result = mm.get_control_points(30e6, .002, .005, -.1, 30e9, geo, AREAS,
                                          effective_legs=True)
        self.assertAlmostEqual(peak, -30 * result["fcc_ratio"], delta=.005)

    def test_unchanged_legacy_incomplete_integer_inputs_roundtrip(self):
        for value in (0, 1):
            with self.subTest(value=value):
                reinf = ReinforcementData(long_bar_material="Rebar", tie_bar_material="Rebar",
                                          num_ties_3dir=value, num_ties_2dir=value)
                editor = self.owned(ReinforcementDialog(self.model(), "rectangular", reinf))
                editor._save()
                self.assertEqual(editor.result_data.num_ties_3dir, value)
                self.assertEqual(editor.result_data.num_ties_2dir, value)
                geo = geometry(num_x_legs=value, num_y_legs=value)
                material = self.owned(ManderDataDialog(self.model(), geo, 30e6,
                                                      "MPa", 1e-6, "mm", 1000.))
                material._pull_into_data()
                self.assertEqual(geo.num_x_legs, value)
                self.assertEqual(geo.num_y_legs, value)


if __name__ == "__main__":
    unittest.main()
