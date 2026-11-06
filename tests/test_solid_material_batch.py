"""Precision and failure equivalence of array-backed solid material trials."""

from copy import deepcopy
import unittest
from unittest.mock import patch

import numpy as np

from core.solver.solid_elements.materials import (
    ConcreteDamage3D, J2Steel3D, LinearElastic3D, UniaxialSteel, UniaxialElastic,
    _spectral_positive, tensor_to_strain)
from core.solver.solid_elements.material_batch import (
    _spectral_positive_batch, pack_states, builtin_batch_material)
from core.solver.solid_elements.nonlinear_element import NonlinearTet10
from core.solver.solid_elements.total_lagrangian import TotalLagrangianTet10
from core.solver.solid_elements.embedded_reinforcement import EmbeddedBarSegment
from core.solver.solid_elements.solid_result_io import _json_value


def norm_difference(actual, expected):
    a,b = np.asarray(actual,dtype=float),np.asarray(expected,dtype=float)
    return float(np.linalg.norm(a-b)/max(float(np.linalg.norm(b)),np.finfo(float).tiny))


def compare_material(test, material, strains, old=None, h=None):
    states = [None]*len(strains) if old is None else old
    axial = hasattr(material,'integrate_scalar')
    original = [material.integrate_scalar(e,state) if axial else
                material.integrate(e,state,characteristic_length=h if np.ndim(h)==0 else h[i])
                for i,(e,state) in enumerate(zip(strains,states))]
    response = material.integrate_batch(strains,states,h)
    maximum = 0.
    for name in ('stress','tangent'):
        reference = np.array([getattr(r,name) for r in original])
        difference = norm_difference(getattr(response,name),reference)
        maximum = max(maximum,difference)
        test.assertLessEqual(difference,1e-10,name)
    for i,r in enumerate(original):
        for name,reference in (('state',r.state),('outputs',r.outputs)):
            actual = response.point_state(i) if name=='state' else response.point_outputs(i)
            test.assertEqual(set(actual),set(reference))
            for key,value in reference.items():
                difference = norm_difference(actual[key],value)
                maximum = max(maximum,difference)
                test.assertLessEqual(difference,1e-10,(name,key,i))
    return response,maximum


def coordinates(curved=False):
    corners = np.array([[0.,0.,0.],[.16,0.,0.],[0.,.13,0.],[0.,0.,.11]])
    pairs = ((0,1),(1,2),(2,0),(0,3),(1,3),(2,3))
    coords = np.vstack((corners,[(corners[a]+corners[b])/2 for a,b in pairs]))
    if curved:
        coords[4:] += np.random.default_rng(901).normal(scale=.0005,size=(6,3))
    return coords


