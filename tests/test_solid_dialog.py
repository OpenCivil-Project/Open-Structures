"""Existing editable beam -> SolidAnalysisDialog -> real Gmsh/solid solver."""

import contextlib
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import sys
import subprocess
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch

import numpy as np
from numpy.testing import assert_allclose

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PyQt6.QtWidgets import QApplication, QWidget
from core.model import StructuralModel, LoadCase
from core.properties import Material, RectangularSection, ReinforcementData
from core.units import unit_registry
from app.dialogs.solid_analysis_dialog import SolidAnalysisDialog


def editable_model():
    model=StructuralModel("Editable solid dialog beam")
    concrete=Material("C30",30e9,.2,0.,"Concrete",fy=30e6)
    steel=Material("R400",200e9,.3,0.,"Rebar",fy=400e6)
    model.add_material(concrete); model.add_material(steel)
    section=RectangularSection("RC",concrete,.2,.3)
    section.reinforcement=ReinforcementData(design_type="beam",config="rectangular",
        long_bar_material="R400",tie_bar_material="R400",cover_top=.04,cover_bottom=.04,
        cover_side=.04,top_bar_size="long",top_bar_count=2,bottom_bar_size="long",
        bottom_bar_count=2,tie_bar_size="tie",tie_spacing=.1)
    model.rebar_sizes=[{"id":"long","diameter":.016,"area":2e-4},
                       {"id":"tie","diameter":.008,"area":5e-5}]
    model.add_section(section)
    first=model.add_node(0.,0.,0.); first.restraints=[True]*6
    last=model.add_node(.4,0.,0.)
    model.add_element(first,last,section)
    model.load_patterns["DEAD"].self_weight_multiplier=0.
    case=LoadCase("CURRENT_AXIAL","Linear Static"); case.loads=[("DEAD",1.)]
    model.load_cases={case.name:case,"MODAL":LoadCase("MODAL","Modal")}
    model.assign_joint_load(last.id,"DEAD",fx=1.)
    return model


class Window(QWidget):
    def __init__(self,model,path):
        super().__init__(); self.model=model; self.selected_ids=[]; self.path=path
        self.save_calls=0
        self.on_save_model()
    def on_save_model(self):
        self.save_calls+=1
        self.model.save_to_file(str(self.path))
        self.model.file_path=str(self.path)
        return True


class ExistingSolidDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application=QApplication.instance() or QApplication([])

    def setUp(self):
        self.directory=tempfile.TemporaryDirectory(); self.addCleanup(self.directory.cleanup)
        previous=unit_registry.current_unit_label
        unit_registry.set_unit_system("N, m, C")
        self.addCleanup(unit_registry.set_unit_system,previous)
        self.model=editable_model(); self.path=Path(self.directory.name)/"editable_beam.mf"
        with contextlib.redirect_stdout(io.StringIO()):
            self.window=Window(self.model,self.path)
        self.addCleanup(self.window.close)
        self.dialog=SolidAnalysisDialog(self.window)
        self.addCleanup(self.dialog.close)

    def wait_for_viewer(self):
        deadline=time.monotonic()+45
        while time.monotonic()<deadline:
            self.application.processEvents()
            if hasattr(self.dialog,"viewer") and not self.dialog.worker.isRunning():
                return self.dialog.viewer
            if hasattr(self.dialog,"worker") and not self.dialog.worker.isRunning():
                if "failed" in self.dialog.log_output.toPlainText().lower():
                    self.fail(self.dialog.log_output.toPlainText())
            time.sleep(.01)
        self.fail("Existing solid dialog worker/viewer did not complete: "+self.dialog.log_output.toPlainText())

    def test_case_material_controls_and_stdout_remain_in_existing_dialog(self):
        before=sys.stdout
        self.assertEqual([self.dialog.cmb_cases.itemText(i) for i in range(self.dialog.cmb_cases.count())],
                         ["CURRENT_AXIAL"])
        self.assertEqual(self.dialog.cmb_material.currentText(),"C30")
        self.assertEqual(self.dialog._analysis_config(),{"nonlinear":False,"use_case_controls":True})
        self.dialog.cmb_analysis.setCurrentIndex(1)
        self.assertEqual(self.dialog.cmb_constitutive.currentData(),"concrete_damage")
        self.assertEqual(float(self.dialog.material_fields["fc"].text()),self.model.materials["C30"].fy)
        self.assertFalse(self.dialog.btn_submodel.isEnabled())
        self.dialog.chk_case_controls.setChecked(False)
        self.dialog.spin_increments.setValue(3)
        self.dialog.material_fields["ft"].setText("2.5e6")
        config=self.dialog._analysis_config()
        self.assertEqual(config["material"]["ft"],2.5e6)
        assert_allclose(config["load_factors"],[1/3,2/3,1])
        self.assertTrue(config["section_reinforcement"])
        self.dialog.cmb_analysis.setCurrentIndex(0)
        self.assertTrue(self.dialog.btn_submodel.isEnabled())
        self.dialog.cmb_material.setCurrentText("R400")
        self.assertEqual(self.dialog.cmb_constitutive.currentData(),"j2_steel")
        self.assertEqual(float(self.dialog.material_fields["fy"].text()),400e6)
        self.assertIs(sys.stdout,before)

    def test_invalid_mesh_size_is_rejected_without_starting_worker(self):
        self.dialog.txt_mesh_size.setText("nan")
        with patch("app.dialogs.solid_analysis_dialog.QMessageBox.warning") as warning:
            self.dialog._on_preview_clicked()
        warning.assert_called_once()
        self.assertFalse(hasattr(self.dialog,"worker"))

    def test_preview_uses_current_saved_section_edit_and_actual_gmsh(self):
        self.model.sections["RC"].b=.25
        self.model.sections["RC"]._calculate_properties()
        self.dialog.txt_mesh_size.setText(".2")
        with patch("core.solver.solid_elements.solid_results_viewer.SolidResultsViewer.show"):
            self.dialog._on_preview_clicked()
            viewer=self.wait_for_viewer()
        try:
            self.assertGreater(len(viewer.dm.elements),0)
            coordinates=np.array([node["coords"] for node in viewer.dm.nodes])
            self.assertAlmostEqual(np.ptp(coordinates[:,1]),.25,places=10)
            self.assertAlmostEqual(np.ptp(coordinates[:,2]),.3,places=10)
            self.assertEqual(viewer.results,[])
            self.assertIsNone(viewer.step_combo)
            saved=json.loads(self.path.read_text())
            self.assertEqual(saved["sections"][0]["b"],.25)
            self.assertNotIn("solid_elements",saved)
            self.assertNotIn("solid_analysis",saved)
        finally:
            viewer.close()

    def test_nonlinear_existing_beam_load_and_section_bars_reach_solver_and_step_viewer(self):
        # Keep a global frame-result sentinel: solid analysis must never
        # overwrite the file needed by the existing subsection workflow.
        global_result=self.path.with_name("editable_beam_CURRENT_AXIAL_results.json")
        global_result.write_text("global-frame-sentinel",encoding="utf-8")
        self.dialog.cmb_analysis.setCurrentIndex(1)
        self.dialog.txt_mesh_size.setText(".2")
        self.dialog.spin_increments.setValue(2)
        self.dialog.chk_case_controls.setChecked(False)
        before=sys.stdout
        with patch("core.solver.solid_elements.solid_results_viewer.SolidResultsViewer.show"):
            self.dialog._on_run_clicked()
            viewer=self.wait_for_viewer()
        try:
            self.assertIs(sys.stdout,before)
            self.assertGreater(len(viewer.dm.elements),0)
            result=viewer.dm.solid_result
            self.assertTrue(result.converged)
            self.assertEqual(len(result.steps),2)
            self.assertEqual(viewer.step_combo.count(),2)
            self.assertEqual(viewer.step_combo.currentIndex(),1)
            self.assertTrue(result.reinforcement_results)
            self.assertIn("tensile_damage",[viewer.combo.itemText(i) for i in range(viewer.combo.count())])
            self.assertIn("reinforcement_stress",[viewer.combo.itemText(i) for i in range(viewer.combo.count())])
            for point in result.element_results[0]["integration_points"]:
                self.assertEqual(point["tensile_damage"],0.)
            master=viewer.dm.rigid_links[0]["master_dof_start"]
            assert_allclose(result.reactions[master:master+3],[-1.,0.,0.],atol=1e-5)
            saved=json.loads(self.path.read_text())
            self.assertEqual(saved["loads"][0]["fx"],1.)
            self.assertNotIn("solid_elements",saved)
            self.assertNotIn("solid_reinforcement",saved)
            self.assertNotIn("solid_analysis",saved)
            self.assertEqual(global_result.read_text(),"global-frame-sentinel")
            output=json.loads(Path(self.dialog.worker.result_path).read_text())
            self.assertEqual(len(output["steps"]),2)
            self.assertEqual(output["schema"]["name"],"opencivil.solid_result")
        finally:
            viewer.close()

    def test_default_elastic_full_analysis_retains_final_only_viewer(self):
        self.dialog.txt_mesh_size.setText(".2")
        with patch("core.solver.solid_elements.solid_results_viewer.SolidResultsViewer.show"):
            self.dialog._on_run_clicked()
            viewer=self.wait_for_viewer()
        try:
            self.assertGreater(len(viewer.dm.elements),0)
            self.assertTrue(np.all(np.isfinite(viewer.U_full)))
            self.assertGreater(np.max(viewer.U_full),0.)
            self.assertTrue(viewer.results)
            self.assertIsNone(viewer.step_combo)
            self.assertFalse(viewer.reinforcement_results)
            self.assertNotIn("tensile_damage",[viewer.combo.itemText(i) for i in range(viewer.combo.count())])
        finally:
            viewer.close()

    def test_elastic_subsection_uses_existing_case_results_and_selection(self):
        self.window.selected_ids=list(self.model.elements)
        with patch("app.dialogs.solid_analysis_dialog.QMessageBox.warning") as warning:
            self.dialog._on_submodel_clicked()
        self.assertEqual(warning.call_args.args[1],"Missing Global Results")
        global_result=self.path.with_name("editable_beam_CURRENT_AXIAL_results.json")
        global_result.write_text("existing-global-result",encoding="utf-8")
        with patch.object(self.dialog,"_run_worker") as run:
            self.dialog._on_submodel_clicked()
        run.assert_called_once_with(mode="submodel",case="CURRENT_AXIAL",ms=.15,
                                    selected_ids=list(self.model.elements))
        self.assertEqual(global_result.read_text(),"existing-global-result")

    def test_saved_case_steps_geometry_chain_and_displacement_controls_are_preserved(self):
        initial=self.model.load_cases["CURRENT_AXIAL"]
        case=LoadCase("SAVED_1000","Nonlinear Static")
        case.loads=[("DEAD",1.)]; case.continue_from_case=initial.name
        case.geom_nonlin="P-Delta"; case.max_total_steps=1000; case.max_nr_iter=40
        case.load_application="Displacement Control"; case.disp_control_node_id=max(self.model.nodes)
        case.disp_control_dof="U3"; case.disp_control_magnitude=-.015
        self.model.load_cases[case.name]=case
        self.dialog.cmb_cases.addItem(case.name); self.dialog.cmb_cases.setCurrentText(case.name)
        self.assertEqual(self.dialog.cmb_analysis.currentIndex(),1)
        self.assertTrue(self.dialog.chk_case_controls.isChecked())
        self.assertFalse(self.dialog.spin_increments.isEnabled())
        self.assertEqual(self.dialog.spin_increments.value(),1000)
        self.assertIn("CURRENT_AXIAL -> SAVED_1000",self.dialog.case_summary.text())
        self.assertIn("total Lagrangian continuum",self.dialog.case_summary.text())
        self.assertIn("target -0.015 m",self.dialog.case_summary.text())
        config=self.dialog._analysis_config()
        self.assertNotIn("load_factors",config); self.assertNotIn("options",config)
        self.assertTrue(config["use_case_controls"])
        self.assertEqual(case.max_total_steps,1000)
        self.assertEqual(case.disp_control_magnitude,-.015)
        self.dialog.cmb_analysis.setCurrentIndex(0)
        with self.assertRaisesRegex(ValueError,"requires nonlinear continuum"):
            self.dialog._analysis_config()
        self.dialog.cmb_analysis.setCurrentIndex(1)
        self.dialog.cmb_constitutive.setCurrentIndex(self.dialog.cmb_constitutive.findData("elastic"))
        self.assertEqual(self.dialog._analysis_config()["material"],{"model":"elastic"})

    def test_at1_requires_explicit_fracture_energy_and_length_without_local_damage_parameters(self):
        self.dialog.cmb_analysis.setCurrentIndex(1)
        self.dialog.cmb_constitutive.setCurrentIndex(self.dialog.cmb_constitutive.findData("at1_phase_field"))
        with self.assertRaises(ValueError):
            self.dialog._analysis_config()
        self.dialog.material_fields["phase_Gc"].setText("125")
        self.dialog.material_fields["length_scale"].setText(".025")
        config=self.dialog._analysis_config()
        self.assertEqual(config["phase_field_material"],{"Gc":125.,"length_scale":.025})
        self.assertNotIn("ft",config["material"]); self.assertNotIn("Gf",config["material"])
        self.assertNotIn("Gc",config["material"])
        self.assertTrue(config["use_case_controls"])

    def test_failed_solver_routes_accepted_partial_state_without_completed_label(self):
        partial=SimpleNamespace(element_results=[{"id":1}],displacements=np.zeros(3),converged=False)
        dm=SimpleNamespace(solid_result=partial,elements=[{"id":1}],nodes=[{}])
        with patch.object(self.dialog,"_launch_viewer") as launch:
            self.dialog._on_worker_finished(False,dm,[],None)
            deadline=time.monotonic()+2
            while not launch.called and time.monotonic()<deadline:
                self.application.processEvents(); time.sleep(.01)
        launch.assert_called_once()
        self.assertIs(launch.call_args.args[0],dm)
        self.assertEqual(launch.call_args.args[1],partial.element_results)
        assert_allclose(launch.call_args.args[2],partial.displacements)
        self.assertIn("INCOMPLETE ANALYSIS",self.dialog.log_output.toPlainText())
        self.assertNotIn("Completed:",self.dialog.log_output.toPlainText())


