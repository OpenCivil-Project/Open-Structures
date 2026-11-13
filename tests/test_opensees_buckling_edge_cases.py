"""Independent orientation, distributed-load and constraint buckling checks."""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from scipy.sparse import csc_matrix, csr_matrix

from core.opensees_port import os_buckling
from core.solver.linear_static.error_definitions import SolverException
from test_opensees_buckling import column_model, independent_columns, euler_factor, E, I_WEAK, LENGTH, WIDTH, DEPTH


class OpenSeesBucklingEdgeCases(unittest.TestCase):
    def solve(self, data):
        before = copy.deepcopy(data)
        with tempfile.TemporaryDirectory(prefix="opencivil-buckling-edge-") as folder:
            output = Path(folder) / "results.json"
            self.assertTrue(os_buckling.run_opensees_buckling(data, str(output), "BUCKLING"))
            result = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(data, before)
        self.assertEqual(result["status"], "SUCCESS")
        self.assertLess(max(result["info"]["eigenpair_residuals"]), 1e-7)
        return result

    @staticmethod
    def factors(result):
        return np.array([row["lambda"] for row in result["tables"]["buckling_factors"]])

    def test_horizontal_and_oblique_cantilevers_keep_the_euler_load(self):
        for direction in ([1., 0., 0.], [0., 1., 0.], [1., 2., 3.]):
            with self.subTest(direction=direction):
                direction = np.asarray(direction)
                direction /= np.linalg.norm(direction)
                data = column_model(segments=12)
                data["nodes"][1].update(zip("xyz", LENGTH * direction))
                data["loads"][0].update(zip(("fx", "fy", "fz"), -direction))
                data["elements"][0]["beta"] = 37.0
                result = self.solve(data)
                self.assertAlmostEqual(self.factors(result)[0] / euler_factor(2.0), 1.0, delta=0.007)
                for shape in result["mode_shapes"].values():
                    self.assertAlmostEqual(np.asarray(shape["61"][:3]) @ direction, 0.0, delta=1e-7)

    def test_all_mixed_reference_patterns_scale_and_insert_the_point_load_node(self):
        data = column_model(segments=8, load=0.7)
        data["materials"][0]["rho"] = 5000.0
        data["load_patterns"] += [
            {"name": "Weight", "type": "DEAD", "sw_mult": 1.0, "auto_lateral": "None"},
            {"name": "Member", "type": "OTHER", "sw_mult": 0.0, "auto_lateral": "None"},
        ]
        data["load_cases"][0]["loads"] = [["Compression", 1.0], ["Weight", 0.75], ["Member", 0.4]]
        data["loads"][0]["fx"] = 0.02
        data["loads"] += [
            {"type": "member_dist", "pattern": "Member", "element_id": 53,
             "coord": "Global", "wx": 0.0, "wy": 0.0, "wz": -0.2,
             "distances": [0.0, 1.0], "magnitudes": [-0.2, -0.2], "is_relative": True},
            {"type": "member_point", "pattern": "Member", "element_id": 53,
             "coord": "Global", "dir": "Z", "force": -0.4,
             "is_rel": True, "dist": 0.37, "l_type": "Force"},
            {"type": "member_dist", "pattern": "Member", "element_id": 53,
             "coord": "Global", "load_direction": "Z",
             "distances": [0.2, 0.8], "magnitudes": [-0.1, -0.3], "is_relative": True},
        ]
        original = self.solve(data)
        doubled = copy.deepcopy(data)
        doubled["load_cases"][0]["loads"] = [[name, 2 * factor] for name, factor in data["load_cases"][0]["loads"]]
        actual = self.solve(doubled)
        np.testing.assert_allclose(self.factors(actual) * 2, self.factors(original), rtol=2e-6)
        self.assertTrue(any(abs(point[2] - 0.37 * LENGTH) < 1e-10
                            for point in original["buckling_mesh"]["nodes"].values()))
        self.assertTrue(any("piecewise" in warning for warning in original["info"]["warnings"]))

    def test_uniform_selfweight_converges_to_the_greenhill_load(self):
        # Fixed/free uniform-column selfweight: w_cr L^3 / EI = 7.837347438943.
        expected = 7.837347438943 * E * I_WEAK / LENGTH**3
        factors = []
        for segments in (8, 24, 48):
            data = column_model(segments=segments)
            data["loads"] = []
            data["materials"][0]["rho"] = 1.0 / (WIDTH * DEPTH)  # 1 N/m selfweight
            data["load_patterns"][0]["sw_mult"] = 1.0
            factors.append(self.factors(self.solve(data))[0])
        self.assertLess(abs(factors[0] / expected - 1), 0.01)
        self.assertLess(abs(factors[-1] / expected - 1), 0.0005)
        self.assertLess(abs(factors[-1] - expected), abs(factors[0] - expected))

    def test_off_axis_rigid_links_reconstruct_rotation_moment_arms(self):
        data = column_model(segments=12)
        offset = np.array([0.25, -0.1, 0.0])
        data["elements"][0]["off_i"] = offset.tolist()
        data["elements"][0]["off_j"] = offset.tolist()
        result = self.solve(data)
        self.assertAlmostEqual(self.factors(result)[0] / euler_factor(2.0), 1.0, delta=0.007)
        mesh = result["buckling_mesh"]
        endpoint = next(tag for tag, point in mesh["nodes"].items()
                        if np.allclose(point, offset + [0.0, 0.0, LENGTH], rtol=0.0, atol=1e-10))
        for key, shape in result["mode_shapes"].items():
            master = np.asarray(shape["61"])
            actual = np.asarray(mesh["mode_shapes"][key][endpoint])
            np.testing.assert_allclose(actual[:3], master[:3] + np.cross(master[3:], offset), atol=2e-9)
            np.testing.assert_allclose(actual[3:], master[3:], atol=2e-9)

    def test_partial_equal_dof_release_keeps_independent_endpoint_rotations(self):
        data = column_model("pinned_pinned", segments=12)
        data["nodes"][0]["restraints"] = [True] * 6
        data["nodes"][1]["restraints"] = [True, True, False, True, True, True]
        data["elements"][0]["rel_i"][4] = True
        data["elements"][0]["rel_j"][4] = True
        result = self.solve(data)
        # Strong-axis pinned/pinned and weak-axis fixed/fixed both give 4*P_Euler,weak.
        pinned = euler_factor(1.0)
        np.testing.assert_allclose(self.factors(result), 4 * pinned, rtol=0.007)
        self.assertGreater(result["info"]["reduced_dofs"], 6 * (12 - 1) + 1)
        for shape in result["mode_shapes"].values():
            np.testing.assert_allclose(np.asarray(shape["17"])[3:], 0.0, atol=1e-9)
            np.testing.assert_allclose(np.asarray(shape["61"])[3:], 0.0, atol=1e-9)

    def test_rotated_local_releases_keep_the_pinned_euler_loads(self):
        data = column_model("pinned_pinned", segments=12)
        data["nodes"][0]["restraints"] = [True] * 6
        data["nodes"][1]["restraints"] = [True, True, False, True, True, True]
        data["elements"][0]["rel_i"][4:6] = [True, True]
        data["elements"][0]["rel_j"][4:6] = [True, True]
        data["elements"][0]["beta"] = 37.0
        result = self.solve(data)
        expected = euler_factor(1.0)
        np.testing.assert_allclose(self.factors(result), [expected, 4 * expected], rtol=0.007)

    def test_reference_above_critical_returns_a_factor_below_one(self):
        result = self.solve(column_model(segments=12, load=1000.0))
        self.assertLess(self.factors(result)[0], 1.0)
        self.assertAlmostEqual(self.factors(result)[0] / euler_factor(2.0, reference_load=1000.0),
                               1.0, delta=0.007)

    def test_buckling_never_requests_a_dense_global_matrix_export(self):
        data = column_model(segments=2)
        with patch.object(os_buckling.ops, "printA", side_effect=AssertionError("Global dense export")), \
                patch.object(csc_matrix, "toarray", side_effect=AssertionError("Dense stiffness conversion")), \
                patch.object(csr_matrix, "toarray", side_effect=AssertionError("Dense stiffness conversion")), \
                patch.object(os_buckling.ops, "system", wraps=os_buckling.ops.system) as system:
            result = self.solve(data)
        self.assertFalse(any(call.args[0] in ("FullGeneral", "BandGeneral") for call in system.call_args_list))
        self.assertAlmostEqual(self.factors(result)[0] / euler_factor(2.0), 1.0, delta=0.007)

    def test_constraints_above_former_physical_limit_remain_sparse(self):
        data = independent_columns(75, segments=8, offsets=True)
        with patch.object(os_buckling.ops, "printA", side_effect=AssertionError("Global dense export")), \
                patch.object(csc_matrix, "toarray", side_effect=AssertionError("Dense stiffness conversion")), \
                patch.object(csr_matrix, "toarray", side_effect=AssertionError("Dense stiffness conversion")):
            result = self.solve(data)
        self.assertGreater(result["info"]["matrix_dofs"], 3000)
        np.testing.assert_allclose(self.factors(result),
                                   [euler_factor(2.0) / 20, euler_factor(2.0) / 10], rtol=0.007)
        self.assertLess(result["info"]["sparse_assembly"]["elastic_nnz"],
                        result["info"]["reduced_dofs"] * 40)


if __name__ == "__main__":
    unittest.main()
