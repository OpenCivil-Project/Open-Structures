"""Private E dialog plumbing with real editable models and mocked worker mechanics."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication
from app.dialogs.solid_analysis_dialog import SolidAnalysisDialog, SolidAnalysisWorker
from app.dialogs.solid_model_snapshot import snapshot_editable_model, file_sha256
from core.solver.solid_elements.solid_run_presets import preset_settings
from core.solver.solid_elements.nonlinear_solver import NewtonOptions
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from test_solid_dialog import editable_model, Window


class DialogSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.directory=tempfile.TemporaryDirectory(); self.addCleanup(self.directory.cleanup)
        self.root=Path(self.directory.name); self.path=self.root/'beam.mf'; self.prefs=self.root/'prefs.json'
        self.model=editable_model()
        with redirect_stdout(StringIO()): self.window=Window(self.model,self.path)
        self.addCleanup(self.window.close)
        self.dialog=self.new_dialog(); self.addCleanup(self.dialog.close)

    def new_dialog(self):
        return SolidAnalysisDialog(self.window,preferences_path=self.prefs,snapshot_root=self.root)

    def test_fast_and_robust_settings_reach_config_without_default_tolerance_override(self):
        saved=self.model.load_cases['CURRENT_AXIAL']; saved.iter_conv_tol=2e-4
        self.dialog._on_case_changed()
        for name in ('Fast','Robust cracking'):
            self.dialog.settings_panel.select_preset(name)
            config=self.dialog._analysis_config()
            self.assertNotIn('options',config); self.assertNotIn('load_factors',config)
            self.assertIsNone(config['settings'].relative_force_tolerance)
            self.assertTrue(config['use_case_controls'])
            self.assertEqual(saved.iter_conv_tol,2e-4)
        self.assertEqual(config['settings'].damage_viscosity,1e-3)

    def test_first_use_legacy_and_material_edits_mark_custom(self):
        self.assertEqual(self.dialog.settings_panel.preset_combo.currentText(),'Legacy (exact)')
        self.dialog.settings_panel.select_preset('Fast')
        self.dialog.txt_rebar_hardening.setText('1e9')
        self.assertEqual(self.dialog.settings_panel.preset_combo.currentText(),'Custom')
        self.dialog.settings_panel.select_preset('Accurate'); self.dialog.material_fields['Gf'].setText('110')
        self.assertEqual(self.dialog.settings_panel.preset_combo.currentText(),'Custom')
        self.assertTrue(all(field.toolTip() for field in self.dialog.material_fields.values()))

    def test_manual_legacy_mapping_and_explicit_saved_count_override(self):
        self.dialog.cmb_analysis.setCurrentIndex(1)
        self.dialog.chk_case_controls.setChecked(False); self.dialog.spin_increments.setValue(3)
        config=self.dialog._analysis_config()
        self.assertEqual(config['load_factors'],[1/3,2/3,1.])
        self.assertEqual(config['options'],{'max_iterations':self.dialog.spin_iterations.value(),'store_history':True})
        self.dialog.chk_case_controls.setChecked(True)
        self.dialog.settings_panel.overrides['steps'].setChecked(True); self.dialog.spin_increments.setValue(23)
        config=self.dialog._analysis_config(); self.assertEqual(config['settings'].steps,23)
        self.assertNotIn('load_factors',config)

    def test_separate_hardening_and_heuristic_assumption_metadata(self):
        self.dialog.cmb_analysis.setCurrentIndex(1)
        self.dialog.txt_rebar_hardening.setText('2e9'); self.dialog._suggest_fracture()
        config=self.dialog._analysis_config()
        self.assertEqual(config['embedded_rebar_hardening'],2e9)
        self.assertNotIn('H',config['material'])
        self.assertIn('heuristic Gc',config['settings'].material_assumptions[0])
        self.assertTrue(self.dialog.material_fields['Gf'].isEnabled())
        self.dialog.cmb_constitutive.setCurrentIndex(self.dialog.cmb_constitutive.findData('j2_steel'))
        self.dialog.material_fields['H'].setText('3e9')
        config=self.dialog._analysis_config()
        self.assertEqual(config['material']['H'],3e9); self.assertEqual(config['embedded_rebar_hardening'],2e9)
        self.assertIn('Continuum J2',self.dialog.material_labels['H'].text())

    def test_dialog_persistence_restores_controls_and_preserves_other_preferences(self):
        self.prefs.write_text('{"theme":"light","recent_projects":["unrelated"]}')
        self.dialog.settings_panel.select_preset('Robust cracking'); self.dialog._suggest_fracture()
        self.dialog.material_fields['ft'].setText('2.5e6'); self.dialog.txt_rebar_hardening.setText('2e9')
        self.dialog.txt_mesh_size.setText('.12'); self.dialog._save_solid_preferences()
        expected=self.dialog._analysis_config()['settings'].metadata()
        restored=self.new_dialog(); self.addCleanup(restored.close)
        self.assertEqual(restored._analysis_config()['settings'].metadata(),expected)
        self.assertEqual(restored.material_fields['ft'].text(),'2.5e6')
        self.assertEqual(restored.txt_mesh_size.text(),'.12'); self.assertEqual(restored.txt_rebar_hardening.text(),'2e9')
        data=json.loads(self.prefs.read_text()); self.assertEqual(data['theme'],'light'); self.assertEqual(data['recent_projects'],['unrelated'])

    def test_full_run_and_estimate_consume_snapshot_without_save_model(self):
        self.model.loads[0].fx=2.; before=file_sha256(self.path); save_calls=self.window.save_calls
        consumed=[]
        def solver(path,*args,**kwargs):
            consumed.append((json.loads(Path(path).read_text()),kwargs)); return True,None,[],None
        with patch.object(SolidAnalysisWorker,'start',lambda worker:worker.run()), \
             patch.object(self.dialog,'_on_worker_finished'), \
             patch('app.dialogs.solid_analysis_dialog.run_solid_analysis',side_effect=solver):
            self.dialog._run_worker('full','CURRENT_AXIAL',.15)
        self.assertEqual(consumed[0][0]['loads'][0]['fx'],2.)
        self.assertEqual(consumed[0][1]['source_identity'],str(self.path))
        self.assertEqual(self.dialog.worker.result_path,str(self.root/'beam_CURRENT_AXIAL_solid_results.json'))
        self.assertEqual(file_sha256(self.path),before); self.assertEqual(self.window.save_calls,save_calls)
        self.assertEqual(self.model.loads[0].fx,2.); self.assertEqual(list(self.root.glob('opencivil-solid-*')),[])
        measured=[]
        def estimator(path,*args,**kwargs):
            measured.append(json.loads(Path(path).read_text())['loads'][0]['fx'])
            return {'seconds_per_iteration':.01,'estimated_seconds':1.}
        with patch.object(SolidAnalysisWorker,'start',lambda worker:worker.run()), \
             patch.object(self.dialog,'_on_worker_finished'), \
             patch('core.solver.solid_elements.solid_main_engine.estimate_solid_run',side_effect=estimator):
            self.dialog._run_worker('estimate','CURRENT_AXIAL',.15)
        self.assertEqual(measured,[2.]); self.assertEqual(file_sha256(self.path),before)
        self.assertEqual(self.window.save_calls,save_calls); self.assertEqual(list(self.root.glob('opencivil-solid-*')),[])

    def test_preview_preserves_existing_save_behavior(self):
        initial=self.window.save_calls; self.model.loads[0].fx=2.
        with redirect_stdout(StringIO()), patch.object(SolidAnalysisWorker,'start',lambda worker:worker.run()), \
             patch.object(self.dialog,'_on_worker_finished'), \
             patch('app.dialogs.solid_analysis_dialog.run_mesh_only',return_value=(False,None)):
            self.dialog._run_worker('mesh_only','CURRENT_AXIAL',.15)
        self.assertEqual(self.window.save_calls,initial+1)
        self.assertEqual(json.loads(self.path.read_text())['loads'][0]['fx'],2.)

    def test_worker_error_and_start_error_cleanup_snapshot(self):
        snapshot=snapshot_editable_model(self.model,self.root)
        worker=SolidAnalysisWorker(snapshot.path,'CURRENT_AXIAL',.15,source_identity=self.path,snapshot=snapshot)
        finished=[]; worker.finished.connect(lambda *values:finished.append(values))
        with patch('app.dialogs.solid_analysis_dialog.run_solid_analysis',side_effect=RuntimeError('backend failed')):
            worker.run()
        self.assertEqual(finished[0][0],False); self.assertFalse(Path(snapshot.path).exists())
        with patch.object(SolidAnalysisWorker,'start',side_effect=RuntimeError('cannot start')):
            self.dialog._run_worker('full','CURRENT_AXIAL',.15)
        self.assertEqual(list(self.root.glob('opencivil-solid-*')),[])
        self.assertIn('cannot start',self.dialog.log_output.toPlainText())

    def test_shared_api_presets_match_visible_controls(self):
        for name in ('Legacy (exact)','Fast','Robust cracking','Accurate'):
            with self.subTest(name=name):
                self.dialog.settings_panel.select_preset(name)
                visible=self.dialog.settings_panel.settings(SolidRunSettings).metadata()
                self.assertEqual(visible,preset_settings(name).metadata())

    def test_premesh_failure_finishes_profile_before_failure_signal(self):
        snapshot=snapshot_editable_model(self.model,self.root)
        worker=SolidAnalysisWorker(snapshot.path,'CURRENT_AXIAL',.15,source_identity=self.path,snapshot=snapshot,
            analysis_config={'nonlinear':True,'settings':SolidRunSettings(profile=True)})
        destination=Path(worker.result_path); seen=[]
        worker.finished.connect(lambda *args:seen.append((args[0],destination.with_suffix('.prof').exists())))
        with patch('app.dialogs.solid_analysis_dialog.run_mesh_only',return_value=(False,None)) as mesh:
            worker.run()
        self.assertEqual(seen,[(False,True)])
        self.assertIs(mesh.call_args.kwargs['run_control'],worker.run_control)
        self.assertTrue(destination.with_suffix('.profile.txt').exists())
        metadata=json.loads(destination.with_suffix('.run.json').read_text())['metadata']
        self.assertEqual(metadata['completion'],'incomplete'); self.assertEqual(metadata['termination_reason'],'worker_error')
        self.assertEqual(metadata['source_identity'],str(self.path))
        self.assertEqual(metadata['source_snapshot_sha256'],snapshot.source_snapshot_sha256)
        self.assertFalse(Path(snapshot.path).exists())

    def test_advanced_manual_counts_preserve_saved_path_and_force_tolerance(self):
        saved=self.model.load_cases['CURRENT_AXIAL']; saved.iter_conv_tol=2e-4
        self.dialog._on_case_changed(); self.dialog.settings_panel.select_preset('Fast')
        self.dialog.chk_case_controls.setChecked(False); config=self.dialog._analysis_config()
        self.assertTrue(config['use_case_controls']); self.assertNotIn('load_factors',config); self.assertNotIn('options',config)
        self.assertIsNone(config['settings'].relative_force_tolerance)
        copied=SimpleNamespace(name=saved.name,options=NewtonOptions(relative_force_tolerance=saved.iter_conv_tol),
            geometric_nonlinearity=False,kinematics='small_strain',load_factors=[1.],results_saved='Multiple States',
            min_saved_states=1,max_saved_states=30,control_vector=None,target_displacement=None)
        actual=config['settings'].resolve_plan(copied,saved.name).options
        self.assertEqual(actual.relative_force_tolerance,2e-4); self.assertEqual(actual.newton_method,'modified')
        self.assertEqual(saved.iter_conv_tol,2e-4)
