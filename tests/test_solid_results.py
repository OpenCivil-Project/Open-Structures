"""Solid result persistence, truthful IP smoothing and viewer data checks."""

import json
import os
from copy import deepcopy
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
from core.solver.solid_elements.phase_field_visualization import (
    corner_phase_values,phase_display_values,phase_isosurface)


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


def phase_fixture():
    dm,result=fixture()
    result.element_results[0]["phase_field"]={"corner_indices":[0,1,2,3],
        "corner_values":[0.,1.,0.,0.],"interpolation":"Tet4 barycentric","model":"AT1"}
    for point in result.element_results[0]["integration_points"]:
        point.update(phase=.3,degradation=.49,tensile_energy=2.,compressive_energy=0.,stored_energy=.98)
    result.displacements=(dm.elements[0]["coords"]*np.array([.02,0.,0.])).ravel()
    return dm,result


class SpatialPhaseGeometryTests(unittest.TestCase):
    def test_phase_at_corners_and_midsides_uses_actual_continuous_field(self):
        dm,result=phase_fixture(); phase=corner_phase_values(dm.elements,result.element_results)
        values=phase_display_values(dm.elements,phase,len(dm.nodes))
        assert_allclose(values,dm.elements[0]["coords"][:,0])
        self.assertFalse(np.allclose(values,.3))  # .3 is the stored IP phase.

    def test_linear_plane_isosurface_and_computed_extension_are_analytical(self):
        dm,result=phase_fixture(); phase=corner_phase_values(dm.elements,result.element_results)
        vertices,delta,owners,strain=phase_isosurface(dm.elements,phase,result.displacements,.5)
        self.assertEqual(vertices.shape,(3,3)); assert_allclose(vertices[:,0],.5)
        assert_allclose(np.sort(vertices[:,1:].sum(axis=1)),[0.,.5,.5])
        assert_allclose(delta,vertices*np.array([.02,0,0]),atol=1e-14)
        assert_allclose(strain,[.02],atol=1e-14); assert_allclose(owners,[0])
        area=np.linalg.norm(np.cross(vertices[1]-vertices[0],vertices[2]-vertices[0]))*.5
        self.assertAlmostEqual(area,.125,places=14)
        _,_,_,compressed=phase_isosurface(dm.elements,phase,-result.displacements,.5)
        assert_allclose(compressed,[-.02],atol=1e-14)

    def test_two_positive_corner_values_produce_two_triangle_band(self):
        dm,_=phase_fixture(); phase={0:1.,1:1.,2:0.,3:0.}
        vertices,_,owners,_=phase_isosurface(dm.elements,phase,level=.5)
        self.assertEqual(vertices.shape,(6,3)); self.assertEqual(len(owners),2)
        assert_allclose(vertices[:,1:].sum(axis=1),.5)

    def test_quadratic_geometry_and_displacement_use_midside_intersection(self):
        dm,result=phase_fixture(); element=dm.elements[0]
        element["coords"][4]=[.55,.02,0.]
        displacement=np.zeros((10,3)); displacement[4]=[.01,.03,.04]
        phase=corner_phase_values(dm.elements,result.element_results)
        vertices,delta,_,_=phase_isosurface(dm.elements,phase,displacement.ravel(),.5)
        match=np.flatnonzero(np.all(np.isclose(vertices,[.55,.02,0.]),axis=1))
        self.assertEqual(len(match),1); assert_allclose(delta[match[0]],[.01,.03,.04])

    def test_total_lagrangian_band_normal_strain_is_objective_under_rotation(self):
        dm,result=phase_fixture(); element=dm.elements[0]
        element["strain_measure"]="green_lagrange"
        rotation=np.array([[0.,-1.,0.],[1.,0.,0.],[0.,0.,1.]])
        displacement=element["coords"] @ rotation.T-element["coords"]
        phase=corner_phase_values(dm.elements,result.element_results)
        _,_,_,strain=phase_isosurface(dm.elements,phase,displacement.ravel())
        assert_allclose(strain,0.,atol=1e-14)

    def test_discontinuous_corner_data_and_invalid_iso_level_are_rejected(self):
        dm,result=phase_fixture()
        dm.elements.append(dict(dm.elements[0],id=2))
        other=deepcopy(result.element_results[0]); other["id"]=2
        other["phase_field"]["corner_values"][0]=.1
        with self.assertRaisesRegex(ValueError,"discontinuous"):
            corner_phase_values(dm.elements,result.element_results+[other])
        for level in (0.,1.,float("nan")):
            with self.assertRaises(ValueError):
                phase_isosurface(dm.elements,{0:0.,1:1.,2:0.,3:0.},level=level)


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

    def test_phase_total_lagrangian_and_control_path_metadata_round_trip(self):
        from core.solver.solid_elements.phase_field_material import PhaseFieldMaterial3D
        dm,result=phase_fixture()
        dm.elements[0]["material"]=PhaseFieldMaterial3D(30e9,.2,125.,.02)
        for point in result.element_results[0]["integration_points"]:
            point.update(strain_measure="green_lagrange",stress_measure="second_piola_kirchhoff")
        result.external_loads=np.linspace(0.,100.,30)
        result.path_factor=.3; result.control_displacement=-.004
        result.steps=[{"load_factor":.8,"path_factor":.3,"control_displacement":-.004,
            "external_loads":result.external_loads,"displacements":result.displacements,
            "reactions":result.reactions,"element_results":result.element_results,
            "phase_node_indices":np.arange(4),"phase_values":np.array([0.,1.,0.,0.])}]
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"phase.json"; save_result(path,dm,result)
            data=load_result(path)
            self.assertEqual(data["analysis"]["kinematics"],"total_lagrangian")
            self.assertEqual(data["analysis"]["nonlinearity"],"spatial_fracture_and_geometric")
            self.assertEqual(data["analysis"]["stress_measures"],["second_piola_kirchhoff"])
            self.assertEqual(data["analysis"]["fracture_model"],"AT1")
            self.assertEqual(data["analysis"]["phase_field_material"]["Gc"],125.)
            assert_allclose(data["phase_node_indices"],[0,1,2,3])
            assert_allclose(data["phase_values"],[0.,1.,0.,0.])
            self.assertEqual(data["path_factor"],.3); self.assertEqual(data["control_displacement"],-.004)
            assert_allclose(data["external_loads"],result.external_loads)
            self.assertIsInstance(data["steps"][0]["phase_values"],np.ndarray)
            self.assertIsInstance(data["steps"][0]["external_loads"],np.ndarray)
            material=data["elements"][0]["material"]["solid_material"]
            self.assertEqual(material["model"],"at1_phase_field")
            self.assertEqual(material["length_scale"],.02)
            self.assertEqual(material["Gc"],125.)
            for name in ("phase","tensile_energy","compressive_energy","stored_energy","degradation"):
                self.assertIn(name,available_result_components(data["stress_results"]))
            self.assertEqual(component_unit("tensile_energy"),"J/m^3")

    def test_failed_partial_result_preserves_signature_and_accepted_vs_saved_counts(self):
        dm,result=fixture(); result.converged=False
        result.state_signature=("solid-state",(1,2),("E",30e9))
        result.accepted_step_count=1000
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"partial.json"; save_result(path,dm,result)
            data=load_result(path)
            self.assertEqual(data["status"],"FAILED")
            self.assertFalse(data["analysis"]["converged"])
            self.assertEqual(data["state_signature"],["solid-state",[1,2],["E",30e9]])
            self.assertEqual(data["convergence"]["accepted_steps"],1000)
            self.assertEqual(data["convergence"]["saved_steps"],1)

    def test_elastic_total_lagrangian_output_identifies_geometric_nonlinearity(self):
        dm,result=fixture()
        for point in result.element_results[0]["integration_points"]:
            point.update(strain_measure="green_lagrange",stress_measure="cauchy")
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"elastic_geometry.json"; save_result(path,dm,result)
            data=load_result(path)
            self.assertEqual(data["analysis"]["material_models"],["elastic"])
            self.assertEqual(data["analysis"]["kinematics"],"total_lagrangian")
            self.assertEqual(data["analysis"]["nonlinearity"],"geometric")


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

    def test_step_browser_switches_damage_steel_strain_and_nodal_geometry_together(self):
        dm,result=fixture()
        first={"load_factor": .2,"iterations": 1,
               "element_results": deepcopy(result.element_results),
               "displacements": (result.displacements*.2).tolist(),
               "reinforcement_results": deepcopy(result.reinforcement_results)}
        final={"load_factor": .8,"iterations": 4,
               "element_results": deepcopy(result.element_results),
               "displacements": result.displacements.tolist(),
               "reinforcement_results": deepcopy(result.reinforcement_results)}
        for point,stress,damage in zip(final["element_results"][0]["integration_points"],
                                       (20.,40.),(.8,1.)):
            point["stress"][0]=stress
            point["strain"][0]=.5
            point["tensile_damage"]=damage
        for point,stress in zip(final["reinforcement_results"][0]["integration_points"],(400.,600.)):
            point["stress"]=stress
        for point in first["reinforcement_results"][0]["integration_points"]:
            point["strain"]*=.2
        viewer=self.viewer_class(dm,final["element_results"],U_full=result.displacements,
            reinforcement_results=final["reinforcement_results"],steps=[first,final])
        try:
            self.assertEqual(viewer.step_combo.count(),2)
            self.assertEqual(viewer.step_combo.currentIndex(),1)
            self.assertIn("factor 0.8; iterations 4",viewer.step_combo.currentText())
            viewer._on_scale_changed(5)
            viewer.combo.setCurrentText("tensile_damage")
            final_colors=viewer.colors.copy()
            final_geometry=viewer.current_verts.copy()
            viewer.step_combo.setCurrentIndex(0)
            self.assertEqual(viewer.combo.currentText(),"tensile_damage")
            self.assertEqual(viewer.scale_factor,5.)
            self.assertEqual((viewer.colorbar.vmin,viewer.colorbar.vmax),(0.,1.))
            assert_allclose(viewer._get_stress_array("tensile_damage")[0],[0.,.1])
            assert_allclose(viewer.U_full,result.displacements*.2)
            self.assertFalse(np.allclose(final_colors,viewer.colors))
            self.assertFalse(np.allclose(final_geometry,viewer.current_verts))
            assert_allclose(viewer.current_verts,viewer.base_verts+viewer.delta_verts*5)
            self.assertIn("Saved state 1: factor 0.2; iterations 1",viewer.stats_label.text())
            viewer.combo.setCurrentText("exx")
            assert_allclose(viewer._get_stress_array("exx")[0],[.1,.1])
            viewer.step_combo.setCurrentIndex(1)
            self.assertEqual(viewer.combo.currentText(),"exx")
            assert_allclose(viewer._get_stress_array("exx")[0],[.5,.5])
            viewer.combo.setCurrentText("sxx")
            self.assertEqual((viewer.colorbar.vmin,viewer.colorbar.vmax),(20.,40.))
            viewer.step_combo.setCurrentIndex(0)
            self.assertEqual((viewer.colorbar.vmin,viewer.colorbar.vmax),(1.,5.))
            viewer.combo.setCurrentText("reinforcement_stress")
            first_cache=viewer._reinforcement_geometry
            self.assertEqual((viewer.colorbar.vmin,viewer.colorbar.vmax),(100.,200.))
            assert_allclose(first_cache[0][1],first_cache[0][0]*.002,atol=1e-12)
            viewer.step_combo.setCurrentIndex(1)
            self.assertEqual(viewer.combo.currentText(),"reinforcement_stress")
            self.assertEqual((viewer.colorbar.vmin,viewer.colorbar.vmax),(400.,600.))
            self.assertIsNot(first_cache,viewer._reinforcement_geometry)
            item,base,displacement,colors=viewer._reinforcement_items[0]
            assert_allclose(displacement,base*.01,atol=1e-12)
            assert_allclose(item.pos,base+displacement*5,atol=1e-7)
            viewer.combo.setCurrentText("reinforcement_strain")
            self.assertEqual((viewer.colorbar.vmin,viewer.colorbar.vmax),(.001,.002))
            viewer.step_combo.setCurrentIndex(0)
            self.assertEqual((viewer.colorbar.vmin,viewer.colorbar.vmax),(.0002,.0004))
        finally:
            viewer.close()

    def test_diagnostics_only_history_and_preview_have_no_step_browser(self):
        dm,result=fixture()
        for records,u in ((result.element_results,result.displacements),([],None)):
            viewer=self.viewer_class(dm,records,U_full=u,
                steps=[{"load_factor": .5,"iterations": 3,"residual_norm": 1e-8}])
            try:
                self.assertIsNone(viewer.step_combo)
                self.assertEqual(viewer._history_steps,[])
            finally:
                viewer.close()

    def test_invalid_full_step_displacements_are_rejected(self):
        dm,result=fixture()
        with self.assertRaisesRegex(ValueError,"invalid nodal displacements"):
            self.viewer_class(dm,result.element_results,steps=[{
                "element_results":result.element_results,"displacements":[0.]}])

    def test_irreversible_spatial_band_remains_during_compression_and_step_browsing(self):
        dm,result=phase_fixture()
        first={"load_factor":1.,"iterations":2,"element_results":deepcopy(result.element_results),
            "displacements":result.displacements.tolist()}
        closed={"load_factor":-.5,"iterations":3,"element_results":deepcopy(result.element_results),
            "displacements":(-result.displacements*.5).tolist()}
        for point in closed["element_results"][0]["integration_points"]:
            point.update(tensile_energy=0.,compressive_energy=1.)
        viewer=self.viewer_class(dm,closed["element_results"],U_full=-result.displacements*.5,steps=[first,closed])
        try:
            viewer.combo.setCurrentText("phase")
            self.assertFalse(viewer.phase_controls.isHidden())
            assert_allclose(viewer._phase_base_verts[:,0],.5)
            assert_allclose(viewer._phase_normal_strain,[-.01],atol=1e-14)
            assert_allclose(viewer._phase_colors,np.tile([.05,.25,1.,1.],(3,1)))
            closed_corners=dict(viewer._phase_values)
            self.assertEqual((viewer.colorbar.vmin,viewer.colorbar.vmax),(0.,1.))
            self.assertIn("actual corner-linear field",viewer.recovery_note.text())
            viewer._on_scale_changed(7)
            viewer.step_combo.setCurrentIndex(0)
            self.assertEqual(viewer.scale_factor,7.)
            self.assertEqual(viewer._phase_values,closed_corners)
            assert_allclose(viewer._phase_normal_strain,[.02],atol=1e-14)
            assert_allclose(viewer._phase_colors,np.tile([1.,.15,.05,1.],(3,1)))
            viewer.combo.setCurrentText("band_normal_strain")
            self.assertAlmostEqual(viewer.colorbar.vmin,.02,places=14)
            viewer.step_combo.setCurrentIndex(1)
            self.assertAlmostEqual(viewer.colorbar.vmin,-.01,places=14)
            viewer.combo.setCurrentText("tensile_energy")
            self.assertEqual((viewer.colorbar.vmin,viewer.colorbar.vmax),(0.,0.))
            self.assertIn("J/m^3",viewer.colorbar.label)
            viewer.phase_level.setValue(.75)
            assert_allclose(viewer._phase_base_verts[:,0],.75)
        finally:
            viewer.close()

    def test_accepted_phase_history_cannot_heal(self):
        dm,result=phase_fixture()
        first={"element_results":deepcopy(result.element_results),"displacements":result.displacements.tolist()}
        healed=deepcopy(first); healed["element_results"][0]["phase_field"]["corner_values"][1]=.9
        with self.assertRaisesRegex(ValueError,"heals"):
            self.viewer_class(dm,result.element_results,steps=[first,healed])
        mismatched=deepcopy(first)
        mismatched.update(phase_node_indices=[0,1,2,3],phase_values=[0.,.8,0.,0.])
        with self.assertRaisesRegex(ValueError,"global phase does not match"):
            self.viewer_class(dm,result.element_results,steps=[mismatched])

    def test_phase_band_view_has_translucent_exterior_without_shared_internal_faces(self):
        dm,result=phase_fixture()
        for index,coords in enumerate(([0,0,-1],[0,0,-.5],[.5,0,-.5],[0,.5,-.5]),start=10):
            dm.nodes.append({"id":index+1,"idx":index,"coords":np.asarray(coords),"restraints":[False]*3})
        indices=[0,1,2,10,4,5,6,11,12,13]
        coords=np.array([dm.nodes[index]["coords"] for index in indices])
        dm.elements.append(dict(dm.elements[0],id=2,node_indices=indices,coords=coords))
        second=deepcopy(result.element_results[0]); second["id"]=2
        second["phase_field"]["corner_indices"]=indices[:4]
        result.element_results.append(second); dm.total_dofs=42
        displacement=(np.array([node["coords"] for node in dm.nodes])*np.array([.02,0,0])).ravel()
        viewer=self.viewer_class(dm,result.element_results,U_full=displacement)
        try:
            self.assertEqual(len(viewer.faces),32)
            viewer.combo.setCurrentText("phase")
            self.assertEqual(len(viewer.faces),24)
            self.assertTrue(np.all(viewer.colors[:,3]<1))
            self.assertEqual(len(viewer._phase_normal_strain),2)
            assert_allclose(viewer._phase_base_verts[:,0],.5)
        finally:
            viewer.close()

    def test_total_lagrangian_bar_labels_follow_axial_measures_instead_of_bulk_cauchy(self):
        dm,result=fixture()
        for point in result.element_results[0]["integration_points"]:
            point.update(strain_measure="green_lagrange",stress_measure="cauchy")
        for point in result.reinforcement_results[0]["integration_points"]:
            point.update(strain_measure="green_lagrange",stress_measure="second_piola")
        viewer=self.viewer_class(dm,result.element_results,U_full=result.displacements,
            reinforcement_results=result.reinforcement_results)
        try:
            self.assertIn("Cauchy stress",viewer.recovery_note.text())
            viewer.combo.setCurrentText("reinforcement_stress")
            self.assertIn("Reinforcement axial Green-Lagrange",viewer.recovery_note.text())
            self.assertIn("second Piola-Kirchhoff stress",viewer.recovery_note.text())
            self.assertNotIn("Cauchy stress",viewer.recovery_note.text())
        finally:
            viewer.close()

    def test_failed_result_viewer_labels_accepted_states_incomplete(self):
        dm,result=fixture(); result.converged=False; dm.solid_result=result
        step={"load_factor":.8,"iterations":3,"element_results":result.element_results,
              "displacements":result.displacements.tolist()}
        viewer=self.viewer_class(dm,result.element_results,U_full=result.displacements,steps=[step])
        try:
            self.assertIn("Incomplete solid analysis",viewer.windowTitle())
            self.assertIn("INCOMPLETE ANALYSIS",viewer.stats_label.text())
            self.assertIn("requested target was not reached",viewer.incomplete_label.text())
            self.assertEqual(viewer.step_combo.count(),1)
            viewer.combo.setCurrentText("tensile_damage")
            self.assertIn("INCOMPLETE ANALYSIS",viewer.stats_label.text())
        finally:
            viewer.close()


if __name__ == "__main__":
    unittest.main()
