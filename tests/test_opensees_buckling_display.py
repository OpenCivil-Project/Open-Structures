"""Internal buckling modes remain visible with fixed original member endpoints."""
import ast
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from app.buckling_mesh_display import BucklingDisplayCache, buckling_member_curve, selected_buckling_mode
from post.deflection import get_deflected_shape


ROOT = Path(__file__).resolve().parents[1]
AXES = (np.array([1., 0., 0.]), np.array([0., 1., 0.]), np.array([0., 0., 1.]))


def fixture():
    element = SimpleNamespace(id=7, node_i=SimpleNamespace(id=1), node_j=SimpleNamespace(id=2))
    mode1 = {"1": [0.] * 6, "2": [0.] * 6}
    mode2 = copy.deepcopy(mode1)
    results = {"info": {"type": "Buckling Analysis", "engine": "opensees"},
               "mode_shapes": {"Mode 1": mode1, "Mode 2": mode2}, "displacements": mode2,
               "buckling_mesh": {"nodes": {"1": [0., 0., 0.], "3": [1., 0., 0.], "2": [2., 0., 0.]},
                                  "elements": [{"id": 8, "parent_id": 7, "n1_id": 1, "n2_id": 3},
                                               {"id": 9, "parent_id": 7, "n1_id": 3, "n2_id": 2}],
                                  "mode_shapes": {"Mode 1": {**mode1, "3": [0., 1., 0., 0., 0., 0.]},
                                                  "Mode 2": {**mode2, "3": [0., 0., 1., 0., 0., 0.]}}}}
    return element, results


def method(path, class_name, method_name, namespace):
    source = ROOT / path
    tree = ast.parse(source.read_bytes())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    node = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == method_name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"), namespace)
    return namespace[method_name]


