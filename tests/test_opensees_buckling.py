"""Independent elastic buckling mechanics and OpenSees domain-contract checks.

Fixtures are deliberately synthetic and use SI values.  Euler reference loads
come from continuum column theory, rather than another implementation's matrices.
"""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from scipy.sparse import csc_matrix, csr_matrix, issparse

ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT, ROOT / "core" / "solver" / "linear_static"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from core.solver.linear_static.error_definitions import SolverException


E = 200e9
LENGTH = 3.0
WIDTH, DEPTH = 0.01, 0.02
I_WEAK = DEPTH * WIDTH**3 / 12.0
I_STRONG = WIDTH * DEPTH**3 / 12.0


def euler_factor(effective_length_factor, inertia=I_WEAK, reference_load=1.0, length=LENGTH):
    return math.pi**2 * E * inertia / (effective_length_factor * length)**2 / reference_load


def column_model(support="fixed_free", *, segments=8, load=1.0, ids=(17, 61)):
    """A slender vertical column with an axially free loaded end."""
    if support == "fixed_free":
        bottom, top = [True] * 6, [False] * 6
    elif support == "pinned_pinned":
        bottom = [True, True, True, False, False, True]
        top = [True, True, False, False, False, True]
    elif support == "fixed_fixed":
        bottom = [True] * 6
        top = [True, True, False, True, True, True]
    else:
        raise ValueError(support)
    return {
        "info": {"name": "Synthetic elastic buckling column", "analysis_engine": "opensees",
                 "units": "N, m, C", "active_dofs": [True] * 6},
        "materials": [{"name": "Elastic", "type": "steel", "E": E, "G": E / 2.6,
                       "nu": 0.3, "rho": 0.0, "fy": 355e6, "fu": 510e6}],
        "sections": [{"name": "Rectangle", "mat_name": "Elastic", "type": "rectangular",
                      "b": WIDTH, "h": DEPTH,
                      "properties": {"A": WIDTH * DEPTH, "J": 4.57e-9,
                                     "I22": I_STRONG, "I33": I_WEAK,
                                     "As2": WIDTH * DEPTH * 5 / 6,
                                     "As3": WIDTH * DEPTH * 5 / 6,
                                     "theta_p": 0.0}, "modifiers": {}}],
        "nodes": [{"id": ids[0], "x": 0.0, "y": 0.0, "z": 0.0, "restraints": bottom},
                  {"id": ids[1], "x": 0.0, "y": 0.0, "z": LENGTH, "restraints": top}],
        "elements": [{"id": 53, "n1_id": ids[0], "n2_id": ids[1], "sec_name": "Rectangle",
                      "beta": 0.0, "rel_i": [False] * 6, "rel_j": [False] * 6,
                      "off_i": [0.0] * 3, "off_j": [0.0] * 3,
                      "end_off_i": 0.0, "end_off_j": 0.0, "rz_factor": 0.0}],
        "load_patterns": [{"name": "Compression", "type": "OTHER", "sw_mult": 0.0,
                           "auto_lateral": "None"}],
        "load_cases": [{"name": "BUCKLING", "type": "Buckling", "num_modes": 2,
                        "eigen_tol": 1e-9, "buckling_segments": segments,
                        "loads": [["Compression", 1.0]]}],
        "loads": [{"type": "nodal", "pattern": "Compression", "node_id": ids[1],
                   "fx": 0.0, "fy": 0.0, "fz": -load,
                   "mx": 0.0, "my": 0.0, "mz": 0.0}],
    }


def add_parallel_column(data, *, offset=1.0, load=1.0, ids=(103, 909)):
    """An independent copy; connecting top nodes by a diaphragm is optional."""
    extra = column_model(load=load, ids=ids)
    for node in extra["nodes"]:
        node["x"] = offset
    extra["elements"][0]["id"] = 409
    data["nodes"].extend(extra["nodes"])
    data["elements"].extend(extra["elements"])
    data["loads"].extend(extra["loads"])


