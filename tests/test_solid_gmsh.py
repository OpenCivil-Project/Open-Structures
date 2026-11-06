"""Actual Gmsh Tet10 node-order and production extraction regressions."""

from types import SimpleNamespace
import unittest
import numpy as np
from numpy.testing import assert_allclose

from core.solver.solid_elements.tet10 import EDGES, Tet10Kinematics
from core.solver.solid_elements.solid_element_library import get_tet10_stiffness_matrix


class GmshTet10Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import gmsh
        except ImportError as exc:
            raise unittest.SkipTest(f"Existing Gmsh is unavailable: {exc}")
        cls.gmsh=gmsh

    def setUp(self):
        self.gmsh.initialize()
        self.gmsh.option.setNumber("General.Terminal",0)

    def tearDown(self):
        self.gmsh.finalize()

    def test_installed_gmsh_reference_node_coordinates(self):
        properties=self.gmsh.model.mesh.getElementProperties(11)
        self.assertEqual(properties[1:4],(3,2,10))
        coordinates=np.asarray(properties[4]).reshape(10,3)
        # Determine every midside's actual edge from Gmsh's own reference
        # coordinates, independently of any documentation or mesh convention.
        actual=[]
        for node in coordinates[4:]:
            pairs=[(a,b) for a in range(4) for b in range(a+1,4)
                   if np.allclose(node,(coordinates[a]+coordinates[b])/2,rtol=0,atol=1e-14)]
            self.assertEqual(len(pairs),1)
            actual.append(pairs[0])
        self.assertEqual(actual,[(0,1),(1,2),(0,2),(0,3),(2,3),(1,3)])
        print(f"Gmsh {self.gmsh.__version__} Tet10 edges: {actual}")

    def test_generated_tetrahedron_production_extraction_and_affine_patch(self):
        gmsh=self.gmsh
        gmsh.model.add("solid-node-order-regression")
        geo=gmsh.model.geo
        points=[geo.addPoint(*p,2.) for p in
                ((0.,0.,0.),(1.,0.,0.),(0.,1.,0.),(0.,0.,1.))]
        l01=geo.addLine(points[0],points[1]); l12=geo.addLine(points[1],points[2])
        l20=geo.addLine(points[2],points[0]); l03=geo.addLine(points[0],points[3])
        l13=geo.addLine(points[1],points[3]); l23=geo.addLine(points[2],points[3])
        surfaces=[geo.addPlaneSurface([geo.addCurveLoop(lines)]) for lines in
                  ((l01,l12,l20),(l01,l13,-l03),(-l20,l23,-l03),(l12,l23,-l13))]
        geo.addVolume([geo.addSurfaceLoop([-surfaces[0],surfaces[1],-surfaces[2],surfaces[3]])])
        geo.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMin",2.)
        gmsh.option.setNumber("Mesh.MeshSizeMax",2.)
        gmsh.model.mesh.generate(3)
        gmsh.model.mesh.setOrder(2)
        from core.solver.solid_elements.solid_mesher import SolidMesher
        dm=SimpleNamespace(nodes=[],elements=[],total_dofs=0,rigid_links=[],
                           node_id_to_idx={},raw={"nodes": [],"loads": [],"elements": []})
        material={"E": 30e9,"nu": .2}
        SolidMesher(dm,mesh_size=2.)._extract_and_populate(material,[],{})
        self.assertGreater(len(dm.elements),0)
        gradient=np.array(((.01,.02,-.03),(.04,-.01,.02),(.01,.03,.02)))
        expected=np.array((.01,-.01,.02,.06,.05,-.02))
        total_volume=0.
        for element in dm.elements:
            coords=element["coords"]
            midpoint=np.array([(coords[a]+coords[b])/2 for a,b in EDGES])
            assert_allclose(coords[4:],midpoint,atol=1e-13,
                            err_msg="Gmsh output must be permuted into OpenCivil's internal edge order")
            geometry=Tet10Kinematics(coords)
            displacement=(coords @ gradient.T + (.12,-.3,.2)).ravel()
            assert_allclose(geometry.B_matrices @ displacement,np.tile(expected,(4,1)),atol=1e-14)
            stiffness,volume=get_tet10_stiffness_matrix(material["E"],material["nu"],coords)
            self.assertTrue(np.all(np.isfinite(stiffness)))
            self.assertEqual(np.linalg.matrix_rank(stiffness,tol=np.linalg.norm(stiffness)*1e-11),24)
            total_volume+=volume
        self.assertAlmostEqual(total_volume,1/6,places=13)


if __name__ == "__main__":
    unittest.main()