class BucklingMeshDisplayTests(unittest.TestCase):
    def test_mode_only_lookup_does_not_traverse_mesh_geometry(self):
        class UnreadableEdges(list):
            def __iter__(self):
                raise AssertionError("Mode lookup must not inspect member geometry")
        _, results = fixture()
        results["buckling_mesh"]["elements"] = UnreadableEdges()
        self.assertIs(selected_buckling_mode(results), results["buckling_mesh"]["mode_shapes"]["Mode 2"])

    def test_cached_geometry_survives_scale_and_mode_changes_without_changing_results(self):
        element, results = fixture()
        cache = BucklingDisplayCache()
        with patch.object(cache, "_build_geometry", wraps=cache._build_geometry) as build:
            first = buckling_member_curve(results, element, *AXES, scale=.2, cache=cache)
            second = buckling_member_curve(results, element, *AXES, scale=.4, cache=cache)
            np.testing.assert_allclose([point[0][2] for point in second],
                                       2 * np.array([point[0][2] for point in first]))
            results["displacements"] = results["mode_shapes"]["Mode 1"]
            before = json.dumps(results, sort_keys=True)
            third = buckling_member_curve(results, element, *AXES, scale=.4, cache=cache)
            self.assertIs(first.rest_positions, third.rest_positions)
            self.assertAlmostEqual(max(point[0][1] for point in third), .4)
            self.assertEqual(max(point[0][2] for point in third), 0.)
            self.assertEqual(build.call_count, 1)
            self.assertEqual(json.dumps(results, sort_keys=True), before)

    def test_whole_mesh_is_indexed_once_for_many_original_members(self):
        class CountedEdges(list):
            iterations = 0
            def __iter__(self):
                self.iterations += 1
                return super().__iter__()
        edges = CountedEdges()
        nodes, shapes, originals, elements = {}, {}, {}, []
        for number in range(100):
            a, b, middle = str(3 * number + 1), str(3 * number + 2), str(3 * number + 3)
            nodes.update({a: [0., float(number), 0.], middle: [1., float(number), 0.], b: [2., float(number), 0.]})
            originals.update({a: [0.] * 6, b: [0.] * 6})
            shapes.update({a: [0.] * 6, middle: [0., 0., 1., 0., 0., 0.], b: [0.] * 6})
            edges.extend([{"parent_id": number, "n1_id": a, "n2_id": middle},
                          {"parent_id": number, "n1_id": middle, "n2_id": b}])
            elements.append(SimpleNamespace(id=number, node_i=SimpleNamespace(id=a), node_j=SimpleNamespace(id=b)))
        results = {"info": {"type": "Buckling Analysis", "engine": "opensees"},
                   "mode_shapes": {"Mode 1": originals}, "displacements": originals,
                   "buckling_mesh": {"nodes": nodes, "elements": edges, "mode_shapes": {"Mode 1": shapes}}}
        cache = BucklingDisplayCache()
        for element in elements:
            self.assertIsNotNone(buckling_member_curve(results, element, *AXES, cache=cache))
        self.assertEqual(edges.iterations, 1)
        self.assertEqual(len(cache._paths), 100)

    def test_cache_releases_old_result_and_rebuilds_changed_geometry(self):
        element, original = fixture()
        cache = BucklingDisplayCache()
        old = buckling_member_curve(original, element, *AXES, cache=cache)
        newer = copy.deepcopy(original)
        newer["displacements"] = newer["mode_shapes"]["Mode 2"]
        newer["buckling_mesh"]["nodes"]["3"] = [1., .2, 0.]
        new = buckling_member_curve(newer, element, *AXES, cache=cache)
        self.assertIs(cache.results, newer)
        self.assertIsNot(new.rest_positions, old.rest_positions)
        self.assertAlmostEqual(float(new.rest_positions[:, 1].max()), .2)
        cache.prepare({"info": {"type": "Linear Static"}})
        self.assertIsNone(cache.results)
        self.assertFalse(cache._paths)

    def test_vectorized_shape_matches_scalar_hermite_oracle_for_rotated_member(self):
        element, results = fixture()
        axis1 = np.array([1., 2., 3.]); axis1 /= np.linalg.norm(axis1)
        axis2 = np.cross([0., 0., 1.], axis1); axis2 /= np.linalg.norm(axis2)
        axes = (axis1, axis2, np.cross(axis1, axis2))
        p1 = np.array([.4, -.2, 1.1]); p2 = p1 + 2.7 * axis1
        ui = [.1, -.04, .03, .01, -.02, .03]
        uj = [-.02, .07, -.01, -.04, .05, .02]
        results["buckling_mesh"] = {"nodes": {"1": p1.tolist(), "2": p2.tolist()},
                                    "elements": [{"parent_id": 7, "n1_id": "1", "n2_id": "2"}],
                                    "mode_shapes": {"Mode 2": {"1": ui, "2": uj}}}
        actual = buckling_member_curve(results, element, *axes, scale=.7, num_points=31)
        expected = get_deflected_shape(p1, p2, ui, uj, *axes, scale=.7, num_points=31)
        for got, want in zip(actual, expected):
            np.testing.assert_allclose(got[0], want[0], atol=1e-14)
            np.testing.assert_allclose(got[1], want[1], atol=1e-14)
            self.assertAlmostEqual(got[2], want[2], places=14)

    def test_fixed_fixed_internal_shape_and_degenerate_mode_selection(self):
        element, results = fixture()
        original = copy.deepcopy(results)
        self.assertIs(selected_buckling_mode(results), results["buckling_mesh"]["mode_shapes"]["Mode 2"])
        curve = buckling_member_curve(results, element, *AXES, scale=.4)
        points = np.array([item[0] for item in curve])
        np.testing.assert_allclose(points[[0, -1]], [[0., 0., 0.], [2., 0., 0.]])
        self.assertAlmostEqual(float(points[:, 2].max()), .4)
        self.assertEqual(float(points[:, 1].max()), 0.)
        self.assertEqual(results, original)

    def test_rigid_offset_and_coincident_release_path_is_retained_during_animation(self):
        element, results = fixture()
        mesh = results["buckling_mesh"]
        mesh["nodes"] = {"1": [0., 0., 0.], "a": [.1, .2, 0.], "r": [.1, .2, 0.],
                         "b": [1.9, .2, 0.], "2": [2., 0., 0.]}
        mesh["elements"] = [
            {"id": "rigid-i:7", "parent_id": 7, "n1_id": "1", "n2_id": "a"},
            {"id": "release:7", "parent_id": 7, "n1_id": "a", "n2_id": "r"},
            {"id": 8, "parent_id": 7, "n1_id": "r", "n2_id": "b"},
            {"id": "rigid-j:7", "parent_id": 7, "n1_id": "b", "n2_id": "2"}]
        mesh["mode_shapes"]["Mode 2"] = {key: [0.] * 6 for key in mesh["nodes"]}
        curve = buckling_member_curve(results, element, *AXES, scale=0.)
        points = np.array([item[0] for item in curve])
        np.testing.assert_allclose(points, curve.rest_positions, atol=1e-14)
        self.assertAlmostEqual(float(points[:, 1].max()), .2)
        np.testing.assert_allclose(points[[0, -1]], [[0., 0., 0.], [2., 0., 0.]])

    def test_canvas_uses_internal_shape_and_preserves_normal_static_interpolation(self):
        draw_curve = method("app/canvas.py", "MCanvas3D", "_get_frame_deflected_shape",
                            {"get_deflected_shape": get_deflected_shape})
        element, results = fixture()
        host = SimpleNamespace(current_model=SimpleNamespace(results=results))
        args = ([0., 0., 0.], [2., 0., 0.], [0.] * 6, [0.] * 6, *AXES)
        curve = draw_curve(host, element, *args)
        self.assertAlmostEqual(max(item[0][2] for item in curve), 1.)
        host.current_model.results = {"info": {"type": "Linear Static", "engine": "opensees"}}
        actual = draw_curve(host, element, *args, scale=3.)
        expected = get_deflected_shape(*args, scale=3.)
        for got, want in zip(actual, expected):
            np.testing.assert_array_equal(got[0], want[0])
            np.testing.assert_array_equal(got[1], want[1])
            self.assertEqual(got[2], want[2])

    def test_released_rotation_does_not_bend_the_adjacent_rigid_arm(self):
        element, results = fixture()
        mesh = results["buckling_mesh"]
        mesh["nodes"] = {"1": [0., 0., 0.], "a": [.1, .2, 0.], "r": [.1, .2, 0.],
                         "2": [2., 0., 0.]}
        mesh["elements"] = [
            {"id": "rigid-i:7", "parent_id": 7, "n1_id": "1", "n2_id": "a"},
            {"id": "release:7", "parent_id": 7, "n1_id": "a", "n2_id": "r"},
            {"id": 8, "parent_id": 7, "n1_id": "r", "n2_id": "2"}]
        mesh["mode_shapes"]["Mode 2"] = {
            "1": [0., 0., 0., 0., 0., .2],
            "a": [-.04, .02, 0., 0., 0., .2],
            "r": [-.04, .02, 0., 0., 0., 1.5],
            "2": [0.] * 6}
        curve = buckling_member_curve(results, element, *AXES)
        rest = curve.rest_positions
        on_arm = (rest[:, 0] <= .1) & (rest[:, 1] <= .2)
        expected = rest[on_arm] + np.cross([0., 0., .2], rest[on_arm])
        np.testing.assert_allclose(np.array([item[0] for item in curve])[on_arm], expected, atol=1e-13)

    def test_auto_scale_uses_mesh_vectors_for_fixed_fixed_selected_mode(self):
        switch = method("app/main.py", "MainWindow", "switch_modal_view", {})
        _, results = fixture()
        class ScaleReached(Exception):
            pass
        scale = Mock(side_effect=ScaleReached)
        host = SimpleNamespace(model=SimpleNamespace(results=results), canvas=SimpleNamespace(),
                               canvas2=SimpleNamespace(), status=Mock(),
                               _teardown_ltha_playback=Mock(), _compute_auto_scale=scale)
        with self.assertRaises(ScaleReached):
            switch(host, "Mode 2")
        self.assertIs(scale.call_args.args[0], results["buckling_mesh"]["mode_shapes"]["Mode 2"])

    def test_buckling_summary_uses_internal_maxima_and_keeps_native_summary(self):
        source = ROOT / "app/dialogs/analysis_results_dialog.py"
        tree = ast.parse(source.read_bytes())
        dialog = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "AnalysisResultsDialog")
        rebuild = next(n for n in dialog.body if isinstance(n, ast.FunctionDef) and n.name == "rebuild_tabs")
        block = next(n for n in rebuild.body if isinstance(n, ast.If)
                     and any(isinstance(child, ast.Name) and child.id == "shape_summary_data" for child in ast.walk(n)))
        _, results = fixture()
        results["tables"] = {"buckling_factors": [{"mode": 1, "lambda": 100.}, {"mode": 2, "lambda": 200.}]}
        host = SimpleNamespace(results=results, tabs=Mock(), create_table=Mock())
        exec(compile(ast.Module(body=[block], type_ignores=[]), str(source), "exec"), {"self": host})
        summary = host.create_table.call_args.args[1]
        self.assertEqual([(row["u1"], row["u2"], row["u3"], row["dom"]) for row in summary],
                         [(0., 1., 0., "U2"), (0., 0., 1., "U3")])
        results["info"]["engine"] = "native"
        exec(compile(ast.Module(body=[block], type_ignores=[]), str(source), "exec"), {"self": host})
        summary = host.create_table.call_args.args[1]
        self.assertEqual([(row["u1"], row["u2"], row["u3"]) for row in summary], [(0., 0., 0.)] * 2)


if __name__ == "__main__":
    unittest.main()
