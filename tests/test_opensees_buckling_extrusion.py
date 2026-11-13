"""Exercise actual solid geometry and mode replacement without an OpenGL window."""
import ast
import copy
import json
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from app.buckling_mesh_display import BucklingDisplayCache
from app.graphic.ltha_renderer import VectorizedLTHAEngine
from post.deflection import get_deflected_shape
from tests.test_opensees_buckling_display import AXES, ROOT, fixture


class Buffers:
    is_initialized = True

    def __init__(self):
        self.line_vertex_count = 0

    def allocate_ltha_buffers(self, lines, faces):
        pass

    def upload_extruded_geometry(self, vertices, colors, faces, displacements=None, **kwargs):
        self.vertices = np.asarray(vertices).copy()
        self.colors = np.asarray(colors).copy()
        self.faces = np.asarray(faces).copy()
        self.delta = None if displacements is None else np.asarray(displacements).copy()

    def upload_line_geometry(self, vertices, colors, displacements=None):
        self.lines = np.asarray(vertices).copy()
        self.line_vertex_count = len(self.lines)

    def ext_buffer_matches(self, count):
        return len(self.vertices) == count

    def fast_update_extruded(self, vertices, colors):
        self.vertices = np.asarray(vertices).reshape(-1, 3).copy()
        self.colors = np.asarray(colors).reshape(-1, 4).copy()

    def fast_update_lines(self, vertices, colors):
        self.lines = np.asarray(vertices).reshape(-1, 3).copy()


def canvas(model):
    source = ROOT / "app/canvas.py"
    tree = ast.parse(source.read_bytes())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MCanvas3D")
    names = {"_static_gpu_build", "_static_gpu_show", "_frames_sig", "_build_ltha_extruded_metadata",
             "_build_ltha_extruded_metadata_vec", "_build_ltha_extruded_frame", "invalidate_deflection_cache",
             "_get_frame_deflected_shape", "_calculate_frame_geometry", "_add_loft_to_arrays",
             "_build_animated_extruded_vbo"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef)
             and n.name in {"vec_rest_axes", "vec_extruded_metadata"}]
    nodes += [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in names]
    from core.properties import CircularSection, RectangularSection, TrapezoidalSection
    ns = {"np": np, "VectorizedLTHAEngine": VectorizedLTHAEngine,
          "get_deflected_shape": get_deflected_shape, "RectangularSection": RectangularSection,
          "CircularSection": CircularSection, "TrapezoidalSection": TrapezoidalSection}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), ns)
    host = SimpleNamespace(current_model=model, display_config={"extrude_opacity": .8, "show_edges": True},
                           view_extruded=True, view_deflected=True, contour_component="Resultant",
                           deflection_scale=.4, vbo_manager=Buffers(), makeCurrent=Mock(),
                           deflection_cache={}, cache_scale_used=None, selected_element_ids=[],
                           animation_manager=SimpleNamespace(is_running=False), ltha_mode=False,
                           _get_consistent_axes=lambda el: AXES, _end_states=lambda *args: (2, 2),
                           _STATIC_EXTRUDE_MAX=0)
    for name in names:
        setattr(host, name, MethodType(ns[name], host))
    return host


def model_fixture():
    element, results = fixture()
    element.node_i = SimpleNamespace(id=1, x=0., y=0., z=0.)
    element.node_j = SimpleNamespace(id=2, x=2., y=0., z=0.)
    element.section = SimpleNamespace(color=[.3, .6, .9],
        get_shape_coords=lambda: [(-.05, -.1), (.05, -.1), (.05, .1), (-.05, .1)])
    element.get_cardinal_offsets = lambda: (0., 0.)
    element.joint_offset_i = element.joint_offset_j = np.zeros(3)
    return SimpleNamespace(elements={element.id: element}, results=results, has_results=True)


def ring_center(engine, vertices, edge, station):
    indices = (engine.ext_E == edge) & (engine.ext_P == station)
    return np.asarray(vertices).reshape(-1, 3)[indices].mean(axis=0)


