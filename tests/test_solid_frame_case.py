"""Read the user's existing cyclic frame .mf cases without running1000 steps."""

from copy import copy,deepcopy
import contextlib
import hashlib
import io
from pathlib import Path
import unittest

import numpy as np
from numpy.testing import assert_allclose

from core.solver.solid_elements.frame_case import plan_solid_case,resolve_case_chain,select_saved_steps,SolidCasePlan
from core.solver.solid_elements.nonlinear_solver import NewtonOptions
from core.solver.solid_elements.solid_data_manager import SolidDataManager
from core.solver.solid_elements.solid_mesher import SolidMesher


class ExistingFrameCaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root=Path(__file__).resolve().parents[1]
        # These exact assertions describe the frozen 1,000-step fixture. The editable
        # validation example also has a separate test that opens and meshes it.
        cls.path=root/'tests'/'fixtures'/'solid_existing_beam.mf'
        if hashlib.sha256(cls.path.read_bytes()).hexdigest() != '0b8b87cb036180ae23dc9590168e2ca4f6837cfed7fb0ff8d1472f6955d37ea8':
            raise AssertionError('Frozen 1000-increment beam fixture has changed')
        cls.original_hash=hashlib.sha256(cls.path.read_bytes()).hexdigest()
        cls.base=SolidDataManager(str(cls.path))
        with contextlib.redirect_stdout(io.StringIO()):
            cls.base.process_all('GRAV')
            SolidMesher(cls.base,mesh_size=.8).mesh_all()

    def setUp(self):
        self.dm=copy(self.base); self.dm.raw=deepcopy(self.base.raw)
        self.dm.solid_load_transfer=copy(self.base.solid_load_transfer)
        self.dm.solid_load_transfer.dm=self.dm
        self.dm.solid_load_transfer.members={}

    def resultant(self,vector):
        xyz=np.array([node['coords'] for node in self.dm.nodes])
        forces=vector[:len(xyz)*3].reshape(-1,3)
        return forces.sum(axis=0),np.cross(xyz,forces).sum(axis=0)

    def test_actual_cyclic_case_chain_and1000_saved_increments(self):
        before=deepcopy(self.dm.raw)
        chain=resolve_case_chain(self.dm.raw,'GRAV-3')
        self.assertEqual([case['name'] for case in chain],['GRAV','GRAV-1','GRAV-2','GRAV-3'])
        for name,target,predecessor,sign in [('GRAV',-.03,None,-1.),('GRAV-1',.03,'GRAV',1.),
                                             ('GRAV-2',-.03,'GRAV-1',-1.),('GRAV-3',.03,'GRAV-2',1.)]:
            with self.subTest(case=name):
                plan=plan_solid_case(self.dm,name)
                self.assertEqual(len(plan.load_factors),1000)
                self.assertEqual(plan.load_factors[0],.001); self.assertEqual(plan.load_factors[-1],1.)
                self.assertEqual(plan.options.max_iterations,40)
                self.assertEqual(plan.options.relative_force_tolerance,1e-4)
                self.assertEqual(plan.options.line_search_steps,1)
                self.assertFalse(plan.options.line_search)
                self.assertEqual(plan.options.minimum_step,1e-4)
                self.assertEqual(plan.target_displacement,target)
                self.assertEqual(plan.control_tolerance,1e-6)
                self.assertEqual(plan.continue_from_case,predecessor)
                self.assertEqual(plan.load_application,'Displacement Control')
                self.assertTrue(plan.geometric_nonlinearity)
                self.assertEqual(plan.kinematics,'total_lagrangian')
                self.assertEqual(plan.results_saved,'Multiple States')
                self.assertEqual((plan.min_saved_states,plan.max_saved_states),(1000,1000))
                self.assertFalse(plan.save_positive_disp_only)
                F,M=self.resultant(plan.reference_load)
                assert_allclose(F,[0.,0.,sign*100000.],atol=2e-7)
                assert_allclose(M,[0.,-12*sign*100000.,0.],atol=2e-6)
                assert_allclose(self.resultant(plan.control_vector)[0],[0.,0.,1.],atol=1e-12)
                assert_allclose(plan.reference_load,sign*100000*plan.control_vector,atol=1e-8)
        self.assertEqual(self.dm.raw,before)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),self.original_hash)

    def test_joint_control_is_true_work_conjugate_section_average(self):
        plan=plan_solid_case(self.dm,'GRAV')
        xyz=np.array([node['coords'] for node in self.dm.nodes])
        # An affine field at x12 has exactly the source joint's displacement,
        # independent of irregular face-node spacing and negative corner weights.
        u=np.zeros(self.dm.total_dofs)
        u[:3*len(xyz)]=(xyz @ np.array([[.001,0.,0.],[0.,.002,0.],[.003,0.,.004]]).T).ravel()
        self.assertAlmostEqual(plan.control_vector @ u,.003*12+.004*3,places=13)

    def test_linear_dead_case_selfweight_is_independent_of_current_active_case(self):
        # No raw selfweight is needed from the previously meshed GRAV case;
        # planning DEAD must integrate that case's own pattern multiplier once.
        before=deepcopy(self.dm.raw)
        plan=plan_solid_case(self.dm,'DEAD')
        self.assertEqual(len(plan.load_factors),1); self.assertFalse(plan.geometric_nonlinearity)
        self.assertIsNone(plan.control_vector)
        rho=next(mat['rho'] for mat in self.dm.raw['materials'] if mat['name']=='C30')
        multiplier=next(p['sw_mult'] for p in self.dm.raw['load_patterns'] if p['name']=='DEAD')
        weight=rho*12*.3*.6*multiplier
        F,M=self.resultant(plan.reference_load)
        assert_allclose(F,[0.,0.,-weight],atol=2e-6)
        assert_allclose(M,[0.,12*weight,0.],atol=3e-5)
        self.assertEqual(self.dm.raw,before)
        self.dm.raw['loads'].append(dict(type='nodal',pattern='DEAD',node_id=self.dm.nodes[0]['id'],
                                        fz=1e10,_solid_self_weight=True))
        assert_allclose(plan_solid_case(self.dm,'DEAD').reference_load,plan.reference_load,atol=0.)

    def test_geometry_requests_are_translated_truthfully_or_rejected(self):
        case=next(c for c in self.dm.raw['load_cases'] if c['name']=='GRAV')
        for value,flag in [('None',False),('P-Delta',True),('Large Displacements',True),('Corotational',True)]:
            case['geom_nonlin']=value
            plan=plan_solid_case(self.dm,'GRAV')
            self.assertEqual(plan.geometric_nonlinearity,flag)
        case['geom_nonlin']='Invented formulation'
        with self.assertRaisesRegex(ValueError,'geometric request'): plan_solid_case(self.dm,'GRAV')

    def test_saved_case_invalid_controls_and_chains_fail_explicitly(self):
        with self.assertRaises(ValueError): plan_solid_case(self.dm,'MODAL')
        with self.assertRaises(ValueError): plan_solid_case(self.dm,'MISSING')
        case=next(c for c in self.dm.raw['load_cases'] if c['name']=='GRAV')
        original=deepcopy(case['nl_params'])
        for key,value in [('disp_control_dof','R1'),('disp_control_node_id',999),
                          ('max_total_steps',0),('iter_conv_tol',0.),('load_application','ArcLength')]:
            case['nl_params']=deepcopy(original); case['nl_params'][key]=value
            with self.subTest(key=key):
                with self.assertRaises(ValueError): plan_solid_case(self.dm,'GRAV')
        case['nl_params']=deepcopy(original); case['nl_params']['continue_from_case']='GRAV-3'
        with self.assertRaisesRegex(ValueError,'Cyclic'): resolve_case_chain(self.dm.raw,'GRAV-3')
        case['nl_params']['continue_from_case']='MISSING'
        with self.assertRaisesRegex(ValueError,'Unknown'): resolve_case_chain(self.dm.raw,'GRAV')

    def test_incompatible_case_geometry_is_detected_before_solving(self):
        case=next(c for c in self.dm.raw['load_cases'] if c['name']=='GRAV-1')
        case['geom_nonlin']='None'
        with self.assertRaisesRegex(ValueError,'mixes small-strain'):
            resolve_case_chain(self.dm.raw,'GRAV-3')

    def test_case_specific_nonzero_selfweight_scales_pattern_and_case_once(self):
        self.dm.elements=[dict(element,material=dict(element['material'],rho=24000.))
                          for element in self.dm.elements]
        next(p for p in self.dm.raw['load_patterns'] if p['name']=='DEAD')['sw_mult']=3.
        next(c for c in self.dm.raw['load_cases'] if c['name']=='DEAD')['loads']=[['DEAD',2.]]
        before=deepcopy(self.dm.raw)
        plan=plan_solid_case(self.dm,'DEAD')
        weight=24000.*12*.3*.6*3.*2.
        F,M=self.resultant(plan.reference_load)
        assert_allclose(F,[0.,0.,-weight],atol=1e-5)
        assert_allclose(M,[0.,12*weight,0.],atol=1e-4)
        self.assertEqual(self.dm.raw,before)


