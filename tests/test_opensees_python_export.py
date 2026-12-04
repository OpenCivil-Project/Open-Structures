"""Portable OpenSees exports must run the actual app engine without the app tree."""
from __future__ import annotations

import builtins
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
LINEAR_SOURCE = ROOT / "core" / "solver" / "linear_static"
for directory in (ROOT, LINEAR_SOURCE):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))


def frame_model():
    """Small SI cantilever with offsets, modifiers, a spring and an interior load."""
    spring = [[0.0] * 6 for _ in range(6)]
    spring[0][0], spring[1][1] = 1.0e5, 2.0e5
    spring[0][1] = spring[1][0] = 1.0e4
    return {
        "info": {"name": "Export verification", "analysis_engine": "opensees",
                 "units": "kN, mm, C", "active_dofs": [True] * 6},
        "materials": [{"name": "Elastic", "type": "steel", "E": 200e9,
                       "G": 200e9 / 2.6, "nu": 0.3, "rho": 0.0,
                       "fy": 355e6, "fu": 510e6}],
        "sections": [{"name": "Rectangle", "mat_name": "Elastic", "type": "rectangular",
                      "b": 0.2, "h": 0.3,
                      "properties": {"A": 0.06, "J": 0.00044, "I22": 0.00045,
                                     "I33": 0.0002, "As2": 0.05, "As3": 0.05,
                                     "theta_p": 0.0},
                      "modifiers": {"A": 0.9, "I2": 0.6, "I3": 0.7, "J": 0.8,
                                    "As2": 0.85, "As3": 0.95, "Mass": 1.0, "Weight": 1.0}}],
        "nodes": [{"id": 1, "x": 0.0, "y": 0.0, "z": 0.0, "restraints": [True] * 6},
                  {"id": 2, "x": 0.0, "y": 0.0, "z": 3.0,
                   "restraints": [False] * 6, "spring_matrix": spring}],
        "elements": [{"id": 1, "n1_id": 1, "n2_id": 2, "sec_name": "Rectangle",
                      "beta": 37.0, "rel_i": [False] * 6, "rel_j": [False] * 6,
                      "off_i": [0.02, -0.01, 0.0], "off_j": [0.04, 0.01, 0.0],
                      "end_off_i": 0.12, "end_off_j": 0.06, "rz_factor": 0.8}],
        "load_patterns": [{"name": "Force", "type": "OTHER", "sw_mult": 0.0,
                           "auto_lateral": "None"}],
        "load_cases": [{"name": "Static / offset", "type": "Linear Static",
                        "loads": [["Force", 1.0]], "geom_nonlin": "None"}],
        "loads": [{"type": "nodal", "pattern": "Force", "node_id": 2,
                   "fx": 1000.0, "fy": -700.0, "fz": -1500.0,
                   "mx": 80.0, "my": 20.0, "mz": 0.0},
                  {"type": "member_point", "pattern": "Force", "element_id": 1,
                   "coord": "Local", "dir": "2", "force": -400.0,
                   "is_rel": True, "dist": 0.5, "l_type": "Force"}],
    }