def independent_columns(number, *, segments=8, offsets=False):
    """Distinct loaded columns with well-separated leading critical factors."""
    data = column_model(segments=segments)
    data["nodes"], data["elements"], data["loads"] = [], [], []
    for i in range(number):
        load = 1.0 + i * 0.001
        if i == number - 2:
            load = 10.0
        if i == number - 1:
            load = 20.0
        column = column_model(segments=segments, load=load, ids=(2 * i + 1, 2 * i + 2))
        for node in column["nodes"]:
            node["x"] = 0.25 * i
        element = column["elements"][0]
        element["id"] = i + 1
        if offsets:
            element["off_i"] = element["off_j"] = [0.1, 0.0, 0.0]
        data["nodes"].extend(column["nodes"])
        data["elements"].extend(column["elements"])
        data["loads"].extend(column["loads"])
    return data


class OpenSeesBucklingMechanicsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from core.opensees_port.os_buckling import run_opensees_buckling
        cls.run_buckling = staticmethod(run_opensees_buckling)

    def solve(self, data):
        before = copy.deepcopy(data)
        with tempfile.TemporaryDirectory(prefix="opencivil-buckling-") as folder:
            output = Path(folder) / "column_results.json"
            self.assertTrue(self.run_buckling(data, str(output), "BUCKLING"))
            result = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(data, before, "Buckling subdivision must preserve the caller's model")
        self.assertEqual(result["status"], "SUCCESS")
        self.assertEqual(result["info"]["type"], "Buckling Analysis")
        self.assertEqual(result["info"]["engine"], "opensees")
        factors = result["tables"]["buckling_factors"]
        self.assertGreater(len(factors), 0, "An empty spectrum must not be reported as success")
        self.assertEqual([row["mode"] for row in factors], list(range(1, len(factors) + 1)))
        self.assertEqual([row["lambda"] for row in factors], sorted(row["lambda"] for row in factors))
        for row in factors:
            self.assertTrue(math.isfinite(row["lambda"]) and row["lambda"] > 0.0)
        ids = {str(node["id"]) for node in data["nodes"]}
        self.assertEqual(set(result["mode_shapes"]), {f"Mode {i + 1}" for i in range(len(factors))})
        for shape in result["mode_shapes"].values():
            self.assertEqual(set(shape), ids)
            for vector in shape.values():
                self.assertEqual(len(vector), 6)
                self.assertTrue(np.isfinite(vector).all())
        residuals = result["info"]["eigenpair_residuals"]
        self.assertEqual(len(residuals), len(factors))
        self.assertLess(max(residuals), 1e-7)
        return result

    @staticmethod
    def factors(result):
        return [row["lambda"] for row in result["tables"]["buckling_factors"]]

    def assert_euler(self, actual, expected, relative=0.007):
        self.assertAlmostEqual(actual / expected, 1.0, delta=relative)

    def test_euler_support_conditions_and_two_bending_planes(self):
        for support, k in (("pinned_pinned", 1.0), ("fixed_free", 2.0), ("fixed_fixed", 0.5)):
            with self.subTest(support=support):
                data = column_model(support, segments=12)
                # Fixed/fixed's second weak-axis mode precedes its first strong-axis mode.
                if support == "fixed_fixed":
                    data["load_cases"][0]["num_modes"] = 4
                factors = self.factors(self.solve(data))
                self.assertEqual(len(factors), data["load_cases"][0]["num_modes"])
                self.assert_euler(factors[0], euler_factor(k))
                strong = euler_factor(k, I_STRONG)
                self.assertLess(min(abs(factor / strong - 1) for factor in factors), 0.007)

    def test_cantilever_first_modes_buckle_in_orthogonal_bending_planes(self):
        result = self.solve(column_model(segments=12))
        vectors = [np.asarray(result["mode_shapes"][f"Mode {i}"]["61"][:2]) for i in (1, 2)]
        for vector in vectors:
            self.assertGreater(np.linalg.norm(vector), 0.1)
        cosine = float(vectors[0] @ vectors[1]) / (np.linalg.norm(vectors[0]) * np.linalg.norm(vectors[1]))
        self.assertLess(abs(cosine), 1e-7)

    def test_section_rotation_preserves_factors_and_rotates_the_buckling_plane(self):
        original = self.solve(column_model(segments=12))
        rotated = column_model(segments=12)
        rotated["elements"][0]["beta"] = 37.0
        result = self.solve(rotated)
        np.testing.assert_allclose(self.factors(result), self.factors(original), rtol=2e-6)
        before = np.asarray(original["mode_shapes"]["Mode 1"]["61"][:2])
        after = np.asarray(result["mode_shapes"]["Mode 1"]["61"][:2])
        cosine = abs(float(before @ after)) / (np.linalg.norm(before) * np.linalg.norm(after))
        self.assertAlmostEqual(cosine, math.cos(math.radians(37)), delta=1e-6)

    def test_fixed_end_column_preserves_nonzero_internal_modes_for_drawing(self):
        data = column_model("fixed_fixed", segments=12)
        result = self.solve(data)
        for vector in result["mode_shapes"]["Mode 1"].values():
            np.testing.assert_allclose(vector, 0.0, atol=1e-8)
        mesh = result["buckling_mesh"]
        self.assertGreater(len(mesh["nodes"]), len(data["nodes"]))
        self.assertEqual(set(mesh["mode_shapes"]), set(result["mode_shapes"]))
        for element in mesh["elements"]:
            self.assertIn(str(element["n1_id"]), mesh["nodes"])
            self.assertIn(str(element["n2_id"]), mesh["nodes"])
            self.assertEqual(element["parent_id"], 53)
        shape = mesh["mode_shapes"]["Mode 1"]
        self.assertEqual(set(shape), set(mesh["nodes"]))
        self.assertAlmostEqual(max(abs(v) for vector in shape.values() for v in vector[:3]),
                               1.0, delta=1e-10)

    def test_subdivision_converges_to_euler_without_changing_original_model(self):
        coarse = self.factors(self.solve(column_model(segments=1)))[0]
        medium = self.factors(self.solve(column_model(segments=4)))[0]
        fine = self.factors(self.solve(column_model(segments=12)))[0]
        expected = euler_factor(2.0)
        self.assertLess(abs(fine - expected), abs(coarse - expected))
        self.assertLessEqual(abs(fine - expected), abs(medium - expected) + 0.0002 * expected)
        self.assert_euler(fine, expected, relative=0.003)

    def test_mode_request_above_former_limit_returns_available_modes_with_warning(self):
        data = column_model(segments=1)
        data["load_cases"][0]["num_modes"] = 2001
        result = self.solve(data)
        self.assertEqual(result["info"]["requested_modes"], 2001)
        self.assertGreater(result["info"]["returned_modes"], 0)
        self.assertLess(result["info"]["returned_modes"], 2001)
        self.assertTrue(any("requested" in warning.lower() for warning in result["info"]["warnings"]))

    def test_proportional_load_factors_and_duplicate_pattern_factors(self):
        original = self.solve(column_model())
        scaled = column_model()
        scaled["load_cases"][0]["loads"] = [["Compression", 4.0]]
        doubled = column_model()
        doubled["load_cases"][0]["loads"] = [["Compression", 0.75], ["Compression", 1.25]]
        scaled_result = self.solve(scaled)
        doubled_result = self.solve(doubled)
        np.testing.assert_allclose(np.asarray(self.factors(scaled_result)) * 4,
                                   self.factors(original), rtol=2e-6)
        np.testing.assert_allclose(np.asarray(self.factors(doubled_result)) * 2,
                                   self.factors(original), rtol=2e-6)

    def test_bending_axes_are_independent_and_inactive_dofs_remain_zero(self):
        data = column_model(ids=(801, 3))
        data["info"]["active_dofs"] = [True, False, True, False, True, False]
        result = self.solve(data)
        first = self.factors(result)[0]
        # A rectangular section's two bending inertias differ by a factor of four.
        self.assertLess(min(abs(first / euler_factor(2.0) - 1),
                            abs(first / euler_factor(2.0, I_STRONG) - 1)), 0.007)
        for shape in result["mode_shapes"].values():
            for vector in shape.values():
                np.testing.assert_allclose(np.asarray(vector)[[1, 3, 5]], 0.0, atol=1e-10)

    def test_compression_and_tension_members_keep_their_geometric_signs(self):
        data = column_model()
        add_parallel_column(data, load=-1.0)
        result = self.solve(data)
        self.assert_euler(self.factors(result)[0], euler_factor(2.0))
        for shape in result["mode_shapes"].values():
            np.testing.assert_allclose(shape["909"], 0.0, atol=1e-7)

    def test_lateral_support_springs_increase_the_critical_load(self):
        data = column_model()
        spring = np.zeros((6, 6))
        spring[0, 0] = spring[1, 1] = 1e5
        data["nodes"][1]["spring_matrix"] = spring.tolist()
        first = self.factors(self.solve(data))[0]
        fixed_pinned_limit = 4.493409457909064**2 * E * I_WEAK / LENGTH**2
        self.assertGreater(first, euler_factor(2.0) * 5)
        self.assertLess(first, fixed_pinned_limit * 1.015)

    def test_member_end_release_recovers_pinned_column_limit(self):
        data = column_model("pinned_pinned", segments=12)
        data["nodes"][0]["restraints"] = [True] * 6
        data["nodes"][1]["restraints"] = [True, True, False, True, True, True]
        data["elements"][0]["rel_i"][4:6] = [True, True]
        data["elements"][0]["rel_j"][4:6] = [True, True]
        result = self.solve(data)
        self.assert_euler(self.factors(result)[0], euler_factor(1.0))
        self.assert_euler(self.factors(result)[1], euler_factor(1.0, I_STRONG))

    def test_release_matrix_extraction_preserves_reference_displacements_and_forces(self):
        from core.opensees_port import os_buckling as backend
        data = column_model("pinned_pinned", segments=12)
        data["nodes"][0]["restraints"] = [True] * 6
        data["nodes"][1]["restraints"] = [True, True, False, True, True, True]
        data["elements"][0]["rel_i"][4:6] = [True, True]
        data["elements"][0]["rel_j"][4:6] = [True, True]
        original = backend._stiffness_pair
        captured = []

        def capture(*args, **kwargs):
            tags = list(backend.ops.getNodeTags())
            elements = list(backend.ops.getEleTags())
            clock = backend.ops.getTime()
            nodes = {tag: list(backend.ops.nodeDisp(tag)) for tag in tags}
            forces = {tag: list(backend.ops.eleResponse(tag, "localForce")) for tag in elements}
            matrices = original(*args, **kwargs)
            self.assertEqual(clock, backend.ops.getTime())
            for tag in tags:
                np.testing.assert_array_equal(backend.ops.nodeDisp(tag), nodes[tag])
            for tag in elements:
                np.testing.assert_array_equal(backend.ops.eleResponse(tag, "localForce"), forces[tag])
            self.assertTrue(issparse(matrices[0]))
            self.assertTrue(issparse(matrices[1]))
            captured.append(True)
            return matrices

        with patch.object(backend, "_stiffness_pair", new=capture):
            result = self.solve(data)
        self.assertTrue(captured)
        self.assert_euler(self.factors(result)[0], euler_factor(1.0))

    def test_fixed_rigid_base_offset_uses_flexible_length(self):
        for offset_kind in ("joint", "rigid_end"):
            with self.subTest(offset=offset_kind):
                data = column_model(segments=12)
                if offset_kind == "joint":
                    data["elements"][0]["off_i"] = [0.0, 0.0, 0.3]
                else:
                    data["elements"][0]["end_off_i"] = 0.3
                    data["elements"][0]["rz_factor"] = 1.0
                first = self.factors(self.solve(data))[0]
                self.assert_euler(first, euler_factor(2.0, length=2.7))

    def test_rigid_diaphragm_modes_satisfy_exact_slave_kinematics(self):
        for axis, permutation in (("X", [2, 0, 1]), ("Y", [1, 2, 0]), ("Z", [0, 1, 2])):
            with self.subTest(axis=axis):
                data = column_model()
                add_parallel_column(data)
                # Rotate the whole column pair and loads; its Euler factors are invariant.
                for node in data["nodes"]:
                    coordinates = [node[key] for key in "xyz"]
                    for k, key in enumerate("xyz"):
                        node[key] = coordinates[permutation[k]]
                for load in data["loads"]:
                    force = [load[key] for key in ("fx", "fy", "fz")]
                    for k, key in enumerate(("fx", "fy", "fz")):
                        load[key] = force[permutation[k]]
                data["constraints"] = [{"name": "Floor", "axis": axis}]
                data["nodes"][1]["diaphragm"] = "Floor"
                data["nodes"][3]["diaphragm"] = "Floor"
                result = self.solve(data)
                self.assert_euler(self.factors(result)[0], euler_factor(2.0))
                axis_index = "XYZ".index(axis)
                offset = np.array([data["nodes"][3][key] - data["nodes"][1][key] for key in "xyz"])
                perpendicular = [k for k in range(3) if k != axis_index]
                for shape in result["mode_shapes"].values():
                    master, slave = np.asarray(shape["61"]), np.asarray(shape["909"])
                    omega = np.zeros(3)
                    omega[axis_index] = master[axis_index + 3]
                    expected = master[:3] + np.cross(omega, offset)
                    np.testing.assert_allclose(slave[perpendicular], expected[perpendicular], atol=2e-9)
                    self.assertAlmostEqual(slave[axis_index + 3], master[axis_index + 3], delta=2e-9)


class OpenSeesBucklingInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from core.opensees_port.os_buckling import run_opensees_buckling
        cls.run_buckling = staticmethod(run_opensees_buckling)

    def assert_rejected(self, data, message_pattern=None, before_analysis=False):
        before = copy.deepcopy(data)
        with tempfile.TemporaryDirectory(prefix="opencivil-buckling-reject-") as folder:
            output = Path(folder) / "invalid_results.json"
            import openseespy.opensees as ops
            with patch.object(ops, "analyze", wraps=ops.analyze) as analyze:
                with self.assertRaises(SolverException) as caught:
                    self.run_buckling(data, str(output), "BUCKLING")
                if before_analysis:
                    analyze.assert_not_called()
            if message_pattern is not None:
                self.assertRegex(str(caught.exception).lower(), message_pattern)
            if output.exists():
                self.assertNotEqual(json.loads(output.read_text())["status"], "SUCCESS")
        self.assertEqual(data, before)

    def test_zero_axial_geometric_stiffness_and_tension_have_no_positive_buckling_result(self):
        for kind in ("zero", "lateral", "tension"):
            with self.subTest(kind=kind):
                data = column_model(load=0.0)
                if kind == "lateral":
                    data["loads"][0]["fx"] = 1.0
                elif kind == "tension":
                    data["loads"][0]["fz"] = 1.0
                self.assert_rejected(data, "geometric|compress|positive|buckling")

    def test_an_unrestrained_elastic_mechanism_is_explicitly_rejected(self):
        data = column_model()
        data["nodes"][0]["restraints"] = [False] * 6
        self.assert_rejected(data, "mechanism|unstable|singular|positive|restrain")

    def test_unsupported_structural_objects_are_rejected_before_solving(self):
        for key in ("cables", "area_elements", "links"):
            with self.subTest(key=key):
                data = column_model()
                data[key] = [{"id": 71}]
                self.assert_rejected(data, "unsupported|cable|area|shell|link", before_analysis=True)

    def test_active_automatic_lateral_loads_are_rejected_before_solving(self):
        data = column_model()
        data["load_patterns"][0]["auto_lateral"] = "ASCE 7-16"
        data["load_patterns"][0]["seismic_data"] = {"direction": "X"}
        self.assert_rejected(data, "automatic|lateral|seismic|unsupported", before_analysis=True)

    def test_above_former_equation_limit_solves_without_dense_stiffness_export(self):
        from core.opensees_port import os_buckling as backend
        data = independent_columns(50, segments=8)
        with tempfile.TemporaryDirectory(prefix="opencivil-buckling-above-limit-") as folder:
            output = Path(folder) / "results.json"
            with patch.object(backend.ops, "printA", side_effect=AssertionError("Global dense export")), \
                    patch.object(csc_matrix, "toarray", side_effect=AssertionError("Dense stiffness conversion")), \
                    patch.object(csr_matrix, "toarray", side_effect=AssertionError("Dense stiffness conversion")):
                self.assertTrue(self.run_buckling(data, str(output), "BUCKLING"))
            result = json.loads(output.read_text())
        self.assertGreater(result["info"]["reduced_dofs"], 2000)
        factors = [row["lambda"] for row in result["tables"]["buckling_factors"]]
        np.testing.assert_allclose(factors, [euler_factor(2.0) / 20, euler_factor(2.0) / 10], rtol=0.007)
        self.assertLess(result["info"]["sparse_assembly"]["elastic_nnz"],
                        result["info"]["reduced_dofs"] * 30)

    def test_bad_active_load_and_duplicate_identity_maps_are_rejected(self):
        for kind in ("unknown_nodal", "unknown_member", "duplicate_node", "duplicate_member",
                     "unknown_connectivity"):
            with self.subTest(kind=kind):
                data = column_model()
                if kind == "unknown_nodal":
                    data["loads"][0]["node_id"] = 10001
                elif kind == "unknown_member":
                    data["loads"] = [{"type": "member_point", "pattern": "Compression", "element_id": 10001}]
                elif kind == "duplicate_node":
                    data["nodes"].append(copy.deepcopy(data["nodes"][0]))
                elif kind == "duplicate_member":
                    data["elements"].append(copy.deepcopy(data["elements"][0]))
                else:
                    data["elements"][0]["n2_id"] = 10001
                self.assert_rejected(data, before_analysis=True)

    def test_malformed_coordinates_flags_and_springs_raise_diagnosed_errors(self):
        for kind in ("coordinate", "active_dofs", "restraints", "spring_size", "spring_value"):
            with self.subTest(kind=kind):
                data = column_model()
                if kind == "coordinate":
                    data["nodes"][1]["z"] = float("nan")
                elif kind == "active_dofs":
                    data["info"]["active_dofs"] = [True] * 5
                elif kind == "restraints":
                    data["nodes"][0]["restraints"] = [True] * 5
                elif kind == "spring_size":
                    data["nodes"][1]["spring_matrix"] = np.eye(5).tolist()
                else:
                    spring = np.eye(6)
                    spring[0, 0] = float("inf")
                    data["nodes"][1]["spring_matrix"] = spring.tolist()
                self.assert_rejected(data, before_analysis=True)

    def test_invalid_case_and_reference_pattern_entries_raise_diagnosed_errors(self):
        for kind in ("case_type", "duplicate_case", "missing_pattern", "infinite_factor", "malformed_entry"):
            with self.subTest(kind=kind):
                data = column_model()
                if kind == "case_type":
                    data["load_cases"][0]["type"] = "Modal"
                elif kind == "duplicate_case":
                    data["load_cases"].append(copy.deepcopy(data["load_cases"][0]))
                elif kind == "missing_pattern":
                    data["load_cases"][0]["loads"] = [["Missing", 1.0]]
                elif kind == "infinite_factor":
                    data["load_cases"][0]["loads"] = [["Compression", float("inf")]]
                else:
                    data["load_cases"][0]["loads"] = [None]
                self.assert_rejected(data, before_analysis=True)

    def test_invalid_mode_count_tolerance_and_subdivision_are_rejected_before_solving(self):
        for key, value in (("num_modes", 0), ("num_modes", -1), ("eigen_tol", 0.0),
                           ("eigen_tol", float("nan")), ("buckling_segments", 0)):
            with self.subTest(key=key, value=value):
                data = column_model()
                data["load_cases"][0][key] = value
                self.assert_rejected(data, before_analysis=True)


if __name__ == "__main__":
    unittest.main()
