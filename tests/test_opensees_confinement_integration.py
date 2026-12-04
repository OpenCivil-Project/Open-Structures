"""Confinement choices must reach section materials and portable OpenSees runs."""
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

from core.properties import ManderConfinementData, NonlinearMaterialData, ReinforcementData
from core.opensees_port import os_materials as osm
from core.opensees_port.os_nonlinear import (
    ConversionError, NonlinearSectionBuilder, concrete04_params,
    ConfinementError,
)
from test_opensees_python_export import cyclic_column_model

CHOICES = ("ModifiedKentPark", "SaatciogluRazvi")


def column_data(choice, material="Concrete01"):
    data = cyclic_column_model()
    data["materials"][0]["nonlinear"]["os_confinement_model"] = choice
    data["materials"][0]["nonlinear"]["os_concrete_model"] = material
    return data


def manual_geometry(data):
    """Independent translation of the saved section's perimeter tie centerlines."""
    section = data["sections"][0]
    r = ReinforcementData.from_dict(section["reinforcement"])
    sizes = {row["id"]: row for row in data["rebar_sizes"]}
    tie = sizes[r.tie_bar_size]
    steel = next(row for row in data["materials"] if row["name"] == r.tie_bar_material)
    return ManderConfinementData(
        mander_type="Confined_Rect", bar_size_mode="size", bar_size=r.tie_bar_size,
        tie_spacing=r.tie_spacing, confinement_fyh=steel["fy"],
        x_leg_spacing=section["b"] - 2 * r.clear_cover - tie["diameter"],
        y_leg_spacing=section["h"] - 2 * r.clear_cover - tie["diameter"],
        num_x_legs=r.num_ties_3dir, num_y_legs=r.num_ties_2dir,
        num_long_x=r.num_bars_3dir, num_long_y=r.num_bars_2dir,
        long_bar_size_rect=r.long_bar_size,
        tie_layout=r.tie_layout, rho_s_scale=r.rho_s_scale,
    )


def dispatch(data, geometry):
    mat = data["materials"][0]
    nl = NonlinearMaterialData.from_dict(mat["nonlinear"])
    area = {row["id"]: row["area"] for row in data["rebar_sizes"]}
    diameter = {row["id"]: row["diameter"] for row in data["rebar_sizes"]}
    return concrete04_params(mat, nl, geometry, area, diameter)


def assert_results_close(test, expected, actual, path="result"):
    if isinstance(expected, dict):
        test.assertEqual(set(expected), set(actual), path)
        for key, value in expected.items():
            if key == "engine_log":
                # Exports are relocated; the two native log payloads must still agree.
                test.assertEqual(Path(value).read_bytes(), Path(actual[key]).read_bytes(), path+".engine_log")
                continue
            if key in {"time_elapsed", "history_csv"}:
                continue
            assert_results_close(test, value, actual[key], path + "." + str(key))
    elif isinstance(expected, list):
        test.assertEqual(len(expected), len(actual), path)
        for index, (left, right) in enumerate(zip(expected, actual)):
            assert_results_close(test, left, right, path + "[" + str(index) + "]")
    elif isinstance(expected, float):
        test.assertTrue(math.isclose(expected, actual, rel_tol=2e-9, abs_tol=1e-9),
                        f"{path}: {expected!r} != {actual!r}")
    else:
        test.assertEqual(expected, actual, path)


class ConfinementPersistenceTests(unittest.TestCase):
    def test_legacy_material_defaults_to_mander(self):
        old = NonlinearMaterialData().to_dict()
        old.pop("os_confinement_model", None)
        loaded = NonlinearMaterialData.from_dict(old)
        self.assertEqual(loaded.os_confinement_model, "Mander")
        self.assertEqual(loaded.parametric_model, "Mander (Exact)")

    def test_json_roundtrip_retains_independent_choice_geometry_and_overrides(self):
        for choice in CHOICES:
            with self.subTest(choice=choice):
                data = column_data(choice)
                nl = NonlinearMaterialData.from_dict(data["materials"][0]["nonlinear"])
                nl.mander = manual_geometry(data)
                nl.os_params = {"epsU": -0.025, "fpcu": -8e6}
                nl.core_eps_cu_mode, nl.core_eps_cu_user = "User", -0.032
                before = nl.to_dict()
                loaded = NonlinearMaterialData.from_dict(json.loads(json.dumps(before)))
                self.assertEqual(loaded.to_dict(), before)
                self.assertEqual(loaded.parametric_model, "Mander (Exact)")


