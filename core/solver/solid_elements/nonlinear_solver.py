"""Independent quasi-static Newton solver for nonlinear 3D Tet10 solids.

Uses small strain or total-Lagrangian continuum kinematics, consistent material
and geometric tangents, prescribed DOFs, displacement control and cutbacks.
Optional backtracking leaves saved full-Newton semantics explicit. No frame, shell,
modal or time-history solver is called or modified. Legacy solid rigid-link
penalties may be included for compatibility with the existing solid mesher.
"""

from copy import deepcopy
from contextlib import nullcontext
from dataclasses import dataclass, field
import warnings
import operator
import time
import math

import numpy as np
from scipy.sparse import coo_matrix, csc_matrix, bmat, diags
from scipy.sparse.linalg import MatrixRankWarning, spsolve, splu

from .embedded_reinforcement import build_embedded_bars
from .materials import material_from_dict
from .nonlinear_element import NonlinearTet10
from .total_lagrangian import TotalLagrangianTet10, InvalidDeformationError
from .result_snapshots import (DeferredList, DeferredRecords, SnapshotStep,
                               element_snapshots, bar_snapshots, independent_records)
from .solid_run_control import measure, timed, count
from .solid_newton_globalization import requested_newton_changes


@dataclass
class NewtonOptions:
    max_iterations: int = 30
    relative_force_tolerance: float = 1e-8
    absolute_force_tolerance: float = 1e-6
    relative_displacement_tolerance: float = 1e-8
    absolute_displacement_tolerance: float = 1e-12
    line_search_steps: int = 12
    max_cutbacks: int = 12
    minimum_step: float = 1e-6
    store_history: bool = True
    line_search: bool = True
    newton_method: str = 'full'
    newton_refresh_interval: int = 3
    broyden_memory: int = 5
    line_search_scheme: str = 'legacy'
    residual_merit: str = 'legacy'
    convergence_criterion: str = 'legacy'
    secant_fallback: bool = False
    relative_energy_tolerance: float = 1e-8
    absolute_energy_tolerance: float = 1e-12

    def __post_init__(self):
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
        if not isinstance(self.line_search,(bool,np.bool_)):
            raise ValueError('Newton option line_search must be a boolean')
        self.line_search=bool(self.line_search)
        for name in ("max_iterations", "line_search_steps", "max_cutbacks"):
            value = getattr(self, name)
            if isinstance(value, bool) or int(value) != value or value < (1 if name != "max_cutbacks" else 0):
                raise ValueError(f"Invalid Newton option {name}")
            setattr(self, name, int(value))
        for name in ("relative_force_tolerance", "absolute_force_tolerance",
                     "relative_displacement_tolerance", "absolute_displacement_tolerance",
                     "minimum_step"):
            if not np.isfinite(getattr(self, name)) or getattr(self, name) <= 0:
                raise ValueError(f"Newton option {name} must be finite and positive")


@dataclass
class NonlinearSolidResult:
    displacements: np.ndarray
    reactions: np.ndarray
    element_results: list
    reinforcement_results: list
    steps: list = field(default_factory=list)
    converged: bool = True
    load_factor: float = 0.0
    external_loads: np.ndarray = None
    path_factor: float = 0.0
    control_displacement: float = None
    state_signature: object = field(default=None, repr=False)
    completion: str = 'complete'

    def __getattribute__(self, name):
        value = object.__getattribute__(self, name)
        if name in ('element_results', 'reinforcement_results') and isinstance(value, DeferredRecords):
            value = value.resolve()
            object.__setattr__(self, name, value)
        return value


class NonlinearConvergenceError(RuntimeError):
    """Failed target, with the last converged state available as partial_result."""
    def __init__(self, message, partial_result=None):
        super().__init__(message)
        self.partial_result = partial_result


class _IncrementFailure(RuntimeError):
    pass


