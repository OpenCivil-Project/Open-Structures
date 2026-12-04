"""Missing ultimate strength must preserve measured yield and existing routes."""
from __future__ import annotations

import copy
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

from core.properties import NonlinearMaterialData
from core.opensees_port import os_materials as osm
from core.opensees_port.os_nonlinear import (
    ConversionError, MissingUltimateStrengthError, NonlinearSectionBuilder, rebar_params,
)
from test_opensees_python_export import cyclic_column_model
import build_peer_models_v2 as importer


class Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def record(*args):
            self.calls.append((name, args))
        return record


def material(fu=0.0, **updates):
    mat = {"name": "Measured steel", "type": "rebar", "fy": 420e6, "fu": fu, "E": 200e9}
    mat.update(updates)
    return mat


def missing_column():
    data = cyclic_column_model()
    long = data["materials"][1]
    long["fu"] = 0.0
    long["nonlinear"]["os_steel_model"] = "ReinforcingSteel"
    for case in data["load_cases"]:
        case["opensees"].update(bar_slip=False, hinge_length=0)
    return data


def synthetic_spec(shape="rectangular", fu=None):
    return {"id": 900001, "name": "Synthetic regression record", "shape": shape,
            "fc": 30e6, "long_fy": 420e6, "long_fu": fu, "tie_fy": 400e6,
            "tie_fu": None, "P": 100e3, "L_inflection": 2.0,
            "long_d": .016, "tie_d": .008, "cover": .025,
            "tie_spacing": .1, "tie_legs": 2, "tie_layout": "rect",
            "num_bars": 8, "n2": 3, "n3": 3, "b": .3, "h": .4, "d": .4,
            "raw_x": [0., 1., -1., 0.], "raw_y": [0., 2., -2., 0.],
            "source_format": {"source_file": "synthetic.txt"},
            "source_declared_count": 4, "source_row_count": 4,
            "p_delta_source": "Shear provided", "test_configuration": "Synthetic"}


