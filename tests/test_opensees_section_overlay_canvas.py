"""UI geometry uses exact planned fibers without touching the solver or selection."""
import ast
import copy
from pathlib import Path
import sys
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from app.graphic.opensees_section_overlay import (
    OVERLAY_COLORS, arrow_segments, frame_overlay_geometry,
)
from app.graphic.opensees_section_plan import build_section_overlay
from tests.test_opensees_section_plan import display_model


ROOT = Path(__file__).resolve().parents[1]


class Item:
    def __init__(self, **kwargs):
        self.data = kwargs
        self.options = None

    def setGLOptions(self, options):
        self.options = options


def canvas_methods():
    source = ROOT / 'app/canvas.py'
    tree = ast.parse(source.read_text(encoding='utf-8-sig'))
    owner = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'MCanvas3D')
    names = {'_rebuild_opensees_section_overlay', '_draw_local_axes'}
    nodes = [n for n in owner.body if isinstance(n, ast.FunctionDef) and n.name in names]
    namespace = {'np': np, 'gl': SimpleNamespace(GLMeshItem=Item, GLScatterPlotItem=Item,
        GLLinePlotItem=Item), 'GL_BLEND': 1, 'GL_SRC_ALPHA': 2,
        'GL_ONE_MINUS_SRC_ALPHA': 3, 'GL_DEPTH_TEST': 4}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), 'exec'), namespace)
    return namespace


def host():
    ni = SimpleNamespace(x=0., y=0., z=0.)
    nj = SimpleNamespace(x=0., y=0., z=1.2)
    el = SimpleNamespace(id=1, node_i=ni, node_j=nj,
        section=SimpleNamespace(get_shape_coords=lambda: [[-.2, -.3], [.2, .3]]))
    obj = SimpleNamespace(show_opensees_sections=True, view_deflected=False,
        opensees_section_case='Cyclic', opensees_overlay_frame=None,
        selected_element_ids=[1], current_model=SimpleNamespace(elements={1: el}),
        items=[], _vo_state=lambda kind, eid: 2, _is_visible=lambda *args: True,
        _get_consistent_axes=lambda element: np.array([[0., 0., 1.], [0., -1., 0.], [1., 0., 0.]]))
    obj.addItem = obj.items.append
    obj.removeItem = obj.items.remove
    for name in ('_rebuild_opensees_section_overlay', '_draw_local_axes'):
        setattr(obj, name, MethodType(canvas_methods()[name], obj))
    return obj