class SavedSolidStatesTests(unittest.TestCase):
    def plan(self,**overrides):
        values=dict(name='C',case_type='Nonlinear Static',patterns={},options=NewtonOptions(),
                    load_factors=np.array([1.]),reference_load=np.zeros(1),results_saved='Multiple States')
        values.update(overrides)
        return SolidCasePlan(**values)

    def test_bounded_sampling_preserves_existing_endpoints_without_mutation(self):
        steps=[dict(path_factor=i/10,displacements=[float(i)]) for i in range(11)]
        before=deepcopy(steps)
        selected=select_saved_steps(self.plan(max_saved_states=4,min_saved_states=4),steps)
        self.assertEqual(len(selected),4)
        self.assertIs(selected[0],steps[0]); self.assertIs(selected[-1],steps[-1])
        self.assertEqual([step['path_factor'] for step in selected],[0.,.3,.7,1.])
        self.assertEqual(steps,before)

    def test_zero_negative_limit_keep_all_and_minimum_does_not_invent_states(self):
        steps=[dict(path_factor=.5),dict(path_factor=1.)]
        for maximum in (0,-1,1000):
            selected=select_saved_steps(self.plan(max_saved_states=maximum,min_saved_states=1000),steps)
            self.assertEqual(selected,steps)

    def test_final_only_and_one_state_limit_preserve_final_snapshot(self):
        steps=[dict(path_factor=.5,displacements=[.1]),dict(path_factor=1.,displacements=[.2])]
        for plan in (self.plan(results_saved='Final State Only'),self.plan(max_saved_states=1)):
            self.assertEqual(select_saved_steps(plan,steps),[steps[-1]])

    def test_positive_only_is_rejected_without_ambiguous_history_filtering(self):
        with self.assertRaisesRegex(ValueError,'Positive-only'):
            select_saved_steps(self.plan(save_positive_disp_only=True),[dict(path_factor=1.)])


if __name__=='__main__': unittest.main()
