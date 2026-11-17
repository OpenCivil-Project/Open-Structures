"""Actual tie volume, support stations and solver routing for RO/RI sections."""
from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT, ROOT / "tests", ROOT / "core/solver/linear_static"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from core.opensees_port import os_confinement as confinement
from core.opensees_port.os_nonlinear import ConversionError, NonlinearSectionBuilder
from core.properties import ManderConfinementData, NonlinearMaterialData, ReinforcementData
from test_opensees_confinement_integration import (
    assert_results_close, column_data, dispatch, manual_geometry,
)

CHOICES = ("ModifiedKentPark", "SaatciogluRazvi")
AREAS = {"T": .0001, "L": .0003}
DIAMETERS = {"T": .01, "L": .02}


def geometry(layout="rect_octagonal"):
    return ManderConfinementData(
        mander_type="Confined_Rect", tie_layout=layout,
        x_leg_spacing=.4, y_leg_spacing=.6,
        bar_size="T", long_bar_size_rect="L", tie_spacing=.1,
        confinement_fyh=400e6, num_long_x=4, num_long_y=5,
        num_x_legs=4, num_y_legs=4,
    )


def rectangle(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def solve(choice, geo):
    return confinement.calculate_confinement(choice, 30e6, geo, AREAS, DIAMETERS)


def model_with_ties(choice, layout):
    data = column_data(choice)
    r = data["sections"][0]["reinforcement"]
    r.update(tie_layout=layout, num_bars_3dir=4, num_bars_2dir=5,
             num_ties_3dir=4, num_ties_2dir=4)
    if layout == "rect_interlocking":
        geo = manual_geometry(data)
        b, h = geo.x_leg_spacing, geo.y_leg_spacing
        r["tie_paths"] = [rectangle(0, 0, b * .75, h),
                          rectangle(b * .25, 0, b, h)]
        r["tie_supported_x"], r["tie_supported_y"] = [0, 1, 3], [0, 2, 4]
    return data


def manual_with_ties(data):
    geo = manual_geometry(data)
    r = ReinforcementData.from_dict(data["sections"][0]["reinforcement"])
    geo.tie_paths = copy.deepcopy(r.tie_paths)
    geo.tie_supported_x = list(r.tie_supported_x)
    geo.tie_supported_y = list(r.tie_supported_y)
    return geo


class OctagonalGeometryTests(unittest.TestCase):
    def test_unequal_face_counts_use_actual_octagon_volume_and_pressure_projection(self):
        # 0.4 x 0.6 core: five horizontal bars give dx=.1, four vertical
        # bars give dy=.2. Four diagonals have length sqrt(.1^2+.2^2).
        diagonal = math.sqrt(.05)
        perimeter = 2.0 + .4 + .4 + 4 * diagonal
        directional_x = .8 + .4 + 4 * .1**2 / diagonal
        directional_y = 1.2 + .4 + 4 * .2**2 / diagonal
        factor = .0001 / (.4 * .6 * .1)
        for choice in CHOICES:
            with self.subTest(choice=choice):
                result = solve(choice, geometry())
                self.assertAlmostEqual(result["rho_s"], perimeter * factor, places=14)
                self.assertAlmostEqual(result["rho_x"], directional_x * factor, places=14)
                self.assertAlmostEqual(result["rho_y"], directional_y * factor, places=14)
                self.assertAlmostEqual(result["rho_x"] + result["rho_y"], result["rho_s"], places=14)
                self.assertEqual(result["tie_paths"][1][0], [.1, 0.0])
                self.assertAlmostEqual(result["tie_paths"][1][2][0], .4)
                self.assertAlmostEqual(result["tie_paths"][1][2][1], .2)
                if choice == "SaatciogluRazvi":
                    self.assertAlmostEqual(result["fl_x"], directional_x * factor * 400e6, places=7)
                    self.assertAlmostEqual(result["fl_y"], directional_y * factor * 400e6, places=7)
                    self.assertEqual(result["supported_x"], [0, 1, 2, 3])
                    self.assertEqual(result["supported_y"], [0, 1, 3, 4])
                    self.assertAlmostEqual(result["sl_x"], (.6 - .01 - .02) / 3)
                    self.assertAlmostEqual(result["sl_y"], (.4 - .01 - .02) / 2)

    def test_ro_support_count_fields_do_not_become_straight_steel_legs(self):
        for choice in CHOICES:
            with self.subTest(choice=choice):
                geo = geometry()
                expected = solve(choice, geo)
                geo.num_x_legs, geo.num_y_legs = 3, 2
                actual = solve(choice, geo)
                self.assertEqual(actual, expected)

    def test_three_bar_square_collapses_octagon_to_valid_diamond(self):
        geo = geometry()
        geo.x_leg_spacing = geo.y_leg_spacing = .4
        geo.num_long_x = geo.num_long_y = 3
        result = solve("SaatciogluRazvi", geo)
        perimeter = 1.6 + 4 * math.sqrt(.08)
        self.assertEqual(len(result["tie_paths"][1]), 4)
        self.assertAlmostEqual(result["rho_s"], .0001 * perimeter / (.4 * .4 * .1))
        self.assertAlmostEqual(result["rho_x"], result["rho_y"])
        self.assertEqual(result["supported_x"], [0, 1, 2])
        self.assertAlmostEqual(result["sl_x"], (.4 - .01 - .02) / 2)

    def test_transposed_geometry_transposes_directional_ratios(self):
        original = geometry()
        transposed = copy.deepcopy(original)
        transposed.x_leg_spacing, transposed.y_leg_spacing = .6, .4
        transposed.num_long_x, transposed.num_long_y = 5, 4
        left, right = solve("SaatciogluRazvi", original), solve("SaatciogluRazvi", transposed)
        self.assertAlmostEqual(left["rho_x"], right["rho_y"], places=14)
        self.assertAlmostEqual(left["rho_y"], right["rho_x"], places=14)
        self.assertAlmostEqual(left["fle"], right["fle"], places=7)
        self.assertAlmostEqual(left["fcc"], right["fcc"], places=7)

    def test_octagon_missing_longitudinal_geometry_is_reported(self):
        geo = geometry()
        geo.num_long_x = 2
        for choice in CHOICES:
            with self.subTest(choice=choice), self.assertRaisesRegex(ValueError, "at least 3"):
                solve(choice, geo)


class InterlockingGeometryTests(unittest.TestCase):
    def full_geometry(self):
        geo = geometry("rect_interlocking")
        geo.tie_paths = [rectangle(0, 0, .4, .6), rectangle(.1, 0, .3, .6)]
        geo.tie_supported_x, geo.tie_supported_y = [0, 1, 3], [0, 2, 4]
        return geo

    def test_actual_overlapping_hoop_lengths_replace_cut_count_guess(self):
        # One full 0.4x0.6 hoop plus one 0.2x0.6 hoop: length 3.6m,
        # x-oriented length1.2m, y-oriented length2.4m per pitch.
        factor = .0001 / (.4 * .6 * .1)
        for choice in CHOICES:
            with self.subTest(choice=choice):
                geo = self.full_geometry()
                result = solve(choice, geo)
                self.assertAlmostEqual(result["rho_s"], 3.6 * factor, places=14)
                self.assertAlmostEqual(result["rho_x"], 1.2 * factor, places=14)
                self.assertAlmostEqual(result["rho_y"], 2.4 * factor, places=14)
                geo.num_x_legs, geo.num_y_legs = 2, 10
                self.assertEqual(result, solve(choice, geo))

    def test_irregular_support_spacing_uses_largest_actual_centroid_gap(self):
        result = solve("SaatciogluRazvi", self.full_geometry())
        self.assertAlmostEqual(result["sl_x"], 2 * (.6 - .01 - .02) / 3)
        self.assertAlmostEqual(result["sl_y"], (.4 - .01 - .02) / 2)
        self.assertEqual(result["supported_x"], [0, 1, 3])

    def test_missing_hoop_paths_are_actionable_and_not_silently_rectangular(self):
        geo = geometry("rect_interlocking")
        for choice in CHOICES:
            with self.subTest(choice=choice), self.assertRaisesRegex(ValueError, "actual hoop centerline paths"):
                solve(choice, geo)

    def test_sr_requires_actual_support_indices_but_mkp_uses_volume(self):
        geo = self.full_geometry()
        geo.tie_supported_y = []
        self.assertGreater(solve("ModifiedKentPark", geo)["fcc"], 30e6)
        with self.assertRaisesRegex(ValueError, "supported longitudinal bar indices"):
            solve("SaatciogluRazvi", geo)

    def test_support_index_validation_does_not_coerce_invalid_stations(self):
        for indices in ([0, 1, 1, 3], [1, 3], [0, 1, 4], [0, 1.5, 3], [0, math.nan, 3]):
            with self.subTest(indices=indices):
                geo = self.full_geometry()
                geo.tie_supported_x = indices
                with self.assertRaises(ValueError):
                    solve("SaatciogluRazvi", geo)

    def test_closed_duplicate_endpoint_does_not_double_count_steel(self):
        geo = self.full_geometry()
        expected = solve("SaatciogluRazvi", geo)
        geo.tie_paths = [path + [path[0]] for path in geo.tie_paths]
        self.assertEqual(expected, solve("SaatciogluRazvi", geo))

    def test_invalid_polygon_paths_fail_before_material_calculation(self):
        invalid = (
            [[0, 0], [.2, 0]],
            [[0, 0], [.2, 0], [.4, 0]],
            [[0, 0], [.5, 0], [.5, .6], [0, .6]],
            [[0, 0], [.4, 0], [.4, .6], [.4, 0], [0, .6]],
            [[0, 0], [.4, .6], [0, .6], [.4, 0]],
            [[0, 0], [.4, 0], [.4, math.inf]],
        )
        for path in invalid:
            with self.subTest(path=path):
                geo = self.full_geometry()
                geo.tie_paths = [path]
                with self.assertRaises(ValueError):
                    solve("ModifiedKentPark", geo)

    def test_unbalanced_diagonal_stress_is_not_accepted_as_biaxial_confinement(self):
        geo = self.full_geometry()
        geo.tie_paths = [[[0, 0], [.4, 0], [.2, .6]]]
        # This is symmetric about x=.2 and is balanced; a skew triangle is not.
        self.assertGreater(solve("ModifiedKentPark", geo)["rho_s"], 0)
        geo.tie_paths = [[[0, 0], [.4, 0], [.1, .6]]]
        with self.assertRaisesRegex(ValueError, "balanced diagonal"):
            solve("ModifiedKentPark", geo)


class TieSectionRoutingTests(unittest.TestCase):
    def test_saved_geometry_roundtrips_and_manual_section_contexts_match(self):
        for choice in CHOICES:
            for layout in ("rect_octagonal", "rect_interlocking"):
                with self.subTest(choice=choice, layout=layout):
                    data = model_with_ties(choice, layout)
                    before = copy.deepcopy(data)
                    r = ReinforcementData.from_dict(data["sections"][0]["reinforcement"])
                    self.assertEqual(ReinforcementData.from_dict(json.loads(json.dumps(r.to_dict()))).to_dict(),
                                     r.to_dict())
                    geo = manual_with_ties(data)
                    self.assertEqual(ManderConfinementData.from_dict(json.loads(json.dumps(geo.to_dict()))).to_dict(),
                                     geo.to_dict())
                    expected = dispatch(data, geo)
                    builder = NonlinearSectionBuilder(data)
                    plan = builder.plan_section(data["sections"][0]["name"])
                    self.assertIsNotNone(plan, builder.warnings)
                    self.assertEqual(plan.concrete["core"]["params"], expected)
                    self.assertEqual(data, before)

    def test_missing_ri_geometry_stops_conversion(self):
        data = model_with_ties("SaatciogluRazvi", "rect_interlocking")
        data["sections"][0]["reinforcement"]["tie_paths"] = []
        builder = NonlinearSectionBuilder(data)
        from core.opensees_port.os_nonlinear import ConfinementError
        with self.assertRaisesRegex(ConfinementError, "actual hoop centerline paths"):
            builder.plan_section(data["sections"][0]["name"])

    def test_plain_mander_selection_remains_equal_with_new_fields_empty(self):
        data = column_data("Mander")
        expected = dispatch(data, manual_geometry(data))
        geo = manual_with_ties(data)
        self.assertEqual(geo.tie_paths, [])
        self.assertEqual(expected, dispatch(data, geo))


class NativeTieSectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import openseespy.opensees as ops
        cls.ops = ops

    def tearDown(self):
        self.ops.wipe()

    def test_all_three_confinement_calculators_can_emit_concrete01(self):
        for choice in ("Mander",) + CHOICES:
            with self.subTest(choice=choice):
                self.ops.wipe()
                self.ops.model("basic", "-ndm", 3, "-ndf", 6)
                data = column_data(choice)
                builder = NonlinearSectionBuilder(data, self.ops, fiber_size_ratio=4)
                built = builder.build_section(data["sections"][0]["name"])
                self.assertIsNotNone(built, builder.warnings)
                core = built["plan"].concrete["core"]
                self.ops.testUniaxialMaterial(builder._mat_cache[core["key"]])
                self.ops.setStrain(core["params"]["epsc0"])
                self.assertAlmostEqual(self.ops.getStress(), core["params"]["fpc"],
                                       delta=abs(core["params"]["fpc"]) * 1e-11)

    def test_ro_and_ri_peak_and_residual_reach_actual_materials(self):
        for choice in CHOICES:
            for layout in ("rect_octagonal", "rect_interlocking"):
                with self.subTest(choice=choice, layout=layout):
                    self.ops.wipe()
                    self.ops.model("basic", "-ndm", 3, "-ndf", 6)
                    data = model_with_ties(choice, layout)
                    builder = NonlinearSectionBuilder(data, self.ops, fiber_size_ratio=4)
                    built = builder.build_section(data["sections"][0]["name"])
                    self.assertIsNotNone(built, builder.warnings)
                    core = built["plan"].concrete["core"]
                    params = core["params"]
                    self.ops.testUniaxialMaterial(builder._mat_cache[core["key"]])
                    self.ops.setStrain(params["epsc0"])
                    self.assertAlmostEqual(self.ops.getStress(), params["fpc"], delta=abs(params["fpc"]) * 1e-11)
                    self.ops.setStrain(params["eps20"])
                    self.assertAlmostEqual(self.ops.getStress(), .2 * params["fpc"], delta=abs(params["fpc"]) * 1e-11)


class PortableTieGeometryTests(unittest.TestCase):
    def test_actual_interlocking_geometry_survives_portable_nonlinear_execution(self):
        from core.opensees_port.OS_OP import run_opensees_nonlinear_static
        from core.opensees_port.python_export import export_opensees_package
        from core.units import unit_registry
        for choice in CHOICES:
            with self.subTest(choice=choice), tempfile.TemporaryDirectory(prefix="tie-export-") as folder:
                temporary = Path(folder)
                data = model_with_ties(choice, "rect_interlocking")
                data["load_cases"] = data["load_cases"][:1]
                data["load_cases"][0]["opensees"].update(fiber_size_ratio=4, n_int_pts=3)
                before = copy.deepcopy(data)
                unit_registry.set_unit_system(data["info"]["units"])
                source_output = temporary / "source.json"
                run_opensees_nonlinear_static(copy.deepcopy(data), str(source_output), "Axial")
                expected = json.loads(source_output.read_text(encoding="utf-8"))
                self.assertEqual(expected["info"]["failed_steps"], [])
                self.assertGreater(expected["info"]["fiber_elements"], 0)
                package = temporary / "package"
                manifest = export_opensees_package(data, package, ["Axial"])
                outside = temporary / "outside"
                outside.mkdir()
                environment = os.environ.copy()
                environment.pop("PYTHONPATH", None)
                environment.pop("PYTHONHOME", None)
                output = outside / "results"
                completed = subprocess.run(
                    [sys.executable, "-I", "-B", str(package / "run_opensees.py"),
                     "--case", "Axial", "--output-dir", str(output)],
                    cwd=outside, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace", timeout=60,
                )
                self.assertEqual(completed.returncode, 0, completed.stdout[-7000:])
                actual = json.loads((output / manifest["cases"][0]["result_file"]).read_text(encoding="utf-8"))
                assert_results_close(self, expected, actual)
                self.assertEqual(data, before)


if __name__ == "__main__":
    unittest.main()
