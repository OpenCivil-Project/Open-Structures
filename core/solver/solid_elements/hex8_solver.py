from core.solver.solid_elements.nonlinear_solver import *
from .hex8 import NonlinearHex8Bbar, build_embedded_hex_bars
from .hex8_batch import BatchedHex8Evaluator

class NonlinearHex8Solver(NonlinearSolidSolver):
    def __init__(self, dm, quadrature="eight", options=None, reinforcement=None,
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
        if self.geometric_nonlinearity:
            raise ValueError('Hex8 B-bar supports small strain only')
        element_type=NonlinearHex8Bbar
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
            raise ValueError("Nonlinear solid analysis requires a nonempty Hex8 B-bar mesh")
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
                raise ValueError('Hex8 B-bar node_indices must be integers')
            indices = indices.astype(np.int64)
            if indices.shape != (8,) or len(set(indices)) != 8 or np.min(indices) < 0 or np.max(indices) >= len(dm.nodes):
                raise ValueError("Nonlinear solids require eight distinct, valid node indices")
            coordinates = np.asarray(data['coords'], dtype=float)
            expected_coordinates = node_coordinates[indices]
            scale = float(np.linalg.norm(np.ptp(expected_coordinates, axis=0)))
            tolerance = max(scale*1e-12, np.finfo(float).eps*np.max(np.abs(expected_coordinates))*8)
            if coordinates.shape != (8, 3) or not np.allclose(coordinates, expected_coordinates, rtol=0, atol=tolerance):
                raise ValueError('Hex8 B-bar coordinates disagree with connected solid nodes')
            if data.get('element_type') != 'Hex8 B-bar':
                raise ValueError('Hex8 B-bar rejects mixed element meshes')
            material_data = data["material"]
            material = material_data if hasattr(material_data, "integrate") else material_from_dict(material_data)
            if run_settings is not None:
                from core.solver.solid_elements.viscous_concrete import material_with_viscosity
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
        self.rows = np.repeat(self.dofs, 24, axis=1).ravel()
        self.cols = np.tile(self.dofs, (1, 24)).ravel()
        self._cache_assembly_pattern()
        self._free_masks = {}
        self._free_patterns = {}
        if reinforcement is None:
            reinforcement = getattr(dm, "reinforcement", None)
            if reinforcement is None:
                reinforcement = getattr(dm, "raw", {}).get("solid_reinforcement", [])
        self.bars = build_embedded_hex_bars(reinforcement, self.elements, self.element_ids)
        self.penalty = self._rigid_link_stiffness()
        self.result = None
        self.failed_attempts = []
        self._batch_evaluator = None
        self._bar_scatter = None

        self._batch_evaluator = BatchedHex8Evaluator(self)

