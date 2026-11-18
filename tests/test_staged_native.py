"""Physical native staged equilibrium examples; no mocked solver commands."""
import contextlib
import copy
import io
import unittest

import numpy as np

from core.solver.linear_static.staged_engine import solve_native_stage


def spring_model(two=True):
    stiffness = np.diag([1000., 0., 0., 0., 0., 0.]).tolist()
    return {'info': {'active_dofs': [True] * 6},
            'nodes': [{'id': 10, 'x': 0., 'y': 0., 'z': 0.,
                       'restraints': [False, True, True, True, True, True]}],
            'elements': [], 'materials': [], 'sections': [], 'constraints': [],
            'link_properties': [{'name': 'spring', 'stiffness': stiffness, 'is_fixed': [False] * 6}],
            'links': [{'id': 1, 'nodes': [10], 'prop_name': 'spring', 'beta': 0.}] +
                     ([{'id': 2, 'nodes': [10], 'prop_name': 'spring', 'beta': 0.}] if two else []),
            'loads': [{'type': 'nodal', 'pattern': 'P', 'node_id': 10, 'fx': 100.,
                       'fy': 0., 'fz': 0., 'mx': 0., 'my': 0., 'mz': 0.}],
            'load_patterns': [{'name': 'P', 'sw_mult': 0.}], '_staged_loads': [['P', 1.]]}


def bar_model(force=100.):
    raw = spring_model(False)
    raw['links'] = []
    raw['materials'] = [{'name': 'E', 'E': 1000., 'G': 400., 'nu': .25, 'rho': 0.}]
    raw['sections'] = [{'name': 'A', 'mat_name': 'E', 'properties': {
        'A': 1., 'I22': .1, 'I33': .1, 'As2': 1., 'As3': 1., 'J': .1}}]
    raw['nodes'].append({'id': 2, 'x': -1., 'y': 0., 'z': 0., 'restraints': [True] * 6})
    raw['elements'] = [{'id': 5, 'n1_id': 2, 'n2_id': 10, 'sec_name': 'A', 'beta': 0.,
                        'off_i': [0.] * 3, 'off_j': [0.] * 3, 'rel_i': [False] * 6, 'rel_j': [False] * 6}]
    raw['loads'][0]['fx'] = force
    return raw


