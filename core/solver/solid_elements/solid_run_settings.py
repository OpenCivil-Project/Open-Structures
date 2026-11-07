"""Explicit solid-only choices, resolved without modifying saved case data."""

from copy import deepcopy
from dataclasses import asdict, dataclass
import math


@dataclass(frozen=True)
class SolidRunSettings:
    preset: str = 'Legacy (exact)'
    steps: int | None = None
    results_saved: str | None = None
    min_saved_states: int | None = None
    max_saved_states: int | None = None
    minimum_step: float | None = None
    max_iterations: int | None = None
    relative_force_tolerance: float | None = None
    absolute_force_tolerance: float | None = None
    relative_displacement_tolerance: float | None = None
    absolute_displacement_tolerance: float | None = None
    control_tolerance: float | None = None
    max_cutbacks: int | None = None
    material_assumptions: tuple[str, ...] = ()
    element_type: str = 'Tet10'
    geometric_nonlinearity: bool | None = None
    quadrature: str | None = None
    target_displacement: float | None = None
    profile: bool = False
    target_iterations: int = 6
    backend: str = 'legacy'
    cpu_threads: str | int = 'auto'
    cached_ordering: bool = False
    iterative_tolerance: float = 1e-11
    use_pyamg: bool = False
    newton_method: str = 'full'
    newton_refresh_interval: int = 3
    broyden_memory: int = 5
    line_search_scheme: str = 'legacy'
    residual_merit: str = 'legacy'
    convergence_criterion: str = 'legacy'
    secant_fallback: bool = False
    relative_energy_tolerance: float = 1e-8
    absolute_energy_tolerance: float = 1e-12
    line_search: bool | None = None
    line_search_steps: int | None = None
    damage_viscosity: float = 0.0
    stepping_method: str = 'legacy'
    initial_fraction: float = .01
    maximum_fraction: float = .05
    step_growth: float = 1.5
    onset_limiting: bool = False
    onset_fraction: float = .001
    onset_steps: int = 5
    assembly_workers: int = 1
    use_numba: bool = False

    control_method: str = 'displacement'
    arc_load_weight: float | None = None
    arc_maximum_steps: int = 2000
    arc_constraint_tolerance: float = 1e-8

    def __post_init__(self):
        if self.element_type not in ('Tet10', 'Hex8 B-bar'):
            raise ValueError('Unsupported solid element type')
        if self.element_type == 'Hex8 B-bar':
            if self.geometric_nonlinearity is not False:
                raise ValueError('Hex8 B-bar requires explicitly selected small strain')
            if self.quadrature not in (None, 'eight'):
                raise ValueError('Hex8 B-bar requires eight Gauss points')
            if self.assembly_workers != 1 or self.use_numba:
                raise ValueError('Hex8 B-bar does not support Tet10 threaded/JIT assembly')
            if getattr(self, 'control_method', 'displacement') != 'displacement':
                raise ValueError('Hex8 B-bar arc-length combinations are not gated')
        elif self.quadrature == 'eight':
            raise ValueError('Eight Gauss quadrature requires Hex8 B-bar')
        if not isinstance(self.material_assumptions,tuple) or any(not isinstance(value,str) for value in self.material_assumptions):
            raise ValueError('Material assumptions must be a tuple of strings')
        for name in ('absolute_force_tolerance','relative_displacement_tolerance',
                     'absolute_displacement_tolerance','control_tolerance'):
            value=getattr(self,name)
            if value is not None and (isinstance(value,bool) or not math.isfinite(value) or value <= 0):
                raise ValueError(f'{name} must be finite and positive')
        if self.max_cutbacks is not None and (isinstance(self.max_cutbacks,bool) or not isinstance(self.max_cutbacks,int) or self.max_cutbacks < 0):
            raise ValueError('max_cutbacks must be a nonnegative integer')
        if (self.min_saved_states is not None and self.max_saved_states is not None and
                self.max_saved_states > 0 and self.min_saved_states > self.max_saved_states):
            raise ValueError('Minimum saved solid states exceed the maximum')
        if self.control_method not in ('displacement', 'spherical', 'cylindrical'):
            raise ValueError('Unsupported solid path controller')
        if type(self.arc_maximum_steps) is not int or self.arc_maximum_steps < 1:
            raise ValueError('Arc accepted-step limit must be a positive integer')
        for name in ('arc_load_weight', 'arc_constraint_tolerance'):
            value = getattr(self, name)
            if value is not None and (not math.isfinite(value) or value <= 0):
                raise ValueError(f'{name} must be finite and positive')
        if self.control_method != 'displacement':
            if self.newton_method != 'full' or self.onset_limiting:
                raise ValueError('Arc length requires full Newton and onset limiting off')
            if (self.line_search_scheme != 'legacy' or self.residual_merit != 'legacy' or
                    self.convergence_criterion not in ('legacy', 'force') or self.secant_fallback):
                raise ValueError('Arc length supports the physical force criterion and halving search; '
                                 'cubic/energy/increment criteria and secant fallback are unsupported')
        if self.line_search is not None and not isinstance(self.line_search, bool):
            raise ValueError('line_search must be a boolean or None')
        if self.line_search_steps is not None and (type(self.line_search_steps) is not int or self.line_search_steps < 1):
            raise ValueError('line_search_steps must be a positive integer or None')
        if self.line_search_scheme not in ('legacy', 'cubic'):
            raise ValueError('Unsupported solid line-search scheme')
        if self.residual_merit not in ('legacy', 'energy'):
            raise ValueError('Unsupported solid residual merit')
        if self.convergence_criterion not in ('legacy', 'force', 'displacement_increment', 'energy'):
            raise ValueError('Unsupported solid convergence criterion')
        if not isinstance(self.secant_fallback, bool):
            raise ValueError('secant_fallback must be a boolean')
        for name in ('relative_energy_tolerance', 'absolute_energy_tolerance'):
            value = getattr(self, name)
            if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError(f'{name} must be finite and positive')
        if self.newton_method not in ('full', 'modified', 'broyden'):
            raise ValueError('Unsupported solid Newton correction method')
        for name in ('newton_refresh_interval', 'broyden_memory'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f'{name} must be a positive integer')
        if self.stepping_method not in ('legacy','adaptive'):
            raise ValueError('Unsupported solid stepping method')
        for name in ('initial_fraction','maximum_fraction','onset_fraction'):
            value = getattr(self,name)
            if isinstance(value,bool) or not math.isfinite(value) or value <= 0:
                raise ValueError(f'{name} must be finite and positive')
        if not self.initial_fraction <= self.maximum_fraction <= 1:
            raise ValueError('Initial path fraction must not exceed maximum or one')
        if isinstance(self.step_growth,bool) or not math.isfinite(self.step_growth) or not 1 <= self.step_growth <= 1.5:
            raise ValueError('Adaptive path growth must lie in [1,1.5]')
        if not isinstance(self.onset_limiting,bool):
            raise ValueError('onset_limiting must be a boolean')
        if isinstance(self.onset_steps,bool) or not isinstance(self.onset_steps,int) or self.onset_steps < 1:
            raise ValueError('onset_steps must be a positive integer')
        if self.onset_limiting and self.stepping_method != 'adaptive':
            raise ValueError('Damage-onset limiting requires adaptive stepping')
        if self.stepping_method == 'adaptive' and self.minimum_step is not None and self.minimum_step > self.initial_fraction:
            raise ValueError('Minimum adaptive fraction must not exceed initial fraction')
        if self.onset_limiting and self.minimum_step is not None and self.onset_fraction < self.minimum_step:
            raise ValueError('Damage-onset cap must not be below the minimum path fraction')
        if isinstance(self.damage_viscosity,bool) or not math.isfinite(self.damage_viscosity) or self.damage_viscosity < 0:
            raise ValueError('damage_viscosity must be finite and nonnegative')
        if isinstance(self.assembly_workers, bool) or not isinstance(self.assembly_workers, int) or self.assembly_workers < 1:
            raise ValueError('Assembly workers must be a positive integer')
        if not isinstance(self.use_numba, bool):
            raise ValueError('Numba assembly selection must be a boolean')
        if self.backend not in ('legacy', 'scipy', 'auto', 'pardiso', 'cholmod', 'cg', 'minres', 'gmres'):
            raise ValueError('Unsupported solid linear backend')
        if not ((type(self.cpu_threads) is int and self.cpu_threads in (1, 2, 4)) or
                (type(self.cpu_threads) is str and self.cpu_threads in ('auto', 'all'))):
            raise ValueError('Solid CPU threads must be Auto, 1, 2, 4, or all')
        if not isinstance(self.cached_ordering, bool) or not isinstance(self.use_pyamg, bool):
            raise ValueError('Backend cached ordering and pyamg options must be booleans')
        if not math.isfinite(self.iterative_tolerance) or not 0 < self.iterative_tolerance <= 1e-9:
            raise ValueError('Iterative tolerance must be positive and no looser than 1e-9')
        if self.cached_ordering and self.backend not in ('scipy', 'auto'):
            raise ValueError('Cached SuperLU ordering requires SciPy or Auto backend')
        for name in ('steps', 'min_saved_states', 'max_iterations', 'target_iterations'):
            value = getattr(self, name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
                raise ValueError(f'{name} must be a positive integer')
        if self.max_saved_states is not None and (isinstance(self.max_saved_states, bool) or
                not isinstance(self.max_saved_states, int) or self.max_saved_states < 0):
            raise ValueError('max_saved_states must be a nonnegative integer (zero means unlimited)')
        for name in ('minimum_step', 'relative_force_tolerance'):
            value = getattr(self, name)
            if value is not None and (not math.isfinite(value) or value <= 0):
                raise ValueError(f'{name} must be finite and positive')
        if self.minimum_step is not None and self.minimum_step > 1:
            raise ValueError('minimum_step must not exceed one')
        if self.target_displacement is not None and not math.isfinite(self.target_displacement):
            raise ValueError('target_displacement must be finite, in metres')
        if self.geometric_nonlinearity is not None and not isinstance(self.geometric_nonlinearity, bool):
            raise ValueError('geometric_nonlinearity must be a boolean or None')
        if not isinstance(self.profile, bool):
            raise ValueError('profile must be a boolean')
        if self.results_saved not in (None, 'Final State Only', 'Multiple States'):
            raise ValueError('Unsupported saved-state mode')
        if self.quadrature not in (None, 'four', 'keast14', 'duffy4', 'eight'):
            raise ValueError('Unsupported solid quadrature')

    def resolve_plan(self, plan, selected_case):
        """Geometry applies to the chain; target applies only to its selected case."""
        import numpy as np
        resolved = deepcopy(plan)
        if self.geometric_nonlinearity is not None:
            resolved.geometric_nonlinearity = self.geometric_nonlinearity
            resolved.kinematics = 'total_lagrangian' if self.geometric_nonlinearity else 'small_strain'
        if self.steps is not None:
            resolved.load_factors = np.arange(1, self.steps+1, dtype=float)/self.steps
        for name in ('results_saved', 'min_saved_states', 'max_saved_states'):
            if getattr(self, name) is not None:
                setattr(resolved, name, getattr(self, name))
        if resolved.max_saved_states > 0 and resolved.min_saved_states > resolved.max_saved_states:
            raise ValueError('Minimum saved solid states exceed the maximum')
        resolved.options.store_history = resolved.results_saved == 'Multiple States'
        for name in ('minimum_step', 'max_iterations', 'relative_force_tolerance',
                     'absolute_force_tolerance', 'relative_displacement_tolerance',
                     'absolute_displacement_tolerance', 'max_cutbacks'):
            if getattr(self, name) is not None:
                setattr(resolved.options, name, getattr(self, name))
        self._resolve_corrections(resolved.options)
        self._resolve_globalization(resolved.options, plan.options)
        resolved.options.__post_init__()
        if self.control_tolerance is not None:
            resolved.control_tolerance = self.control_tolerance
        if self.target_displacement is not None and plan.name == selected_case:
            if resolved.control_vector is None:
                raise ValueError('A target displacement override requires displacement control')
            resolved.target_displacement = self.target_displacement
        return resolved

    def resolve_options(self, options):
        resolved = deepcopy(options)
        for name in ('minimum_step', 'max_iterations', 'relative_force_tolerance',
                     'absolute_force_tolerance', 'relative_displacement_tolerance',
                     'absolute_displacement_tolerance', 'max_cutbacks'):
            if getattr(self, name) is not None:
                setattr(resolved, name, getattr(self, name))
        if self.results_saved is not None:
            resolved.store_history = self.results_saved == 'Multiple States'
        self._resolve_corrections(resolved)
        self._resolve_globalization(resolved, options)
        resolved.__post_init__()
        return resolved

    def _resolve_corrections(self, resolved):
        for name in ('newton_method', 'newton_refresh_interval', 'broyden_memory'):
            setattr(resolved, name, getattr(self, name))

    def _resolve_globalization(self, resolved, saved):
        for name in ('line_search_scheme', 'residual_merit', 'convergence_criterion',
                     'secant_fallback', 'relative_energy_tolerance', 'absolute_energy_tolerance',
                     'line_search', 'line_search_steps'):
            if getattr(self, name) is not None:
                setattr(resolved, name, getattr(self, name))
        # Saved use_line_search=False maps to one candidate. An explicit
        # enable must restore a real search budget, while custom budgets and
        # every Legacy default retain their saved values.
        if (self.line_search is True and not saved.line_search and
                saved.line_search_steps == 1 and self.line_search_steps is None):
            resolved.line_search_steps = 12

    def metadata(self):
        return asdict(self)
