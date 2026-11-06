"""Actual .mf frame→Gmsh→Tet10 load-transfer checks, independent of frame FEFs."""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
from numpy.testing import assert_allclose

from core.solver.solid_elements.solid_data_manager import SolidDataManager
from core.solver.solid_elements.solid_mesher import SolidMesher


def frame_model(p1=(0.,0.,0.), p2=(1.,0.,0.), **properties):
    """Ordinary editable frame file schema: no native solid authoring keys."""
    return {
        'nodes':[dict(id=i+1,x=p[0],y=p[1],z=p[2],restraints=[i==0]*6)
                 for i,p in enumerate((p1,p2))],
        'materials':[dict(name='C',type='Concrete',E=30e9,nu=.2,rho=24000.)],
        'sections':[dict(name='RECT',type='rectangular',mat_name='C',b=.2,h=.3)],
        'elements':[dict(id=17,n1_id=1,n2_id=2,sec_name='RECT',beta=0.,cardinal=10,
                         off_i=[0.,0.,0.],off_j=[0.,0.,0.],**properties)],
        'load_patterns':[dict(name='D',sw_mult=0.),dict(name='L',sw_mult=0.)],
        'load_cases':[dict(name='C1',type='Linear Static',loads=[['D',2.],['L',-.5]])],
        'loads':[],
    }