class MaterialBatchTests(unittest.TestCase):
    def test_spectral_split_repeated_zero_and_threshold_cases_are_bitwise(self):
        eigenvalues = np.array([[0,0,0],[.001]*3,[-.001]*3,
            [.001,0,-.001],[.001,.001,0],[-.001,-.001,0],
            [.001,.001+.99e-12,-.002],[.001,.001+1.01e-12,-.002],
            [-1e-15,0,1e-15],[-1.,1.,2.],[-1e4,1e4,1e4+1e-9]])
        rng=np.random.default_rng(721)
        vectors=np.stack([np.linalg.qr(rng.normal(size=(3,3)))[0] for _ in eigenvalues])
        actual=_spectral_positive_batch(eigenvalues,vectors)
        expected=[_spectral_positive(v,q) for v,q in zip(eigenvalues,vectors)]
        np.testing.assert_array_equal(actual[0],np.array([r[0] for r in expected]))
        np.testing.assert_array_equal(actual[1],np.array([r[1] for r in expected]))

    def test_concrete_virgin_damaged_mixed_shear_and_nonsmooth_cases(self):
        rng=np.random.default_rng(9927)
        strains=np.vstack((rng.normal(scale=.002,size=(192,6)),np.zeros((1,6)),
            [.0002]*3+[0]*3,[-.0002]*3+[0]*3,[.0002,-.0002,0,0,0,0],
            [.0002,.0002,0,0,0,0],[0,0,0,.001,0,0],
            [1e-15,-1e-15,0,0,0,0],[.0002,.0002+.99e-12,-.0004,0,0,0]))
        observed=0.
        for nu in (0.,.2):
            law=ConcreteDamage3D(30e9,nu,3e6,30e6,100,12000)
            h=rng.uniform(.03,.13,len(strains))
            _,difference=compare_material(self,law,strains,h=h)
            observed=max(observed,difference)
            states=[None if i%4==0 else law.integrate(e*2,None,h[i]).state for i,e in enumerate(strains)]
            saved=deepcopy(states)
            response,difference=compare_material(self,law,strains,states,h)
            observed=max(observed,difference)
            self.assertEqual(states,saved)
            packed=pack_states(law,states)
            packed_response=law.integrate_batch(strains,packed,h)
            np.testing.assert_array_equal(response.stress,packed_response.stress)
            np.testing.assert_array_equal(response.tangent,packed_response.tangent)
            self.assertTrue(all(v.flags.c_contiguous for v in response.state.values()))
        print(f'Concrete batch maximum norm relative difference: {observed:.3g}')

    def test_j2_plastic_history_yield_boundary_hydrostatic_and_shear(self):
        law=J2Steel3D(200e9,.3,400e6,2e9)
        rng=np.random.default_rng(9221)
        yield_e=law.fy/law.E
        strains=np.vstack((rng.normal(scale=.003,size=(128,6)),
            [.02]*3+[0]*3,[0,0,0,.012,0,0],
            [yield_e,-.3*yield_e,-.3*yield_e,0,0,0],np.zeros((1,6))))
        _,virgin=compare_material(self,law,strains)
        old=[law.integrate(e*2).state for e in strains]
        saved=deepcopy(old)
        response,damaged=compare_material(self,law,strains,old)
        for a,b in zip(old,saved):
            np.testing.assert_array_equal(a['plastic_strain'],b['plastic_strain'])
            self.assertEqual(a['equivalent_plastic_strain'],b['equivalent_plastic_strain'])
        states=response.state_dicts()
        if len(states)>1:
            self.assertFalse(np.shares_memory(states[0]['plastic_strain'],states[1]['plastic_strain']))
        print(f'J2 batch maximum norm relative difference: {max(virgin,damaged):.3g}')

    def test_j2_history_deviatoric_admissibility_boundary_matches_scalar(self):
        law=J2Steel3D(200e9,.3,400e6,2e9)
        center=1.+np.sqrt(2.)*1e-10
        values=[center]
        above,below=center,center
        for _ in range(12):
            above=np.nextafter(above,np.inf)
            below=np.nextafter(below,-np.inf)
            values.extend((above,below))
        for value in values:
            state={'plastic_strain':np.array([value,-1.,0.,0.,0.,0.]),'equivalent_plastic_strain':0.}
            try:
                expected=law.integrate(np.zeros(6),state)
            except ValueError as expected:
                with self.assertRaises(ValueError) as actual:
                    law.integrate_batch(np.zeros((1,6)),[state])
                self.assertEqual(str(actual.exception),str(expected))
            else:
                actual=law.integrate_batch(np.zeros((1,6)),[state])
                self.assertLessEqual(norm_difference(actual.stress[0],expected.stress),1e-10)
                self.assertLessEqual(norm_difference(actual.tangent[0],expected.tangent),1e-10)

    def test_elastic_and_axial_cyclic_steel_point_sources(self):
        compare_material(self,LinearElastic3D(31e9,.23),np.random.default_rng(18).normal(scale=.001,size=(100,6)))
        for law in (UniaxialElastic(200e9),UniaxialSteel(200e9,400e6,2e9)):
            strains=np.array([0.,.001,.006,.005,.003,-.006,-.005,.008])
            states=[law.integrate_scalar(e*1.5).state for e in strains]
            response,_=compare_material(self,law,strains,states)
            self.assertEqual(len(response.point_data().state_dicts()),len(strains))

    def test_invalid_inputs_preserve_scalar_exception_types_messages_and_order(self):
        concrete=ConcreteDamage3D(30e9,.2,3e6,30e6,100,12000)
        j2=J2Steel3D(200e9,.3,400e6,2e9)
        axial=UniaxialSteel(200e9,400e6,2e9)
        cases=[(concrete,[np.zeros(6)],None,None),
            (concrete,[np.zeros(6)],None,[0.]),
            (concrete,[np.zeros(6)],None,[-.1]),
            (concrete,[np.zeros(6)],None,[2.]),
            (concrete,[np.zeros(6)],[{'kappa_t':-1.}],[.1]),
            (concrete,[np.zeros(6)],[{'kappa_c':np.inf}],[.1]),
            (concrete,[np.zeros(6)],[{'characteristic_length':.2}],[.1]),
            (concrete,[[np.nan]*6],None,[.1]),
            (concrete,[np.zeros(6),np.zeros(6)],[{'kappa_t':-1.},None],[.1,0.]),
            (j2,[np.zeros(6)],[{'plastic_strain':[1,0,0,0,0,0]}],None),
            (j2,[np.zeros(6)],[{'plastic_strain':[0]*5}],None),
            (j2,[np.zeros(6)],[{'equivalent_plastic_strain':-1.}],None),
            (axial,[0.],[{'plastic_strain':np.nan}],None),
            (axial,[np.inf],None,None),
            (axial,[0.],[{'equivalent_plastic_strain':-1.}],None)]
        for law,strains,old,h in cases:
            states=[None]*len(strains) if old is None else old
            with self.subTest(law=type(law).__name__,old=old,h=h):
                try:
                    for i,(e,state) in enumerate(zip(strains,states)):
                        if hasattr(law,'integrate_scalar'): law.integrate_scalar(e,state)
                        else: law.integrate(e,state,None if h is None else h[i])
                except Exception as expected:
                    with self.assertRaises(type(expected)) as actual:
                        law.integrate_batch(strains,old,h)
                    self.assertEqual(str(actual.exception),str(expected))
                else:
                    self.fail('Oracle case did not raise')

    def test_private_and_custom_scalar_hooks_are_respected(self):
        law=ConcreteDamage3D(30e9,.2,3e6,30e6,100,12000)
        original=law._damage
        calls=[]
        def altered(k,s,l):
            calls.append(k)
            return original(k,s,l)
        law._damage=altered
        self.assertFalse(builtin_batch_material(law))
        compare_material(self,law,np.array([[.001,0,0,0,0,0],[0,0,0,0,0,0]]),h=.1)
        self.assertEqual(len(calls),8)