class NonlinearSolidSolver:
    def __init__(self, dm, quadrature="four", options=None, reinforcement=None,
                 geometric_nonlinearity=False, run_control=None, linear_backend=None, run_settings=None):
        self.dm = dm
        self.run_control = run_control
        self.linear_backend = linear_backend
        self.run_settings = run_settings
        self.material_viscosity_overrides = []
        viscosity_changes = {}
        if not isinstance(geometric_nonlinearity,(bool,np.bool_)):
            raise ValueError('geometric_nonlinearity must be a boolean')
        self.geometric_nonlinearity=bool(geometric_nonlinearity)
        element_type=TotalLagrangianTet10 if self.geometric_nonlinearity else NonlinearTet10
        self.options = options or NewtonOptions()
        if not isinstance(self.options, NewtonOptions):
            raise TypeError("options must be NewtonOptions")
        try:
            if isinstance(dm.total_dofs, (bool, np.bool_)):
                raise TypeError
            self.total_dofs = operator.index(dm.total_dofs)
        except TypeError as exc:
            raise ValueError('total_dofs must be an integer') from exc
        if self.total_dofs <= 0 or not dm.elements:
            raise ValueError("Nonlinear solid analysis requires a nonempty Tet10 mesh")
        node_coordinates = np.empty((len(dm.nodes), 3))
        seen_indices = set()
        for node in dm.nodes:
            try:
                if isinstance(node['idx'], (bool, np.bool_)):
                    raise TypeError
                index = operator.index(node['idx'])
            except TypeError as exc:
                raise ValueError('Solid node idx must be an integer') from exc
            if index in seen_indices or not 0 <= index < len(dm.nodes):
                raise ValueError('Solid node indices must uniquely cover 0..n-1')
            seen_indices.add(index)
            coordinate = np.asarray(node['coords'], dtype=float)
            if coordinate.shape != (3,) or not np.all(np.isfinite(coordinate)):
                raise ValueError('Solid nodes require three finite coordinates')
            node_coordinates[index] = coordinate
        if self.total_dofs < len(dm.nodes)*3:
            raise ValueError('Insufficient solid translational DOFs')
        self.elements, self.dofs, self.element_ids = [], [], []
        for data in dm.elements:
            indices = np.asarray(data["node_indices"])
            if indices.dtype.kind not in 'iu':
                raise ValueError('Tet10 node_indices must be integers')
            indices = indices.astype(np.int64)
            if indices.shape != (10,) or len(set(indices)) != 10 or np.min(indices) < 0 or np.max(indices) >= len(dm.nodes):
                raise ValueError("Nonlinear solids require ten distinct, valid node indices")
            coordinates = np.asarray(data['coords'], dtype=float)
            expected_coordinates = node_coordinates[indices]
            scale = float(np.linalg.norm(np.ptp(expected_coordinates, axis=0)))
            tolerance = max(scale*1e-12, np.finfo(float).eps*np.max(np.abs(expected_coordinates))*8)
            if coordinates.shape != (10, 3) or not np.allclose(coordinates, expected_coordinates, rtol=0, atol=tolerance):
                raise ValueError('Tet10 coordinates disagree with connected solid nodes')
            material_data = data["material"]
            material = material_data if hasattr(material_data, "integrate") else material_from_dict(material_data)
            if run_settings is not None:
                from .viscous_concrete import material_with_viscosity
                old_kind = type(material).__name__
                old_viscosity = float(getattr(material,'damage_viscosity',0.))
                material = material_with_viscosity(material, run_settings.damage_viscosity)
                effective_viscosity = float(getattr(material,'damage_viscosity',0.))
                if old_viscosity != effective_viscosity or old_kind != type(material).__name__:
                    key = (old_kind,old_viscosity,type(material).__name__,effective_viscosity)
                    if key not in viscosity_changes:
                        viscosity_changes[key] = {'saved_material':old_kind,'saved_damage_viscosity':old_viscosity,
                            'effective_material':type(material).__name__,'effective_damage_viscosity':effective_viscosity,'elements':0}
                    viscosity_changes[key]['elements'] += 1
            self.elements.append(element_type(data["coords"], material, quadrature))
            self.dofs.append((indices[:, None]*3+np.arange(3)).ravel())
            self.element_ids.append(data["id"])
        if len(set(self.element_ids)) != len(self.element_ids):
            raise ValueError("Solid element IDs must be unique")
        if run_settings is not None and run_settings.damage_viscosity and not any(
                getattr(element.material,'damage_viscosity',0.) > 0 for element in self.elements):
            raise ValueError('Damage viscosity requires at least one concrete continuum material')
        self.material_viscosity_overrides = list(viscosity_changes.values())
        if run_control is not None:
            for change in self.material_viscosity_overrides:
                run_control.log(f"Material viscosity override: {change['saved_material']} / {change['saved_damage_viscosity']:.6g} "
                    f"-> {change['effective_material']} / {change['effective_damage_viscosity']:.6g}; {change['elements']} elements")
        self.dofs = np.asarray(self.dofs)
        self.rows = np.repeat(self.dofs, 30, axis=1).ravel()
        self.cols = np.tile(self.dofs, (1, 30)).ravel()
        self._cache_assembly_pattern()
        self._free_masks = {}
        self._free_patterns = {}
        if reinforcement is None:
            reinforcement = getattr(dm, "reinforcement", None)
            if reinforcement is None:
                reinforcement = getattr(dm, "raw", {}).get("solid_reinforcement", [])
        self.bars = build_embedded_bars(reinforcement, self.elements, self.element_ids)
        self.penalty = self._rigid_link_stiffness()
        self.result = None
        self.failed_attempts = []
        self._batch_evaluator = None
        self._bar_scatter = None

    def _rigid_link_stiffness(self):
        if not getattr(self.dm, "rigid_links", []):
            return csc_matrix((self.total_dofs, self.total_dofs))
        # Preserve the legacy mesher's penalty relation and six master DOFs.
        # Its existing builder is solid-specific; it invokes no analysis solver.
        from .solid_assembler import SolidAssembler
        rows, cols, data = SolidAssembler(self.dm)._build_rigid_links()
        if rows is None:
            return csc_matrix((self.total_dofs, self.total_dofs))
        return coo_matrix((data, (rows, cols)), shape=(self.total_dofs, self.total_dofs)).tocsc()

    def _cache_assembly_pattern(self):
        """Map the fixed element COO slots to sorted unique CSC value slots."""
        self._pattern_rows = self.rows.copy()
        self._pattern_cols = self.cols.copy()
        self._pattern_dofs = self.dofs.copy()
        self._pattern_total_dofs = self.total_dofs
        # COO -> CSC first buckets by column in input order, then sorts each
        # column's row indices before summing duplicates. Reuse SciPy's own
        # sorting permutation so penalty-sensitive reactions retain that exact
        # addition order as well as the fixed sparsity pattern.
        order = np.argsort(self.cols, kind='stable')
        input_counts = np.bincount(self.cols, minlength=self.total_dofs)
        skeleton = csc_matrix((order.astype(float), self.rows[order], np.r_[0, np.cumsum(input_counts)]),
                              shape=(self.total_dofs, self.total_dofs))
        skeleton.sort_indices()
        self._assembly_order = skeleton.data.astype(np.intp)
        rows = skeleton.indices
        cols = np.repeat(np.arange(self.total_dofs), input_counts)
        first = np.r_[True, (rows[1:] != rows[:-1]) | (cols[1:] != cols[:-1])]
        self._assembly_slots = np.cumsum(first)-1
        self._assembly_indices = rows[first].copy()
        counts = np.bincount(cols[first], minlength=self.total_dofs)
        self._assembly_indptr = np.r_[0, np.cumsum(counts)]

    def _free_mask(self, boundary_values):
        key = (self.total_dofs, tuple(sorted(boundary_values)))
        cache = getattr(self, '_free_masks', None)
        if cache is None:
            self._free_masks = cache = {}
        if key not in cache:
            free = np.ones(self.total_dofs, dtype=bool)
            free[list(key[1])] = False
            free.flags.writeable = False
            cache[key] = free
        return cache[key]

    def _free_tangent(self, stiffness, free):
        """Gather the free CSC values using a cached sparsity/index mapping."""
        if not isinstance(stiffness, csc_matrix):
            return stiffness[free, :][:, free]
        cache = getattr(self, '_free_patterns', None)
        if cache is None:
            self._free_patterns = cache = {}
        key = free.tobytes()
        pattern = cache.get(key)
        # Sparse addition drops exact zero entries. Refresh only when that
        # actual pattern changes, retaining the original sparse solve input.
        if (pattern is None or
                not np.array_equal(pattern[0], stiffness.indices) or
                not np.array_equal(pattern[1], stiffness.indptr)):
            slots = csc_matrix((np.arange(stiffness.nnz, dtype=np.intp),
                                stiffness.indices, stiffness.indptr), shape=stiffness.shape)
            selected = slots[free, :][:, free]
            pattern = (stiffness.indices.copy(), stiffness.indptr.copy(),
                       selected.data.copy(), selected.indices.copy(),
                       selected.indptr.copy(), selected.shape)
            cache[key] = pattern
        return csc_matrix((stiffness.data[pattern[2]], pattern[3].copy(), pattern[4].copy()),
                          shape=pattern[5])

    def _bar_assembly_layers(self):
        """Independent host layers retain each host's original bar-add order."""
        hosts = np.array([index for index, _ in self.bars], dtype=np.intp)
        cached = self._bar_scatter
        if cached is None or not np.array_equal(hosts, cached[0]):
            counts, layers = {}, []
            for number, host in enumerate(hosts):
                position = counts.get(int(host), 0)
                counts[int(host)] = position+1
                if position == len(layers):
                    layers.append(([], []))
                layers[position][0].append(host)
                layers[position][1].append(number)
            layers = [(np.asarray(h, dtype=np.intp), np.asarray(b, dtype=np.intp))
                      for h, b in layers]
            scatter = np.concatenate((self.dofs.ravel(), self.dofs[hosts].ravel()))
            self._bar_scatter = cached = (hosts, layers, scatter)
        return cached[1], cached[2]

    @timed('element_bar_mechanics')
    def assemble(self, displacement):
        count('assemblies')
        u = np.asarray(displacement, dtype=float)
        if u.shape != (self.total_dofs,) or not np.all(np.isfinite(u)):
            raise ValueError("Solid displacement must be a finite global DOF vector")
        ordinary_dofs = (type(self.dofs) is np.ndarray and
                         self.dofs.dtype == self._pattern_dofs.dtype and
                         np.array_equal(self.dofs, self._pattern_dofs))
        evaluation = None
        if ordinary_dofs:
            from .batch_assembler import BatchedSolidEvaluator
            if self._batch_evaluator is None:
                self._batch_evaluator = BatchedSolidEvaluator(self)
            evaluation = self._batch_evaluator.evaluate(u)
        if evaluation is not None:
            responses, bar_responses = evaluation.responses, evaluation.bar_responses
            # Keep continuum responses independent of the assembled bar terms.
            local_stiffness = evaluation.element_stiffness.copy()
            layers, scatter = self._bar_assembly_layers()
            for hosts, bars in layers:
                local_stiffness[hosts] += evaluation.bar_stiffness[bars]
            weights = np.concatenate((evaluation.element_force.ravel(),
                                      evaluation.bar_force.ravel()))
            force = np.bincount(scatter, weights=weights, minlength=self.total_dofs)
        else:
            # Replay the complete scalar API on unsupported/exceptional data,
            # retaining its original point order, hooks and validation behavior.
            responses = [el.evaluate(u[dof]) for el, dof in zip(self.elements, self.dofs)]
            local_stiffness = np.stack([r.stiffness for r in responses])
            if ordinary_dofs:
                force = np.bincount(self.dofs.ravel(),
                                    weights=np.stack([r.internal_force for r in responses]).ravel(),
                                    minlength=self.total_dofs)
            else:
                force = np.zeros(self.total_dofs)
                for dofs, response in zip(self.dofs, responses):
                    np.add.at(force, dofs, response.internal_force)
            bar_responses = []
            for index, bar in self.bars:
                response = bar.evaluate(u[self.dofs[index]])
                local_stiffness[index] += response.stiffness
                if ordinary_dofs:
                    # Constructor-validated host DOFs are distinct/nonnegative.
                    force[self.dofs[index]] += response.internal_force
                else:
                    np.add.at(force, self.dofs[index], response.internal_force)
                bar_responses.append(response)
        if (self.total_dofs == self._pattern_total_dofs and
                np.array_equal(self.rows, self._pattern_rows) and
                np.array_equal(self.cols, self._pattern_cols)):
            with measure('scatter'):
                values = np.bincount(self._assembly_slots,
                                     weights=local_stiffness.ravel()[self._assembly_order],
                                     minlength=len(self._assembly_indices))
                stiffness = csc_matrix((values, self._assembly_indices, self._assembly_indptr),
                                       shape=(self.total_dofs, self.total_dofs)) + self.penalty
        else:
            # Public scripting callers can alter maps after construction.
            # Their exceptional inputs retain the original COO/scatter checks.
            with measure('scatter'):
                stiffness = coo_matrix((local_stiffness.ravel(), (self.rows, self.cols)),
                                       shape=(self.total_dofs, self.total_dofs)).tocsc() + self.penalty
        force += self.penalty @ u
        return stiffness, force, responses, bar_responses

    def _boundary_values(self, prescribed):
        values = {}
        for node in self.dm.nodes:
            for component, restrained in enumerate(node.get("restraints", [False]*3)[:3]):
                if restrained:
                    values[int(node["idx"])*3+component] = 0.0
        raw_nodes = getattr(self.dm, "raw", {}).get("nodes", [])
        old_ids = {n["id"]: i for i, n in enumerate(sorted(raw_nodes, key=lambda n: n["id"]))}
        legacy_values = getattr(self.dm, "prescribed_displacements", {})
        force_based = hasattr(self.dm, "cut_node_forces")
        cut_nodes = getattr(self.dm, "cut_nodes", set())
        for link in getattr(self.dm, "rigid_links", []):
            match = next((n for n in raw_nodes if np.allclose(
                [n["x"], n["y"], n["z"]], link["master_coords"], rtol=0, atol=1e-5)), None)
            if force_based and match and match["id"] in cut_nodes:
                continue
            legacy = legacy_values.get(old_ids.get(match["id"]), [0.0]*6) if match else [0.0]*6
            for component, restrained in enumerate(link["restraints"]):
                if restrained:
                    values[link["master_dof_start"]+component] = float(legacy[component])
        values.update(prescribed or {})
        normalized = {}
        for dof, value in values.items():
            if isinstance(dof, bool) or int(dof) != dof or not 0 <= dof < self.total_dofs:
                raise ValueError(f"Invalid prescribed DOF {dof}")
            if not callable(value) and not np.isfinite(value):
                raise ValueError("Prescribed displacement must be finite")
            normalized[int(dof)] = value
        return normalized

    def _load_vector(self, source, factor):
        vector = np.asarray(source(factor) if callable(source) else float(factor)*source, dtype=float).copy()
        if vector.shape != (self.total_dofs,) or not np.all(np.isfinite(vector)):
            raise ValueError("Load path must return a finite global force vector")
        raw_nodes = getattr(self.dm, "raw", {}).get("nodes", [])
        for link in getattr(self.dm, "rigid_links", []):
            match = next((n for n in raw_nodes if np.allclose(
                [n["x"], n["y"], n["z"]], link["master_coords"], rtol=0, atol=1e-5)), None)
            cut_force = getattr(self.dm, "cut_node_forces", {}).get(match["id"]) if match else None
            if cut_force is not None:
                # Automatic cut loads follow proportional path scaling.
                # Supply explicit vectors to represent nonproportional submodel cut forces.
                if callable(source):
                    raise ValueError("Callable submodel paths require explicit master cut loads; "
                                     "remove automatic cut_node_forces after adding them")
                start = link["master_dof_start"]
                vector[start:start+6] += factor*np.asarray(cut_force)
        return vector

    @timed('line_search_overhead')
    def _increment(self, initial, target, source, boundary_values):
        if requested_newton_changes(self.options):
            from .solid_opt_in_newton import load_increment
            return load_increment(self, initial, target, source, boundary_values)
        options = self.options
        load = self._load_vector(source, target)
        u = initial.copy()
        free = self._free_mask(boundary_values)
        for dof, value in boundary_values.items():
            prescribed = value(target) if callable(value) else target*value
            if not np.isfinite(prescribed):
                raise ValueError("Prescribed path returned a nonfinite value")
            u[dof] = prescribed
        last_correction = 0.0
        residual_history = []
        assembly = None
        for iteration in range(options.max_iterations+1):
            try:
                if assembly is None:
                    assembly = self.assemble(u)
                stiffness, force, responses, bar_responses = assembly
            except InvalidDeformationError as exc:
                raise _IncrementFailure(str(exc)) from exc
            residual = load-force
            residual_norm = float(np.linalg.norm(residual[free]))
            force_scale = max(float(np.linalg.norm(load)), float(np.linalg.norm(force[~free])), 1.0)
            force_tolerance = options.absolute_force_tolerance + options.relative_force_tolerance*force_scale
            displacement_tolerance = (options.absolute_displacement_tolerance
                                      + options.relative_displacement_tolerance*max(float(np.linalg.norm(u)), 1e-12))
            residual_history.append(residual_norm)
            if (residual_norm <= force_tolerance and
                    (iteration == 0 or last_correction <= displacement_tolerance)):
                return u, force-load, responses, bar_responses, SnapshotStep({
                    "load_factor": float(target), "iterations": iteration,
                    "path_factor": float(target), "external_loads": DeferredList(load),
                    "residual_norm": residual_norm, "force_tolerance": force_tolerance,
                    "correction_norm": last_correction,
                    "displacement_tolerance": displacement_tolerance,
                    "residual_history": residual_history,
                })
            if iteration == options.max_iterations:
                break
            count('newton_iterations')
            with warnings.catch_warnings():
                warnings.simplefilter("error", MatrixRankWarning)
                try:
                    with measure('factorization'):
                        if getattr(self, 'linear_backend', None) is None:
                            correction = spsolve(self._free_tangent(stiffness, free), residual[free])
                        else:
                            self.linear_backend.numeric_factorization(
                                self._free_tangent(stiffness, free),
                                self._backend_boundary_key(boundary_values, free))
                            correction = self.linear_backend.solve(residual[free])
                except (MatrixRankWarning, RuntimeError, ValueError) as exc:
                    raise _IncrementFailure(f"Singular or invalid tangent: {exc}") from exc
            if not np.all(np.isfinite(correction)):
                raise _IncrementFailure("Nonfinite Newton correction")
            alpha = 1.0
            accepted = False
            for _ in range(options.line_search_steps if options.line_search else 1):
                candidate = u.copy()
                candidate[free] += alpha*correction
                try:
                    candidate_assembly = self.assemble(candidate)
                    candidate_force = candidate_assembly[1]
                except InvalidDeformationError:
                    alpha *= 0.5
                    continue
                candidate_norm = float(np.linalg.norm((load-candidate_force)[free]))
                if np.isfinite(candidate_norm) and (not options.line_search or
                        candidate_norm <= (1-1e-4*alpha)*residual_norm or candidate_norm <= force_tolerance):
                    u = candidate
                    assembly = candidate_assembly
                    last_correction = float(np.linalg.norm(alpha*correction))
                    accepted = True
                    break
                alpha *= 0.5
            if not accepted:
                raise _IncrementFailure("Newton backtracking could not reduce the residual")
        raise _IncrementFailure(f"Newton failed after {options.max_iterations} iterations; "
                                f"residual {residual_history[-1]:.6g}")

    def solve(self, load_vector=None, prescribed_displacements=None, load_factors=None,
              progress_callback=None):
        """Solve a complete path from the virgin state.

        A constant force vector and constant prescribed values are multiplied
        by each factor. Callbacks instead return actual values at the path
        parameter, permitting axial preload, lateral loading and cyclic paths.
        Each invocation starts a new virgin analysis; failed trials never commit.
        Converged cutback substeps are recorded, with target failure explicit.
        """
        source = self.dm.build_load_vector() if load_vector is None else load_vector
        if not callable(source):
            source = np.asarray(source, dtype=float)
        factors = np.asarray(list(load_factors) if load_factors is not None else np.linspace(.1, 1., 10), dtype=float)
        if factors.ndim != 1 or len(factors) == 0 or not np.all(np.isfinite(factors)):
            raise ValueError("Load path must contain finite scalar factors")
        adaptive = self._adaptive_controller(factors)
        target_index = 0

        def notify(message, percent):
            # UI notification must not change constitutive integration or the
            # accepted equilibrium state if a receiver has already closed.
            if progress_callback is not None:
                try:
                    progress_callback(str(message), int(percent))
                except Exception:
                    pass
        boundary_values = self._boundary_values(prescribed_displacements)
        for element in self.elements:
            element.committed_states = [None for _ in element.kinematics.weights]
            element.committed_response = None
        for _, bar in self.bars:
            bar.committed_states = [None for _ in bar.weights]
            bar.committed_response = None
        self.failed_attempts = []
        self.result = None
        signature = self._state_signature()
        u, current, steps = np.zeros(self.total_dofs), 0.0, []
        zero_load = self._load_vector(source, 0.0)
        if np.any(zero_load != 0) or any(callable(v) and v(0.0) != 0 for v in boundary_values.values()):
            raise ValueError("Load and prescribed callbacks must start at the virgin zero state")
        # A zero residual alone cannot establish a well-posed initial model.
        # Check the constrained virgin tangent before accepting an unloaded
        # mechanism/orphan DOF as a converged analysis.
        initial_free = self._free_mask(boundary_values)
        if np.any(initial_free):
            with self._attempt_context(0.,0.):
                initial_stiffness = self._free_tangent(self.assemble(u)[0], initial_free)
            try:
                with measure('factorization'):
                    factorization = splu(initial_stiffness)
            except (RuntimeError, ValueError) as failure:
                raise NonlinearConvergenceError(f'Singular initial solid tangent: {failure}') from failure
            pivots = np.abs(factorization.U.diagonal())
            if not np.all(np.isfinite(pivots)) or np.min(pivots) <= 100*np.finfo(float).eps*np.max(pivots):
                raise NonlinearConvergenceError('Initial solid tangent is numerically rank deficient; check restraints and mesh connectivity')

        def advance(target, depth):
            nonlocal u, current
            observer = self.run_control
            if observer is not None:
                observer.checkpoint()
            attempt_start = time.perf_counter()
            count('attempts')
            try:
                with self._attempt_context(current,target):
                    outcome = self._increment(u, target, source, boundary_values)
            except _IncrementFailure as failure:
                self.failed_attempts.append({"from": current, "target": float(target), "reason": str(failure)})
                adaptive_failure = self._reject_adaptive(adaptive,failure,'Solid load path') if adaptive is not None else None
                if observer is not None:
                    observer.rejected()
                    observer.checkpoint()
                notify(f"Solid Newton: rejected factor {target:.6g}; {failure}",
                       10 + int(target_index / len(factors) * 80))
                if adaptive is not None:
                    if adaptive_failure is not None:
                        raise adaptive_failure
                    return
                if depth >= self.options.max_cutbacks or abs(target-current)/2 < self.options.minimum_step:
                    if self.result is not None:
                        self.result.converged = False
                    raise NonlinearConvergenceError(
                        f"Solid load path failed at {target:.6g}: {failure}", self.result) from failure
                midpoint = (current+target)/2
                advance(midpoint, depth+1)
                advance(target, depth+1)
                return
            displacement, reactions, responses, bar_responses, step = outcome
            if any(getattr(element.material,'damage_viscosity',0.) > 0 for element in self.elements):
                step['pseudo_time_increment'] = abs(float(target)-current)
            for element, response in zip(self.elements, responses):
                element.commit(response)
            for (_, bar), response in zip(self.bars, bar_responses):
                bar.commit(response)
            u, current = displacement, float(target)
            with measure('snapshots'):
                records = element_snapshots(self.elements, self.element_ids)
                bar_records = bar_snapshots(self.bars, self.element_ids)
            if self.options.store_history:
                step.update({"displacements": DeferredList(u), "reactions": DeferredList(reactions),
                             "element_results": independent_records(records),
                             "reinforcement_results": independent_records(bar_records)})
            steps.append(step)
            self.result = NonlinearSolidResult(u.copy(), reactions.copy(), records,
                                              bar_records, list(steps), True, current,
                                              step.array_value('external_loads'), current,
                                              state_signature=signature)
            if adaptive is not None:
                adaptive.accepted(current,step['iterations'],self._maximum_inviscid_damage() if adaptive.onset_limiting else 0.)
                self._record_adaptive(adaptive,step)
            if observer is not None:
                with measure('snapshots'):
                    observer.accepted(self.result, step, time.perf_counter()-attempt_start)
            notify(f"Solid Newton: accepted factor {current:.6g}; iterations {step['iterations']}; "
                   f"residual {step['residual_norm']:.6g} N (tolerance {step['force_tolerance']:.6g} N)",
                   10 + int(target_index / len(factors) * 80))
            if observer is not None:
                observer.checkpoint()
        if adaptive is not None:
            while not adaptive.complete:
                target_index = min(len(factors)-1,int(abs(adaptive.current/adaptive.final)*len(factors)))
                target = adaptive.propose()
                notify(f'Solid adaptive Newton: attempting factor {target:.9g}; increment {abs(target-current):.9g}',
                       10+int(abs(current/adaptive.final)*80))
                advance(float(target),0)
            return self.result
        for target_index, target in enumerate(factors):
            notify(f"Solid Newton: solving path step {target_index+1}/{len(factors)} (factor {target:.6g})",
                   10 + int(target_index / len(factors) * 80))
            advance(float(target), 0)
            notify(f"Solid Newton: completed path step {target_index+1}/{len(factors)}",
                   10 + int((target_index+1) / len(factors) * 80))
        return self.result

    def _maximum_inviscid_damage(self):
        return max((float(state.get('inviscid_tensile_damage',state.get('tensile_damage',0.)))
                    for element in self.elements for state in element.committed_states if state is not None),default=0.)

    def _adaptive_controller(self, factors, initial_result=None, initial_state=None):
        settings = self.run_settings
        self.adaptive_history = None
        if settings is None or settings.stepping_method == 'legacy' or getattr(settings,'control_method','displacement') != 'displacement':
            return None
        increments = np.diff(np.r_[0.,factors])
        if not (np.all(increments > 0) or np.all(increments < 0)):
            raise ValueError('Adaptive stepping requires a strictly monotonic normalized factor path')
        from .adaptive_path import AdaptivePathController
        controller = AdaptivePathController(initial_fraction=settings.initial_fraction,
            maximum_fraction=settings.maximum_fraction,minimum_fraction=self.options.minimum_step,
            target_iterations=settings.target_iterations,growth=settings.step_growth,
            onset_limiting=settings.onset_limiting,onset_fraction=settings.onset_fraction,
            onset_steps=settings.onset_steps,final=float(factors[-1]))
        history = (initial_state.get('adaptive_history') if initial_state is not None else
                   self._result_field(initial_result,'adaptive_history'))
        controller.seed_damage(self._maximum_inviscid_damage() if initial_result is not None or initial_state is not None else 0.,history)
        self.adaptive_history = controller.metadata()
        return controller

    def _record_adaptive(self, controller, step=None):
        self.adaptive_history = controller.metadata()
        if self.result is not None:
            self.result.adaptive_history = deepcopy(self.adaptive_history)
        if step is not None:
            step['accepted_increment'] = controller.accepted_increments[-1]
            step['next_increment'] = controller.increment
            step['damage_onset_detected'] = controller.onset_detected
            step['onset_remaining'] = controller.onset_remaining

    def _reject_adaptive(self, controller, failure, label):
        from .adaptive_path import AdaptiveStepLimit
        try:
            controller.rejected()
        except AdaptiveStepLimit as limit:
            self._record_adaptive(controller)
            if self.result is not None:
                self.result.converged = False
            error = NonlinearConvergenceError(f'{label} reached the minimum adaptive increment: {failure}',self.result)
            error.__cause__ = limit
            return error
        self._record_adaptive(controller)
        return None

    def _attempt_context(self, previous, target):
        if any(getattr(element.material, 'damage_viscosity', 0.) > 0 for element in self.elements):
            from .viscous_concrete import attempt_path_increment
            return attempt_path_increment(abs(float(target)-float(previous)))
        return nullcontext()

    def _state_signature(self):
        """Guard continuation against a different mesh, quadrature or material."""
        def material_signature(material):
            names=('E','nu','fy','H','ft','fc','Gf','Gc','length_scale','residual_stiffness','damage_viscosity')
            return (type(material).__name__, tuple((name,float(getattr(material,name)))
                    for name in names if hasattr(material,name)))
        return {
            'geometric_nonlinearity':self.geometric_nonlinearity,
            'elements': [(eid,type(element).__name__,tuple(dofs),
                          tuple(element.kinematics.coords.ravel()),
                          tuple(element.kinematics.weights),material_signature(element.material))
                         for eid,element,dofs in zip(self.element_ids,self.elements,self.dofs)],
            'bars': [(self.element_ids[index],bar.bar_id,tuple(bar.start),tuple(bar.end),bar.area,
                      material_signature(bar.material)) for index,bar in self.bars],
            'total_dofs':self.total_dofs,
        }

    def capture_state(self):
        """Copy an accepted checkpoint for branching/continuation on this mesh."""
        if self.result is None:
            raise ValueError('No accepted solid state is available to capture')
        checkpoint = {'signature':self._state_signature(),
                'displacements':self.result.displacements.copy(),
                'external_loads':self.result.external_loads.copy(),
                'element_states':[deepcopy(element.committed_states) for element in self.elements],
                'bar_states':[deepcopy(bar.committed_states) for _,bar in self.bars]}
        if getattr(self,'adaptive_history',None) is not None:
            checkpoint['adaptive_history'] = deepcopy(self.adaptive_history)
        return checkpoint

    @staticmethod
    def _result_field(result, name, default=None):
        return result.get(name,default) if isinstance(result,dict) else getattr(result,name,default)

    @staticmethod
    def _signature_equal(first,second):
        def normalized(value):
            if isinstance(value,dict):
                return tuple((key,normalized(item)) for key,item in sorted(value.items()))
            if isinstance(value,(list,tuple,np.ndarray)):
                return tuple(normalized(item) for item in value)
            return value.item() if isinstance(value,np.generic) else value
        return normalized(first)==normalized(second)

    def _restore_continuation(self, initial_result, initial_state):
        """Restore point histories, without integrating an increment or resetting steel."""
        signature=self._state_signature()
        if initial_state is not None:
            if not self._signature_equal(initial_state.get('signature'),signature):
                raise ValueError('Solid continuation checkpoint mesh/material signature differs')
            states=initial_state.get('element_states',[]); bar_states=initial_state.get('bar_states',[])
        else:
            previous_signature=self._result_field(initial_result,'state_signature')
            if previous_signature is not None and not self._signature_equal(previous_signature,signature):
                raise ValueError('Solid continuation result mesh/material signature differs')
            if previous_signature is None:
                raise ValueError('Solid continuation result requires a mesh/material state_signature')
            records=self._result_field(initial_result,'element_results',None)
            if records is None: records=self._result_field(initial_result,'stress_results',[])
            by_id={record['id']:record for record in records}
            if set(by_id) != set(self.element_ids):
                raise ValueError('Solid continuation result has different element IDs')
            states=[[deepcopy(point.get('state')) for point in by_id[eid].get('integration_points',[])]
                    for eid in self.element_ids]
            bars=self._result_field(initial_result,'reinforcement_results',[])
            if len(bars) != len(self.bars):
                raise ValueError('Solid continuation has a different reinforcement segment count')
            bar_states=[]
            for (index,bar),record in zip(self.bars,bars):
                if (record['host_element_id'] != self.element_ids[index] or
                        record['id'] != bar.bar_id or record['area'] != bar.area or
                        not np.array_equal(record['start'],bar.start) or not np.array_equal(record['end'],bar.end)):
                    raise ValueError('Solid continuation reinforcement geometry differs')
                bar_states.append([deepcopy(point.get('state')) for point in record.get('integration_points',[])])
        if len(states) != len(self.elements) or len(bar_states) != len(self.bars):
            raise ValueError('Solid continuation has a different material state count')
        if any(len(saved)!=len(element.committed_states) for saved,element in zip(states,self.elements)):
            raise ValueError('Solid continuation integration-point count differs')
        if any(len(saved)!=len(bar.committed_states) for saved,(_,bar) in zip(bar_states,self.bars)):
            raise ValueError('Solid continuation reinforcement integration-point count differs')
        for element,saved in zip(self.elements,states):
            element.committed_states=deepcopy(saved); element.committed_response=None
        for (_,bar),saved in zip(self.bars,bar_states):
            bar.committed_states=deepcopy(saved); bar.committed_response=None

    @staticmethod
    def _backend_boundary_key(boundary_values, free):
        # Values are included, not only restrained indices: a changed boundary
        # configuration must not retain ordering or symbolic analysis caches.
        values = tuple((dof, ('callback', id(value)) if callable(value) else float(value))
                       for dof, value in sorted(boundary_values.items()))
        return free.tobytes(), values

    def _control_correction(self, stiffness, residual, reference, control, control_residual,
                            linear_backend=None, boundary_key=None):
        """Exact bordered Newton solve; K alone may be singular at a limit point."""
        backend = linear_backend if linear_backend is not None else getattr(self, 'linear_backend', None)
        if np.linalg.norm(reference)==0 or np.linalg.norm(control)==0:
            raise _IncrementFailure('Displacement control requires a free reference load and free control DOF')
        try:
            with measure('factorization'):
                if backend is None:
                    factorization=splu(stiffness.tocsc())
                else:
                    factorization=backend.numeric_factorization(stiffness.tocsc(), boundary_key)
        except (RuntimeError,ValueError):
            factorization=None
        if factorization is not None:
            with measure('back_substitution'):
                solutions=factorization.solve(np.column_stack((residual,reference)))
            a,b=solutions[:,0],solutions[:,1]
            denominator=float(control @ b)
            threshold=100*np.finfo(float).eps*np.linalg.norm(control)*np.linalg.norm(b)
            if not np.all(np.isfinite(solutions)) or abs(denominator)<=threshold:
                raise _IncrementFailure('Singular displacement-control denominator c^T K^-1 P')
            delta_factor=(float(control_residual)-float(control @ a))/denominator
            correction=a+b*delta_factor
        else:
            if backend is not None:
                backend.log('Solid bordered tangent fallback: SciPy pivot-checked augmented solve')
            # Scale both variables and the control equation to avoid comparing
            # force/length tangent pivots with dimensionless constraint pivots.
            diagonal=np.abs(stiffness.diagonal())
            scale=np.sqrt(np.maximum(diagonal,max(float(diagonal.max()),1.)*1e-12))
            inverse=1./scale; D=diags(inverse)
            p=reference*inverse; c=control*inverse
            pn=float(np.linalg.norm(p)); cn=float(np.linalg.norm(c))
            augmented=bmat([[D @ stiffness @ D,csc_matrix((-p/pn)[:,None])],
                            [csc_matrix((c/cn)[None,:]),csc_matrix((1,1))]],format='csc')
            try:
                with measure('factorization'):
                    lu=splu(augmented)
                pivots=np.abs(lu.U.diagonal())
                if not np.all(np.isfinite(pivots)) or pivots.min()<=100*np.finfo(float).eps*pivots.max():
                    raise ValueError('rank deficient augmented tangent')
                with measure('back_substitution'):
                    solution=lu.solve(np.r_[residual*inverse,float(control_residual)/cn])
            except (RuntimeError,ValueError) as exc:
                raise _IncrementFailure(f'Singular augmented displacement-control tangent: {exc}') from exc
            correction=solution[:-1]*inverse; delta_factor=float(solution[-1]/pn)
        if not np.all(np.isfinite(correction)) or not np.isfinite(delta_factor):
            raise _IncrementFailure('Nonfinite displacement-control Newton correction')
        return correction,float(delta_factor)

    @timed('line_search_overhead')
    def _displacement_increment(self, initial, initial_factor, reference, baseline,
                                control, target, boundary_values, control_tolerance):
        if requested_newton_changes(self.options):
            from .solid_opt_in_newton import displacement_increment
            return displacement_increment(self, initial, initial_factor, reference, baseline,
                control, target, boundary_values, control_tolerance)
        options=self.options; u=initial.copy(); factor=float(initial_factor)
        free=self._free_mask(boundary_values)
        for dof,value in boundary_values.items(): u[dof]=value
        last_correction=0.; history=[]; control_history=[]
        control_scale=max(abs(float(target)),abs(float(control @ initial)),1e-12)
        reference_scale=max(float(np.linalg.norm(reference)),float(np.linalg.norm(baseline)),1.)
        assembly=None
        for iteration in range(options.max_iterations+1):
            if assembly is None: assembly=self.assemble(u)
            stiffness,force,responses,bar_responses=assembly
            load=baseline+factor*reference; residual=load-force
            residual_norm=float(np.linalg.norm(residual[free])); error=float(target-control @ u)
            force_scale=max(float(np.linalg.norm(load)),float(np.linalg.norm(force[~free])),1.)
            force_tolerance=options.absolute_force_tolerance+options.relative_force_tolerance*force_scale
            displacement_tolerance=(options.absolute_displacement_tolerance+
                options.relative_displacement_tolerance*max(float(np.linalg.norm(u)),1e-12))
            history.append(residual_norm); control_history.append(abs(error))
            if (residual_norm<=force_tolerance and abs(error)<=control_tolerance and
                    (iteration==0 or last_correction<=displacement_tolerance)):
                return u,factor,force-load,responses,bar_responses,SnapshotStep({
                    'load_factor':factor,'control_displacement':float(control @ u),
                    'target_control_displacement':float(target),'control_residual':error,
                    'control_tolerance':control_tolerance,'iterations':iteration,
                    'residual_norm':residual_norm,'force_tolerance':force_tolerance,
                    'correction_norm':last_correction,'displacement_tolerance':displacement_tolerance,
                    'residual_history':history,'control_residual_history':control_history,
                    'external_loads':DeferredList(load),
                })
            if iteration==options.max_iterations: break
            count('newton_iterations')
            correction,delta_factor=self._control_correction(
                self._free_tangent(stiffness,free),residual[free],reference[free],control[free],error,
                boundary_key=self._backend_boundary_key(boundary_values, free))
            merit=np.hypot(residual_norm/reference_scale,error/control_scale)
            alpha=1.; accepted=False
            for _ in range(options.line_search_steps if options.line_search else 1):
                candidate=u.copy(); candidate[free]+=alpha*correction
                candidate_factor=factor+alpha*delta_factor
                try:
                    candidate_assembly=self.assemble(candidate)
                    candidate_force=candidate_assembly[1]
                except ValueError:
                    alpha*=.5; continue
                candidate_load=baseline+candidate_factor*reference
                candidate_norm=float(np.linalg.norm((candidate_load-candidate_force)[free]))
                candidate_error=float(target-control @ candidate)
                candidate_merit=np.hypot(candidate_norm/reference_scale,candidate_error/control_scale)
                if np.isfinite(candidate_merit) and (not options.line_search or
                        candidate_merit<=(1.-1e-4*alpha)*merit or
                        (candidate_norm<=force_tolerance and abs(candidate_error)<=control_tolerance)):
                    u=candidate; factor=candidate_factor; assembly=candidate_assembly
                    last_correction=float(np.linalg.norm(alpha*correction)); accepted=True; break
                alpha*=.5
            if not accepted:
                raise _IncrementFailure('Newton backtracking could not reduce the force/control residual')
        raise _IncrementFailure(f'Displacement-control Newton failed after {options.max_iterations} iterations; '
                                f'force residual {history[-1]:.6g}; control residual {control_history[-1]:.6g}')

    def solve_displacement_control(self, reference_load, control_vector, target_displacement,
                                   load_factors=None, prescribed_displacements=None,
                                   initial_result=None, initial_state=None, initial_load_vector=None,
                                   control_tolerance=None, progress_callback=None):
        """Follow c.T*u=q while solving the actual load multiplier as an unknown.

        ``target_displacement`` is an absolute work-conjugate displacement.
        Case path factors interpolate from the accepted initial c.T*u to this
        target. Actual external loads are P_initial + lambda*reference_load;
        lambda starts at zero for each continued case. It is independent of
        case path progress and is not required to lie between zero and one.
        Initial point histories can be restored from an accepted result or a
        capture_state checkpoint. No controlled solid DOF is prescribed.
        """
        reference=np.asarray(reference_load,dtype=float).copy()
        control=np.asarray(control_vector,dtype=float).copy()
        for vector,name in ((reference,'Reference load'),(control,'Control vector')):
            if vector.shape!=(self.total_dofs,) or not np.all(np.isfinite(vector)):
                raise ValueError(f'{name} must be a finite global DOF vector')
        target_displacement=float(target_displacement)
        if not np.isfinite(target_displacement): raise ValueError('Control displacement must be finite')
        factors=np.asarray(list(load_factors) if load_factors is not None else np.linspace(.1,1.,10),dtype=float)
        if factors.ndim!=1 or len(factors)==0 or not np.all(np.isfinite(factors)):
            raise ValueError('Displacement-control path requires finite scalar factors')
        boundary_values=self._boundary_values(prescribed_displacements)
        if any(callable(value) for value in boundary_values.values()):
            raise ValueError('Displacement-control support values must be constant absolute displacements')
        free=self._free_mask(boundary_values)
        if np.linalg.norm(control[free])==0 or np.linalg.norm(reference[free])==0:
            raise ValueError('Displacement control requires a free control vector and reference load')
        resumed=initial_result is not None or initial_state is not None
        initial_data=initial_state if initial_state is not None else initial_result
        if resumed:
            initial_u=self._result_field(initial_data,'displacements',None)
            if initial_u is None: initial_u=self._result_field(initial_data,'U_full',None)
            if initial_load_vector is None:
                initial_load_vector=self._result_field(initial_data,'external_loads',None)
            if initial_load_vector is None:
                raise ValueError('Continuation requires the previous actual external load vector')
            u=np.asarray(initial_u,dtype=float).copy()
        else:
            u=np.zeros(self.total_dofs)
            if initial_load_vector is None: initial_load_vector=np.zeros(self.total_dofs)
        baseline=np.asarray(initial_load_vector,dtype=float).copy()
        if u.shape!=(self.total_dofs,) or baseline.shape!=(self.total_dofs,) or not np.all(np.isfinite(u)) or not np.all(np.isfinite(baseline)):
            raise ValueError('Initial displacement and external loads must be finite global vectors')
        if any(not np.isclose(u[dof],value,rtol=0,atol=self.options.absolute_displacement_tolerance)
               for dof,value in boundary_values.items()):
            raise ValueError('Initial solid state does not satisfy the held support displacements')
        q0=float(control @ u)
        if control_tolerance is None:
            control_tolerance=self.options.absolute_displacement_tolerance+self.options.relative_displacement_tolerance*max(
                abs(target_displacement),abs(q0),1e-12)
        if not np.isfinite(control_tolerance) or control_tolerance<=0:
            raise ValueError('Control tolerance must be finite and positive')
        original=[(deepcopy(obj.committed_states),deepcopy(obj.committed_response))
                  for obj in self.elements+[bar for _,bar in self.bars]]
        try:
            if resumed: self._restore_continuation(initial_result,initial_state)
            else:
                for obj in self.elements+[bar for _,bar in self.bars]:
                    obj.committed_states=[None for _ in obj.committed_states]; obj.committed_response=None
            with self._attempt_context(0.,0.):
                stiffness,force,responses,bar_responses=self.assemble(u)
            initial_tolerance=self.options.absolute_force_tolerance+self.options.relative_force_tolerance*max(
                float(np.linalg.norm(baseline)),float(np.linalg.norm(force[~free])),1.)
            if np.linalg.norm((baseline-force)[free])>initial_tolerance:
                raise ValueError('Continuation initial state is not in equilibrium with its actual external loads')
            # An unloaded zero residual cannot hide an orphan/mechanism; test
            # the bordered system, which can remain nonsingular at a limit point.
            self._control_correction(self._free_tangent(stiffness,free),np.zeros(np.count_nonzero(free)),
                                     reference[free],control[free],0.,
                                     boundary_key=self._backend_boundary_key(boundary_values, free))
        except Exception as failure:
            for obj,(states,response) in zip(self.elements+[bar for _,bar in self.bars],original):
                obj.committed_states=states; obj.committed_response=response
            if isinstance(failure,_IncrementFailure):
                raise NonlinearConvergenceError(f'Invalid initial displacement-control tangent: {failure}') from failure
            raise
        for element,response in zip(self.elements,responses): element.commit(response)
        for (_,bar),response in zip(self.bars,bar_responses): bar.commit(response)
        current=0.; factor=0.; steps=[]; self.failed_attempts=[]
        records=element_snapshots(self.elements,self.element_ids)
        bar_records=bar_snapshots(self.bars,self.element_ids)
        signature=self._state_signature()
        self.result=NonlinearSolidResult(u.copy(),force-baseline,records,bar_records,[],True,0.,baseline.copy(),0.,q0,signature)
        adaptive = self._adaptive_controller(factors,initial_result,initial_state)
        target_index=0
        def notify(message):
            if progress_callback is not None:
                try: progress_callback(str(message),10+int(target_index/len(factors)*80))
                except Exception: pass
        def advance(target,depth):
            nonlocal u,current,factor
            observer = self.run_control
            if observer is not None:
                observer.checkpoint()
            attempt_start = time.perf_counter()
            count('attempts')
            qtarget=q0+float(target)*(target_displacement-q0)
            attempt_tolerance=float(control_tolerance)
            terminal_attempt=adaptive is not None and float(target)==adaptive.final
            if terminal_attempt:
                from .solid_terminal_control import terminal_control_tolerance
                attempt_tolerance=terminal_control_tolerance(attempt_tolerance,qtarget,float(control @ u))
            try:
                with self._attempt_context(current,target):
                    outcome=self._displacement_increment(u,factor,reference,baseline,control,qtarget,
                                                          boundary_values,attempt_tolerance)
                if terminal_attempt:
                    outcome[-1]['terminal_control_tolerance']=attempt_tolerance
            except _IncrementFailure as failure:
                self.failed_attempts.append({'from':current,'target':float(target),
                                             'target_control_displacement':qtarget,'reason':str(failure)})
                adaptive_failure = self._reject_adaptive(adaptive,failure,'Solid displacement path') if adaptive is not None else None
                if observer is not None:
                    observer.rejected()
                    observer.checkpoint()
                notify(f'Solid displacement control: rejected path {target:.6g}; {failure}')
                if adaptive is not None:
                    if adaptive_failure is not None:
                        raise adaptive_failure
                    return
                if depth>=self.options.max_cutbacks or abs(target-current)/2<self.options.minimum_step:
                    self.result.converged=False
                    raise NonlinearConvergenceError(f'Solid displacement path failed at {qtarget:.6g}: {failure}',self.result) from failure
                midpoint=(current+target)/2; advance(midpoint,depth+1); advance(target,depth+1); return
            displacement,new_factor,reactions,responses,bar_responses,step=outcome
            if any(getattr(element.material,'damage_viscosity',0.) > 0 for element in self.elements):
                step['pseudo_time_increment'] = abs(float(target)-current)
            for element,response in zip(self.elements,responses): element.commit(response)
            for (_,bar),response in zip(self.bars,bar_responses): bar.commit(response)
            u=displacement; current=float(target); factor=float(new_factor)
            with measure('snapshots'):
                records=element_snapshots(self.elements,self.element_ids)
                bar_records=bar_snapshots(self.bars,self.element_ids)
            step['path_factor']=current
            if self.options.store_history:
                step.update({'displacements':DeferredList(u),'reactions':DeferredList(reactions),
                             'element_results':independent_records(records),
                             'reinforcement_results':independent_records(bar_records)})
            steps.append(step)
            self.result=NonlinearSolidResult(u.copy(),reactions.copy(),records,bar_records,list(steps),
                True,factor,baseline+factor*reference,current,float(control @ u),signature)
            if adaptive is not None:
                adaptive.accepted(current,step['iterations'],self._maximum_inviscid_damage() if adaptive.onset_limiting else 0.)
                self._record_adaptive(adaptive,step)
            if observer is not None:
                with measure('snapshots'):
                    observer.accepted(self.result, step, time.perf_counter()-attempt_start)
            notify(f'Solid displacement control: accepted path {current:.6g}; lambda {factor:.6g}; '
                   f'q {self.result.control_displacement:.6g}; residual {step["residual_norm"]:.6g} N')
            if observer is not None:
                observer.checkpoint()
        if adaptive is not None:
            while not adaptive.complete:
                target_index = min(len(factors)-1,int(abs(adaptive.current/adaptive.final)*len(factors)))
                advance(float(adaptive.propose()),0)
        else:
            for target_index,target in enumerate(factors): advance(float(target),0)
        return self.result
