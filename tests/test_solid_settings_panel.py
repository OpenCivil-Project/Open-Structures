"""Focused private Stage E controls/preset checks; no solver work."""

from dataclasses import fields
from types import SimpleNamespace
import unittest
from PyQt6.QtWidgets import QApplication, QCheckBox, QSpinBox
from app.dialogs.solid_settings_panel import SPECS, SolidSettingsPanel, suggest_fracture_energies
from core.solver.solid_elements.solid_run_settings import SolidRunSettings


class SettingsPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app = QApplication.instance() or QApplication([])

    def panel(self, **kwargs):
        panel = SolidSettingsPanel(**kwargs); self.addCleanup(panel.close)
        panel.set_saved_case(SimpleNamespace(max_total_steps=30, max_nr_iter=40,
            iter_conv_tol=2e-4, min_step_frac=1e-4, geom_nonlin='P-Delta',
            disp_control_magnitude=-.01, results_saved='Multiple States', min_saved_states=2,
            max_saved_states=30, use_line_search=False))
        return panel

    def test_first_use_legacy_saved_controls_and_labels(self):
        panel = self.panel(); settings = panel.settings(SolidRunSettings)
        self.assertEqual(settings.preset, 'Legacy (exact)')
        self.assertIsNone(settings.steps); self.assertIsNone(settings.geometric_nonlinearity)
        self.assertIsNone(settings.relative_force_tolerance); self.assertFalse(settings.damage_viscosity)
        self.assertIn('2', panel.saved_labels['relative_force_tolerance'].text())
        self.assertIn('keast14', panel.saved_labels['quadrature'].text())
        self.assertTrue(all(control.toolTip() for control in panel.controls.values()))
        self.assertTrue(all(label.text() for label in panel.saved_labels.values()))

    def test_fast_and_robust_retain_saved_force_tolerance(self):
        panel = self.panel(recommendation={'backend':'scipy','cpu_threads':2,'assembly_workers':2})
        panel.select_preset('Fast'); fast = panel.settings(SolidRunSettings)
        self.assertEqual((fast.steps, fast.geometric_nonlinearity, fast.quadrature),(100,False,'four'))
        self.assertEqual((fast.stepping_method,fast.newton_method,fast.newton_refresh_interval),('adaptive','modified',3))
        self.assertIsNone(fast.relative_force_tolerance); self.assertEqual(fast.backend,'scipy')
        self.assertEqual(fast.cpu_threads,2); self.assertEqual(fast.assembly_workers,2)
        panel.select_preset('Robust cracking'); robust = panel.settings(SolidRunSettings)
        self.assertEqual(robust.damage_viscosity,1e-3)
        self.assertEqual((robust.onset_limiting,robust.onset_fraction,robust.onset_steps),(True,.001,5))
        self.assertIsNone(robust.relative_force_tolerance)
        self.assertIn('change damage evolution',panel.preset_note.text())

    def test_leaving_robust_concrete_clears_disabled_damage_choices_for_j2_and_elastic(self):
        for model in ('j2_steel', 'elastic'):
            with self.subTest(model=model):
                panel = self.panel()
                panel.select_preset('Robust cracking')
                panel.set_constitutive_model(model)
                settings = panel.settings(SolidRunSettings)
                self.assertEqual(settings.preset, 'Custom')
                self.assertEqual(settings.damage_viscosity, 0.)
                self.assertFalse(settings.onset_limiting)
                self.assertFalse(panel.controls['damage_viscosity'].isEnabled())
                self.assertFalse(panel.controls['onset_limiting'].isEnabled())
                self.assertIn('reset to zero', panel.preset_note.text())
                panel.set_constitutive_model('concrete_damage')
                returned = panel.settings(SolidRunSettings)
                self.assertEqual(returned.damage_viscosity, 0.)
                self.assertFalse(returned.onset_limiting)
                self.assertEqual(returned.preset, 'Custom')
                self.assertTrue(panel.controls['damage_viscosity'].isEnabled())

    def test_legacy_material_switch_keeps_exact_defaults_and_preset(self):
        panel = self.panel()
        for model in ('j2_steel', 'elastic', 'concrete_damage'):
            panel.set_constitutive_model(model)
            settings = panel.settings(SolidRunSettings)
            self.assertEqual(settings.preset, 'Legacy (exact)')
            self.assertEqual(settings.damage_viscosity, 0.)
            self.assertFalse(settings.onset_limiting)
            self.assertTrue(panel.uses_legacy_numerics())

    def test_switching_to_legacy_stepping_clears_disabled_onset_without_restoring_it(self):
        panel = self.panel()
        panel.select_preset('Robust cracking')
        panel._set('target_iterations', 7)
        self.assertTrue(panel.settings(SolidRunSettings).onset_limiting)
        panel._set('stepping_method', 'legacy')
        settings = panel.settings(SolidRunSettings)
        self.assertEqual(settings.preset, 'Custom')
        self.assertFalse(settings.onset_limiting)
        self.assertEqual(settings.damage_viscosity, .001)
        self.assertFalse(panel.controls['onset_limiting'].isEnabled())
        self.assertIn('requires adaptive increments', panel.preset_note.text())
        panel._set('stepping_method', 'adaptive')
        self.assertFalse(panel.settings(SolidRunSettings).onset_limiting)

    def test_backend_transition_clears_only_unsupported_cached_ordering(self):
        for backend in ('legacy', 'pardiso', 'cholmod', 'cg', 'minres', 'gmres'):
            with self.subTest(backend=backend):
                panel = self.panel()
                panel._set('backend', 'scipy')
                panel._set('cached_ordering', True)
                panel._set('backend', 'auto')
                self.assertTrue(panel.settings(SolidRunSettings).cached_ordering)
                panel._set('backend', backend)
                settings = panel.settings(SolidRunSettings)
                self.assertFalse(settings.cached_ordering)
                self.assertEqual(settings.backend, backend)
                self.assertEqual(settings.preset, 'Custom')
                self.assertFalse(panel.controls['cached_ordering'].isEnabled())
                self.assertIn('reset cached SuperLU ordering off', panel.preset_note.text())
                panel._set('backend', 'scipy')
                self.assertFalse(panel.settings(SolidRunSettings).cached_ordering)

    def test_accurate_reset_and_edits_become_custom(self):
        panel = self.panel(); panel.select_preset('Robust cracking'); panel.select_preset('Accurate')
        settings = panel.settings(SolidRunSettings)
        self.assertEqual((settings.geometric_nonlinearity,settings.quadrature,settings.relative_force_tolerance),(True,'keast14',1e-8))
        self.assertEqual((settings.newton_method,settings.stepping_method,settings.damage_viscosity),('full','legacy',0.))
        panel.controls['relative_force_tolerance'].setText('2e-8')
        self.assertEqual(panel.preset_combo.currentText(),'Custom')
        panel.select_preset('Legacy (exact)'); self.assertTrue(panel.uses_legacy_numerics())
        self.assertIsNone(panel.settings(SolidRunSettings).relative_force_tolerance)

    def test_every_control_is_present_in_typed_requested_metadata(self):
        panel = self.panel()
        names = {field.name for field in fields(SolidRunSettings)}
        for name, _, kind, default, optional, _ in SPECS:
            with self.subTest(name=name):
                panel.select_preset('Legacy (exact)')
                if name == 'cached_ordering': panel._set('backend','scipy')
                if name == 'onset_limiting': panel._set('stepping_method','adaptive')
                value = default
                if isinstance(kind,list): value = kind[1][1] if len(kind)>1 else kind[0][1]
                elif kind == 'bool': value = not default
                elif kind in ('int','int0'): value = max(1,int(default)+1)
                elif name == 'step_growth': value = 1.4
                elif name == 'initial_fraction': value = .02
                elif name == 'maximum_fraction': value = .06
                elif name == 'iterative_tolerance': value = 2e-12
                elif name == 'target_displacement': value = -.02
                else: value = float(default)*1.1 if default else .001
                panel._set(name,value,override=True if optional else None)
                metadata = panel.settings(SolidRunSettings).metadata()
                self.assertIn(name,names); self.assertEqual(metadata[name],value)
                self.assertTrue(panel.saved_labels[name].text())

    def test_external_controls_keep_their_original_parent(self):
        external = QSpinBox(); external.setRange(1,10000); parent = external.parent()
        profile = QCheckBox()
        panel = self.panel(external_controls={'steps':external,'profile':profile})
        self.assertIs(external.parent(),parent)
        panel.overrides['steps'].setChecked(True); external.setValue(45); profile.setChecked(True)
        settings = panel.settings(SolidRunSettings)
        self.assertEqual(settings.steps,45); self.assertTrue(settings.profile)

    def test_invalid_values_and_unsupported_arc_combinations(self):
        panel = self.panel(); panel.controls['damage_viscosity'].setText('nan')
        with self.assertRaisesRegex(ValueError,'finite'): panel.settings(SolidRunSettings)
        panel.select_preset('Fast'); panel._set('control_method','spherical')
        self.assertEqual(panel.settings(SolidRunSettings).newton_method,'full')
        panel._set('newton_method','modified')
        with self.assertRaisesRegex(ValueError,'full Newton'): panel.settings(SolidRunSettings)
        panel.select_preset('Legacy (exact)'); panel.set_constitutive_model('at1_phase_field')
        self.assertFalse(panel.controls['control_method'].isEnabled())
        panel._set('newton_method','modified')
        with self.assertRaisesRegex(ValueError,'AT1'): panel.settings(SolidRunSettings)
        panel.select_preset('Legacy (exact)'); panel.set_constitutive_model('concrete_damage')
        self.assertFalse(panel.controls['onset_limiting'].isEnabled())
        panel.overrides['max_saved_states'].setChecked(True); panel.controls['max_saved_states'].setValue(1)
        with self.assertRaisesRegex(ValueError,'Minimum saved'): panel.settings(SolidRunSettings)

    def test_heuristic_fracture_energy_assumption(self):
        gf,gc,assumption = suggest_fracture_energies(30e6)
        self.assertAlmostEqual(gf,73*38**.18); self.assertEqual(gc,150*gf)
        self.assertIn('fcm=fc/MPa+8',assumption); self.assertIn('heuristic Gc',assumption)
        for value in (-1,0,float('nan')):
            with self.assertRaises(ValueError): suggest_fracture_energies(value)

    def test_at1_resets_and_disables_unsupported_advanced_combinations(self):
        from app.dialogs.solid_settings_panel import AT1_UNSUPPORTED
        panel=self.panel(); panel.select_preset('Robust cracking')
        panel._set('backend','gmres'); panel._set('assembly_workers',4); panel._set('use_numba',True)
        panel.set_constitutive_model('at1_phase_field')
        requested=panel.settings(SolidRunSettings).metadata()
        self.assertEqual(requested['stepping_method'],'legacy'); self.assertEqual(requested['newton_method'],'full')
        self.assertEqual(requested['backend'],'legacy'); self.assertEqual(requested['damage_viscosity'],0.)
        self.assertEqual(requested['assembly_workers'],1); self.assertFalse(requested['use_numba'])
        self.assertTrue(all(not panel.controls[name].isEnabled() for name in AT1_UNSUPPORTED))
        self.assertEqual(panel.preset_combo.currentText(),'Custom')
        with self.assertRaisesRegex(ValueError,'AT1'): panel.select_preset('Fast')
        panel._set('use_numba',True)
        with self.assertRaisesRegex(ValueError,'AT1'): panel.settings(SolidRunSettings)

    def test_elastic_mode_labels_disabled_advanced_settings(self):
        panel=self.panel(); panel.select_preset('Fast'); panel.apply_enabled_state(False)
        self.assertFalse(panel.preset_combo.isEnabled())
        self.assertIn('disabled in Elastic mode',panel.preset_note.text())
        panel.apply_enabled_state(True)
        self.assertNotIn('disabled in Elastic mode',panel.preset_note.text())

    def test_measured_acceleration_is_limited_to_small_strain_fast_presets(self):
        from core.solver.solid_elements.solid_run_presets import preset_acceleration_provenance
        panel=self.panel()
        for name in ('Fast','Robust cracking'):
            panel.select_preset(name); values=panel.settings(SolidRunSettings).metadata()
            self.assertEqual(values['cpu_threads'],1); self.assertTrue(values['use_numba'])
            self.assertEqual(values['backend'],'legacy'); self.assertEqual(values['assembly_workers'],1)
            self.assertEqual(preset_acceleration_provenance(name)['paired_median_incremental_speedup'],1.150)
        for name in ('Legacy (exact)','Accurate'):
            panel.select_preset(name); values=panel.settings(SolidRunSettings).metadata()
            self.assertEqual(values['cpu_threads'],'auto'); self.assertFalse(values['use_numba'])
            self.assertIsNone(preset_acceleration_provenance(name))

    def test_controls_follow_the_numerical_mode_that_uses_them(self):
        panel=self.panel()
        self.assertFalse(panel.controls['initial_fraction'].isEnabled())
        self.assertFalse(panel.controls['broyden_memory'].isEnabled())
        self.assertFalse(panel.controls['arc_maximum_steps'].isEnabled())
        self.assertFalse(panel.controls['iterative_tolerance'].isEnabled())
        panel.select_preset('Fast')
        self.assertTrue(panel.controls['initial_fraction'].isEnabled())
        self.assertTrue(panel.controls['newton_refresh_interval'].isEnabled())
        panel._set('newton_method','broyden'); self.assertTrue(panel.controls['broyden_memory'].isEnabled())
        panel._set('backend','gmres'); self.assertTrue(panel.controls['iterative_tolerance'].isEnabled())
        panel.select_preset('Legacy (exact)'); panel._set('control_method','spherical')
        self.assertTrue(panel.controls['arc_maximum_steps'].isEnabled())
        self.assertFalse(panel.controls['line_search_scheme'].isEnabled())

    def test_saved_linear_step_and_disabled_cutback_labels_match_case_mapping(self):
        panel=self.panel(); panel.set_saved_case(SimpleNamespace(case_type='Linear Static',max_total_steps=200,
            auto_cutback=False,geom_nonlin='None'))
        self.assertEqual(panel.controls['steps'].value(),1)
        self.assertEqual(panel.saved_labels['steps'].text(),'Saved: 1')
        self.assertEqual(panel.controls['max_cutbacks'].value(),0)
        self.assertEqual(panel.saved_labels['max_cutbacks'].text(),'Saved: 0')

    def test_entering_arc_resets_incompatible_choices_and_displays_effective_search_budget(self):
        panel=self.panel(); panel.select_preset('Robust cracking')
        self.assertEqual(panel.controls['line_search_steps'].value(),12)
        self.assertEqual(panel.saved_labels['line_search_steps'].text(),'Saved: 1')
        self.assertIsNone(panel.settings(SolidRunSettings).line_search_steps)
        panel._set('convergence_criterion','energy'); panel._set('control_method','spherical')
        settings=panel.settings(SolidRunSettings)
        self.assertEqual(settings.newton_method,'full'); self.assertEqual(settings.line_search_scheme,'legacy')
        self.assertFalse(settings.secant_fallback); self.assertFalse(settings.onset_limiting)
        self.assertEqual(settings.convergence_criterion,'legacy')
        self.assertIn('reset unsupported',panel.preset_note.text())

    def test_round_trip_requested_settings_keeps_saved_overrides(self):
        panel = self.panel(); panel.select_preset('Robust cracking')
        panel.overrides['target_displacement'].setChecked(True); panel.controls['target_displacement'].setText('-.03')
        values = panel.settings(SolidRunSettings).metadata()
        restored = self.panel(); restored.load_values(values)
        self.assertEqual(restored.settings(SolidRunSettings).metadata(),values)