class MaterialBatchElementTests(unittest.TestCase):
    def test_batch_trials_defer_diagnostics_dictionary_conversion_and_deepcopy(self):
        for kind in (NonlinearTet10,TotalLagrangianTet10):
            element=kind(coordinates(),ConcreteDamage3D(30e9,.2,3e6,30e6,100,12000),'keast14')
            u=np.random.default_rng(5).normal(scale=.00001,size=30)
            with patch('core.solver.solid_elements.material_batch.deepcopy',side_effect=AssertionError('deepcopy in hot path')):
                with patch('numpy.linalg.eigvalsh',side_effect=AssertionError('eager record diagnostics')):
                    response=element.evaluate_batch_trial(u)
            self.assertIsNone(response._integration_points)
            self.assertIsNone(response._trial_states)
            source=response._state_source
            self.assertFalse(hasattr(source,'tangent'))
            self.assertFalse(hasattr(source,'stress'))
            with patch('numpy.linalg.eigvalsh',wraps=np.linalg.eigvalsh) as diagnostics:
                element.commit(response)
                self.assertEqual(diagnostics.call_count,0)
                element.result_record(8)
                self.assertEqual(diagnostics.call_count,2*14)

    def test_deformation_and_overridden_material_hooks_match_scalar(self):
        element=TotalLagrangianTet10(coordinates(),ConcreteDamage3D(30e9,.2,3e6,30e6,100,12000),'keast14')
        invalid=-2*element.kinematics.coords
        for u in (invalid.ravel(),np.full(30,np.nan),np.zeros(29)):
            with self.assertRaises(ValueError) as scalar: element.evaluate(u)
            with self.assertRaises(type(scalar.exception)) as batch: element.evaluate_batch_trial(u)
            self.assertEqual(str(scalar.exception),str(batch.exception))
        calls=[]
        original=element.material_response
        def hook(strain,q):
            calls.append(q)
            return original(strain,q)
        element.material_response=hook
        u=np.zeros(30)
        expected=element.evaluate(u)
        actual=element.evaluate_batch_trial(u)
        self.assertEqual(len(calls),28)
        np.testing.assert_array_equal(expected.stiffness,actual.stiffness)
        self.assertEqual(_json_value(element.result_record(8,expected)),_json_value(element.result_record(8,actual)))

    def test_elements_and_embedded_bars_preserve_full_records_and_lazy_states(self):
        rng=np.random.default_rng(1182)
        maximum=0.
        for kind in (NonlinearTet10,TotalLagrangianTet10):
            for curved in (False,True):
                for quadrature in ('four','keast14'):
                    for law in (ConcreteDamage3D(30e9,.2,3e6,30e6,100,12000),J2Steel3D(200e9,.3,400e6,2e9),LinearElastic3D(30e9,.2)):
                        element=kind(coordinates(curved),law,quadrature)
                        for damaged in (False,True):
                            u=rng.normal(scale=.00002,size=30)
                            if damaged: element.commit(element.evaluate(u*3))
                            expected=element.evaluate(u)
                            actual=element.evaluate_batch_trial(u)
                            self.assertIsNone(actual._trial_states)
                            for key in ('stiffness','internal_force'):
                                difference=norm_difference(getattr(actual,key),getattr(expected,key))
                                maximum=max(maximum,difference)
                                self.assertLessEqual(difference,1e-10)
                            reference_record=element.result_record(8,expected)
                            actual_record=element.result_record(8,actual)
                            self.assertEqual(_json_value(reference_record),_json_value(actual_record))
                            self.assertEqual(len(actual.trial_states),len(expected.trial_states))
                        for steel in (UniaxialSteel(200e9,400e6,2e9),UniaxialElastic(200e9)):
                            corners=element.kinematics.coords[:4]
                            bar=EmbeddedBarSegment(element,np.array([.45,.2,.2,.15]) @ corners,
                                np.array([.2,.45,.2,.15]) @ corners,.0002,steel)
                            u=rng.normal(scale=.0001,size=30)
                            bar.commit(bar.evaluate(u*2))
                            expected,actual=bar.evaluate(u),bar.evaluate_batch_trial(u)
                            self.assertIsNone(actual._trial_states)
                            for key in ('stiffness','internal_force'):
                                difference=norm_difference(getattr(actual,key),getattr(expected,key))
                                maximum=max(maximum,difference)
                                self.assertLessEqual(difference,1e-10)
                            self.assertEqual(_json_value(bar.result_record(8,actual)),_json_value(bar.result_record(8,expected)))
        print(f'Material-batched element/bar maximum norm relative difference: {maximum:.3g}')

    def test_cached_histories_detect_nested_scalar_and_j2_array_edits(self):
        for law in (ConcreteDamage3D(30e9,.2,3e6,30e6,100,12000),J2Steel3D(200e9,.3,400e6,2e9)):
            element=NonlinearTet10(coordinates(),law)
            u=np.random.default_rng(1928).normal(scale=.00002,size=30)
            element.commit(element.evaluate(u))
            element.evaluate_batch_trial(u)
            if isinstance(law,ConcreteDamage3D): element.committed_states[0]['kappa_t'] *= 2
            else: element.committed_states[0]['plastic_strain'][3] += .0001
            expected,actual=element.evaluate(u),element.evaluate_batch_trial(u)
            np.testing.assert_array_equal(expected.stiffness,actual.stiffness)
            np.testing.assert_array_equal(expected.internal_force,actual.internal_force)
            element.committed_states[0]={'kappa_t':-1.} if isinstance(law,ConcreteDamage3D) else {'plastic_strain':[1,0,0,0,0,0]}
            with self.assertRaises(ValueError) as oracle: element.evaluate(u)
            with self.assertRaises(ValueError) as batch: element.evaluate_batch_trial(u)
            self.assertEqual(str(oracle.exception),str(batch.exception))


if __name__=='__main__':
    unittest.main()
