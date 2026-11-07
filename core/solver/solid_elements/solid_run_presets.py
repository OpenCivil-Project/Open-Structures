"""Shared API and dialog solid presets; acceleration comes from measured gates."""

from core.solver.solid_elements.solid_run_settings import SolidRunSettings

PRESET_NAMES = ('Legacy (exact)', 'Fast', 'Robust cracking', 'Accurate')
ACCELERATION_KEYS = ('backend', 'cpu_threads', 'assembly_workers', 'use_numba')
MEASURED_FAST_ACCELERATION = {'backend': 'legacy', 'cpu_threads': 1,
    'assembly_workers': 1, 'use_numba': True}
MEASURED_ACCELERATION_PROVENANCE = {
    'report': 'validation/solid_nonlinear/SOLVER_ROBUSTNESS.md',
    'date': '2026-11-07', 'mesh_size_m': .15,
    'formulation': 'small-strain/four', 'paired_median_incremental_speedup': 1.150,
    'thread_counts_measured': [1, 2, 4, 'all'],
    'assembly_factorization_median_seconds': [2.529, 3.699, 4.932, 4.109],
    'note': 'Measured on the current beam/runtime. TL/keast14 JIT was slower (0.947x) and is not adopted.'}


def preset_overrides(name, recommendation=None):
    if name not in PRESET_NAMES:
        raise ValueError(f'Unknown solid preset: {name}')
    values = {}
    if name in ('Fast', 'Robust cracking'):
        if recommendation is None:
            recommendation = MEASURED_FAST_ACCELERATION
        values = {'geometric_nonlinearity': False, 'quadrature': 'four', 'steps': 100,
            'stepping_method': 'adaptive', 'initial_fraction': .01, 'maximum_fraction': .05,
            'minimum_step': 1e-4, 'target_iterations': 6, 'step_growth': 1.5,
            'newton_method': 'modified', 'newton_refresh_interval': 3,
            'line_search': True, 'line_search_scheme': 'cubic', 'secant_fallback': True}
        if recommendation is not None:
            unknown = set(recommendation)-set(ACCELERATION_KEYS)
            if unknown: raise ValueError('Unsupported acceleration recommendation: '+', '.join(sorted(unknown)))
            values.update(recommendation)
        if name == 'Robust cracking':
            values.update(damage_viscosity=1e-3, onset_limiting=True, onset_fraction=.001, onset_steps=5)
    elif name == 'Accurate':
        values = {'geometric_nonlinearity': True, 'quadrature': 'keast14',
                  'relative_force_tolerance': 1e-8, 'line_search': True}
    return values


def preset_acceleration_provenance(name):
    """Return the measured recommendation's origin separately from its effects."""
    if name not in PRESET_NAMES:
        return None
    if name not in ('Fast', 'Robust cracking'):
        return None
    return {**MEASURED_ACCELERATION_PROVENANCE,
            'recommended_settings': dict(MEASURED_FAST_ACCELERATION),
            'thread_counts_measured': list(MEASURED_ACCELERATION_PROVENANCE['thread_counts_measured']),
            'assembly_factorization_median_seconds': list(MEASURED_ACCELERATION_PROVENANCE['assembly_factorization_median_seconds'])}




def preset_settings(name, *, recommendation=None, **overrides):
    values = preset_overrides(name, recommendation)
    values.update(overrides)
    return SolidRunSettings(preset=name, **values)