class NativeStageNumerics(unittest.TestCase):
    def solve(self, raw, previous=None, method='Linear Static', settings=None):
        stage = {'method': method, 'settings': settings or {}}
        with contextlib.redirect_stdout(io.StringIO()):
            return solve_native_stage(raw, stage, previous)

    def test_true_spring_installation(self):
        raw = spring_model(False)
        first, state, _ = self.solve(raw)
        self.assertAlmostEqual(first['displacements']['10'][0], .1)
        second_raw = spring_model(True)
        second, state, _ = self.solve(second_raw, state)
        self.assertAlmostEqual(second['link_forces']['1'][0], 100.)
        self.assertAlmostEqual(second['link_forces']['2'][0], 0.)
        second_raw['loads'][0]['fx'] = 150.
        third, _, _ = self.solve(second_raw, state)
        self.assertAlmostEqual(third['link_forces']['1'][0], 125.)
        self.assertAlmostEqual(third['link_forces']['2'][0], 25.)
        simultaneous, _, _ = self.solve(second_raw)
        self.assertAlmostEqual(simultaneous['link_forces']['1'][0], 75.)
        self.assertAlmostEqual(simultaneous['link_forces']['2'][0], 75.)

    def test_nonlinear_removing_last_loaded_spring_is_a_mechanism(self):
        raw = spring_model(False)
        settings = {'geom_nonlin': 'P-Delta', 'nl_params': {'max_total_steps': 2}}
        _, state, _ = self.solve(raw, method='Nonlinear Static', settings=settings)
        raw['links'] = []
        with self.assertRaisesRegex(ValueError, 'disconnected|released'):
            self.solve(raw, state, method='Nonlinear Static', settings=settings)

    def test_removal_reactivation_and_no_added_load(self):
        raw = spring_model(True)
        first, state, _ = self.solve(raw)
        immutable = copy.deepcopy(first)
        raw['links'].pop()
        second, state, _ = self.solve(raw, state)
        self.assertAlmostEqual(second['link_forces']['1'][0], 100.)
        raw['links'].append({'id': 2, 'nodes': [10], 'prop_name': 'spring', 'beta': 0.})
        third, _, _ = self.solve(raw, state)
        self.assertAlmostEqual(third['link_forces']['2'][0], 0.)
        self.assertEqual(first, immutable)

    def test_support_installation_removal_preserves_current_position(self):
        raw = spring_model(False)
        first, state, _ = self.solve(raw)
        raw['nodes'][0]['restraints'][0] = True
        installed, state, _ = self.solve(raw, state)
        self.assertAlmostEqual(installed['displacements']['10'][0], .1)
        self.assertAlmostEqual(installed['reactions']['10'][0], 0.)
        raw['loads'][0]['fx'] = 150.
        restrained, state, _ = self.solve(raw, state)
        self.assertAlmostEqual(restrained['reactions']['10'][0], -50.)
        raw['nodes'][0]['restraints'][0] = False
        removed, _, _ = self.solve(raw, state)
        self.assertAlmostEqual(removed['displacements']['10'][0], .15)

    def test_reference_stiffness_jump(self):
        raw = spring_model(False)
        _, state, _ = self.solve(raw)
        raw['links'].append({'id': 2, 'nodes': [10], 'prop_name': 'second', 'beta': 0.})
        raw['link_properties'].append(copy.deepcopy(raw['link_properties'][0]))
        raw['link_properties'][1]['name'] = 'second'
        _, state, _ = self.solve(raw, state)
        raw['link_properties'][0]['stiffness'][0][0] = 2000.
        result, _, _ = self.solve(raw, state)
        self.assertAlmostEqual(result['displacements']['10'][0], 2./30.)
        self.assertAlmostEqual(result['link_forces']['1'][0], 400./3.)
        self.assertAlmostEqual(result['link_forces']['2'][0], -100./3.)

    def test_disconnected_nodes_and_loaded_mechanism(self):
        raw = spring_model(False)
        raw['nodes'].append({'id': 1, 'x': 4., 'y': 0., 'z': 0., 'restraints': [False] * 6})
        result, state, _ = self.solve(raw)
        self.assertEqual(result['displacements']['1'], [0.] * 6)
        raw['links'] = []
        with self.assertRaisesRegex(Exception, 'disconnected|released'):
            self.solve(raw, state)

    def test_unchanged_elastic_superposition_and_stable_ids(self):
        raw = bar_model()
        _, state, _ = self.solve(raw)
        raw['nodes'].reverse()
        raw['loads'][0]['fx'] = 150.
        result, _, _ = self.solve(raw, state)
        one_shot, _, _ = self.solve(raw)
        self.assertAlmostEqual(result['displacements']['10'][0], .15)
        for nid in result['displacements']:
            np.testing.assert_allclose(result['displacements'][nid], one_shot['displacements'][nid], rtol=1e-12)
        np.testing.assert_allclose(result['element_forces']['5'], one_shot['element_forces']['5'], rtol=1e-12)

    def test_density_and_selfweight_change_once(self):
        raw = bar_model(0.)
        raw['nodes'][0]['restraints'] = [False, False, False, False, False, False]
        raw['materials'][0]['rho'] = 10.
        raw['load_patterns'][0]['sw_mult'] = 1.
        first, state, _ = self.solve(raw)
        self.assertAlmostEqual(first['reactions']['2'][2], 10.)
        same, state, _ = self.solve(raw, state)
        self.assertAlmostEqual(same['reactions']['2'][2], 10.)
        raw['materials'][0]['rho'] = 20.
        changed, _, _ = self.solve(raw, state)
        self.assertAlmostEqual(changed['reactions']['2'][2], 20.)

    def test_corotational_installation_and_state(self):
        raw = bar_model(1.)
        settings = {'geom_nonlin': 'Large Displacements', 'nl_params': {'max_total_steps': 3, 'iter_conv_tol': 1e-9}}
        first, state, _ = self.solve(raw, method='Nonlinear Static', settings=settings)
        original = copy.deepcopy(raw['elements'][0])
        original['id'] = 6
        raw['elements'].append(original)
        second, state, _ = self.solve(raw, state, method='Nonlinear Static', settings=settings)
        self.assertAlmostEqual(second['element_forces']['6'][0], 0., delta=1e-7)
        raw['loads'][0]['fx'] = 1.5
        third, _, _ = self.solve(raw, state, method='Nonlinear Static', settings=settings)
        self.assertAlmostEqual(third['element_forces']['5'][6], 1.25, delta=1e-3)
        self.assertAlmostEqual(third['element_forces']['6'][6], .25, delta=1e-3)

    def test_shell_installation_and_property_change(self):
        raw = bar_model()
        raw['elements'] = []
        raw['nodes'] = [{'id': i+1, 'x': x, 'y': y, 'z': 0., 'restraints': [True, True, True, True, True, True]}
                        for i, (x, y) in enumerate([(0,0), (1,0), (1,1), (0,1)])]
        raw['nodes'][1]['restraints'][0] = False
        raw['nodes'][2]['restraints'][0] = False
        raw['area_sections'] = [{'name': 'shell', 'material': 'E', 'shell_type': 'Shell - Thin',
                                 'membrane_thickness': .1, 'bending_thickness': .1}]
        raw['area_elements'] = [{'id': 1, 'node_ids': [1,2,3,4], 'sec_name': 'shell'}]
        raw['loads'] = [dict(raw['loads'][0], node_id=2, fx=50.), dict(raw['loads'][0], node_id=3, fx=50.)]
        first, state, _ = self.solve(raw)
        self.assertTrue(first['shell_forces']['1'])
        raw['area_elements'].append({'id': 2, 'node_ids': [1,2,3,4], 'sec_name': 'shell'})
        second, state, _ = self.solve(raw, state)
        self.assertAlmostEqual(second['shell_forces']['2'][0]['F11'], 0., delta=1e-8)
        for load in raw['loads']:
            load['fx'] = 75.
        third, state, _ = self.solve(raw, state)
        self.assertAlmostEqual(third['shell_forces']['1'][0]['F11'], 125., delta=1e-7)
        self.assertAlmostEqual(third['shell_forces']['2'][0]['F11'], 25., delta=1e-7)
        frozen_first = copy.deepcopy(first)
        raw['materials'][0]['E'] *= 2
        self.solve(raw, state)
        self.assertEqual(first, frozen_first)

    def test_diaphragm_installation_and_removal(self):
        raw = spring_model(False)
        raw['nodes'][0]['restraints'][5] = False
        raw['nodes'][0]['spring_matrix'] = np.diag([0.,0.,0.,0.,0.,1000.]).tolist()
        raw['nodes'].append(dict(raw['nodes'][0], id=20, x=1.))
        raw['nodes'][1]['spring_matrix'] = np.diag([1000.,0.,0.,0.,0.,1000.]).tolist()
        first, state, _ = self.solve(raw)
        raw['constraints'] = [{'name': 'couple', 'axis': 'Z'}]
        for node in raw['nodes']:
            node['diaphragm'] = 'couple'
            node['restraints'][1] = False
            # transverse spring supports the rigid coupling without fake stiffness.
            node['spring_matrix'][1][1] = 1000.
        installed, state, _ = self.solve(raw, state)
        self.assertAlmostEqual(installed['displacements']['10'][0], .1)
        self.assertAlmostEqual(installed['displacements']['20'][0], 0.)
        raw['loads'][0]['fx'] = 150.
        changed, state, _ = self.solve(raw, state)
        self.assertAlmostEqual(changed['displacements']['10'][0], .125)
        self.assertAlmostEqual(changed['displacements']['20'][0], .025)
        raw['constraints'] = []
        for node in raw['nodes']:
            node['diaphragm'] = None
        removed, _, _ = self.solve(raw, state)
        self.assertAlmostEqual(removed['displacements']['10'][0], .15)
        self.assertAlmostEqual(removed['displacements']['20'][0], 0.)

    def test_native_segmented_cable_without_hidden_springs(self):
        raw = bar_model()
        raw['elements'] = []
        raw['cable_sections'] = [{'name': 'cable', 'mat_name': 'E', 'area': 1., 'I': .1, 'J': .1, 'As': 1.}]
        raw['cables'] = [{'id': 1, 'n1_id': 2, 'n2_id': 10, 'sec_name': 'cable', 'number_of_segments': 2,
                          'target_type': 'Cable - Undeformed Length', 'target_value': 1.}]
        first, state, _ = self.solve(raw)
        self.assertAlmostEqual(first['displacements']['10'][0], .1)
        self.assertIsNone(state['raw']['nodes'][0].get('spring_matrix'))
        raw['loads'][0]['fx'] = 150.
        second, _, _ = self.solve(raw, state)
        self.assertAlmostEqual(second['displacements']['10'][0], .15)

    def test_mixed_linear_nonlinear_frozen_history(self):
        raw = bar_model()
        _, state, _ = self.solve(raw)
        raw['loads'][0]['fx'] = 150.
        settings = {'geom_nonlin': 'P-Delta', 'nl_params': {'max_total_steps': 2, 'iter_conv_tol': 1e-9}}
        nonlinear, state, _ = self.solve(raw, state, method='Nonlinear Static', settings=settings)
        raw['loads'][0]['fx'] = 175.
        with self.assertRaisesRegex(ValueError, 'frozen_history'):
            self.solve(raw, state)
        linear, frozen, _ = self.solve(raw, state, settings={'frozen_history': True})
        self.assertAlmostEqual(linear['displacements']['10'][0], .175)
        self.assertAlmostEqual(linear['element_forces']['5'][6], 175.)
        self.assertTrue(linear['info']['frozen_history'])
        raw['loads'][0]['fx'] = 200.
        resumed, _, _ = self.solve(raw, frozen, method='Nonlinear Static', settings=settings)
        self.assertAlmostEqual(resumed['displacements']['10'][0], .2)
        self.assertAlmostEqual(resumed['element_forces']['5'][6], 200.)

    def test_committed_takeda_history_and_incompatible_property_rejection(self):
        raw = bar_model(2.)
        raw['materials'][0]['nonlinear'] = {'curve_mode': 'User Defined', 'hysteresis_type': 'Takeda',
                                          'user_points': [[-.1, -20.], [-.02, -15.], [0.,0.], [.02,15.], [.1,20.]]}
        raw['frame_hinges'] = [{'element_id': 5, 'hinge_name': 'H', 'rel_dist': .5}]
        raw['hinge_properties'] = [{'name': 'H', 'hinge_length': .5, 'hinge_length_relative': True,
                                   'fibers': [{'area': .25, 'coord2': a, 'coord3': b, 'material': 'E'}
                                              for a,b in [(-.5,-.5),(.5,-.5),(.5,.5),(-.5,.5)]]}]
        settings = {'geom_nonlin': 'P-Delta', 'nl_params': {'max_total_steps': 4, 'iter_conv_tol': 1e-8,
                                                          'hinge_snap': False, 'use_event_stepping': False}}
        loaded, state, _ = self.solve(raw, method='Nonlinear Static', settings=settings)
        history = state['case_end_state'].hinge_state['5']['mat_state']
        self.assertTrue(np.any(np.asarray(history['eps_c']) > 0.))
        previous_extrema = np.asarray(history['pk_pos_e']).copy()
        raw['loads'][0]['fx'] = 1.
        unloaded, state, _ = self.solve(raw, state, method='Nonlinear Static', settings=settings)
        next_history = state['case_end_state'].hinge_state['5']['mat_state']
        np.testing.assert_array_equal(next_history['pk_pos_e'], previous_extrema)
        self.assertLess(unloaded['displacements']['10'][0], loaded['displacements']['10'][0])
        raw['loads'][0]['fx'] = 1.2
        linear, frozen, _ = self.solve(raw, state, settings={'frozen_history': True})
        np.testing.assert_array_equal(frozen['case_end_state'].hinge_state['5']['mat_state']['eps_c'], next_history['eps_c'])
        self.assertAlmostEqual(linear['element_forces']['5'][6], 1.2, delta=1e-7)
        incompatible=copy.deepcopy(settings)
        incompatible['nl_params']['hinge_snap']=True
        with self.assertRaisesRegex(ValueError,'unchanged Hinge Snap'):
            self.solve(raw,frozen,method='Nonlinear Static',settings=incompatible)
        with self.assertRaisesRegex(ValueError,'requires P-Delta'):
            self.solve(raw,method='Nonlinear Static',settings={'geom_nonlin':'None'})
        from core.staged_analysis import new_stage, plan_staged_case
        a,b,c=new_stage('Hinge history'),new_stage('Frozen'),new_stage('Changed law control')
        a.update(method='Nonlinear Static',settings=copy.deepcopy(settings))
        b['settings']={'frozen_history':True}
        c.update(method='Nonlinear Static',settings=incompatible)
        case={'name':'Guard','type':'Staged Analysis','loads':[['P',1.]],'staged_initial_active':['elements:5'],'stages':[a,b,c]}
        with self.assertRaisesRegex(ValueError,'unchanged Hinge Snap'):
            plan_staged_case(raw,case,'native')
        raw['materials'][0]['E'] = 2000.
        with self.assertRaisesRegex(ValueError, 'transformation'):
            self.solve(raw, state, method='Nonlinear Static', settings=settings)

    def test_explicit_support_movement_applied_once(self):
        for method in ('Linear Static', 'Nonlinear Static'):
            raw = spring_model(False)
            settings = {'geom_nonlin': 'P-Delta', 'nl_params': {'max_total_steps': 2, 'iter_conv_tol': 1e-9}} if method == 'Nonlinear Static' else {}
            _, state, _ = self.solve(raw, method=method, settings=settings)
            raw['nodes'][0]['restraints'][0] = True
            action = {'op': 'support', 'node_ids': [10], 'restraints': raw['nodes'][0]['restraints'], 'imposed': [.02,0.,0.,0.,0.,0.]}
            with contextlib.redirect_stdout(io.StringIO()):
                result, state, _ = solve_native_stage(raw, {'method':method, 'settings':settings}, state, {'actions':[action]})
            self.assertAlmostEqual(result['displacements']['10'][0], .12)
            self.assertAlmostEqual(result['reactions']['10'][0], 20.)
            repeated, _, _ = self.solve(raw, state, method=method, settings=settings)
            self.assertAlmostEqual(repeated['displacements']['10'][0], .12)

    def test_ordinary_nonlinear_cases_and_existing_chain_unchanged(self):
        import json
        from pathlib import Path
        import tempfile
        from core.solver.linear_static.nonlinear_engine import run_nonlinear_analysis
        raw = bar_model()
        raw['load_cases'] = [{'name':'A', 'type':'Nonlinear Static', 'loads':[['P',1.]], 'geom_nonlin':'P-Delta',
                             'nl_params': {'max_total_steps':2, 'iter_conv_tol':1e-9}},
                            {'name':'B', 'type':'Nonlinear Static', 'loads':[['P',.5]], 'geom_nonlin':'P-Delta',
                             'nl_params': {'max_total_steps':2, 'iter_conv_tol':1e-9, 'continue_from_case':'A'}}]
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            path, out = Path(directory)/'model.mf', Path(directory)/'model_A_results.json'
            path.write_text(json.dumps(raw))
            states = {}
            self.assertTrue(run_nonlinear_analysis(str(path),str(out),'A',case_states_out=states))
            a = json.loads(out.read_text())
            self.assertAlmostEqual(a['displacements']['10'][0], .1)
            self.assertTrue(run_nonlinear_analysis(str(path),str(out),'B',prior_case_state=states['A'],case_states_out=states))
            b = json.loads(out.read_text())
            self.assertAlmostEqual(b['displacements']['10'][0], .15)

    def test_full_runner_serializes_nonlinear_end_state(self):
        import json
        from pathlib import Path
        import tempfile
        from core.staged_analysis import new_stage
        from core.solver.staged_analysis import run_staged_analysis
        raw = bar_model()
        first, second = new_stage('Load'), new_stage('Increment')
        first.update(method='Nonlinear Static', settings={'geom_nonlin':'P-Delta', 'nl_params':{'max_total_steps':2}})
        second.update(method='Nonlinear Static', settings=copy.deepcopy(first['settings']),
                      actions=[{'op':'pattern','name':'P','factor':1.5}])
        raw['load_cases'] = [{'name':'Staged','type':'Staged Analysis','loads':[['P',1.]],
                              'staged_initial_active':['elements:5'], 'stages':[first,second]}]
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            path, out = Path(directory)/'model.mf', Path(directory)/'model_Staged_results.json'
            path.write_text(json.dumps(raw))
            self.assertTrue(run_staged_analysis(str(path),str(out),'Staged'))
            result = json.loads(out.read_text())
            self.assertEqual(len(result['stages']),2)
            self.assertAlmostEqual(result['displacements']['10'][0],.15)
            first_state = result['stages'][0]['state']['case_end_state']
            self.assertTrue(first_state['converged'])
            self.assertAlmostEqual(first_state['U_sys'][6], .1)

    def test_nonlinear_removal_without_added_load(self):
        raw = spring_model(True)
        settings = {'geom_nonlin':'P-Delta','nl_params':{'max_total_steps':2,'iter_conv_tol':1e-9}}
        _, state, _ = self.solve(raw,method='Nonlinear Static',settings=settings)
        raw['links'].pop()
        result, _, _ = self.solve(raw,state,method='Nonlinear Static',settings=settings)
        self.assertAlmostEqual(result['link_forces']['1'][0],100.)
        self.assertAlmostEqual(result['displacements']['10'][0],.1)

    def test_releases_offsets_and_identity_remapping(self):
        raw = bar_model()
        raw['elements'][0]['rel_i'][3] = True
        raw['elements'][0]['rel_j'][3] = True
        raw['elements'][0]['off_i'] = [.1,0.,0.]
        raw['elements'][0]['off_j'] = [.2,0.,0.]
        first, state, matrices = self.solve(raw)
        self.assertAlmostEqual(first['displacements']['10'][0],.11)
        self.assertEqual(matrices['5']['k'][3][3],0.)
        self.assertEqual(matrices['5']['k'][9][9],0.)
        raw['nodes'].append({'id':1,'x':5.,'y':2.,'z':1.,'restraints':[False]*6})
        raw['loads'][0]['fx']=150.
        second, _, _ = self.solve(raw,state)
        self.assertAlmostEqual(second['displacements']['10'][0],.165)
        self.assertAlmostEqual(second['element_forces']['5'][6],150.)

    def test_spring_support_installation_reactions_use_reference(self):
        raw = spring_model(False)
        for method in ('Linear Static','Nonlinear Static'):
            settings={'geom_nonlin':'P-Delta','nl_params':{'max_total_steps':2}} if method=='Nonlinear Static' else {}
            _, state, _ = self.solve(raw,method=method,settings=settings)
            added=copy.deepcopy(raw)
            added['nodes'][0]['spring_matrix']=np.diag([1000.,0.,0.,0.,0.,0.]).tolist()
            installed, state, _ = self.solve(added,state,method=method,settings=settings)
            self.assertAlmostEqual(installed['reactions']['10'][0],0.)
            added['loads'][0]['fx']=150.
            third, _, _ = self.solve(added,state,method=method,settings=settings)
            self.assertAlmostEqual(third['reactions']['10'][0],-25.)
            self.assertAlmostEqual(third['base_reaction']['Fx'],-150.)

    def test_plate_inactive_dofs_have_no_stabilizing_stiffness(self):
        raw = bar_model()
        raw['elements'] = []
        raw['nodes'] = [{'id':i+1,'x':x,'y':y,'z':0.,'restraints':[False,False,True,True,True,False]}
                        for i,(x,y) in enumerate([(0,0),(1,0),(1,1),(0,1)])]
        raw['area_sections']=[{'name':'plate','material':'E','shell_type':'Plate - Thin',
                               'membrane_thickness':.1,'bending_thickness':.1}]
        raw['area_elements']=[{'id':1,'node_ids':[1,2,3,4],'sec_name':'plate'}]
        raw['loads']=[]
        result,state,_=self.solve(raw)
        self.assertEqual(result['displacements']['2'],[0.]*6)
        raw['loads']=[{'type':'nodal','pattern':'P','node_id':2,'fx':1.,'fy':0.,'fz':0.,'mx':0.,'my':0.,'mz':0.}]
        with self.assertRaisesRegex(Exception,'disconnected|released'):
            self.solve(raw,state)

    def test_pdelta_bending_continuation_matches_one_shot(self):
        raw=bar_model(-20.)
        raw['nodes'][0]['restraints']=[False]*6
        raw['loads'][0]['fy']=1.
        settings={'geom_nonlin':'P-Delta','nl_params':{'max_total_steps':4,'iter_conv_tol':1e-9}}
        first,state,_=self.solve(raw,method='Nonlinear Static',settings=settings)
        same,state,_=self.solve(raw,state,method='Nonlinear Static',settings=settings)
        np.testing.assert_allclose(same['displacements']['10'],first['displacements']['10'],rtol=1e-8,atol=1e-10)
        raw['loads'][0]['fy']=2.
        continued,_,_=self.solve(raw,state,method='Nonlinear Static',settings=settings)
        one_shot,_,_=self.solve(raw,method='Nonlinear Static',settings=settings)
        np.testing.assert_allclose(continued['displacements']['10'],one_shot['displacements']['10'],rtol=1e-8,atol=1e-10)
        linear,_,_=self.solve(raw)
        self.assertGreater(abs(continued['displacements']['10'][1]),abs(linear['displacements']['10'][1]))

    def test_unloaded_floating_model_is_a_mechanism(self):
        raw=bar_model(0.)
        for node in raw['nodes']:
            node['restraints']=[False]*6
        for method in ('Linear Static','Nonlinear Static'):
            with self.assertRaisesRegex(Exception,'mechanism|singular'):
                self.solve(raw,method=method,settings={'geom_nonlin':'P-Delta'} if method=='Nonlinear Static' else {})

    def test_corotational_offsets_and_releases_reject_before_execution(self):
        raw=bar_model(0.)
        raw['elements'][0]['off_j']=[.1,0.,0.]
        with self.assertRaisesRegex(ValueError,'rigid offsets'):
            self.solve(raw,method='Nonlinear Static',settings={'geom_nonlin':'Large Displacements'})

    def test_linear_to_corotational_rejects_unverified_rotation_transform(self):
        raw=bar_model(1.)
        _,state,_=self.solve(raw)
        with self.assertRaisesRegex(ValueError,'rotation/reference'):
            self.solve(raw,state,method='Nonlinear Static',settings={'geom_nonlin':'Large Displacements'})

    def test_frozen_linear_spring_support_install_change_remove(self):
        raw=bar_model()
        settings={'geom_nonlin':'P-Delta','nl_params':{'max_total_steps':2}}
        _,state,_=self.solve(raw,method='Nonlinear Static',settings=settings)
        raw['nodes'][0]['spring_matrix']=np.diag([1000.,0.,0.,0.,0.,0.]).tolist()
        installed,state,_=self.solve(raw,state,settings={'frozen_history':True})
        self.assertAlmostEqual(installed['displacements']['10'][0],.1)
        self.assertAlmostEqual(installed['reactions']['10'][0],0.)
        raw['loads'][0]['fx']=150.
        loaded,state,_=self.solve(raw,state,settings={'frozen_history':True})
        self.assertAlmostEqual(loaded['displacements']['10'][0],.125)
        self.assertAlmostEqual(loaded['element_forces']['5'][6],125.)
        self.assertAlmostEqual(loaded['reactions']['10'][0],-25.)
        raw['nodes'][0]['spring_matrix'][0][0]=2000.
        changed,state,_=self.solve(raw,state,settings={'frozen_history':True})
        self.assertAlmostEqual(changed['displacements']['10'][0],7./60.)
        self.assertAlmostEqual(changed['element_forces']['5'][6],350./3.)
        raw['nodes'][0]['spring_matrix']=None
        removed,_,_=self.solve(raw,state,settings={'frozen_history':True})
        self.assertAlmostEqual(removed['displacements']['10'][0],.15)
        self.assertAlmostEqual(removed['element_forces']['5'][6],150.)

    def test_nonlinear_existing_driver_continuation(self):
        raw = bar_model()
        settings = {'geom_nonlin': 'P-Delta', 'nl_params': {'max_total_steps': 2, 'iter_conv_tol': 1e-9}}
        result, state, _ = self.solve(raw, method='Nonlinear Static', settings=settings)
        self.assertAlmostEqual(result['displacements']['10'][0], .1)
        raw['loads'][0]['fx'] = 150.
        second, state, _ = self.solve(raw, state, method='Nonlinear Static', settings=settings)
        self.assertAlmostEqual(second['displacements']['10'][0], .15)
        self.assertTrue(state['nonlinear'])

    def test_nonlinear_spring_installation_existing_driver(self):
        raw = spring_model(False)
        settings = {'geom_nonlin': 'P-Delta', 'nl_params': {'max_total_steps': 2, 'iter_conv_tol': 1e-9}}
        first, state, _ = self.solve(raw, method='Nonlinear Static', settings=settings)
        raw['links'].append({'id': 2, 'nodes': [10], 'prop_name': 'spring', 'beta': 0.})
        second, state, _ = self.solve(raw, state, method='Nonlinear Static', settings=settings)
        self.assertAlmostEqual(second['link_forces']['2'][0], 0.)
        raw['loads'][0]['fx'] = 150.
        third, _, _ = self.solve(raw, state, method='Nonlinear Static', settings=settings)
        self.assertAlmostEqual(third['link_forces']['1'][0], 125.)
        self.assertAlmostEqual(third['link_forces']['2'][0], 25.)


if __name__ == '__main__':
    unittest.main()