class FrameToTet10LoadsTests(unittest.TestCase):
    def mesh(self, data):
        directory=tempfile.TemporaryDirectory(); self.addCleanup(directory.cleanup)
        path=Path(directory.name)/'editable_beam.mf'
        path.write_text(json.dumps(data),encoding='utf-8')
        dm=SolidDataManager(str(path))
        with contextlib.redirect_stdout(io.StringIO()):
            dm.process_all('C1')
            SolidMesher(dm,mesh_size=.22).mesh_all()
        self.assertGreater(len(dm.elements),0)
        return dm

    def resultant(self, dm, vector):
        forces=vector[:3*len(dm.nodes)].reshape(-1,3)
        xyz=np.array([node['coords'] for node in dm.nodes])
        return forces.sum(axis=0),np.cross(xyz,forces).sum(axis=0)

    def check(self, dm, force, moment):
        vector=dm.build_load_vector()
        F,M=self.resultant(dm,vector)
        assert_allclose(F,force,rtol=2e-10,atol=2e-9)
        assert_allclose(M,moment,rtol=2e-10,atol=2e-9)
        self.assertTrue(np.all(np.isfinite(vector)))
        return vector

    def test_uniform_all_components_and_single_case_factor(self):
        data=frame_model()
        data['loads']=[dict(type='member_dist',element_id=17,pattern='D',coord='Global',
                            wx=13.,wy=-29.,wz=71.)]
        dm=self.mesh(data)
        vector=self.check(dm,[26.,-58.,142.],[0.,-71.,-29.])
        # Quadratic trial displacement u_z=x² must see ∫71*2*x² dx.
        # Its section interpolation is exact; equal tributary shares are not.
        xyz=np.array([node['coords'] for node in dm.nodes])
        u=np.zeros(dm.total_dofs); u[2:3*len(dm.nodes):3]=xyz[:,0]**2
        self.assertAlmostEqual(float(vector @ u),142./3,places=10)
        assert_allclose(dm.build_load_vector(),vector,rtol=0,atol=0)
        self.assertEqual(dm.raw['loads'],data['loads'])

    def test_varying_partial_span_absolute_and_repeated_knots(self):
        data=frame_model(p2=(2.,0.,0.))
        # A .25..1.6m profile, with a discontinuity at .9m. Stored magnitudes
        # are signed; unrelated wx/wy/wz reference values are not added again.
        knots=[.25,.6,.9,.9,1.2,1.6]; magnitudes=[0.,-20.,-5.,-12.,-7.,0.]
        data['loads']=[dict(type='member_dist',element_id=17,pattern='D',coord='Global',
                            wx=999.,wz=-20.,distances=knots,magnitudes=magnitudes,
                            is_relative=False,load_direction='Gravity',load_type='Force')]
        dm=self.mesh(data)
        total=0.; first=0.; quadratic=0.
        xi,wi=np.polynomial.legendre.leggauss(3)
        for a,b,ma,mb in zip(knots[:-1],knots[1:],magnitudes[:-1],magnitudes[1:]):
            if b==a: continue
            for q,w in zip(xi,wi):
                s=(a+b)/2+(b-a)*q/2; value=2*(ma+(mb-ma)*(s-a)/(b-a))
                total+=value*w*(b-a)/2
                first+=s*value*w*(b-a)/2
                quadratic+=s*s*value*w*(b-a)/2
        vector=self.check(dm,[0.,0.,total],[0.,-first,0.])
        u=np.zeros(dm.total_dofs)
        u[2:3*len(dm.nodes):3]=np.array([n['coords'][0]**2 for n in dm.nodes])
        self.assertAlmostEqual(float(vector @ u),quadratic,places=9)

    def test_exact_point_force_and_moment_between_mesh_stations(self):
        data=frame_model()
        data['loads']=[dict(type='member_point',element_id=17,pattern='D',coord='Global',
                            force=123.,dist=.371234,is_rel=True,dir='Gravity',l_type='Force'),
                       dict(type='member_point',element_id=17,pattern='L',coord='Global',
                            force=47.,dist=.62345,is_rel=False,dir='X',l_type='Moment')]
        dm=self.mesh(data)
        vector=self.check(dm,[0.,0.,-246.],[-23.5,246.*.371234,0.])
        # Rigid rotation virtual work proves moments were not discarded.
        rotation=np.array([.14,-.07,.03]); xyz=np.array([n['coords'] for n in dm.nodes])
        u=np.zeros(dm.total_dofs); u[:3*len(xyz)]=np.cross(rotation,xyz).ravel()
        self.assertAlmostEqual(vector @ u,np.dot(rotation,[-23.5,246.*.371234,0.]),places=10)

    def test_nodal_resultants_preserve_original_joint_with_offset_and_cardinal(self):
        data=frame_model(p1=(.3,-.2,.6),p2=(1.3,.2,1.1))
        data['elements'][0].update(beta=31.,cardinal=1,off_i=[.02,.04,-.03],off_j=[-.01,.06,.04])
        data['loads']=[dict(type='nodal',node_id=2,pattern='D',fx=50.,fy=-30.,fz=80.,mx=7.,my=-9.,mz=11.)]
        dm=self.mesh(data)
        force=2*np.array([50.,-30.,80.]); moment=2*np.array([7.,-9.,11.])+np.cross([1.3,.2,1.1],force)
        self.check(dm,force,moment)
        self.assertEqual(dm.raw['loads'],data['loads'])

    def test_inclined_local_loads_and_projected_global_load(self):
        data=frame_model(p1=(.1,.2,-.3),p2=(.9,.8,.4))
        data['elements'][0].update(beta=23.,cardinal=9,off_i=[.02,.01,0.],off_j=[.02,.01,0.])
        data['loads']=[dict(type='member_dist',element_id=17,pattern='D',coord='Local',
                            wx=11.,wy=-17.,wz=31.),
                       dict(type='member_dist',element_id=17,pattern='L',coord='Global',
                            wx=3.,wy=4.,wz=-8.,projected=True)]
        dm=self.mesh(data)
        # Independently construct the axis basis using the repository rotation
        # contract already verified by protected node-order tests.
        from core.solver.linear_static.element_library import get_rotation_matrix
        p1=np.array([.12,.21,-.3]); p2=np.array([.92,.81,.4])
        L=np.linalg.norm(p2-p1); R=get_rotation_matrix(p1,p2,23.)
        force=2*L*(R.T @ [11.,-17.,31.])-.5*np.linalg.norm((p2-p1)[:2])*np.array([3.,4.,-8.])
        self.check(dm,force,np.cross((p1+p2)/2,force))

    def test_relative_varying_distributed_moment(self):
        data=frame_model(p2=(1.5,0.,0.))
        data['loads']=[dict(type='member_dist',element_id=17,pattern='D',coord='Global',
                            wx=0.,wy=0.,wz=0.,distances=[.2,.4,.8],magnitudes=[0.,9.,3.],
                            is_relative=True,load_direction='Y',load_type='Moment')]
        dm=self.mesh(data)
        integral=2*1.5*((.4-.2)*9/2+(.8-.4)*(9+3)/2)
        self.check(dm,[0.,0.,0.],[0.,integral,0.])

    def test_consistent_self_weight_combined_with_beam_loads(self):
        data=frame_model(p1=(.1,.2,.3),p2=(1.1,.2,.3))
        data['load_patterns'][0]['sw_mult']=1.5
        data['loads']=[dict(type='member_point',element_id=17,pattern='L',coord='Global',
                            force=30.,dist=.6,is_rel=True,dir='Z',l_type='Force')]
        dm=self.mesh(data)
        weight=24000*.2*.3*1.5*2
        force=np.array([0.,0.,-weight-15.])
        moment=np.cross([.6,.2,.3],[0.,0.,-weight])+np.cross([.7,.2,.3],[0.,0.,-15.])
        first=self.check(dm,force,moment)
        dm._generate_self_weight()
        assert_allclose(dm.build_load_vector(),first,rtol=0,atol=1e-12)

    def test_invalid_loads_fail_instead_of_snap_or_silent_drop(self):
        data=frame_model(); dm=self.mesh(data)
        variants=[dict(type='member_point',pattern='D',element_id=17,force=10.,dist=1.1,is_rel=True,dir='Z'),
                  dict(type='member_dist',pattern='D',element_id=999,wz=-10.),
                  dict(type='nodal',pattern='D',node_id=888,fx=10.),
                  dict(type='member_dist',pattern='D',element_id=17,magnitudes=[1.,2.],distances=[.7,.2]),
                  dict(type='member_temperature',pattern='D',element_id=17)]
        for load in variants:
            with self.subTest(load=load):
                dm.raw['loads']=[load]
                with self.assertRaises(ValueError): dm.build_load_vector()

    def test_polygon_section_holes_and_concave_outline(self):
        cases=[dict(name='RECT',type='tube',mat_name='C',b=.2,d=.3,tf=.04,tw=.03),
               dict(name='RECT',type='arbitrary',mat_name='C',
                    vertices=[[-.1,-.15],[.1,-.15],[.1,-.06],[-.025,-.06],[-.025,.15],[-.1,.15]])]
        for section in cases:
            with self.subTest(section=section['type']):
                data=frame_model(); data['sections']=[section]
                data['loads']=[dict(type='member_point',element_id=17,pattern='D',coord='Global',
                                    force=33.,dist=.53,is_rel=True,dir='Y',l_type='Force'),
                               dict(type='member_point',element_id=17,pattern='D',coord='Global',
                                    force=7.,dist=.53,is_rel=True,dir='X',l_type='Moment')]
                dm=self.mesh(data)
                self.check(dm,[0.,66.,0.],[14.,0.,.53*66.])

    def test_selected_submodel_excludes_other_members_loads(self):
        data=frame_model()
        data['nodes']+= [dict(id=3,x=0.,y=1.,z=0.,restraints=[False]*6),
                        dict(id=4,x=1.,y=1.,z=0.,restraints=[False]*6)]
        second=dict(data['elements'][0]); second.update(id=27,n1_id=3,n2_id=4)
        data['elements'].append(second)
        data['loads']=[dict(type='member_point',element_id=17,pattern='D',force=11.,dist=.5,is_rel=True,dir='Z'),
                       dict(type='member_point',element_id=27,pattern='D',force=99.,dist=.5,is_rel=True,dir='Z'),
                       dict(type='nodal',node_id=4,pattern='D',fx=99.)]
        directory=tempfile.TemporaryDirectory(); self.addCleanup(directory.cleanup)
        path=Path(directory.name)/'frame_submodel.mf'; path.write_text(json.dumps(data),encoding='utf-8')
        dm=SolidDataManager(str(path))
        with contextlib.redirect_stdout(io.StringIO()):
            dm.process_all('C1'); SolidMesher(dm,mesh_size=.22).mesh_subset([17])
        self.check(dm,[0.,0.,22.],[0.,-11.,0.])
        self.assertEqual(dm.raw['loads'],data['loads'])

    def test_curved_section_load_mapping_fails_explicitly(self):
        data=frame_model(); data['sections']=[dict(name='RECT',type='circular',mat_name='C',d=.2)]
        data['loads']=[dict(type='member_point',element_id=17,pattern='D',force=10.,dist=.5,is_rel=True,dir='Z')]
        dm=self.mesh(data)
        with self.assertRaisesRegex(ValueError,'curved circular/pipe'):
            dm.build_load_vector()


if __name__=='__main__':
    unittest.main()
