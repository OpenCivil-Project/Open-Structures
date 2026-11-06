"""Native solid-file, backward-compatibility and body-load regressions."""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from core.solver.solid_elements.solid_data_manager import SolidDataManager
from core.solver.solid_elements.solid_assembler import SolidAssembler
from core.solver.solid_elements.solid_main_engine import run_solid_analysis, run_mesh_only
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver
from core.solver.solid_elements.nonlinear_solver import NonlinearConvergenceError


def native_model(material=None):
    corners = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.], [0., 0., 1.]])
    pairs = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
    coords = np.vstack((corners, [(corners[a]+corners[b])/2 for a, b in pairs]))
    # Deliberately unsorted, nonconsecutive native node IDs.
    ids = [71, 4, 82, 16, 33, 29, 90, 11, 51, 62]
    data = {
        "nodes": [{"id": uid, "x": p[0], "y": p[1], "z": p[2],
                   "restraints": [True]*3} for uid, p in zip(ids, coords)],
        "materials": [dict(name="solid", E=1e8, nu=.25, rho=100., **(material or {}))],
        "solid_elements": [{"id": 3, "node_ids": ids, "mat_name": "solid"}],
        "load_patterns": [{"name": "D", "sw_mult": 0.}],
        "load_cases": [{"name": "D", "loads": [["D", 1.]]}], "loads": [],
    }
    return data, coords, ids


class SolidFilePipelineTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)/"native.mf"

    def write(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def read_dm(self):
        dm = SolidDataManager(str(self.path))
        with contextlib.redirect_stdout(io.StringIO()):
            dm.process_all("D")
        return dm

    def test_native_mapping_unsorted_ids_and_no_gmsh(self):
        data, coords, ids = native_model()
        self.write(data)
        dm = self.read_dm()
        np.testing.assert_allclose(dm.elements[0]["coords"], coords)
        self.assertEqual([n["idx"] for n in dm.nodes], list(range(10)))
        self.assertEqual([n["id"] for n in dm.nodes], sorted(ids))
        with patch("core.solver.solid_elements.solid_main_engine._mesh_frame_model") as mesh:
            with contextlib.redirect_stdout(io.StringIO()):
                success, preview = run_mesh_only(str(self.path), "D")
            self.assertTrue(success)
            self.assertEqual(len(preview.elements), 1)
            mesh.assert_not_called()

    def test_native_nonlinear_file_equilibrium_results_and_storage(self):
        data, coords, ids = native_model({"solid_model": "elastic"})
        data["solid_analysis"] = {"nonlinear": True, "load_factors": [.5, 1.]}
        data["solid_prescribed_displacements"] = [
            {"node_id": uid, "ux": .001*p[0], "uy": -.00025*p[1], "uz": -.00025*p[2]}
            for uid, p in zip(ids, coords)]
        self.write(data)
        result_path = Path(self.directory.name)/"result.json"
        with contextlib.redirect_stdout(io.StringIO()):
            outcome = run_solid_analysis(str(self.path), "D", result_path=result_path)
        self.assertEqual(len(outcome), 4)
        success, dm, records, u = outcome
        self.assertTrue(success)
        self.assertTrue(dm.solid_result.converged)
        np.testing.assert_allclose(records[0]["stress"], [[1e5, 0, 0, 0, 0, 0]]*4, atol=2e-10)
        self.assertEqual(len(dm.solid_result.steps), 2)
        np.testing.assert_allclose(dm.solid_result.reactions.reshape(-1, 3).sum(axis=0), 0, atol=1e-10)
        self.assertTrue(result_path.exists())
        saved = json.loads(result_path.read_text(encoding="utf-8"))
        self.assertEqual(len(saved["stress_results"][0]["integration_points"]), 4)
        np.testing.assert_allclose(saved["U_full"], u)

    def test_legacy_material_dict_stays_elastic(self):
        data, _, _ = native_model({"type": "Concrete", "OS_model": "Concrete02"})
        self.write(data)
        with contextlib.redirect_stdout(io.StringIO()):
            success, dm, results, displacement = run_solid_analysis(str(self.path), "D")
        self.assertTrue(success)
        self.assertFalse(hasattr(dm, "solid_solver"))
        np.testing.assert_array_equal(displacement, 0)
        self.assertEqual(len(results[0]["stress"]), 4)

    def test_self_weight_has_one_case_scale_and_is_idempotent(self):
        data, _, _ = native_model()
        data["load_patterns"][0]["sw_mult"] = 3.
        data["load_cases"][0]["loads"] = [["D", 2.]]
        self.write(data)
        dm = self.read_dm()
        force = dm.build_load_vector()
        # rho is force density100; volume1/6; pattern3; case2 =>100 downward.
        self.assertAlmostEqual(force[2::3].sum(), -100., places=11)
        with contextlib.redirect_stdout(io.StringIO()):
            dm._generate_self_weight()
        np.testing.assert_allclose(dm.build_load_vector(), force, atol=0)
        self.assertEqual(len(dm.raw["loads"]), 10)
        assembler = SolidAssembler(dm)
        with contextlib.redirect_stdout(io.StringIO()):
            assembler.assemble_system()
            _, reactions = assembler.solve()
        self.assertAlmostEqual(reactions[2::3].sum(), 100., places=11)

    def test_assembler_rebuild_does_not_double_loads(self):
        data, _, ids = native_model()
        data["loads"] = [{"type": "nodal", "pattern": "D", "node_id": ids[0], "fx": 123.}]
        self.write(data)
        assembler = SolidAssembler(self.read_dm())
        with contextlib.redirect_stdout(io.StringIO()):
            _, first = assembler.assemble_system()
            first = first.copy()
            _, second = assembler.assemble_system()
        np.testing.assert_array_equal(first, second)
        self.assertEqual(second.sum(), 123.)

    def test_failures_return_four_fields_and_no_false_success(self):
        with contextlib.redirect_stdout(io.StringIO()):
            outcome = run_solid_analysis(str(self.path), "D", nonlinear=True)
        self.assertEqual(outcome, (False, None, [], None))
        data, _, _ = native_model({"solid_model": "not_a_3d_model"})
        self.write(data)
        with contextlib.redirect_stdout(io.StringIO()):
            outcome = run_solid_analysis(str(self.path), "D", nonlinear=True)
        self.assertEqual(len(outcome), 4)
        self.assertFalse(outcome[0])
        self.assertIsNone(outcome[3])
        data, _, _ = native_model()
        data['nodes'].append({'id': 999, 'x': 2, 'y': 2, 'z': 2, 'restraints': [False]*3})
        self.write(data)
        with contextlib.redirect_stdout(io.StringIO()):
            outcome = run_solid_analysis(str(self.path), 'D')
        self.assertFalse(outcome[0])
        self.assertIsNone(outcome[3])

    def test_failed_existing_mesh_analysis_clears_stale_results(self):
        data, _, _ = native_model()
        self.write(data)
        dm = self.read_dm()
        with contextlib.redirect_stdout(io.StringIO()):
            success, _, _, _ = run_solid_analysis(str(self.path), 'D', existing_dm=dm, nonlinear=True)
        self.assertTrue(success)
        self.assertIsNotNone(dm.solid_result)
        dm.elements[0]['material']['solid_model'] = 'not_a_3d_model'
        with contextlib.redirect_stdout(io.StringIO()):
            outcome = run_solid_analysis(str(self.path), 'D', existing_dm=dm, nonlinear=True)
        self.assertFalse(outcome[0])
        self.assertIsNone(dm.solid_result)
        self.assertIsNone(dm.solid_solver)

    def test_unloaded_nonlinear_mechanism_is_not_false_convergence(self):
        data, _, _ = native_model()
        for node in data['nodes']:
            node['restraints'] = [False]*3
        self.write(data)
        solver = NonlinearSolidSolver(self.read_dm())
        with self.assertRaises(NonlinearConvergenceError):
            solver.solve(np.zeros(30), load_factors=[1.])
        self.assertIsNone(solver.result)

    def test_invalid_native_connectivity_rejected(self):
        data, _, _ = native_model()
        data["solid_elements"][0]["node_ids"][1] = data["solid_elements"][0]["node_ids"][0]
        self.write(data)
        with self.assertRaisesRegex(ValueError, "distinct"):
            self.read_dm()

    def test_api_rejects_fractional_connectivity_and_stale_geometry(self):
        data, _, _ = native_model()
        self.write(data)
        dm = self.read_dm()
        original = dm.elements[0]['node_indices']
        dm.elements[0]['node_indices'] = [float(value) for value in original]
        dm.elements[0]['node_indices'][0] += .25
        with self.assertRaisesRegex(ValueError, 'integers'):
            NonlinearSolidSolver(dm)
        dm.elements[0]['node_indices'] = original
        dm.elements[0]['coords'][0, 0] += .01
        with self.assertRaisesRegex(ValueError, 'disagree'):
            NonlinearSolidSolver(dm)

    def test_native_j2_yield_alias_survives_file_parser(self):
        data, _, _ = native_model({'solid_model': 'j2', 'yield_stress': 4e6})
        self.write(data)
        solver = NonlinearSolidSolver(self.read_dm())
        self.assertEqual(solver.elements[0].material.fy, 4e6)

    def test_legacy_solid_rigid_link_master_translation(self):
        data, _, _ = native_model()
        data['nodes'][0]['restraints'] = [False]*3
        self.write(data)
        dm = self.read_dm()
        for node in dm.nodes:
            node['restraints'] = [False]*3
        dm.total_dofs += 6
        dm.rigid_links = [{'master_coords': np.zeros(3), 'master_dof_start': 30,
                           'slave_indices': list(range(10)), 'restraints': [True]*6}]
        solver = NonlinearSolidSolver(dm)
        result = solver.solve(np.zeros(36), {30: 1e-6}, [1.])
        self.assertTrue(result.converged)
        np.testing.assert_allclose(result.displacements[:30].reshape(-1, 3),
                                   np.tile([1e-6, 0, 0], (10, 1)), atol=1e-15)
        np.testing.assert_allclose(result.element_results[0]['stress'], 0, atol=1e-6)
        residual = solver.assemble(result.displacements)[1]
        self.assertLess(np.linalg.norm(residual[:30]), 1e-6)

    def test_legacy_cut_force_solve_repetition_is_deterministic(self):
        data, _, _ = native_model()
        self.write(data)
        dm = self.read_dm()
        dm.total_dofs += 6
        dm.rigid_links = [{'master_coords': np.zeros(3), 'master_dof_start': 30,
                           'slave_indices': list(range(10)), 'restraints': [True]*6}]
        master_id = next(n['id'] for n in dm.raw['nodes'] if n['x'] == n['y'] == n['z'] == 0)
        dm.cut_node_forces = {master_id: np.array([123., 0, 0, 0, 0, 0])}
        dm.cut_nodes = set()
        assembler = SolidAssembler(dm)
        with contextlib.redirect_stdout(io.StringIO()):
            assembler.assemble_system()
            _, first = assembler.solve()
            _, second = assembler.solve()
        np.testing.assert_array_equal(first, second)
        self.assertEqual(first[30], -123.)


if __name__ == "__main__":
    unittest.main()
