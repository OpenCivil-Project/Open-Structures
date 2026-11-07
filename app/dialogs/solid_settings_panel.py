"""Editable solid numerical settings, independent of the surrounding dialog layout."""

import math

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGroupBox,
                             QHBoxLayout, QLabel, QLineEdit, QSpinBox, QVBoxLayout, QWidget)
from core.solver.solid_elements.solid_run_presets import preset_overrides


# name, label with units, kind, default, optional saved override, tooltip
SPECS = (
 ('steps', 'Nominal steps', 'int', 100, True, 'Saved case increments or an explicit run-only count. Adaptive acceptance can differ.'),
 ('results_saved', 'Saved-state mode', [('Final State Only', 'Final State Only'), ('Multiple States', 'Multiple States')], 'Multiple States', True, 'Accepted diagnostics and recoverable checkpoints are retained independently of successful export sampling.'),
 ('min_saved_states', 'Minimum saved states', 'int', 1, True, 'Choose among actual accepted states; this does not manufacture equilibrium states.'),
 ('max_saved_states', 'Maximum saved states', 'int0', 100, True, 'Zero means unlimited. Accepted diagnostics remain complete.'),
 ('max_iterations', 'Maximum Newton iterations', 'int', 40, True, 'Maximum corrections per attempted increment.'),
 ('relative_force_tolerance', 'Relative force tolerance (1)', 'float', 1e-8, True, 'Force equilibrium remains mandatory for every convergence criterion.'),
 ('absolute_force_tolerance', 'Absolute force tolerance (N)', 'float', 1e-6, True, 'Absolute component of the physical force-equilibrium tolerance.'),
 ('relative_displacement_tolerance', 'Relative increment tolerance (1)', 'float', 1e-8, True, 'Relative tolerance on the accepted Newton displacement correction.'),
 ('absolute_displacement_tolerance', 'Absolute increment tolerance (m)', 'float', 1e-12, True, 'Absolute tolerance on the Newton displacement correction.'),
 ('control_tolerance', 'Control displacement tolerance (m)', 'float', 1e-6, True, 'Saved work-conjugate control equilibrium remains mandatory.'),
 ('target_displacement', 'Target displacement (m)', 'signed', -.01, True, 'Absolute target; override applies only to the selected case, not its predecessors.'),
 ('geometric_nonlinearity', 'Continuum geometry', [('Small strain', False), ('Total Lagrangian', True)], False, True, 'Run-only geometry choice applies consistently to the entire continuation chain.'),
 ('quadrature', 'Quadrature', [('Four points', 'four'), ('Keast 14 points', 'keast14'), ('Duffy four', 'duffy4'), ('Hex8 eight Gauss points', 'eight')], 'four', True, 'Legacy Auto uses saved quadrature or TL/keast14 and small-strain/four.'),
 ('element_type', 'Continuum element', [('Tet10', 'Tet10'), ('Hex8 B-bar (small strain)', 'Hex8 B-bar')], 'Tet10', False, 'Hex8 requires straight rectangular prisms with compatible shared caps, small strain, and eight Gauss points.'),
 ('backend', 'Linear solver', [('Legacy SciPy calls', 'legacy'), ('SciPy SuperLU', 'scipy'), ('Auto validated backend', 'auto'), ('PARDISO', 'pardiso'), ('CHOLMOD (verified SPD)', 'cholmod'), ('CG (verified SPD)', 'cg'), ('MINRES (SPD preconditioner)', 'minres'), ('GMRES / ILU', 'gmres')], 'legacy', False, 'Unavailable or unvalidated optional backends log a direct SciPy fallback. Krylov choices check the true residual.'),
 ('cpu_threads', 'CPU threads', [('Auto (existing limits)', 'auto'), ('1', 1), ('2', 2), ('4', 4), ('All cores', 'all')], 'auto', False, 'Scoped threadpoolctl limits; Legacy Auto leaves the existing limits unchanged.'),
 ('cached_ordering', 'Cache SuperLU ordering', 'bool', False, False, 'An opt-in ordering optimization. SciPy does not expose reusable symbolic factorization.'),
 ('iterative_tolerance', 'Krylov tolerance (1)', 'float', 1e-11, False, 'Default 1e-11; true residual is verified before acceptance. Failure falls back to a direct solve.'),
 ('use_pyamg', 'Use optional AMG preconditioning', 'bool', False, False, 'Only where an installed, applicable pyamg preconditioner is available.'),
 ('assembly_workers', 'Numerical assembly workers', 'int', 1, False, '1 retains serial batching. Threaded immutable chunks are collected in original order.'),
 ('use_numba', 'Use optional Numba kernels', 'bool', False, False, 'Float64 without fastmath; unavailable kernels use the NumPy fallback.'),
 ('newton_method', 'Newton correction method', [('Full Newton', 'full'), ('Modified Newton', 'modified'), ('Limited-memory inverse Broyden', 'broyden')], 'full', False, 'Actual forces and material trials are always evaluated. Invalid updates restart full Newton.'),
 ('newton_refresh_interval', 'Tangent refresh interval (iterations)', 'int', 3, False, 'Modified Newton refreshes factorization after this many corrections.'),
 ('broyden_memory', 'Broyden update memory', 'int', 5, False, 'Maximum inverse updates before a refresh; instability restarts full Newton.'),
 ('line_search', 'Enable line search', 'bool', True, True, 'Use a saved case setting or explicitly enable/disable backtracking for this run.'),
 ('line_search_scheme', 'Backtracking scheme', [('Legacy halving', 'legacy'), ('Safeguarded cubic', 'cubic')], 'legacy', False, 'Cubic search is safeguarded; legacy values retain the existing candidate order.'),
 ('line_search_steps', 'Maximum backtracking trials', 'int', 12, True, 'Saved halving/cubic trial limit; failed trials never commit material states.'),
 ('max_cutbacks', 'Maximum legacy cutbacks', 'int0', 12, True, 'Legacy recursive depth limit; adaptive stepping uses its minimum fraction.'),
 ('residual_merit', 'Line-search merit', [('Legacy force/control norm', 'legacy'), ('Energy-weighted residual', 'energy')], 'legacy', False, 'Energy merit uses a positive diagonal compliance approximation, not a physical stored-energy balance.'),
 ('convergence_criterion', 'Convergence criterion', [('Legacy force plus increment', 'legacy'), ('Force', 'force'), ('Displacement increment', 'displacement_increment'), ('Energy', 'energy')], 'legacy', False, 'Physical force and control equilibrium remain mandatory for every choice.'),
 ('relative_energy_tolerance', 'Relative energy tolerance (1)', 'float', 1e-8, False, 'Additional energy criterion; physical force/control checks cannot be bypassed.'),
 ('absolute_energy_tolerance', 'Absolute energy tolerance (N·m)', 'float', 1e-12, False, 'Absolute part of the additional energy criterion.'),
 ('secant_fallback', 'Use stabilized secant fallback', 'bool', False, False, 'A logged correction tangent after backtracking failure; acceptance still uses the actual physical residual.'),
 ('stepping_method', 'Path stepping', [('Legacy recursion', 'legacy'), ('Adaptive increments', 'adaptive')], 'legacy', False, 'Adaptive stepping remembers accepted/rejected sizes; rejection halves the increment.'),
 ('initial_fraction', 'Initial path fraction (1)', 'float', .01, False, 'Absolute normalized path fraction at the start of the adaptive controller.'),
 ('maximum_fraction', 'Maximum path fraction (1)', 'float', .05, False, 'Caps adaptive growth; the final accepted increment lands exactly on the target.'),
 ('minimum_step', 'Minimum path fraction (1)', 'float', 1e-4, True, 'Saved minimum or explicit override; minimum <= initial <= maximum for adaptive stepping.'),
 ('target_iterations', 'Target Newton iterations', 'int', 6, False, 'Adaptive easy/difficult convergence target; also the explicit run-time-estimate assumption.'),
 ('step_growth', 'Maximum increment growth (1)', 'float', 1.5, False, 'Adaptive growth lies between 1 and 1.5.'),
 ('damage_viscosity', 'Damage viscosity (normalized path)', 'float0', 0., False, 'Backward-Euler damage relaxation. Zero directly dispatches the unchanged inviscid law; results depend on viscosity and step size.'),
 ('onset_limiting', 'Limit increments after damage onset', 'bool', False, False, 'First accepted inviscid tensile-damage increase caps the next accepted increments.'),
 ('onset_fraction', 'Damage-onset cap (1)', 'float', .001, False, 'Maximum fraction during onset limiting; not below the minimum adaptive fraction.'),
 ('onset_steps', 'Accepted increments under onset cap', 'int', 5, False, 'Default five accepted increments after the first inviscid tensile-damage increase.'),
 ('control_method', 'Path-following control', [('Displacement control', 'displacement'), ('Spherical arc length', 'spherical'), ('Cylindrical arc length', 'cylindrical')], 'displacement', False, 'Arc length requires supported combinations and full Newton; crossing the target uses an exact terminal displacement attempt.'),
 ('arc_load_weight', 'Arc load weight (m / λ)', 'float', .01, True, 'Explicit spherical load/displacement scaling. Saved/Auto is allowed when the controller derives it.'),
 ('arc_maximum_steps', 'Maximum arc-length steps', 'int', 2000, False, 'Accepted arc controller limit; incomplete termination saves accepted states.'),
 ('arc_constraint_tolerance', 'Relative arc constraint tolerance (1)', 'float', 1e-8, False, 'The physical force residual and terminal displacement tolerance still apply.'),
)