class SectionOverlayGeometryTests(unittest.TestCase):
    def test_every_station_mesh_follows_exact_mapping_without_centroid_clutter(self):
        raw = display_model()
        before = copy.deepcopy(raw)
        frame = build_section_overlay(raw, 'Cyclic')['frames'][0]
        layers, labels = frame_overlay_geometry(frame)
        fibers = frame['preview']['fibers']
        axes = np.asarray(frame['axes'])
        mesh = next(layer for layer in layers if layer.get('role') == 'mesh')
        count = len(frame['stations'])
        planes = mesh['positions'].reshape(count, -1, 3)
        # Every concrete polygon vertex occurs at every integration station,
        # including the shared builder's OpenSees-to-world sign convention.
        expected_offsets = np.asarray([-p[0] * axes[2] + p[1] * axes[1]
                                       for f in fibers if f.get('polygon') for p in f['polygon']])
        for station, plane in zip(frame['stations'], planes):
            center = np.asarray(station['origin'])
            np.testing.assert_allclose((plane-center) @ axes[0], 0., atol=1e-14)
            actual = {tuple(np.round(p-center, 12)) for p in plane}
            self.assertTrue(all(tuple(np.round(p, 12)) in actual for p in expected_offsets))
        self.assertEqual(sum(layer['kind'] == 'points' for layer in layers), 1)
        self.assertFalse(any(layer['kind'] == 'fill' for layer in layers))
        self.assertGreaterEqual(mesh['width'], 1.25)
        self.assertLessEqual(mesh['width'], 1.75)
        concrete_colors = mesh['color'][mesh['color'][:, 3] < 1.]
        self.assertGreater(len(concrete_colors), 0)
        self.assertTrue(np.all(concrete_colors[:, 3] >= .8))
        self.assertEqual(raw, before)
        self.assertEqual({label['text'] for label in labels}, {
            'Depth', 'Strips', 'Control'})

    def test_rotated_mesh_planes_and_coincident_stations_keep_exact_positions(self):
        frame = build_section_overlay(display_model(beta=90.), 'Cyclic')['frames'][0]
        layers, _ = frame_overlay_geometry(frame)
        mesh = next(layer for layer in layers if layer.get('role') == 'mesh')
        frame['stations'].append(copy.deepcopy(frame['stations'][0]))
        duplicates, _ = frame_overlay_geometry(frame)
        deduped = next(layer for layer in duplicates if layer.get('role') == 'mesh')
        np.testing.assert_array_equal(mesh['positions'], deduped['positions'])
        centers = next(layer for layer in duplicates if layer['kind'] == 'points')
        self.assertEqual(len(centers['positions']), len(frame['stations']) - 1)
        for station, plane in zip(frame['stations'], mesh['positions'].reshape(6, -1, 3)):
            np.testing.assert_allclose((plane-np.asarray(station['origin'])) @ frame['axes'][0], 0., atol=1e-14)

    def test_cantilever_station_colors_and_four_lp_bracket_follow_physical_support(self):
        for end in ('I', 'J'):
            with self.subTest(supported=end):
                raw = display_model(integration='CantileverRadau')
                if end == 'J':
                    raw['elements'][0].update(n1_id=2, n2_id=1)
                raw['load_cases'][-1]['opensees']['hinge_interior_points'] = 5
                frame = build_section_overlay(raw, 'Cyclic')['frames'][0]
                region, = frame['hinge_regions']
                self.assertEqual(region['member_end'], end)
                lp = region['length']
                layers, _ = frame_overlay_geometry(frame)
                points, = [item for item in layers if item['kind'] == 'points']
                colors = points['color']
                radau = np.all(np.isclose(colors, OVERLAY_COLORS['radau']), axis=1)
                gauss = np.all(np.isclose(colors, OVERLAY_COLORS['stations']), axis=1)
                np.testing.assert_allclose(sorted(points['positions'][radau, 2]), [0, 8*lp/3])
                self.assertEqual(sum(gauss), 5)
                self.assertTrue(np.all(points['positions'][gauss, 2] > 4*lp))
                wire, = [l for l in layers if l['kind'] == 'lines' and not l.get('role')]
                bracket = wire['positions'][np.all(np.isclose(wire['color'], OVERLAY_COLORS['regions']), axis=1), 2]
                np.testing.assert_allclose([min(bracket), max(bracket)], [0, 4*lp], atol=1e-14)

    def test_unfocused_frames_show_stations_without_dense_mesh_or_arrows(self):
        frame = build_section_overlay(display_model(), 'Cyclic')['frames'][0]
        frame.update(detailed=False, preview=None)
        layers, labels = frame_overlay_geometry(frame)
        self.assertFalse(labels)
        self.assertFalse(any(layer['kind'] == 'fill' for layer in layers))
        points = next(layer for layer in layers if layer['kind'] == 'points')
        self.assertEqual(len(points['positions']), 6)
        self.assertTrue(any(np.allclose(c, OVERLAY_COLORS['regions']) for layer in layers
                            if layer['kind'] == 'lines' for c in layer['color']))

    def test_circular_annular_cells_keep_exact_outlines_at_every_station(self):
        from tests.test_opensees_planned_mesh_geometry import shape_model
        raw = shape_model('circular')
        # In-span overlap is visible and signed; out-of-span still has no station markers.
        raw['load_cases'][-1]['opensees']['hinge_length'] = .2
        signed = build_section_overlay(raw, 'Cyclic')
        self.assertTrue(any('negative' in line for line in signed['messages']))
        self.assertEqual(sum(s['weight'] < 0 for s in signed['frames'][0]['stations']), 2)
        raw['load_cases'][-1]['opensees']['hinge_length'] = .51
        rejected = build_section_overlay(raw, 'Cyclic')['frames'][0]
        self.assertIn('outside', rejected['integration_error']['reason'])
        layers, _ = frame_overlay_geometry(rejected)
        self.assertTrue(any(layer.get('role') == 'mesh' for layer in layers))
        self.assertFalse(any(layer['kind'] == 'points' for layer in layers))
        for case in raw['load_cases']:
            case['opensees']['integration'] = 'Lobatto'
        frame = build_section_overlay(raw, 'Cyclic')['frames'][0]
        self.assertEqual(len(frame['stations']), raw['load_cases'][-1]['opensees'].get('n_int_pts', 5))
        layers, _ = frame_overlay_geometry(frame)
        self.assertFalse(any(layer['kind'] == 'fill' for layer in layers))
        self.assertEqual(sum(layer['kind'] == 'points' for layer in layers), 1)
        mesh = next(layer for layer in layers if layer.get('role') == 'mesh')
        planes = mesh['positions'].reshape(len(frame['stations']), -1, 3)
        for station, plane in zip(frame['stations'], planes):
            np.testing.assert_allclose((plane-np.asarray(station['origin'])) @ frame['axes'][0], 0., atol=1e-14)
        self.assertTrue(any(np.allclose(color, OVERLAY_COLORS['core']) for layer in layers
                            if layer['kind'] == 'lines' for color in layer['color']))

    def test_control_arrow_uses_actual_node_and_omits_unknown_node(self):
        for node_id, position in ((1, [0., 0., 0.]), (2, [0., 0., 1.2]), (3, [2., 1., 3.])):
            raw = display_model()
            raw['nodes'].append({'id': 3, 'x': 2., 'y': 1., 'z': 3.})
            raw['load_cases'][1]['nl_params']['disp_control_node_id'] = node_id
            frame = build_section_overlay(raw, 'Cyclic')['frames'][0]
            np.testing.assert_array_equal(frame['control_origin'], position)
            layers, labels = frame_overlay_geometry(frame)
            control = next(label for label in labels if label['text'] == 'Control')
            direction = np.asarray(frame['control_vector'])
            self.assertGreater(np.dot(control['position'] - position, direction), 0.)
            offset = control['position'] - position
            np.testing.assert_allclose(offset - np.dot(offset, direction) * direction, 0., atol=1e-14)
        frame['control_origin'] = None
        _, labels = frame_overlay_geometry(frame)
        self.assertFalse(any(label['text'] == 'Control' for label in labels))

    def test_arrow_has_two_head_planes_and_retains_positive_direction(self):
        arrow = arrow_segments([0., 0., 0.], [0., 0., 1.], .6)
        np.testing.assert_allclose(arrow[:2], [[0., 0., 0.], [0., 0., .6]])
        self.assertEqual(len(arrow), 10)
        self.assertGreater(np.ptp(arrow[:, 0]), 0.)
        self.assertGreater(np.ptp(arrow[:, 1]), 0.)
        self.assertFalse(arrow_segments([0., 0., 0.], [0., 0., 0.], .6).size)


class SectionOverlayCanvasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / 'app'))

    @classmethod
    def tearDownClass(cls):
        sys.path.remove(str(ROOT / 'app'))

    def test_disabled_overlay_removes_items_and_never_plans(self):
        obj = host()
        obj.show_opensees_sections = False
        item = Item()
        obj.items = [item]
        obj._opensees_overlay_items = [item]
        obj.addItem, obj.removeItem = obj.items.append, obj.items.remove
        with patch('graphic.opensees_section_plan.build_section_overlay') as plan:
            obj._rebuild_opensees_section_overlay()
        plan.assert_not_called()
        self.assertEqual(obj.items, [])
        self.assertIsNone(obj._opensees_overlay_plan)

    def test_overlay_stays_undeformed_and_does_not_show_misplaced_stations(self):
        obj = host()
        obj.view_deflected = True
        with patch('graphic.opensees_section_plan.build_section_overlay') as plan:
            obj._rebuild_opensees_section_overlay()
        plan.assert_not_called()
        self.assertEqual(obj.items, [])
        self.assertIn('undeformed', obj._opensees_overlay_plan['messages'][0])

    def test_selected_frame_mesh_refresh_filters_visibility_and_uses_top_pass(self):
        obj = host()
        plan = build_section_overlay(display_model(), 'Cyclic')
        with patch('graphic.opensees_section_plan.build_section_overlay', return_value=plan) as builder:
            obj._rebuild_opensees_section_overlay()
            self.assertGreater(len(obj.items), 0)
            builder.assert_called_once_with(obj.current_model, case_name='Cyclic', selected_frame_ids=[1])
            self.assertTrue(all(item.options['glDisable'] == (4,) for item in obj.items))
            self.assertTrue(all(item.options['glDepthMask'] == (False,) for item in obj.items))
            self.assertEqual(len(obj._opensees_overlay_labels), 3)
            obj._vo_state = lambda kind, eid: 0
            obj._rebuild_opensees_section_overlay()
        self.assertEqual(obj.items, [])
        self.assertEqual(obj._opensees_overlay_plan['frames'], [])

    def test_frame_axes_preserve_display_vectors_and_readable_arrowheads(self):
        obj = host()
        obj._draw_local_axes(obj.current_model)
        positions = obj.items[0].data['pos']
        mid = np.array([0., 0., .6])
        np.testing.assert_allclose(positions[1] - mid, [0., 0., .6])
        np.testing.assert_allclose(positions[11] - mid, [.6, 0., 0.])
        np.testing.assert_allclose(positions[21] - mid, [0., .6, 0.])
        self.assertEqual(obj.items[0].options['glDisable'], (4,))
        self.assertEqual([label['text'] for label in obj._local_axis_labels], ['1', '2', '3'])
        # The shared static VBO cannot bury these arrows behind extrusion.
        self.assertFalse(hasattr(obj, '_pending_static_line_pos'))


if __name__ == '__main__':
    unittest.main()