class ExistingSolidMenuTests(unittest.TestCase):
    def test_main_window_menu_loads_editable_beam_and_runs_existing_solid_dialog(self):
        source=textwrap.dedent(r'''
            import json, sys, tempfile, time
            from pathlib import Path
            from unittest.mock import patch
            from PyQt6.QtCore import QCoreApplication, QEvent
            from PyQt6.QtWidgets import QApplication, QMessageBox
            repository=Path.cwd()
            sys.path.insert(0,str(repository/"app"))
            sys.path.insert(0,str(repository/"tests"))
            application=QApplication([])
            from app.main import MainWindow
            from test_solid_dialog import editable_model
            from core.units import unit_registry
            unit_registry.set_unit_system("N, m, C")
            original_stdout,original_stderr=sys.stdout,sys.stderr
            def fail_dialog(*args,**kwargs):
                raise AssertionError("Unexpected desktop message: "+str(args[1:]))
            with tempfile.TemporaryDirectory() as temporary:
                path=Path(temporary)/"editable_beam.mf"
                editable_model().save_to_file(str(path))
                with patch("pathlib.Path.home",return_value=Path(temporary)), \
                     patch.object(QMessageBox,"critical",side_effect=fail_dialog), \
                     patch.object(QMessageBox,"warning",side_effect=fail_dialog), \
                     patch("core.solver.solid_elements.solid_results_viewer.SolidResultsViewer.show"):
                    window=MainWindow()
                    window.on_open_model(str(path))
                    assert len(window.model.elements)==1
                    assert len(window.model.nodes)==2
                    assert "CURRENT_AXIAL" in window.model.load_cases
                    terminal_stdout=sys.stdout
                    window.on_run_solid_analysis()
                    dialog=window._solid_analysis_dialog
                    assert sys.stdout is terminal_stdout
                    dialog.cmb_cases.setCurrentText("CURRENT_AXIAL")
                    dialog.cmb_analysis.setCurrentIndex(1)
                    dialog.chk_case_controls.setChecked(False)
                    dialog.cmb_constitutive.setCurrentIndex(dialog.cmb_constitutive.findData("at1_phase_field"))
                    dialog.material_fields["phase_Gc"].setText("100")
                    dialog.material_fields["length_scale"].setText("1.")
                    dialog.spin_increments.setValue(2)
                    dialog.txt_mesh_size.setText(".5")
                    dialog._on_run_clicked()
                    deadline=time.monotonic()+45
                    while time.monotonic()<deadline:
                        application.processEvents()
                        if hasattr(dialog,"viewer") and not dialog.worker.isRunning():
                            break
                        if not dialog.worker.isRunning() and "failed" in dialog.log_output.toPlainText().lower():
                            raise AssertionError(dialog.log_output.toPlainText())
                        time.sleep(.01)
                    else:
                        raise AssertionError("Desktop solid dialog did not finish: "+dialog.log_output.toPlainText())
                    result=dialog.viewer.dm.solid_result
                    assert result.converged and len(result.steps)==2
                    assert result.reinforcement_results
                    assert dialog.viewer.step_combo.count()==2
                    assert dialog.viewer._phase_values
                    assert "phase" in [dialog.viewer.combo.itemText(i) for i in range(dialog.viewer.combo.count())]
                    output=json.loads(Path(dialog.worker.result_path).read_text(encoding="utf-8-sig"))
                    assert output["analysis"]["phase_field_material"]["Gc"]==100.
                    assert output["analysis"]["phase_field_material"]["length_scale"]==1.
                    assert output["phase_node_indices"] and output["external_loads"]
                    ordinary=json.loads(path.read_text(encoding="utf-8-sig"))
                    assert ordinary["elements"] and ordinary["loads"]
                    assert "solid_elements" not in ordinary and "solid_analysis" not in ordinary
                    assert "solid_reinforcement" not in ordinary
                    dialog.viewer.close()
                    dialog.close()
                    window.undo_stack.setClean()
                    window.close()
                    # MainWindow's terminal owns its normal stdout stream;
                    # restore the process console before widget teardown.
                    sys.stdout,sys.stderr=original_stdout,original_stderr
                    window.deleteLater()
                    QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
                    application.processEvents()
            print("Existing editable beam Solid Engine menu passed")
        ''')
        environment=os.environ.copy(); environment["QT_QPA_PLATFORM"]="offscreen"
        result=subprocess.run([sys.executable,"-c",source],cwd=Path(__file__).resolve().parents[1],
            env=environment,capture_output=True,text=True,timeout=80)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn("Existing editable beam Solid Engine menu passed",result.stdout)


if __name__ == "__main__":
    unittest.main()
