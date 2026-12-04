"""Hex8 settings, preview and worker end-to-end checks."""
from pathlib import Path
from types import SimpleNamespace
from copy import deepcopy
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
from tests.scratch_paths import workspace_scratch
import unittest
from unittest.mock import patch
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
sys.path.insert(0,str(root / 'tests'))
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PyQt6.QtWidgets import QApplication
from app.dialogs.solid_settings_panel import SolidSettingsPanel
from app.dialogs.solid_analysis_dialog import SolidAnalysisWorker, SolidAnalysisDialog
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from core.solver.solid_elements.solid_result_io import load_result
from test_solid_frame_loads import frame_model
from test_solid_dialog import editable_model, Window

class Hex8DialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application=QApplication.instance() or QApplication([])

    def panel(self):
        panel=SolidSettingsPanel()
        self.addCleanup(panel.close)
        panel.set_saved_case(SimpleNamespace(geom_nonlin='P-Delta',max_total_steps=30,
            max_nr_iter=40,iter_conv_tol=1e-4,min_step_frac=1e-4,use_line_search=False))
        return panel

    def test_hex_selection_resets_supported_choices_and_records_saved_values(self):
        panel=self.panel()
        panel.select_preset('Fast')
        self.assertTrue(panel.controls['use_numba'].isChecked())
        panel._set('element_type','Hex8 B-bar')
        settings=panel.settings(SolidRunSettings)
        self.assertEqual(settings.element_type,'Hex8 B-bar')
        self.assertFalse(settings.geometric_nonlinearity)
        self.assertEqual(settings.quadrature,'eight')
        self.assertEqual(settings.assembly_workers,1)
        self.assertFalse(settings.use_numba)
        self.assertEqual(settings.control_method,'displacement')
        self.assertEqual(settings.preset,'Custom')
        self.assertIn('True',panel.saved_labels['geometric_nonlinearity'].text())
        for field in ('geometric_nonlinearity','quadrature','assembly_workers','use_numba','control_method'):
            self.assertFalse(panel.controls[field].isEnabled())
        self.assertTrue(panel.controls['cpu_threads'].isEnabled())

    def test_tet_return_restores_prior_choices_and_presets_choose_tet(self):
        panel=self.panel()
        panel.select_preset('Fast')
        panel._set('element_type','Hex8 B-bar')
        panel._set('element_type','Tet10')
        settings=panel.settings(SolidRunSettings)
        self.assertTrue(settings.use_numba)
        self.assertEqual(settings.quadrature,'four')
        for preset in ('Legacy (exact)','Fast','Robust cracking','Accurate'):
            panel._set('element_type','Hex8 B-bar')
            panel.select_preset(preset)
            self.assertEqual(panel.settings(SolidRunSettings).element_type,'Tet10')

    def test_at1_resets_hex_type_and_eight_quad_before_validation(self):
        panel=self.panel()
        panel._set('element_type','Hex8 B-bar')
        panel.set_constitutive_model('at1_phase_field')
        settings=panel.settings(SolidRunSettings)
        self.assertEqual(settings.element_type,'Tet10')
        self.assertIsNone(settings.quadrature)
        self.assertFalse(panel.controls['element_type'].isEnabled())

    def test_hex_settings_roundtrip_through_loaded_preferences_values(self):
        panel=self.panel()
        panel._set('element_type','Hex8 B-bar')
        values=panel.requested_values()
        restored=self.panel()
        restored.load_values(values)
        self.assertEqual(restored.settings(SolidRunSettings),panel.settings(SolidRunSettings))

    def worker(self,mode):
        directory=tempfile.TemporaryDirectory(dir=workspace_scratch())
        self.addCleanup(directory.cleanup)
        source=Path(directory.name) / 'editable.mf'
        data=frame_model()
        data['loads']=[dict(type='nodal',node_id=2,pattern='D',fz=-100.)]
        source.write_text(json.dumps(data),encoding='utf-8')
        digest=hashlib.sha256(source.read_bytes()).hexdigest()
        settings=SolidRunSettings(element_type='Hex8 B-bar',geometric_nonlinearity=False,
            quadrature='eight',steps=2,cpu_threads=1)
        config={'nonlinear':mode=='full','settings':settings,'material_name':'C',
                'material':{'model':'elastic'},'section_reinforcement':False,'use_case_controls':True}
        worker=SolidAnalysisWorker(str(source),'C1',.25,mode=mode,analysis_config=config)
        finished=[]
        worker.finished.connect(lambda success,dm,stress,u:finished.append((success,dm,stress,u)))
        worker.run()
        self.assertEqual(len(finished),1)
        success,dm,_,_=finished[0]
        self.assertTrue(success,getattr(dm,'solid_error','worker error'))
        self.assertTrue(all(len(element['node_indices'])==8 for element in dm.elements))
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),digest)
        return worker,dm

    def test_actual_preview_worker_generates_structured_hex_mesh(self):
        worker,dm=self.worker('mesh_only')
        self.assertEqual(dm.mesh_formulation,'Hex8 B-bar small-strain')

    def test_actual_full_worker_uses_hex24_and_saves_eightip_results(self):
        worker,dm=self.worker('full')
        self.assertEqual(dm.solid_solver.dofs.shape[1],24)
        restored=load_result(worker.result_path)
        self.assertEqual(restored['analysis']['element_type'],'Hex8 B-bar')
        self.assertEqual(restored['accepted_step_count'],2)
        self.assertTrue(all(len(record['integration_points'])==8 for record in restored['stress_results']))

    def dialog(self):
        directory=tempfile.TemporaryDirectory(dir=workspace_scratch())
        self.addCleanup(directory.cleanup)
        folder=Path(directory.name)
        with contextlib.redirect_stdout(io.StringIO()):
            window=Window(editable_model(),folder/'editable.mf')
        self.addCleanup(window.close)
        dialog=SolidAnalysisDialog(window,preferences_path=folder/'preferences.json',snapshot_root=folder)
        self.addCleanup(dialog.close)
        dialog.cmb_analysis.setCurrentIndex(1)
        return dialog

    def test_elastic_top_mode_visibly_resets_hex_before_preview_or_full_run(self):
        dialog=self.dialog()
        dialog.settings_panel._set('element_type','Hex8 B-bar')
        dialog.cmb_analysis.setCurrentIndex(0)
        self.assertEqual(dialog.settings_panel.controls['element_type'].currentData(),'Tet10')
        self.assertIn('Elastic solid uses Tet10',dialog.settings_panel._note)
        self.assertNotIn('settings',dialog._analysis_config())

    def test_actual_dialog_preview_passes_displayed_hex_choice_to_worker(self):
        dialog=self.dialog()
        dialog.settings_panel._set('element_type','Hex8 B-bar')
        with patch.object(SolidAnalysisWorker,'start',return_value=None):
            dialog._run_worker('mesh_only','CURRENT_AXIAL',.15)
        settings=dialog.worker.analysis_config['settings']
        self.assertEqual(settings.element_type,'Hex8 B-bar')
        self.assertEqual(settings.quadrature,'eight')
        self.assertFalse(settings.geometric_nonlinearity)

    def test_fast_after_hex_fills_valid_actual_dialog_visible_controls(self):
        dialog=self.dialog()
        dialog.settings_panel._set('element_type','Hex8 B-bar')
        dialog.settings_panel.select_preset('Fast')
        settings=dialog._analysis_config()['settings']
        self.assertEqual(settings.element_type,'Tet10')
        self.assertEqual(settings.quadrature,'four')
        self.assertTrue(settings.use_numba)
        self.assertTrue(dialog.settings_panel.controls['use_numba'].isEnabled())

    def test_actual_dialog_preferences_restore_hex_before_analysis_mode_validation(self):
        dialog=self.dialog()
        dialog.settings_panel._set('element_type','Hex8 B-bar')
        expected=dialog._analysis_config()['settings'].metadata()
        dialog._save_solid_preferences()
        restored=SolidAnalysisDialog(dialog.main_window,preferences_path=dialog._solid_preferences.path,
            snapshot_root=Path(dialog.main_window.model.file_path).parent)
        self.addCleanup(restored.close)
        self.assertEqual(restored.cmb_analysis.currentIndex(),1)
        self.assertEqual(restored._analysis_config()['settings'].metadata(),expected)

if __name__ == '__main__':
    unittest.main(verbosity=2)