class ConfinementSectionTests(unittest.TestCase):
    def test_zero_scale_preserves_manual_section_parity_for_independent_models(self):
        for choice in CHOICES:
            with self.subTest(choice=choice):
                data = column_data(choice)
                data["sections"][0]["reinforcement"]["rho_s_scale"] = 0.0
                geo = manual_geometry(data)
                geo.rho_s_scale = 0.0
                builder = NonlinearSectionBuilder(data)
                plan = builder.plan_section(data["sections"][0]["name"])
                self.assertIsNotNone(plan, builder.warnings)
                core = plan.concrete["core"]["params"]
                self.assertEqual(core["confinement"]["rho_s"], 0.0)
                self.assertEqual(core["fcc_ratio"], 1.0)
                self.assertEqual(core, dispatch(data, geo))
                self.assertFalse(any("uses unconfined properties" in text for text in builder.warnings))

    def test_manual_preview_and_section_core_use_identical_properties(self):
        for choice in CHOICES:
            with self.subTest(choice=choice):
                data = column_data(choice)
                before = copy.deepcopy(data)
                builder = NonlinearSectionBuilder(data)
                plan = builder.plan_section(data["sections"][0]["name"])
                self.assertIsNotNone(plan, builder.warnings)
                manual = dispatch(data, manual_geometry(data))
                core = plan.concrete["core"]["params"]
                for key in ("fpc", "epsc0", "epscu", "eps20", "Ec", "fct", "et"):
                    self.assertAlmostEqual(core[key], manual[key], msg=key)
                self.assertEqual(core["confinement_model"], choice)
                self.assertEqual(data, before)

    def test_rectangular_rho_uses_actual_transverse_steel_volume(self):
        for choice in CHOICES:
            with self.subTest(choice=choice):
                data = column_data(choice)
                geo = manual_geometry(data)
                geo.num_x_legs, geo.num_y_legs = 3, 2
                geo.rho_s_scale = 1.25
                area = next(row["area"] for row in data["rebar_sizes"] if row["id"] == geo.bar_size)
                bc, hc, spacing = geo.x_leg_spacing, geo.y_leg_spacing, geo.tie_spacing
                expected = geo.rho_s_scale * area * (
                    geo.num_x_legs * bc + geo.num_y_legs * hc
                ) / (spacing * bc * hc)
                result = dispatch(data, geo)["confinement"]
                self.assertAlmostEqual(result["rho_s"], expected, places=14)

    def test_modified_kent_park_properties_follow_supplied_mpa_equations(self):
        data = column_data("ModifiedKentPark")
        geo = manual_geometry(data)
        geo.num_x_legs, geo.num_y_legs = 3, 2
        result = dispatch(data, geo)["confinement"]
        area = next(row["area"] for row in data["rebar_sizes"] if row["id"] == geo.bar_size)
        rho = area / geo.tie_spacing * (
            geo.num_x_legs / geo.y_leg_spacing + geo.num_y_legs / geo.x_leg_spacing
        )
        fc, fyh = data["materials"][0]["fy"] / 1e6, geo.confinement_fyh / 1e6
        K = 1 + rho * fyh / fc
        peak = 0.002 * K
        denominator = (3 + 0.29 * fc) / (145 * fc - 1000) + (
            0.75 * rho * math.sqrt(min(geo.x_leg_spacing, geo.y_leg_spacing) / geo.tie_spacing)
        ) - peak
        zm = 0.5 / denominator
        self.assertAlmostEqual(result["K"], K, places=14)
        self.assertAlmostEqual(result["fcc"], K * fc * 1e6, places=7)
        self.assertAlmostEqual(result["eps_peak"], peak, places=15)
        self.assertAlmostEqual(result["Z_m"], zm, places=11)
        self.assertAlmostEqual(result["eps20"], peak + 0.8 / zm, places=15)
        self.assertAlmostEqual(result["epscu"], 0.004 + 0.9 * rho * fyh / 300, places=15)

    def test_saatcioglu_razvi_asymmetric_pressure_is_length_weighted(self):
        data = column_data("SaatciogluRazvi")
        geo = manual_geometry(data)
        geo.num_x_legs, geo.num_y_legs = 3, 2
        result = dispatch(data, geo)["confinement"]
        area = next(row["area"] for row in data["rebar_sizes"] if row["id"] == geo.bar_size)
        bc, hc, spacing = geo.x_leg_spacing, geo.y_leg_spacing, geo.tie_spacing
        fx = geo.num_x_legs * area * geo.confinement_fyh / (spacing * hc)
        fy = geo.num_y_legs * area * geo.confinement_fyh / (spacing * bc)
        sizes = {row["id"]: row for row in data["rebar_sizes"]}
        inset = sizes[geo.bar_size]["diameter"] + sizes[geo.long_bar_size_rect]["diameter"]
        sx, sy = (hc - inset) / (geo.num_x_legs - 1), (bc - inset) / (geo.num_y_legs - 1)
        kx = min(1.0, 0.26 * math.sqrt((hc / spacing) * (hc / sx) / (fx / 1e6)))
        ky = min(1.0, 0.26 * math.sqrt((bc / spacing) * (bc / sy) / (fy / 1e6)))
        fle = (kx * fx * bc + ky * fy * hc) / (bc + hc)
        rho = area / spacing * (geo.num_x_legs / hc + geo.num_y_legs / bc)
        fc = data["materials"][0]["fy"]
        increment = 6.7 * (fle / 1e6) ** 0.83 * 1e6
        peak = 0.002 * (1 + 5 * increment / fc)
        eps85 = 260 * rho * peak + 0.0038
        for key, expected in (("fl_x", fx), ("fl_y", fy), ("fle_x", kx * fx),
                              ("fle_y", ky * fy), ("fle", fle), ("fcc", fc + increment)):
            self.assertAlmostEqual(result[key], expected, delta=abs(expected) * 2e-14, msg=key)
        self.assertAlmostEqual(result["eps_peak"], peak, places=15)
        self.assertAlmostEqual(result["eps85"], eps85, places=15)
        self.assertAlmostEqual(result["eps20"], peak + (0.8 / 0.15) * (eps85 - peak), places=15)
        self.assertNotAlmostEqual(result["fle"], 0.5 * (kx * fx + ky * fy), places=2)

    def test_sr_spacing_uses_supported_bars_rather_than_every_longitudinal_bar(self):
        data = column_data("SaatciogluRazvi")
        geo = manual_geometry(data)
        geo.num_long_x, geo.num_long_y = 5, 7
        geo.num_x_legs, geo.num_y_legs = 3, 3
        result = dispatch(data, geo)["confinement"]
        inset = 0.008 + 0.016
        self.assertAlmostEqual(result["sl_x"], (geo.y_leg_spacing - inset) / 2, places=15)
        self.assertAlmostEqual(result["sl_y"], (geo.x_leg_spacing - inset) / 2, places=15)
        self.assertNotAlmostEqual(result["sl_x"], (geo.y_leg_spacing - inset) / 4, places=8)
        self.assertNotAlmostEqual(result["sl_y"], (geo.x_leg_spacing - inset) / 6, places=8)

    def test_sr_unsupported_nonuniform_support_layout_is_rejected(self):
        data = column_data("SaatciogluRazvi")
        geo = manual_geometry(data)
        geo.num_x_legs, geo.num_long_x = 3, 4
        with self.assertRaises(ConversionError):
            dispatch(data, geo)
        data["sections"][0]["reinforcement"].update(num_ties_3dir=3, num_bars_3dir=4)
        builder = NonlinearSectionBuilder(data)
        with self.assertRaisesRegex(ConfinementError, "supported bar indices"):
            builder.plan_section(data["sections"][0]["name"])

    def test_sr_custom_catalog_diameters_reach_both_manual_and_section_geometry(self):
        data = column_data("SaatciogluRazvi")
        sizes = {row["id"]: row for row in data["rebar_sizes"]}
        # Nominal areas need not equal pi*d^2/4 in an editable engineering catalog.
        sizes["D8"]["diameter"], sizes["D16"]["diameter"] = 0.010, 0.018
        geo = manual_geometry(data)
        manual = dispatch(data, geo)
        builder = NonlinearSectionBuilder(data)
        plan = builder.plan_section(data["sections"][0]["name"])
        self.assertIsNotNone(plan, builder.warnings)
        section = plan.concrete["core"]["params"]
        for key in ("sl_x", "sl_y", "fle", "fcc", "eps_peak", "eps85"):
            self.assertAlmostEqual(manual["confinement"][key], section["confinement"][key], msg=key)
        self.assertAlmostEqual(manual["confinement"]["sl_x"], geo.y_leg_spacing - 0.028, places=15)
        self.assertAlmostEqual(manual["confinement"]["sl_y"], geo.x_leg_spacing - 0.028, places=15)

    def test_circular_sr_uses_uniform_pressure_without_mander_arching(self):
        data = column_data("SaatciogluRazvi")
        for shape in ("Confined_Circ_Hoop", "Confined_Circ_Spiral"):
            with self.subTest(shape=shape):
                geo = ManderConfinementData(
                    mander_type=shape, bar_size_mode="area", bar_area=0.0001,
                    core_diameter=0.4, tie_spacing=0.1, confinement_fyh=400e6,
                )
                result = dispatch(data, geo)["confinement"]
                rho = 4 * geo.bar_area / (geo.core_diameter * geo.tie_spacing)
                fl = 2 * geo.bar_area * geo.confinement_fyh / (geo.core_diameter * geo.tie_spacing)
                self.assertEqual(result["k2"], 1.0)
                self.assertAlmostEqual(result["rho_s"], rho, places=15)
                self.assertAlmostEqual(result["fl"], fl, places=8)
                self.assertEqual(result["fle"], result["fl"])

    def test_two_sections_rebuild_separate_cores_despite_material_snapshot(self):
        for choice in CHOICES:
            with self.subTest(choice=choice):
                data = column_data(choice)
                first = data["sections"][0]
                second = copy.deepcopy(first)
                second["name"] = "Wide core"
                second["b"] = 0.5
                second["reinforcement"]["tie_spacing"] = 0.06
                data["sections"].append(second)
                data["materials"][0]["nonlinear"]["mander"] = {
                    "mander_type": "Confined_Rect", "tie_spacing": 99.0,
                    "x_leg_spacing": 99.0, "y_leg_spacing": 99.0,
                }
                builder = NonlinearSectionBuilder(data)
                left, right = builder.plan_section(first["name"]), builder.plan_section(second["name"])
                self.assertIsNotNone(left, builder.warnings)
                self.assertIsNotNone(right, builder.warnings)
                lcore, rcore = left.concrete["core"], right.concrete["core"]
                self.assertNotEqual(lcore["key"], rcore["key"])
                self.assertNotEqual(lcore["params"]["fpc"], rcore["params"]["fpc"])
                self.assertEqual(left.concrete["cover"], right.concrete["cover"])

    def test_cover_and_beam_properties_remain_unconfined_mander(self):
        baseline = column_data("Mander")
        baseline_cover = NonlinearSectionBuilder(baseline).plan_section(
            baseline["sections"][0]["name"]
        ).concrete["cover"]["params"]
        for choice in CHOICES:
            with self.subTest(choice=choice):
                data = column_data(choice)
                builder = NonlinearSectionBuilder(data)
                cover = builder.plan_section(data["sections"][0]["name"]).concrete["cover"]["params"]
                self.assertEqual(cover, baseline_cover)
                r = data["sections"][0]["reinforcement"]
                r.update(design_type="beam", top_bar_count=3, bottom_bar_count=2,
                         top_bar_size="D16", bottom_bar_size="D16",
                         cover_top=0.05, cover_bottom=0.05, cover_side=0.04)
                beam = NonlinearSectionBuilder(data).plan_section(data["sections"][0]["name"])
                self.assertIsNotNone(beam)
                self.assertIsNone(beam.concrete["core"])
                self.assertEqual(beam.concrete["cover"]["params"], baseline_cover)

    def test_legacy_and_explicit_mander_dispatch_are_equal(self):
        data = column_data("Mander")
        explicit = dispatch(data, manual_geometry(data))
        data["materials"][0]["nonlinear"].pop("os_confinement_model")
        self.assertEqual(dispatch(data, manual_geometry(data)), explicit)

    def test_unknown_tie_topology_is_rejected(self):
        for choice in CHOICES:
            with self.subTest(choice=choice):
                data = column_data(choice)
                geo = manual_geometry(data)
                geo.tie_layout = "unknown_tie_layout"
                with self.assertRaises(ConversionError):
                    dispatch(data, geo)
                data["sections"][0]["reinforcement"]["tie_layout"] = "unknown_tie_layout"
                builder = NonlinearSectionBuilder(data)
                with self.assertRaisesRegex(ConfinementError, "unsupported tie layout"):
                    builder.plan_section(data["sections"][0]["name"])

    def test_concrete01_and_02_use_residual_point_and_preserve_explicit_overrides(self):
        for choice in CHOICES:
            for law in ("Concrete01", "Concrete02"):
                with self.subTest(choice=choice, law=law):
                    data = column_data(choice, law)
                    context = dispatch(data, manual_geometry(data))
                    p = osm.resolve_params(osm.CONCRETE_MODELS[law], context, {})
                    self.assertEqual(p["epsU"], context["eps20"])
                    self.assertEqual(p["fpcu"], 0.2 * context["fpc"])
                    override = {"epsU": -0.025, "fpcu": -7e6}
                    p = osm.resolve_params(osm.CONCRETE_MODELS[law], context, override)
                    self.assertEqual(p["epsU"], override["epsU"])
                    self.assertEqual(p["fpcu"], override["fpcu"])

    def test_user_core_endpoint_overrides_auto_for_all_three_endpoint_laws(self):
        for choice in CHOICES:
            for law in ("Concrete01", "Concrete02", "Concrete04"):
                with self.subTest(choice=choice, law=law):
                    data = column_data(choice, law)
                    nl = data["materials"][0]["nonlinear"]
                    nl.update(core_eps_cu_mode="User", core_eps_cu_user=-0.032)
                    ctx = dispatch(data, manual_geometry(data))
                    self.assertEqual(ctx["epscu"], -0.032)
                    if law != "Concrete04":
                        p = osm.resolve_params(osm.CONCRETE_MODELS[law], ctx, {})
                        self.assertEqual(p["epsU"], -0.032)

    def test_slip_scaling_preserves_physical_residual_strain(self):
        for choice in CHOICES:
            with self.subTest(choice=choice):
                data = column_data(choice)
                builder = NonlinearSectionBuilder(data)
                plan = builder.plan_section(data["sections"][0]["name"])
                core = plan.concrete["core"]
                scaled = builder._slip_scaled_spec("core", core, 0.17)
                self.assertAlmostEqual(scaled["params"]["eps20"], core["params"]["eps20"] * 0.17)
                p = osm.resolve_params(osm.CONCRETE_MODELS["Concrete01"], scaled["params"], {})
                self.assertAlmostEqual(p["epsU"] / 0.17, core["params"]["eps20"])


class NativeConfinementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import openseespy.opensees as ops
        except ImportError as exc:
            raise unittest.SkipTest("OpenSeesPy is required") from exc
        cls.ops = ops

    def tearDown(self):
        self.ops.wipe()

    def test_real_section_materials_reach_peak_and_expected_endpoint(self):
        for choice in CHOICES:
            for law in ("Concrete01", "Concrete02", "Concrete04"):
                with self.subTest(choice=choice, law=law):
                    self.ops.wipe()
                    self.ops.model("basic", "-ndm", 3, "-ndf", 6)
                    data = column_data(choice, law)
                    builder = NonlinearSectionBuilder(data, self.ops, fiber_size_ratio=4)
                    built = builder.build_section(data["sections"][0]["name"])
                    self.assertIsNotNone(built, builder.warnings)
                    core = built["plan"].concrete["core"]
                    ctx = core["params"]
                    self.ops.testUniaxialMaterial(builder._mat_cache[core["key"]])
                    self.ops.setStrain(ctx["epsc0"])
                    self.assertAlmostEqual(self.ops.getStress(), ctx["fpc"], delta=abs(ctx["fpc"]) * 1e-11)
                    if law in ("Concrete01", "Concrete02"):
                        self.ops.setStrain(ctx["eps20"])
                        self.assertAlmostEqual(self.ops.getStress(), 0.2 * ctx["fpc"],
                                               delta=abs(ctx["fpc"]) * 1e-11)
                        self.ops.setStrain(1.1 * ctx["eps20"])
                        self.assertAlmostEqual(self.ops.getStress(), 0.2 * ctx["fpc"],
                                               delta=abs(ctx["fpc"]) * 1e-11)
                    else:
                        self.ops.setStrain(1.01 * ctx["epscu"])
                        self.assertEqual(self.ops.getStress(), 0.0)

    def test_modified_kent_park_concrete01_matches_supplied_monotonic_branches(self):
        data = column_data("ModifiedKentPark")
        ctx = dispatch(data, manual_geometry(data))
        result = ctx["confinement"]
        self.ops.wipe()
        osm.emit_material(self.ops, "concrete", "Concrete01", 1, ctx)
        self.ops.testUniaxialMaterial(1)
        for strain in (0.0, 0.25 * result["eps_peak"], 0.75 * result["eps_peak"],
                       result["eps_peak"], result["eps_peak"] + 0.4 / result["Z_m"],
                       result["eps20"], 1.1 * result["eps20"]):
            with self.subTest(strain=strain):
                if strain <= result["eps_peak"]:
                    x = strain / result["eps_peak"]
                    expected = result["fcc"] * (2 * x - x * x)
                else:
                    expected = max(0.2 * result["fcc"], result["fcc"] * (
                        1 - result["Z_m"] * (strain - result["eps_peak"])
                    ))
                self.ops.setStrain(-strain)
                self.assertAlmostEqual(self.ops.getStress(), -expected, delta=result["fcc"] * 2e-12)


class PortableConfinementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for name in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
            os.environ[name] = "1"
        try:
            import openseespy.opensees  # noqa: F401
        except ImportError as exc:
            raise unittest.SkipTest("OpenSeesPy is required") from exc

    def test_new_calculators_are_in_portable_runtime_closure(self):
        from core.opensees_port.python_export import collect_runtime_source_files
        sources = {path.relative_to(ROOT).as_posix() for path in collect_runtime_source_files(ROOT)}
        self.assertIn("core/opensees_port/os_confinement.py", sources)

    def test_exported_nonlinear_column_matches_actual_source_engine_for_both_choices(self):
        from core.opensees_port.OS_OP import run_opensees_nonlinear_static
        from core.opensees_port.python_export import export_opensees_package
        from core.units import unit_registry
        for choice in CHOICES:
            with self.subTest(choice=choice), tempfile.TemporaryDirectory(prefix="confinement-export-") as folder:
                temporary = Path(folder)
                data = column_data(choice)
                data["load_cases"] = data["load_cases"][:1]
                data["load_cases"][0]["opensees"].update(fiber_size_ratio=4, n_int_pts=3)
                before = copy.deepcopy(data)
                unit_registry.set_unit_system(data["info"]["units"])
                source_output = temporary / "source_results.json"
                run_opensees_nonlinear_static(copy.deepcopy(data), str(source_output), "Axial")
                expected = json.loads(source_output.read_text(encoding="utf-8"))
                self.assertEqual(expected["info"]["failed_steps"], [])
                self.assertGreater(expected["info"]["fiber_elements"], 0)
                self.assertLess(expected["displacements"]["2"][2], 0.0)
                package = temporary / "package"
                manifest = export_opensees_package(data, package, ["Axial"])
                self.assertEqual(data, before)
                self.assertIn("runtime/core/opensees_port/os_confinement.py", manifest["runtime_files"])
                outside = temporary / "outside"
                outside.mkdir()
                environment = os.environ.copy()
                environment.pop("PYTHONPATH", None)
                environment.pop("PYTHONHOME", None)
                output = outside / "results"
                completed = subprocess.run(
                    [sys.executable, "-I", "-B", str(package / "run_opensees.py"),
                     "--case", "Axial", "--output-dir", str(output)],
                    cwd=outside, env=environment, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", timeout=60,
                )
                self.assertEqual(completed.returncode, 0, completed.stdout[-7000:])
                actual = json.loads((output / manifest["cases"][0]["result_file"]).read_text(encoding="utf-8"))
                assert_results_close(self, expected, actual)


if __name__ == "__main__":
    unittest.main()