PRESETS = ('Legacy (exact)', 'Fast', 'Robust cracking', 'Accurate', 'Custom')
SAVED_ATTRS = {'steps': 'max_total_steps', 'max_iterations': 'max_nr_iter',
    'relative_force_tolerance': 'iter_conv_tol', 'minimum_step': 'min_step_frac',
    'target_displacement': 'disp_control_magnitude', 'control_tolerance': 'disp_control_tol',
    'line_search': 'use_line_search'}

AT1_UNSUPPORTED = frozenset(('element_type','backend', 'cached_ordering', 'iterative_tolerance',
    'use_pyamg', 'assembly_workers', 'use_numba', 'newton_method',
    'newton_refresh_interval', 'broyden_memory', 'line_search_scheme',
    'residual_merit', 'convergence_criterion', 'relative_energy_tolerance',
    'absolute_energy_tolerance', 'secant_fallback', 'stepping_method',
    'initial_fraction', 'maximum_fraction', 'step_growth', 'damage_viscosity',
    'onset_limiting', 'onset_fraction', 'onset_steps', 'control_method',
    'arc_load_weight', 'arc_maximum_steps', 'arc_constraint_tolerance'))


class SolidSettingsPanel(QWidget):
    edited = pyqtSignal()
    preset_changed = pyqtSignal(str)

    def __init__(self, parent=None, external_controls=None, recommendation=None):
        super().__init__(parent)
        self.controls, self.overrides, self.saved_labels = {}, {}, {}
        self._loading = False; self._enabled = True; self._constitutive = 'concrete_damage'
        self._saved = {}; self._recommendation = recommendation; self._note = ''; self._last_control_method = 'displacement'
        external_controls = external_controls or {}
        layout = QVBoxLayout(self); layout.setContentsMargins(0, 0, 0, 0)
        self.preset_combo = QComboBox(); self.preset_combo.addItems(PRESETS)
        self.preset_combo.setToolTip('Legacy is selected on first use. Selecting a preset fills the controls; subsequent edits mark it Custom.')
        layout.addWidget(QLabel('Solid numerical preset:')); layout.addWidget(self.preset_combo)
        self.preset_note = QLabel(); self.preset_note.setWordWrap(True); layout.addWidget(self.preset_note)
        group = QGroupBox('Explicit settings for this run'); form = QFormLayout(group)
        layout.addWidget(group)
        for name, label, kind, default, optional, tooltip in SPECS:
            control = external_controls.get(name) or self._widget(kind, default)
            self.controls[name] = control; control.setToolTip(tooltip)
            row = QWidget(); row_layout = QVBoxLayout(row); row_layout.setContentsMargins(0, 0, 0, 0)
            line = QHBoxLayout()
            if name not in external_controls:
                line.addWidget(control, 1)
            else:
                existing = QLabel('Value uses the existing control above.'); existing.setWordWrap(True); line.addWidget(existing, 1)
            if optional:
                override = QCheckBox('Override'); override.setChecked(False)
                override.setToolTip('Use this explicit run-only value without changing the saved case.')
                self.overrides[name] = override; line.addWidget(override)
                override.toggled.connect(self._changed)
            row_layout.addLayout(line)
            saved = QLabel(); saved.setWordWrap(True); self.saved_labels[name] = saved
            row_layout.addWidget(saved); form.addRow(label+':', row)
            signal = control.toggled if isinstance(control, QCheckBox) else control.currentIndexChanged if isinstance(control, QComboBox) else control.valueChanged if isinstance(control, QSpinBox) else control.textChanged
            signal.connect(self._changed)
        self.profile_control = external_controls.get('profile')
        if self.profile_control is not None:
            self.profile_control.toggled.connect(self._changed)
        self.preset_combo.currentTextChanged.connect(self.select_preset)
        self.select_preset('Legacy (exact)')

    @staticmethod
    def _widget(kind, default):
        if isinstance(kind, list):
            control = QComboBox()
            for label, value in kind:
                control.addItem(label, value)
            control.setCurrentIndex(control.findData(default)); return control
        if kind in ('int', 'int0'):
            control = QSpinBox(); control.setRange(0 if kind == 'int0' else 1, 2147483647)
            control.setValue(int(default))
            if kind == 'int0':
                control.setSpecialValueText('0')
            return control
        if kind == 'bool':
            control = QCheckBox('Enabled'); control.setChecked(default); return control
        return QLineEdit(f'{default:.9g}')

    def _set(self, name, value, override=None):
        control = self.controls[name]
        loading=self._loading; self._loading=True
        try:
            if isinstance(control, QCheckBox): control.setChecked(bool(value))
            elif isinstance(control, QComboBox):
                index = control.findData(value)
                if index < 0: raise ValueError(f'Unsupported {name}: {value}')
                control.setCurrentIndex(index)
            elif isinstance(control, QSpinBox): control.setValue(int(value))
            else: control.setText(str(float(value)))
            if override is not None and name in self.overrides:
                self.overrides[name].setChecked(override)
        finally:
            self._loading=loading
        if not loading: self._changed()

    def is_overridden(self, name):
        return name in self.overrides and self.overrides[name].isChecked()

    def _changed(self, *args):
        if self._loading: return
        self._loading = True
        method=self.controls['control_method'].currentData()
        reset_arc=method != 'displacement' and self._last_control_method == 'displacement'
        dependency_notes = []
        if reset_arc:
            for name,value in (('newton_method','full'),('line_search_scheme','legacy'),
                               ('residual_merit','legacy'),('secant_fallback',False),('onset_limiting',False)):
                self._set(name,value)
            if self.controls['convergence_criterion'].currentData() not in ('legacy','force'):
                self._set('convergence_criterion','legacy')
            dependency_notes.append('Arc settings reset unsupported choices to full Newton, legacy halving, physical force/control convergence, secant fallback off and onset limiting off.')
        if self.controls['stepping_method'].currentData() != 'adaptive' and self.controls['onset_limiting'].isChecked():
            self._set('onset_limiting', False)
            dependency_notes.append('Legacy stepping reset damage-onset limiting off because it requires adaptive increments.')
        if self.controls['backend'].currentData() not in ('scipy', 'auto') and self.controls['cached_ordering'].isChecked():
            self._set('cached_ordering', False)
            dependency_notes.append('The selected backend reset cached SuperLU ordering off; this choice requires SciPy or Auto.')
        self.preset_combo.setCurrentText('Custom')
        self._loading = False
        self.apply_enabled_state(self._enabled)
        self._set_note(' '.join(dependency_notes) if dependency_notes else
            'Custom: explicit controls below determine this run. Saved labels show the original case values.')
        self.edited.emit()

    def select_preset(self, name):
        if self._loading or name == 'Custom': return
        if self._constitutive == 'at1_phase_field' and name in ('Fast', 'Robust cracking'):
            raise ValueError('AT1 does not support the Fast or Robust cracking numerical combinations')
        self._loading = True
        try:
            for key, _, _, default, optional, _ in SPECS:
                self._set(key, self._saved.get(key, default) if optional else default, override=False if optional else None)
            for key, value in preset_overrides(name, self._recommendation).items():
                self._set(key, value, override=True if key in self.overrides else None)
            self.preset_combo.setCurrentText(name)
        finally:
            self._loading = False
        self.apply_enabled_state(self._enabled)
        note = 'Saved controls, geometry and quadrature; existing SciPy calls/thread limits; serial batching; inviscid full Newton.' if name == 'Legacy (exact)' else \
            'Small-strain/four, adaptive stepping and modified Newton/cubic search are numerical and modeling changes. Saved force tolerance is retained unless overridden.' if name in ('Fast', 'Robust cracking') else \
            'TL/keast14, force tolerance 1e-8, full Newton and legacy stepping with halving search. Zero damage viscosity.'
        if name == 'Robust cracking': note += ' Viscosity 1e-3 and the five-increment onset cap change damage evolution.'
        self._set_note(note); self.preset_changed.emit(name)

    def set_saved_case(self, case):
        self._loading = True
        try:
            for name, _, kind, default, optional, _ in SPECS:
                if optional:
                    attribute = SAVED_ATTRS.get(name, name)
                    value = getattr(case, attribute, default) if case is not None else default
                    geometry = str(getattr(case, 'geom_nonlin', 'None')).lower()
                    if name == 'geometric_nonlinearity': value = geometry not in ('none', '', 'linear')
                    if name == 'quadrature': value = 'keast14' if geometry not in ('none', '', 'linear') else 'four'
                    if name == 'arc_load_weight': value = default
                    if name == 'line_search_steps': value = 12 if getattr(case,'use_line_search',False) else 1
                    if name == 'max_cutbacks': value = 12 if getattr(case,'auto_cutback',True) else 0
                    if name == 'steps' and getattr(case,'case_type','Nonlinear Static') == 'Linear Static': value = 1
                    if name == 'max_saved_states' and value < 0: value = 0
                    self._saved[name] = value
                    self.saved_labels[name].setText(f'Saved: {value}' if name != 'quadrature' else f'Saved / Auto: {value}')
                    if not self.is_overridden(name): self._set(name, value)
                else:
                    self.saved_labels[name].setText('Legacy numerical choice' if name != 'element_type' else 'Tet10 continuum')
        finally: self._loading = False
        self.apply_enabled_state(self._enabled)

    def set_constitutive_model(self, model):
        self._constitutive = model
        if model == 'at1_phase_field':
            try:
                previous = self.requested_values(validate_model=False)
            except ValueError:
                previous = None
            self._loading = True
            try:
                for name, _, _, default, optional, _ in SPECS:
                    if name in AT1_UNSUPPORTED:
                        self._set(name, default, override=False if optional else None)
                if previous is None or any(previous[name] != (None if optional else default)
                       for name, _, _, default, optional, _ in SPECS if name in AT1_UNSUPPORTED):
                    self.preset_combo.setCurrentText('Custom')
            finally:
                self._loading = False
            self._set_note('AT1: unsupported backend, assembly and Newton/path options have been reset and disabled. Saved equilibrium controls remain available.')
        elif model != 'concrete_damage':
            try:
                viscosity = float(self.controls['damage_viscosity'].text())
            except ValueError:
                viscosity = None
            if viscosity != 0. or self.controls['onset_limiting'].isChecked():
                self._loading = True
                try:
                    self._set('damage_viscosity', 0.)
                    self._set('onset_limiting', False)
                    self.preset_combo.setCurrentText('Custom')
                finally:
                    self._loading = False
                self._set_note('The selected material has no concrete damage evolution. Damage viscosity has been reset to zero and damage-onset limiting is off; these values stay cleared when returning to concrete.')
        self.apply_enabled_state(self._enabled)

    def _set_note(self, note):
        self._note = note
        self.preset_note.setText(note + (' Advanced solid settings are disabled in Elastic mode.' if not self._enabled else ''))

    def apply_enabled_state(self, enabled):
        self._enabled = bool(enabled); self.preset_combo.setEnabled(enabled)
        arc = self.controls['control_method'].currentData() != 'displacement'
        adaptive = self.controls['stepping_method'].currentData() == 'adaptive'
        newton = self.controls['newton_method'].currentData()
        search = self.controls['line_search'].isChecked()
        backend = self.controls['backend'].currentData()
        self._last_control_method=self.controls['control_method'].currentData()
        if not self.is_overridden('line_search_steps'):
            saved=self._saved.get('line_search_steps',12)
            effective=12 if search and self.is_overridden('line_search') and saved == 1 else saved
            loading=self._loading; self._loading=True
            try: self._set('line_search_steps',effective)
            finally: self._loading=loading
        for name, control in self.controls.items():
            active = enabled and (name not in self.overrides or self.is_overridden(name))
            if self._constitutive == 'at1_phase_field' and name in AT1_UNSUPPORTED: active = False
            if name == 'damage_viscosity': active &= self._constitutive == 'concrete_damage'
            if name in ('onset_limiting', 'onset_fraction', 'onset_steps'): active &= self._constitutive == 'concrete_damage' and adaptive and not arc
            if name == 'control_method': active &= self._constitutive != 'at1_phase_field'
            if name in ('initial_fraction','maximum_fraction','step_growth'): active &= adaptive or arc
            if name == 'newton_refresh_interval': active &= newton in ('modified','broyden')
            if name == 'broyden_memory': active &= newton == 'broyden'
            if name in ('line_search_scheme','line_search_steps','residual_merit','secant_fallback'): active &= search and not arc
            if name in ('relative_energy_tolerance','absolute_energy_tolerance'): active &= self.controls['convergence_criterion'].currentData() == 'energy' and not arc
            if name in ('arc_load_weight','arc_maximum_steps','arc_constraint_tolerance'): active &= arc
            if name == 'cached_ordering': active &= backend in ('scipy','auto')
            if name in ('iterative_tolerance','use_pyamg'): active &= backend in ('cg','minres','gmres')
            control.setEnabled(active)
        for name, override in self.overrides.items():
            override.setEnabled(enabled and not (self._constitutive == 'at1_phase_field' and name in AT1_UNSUPPORTED))
        for name in ('newton_method','convergence_criterion'):
            combo = self.controls[name]
            allowed=('full',) if name == 'newton_method' else ('legacy','force')
            for index in range(combo.count()): combo.model().item(index).setEnabled(not arc or combo.itemData(index) in allowed)
        for index in range(self.preset_combo.count()):
            item = self.preset_combo.model().item(index)
            item.setEnabled(self._constitutive != 'at1_phase_field' or self.preset_combo.itemText(index) not in ('Fast', 'Robust cracking'))
        self._set_note(self._note)

    def requested_values(self, material_assumptions=(), validate_model=True):
        values = {'preset': self.preset_combo.currentText(), 'profile': self.profile_control.isChecked() if self.profile_control else False,
                  'material_assumptions': tuple(material_assumptions)}
        for name, label, kind, _, optional, _ in SPECS:
            control = self.controls[name]
            if optional and not self.is_overridden(name): values[name] = None; continue
            if isinstance(control, QCheckBox): value = control.isChecked()
            elif isinstance(control, QComboBox): value = control.currentData()
            elif isinstance(control, QSpinBox): value = control.value()
            else:
                try: value = float(control.text())
                except ValueError as exc: raise ValueError(f'{label} must be a finite number') from exc
                if not math.isfinite(value) or kind != 'signed' and (value < 0 or value == 0 and kind != 'float0'):
                    raise ValueError(f'{label} must be finite and {"nonnegative" if kind == "float0" else "positive"}')
            values[name] = value
        if validate_model and self._constitutive == 'at1_phase_field':
            for name, _, _, default, optional, _ in SPECS:
                if name in AT1_UNSUPPORTED and values[name] != (None if optional else default):
                    raise ValueError(f'AT1 does not support the selected {name} option')
        minimum_saved = values['min_saved_states'] if values['min_saved_states'] is not None else self._saved.get('min_saved_states',1)
        maximum_saved = values['max_saved_states'] if values['max_saved_states'] is not None else self._saved.get('max_saved_states',100)
        if maximum_saved > 0 and minimum_saved > maximum_saved:
            raise ValueError('Minimum saved states must not exceed the maximum')
        if values['onset_limiting']:
            if values['stepping_method'] != 'adaptive':
                raise ValueError('Damage-onset limiting requires adaptive stepping')
            minimum = values['minimum_step'] if values['minimum_step'] is not None else self._saved.get('minimum_step',1e-4)
            if values['onset_fraction'] < minimum:
                raise ValueError('Damage-onset cap must not be below the minimum path fraction')
        return values

    def settings(self, factory, material_assumptions=()):
        return factory(**self.requested_values(material_assumptions))

    def uses_legacy_numerics(self):
        values = self.requested_values()
        for name, _, _, default, optional, _ in SPECS:
            if name in ('steps', 'max_iterations', 'element_type'): continue
            if values[name] != (None if optional else default): return False
        return True

    def load_values(self, values):
        self._loading = True
        try:
            for name, _, _, _, optional, _ in SPECS:
                if name not in values: continue
                value = values[name]
                if optional and value is None: self.overrides[name].setChecked(False); continue
                self._set(name, value, override=True if optional else None)
            self.preset_combo.setCurrentText(values.get('preset', 'Custom'))
            if self.profile_control is not None: self.profile_control.setChecked(values.get('profile', False))
        finally: self._loading = False
        self.apply_enabled_state(self._enabled)
        name = self.preset_combo.currentText()
        self._set_note(f'{name}: restored explicit controls; saved labels describe the original case values.')


