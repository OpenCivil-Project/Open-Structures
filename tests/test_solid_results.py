"""Solid result persistence, truthful IP smoothing and viewer data checks."""

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from numpy.testing import assert_allclose

from core.solver.solid_elements.solid_color_mapper import (
    element_to_node_stresses, tetrahedron_surface_triangles, stress_to_colors)
from core.solver.solid_elements.solid_result_io import (
    save_result, load_result, available_result_components, result_component_values,
    component_unit)
from core.solver.solid_elements.tet10 import EDGES


def fixture():
    corners=np.array(((0.,0.,0.),(1.,0.,0.),(0.,1.,0.),(0.,0.,1.)))
    coords=np.vstack((corners,[(corners[i]+corners[j])/2 for i,j in EDGES]))
    nodes=[{"id": i+1,"idx": i,"coords": p,"restraints": [False]*3}
           for i,p in enumerate(coords)]
    elements=[{"id": 1,"node_indices": list(range(10)),"coords": coords,
               "material": {"E": 30e9,"nu": .2}}]
    points=[]
    for q,(value,weight) in enumerate(((1.,.01),(5.,.02))):
        points.append({"natural_coordinates": [.2,.3,.1],"coordinates": [.3,.1,.4],
            "weight": weight,"stress": [value,0.,0.,0.,0.,0.],
            "strain": [.1,0.,0.,.2,0.,0.],"tensile_damage": .1*q,
            "compression_damage": .2*q,"crack_indicator": float(q),
            "state": {"plastic_strain": np.array([q,0.,0.,0.,0.,0.]),
                      "maximum_strain": np.float64(q*.1)}})
    records=[{"id": 1,"volume": .03,"integration_points": points,
              "integration_weights": [.01,.02]}]
    bars=[{"id": "bar-1","host_element_id": 1,"start": [.1,.1,.1],
           "end": [.5,.1,.1],"area": .001,"length": .4,
           "integration_points": [{"coordinates": [.2,.1,.1],"weight": .2,
               "stress": 100.,"strain": .001,"state": {"plastic_strain": 0.}},
               {"coordinates": [.4,.1,.1],"weight": .2,
               "stress": 200.,"strain": .002,"state": {"plastic_strain": .0005}}]}]
    result=SimpleNamespace(displacements=(coords*.01).ravel(),reactions=np.arange(30.),
        element_results=records,reinforcement_results=bars,converged=True,load_factor=.8,
        steps=[{"load_factor": .8,"iterations": 3,"residual_norm": 1e-8,
                "residual_history": [2.,.1,1e-8],"element_results": records}])
    dm=SimpleNamespace(nodes=nodes,elements=elements,total_dofs=30)
    return dm,result


class SolidRecoveryTests(unittest.TestCase):
    def test_integration_points_not_mapped_to_corner_nodes(self):
        displayed=element_to_node_stresses([[1.,2.,3.,4.]],10,[list(range(10))])
        assert_allclose(displayed,np.full(10,2.5))

    def test_physical_weighted_means_and_adjacent_volume_averaging(self):
        indices=[list(range(10)),list(range(5,15))]
        displayed=element_to_node_stresses([[1.,5.],[10.,10.]],15,indices,
                    integration_weights=[[1.,3.],[1.,1.]])
        assert_allclose(displayed[:5],4.)
        assert_allclose(displayed[5:10],6.)
        assert_allclose(displayed[10:],10.)

    def test_legacy_scalar_element_averaging(self):
        assert_allclose(element_to_node_stresses([100.,200.],5,
                        [[0,1,2,3],[1,2,3,4]]),[100,150,150,150,200])

    def test_invalid_smoothing_data_rejected(self):
        for values,weights in (([1,2],[1]),([1,2],[1,-1]),([1,float("nan")],[1,1])):
            with self.assertRaises(ValueError):
                element_to_node_stresses([values],10,[list(range(10))],integration_weights=[weights])

    def test_principals_use_tensor_stress_and_engineering_shear_strain(self):
        record={"id": 1,"stress": [[0,0,0,2,0,0]],
                "strain": [[0,0,0,2,0,0]]}
        for component,expected in (("principal_stress_1",2),("principal_stress_2",0),
                                   ("principal_stress_3",-2),("principal_strain_1",1),
                                   ("principal_strain_3",-1),("von_mises",2*np.sqrt(3))):
            values,weights=result_component_values([record],component)
            assert_allclose(values[0],[expected]); assert_allclose(weights[0],[1])

    def test_available_fields_and_unequal_point_counts(self):
        dm,result=fixture()
        fields=available_result_components(result.element_results)
        for component in ("sxx","exx","gxy","principal_stress_1","principal_strain_3",
                          "tensile_damage","compression_damage","crack_indicator"):
            self.assertIn(component,fields)
        second={"id": 2,"stress": [[8,0,0,0,0,0]],"volume": .05}
        records=result.element_results+[second]
        self.assertNotIn("tensile_damage",available_result_components(records))
        values,weights=result_component_values(records,"sxx")
        self.assertEqual([len(v) for v in values],[2,1])
        assert_allclose(weights[0],[.01,.02]); assert_allclose(weights[1],[.05])

    def test_units(self):
        self.assertEqual(component_unit("principal_stress_1"),"Pa")
        self.assertEqual(component_unit("reinforcement_stress"),"Pa")
        for name in ("gxy","principal_strain_1","tensile_damage","crack_indicator","reinforcement_strain"):
            self.assertEqual(component_unit(name),"1")

    def test_quadratic_surface_uses_every_midside(self):
        triangles=tetrahedron_surface_triangles(10)
        self.assertEqual(triangles.shape,(16,3))
        self.assertEqual(set(triangles.ravel()),set(range(10)))
        self.assertEqual(tetrahedron_surface_triangles(4).shape,(4,3))
        with self.assertRaises(ValueError):
            tetrahedron_surface_triangles(8)

    def test_empty_color_values(self):
        colors,lo,hi=stress_to_colors([])
        self.assertEqual(colors.shape,(0,4)); self.assertEqual((lo,hi),(0.,0.))


