from copy import deepcopy
from types import SimpleNamespace
import unittest

import numpy as np

from core.solver.solid_elements.solid_damage_visualization import (DerivedGeometryCache,
    damage_isosurface, equivalent_crack_width, native_equivalent_crack_width,
    principal_tensile_glyphs, recover_corner_damage, retained_damage_elements, retained_surface_triangles)
from core.solver.solid_elements.solid_history_plot import (accepted_diagnostics,
    case_boundaries, curve_points, nearest_saved_state, snapshot_diagnostic_indices)
from core.solver.solid_elements.tet10 import NATURAL_NODES
from core.solver.solid_elements.phase_field_visualization import phase_isosurface


def mesh_pair():
    nodes, lookup, elements = [], {}, []
    for eid, corners in enumerate((np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1.]]),
                                   np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, -1.]])), 10):
        coords = NATURAL_NODES @ (corners[:3]-corners[3])+corners[3]
        indices = []
        for coord in coords:
            key = tuple(coord)
            if key not in lookup:
                lookup[key] = len(nodes); nodes.append(coord)
            indices.append(lookup[key])
        elements.append({'id': eid, 'coords': coords, 'node_indices': indices})
    return np.asarray(nodes), elements


def records_for(elements, function):
    points = np.array([[.6, .1, .1], [.1, .6, .1], [.1, .1, .6], [.1, .1, .1]])
    return [{'id': element['id'], 'volume': 1., 'integration_points': [
        {'natural_coordinates': list(q), 'weight': .25, 'tensile_damage': float(function(q)),
         'strain': [.002, -.001, 0, 0, 0, 0],
         'state': {'kappa_t': .003, 'characteristic_length': .02}} for q in points]}
        for element in elements]