def suggest_fracture_energies(fc_pa):
    fc = float(fc_pa)
    if not math.isfinite(fc) or fc <= 0: raise ValueError('Compressive strength must be finite and positive in Pa')
    fcm = fc/1e6+8.; gf = 73.*fcm**.18; gc = 150.*gf
    return gf, gc, f'Assumed mean strength fcm=fc/MPa+8={fcm:.12g} MPa; estimated Gf=73*fcm^0.18={gf:.12g} N/m; heuristic Gc=150*Gf={gc:.12g} N/m.'


class _Hex8SettingsPanel(SolidSettingsPanel):
    """Keep Tet settings intact while selecting the independently gated Hex path."""
    def __init__(self,*args,**kwargs):
        self._hex_kind='Tet10'
        self._prior_tet=None
        super().__init__(*args,**kwargs)

    def _hex_choices(self):
        return (('geometric_nonlinearity',False,True),('quadrature','eight',True),
                ('assembly_workers',1,None),('use_numba',False,None),('control_method','displacement',None))

    def _hex_reset(self):
        for name,value,override in self._hex_choices():
            self._set(name,value,override)

    def _changed(self,*args):
        if self._loading:
            return
        kind=self.controls['element_type'].currentData()
        self._loading=True
        try:
            if kind == 'Hex8 B-bar':
                if self._constitutive == 'at1_phase_field':
                    self._set('element_type','Tet10')
                    kind='Tet10'
                else:
                    if self._hex_kind != kind:
                        self._prior_tet={}
                        for name,_,_ in self._hex_choices():
                            control=self.controls[name]
                            value=control.currentData() if hasattr(control,'currentData') else control.value() if hasattr(control,'value') else control.isChecked()
                            self._prior_tet[name]=(value,self.is_overridden(name) if name in self.overrides else None)
                    self._hex_reset()
            elif self._hex_kind == 'Hex8 B-bar' and self._prior_tet is not None:
                for name,(value,override) in self._prior_tet.items():
                    self._set(name,value,override)
                self._prior_tet=None
            self._hex_kind=kind
        finally:
            self._loading=False
        super()._changed(*args)
        if kind == 'Hex8 B-bar':
            self._set_note(self._note+' Hex8 B-bar uses small strain and eight Gauss points. It requires straight rectangular prisms and compatible shared caps; arc length and Tet10 assembly acceleration are disabled.')

    def apply_enabled_state(self,enabled):
        if self.controls.get('element_type') is not None and self.controls['element_type'].currentData() == 'Hex8 B-bar':
            loading=self._loading
            self._loading=True
            try:
                self._hex_reset()
            finally:
                self._loading=loading
        super().apply_enabled_state(enabled)
        kind=self.controls['element_type'].currentData()
        self._hex_kind=kind
        if kind == 'Hex8 B-bar':
            for name,_,_ in self._hex_choices():
                self.controls[name].setEnabled(False)
                if name in self.overrides:
                    self.overrides[name].setEnabled(False)
        quad=self.controls['quadrature']
        for index in range(quad.count()):
            quad.model().item(index).setEnabled(quad.itemData(index) == 'eight' if kind == 'Hex8 B-bar' else quad.itemData(index) != 'eight')

    def set_constitutive_model(self,model):
        if model == 'at1_phase_field' and self.controls['element_type'].currentData() == 'Hex8 B-bar':
            loading=self._loading
            self._loading=True
            try:
                self._set('element_type','Tet10')
                for name in ('geometric_nonlinearity','quadrature'):
                    self._set(name,self._saved.get(name,False if name == 'geometric_nonlinearity' else 'four'),False)
                self._prior_tet=None
                self._hex_kind='Tet10'
            finally:
                self._loading=loading
        super().set_constitutive_model(model)

SolidSettingsPanel=_Hex8SettingsPanel