class MissingFuMaterialTests(unittest.TestCase):
    def test_all_catalogs_emit_exact_plateau_without_invented_strength(self):
        for name in osm.STEEL_MODELS:
            with self.subTest(name=name):
                mat = material()
                nl = NonlinearMaterialData(os_steel_model=name)
                before = copy.deepcopy((mat, nl.to_dict()))
                ctx = rebar_params(mat, nl)
                recorder = Recorder()
                tag = osm.emit_material(recorder, "steel", name, 19, ctx)
                self.assertEqual(tag, 19)
                self.assertEqual(recorder.calls, [("uniaxialMaterial", ("ElasticPP", 19, mat["E"], mat["fy"] / mat["E"]))])
                self.assertEqual((ctx["fu"], ctx["Esh"], ctx["P"], ctx["emitted_model"]), (0., 0., None, "ElasticPP"))
                self.assertEqual((mat, nl.to_dict()), before)

    def test_actual_isolated_material_plateau_elastic_unloading_and_reversal(self):
        ctx = rebar_params(material(), NonlinearMaterialData())
        ey = ctx["fy"] / ctx["Es"]
        strains = [0., .5 * ey, 2 * ey, 2 * ey, ey, -2 * ey, -.2, .2, 0.]
        e, stress, ok = osm.run_uniaxial(
            lambda ops, tag: osm.emit_material(ops, "steel", "ReinforcingSteel", tag, ctx), strains)
        self.assertTrue(ok)
        self.assertEqual(len(e), len(strains))
        expected = [0., .5 * ctx["fy"], ctx["fy"], ctx["fy"], 0., -ctx["fy"], -ctx["fy"], ctx["fy"], -ctx["fy"]]
        for actual, wanted in zip(stress, expected):
            self.assertAlmostEqual(actual, wanted, delta=1e-5)
        self.assertGreater(abs(strains[-3]), ctx["eu"])

    def test_invalid_reported_fu_does_not_use_missing_branch(self):
        for fu in (-1., 10e6, 420e6):
            with self.subTest(fu=fu), self.assertRaises(ConversionError):
                rebar_params(material(fu), NonlinearMaterialData())
        for updates in ({"fy": 0.}, {"E": 0.}, {"E": math.nan}):
            with self.subTest(updates=updates), self.assertRaises(MissingUltimateStrengthError):
                rebar_params(material(**updates), NonlinearMaterialData())

    def test_active_options_are_unavailable_with_one_line_reason(self):
        choices = {"ReinforcingSteel": [{"buckle": "GA"}, {"fatigue": True}, {"iso": True}],
                   "Steel02": [{"b": .01}, {"a1": .1}, {"R0": 22}],
                   "Steel01": [{"b": .001}], "Steel4": [{"b": .01}],
                   "SteelMPF": [{"b": .01}], "Hardening": [{"H_iso": 1e6}, {"H_kin": 1e6}],
                   "Hysteretic": [{"pinchX": .5}, {"damage1": .1}, {"s3_ratio": .5}]}
        for name, options in choices.items():
            for user in options:
                with self.subTest(name=name, user=user), self.assertRaises(MissingUltimateStrengthError) as raised:
                    rebar_params(material(), NonlinearMaterialData(os_steel_model=name, os_params=user))
                self.assertIn("fu is missing", str(raised.exception))
                self.assertNotIn("\n", str(raised.exception))

    def test_neutral_options_and_explicit_rupture_remain_available(self):
        for name, user in (("ReinforcingSteel", {"buckle": "None", "fatigue": False, "iso": False, "lsr": 11}),
                           ("Steel02", {"b": 0., "a1": 0.}), ("Hardening", {"H_kin": 0., "H_iso": 0.})):
            ctx = rebar_params(material(), NonlinearMaterialData(os_steel_model=name, os_params=user, os_rupture=True))
            recorder = Recorder()
            osm.emit_material(recorder, "steel", name, 1, ctx, user, rupture=True, next_tag=lambda: 2)
            self.assertEqual(recorder.calls[-1], ("uniaxialMaterial", ("MinMax", 2, 1, "-min", -ctx["eu"], "-max", ctx["eu"])))

    def test_measured_hardening_formula_and_catalog_arguments_unchanged(self):
        mat = material(550e6)
        for name in osm.STEEL_MODELS:
            with self.subTest(name=name):
                ctx = rebar_params(mat, NonlinearMaterialData(os_steel_model=name))
                self.assertNotIn("fu_missing", ctx)
                recorder, direct = Recorder(), Recorder()
                osm.emit_material(recorder, "steel", name, 7, ctx)
                entry = osm.STEEL_MODELS[name]
                entry["emit"](direct, 7, ctx, osm.resolve_params(entry, ctx, None))
                self.assertEqual(recorder.calls, direct.calls)
                expected = max((mat["fu"] - mat["fy"]) / (ctx["eu"] - mat["fy"] / mat["E"]) / mat["E"], 1e-4)
                self.assertEqual(osm._b_hardening(ctx), expected)


