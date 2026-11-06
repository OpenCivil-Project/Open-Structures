"""Independent quasi-static Newton solver for nonlinear 3D Tet10 solids.

Uses total small strain, consistent material tangents, elimination of
prescribed DOFs, backtracking and automatic path cutbacks. No frame, shell,
modal or time-history solver is called or modified. Legacy solid rigid-link
penalties may be included for compatibility with the existing solid mesher.
"""

from copy import deepcopy
from dataclasses import dataclass, field
import warnings
import operator

import numpy as np
from scipy.sparse import coo_matrix, csc_matrix
from scipy.sparse.linalg import MatrixRankWarning, spsolve, splu

from .embedded_reinforcement import build_embedded_bars
from .materials import material_from_dict
from .nonlinear_element import NonlinearTet10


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

    def __post_init__(self):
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


class NonlinearConvergenceError(RuntimeError):
    """Failed target, with the last converged state available as partial_result."""
    def __init__(self, message, partial_result=None):
        super().__init__(message)
        self.partial_result = partial_result


class _IncrementFailure(RuntimeError):
    pass


class NonlinearSolidSolver:
    def __init__(self, dm, quadrature="four", options=None, reinforcement=None):
        self.dm = dm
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
            self.elements.append(NonlinearTet10(data["coords"], material, quadrature))
            self.dofs.append((indices[:, None]*3+np.arange(3)).ravel())
            self.element_ids.append(data["id"])
        if len(set(self.element_ids)) != len(self.element_ids):
            raise ValueError("Solid element IDs must be unique")
        self.dofs = np.asarray(self.dofs)
        self.rows = np.repeat(self.dofs, 30, axis=1).ravel()
        self.cols = np.tile(self.dofs, (1, 30)).ravel()
        if reinforcement is None:
            reinforcement = getattr(dm, "reinforcement", None)
            if reinforcement is None:
                reinforcement = getattr(dm, "raw", {}).get("solid_reinforcement", [])
        self.bars = build_embedded_bars(reinforcement, self.elements, self.element_ids)
        self.penalty = self._rigid_link_stiffness()
        self.result = None
        self.failed_attempts = []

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

    def assemble(self, displacement):
        u = np.asarray(displacement, dtype=float)
        if u.shape != (self.total_dofs,) or not np.all(np.isfinite(u)):
            raise ValueError("Solid displacement must be a finite global DOF vector")
        responses = [el.evaluate(u[dof]) for el, dof in zip(self.elements, self.dofs)]
        local_stiffness = np.stack([r.stiffness for r in responses])
        force = np.zeros(self.total_dofs)
        for dofs, response in zip(self.dofs, responses):
            np.add.at(force, dofs, response.internal_force)
        bar_responses = []
        for index, bar in self.bars:
            response = bar.evaluate(u[self.dofs[index]])
            local_stiffness[index] += response.stiffness
            np.add.at(force, self.dofs[index], response.internal_force)
            bar_responses.append(response)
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

    def _increment(self, initial, target, source, boundary_values):
        options = self.options
        load = self._load_vector(source, target)
        u = initial.copy()
        fixed = np.array(sorted(boundary_values), dtype=int)
        free = np.ones(self.total_dofs, dtype=bool)
        free[fixed] = False
        for dof, value in boundary_values.items():
            prescribed = value(target) if callable(value) else target*value
            if not np.isfinite(prescribed):
                raise ValueError("Prescribed path returned a nonfinite value")
            u[dof] = prescribed
        last_correction = 0.0
        residual_history = []
        for iteration in range(options.max_iterations+1):
            stiffness, force, responses, bar_responses = self.assemble(u)
            residual = load-force
            residual_norm = float(np.linalg.norm(residual[free]))
            force_scale = max(float(np.linalg.norm(load)), float(np.linalg.norm(force[~free])), 1.0)
            force_tolerance = options.absolute_force_tolerance + options.relative_force_tolerance*force_scale
            displacement_tolerance = (options.absolute_displacement_tolerance
                                      + options.relative_displacement_tolerance*max(float(np.linalg.norm(u)), 1e-12))
            residual_history.append(residual_norm)
            if (residual_norm <= force_tolerance and
                    (iteration == 0 or last_correction <= displacement_tolerance)):
                return u, force-load, responses, bar_responses, {
                    "load_factor": float(target), "iterations": iteration,
                    "residual_norm": residual_norm, "force_tolerance": force_tolerance,
                    "correction_norm": last_correction,
                    "displacement_tolerance": displacement_tolerance,
                    "residual_history": residual_history,
                }
            if iteration == options.max_iterations:
                break
            with warnings.catch_warnings():
                warnings.simplefilter("error", MatrixRankWarning)
                try:
                    correction = spsolve(stiffness[free, :][:, free], residual[free])
                except (MatrixRankWarning, RuntimeError, ValueError) as exc:
                    raise _IncrementFailure(f"Singular or invalid tangent: {exc}") from exc
            if not np.all(np.isfinite(correction)):
                raise _IncrementFailure("Nonfinite Newton correction")
            alpha = 1.0
            accepted = False
            for _ in range(options.line_search_steps):
                candidate = u.copy()
                candidate[free] += alpha*correction
                _, candidate_force, _, _ = self.assemble(candidate)
                candidate_norm = float(np.linalg.norm((load-candidate_force)[free]))
                if candidate_norm <= (1-1e-4*alpha)*residual_norm or candidate_norm <= force_tolerance:
                    u = candidate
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
        u, current, steps = np.zeros(self.total_dofs), 0.0, []
        zero_load = self._load_vector(source, 0.0)
        if np.any(zero_load != 0) or any(callable(v) and v(0.0) != 0 for v in boundary_values.values()):
            raise ValueError("Load and prescribed callbacks must start at the virgin zero state")
        # A zero residual alone cannot establish a well-posed initial model.
        # Check the constrained virgin tangent before accepting an unloaded
        # mechanism/orphan DOF as a converged analysis.
        initial_free = np.ones(self.total_dofs, dtype=bool)
        initial_free[list(boundary_values)] = False
        if np.any(initial_free):
            initial_stiffness = self.assemble(u)[0][initial_free, :][:, initial_free]
            try:
                factorization = splu(initial_stiffness)
            except (RuntimeError, ValueError) as failure:
                raise NonlinearConvergenceError(f'Singular initial solid tangent: {failure}') from failure
            pivots = np.abs(factorization.U.diagonal())
            if not np.all(np.isfinite(pivots)) or np.min(pivots) <= 100*np.finfo(float).eps*np.max(pivots):
                raise NonlinearConvergenceError('Initial solid tangent is numerically rank deficient; check restraints and mesh connectivity')

        def advance(target, depth):
            nonlocal u, current
            try:
                outcome = self._increment(u, target, source, boundary_values)
            except _IncrementFailure as failure:
                self.failed_attempts.append({"from": current, "target": float(target), "reason": str(failure)})
                notify(f"Solid Newton: rejected factor {target:.6g}; {failure}",
                       10 + int(target_index / len(factors) * 80))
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
            for element, response in zip(self.elements, responses):
                element.commit(response)
            for (_, bar), response in zip(self.bars, bar_responses):
                bar.commit(response)
            u, current = displacement, float(target)
            records = [element.result_record(eid) for element, eid in zip(self.elements, self.element_ids)]
            bar_records = [bar.result_record(self.element_ids[index]) for index, bar in self.bars]
            if self.options.store_history:
                step.update({"displacements": u.tolist(), "reactions": reactions.tolist(),
                             "element_results": deepcopy(records),
                             "reinforcement_results": deepcopy(bar_records)})
            steps.append(step)
            self.result = NonlinearSolidResult(u.copy(), reactions.copy(), records,
                                              bar_records, deepcopy(steps), True, current)
            notify(f"Solid Newton: accepted factor {current:.6g}; iterations {step['iterations']}; "
                   f"residual {step['residual_norm']:.6g} N (tolerance {step['force_tolerance']:.6g} N)",
                   10 + int(target_index / len(factors) * 80))
        for target_index, target in enumerate(factors):
            notify(f"Solid Newton: solving path step {target_index+1}/{len(factors)} (factor {target:.6g})",
                   10 + int(target_index / len(factors) * 80))
            advance(float(target), 0)
            notify(f"Solid Newton: completed path step {target_index+1}/{len(factors)}",
                   10 + int((target_index+1) / len(factors) * 80))
        return self.result