class ViewerGeometryTests(unittest.TestCase):
    def test_linear_damage_recovery_and_marching_tetrahedra_match_known_field(self):
        _, elements = mesh_pair(); elements = elements[:1]
        records = records_for(elements, lambda q: q[0])
        field = recover_corner_damage(elements, records)
        np.testing.assert_allclose([field[node] for node in elements[0]['node_indices'][:4]], [1, 0, 0, 0], atol=1e-14)
        actual = damage_isosurface(elements, records, level=.5)
        expected = phase_isosurface(elements, {node: float(i == 0) for i, node in enumerate(elements[0]['node_indices'][:4])}, level=.5)
        np.testing.assert_allclose(actual[0], expected[0], atol=1e-14)

    def test_shared_corner_recovery_is_continuous_and_bounded(self):
        _, elements = mesh_pair()
        first = records_for(elements[:1], lambda q: .2)
        second = records_for(elements[1:], lambda q: .8)
        field = recover_corner_damage(elements, first+second)
        for node in set(elements[0]['node_indices'][:4]) & set(elements[1]['node_indices'][:4]):
            self.assertAlmostEqual(field[node], .5)
        self.assertTrue(all(0 <= value <= 1 for value in field.values()))

    def test_uniform_damage_has_no_spurious_surface(self):
        _, elements = mesh_pair()
        self.assertEqual(damage_isosurface(elements, records_for(elements, lambda q: .2))[0].shape, (0, 3))

    def test_filter_exposes_internal_faces_and_preserves_original_owners(self):
        _, elements = mesh_pair()
        all_faces, owners = retained_surface_triangles(elements, [True, True])
        filtered, filtered_owners = retained_surface_triangles(elements, [False, True])
        self.assertEqual(len(all_faces), 24)
        self.assertEqual(len(filtered), 16)
        self.assertTrue(np.all(filtered_owners == 1))
        shared = set(elements[0]['node_indices']) & set(elements[1]['node_indices'])
        self.assertEqual(sum(set(face) <= shared for face in filtered), 4)

    def test_maximum_ip_filter_and_width_estimate_use_authoritative_state(self):
        _, elements = mesh_pair(); records = records_for(elements, lambda q: .2)
        records[1]['integration_points'][0]['tensile_damage'] = .8
        np.testing.assert_array_equal(retained_damage_elements(records, .5), [False, True])
        width = equivalent_crack_width(records)
        self.assertAlmostEqual(width[0][0], .2*.003*.02)
        del records[0]['integration_points'][0]['state']['kappa_t']
        with self.assertRaises(KeyError):
            equivalent_crack_width(records)

    def test_principal_axes_sign_and_subsampling_are_deterministic(self):
        _, elements = mesh_pair(); records = records_for(elements, lambda q: .2)
        first = principal_tensile_glyphs(elements, records, maximum=1)
        second = principal_tensile_glyphs(elements, records, maximum=1)
        for a, b in zip(first, second):
            np.testing.assert_array_equal(a, b)
        self.assertEqual(first[0].shape, (1, 3))
        np.testing.assert_allclose(first[2], [[1, 0, 0]], atol=1e-15)
        for record in records:
            for point in record['integration_points']:
                point['strain'] = [-1, -1, -1, 0, 0, 0]
        self.assertEqual(len(principal_tensile_glyphs(elements, records)[0]), 0)

    def test_cache_obeys_entry_and_byte_limits(self):
        cache = DerivedGeometryCache(maximum_entries=2, maximum_bytes=80)
        for index in range(20):
            cache.get(index, lambda: np.ones(4))
        self.assertLessEqual(len(cache._entries), 2)
        self.assertLessEqual(cache.byte_count, 80)
        cache.get('too_large', lambda: np.ones(100))
        self.assertNotIn('too_large', cache._entries)

    def test_green_strain_glyphs_explicitly_retain_reference_basis(self):
        _,elements=mesh_pair(); records=records_for(elements[:1],lambda q:.2)
        rotation=np.array([[0.,-1.,0.],[1.,0.,0.],[0.,0.,1.]])
        for point in records[0]['integration_points']:
            point['strain_measure']='green_lagrange'; point['deformation_gradient']=rotation.tolist()
        directions=principal_tensile_glyphs(elements[:1],records)[2]
        np.testing.assert_allclose(directions,[[1.,0.,0.]],atol=1e-15)

    def test_complete_diagnostics_and_saved_mapping_do_not_read_records(self):
        class DiagnosticsOnly(dict):
            def __getitem__(self, key):
                if key in ('element_results', 'displacements'):
                    raise AssertionError('Unselected history was formatted')
                return super().__getitem__(key)
        steps = [DiagnosticsOnly(case_name='A', path_factor=(index+1)/5,
            control_displacement=-(index+1)*.001, load_factor=index+1,
            element_results='private', displacements='private') for index in range(5)]
        diagnostics = accepted_diagnostics(SimpleNamespace(), steps)
        self.assertEqual(len(curve_points(diagnostics)[0]), 5)
        mapped = snapshot_diagnostic_indices(diagnostics, [(0, steps[0]), (4, steps[-1])])
        self.assertEqual(mapped, [0, 4])
        self.assertEqual(nearest_saved_state(3, mapped), 1)

    def test_case_boundaries_and_reaction_availability(self):
        diagnostics = [{'case_name': case, 'control_displacement': -.001*index,
            'load_factor': index} for index, case in enumerate(('A', 'A', 'B'))]
        self.assertEqual(case_boundaries(diagnostics), [2])
        self.assertEqual(len(curve_points(diagnostics, 'reaction')[0]), 0)
        diagnostics[1]['reaction_projection'] = 4.
        np.testing.assert_array_equal(curve_points(diagnostics, 'reaction')[2], [1])

    def test_native_width_arrays_leave_unselected_records_deferred(self):
        from core.solver.solid_elements.materials import ConcreteDamage3D
        from core.solver.solid_elements.nonlinear_element import NonlinearTet10
        from core.solver.solid_elements.result_snapshots import SnapshotStep, element_snapshots
        _, elements = mesh_pair(); element = NonlinearTet10(elements[0]['coords'],
            ConcreteDamage3D(30e9, .2, 3e6, 30e6, 1000., 150000.), 'four')
        element.commit(element.evaluate_trial((elements[0]['coords']*.0003).ravel()))
        records = element_snapshots([element], [elements[0]['id']])
        step = SnapshotStep(element_results=records)
        width = native_equivalent_crack_width(step)
        self.assertEqual(len(width), 1)
        self.assertTrue(np.all(width[0] > 0))
        self.assertIsNone(records.value)
        self.assertIsNone(records.entries[0][3]._integration_points)

    def test_incomplete_current_case_is_added_to_predecessor_diagnostics(self):
        prior = {'case_name': 'A', 'path_factor': 1., 'control_displacement': -.01, 'load_factor': 2.}
        current = {'case_name': 'B', 'path_factor': .5, 'control_displacement': -.02, 'load_factor': 3.}
        dm = SimpleNamespace(solid_case_results=[{'name': 'A', 'step_diagnostics': [prior]}])
        self.assertEqual(len(accepted_diagnostics(dm, [prior, current])), 2)

    def test_partial_observer_adds_all_current_acceptances_before_sparse_snapshot_mapping(self):
        prior = {'case_name': 'A', 'path_factor': 1., 'control_displacement': -.01, 'load_factor': 2.}
        current = [{'case_name': 'B', 'path_factor': (i+1)/4,
            'control_displacement': -.01-(i+1)*.0025, 'load_factor': 2.+(i+1)/4}
            for i in range(4)]
        dm = SimpleNamespace(solid_case_results=[{'name': 'A', 'step_diagnostics': [prior]}],
            solid_solver=SimpleNamespace(run_control=SimpleNamespace(accepted_snapshots=[prior]+current)),
            solid_result=SimpleNamespace(steps=[prior, current[-1]]))
        diagnostics = accepted_diagnostics(dm, [prior, current[-1]], supplied=[prior])
        self.assertEqual(diagnostics, [prior]+current)
        self.assertEqual(snapshot_diagnostic_indices(diagnostics, [(0, prior), (1, current[-1])]), [0, 4])
        self.assertEqual(nearest_saved_state(3, [0, 4]), 1)

    def test_partial_current_result_supplies_diagnostics_without_observer(self):
        prior = {'case_name': 'A', 'path_factor': 1., 'control_displacement': -.01, 'load_factor': 2.}
        current = [{'case_name': 'B', 'path_factor': fraction,
            'control_displacement': -.01-fraction*.01, 'load_factor': 2.+fraction}
            for fraction in (.25, .5)]
        dm = SimpleNamespace(solid_case_results=[{'name': 'A', 'step_diagnostics': [prior]}],
            solid_result=SimpleNamespace(steps=[prior]+current))
        self.assertEqual(accepted_diagnostics(dm, [current[-1]]), [prior]+current)