class MissingFuBuilderTests(unittest.TestCase):
    def test_general_section_notes_and_automatic_hinge_without_slip(self):
        data = missing_column()
        before = copy.deepcopy(data)
        recorder = Recorder()
        recorder.nodeCoord = lambda tag: [0.,0.,3.*(tag-1)]
        recorder.eleResponse = lambda tag, key: ([0.,.64,1.5-.54/math.sqrt(3),1.5+.54/math.sqrt(3),2.36,3.]
                    if key=="integrationPoints" else [.24,.72,.54,.54,.72,.24])
        builder = NonlinearSectionBuilder(data, ops=recorder, fiber_size_ratio=4)
        name = data["sections"][0]["name"]
        plan = builder.plan_section(name)
        self.assertIsNone(plan.slip)
        self.assertIn("ElasticPP", builder.describe(plan))
        builder.hinge_add_sp = True
        builder.add_hinge_element(1, 1, 2, 1, name, 3.)
        self.assertEqual(builder.hinge_lengths[1], (.24, .24))
        self.assertTrue(any(args[0] == "ElasticPP" for key, args in recorder.calls if key == "uniaxialMaterial"))
        self.assertEqual(data, before)
        with self.assertRaisesRegex(MissingUltimateStrengthError, "bar slip unavailable"):
            builder.build_slip_section(name)

    def test_requested_effects_stop_preflight_before_opensees_mutation(self):
        from core.opensees_port import OS_OP
        for slip, user in ((True, {}), (False, {"fatigue": True})):
            data = missing_column()
            data["materials"][1]["nonlinear"]["os_params"] = user
            recorder = Recorder()
            options = {"1":{"ends":{"I":{"anchorage":"assumed","fc_source":"assumed","fc_adj_Pa":30e6,
                                        "source":"Synthetic assigned connection"}}}} if slip else {}
            error = OS_OP.MechanismError if slip else MissingUltimateStrengthError
            with patch.object(OS_OP, "ops", recorder), self.assertRaisesRegex(error, "fu|ultimate strength"):
                OS_OP.OpenCivilToOpenSees(data).enable_nonlinear(member_options=options)
            self.assertEqual(recorder.calls, [])

    def test_synthetic_rectangular_and_circular_importer_baseline_preflight(self):
        for shape in ("rectangular", "circular"):
            spec = synthetic_spec(shape)
            with self.subTest(shape=shape), patch.object(importer, "load_specimen", return_value=spec):
                result = importer.build_model("synthetic-only-no-source-or-save")
            self.assertEqual(result["materials"][1]["fu"], 0.)
            self.assertEqual(result["materials"][1]["nonlinear"]["os_steel_model"], "ReinforcingSteel")
            self.assertEqual(result["peer_validation"]["resolved_model_parameters"]["hinge_lengths_m"], [.16])
            emitted = result["peer_validation"]["material_emission_arguments"]["longitudinal"]
            self.assertEqual(emitted[0][0], "ElasticPP")
            self.assertIn("longitudinal fu not reported in the PEER record", result["pushover_param_sets"][0]["notes"])
            with patch.object(importer, "load_specimen", return_value=spec), self.assertRaisesRegex(importer.OpenSeesRouteLimit, "bar slip unavailable"):
                importer.build_model("synthetic-only", {"bar_slip": True})

    def test_measured_synthetic_importer_retains_original_notes_and_model_defaults(self):
        spec = synthetic_spec(fu=550e6)
        with patch.object(importer, "load_specimen", return_value=spec):
            result = importer.build_model("synthetic-only")
        self.assertEqual(result["pushover_param_sets"], [])
        self.assertFalse(any("fu not reported" in text for text in result["peer_validation"]["constitutive_assumptions"]))
        self.assertEqual(result["peer_validation"]["material_emission_arguments"]["longitudinal"][0][0], "ReinforcingSteel")

    def test_loader_equal_missing_strengths_and_invalid_reported_strengths(self):
        sections = {
            "Specimen Information": "Name: Synthetic source record\nType: Rectangular",
            "Material Properties": "Concrete Strength: 30\nTransverse Steel: Yield Stress: 400 Strength: 500\nLongitudinal Steel:\nCorner Yield Stress: 420 Strength: {corner}\nIntermediate Yield Stress: 420 Strength: {mid}",
            "Geometry": "Test Configuration: Synthetic\nL-Inflection: 2000\nL-Measured: 2000\nWidth: 300\nDepth: 400",
            "Loading": "Axial Load: 100\nP-D: Shear provided",
            "Longitudinal Reinforcement": "Number of Bars: 8\nDiameter: 16 (mm) corner | 16 (mm) intermediate\nPerpendicular to Load: Number of intermediate bars: 1 Clear cover: 25\nParallel to Load: Number of intermediate bars: 1 Clear cover: 25",
            "Transverse Reinforcement": "Type: Rectangular\nBar Diameter: 8\nHoop Spacing: 100\nNumber of Shear Legs: 2",
        }
        table = {"data": [[0., 0.], [1., 2.], [-1., -2.]], "declared_count": 3,
                 "count_mismatch": False, "header_extra_tokens": [], "source_file": "synthetic.txt"}
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            folder = parent / "synthetic"
            folder.mkdir()
            (folder / "metadata.txt").write_text("Synthetic source only", encoding="utf-8")
            for corner, mid, accepted in (("0", "0", True), ("", "", True),
                                          ("-1", "0", False), ("410", "410", False),
                                          ("550", "0", False), ("0", "550", False)):
                parts = dict(sections)
                parts["Material Properties"] = sections["Material Properties"].format(corner=corner, mid=mid)
                with self.subTest(corner=corner, mid=mid), patch.object(importer, "PEER_ROOT", parent), \
                        patch.object(importer, "specimen_id", return_value=900001), \
                        patch.object(importer, "source_gate", return_value=table), \
                        patch.object(importer, "metadata_sections", return_value=parts):
                    if accepted:
                        spec = importer.load_specimen(folder)
                        self.assertIsNone(spec["long_fu"])
                        self.assertIsNone(spec["intermediate_fu"])
                    else:
                        with self.assertRaises(importer.SpecimenBuildError):
                            importer.load_specimen(folder)

    def test_help_is_reachable_beside_catalog_and_preview(self):
        from PyQt6.QtWidgets import QApplication
        from app.dialogs.os_model_panel import OsModelPanel
        app = QApplication.instance() or QApplication([])
        panel = OsModelPanel("steel")
        self.assertIn("ElasticPP", panel.lbl_missing_fu.text())
        self.assertIn("Esh=0, b=0", panel.lbl_missing_fu.toolTip())
        self.assertIn("0.08L", panel.lbl_missing_fu.toolTip())
        help_text = (ROOT / "docs/LONGITUDINAL_STEEL_MISSING_FU.md").read_text(encoding="utf-8")
        self.assertIn("longitudinal fu not reported in the PEER record", help_text)
        panel.close()

    def test_dialog_preview_uses_plateau_and_selected_stress_units(self):
        from PyQt6.QtWidgets import QApplication, QMessageBox
        from app.dialogs import material_dialog as ui
        app = QApplication.instance() or QApplication([])
        model = SimpleNamespace(analysis_engine="opensees", materials={}, sections={}, rebar_sizes=[])
        dialog = ui.NonlinearMaterialDialog(
            model, "Synthetic measured steel", "Rebar", 420e6, 200e9, 0.,
            NonlinearMaterialData(hysteresis_type="Kinematic"), "MPa", 1e-6, "mm", 1000.)
        captured = []
        def preview(kind, name, ctx, user, histories, rupture=False, parent=None):
            recorder = Recorder()
            osm.emit_material(recorder, kind, name, 1, ctx, user, rupture)
            captured.extend(recorder.calls)
            return [([0., .01], [0., 420e6], True)]
        with patch.object(ui, "run_material_preview", side_effect=preview), \
                patch.object(ui, "StressStrainPlotDialog") as plot, \
                patch.object(QMessageBox, "warning") as warning:
            dialog._preview_opensees()
            warning.assert_not_called()
            self.assertEqual(captured[0], ("uniaxialMaterial", ("ElasticPP", 1, 200e9, .0021)))
            args = plot.call_args.args
            self.assertIn("ReinforcingSteel -> ElasticPP (fu unreported)", args[0])
            self.assertEqual(args[2]()[0], [(0., 0.), (.01, 420.)])
            self.assertEqual(plot.call_args.kwargs["stress_unit"], "MPa")
            plot.return_value.exec.assert_called_once()
        dialog.close()
        dialog.deleteLater()


if __name__ == "__main__":
    unittest.main()