def cyclic_column_model():
    """Actual concrete/rebar fibers, axial preload, reversals, slip and shear."""
    from core.model import SHEAR_SPRING_UI_DEFAULTS
    from core.properties import NonlinearMaterialData, ReinforcementData
    data = frame_model()
    concrete = NonlinearMaterialData(os_concrete_model="Concrete04").to_dict()
    steel = NonlinearMaterialData(hysteresis_type="Kinematic", os_steel_model="Steel02").to_dict()
    data["materials"] = [
        {"name": "Concrete", "type": "concrete", "E": 30e9, "G": 12.5e9,
         "nu": 0.2, "rho": 0.0, "fy": 30e6, "fu": 0.0, "nonlinear": concrete},
        {"name": "Rebar", "type": "rebar", "E": 200e9, "G": 200e9 / 2.6,
         "nu": 0.3, "rho": 0.0, "fy": 420e6, "fu": 550e6, "nonlinear": steel},
    ]
    section = data["sections"][0]
    section.update(mat_name="Concrete", b=0.3, h=0.4,
                   properties={"A": 0.12, "J": 0.0015, "I22": 0.0016,
                               "I33": 0.0009, "As2": 0.1, "As3": 0.1, "theta_p": 0.0},
                   modifiers={})
    section["reinforcement"] = ReinforcementData(
        long_bar_material="Rebar", tie_bar_material="Rebar", clear_cover=0.03,
        num_bars_3dir=3, num_bars_2dir=3, long_bar_size="D16", tie_bar_size="D8",
        tie_spacing=0.12, num_ties_3dir=2, num_ties_2dir=2,
    ).to_dict()
    data["rebar_sizes"] = [{"id": "D16", "diameter": 0.016, "area": math.pi * 0.016**2 / 4},
                          {"id": "D8", "diameter": 0.008, "area": math.pi * 0.008**2 / 4}]
    data["nodes"][1].pop("spring_matrix")
    data["elements"][0].update(beta=0.0, off_i=[0.0, 0.0, 0.0], off_j=[0.0, 0.0, -0.03],
                               end_off_i=0., end_off_j=0.04, rz_factor=0.5)
    data["loads"] = [{"type": "nodal", "pattern": "Force", "node_id": 2, "fz": -50000.0}]
    data["load_cases"] = [
        {"name": "Axial", "type": "Nonlinear Static", "loads": [["Force", 1.0]],
         "geom_nonlin": "P-Delta", "nl_params": {"load_application": "Full Load"},
         "opensees": {"load_steps": 2}},
        {"name": "Cyclic", "type": "Nonlinear Static", "loads": [], "geom_nonlin": "P-Delta",
         "nl_params": {"continue_from_case": "Axial", "load_application": "Displacement Control",
                       "disp_control_node_id": 2, "disp_control_dof": "U1",
                       "results_saved": "Multiple States", "max_saved_states": 0},
         "opensees": {"integration": "HingeRadau", "hinge_length": 0.2,
                      "fiber_size_ratio": 4, "n_int_pts": 3,
                      "member_options": {"1":{"ends":{"I":{"anchorage":"assumed","fc_source":"assumed",
                          "fc_adj_Pa":30e6,"source":"Synthetic anchored footing for export parity"}}}},
                      "shear_spring": {**SHEAR_SPRING_UI_DEFAULTS,"N":50000.,"k0":"auto","Vy":"auto"},
                      "path_mode": "History Table",
                      "disp_history": [0.0006, -0.0006, 0.0012, -0.0012, 0.0],
                      "step_size": 0.0006, "tolerance": 1e-10, "max_iter": 80}},
    ]
    return data


def modal_frame_model():
    data = frame_model()
    data["materials"][0]["rho"] = 7850.0 * 9.80665
    data["mass_sources"] = [{"name": "Self mass", "include_self_mass": True,
                             "include_patterns": False, "load_patterns": []}]
    data["load_cases"] = [{"name": "Modes", "type": "Modal", "loads": [],
                           "mass_source": "Self mass", "num_modes": 2}]
    data["loads"] = []
    return data