class BucklingExtrusionTests(unittest.TestCase):
    def test_fixed_ends_have_solid_internal_deformation_and_switch_modes(self):
        model = model_fixture()
        host = canvas(model)
        before = json.dumps(model.results, sort_keys=True)
        self.assertTrue(host._static_gpu_show(model, model.results["displacements"]))
        self.assertEqual(host._sgpu_mode, "ext")  # Buckling has no generic frame count cutoff.
        self.assertGreater(len(host.vbo_manager.faces), 0)
        np.testing.assert_allclose(ring_center(host.ltha_engine, host.vbo_manager.vertices, 0, 10),
                                   [1., 0., .4], atol=1e-7)
        segments = host._ltha_elements
        old_engine = host.ltha_engine
        model.results["displacements"] = model.results["mode_shapes"]["Mode 1"]
        self.assertTrue(host._static_gpu_show(model, model.results["displacements"]))
        self.assertIsNot(host.ltha_engine, old_engine)
        self.assertIs(host._ltha_elements, segments)
        np.testing.assert_allclose(ring_center(host.ltha_engine, host.vbo_manager.vertices, 0, 10),
                                   [1., .4, 0.], atol=1e-7)
        engine = host.ltha_engine
        host.deflection_scale = .2
        host.invalidate_deflection_cache()
        host._static_gpu_show(model, model.results["displacements"])
        self.assertIs(host.ltha_engine, engine)  # Rescaling reuses topology and the selected mode tensor.
        np.testing.assert_allclose(ring_center(host.ltha_engine, host.vbo_manager.vertices, 0, 10),
                                   [1., .2, 0.], atol=1e-7)
        # Live-history teardown also releases this shared vectorized engine.
        # Reselecting the same mode must recreate it despite the unchanged key.
        del host.ltha_engine
        del host.ltha_tensor
        self.assertTrue(host._static_gpu_show(model, model.results["displacements"]))
        np.testing.assert_allclose(ring_center(host.ltha_engine, host.vbo_manager.vertices, 0, 10),
                                   [1., .2, 0.], atol=1e-7)
        model.results["displacements"] = model.results["mode_shapes"]["Mode 2"]
        self.assertEqual(json.dumps(model.results, sort_keys=True), before)
        self.assertEqual(list(model.elements), [7])

    def test_released_offset_mesh_does_not_double_offsets_or_bend_rigid_arm(self):
        model = model_fixture()
        element = model.elements[7]
        element.joint_offset_i = np.array([.1, .2, 0.])
        mesh = model.results["buckling_mesh"]
        mesh["nodes"] = {"1": [0., 0., 0.], "a": [.1, .2, 0.], "r": [.1, .2, 0.], "2": [2., 0., 0.]}
        mesh["elements"] = [{"parent_id": 7, "n1_id": "1", "n2_id": "a"},
                            {"parent_id": 7, "n1_id": "a", "n2_id": "r"},
                            {"parent_id": 7, "n1_id": "r", "n2_id": "2"}]
        mesh["mode_shapes"]["Mode 2"] = {"1": [0., 0., 0., 0., 0., .2],
            "a": [-.04, .02, 0., 0., 0., .2], "r": [-.04, .02, 0., 0., 0., 1.5], "2": [0.] * 6}
        host = canvas(model)
        host._static_gpu_show(model, model.results["displacements"])
        self.assertEqual(len(host._ltha_elements), 2)  # Coincident release is not a zero-length solid.
        for station in (0, 5, 10):
            rest = np.array([.1, .2, 0.]) * station / 10
            expected = rest + host.deflection_scale * np.cross([0., 0., .2], rest)
            np.testing.assert_allclose(ring_center(host.ltha_engine, host.vbo_manager.vertices, 0, station),
                                       expected, atol=1e-7)
        rest = host.ltha_engine.compute_extruded(host.ltha_tensor[:, 0] * 0., host.deflection_scale)[0]
        np.testing.assert_allclose(ring_center(host.ltha_engine, rest, 0, 10), [.1, .2, 0.], atol=1e-7)
        # The fallback/animation route uses the same actual path without adding offsets again.
        geometry = host._calculate_frame_geometry(0.)
        vertices = np.asarray(geometry["ex_vertices"])
        np.testing.assert_allclose(vertices[:4].mean(axis=0), [0., 0., 0.], atol=1e-12)

    def test_animation_upload_contains_internal_solid_motion_and_rebuilds_on_switch(self):
        model = model_fixture()
        host = canvas(model)
        self.assertTrue(host._build_animated_extruded_vbo())
        self.assertGreater(len(host.vbo_manager.faces), 0)
        self.assertAlmostEqual(float(host.vbo_manager.delta[:, 2].max()), .4, places=6)
        # Rest profiles are perpendicular to the actual undeformed segment,
        # rather than carrying the peak-mode slope through the whole cycle.
        np.testing.assert_allclose(host.vbo_manager.vertices[:8, 0], [0.] * 4 + [.1] * 4, atol=1e-7)
        host.animation_manager.is_running = True
        host._anim_vbo_built = True
        host._sgpu_key = ("old",)
        host.invalidate_deflection_cache()
        self.assertFalse(host._anim_vbo_built)
        self.assertTrue(host._needs_anim_vbo_build)
        self.assertEqual(host._sgpu_key, ("old",))  # Mode identity, rather than scale, invalidates static GPU data.
        model.results["displacements"] = model.results["mode_shapes"]["Mode 1"]
        self.assertTrue(host._build_animated_extruded_vbo())
        self.assertAlmostEqual(float(host.vbo_manager.delta[:, 1].max()), .4, places=6)
        self.assertAlmostEqual(float(host.vbo_manager.delta[:, 2].max()), 0., places=6)

    def test_static_without_buckling_mesh_keeps_original_gpu_route(self):
        model = model_fixture()
        model.results = {"info": {"type": "Linear Static", "engine": "opensees"},
                         "displacements": {"1": [0.] * 6, "2": [0., .1, 0., 0., 0., 0.]}}
        host = canvas(model)
        host._STATIC_EXTRUDE_MAX = 30000
        self.assertTrue(host._static_gpu_show(model, model.results["displacements"]))
        self.assertEqual(host._ltha_elements, list(model.elements.values()))
        np.testing.assert_allclose(ring_center(host.ltha_engine, host.vbo_manager.vertices, 0, 10),
                                   [2., .04, 0.], atol=1e-7)
        self.assertFalse(hasattr(host, "_buckling_display_cache"))

    def test_segment_topology_is_cached_and_released_with_results(self):
        model = model_fixture()
        cache = BucklingDisplayCache()
        cache.prepare(model.results)
        first = cache.display_segments(model, lambda el: AXES)
        self.assertIs(cache.display_segments(model, Mock(side_effect=AssertionError)), first)
        self.assertIs(first[0][0].node_j, first[0][1].node_i)
        self.assertTrue(all("rest" not in geometry for geometry in cache._paths.values()))
        replacement = copy.deepcopy(model.results)
        replacement["displacements"] = replacement["mode_shapes"]["Mode 2"]
        cache.prepare(replacement)
        self.assertIsNot(cache.display_segments(model, lambda el: AXES), first)


if __name__ == "__main__":
    unittest.main()