class SolidPersistenceTests(unittest.TestCase):
    def test_complete_json_round_trip(self):
        dm,result=fixture()
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"result.json"
            save_result(path,dm,result,metadata={"quadrature": "four","max_iterations": 30})
            raw=json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw["schema"],{"name": "opencivil.solid_result","version": 1})
            self.assertEqual(raw["voigt"]["strain_shear"],"engineering")
            self.assertEqual(raw["convergence"]["accepted_steps"],1)
            self.assertEqual(raw["states"][0]["states"][1]["plastic_strain"],[1,0,0,0,0,0])
            self.assertEqual(raw["reinforcement_results"][0]["id"],"bar-1")
            restored=load_result(path)
            assert_allclose(restored["U_full"],result.displacements)
            assert_allclose(restored["reactions"],result.reactions)
            assert_allclose(restored["elements"][0]["coords"],dm.elements[0]["coords"])
            self.assertIsInstance(restored["nodes"][0]["coords"],np.ndarray)
            self.assertEqual(restored["steps"][0]["residual_history"],[2.,.1,1e-8])

    def test_nonfinite_or_failed_write_preserves_previous_result(self):
        dm,result=fixture()
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"result.json"; path.write_text("previous",encoding="utf-8")
            with self.assertRaises(ValueError):
                save_result(path,dm,result,metadata={"bad": float("nan")})
            self.assertEqual(path.read_text(),"previous")
            with patch("core.solver.solid_elements.solid_result_io.os.replace",side_effect=OSError("blocked")):
                with self.assertRaises(OSError):
                    save_result(path,dm,result)
            self.assertEqual(path.read_text(),"previous")
            self.assertEqual([p.name for p in Path(folder).iterdir()],["result.json"])

    def test_builtin_material_object_parameters_saved(self):
        from core.solver.solid_elements.materials import LinearElastic3D
        dm,result=fixture(); dm.elements[0]["material"]=LinearElastic3D(30e9,.2)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"result.json"; save_result(path,dm,result)
            material=json.loads(path.read_text())["elements"][0]["material"]
            self.assertEqual(material["solid_material"]["model"],"elastic")
            self.assertEqual(material["E"],30e9)

    def test_legacy_json_keys_supported(self):
        dm,result=fixture()
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"old.json"
            save_result(path,dm,result)
            old=json.loads(path.read_text()); old.pop("schema")
            path.write_text(json.dumps(old),encoding="utf-8")
            self.assertEqual(len(load_result(path)["stress_results"]),1)


class SolidViewerSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
        try:
            from PyQt6.QtWidgets import QApplication
            from core.solver.solid_elements.solid_results_viewer import SolidResultsViewer
        except ImportError as exc:
            raise unittest.SkipTest(f"Qt/OpenGL viewer dependencies unavailable: {exc}")
        cls.application=QApplication.instance() or QApplication([])
        cls.viewer_class=SolidResultsViewer

    def test_components_midside_deformation_and_reinforcement_overlay(self):
        dm,result=fixture()
        viewer=self.viewer_class(dm,result.element_results,U_full=result.displacements,
                                 reinforcement_results=result.reinforcement_results)
        try:
            self.assertIn("tensile_damage",[viewer.combo.itemText(i) for i in range(viewer.combo.count())])
            self.assertEqual(viewer.faces.shape,(16,3))
            viewer.combo.setCurrentText("tensile_damage")
            self.assertIn("(1)",viewer.colorbar.label)
            self.assertIn("not explicit physical cracks",viewer.recovery_note.text())
            viewer._on_scale_changed(10)
            assert_allclose(viewer.current_verts,viewer.base_verts+viewer.delta_verts*10)
            viewer.combo.setCurrentText("reinforcement_stress")
            self.assertEqual(len(viewer._reinforcement_items),1)
            self.assertIn("(Pa)",viewer.colorbar.label)
            item,base,displacement,colors=viewer._reinforcement_items[0]
            assert_allclose(displacement,base*.01,atol=1e-12)
            viewer.combo.setCurrentText("reinforcement_strain")
            self.assertIn("(1)",viewer.colorbar.label)
            viewer._on_scale_changed(5)
            self.assertEqual(len(viewer._reinforcement_items),1)
        finally:
            viewer.close()

    def test_uniform_complete_damage_uses_absolute_zero_to_one_scale(self):
        dm, result = fixture()
        for point in result.element_results[0]["integration_points"]:
            point["tensile_damage"] = 1.0
        viewer = self.viewer_class(dm, result.element_results)
        try:
            viewer.combo.setCurrentText("tensile_damage")
            self.assertEqual((viewer.colorbar.vmin, viewer.colorbar.vmax), (0., 1.))
            assert_allclose(viewer.colors, np.tile([1., 0., 0., 1.], (len(viewer.colors), 1)), atol=1e-7)
            self.assertIn("IP Min: 1.000e+00", viewer.stats_label.text())
            self.assertIn("IP Max: 1.000e+00", viewer.stats_label.text())
        finally:
            viewer.close()


if __name__ == "__main__":
    unittest.main()