def buckling_column_model():
    """Four-element slender elastic cantilever with a known Euler load."""
    data = frame_model()
    section = data["sections"][0]
    section.update(b=0.02, h=0.04,
                   properties={"A": 0.0008, "J": 7.3e-8,
                               "I22": 0.02 * 0.04**3 / 12,
                               "I33": 0.04 * 0.02**3 / 12,
                               "As2": 0.0008 * 5 / 6, "As3": 0.0008 * 5 / 6,
                               "theta_p": 0.0}, modifiers={})
    data["nodes"] = [{"id": j + 1, "x": 0.0, "y": 0.0, "z": 0.75 * j,
                      "restraints": [j == 0] * 6} for j in range(5)]
    data["elements"] = [{"id": j + 1, "n1_id": j + 1, "n2_id": j + 2,
                         "sec_name": "Rectangle", "beta": 0.0,
                         "rel_i": [False] * 6, "rel_j": [False] * 6,
                         "off_i": [0.0] * 3, "off_j": [0.0] * 3,
                         "end_off_i": 0.0, "end_off_j": 0.0, "rz_factor": 0.0}
                        for j in range(4)]
    data["loads"] = [{"type": "nodal", "pattern": "Force", "node_id": 5, "fz": -100.0}]
    data["load_cases"] = [{"name": "Buckling", "type": "Buckling", "loads": [["Force", 1.0]],
                           "num_modes": 2, "eigen_tol": 1e-9}]
    return data


def export_api():
    from core.opensees_port.python_export import export_opensees_package, supported_export_cases
    return export_opensees_package, supported_export_cases


