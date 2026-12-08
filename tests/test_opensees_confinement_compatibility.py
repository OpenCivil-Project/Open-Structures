"""Actual OpenSees behavior for every offered confinement/law/layout pairing."""
import copy
import math
import unittest

from core.opensees_port import os_materials as osm
from core.opensees_port import os_confinement as osc
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder, ConfinementError
from test_opensees_confinement_integration import column_data
from test_opensees_tie_geometry import model_with_ties


AUDIT_ROWS = []
LAYOUTS = ("rect", "rect_octagonal", "rect_interlocking", "hoop", "spiral")


def combination_data(choice, law, layout):
    if layout in ("rect_octagonal", "rect_interlocking"):
        data = model_with_ties(choice, layout)
    else:
        data = column_data(choice)
    data["materials"][0]["nonlinear"]["os_concrete_model"] = law
    if layout in ("hoop", "spiral"):
        sec = data["sections"][0]
        sec.update(type="circular", d=.4)
        sec["reinforcement"].update(config="circular", confinement_type="ties" if layout == "hoop" else "spiral",
                                     num_bars_circ=8)
    return data


class ActualCompatibilityMatrixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import openseespy.opensees as ops
        cls.ops = ops
        AUDIT_ROWS.clear()

    def tearDown(self):
        self.ops.wipe()

    def test_all_offered_laws_and_layouts_in_real_sections_and_cyclic_elements(self):
        import json
        import tempfile
        from pathlib import Path
        from core.opensees_port.OS_OP import run_opensees_nonlinear_static
        from core.units import unit_registry
        for choice in osc.MODELS:
            for law in osm.CONCRETE_MODELS:
                for layout in LAYOUTS:
                    with self.subTest(calculator=choice, law=law, layout=layout):
                        data = combination_data(choice, law, layout)
                        row = dict(calculator=choice, law=law, layout=layout)
                        if choice == "ModifiedKentPark" and layout in ("hoop", "spiral"):
                            with self.assertRaisesRegex(ConfinementError, "rectangular cores"):
                                NonlinearSectionBuilder(data).plan_section(data["sections"][0]["name"])
                            row["status"] = "explicitly unsupported"
                            AUDIT_ROWS.append(row)
                            continue
                        before = copy.deepcopy(data)
                        self.ops.wipe()
                        self.ops.model("basic", "-ndm", 3, "-ndf", 6)
                        builder = NonlinearSectionBuilder(data, self.ops, fiber_size_ratio=4)
                        built = builder.build_section(data["sections"][0]["name"])
                        self.assertIsNotNone(built, builder.warnings)
                        core = built["plan"].concrete["core"]
                        ctx = core["params"]
                        self.ops.testUniaxialMaterial(builder._mat_cache[core["key"]])
                        self.ops.setStrain(ctx["epsc0"])
                        stress = self.ops.getStress()
                        self.assertTrue(math.isfinite(stress))
                        self.assertLess(stress, 0)
                        self.assertAlmostEqual(stress, ctx["fpc"], delta=abs(ctx["fpc"]) * .015)
                        row["peak_stress_ratio"] = stress / ctx["fpc"]
                        endpoint = abs(ctx.get("eps20", ctx["epscu"]))
                        peak = abs(ctx["epsc0"])
                        if law in ("Concrete01", "Concrete02"):
                            self.ops.setStrain(-1.1 * endpoint)
                            self.assertAlmostEqual(self.ops.getStress(), .2 * ctx["fpc"], delta=abs(ctx["fpc"]) * 1e-10)
                        elif law == "Concrete04":
                            self.ops.setStrain(1.01 * ctx["epscu"])
                            self.assertEqual(self.ops.getStress(), 0.)
                        # Committed zeroLength response, including unloading and tension.
                        history, _ = osm.cyclic_history([.5 * peak, peak, max(1.5 * peak, .98 * endpoint)],
                                                        tension=2 * ctx["et"], steps_per_leg=12)
                        emit = lambda ops, tag: osm.emit_material(ops, "concrete", law, tag, ctx, ctx["user"])
                        strains, stresses, ok = osm.run_uniaxial(emit, history)
                        self.assertTrue(ok)
                        self.assertEqual(len(strains), len(history))
                        self.assertTrue(all(math.isfinite(s) for s in stresses))
                        self.assertLess(min(stresses), .5 * ctx["fpc"])
                        row.update(status="passed", cyclic_steps=len(strains),
                                   mapping=osc.compatibility_note(choice, law))
                        data["load_cases"][0]["opensees"].update(fiber_size_ratio=4, n_int_pts=3)
                        unit_registry.set_unit_system(data["info"]["units"])
                        with tempfile.TemporaryDirectory() as folder:
                            output = Path(folder) / "axial.json"
                            run_opensees_nonlinear_static(copy.deepcopy(data), str(output), "Axial")
                            response = json.loads(output.read_text(encoding="utf-8"))
                            self.assertEqual(response["info"]["failed_steps"], [])
                            self.assertEqual(response["info"]["fiber_elements"], 1)
                            self.assertFalse(any("kept ELASTIC" in w for w in response.get("warnings", [])))
                            row["axial_frame_status"] = response["status"]
                            self.assertEqual(response["status"], "SUCCESS")
                        before["load_cases"][0]["opensees"].update(fiber_size_ratio=4, n_int_pts=3)
                        self.assertEqual(data, before)
                        AUDIT_ROWS.append(row)
        total = len(osc.MODELS) * len(osm.CONCRETE_MODELS) * len(LAYOUTS)
        unsupported = len(osm.CONCRETE_MODELS) * len({"hoop", "spiral"}.intersection(LAYOUTS))
        self.assertEqual(len(AUDIT_ROWS), total)
        self.assertEqual(sum(r["status"] == "passed" for r in AUDIT_ROWS), total - unsupported)

    def test_reference_envelope_tracks_equations_and_is_reversible(self):
        for choice in ("ModifiedKentPark", "SaatciogluRazvi"):
            for layout in LAYOUTS:
                if choice == "ModifiedKentPark" and layout in ("hoop", "spiral"):
                    continue
                with self.subTest(calculator=choice, layout=layout):
                    data = combination_data(choice, "ConfinementEnvelope", layout)
                    builder = NonlinearSectionBuilder(data)
                    core = builder.plan_section(data["sections"][0]["name"]).concrete["core"]
                    ctx = core["params"]
                    result = ctx["confinement"]
                    self.ops.wipe()
                    osm.emit_material(self.ops, "concrete", "ConfinementEnvelope", 1, ctx)
                    self.ops.testUniaxialMaterial(1)
                    # Dense independent grid plus points concentrated near SR's steep origin.
                    samples = [result["eps_peak"] * i / 1000 for i in range(1001)]
                    samples += [result["eps_peak"] * 10 ** (-i) for i in range(1, 15)]
                    samples += [result["eps20"] * f for f in (.75, 1., 1.2, 2.5)]
                    for strain in samples:
                        self.ops.setStrain(-strain)
                        self.assertAlmostEqual(self.ops.getStress(), -osc.compression_stress(strain, result),
                                               delta=result["fcc"] * 1.05e-4)
                    scaled = builder._slip_scaled_spec("core", core, .17)
                    self.assertEqual(scaled["params"]["envelope_points"],
                                     [(e * .17, s) for e, s in ctx["envelope_points"]])
                    path = osm.strain_history([-.5 * result["eps_peak"], -result["eps20"],
                                               -.5 * result["eps_peak"], 0.], steps_per_leg=40)
                    es, stresses, ok = osm.run_uniaxial(
                        lambda ops, tag: osm.emit_material(ops, "concrete", "ConfinementEnvelope", tag, ctx), path)
                    self.assertTrue(ok)
                    for e, stress in zip(es, stresses):
                        self.assertAlmostEqual(stress, -osc.compression_stress(abs(e), result),
                                               delta=result["fcc"] * 1.05e-4)

    def test_invalid_confinement_stops_actual_analysis_and_creates_no_result(self):
        import tempfile
        from pathlib import Path
        from core.opensees_port.OS_OP import run_opensees_nonlinear_static
        from core.units import unit_registry
        data = combination_data("SaatciogluRazvi", "ConcreteCM", "rect_interlocking")
        data["sections"][0]["reinforcement"]["tie_paths"] = []
        unit_registry.set_unit_system(data["info"]["units"])
        with tempfile.TemporaryDirectory() as folder:
            result = Path(folder) / "results.json"
            with self.assertRaisesRegex(ConfinementError, "actual hoop centerline paths"):
                run_opensees_nonlinear_static(data, str(result), "Axial")
            self.assertFalse(result.exists())
            from core.opensees_port.python_export import export_opensees_package
            import subprocess
            import sys
            package = Path(folder) / "package"
            export_opensees_package(data, package, ["Axial"])
            run = subprocess.run([sys.executable, str(package / "run_opensees.py")],
                                 cwd=folder, capture_output=True, text=True, timeout=45)
            self.assertNotEqual(run.returncode, 0)
            import json
            summary = json.loads((package / "results" / "run_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["cases"][0]["status"], "failed")

    def test_reference_envelope_survives_portable_cyclic_run_with_scaled_slip(self):
        import json
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        from core.opensees_port.OS_OP import run_opensees_nonlinear_static
        from core.opensees_port.python_export import export_opensees_package
        from core.units import unit_registry
        for choice in ("Mander", "ModifiedKentPark", "SaatciogluRazvi"):
            with self.subTest(calculator=choice), tempfile.TemporaryDirectory() as folder:
                data = combination_data(choice, "ConfinementEnvelope", "rect_interlocking")
                data["load_cases"][1]["opensees"]["slip_concrete"] = "scaled"
                before = copy.deepcopy(data)
                unit_registry.set_unit_system(data["info"]["units"])
                temporary = Path(folder)
                native = temporary / "native.json"
                run_opensees_nonlinear_static(copy.deepcopy(data), str(native), "Cyclic")
                expected = json.loads(native.read_text(encoding="utf-8"))
                self.assertEqual(expected["info"]["failed_steps"], [])
                self.assertGreater(expected["info"]["fiber_elements"], 0)
                destination = temporary / "package"
                manifest = export_opensees_package(data, destination, ["Cyclic"])
                run = subprocess.run([sys.executable, str(destination / "run_opensees.py")],
                                     cwd=temporary, capture_output=True, text=True, timeout=45)
                self.assertEqual(run.returncode, 0, run.stdout[-3000:] + run.stderr[-3000:])
                outputs = list((destination / "results").glob("*.json"))
                exported = next(json.loads(path.read_text(encoding="utf-8")) for path in outputs
                                if json.loads(path.read_text(encoding="utf-8")).get("info", {}).get("fiber_elements"))
                from test_opensees_confinement_integration import assert_results_close
                assert_results_close(self, expected, exported)
                self.assertIn("runtime/core/opensees_port/os_confinement.py", manifest["runtime_files"])
                self.assertEqual(data, before)

    def test_inactive_user_endpoint_cannot_invalidate_independent_material(self):
        for law in ("ConcreteCM", "Concrete06", "Concrete07", "ConcreteD", "ConfinementEnvelope"):
            with self.subTest(law=law):
                data = combination_data("SaatciogluRazvi", law, "rect")
                expected = NonlinearSectionBuilder(data).plan_section(data["sections"][0]["name"]).concrete["core"]["params"]
                data["materials"][0]["nonlinear"].update(core_eps_cu_mode="User", core_eps_cu_user=-1e-5)
                actual = NonlinearSectionBuilder(data).plan_section(data["sections"][0]["name"]).concrete["core"]["params"]
                self.assertEqual(actual, expected)

    def test_high_strength_peak_strain_reaches_native_compression_laws(self):
        fc, ec, eps_c0 = 99.5e6, 33.24e9, .0033
        for choice, layout in (("ModifiedKentPark", "rect"),
                               ("SaatciogluRazvi", "rect"),
                               ("SaatciogluRazvi", "spiral")):
            for law in ("Concrete04", "Concrete02", "Concrete07"):
                with self.subTest(calculator=choice, layout=layout, law=law):
                    data = combination_data(choice, law, layout)
                    data["materials"][0].update(fy=fc, E=ec)
                    data["materials"][0]["nonlinear"].update(eps_c0=eps_c0)
                    self.ops.wipe()
                    self.ops.model("basic", "-ndm", 3, "-ndf", 6)
                    builder = NonlinearSectionBuilder(data, self.ops, fiber_size_ratio=4)
                    built = builder.build_section(data["sections"][0]["name"])
                    self.assertIsNotNone(built, builder.warnings)
                    for role in ("cover", "core"):
                        material = built["plan"].concrete[role]
                        ctx = material["params"]
                        peak, strength = -ctx["epsc0"], -ctx["fpc"]
                        if role == "core":
                            conf = ctx["confinement"]
                            if choice == "ModifiedKentPark":
                                self.assertAlmostEqual(peak, eps_c0 * conf["K"])
                                self.assertAlmostEqual(conf["eps20"] - peak, .8 / conf["Z_m"])
                                self.assertGreaterEqual(conf["epscu"], peak + eps_c0 - .002)
                            else:
                                self.assertAlmostEqual(peak, eps_c0 * (1 + 5 * conf["K_sr"]))
                                self.assertAlmostEqual(conf["eps85"], 260 * conf["rho_s"] * peak + eps_c0 + .0018)
                        else:
                            self.assertAlmostEqual(peak, eps_c0)
                        self.assertLess(strength / peak, ec)
                        # Concrete02 fixes its tangent at twice the peak secant.
                        expected = 2 * strength / peak if law == "Concrete02" else ec
                        self.ops.testUniaxialMaterial(builder._mat_cache[material["key"]])
                        self.assertAlmostEqual(self.ops.getTangent(), expected, delta=expected * .02)
                        self.ops.setStrain(-1e-7)
                        self.assertAlmostEqual(self.ops.getTangent(), expected, delta=expected * .02)
                        self.assertAlmostEqual(self.ops.getStress() / -1e-7, expected, delta=expected * .02)
                        self.ops.setStrain(-peak)
                        self.assertAlmostEqual(self.ops.getStress(), -strength, delta=strength * .015)

    def test_invalid_peak_secant_modulus_is_rejected_with_the_material_name(self):
        for law in ("ConcreteCM", "Concrete06", "Concrete07"):
            with self.subTest(law=law):
                data = combination_data("SaatciogluRazvi", law, "rect")
                data["materials"][0]["E"] = 1e9
                with self.assertRaisesRegex(ConfinementError, law + " needs Ec greater"):
                    NonlinearSectionBuilder(data).plan_section(data["sections"][0]["name"])


if __name__ == "__main__":
    unittest.main()