class ExportSafetyTests(unittest.TestCase):
    def test_unicode_snapshot_is_readable_with_windows_text_encodings(self):
        export, _ = export_api()
        data = modal_frame_model()
        data["info"]["name"] = "\u0130stanbul \u2013 \u67f1"
        data["load_cases"][0]["name"] = "Titre\u015fim \u67f1"
        with tempfile.TemporaryDirectory(prefix="opencivil-export-") as folder:
            destination = Path(folder) / "package"
            export(data, destination)
            content = (destination / "model.json").read_bytes()
            for encoding in ("ascii", "cp1252", "cp1254", "utf-8"):
                with self.subTest(encoding=encoding):
                    self.assertEqual(json.loads(content.decode(encoding)), data)

    def test_frozen_app_exports_the_packaged_source_snapshot(self):
        from core.opensees_port.python_export import collect_runtime_source_files, SOURCE_RESOURCE
        export, _ = export_api()
        with tempfile.TemporaryDirectory(prefix="opencivil-frozen-export-") as folder:
            temporary = Path(folder)
            frozen_root = temporary / "frozen"
            resource = frozen_root / SOURCE_RESOURCE
            sources = collect_runtime_source_files(ROOT)
            for source in sources:
                target = resource / source.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.read_bytes())
            license_bytes = (ROOT / "LICENSE").read_bytes()
            (frozen_root / "LICENSE").write_bytes(license_bytes)
            destination = temporary / "package"
            with patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "_MEIPASS", str(frozen_root), create=True):
                manifest = export(frame_model(), destination)
            self.assertEqual((destination / "LICENSE").read_bytes(), license_bytes)
            self.assertEqual(len(manifest["runtime_files"]), len(sources))
            for source in sources:
                copied = destination / "runtime" / source.relative_to(ROOT)
                self.assertEqual(copied.read_bytes(), source.read_bytes())
                relative = copied.relative_to(destination).as_posix()
                self.assertEqual(manifest["runtime_files"][relative],
                                 hashlib.sha256(copied.read_bytes()).hexdigest())

    def test_export_only_packages_sources_without_importing_or_running_opensees(self):
        export, _ = export_api()
        data = frame_model()
        data["info"]["analysis_engine"] = "native"
        original = copy.deepcopy(data)
        source = ROOT / "core" / "opensees_port" / "OS_OP.py"
        before = hashlib.sha256(source.read_bytes()).digest()
        original_import = builtins.__import__

        def no_solver_import(name, *args, **kwargs):
            if name == "openseespy" or name.startswith("openseespy."):
                raise AssertionError("Export must not import or run the solver")
            return original_import(name, *args, **kwargs)

        with tempfile.TemporaryDirectory(prefix="opencivil-export-") as folder:
            destination = Path(folder) / "package"
            with patch("builtins.__import__", side_effect=no_solver_import):
                manifest = export(data, destination, ["Static / offset"])
            self.assertEqual(data, original)
            self.assertEqual(hashlib.sha256(source.read_bytes()).digest(), before)
            self.assertTrue((destination / "run_opensees.py").is_file())
            self.assertEqual([case["name"] for case in manifest["cases"]], ["Static / offset"])
            for name in ("OS_OP.py", "os_nonlinear.py", "os_buckling.py"):
                copied = list(destination.rglob(name))
                self.assertEqual(len(copied), 1)
                self.assertEqual(copied[0].read_bytes(), (source.parent / name).read_bytes())
            self.assertFalse((destination / "results").exists() and any((destination / "results").iterdir()))

    def test_existing_output_is_never_overwritten(self):
        export, _ = export_api()
        with tempfile.TemporaryDirectory(prefix="opencivil-export-") as folder:
            destination = Path(folder) / "package"
            destination.mkdir()
            sentinel = destination / "user-model.txt"
            sentinel.write_text("user content", encoding="utf-8")
            with self.assertRaises((FileExistsError, ValueError)):
                export(frame_model(), destination)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "user content")
            self.assertEqual(list(destination.iterdir()), [sentinel])

    def test_supported_cases_and_invalid_selection(self):
        export, supported = export_api()
        data = frame_model()
        data["load_cases"] += [{"name": "Modes", "type": "Modal", "loads": [], "num_modes": 2},
                               {"name": "Pushover", "type": "Nonlinear Static", "loads": []},
                               {"name": "Stability", "type": "Buckling", "loads": [["Force", 0.5]]},
                               {"name": "RSA", "type": "Response Spectrum", "loads": []}]
        self.assertEqual({c["name"] for c in supported(data)},
                         {"Static / offset", "Modes", "Pushover", "Stability"})
        with tempfile.TemporaryDirectory(prefix="opencivil-export-") as folder:
            for selected in (["Absent"], ["RSA"]):
                destination = Path(folder) / selected[0]
                with self.assertRaises(ValueError):
                    export(data, destination, selected)
                self.assertFalse(destination.exists())

    def test_selected_buckling_preserves_reference_load_and_original_engine(self):
        export, _ = export_api()
        data = buckling_column_model()
        data["info"]["analysis_engine"] = "native"
        data["load_cases"][0]["loads"] = [["Force", 0.5]]
        original = copy.deepcopy(data)
        with tempfile.TemporaryDirectory(prefix="opencivil-export-") as folder:
            destination = Path(folder) / "package"
            manifest = export(data, destination, ["Buckling"])
            self.assertEqual(data, original)
            self.assertEqual(manifest["source_engine"], "native")
            self.assertEqual(manifest["cases"][0]["type"], "Buckling")
            self.assertEqual(manifest["cases"][0]["chain"], [])
            snapshot = json.loads((destination / "model.json").read_text(encoding="utf-8"))
            expected = copy.deepcopy(original)
            expected["info"]["analysis_engine"] = "opensees"
            self.assertEqual(snapshot, expected)
            self.assertIn("runtime/core/opensees_port/os_buckling.py", manifest["runtime_files"])

    def test_invalid_continuation_chain_is_rejected_before_writing(self):
        export, _ = export_api()
        for mode in ("missing", "cycle"):
            data = cyclic_column_model()
            if mode == "missing":
                data["load_cases"][1]["nl_params"]["continue_from_case"] = "Missing"
            else:
                data["load_cases"][0]["nl_params"]["continue_from_case"] = "Cyclic"
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(prefix="opencivil-export-") as folder:
                destination = Path(folder) / "package"
                with self.assertRaises(ValueError):
                    export(data, destination, ["Cyclic"])
                self.assertFalse(destination.exists())


class ExportNumericalParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for name in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
            os.environ[name] = "1"
        try:
            import openseespy.opensees  # noqa: F401
        except ImportError as exc:
            raise unittest.SkipTest("OpenSeesPy is required for numerical parity") from exc

    def assert_results_close(self, expected, actual, path="result"):
        if isinstance(expected, dict):
            self.assertIsInstance(actual, dict, path)
            self.assertEqual(set(expected), set(actual), path)
            for key in expected:
                if key in {"time_elapsed", "history_csv", "engine_log"} or (
                    path in {"result.info.sparse_assembly", "result.info.sparse_solver"}
                    and key.endswith("_seconds")
                ):
                    continue
                self.assert_results_close(expected[key], actual[key], path + "." + str(key))
        elif isinstance(expected, list):
            self.assertIsInstance(actual, list, path)
            self.assertEqual(len(expected), len(actual), path)
            for index, (left, right) in enumerate(zip(expected, actual)):
                self.assert_results_close(left, right, path + "[" + str(index) + "]")
        elif isinstance(expected, float):
            self.assertIsInstance(actual, (int, float), path)
            self.assertTrue(math.isclose(expected, actual, rel_tol=2e-9, abs_tol=1e-9),
                            f"{path}: {expected!r} != {actual!r}")
        else:
            self.assertEqual(expected, actual, path)

    def run_source(self, data, output, case):
        from core.opensees_port.OS_OP import run_opensees_linear_static, run_opensees_nonlinear_static
        from core.units import unit_registry
        unit_registry.set_unit_system(data["info"]["units"])
        kind = next(c["type"] for c in data["load_cases"] if c["name"] == case)
        if kind == "Modal":
            from core.solver.modal.modal_engine import run_modal_analysis
            input_path = output.with_name(output.stem + "_input.mf")
            input_path.write_text(json.dumps(data), encoding="utf-8")
            run_modal_analysis(str(input_path), str(output), case, lambda message, percent: None)
        elif kind == "Buckling":
            from core.opensees_port.os_buckling import run_opensees_buckling
            run_opensees_buckling(copy.deepcopy(data), str(output), case)
        else:
            runner = run_opensees_linear_static if kind == "Linear Static" else run_opensees_nonlinear_static
            runner(copy.deepcopy(data), str(output), case)
        return json.loads(output.read_text(encoding="utf-8"))

    def run_portable(self, package, manifest, case, working_directory, *, explicit_case=False):
        environment = os.environ.copy()
        environment.pop("PYTHONPATH", None)
        environment.pop("PYTHONHOME", None)
        for name in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
            environment[name] = "1"
        output = working_directory / "external results"
        command = [sys.executable, "-I", "-B", str(package / "run_opensees.py"), "--output-dir", str(output)]
        if explicit_case:
            command += ["--case", case]
        try:
            completed = subprocess.run(command, cwd=working_directory, env=environment,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                       encoding="utf-8", errors="replace", timeout=90)
        except subprocess.TimeoutExpired as exc:
            captured = exc.stdout or b""
            if isinstance(captured, bytes):
                captured = captured.decode("utf-8", errors="replace")
            self.fail("Portable runner timed out after 90 seconds. Last output:\n" + captured[-7000:])
        self.assertEqual(completed.returncode, 0, completed.stdout[-7000:])
        entry = next(c for c in manifest["cases"] if c["name"] == case)
        return json.loads((output / entry["result_file"]).read_text(encoding="utf-8"))

    def test_linear_offsets_releases_springs_and_loads_survive_folder_move(self):
        export, _ = export_api()
        for release in (False, True):
            with self.subTest(release=release), tempfile.TemporaryDirectory(prefix="opencivil-parity-") as folder:
                temporary = Path(folder)
                data = frame_model()
                if release:
                    data["elements"][0]["rel_j"][5] = True
                    data["nodes"][1]["restraints"][5] = True
                expected = self.run_source(data, temporary / "source_results.json", "Static / offset")
                self.assertNotEqual(expected["displacements"]["2"][0], 0.0)
                self.assertEqual(len(expected["opensees_forces"]["1"]["segments"]), 2)
                manifest = export(data, temporary / "exported", ["Static / offset"])
                portable = temporary / "portable bundle ü"
                shutil.move(str(temporary / "exported"), portable)
                outside = temporary / "unrelated working directory"
                outside.mkdir()
                actual = self.run_portable(portable, manifest, "Static / offset", outside,
                                           explicit_case=release)
                self.assert_results_close(expected, actual)

    def test_cyclic_fibers_continuation_slip_shear_and_saved_states_match(self):
        export, _ = export_api()
        with tempfile.TemporaryDirectory(prefix="opencivil-parity-") as folder:
            temporary = Path(folder)
            data = cyclic_column_model()
            expected = self.run_source(data, temporary / "source_Cyclic_results.json", "Cyclic")
            self.assertEqual(expected["info"]["failed_steps"], [])
            self.assertEqual(expected["info"]["chain"], ["Axial", "Cyclic"])
            self.assertGreater(expected["info"]["fiber_elements"], 0)
            history = expected["info"]["opensees_history"]["u_m"]
            self.assertTrue(any(u > 0 for u in history) and any(u < 0 for u in history))
            self.assertGreater(len(expected["saved_states"]), 5)
            manifest = export(data, temporary / "package", ["Cyclic"])
            outside = temporary / "unrelated working directory"
            outside.mkdir()
            actual = self.run_portable(temporary / "package", manifest, "Cyclic", outside)
            self.assert_results_close(expected, actual)

    def test_modal_mass_periods_mode_shapes_and_participation_match_app_runner(self):
        export, _ = export_api()
        with tempfile.TemporaryDirectory(prefix="opencivil-parity-") as folder:
            temporary = Path(folder)
            data = modal_frame_model()
            case = "Titre\u015fim \u67f1"
            data["info"]["name"] = "\u0130stanbul \u2013 \u67f1"
            data["load_cases"][0]["name"] = case
            expected = self.run_source(data, temporary / "source_modal_results.json", case)
            self.assertEqual(expected["status"], "SUCCESS")
            self.assertEqual(len(expected["tables"]["periods"]), 2)
            self.assertGreater(expected["total_mass"]["x"], 0.0)
            manifest = export(data, temporary / "package", [case])
            outside = temporary / "unrelated working directory"
            outside.mkdir()
            actual = self.run_portable(temporary / "package", manifest, case, outside)
            self.assert_results_close(expected, actual)

    def test_buckling_factors_and_mode_shapes_survive_portable_folder_move(self):
        export, _ = export_api()
        with tempfile.TemporaryDirectory(prefix="opencivil-buckling-parity-") as folder:
            temporary = Path(folder)
            data = buckling_column_model()
            case = "Buckling \u67f1"
            data["load_cases"][0]["name"] = case
            original = copy.deepcopy(data)
            expected = self.run_source(data, temporary / "source_buckling_results.json", case)
            self.assertEqual(data, original)
            self.assertEqual(expected["status"], "SUCCESS")
            self.assertEqual(expected["info"]["engine"], "opensees")
            factors = expected["tables"]["buckling_factors"]
            self.assertEqual(len(factors), 2)
            euler_factor = (math.pi**2 * data["materials"][0]["E"]
                            * data["sections"][0]["properties"]["I33"] / (4 * 3.0**2 * 100.0))
            self.assertAlmostEqual(factors[0]["lambda"], euler_factor, delta=euler_factor * 0.005)
            self.assertTrue(expected["mode_shapes"])
            manifest = export(data, temporary / "exported", [case])
            portable = temporary / "portable buckling bundle"
            shutil.move(str(temporary / "exported"), portable)
            outside = temporary / "unrelated working directory"
            outside.mkdir()
            actual = self.run_portable(portable, manifest, case, outside, explicit_case=True)
            self.assert_results_close(expected, actual)


if __name__ == "__main__":
    unittest.main()
