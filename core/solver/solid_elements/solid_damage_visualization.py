"""Derived concrete displays, kept separate from authoritative spatial AT1.

Recovered damage surfaces are smeared damage, not a crack face. Width is the
estimate d_t*kappa_t*h, rather than a measured opening or a displacement jump.
"""

from collections import Counter, OrderedDict
import numpy as np

try:
    from .phase_field_visualization import phase_isosurface
    from .solid_color_mapper import tetrahedron_surface_triangles
    from .tet10 import shape_functions
except ImportError:
    from phase_field_visualization import phase_isosurface
    from solid_color_mapper import tetrahedron_surface_triangles
    from tet10 import shape_functions


_CORNER_FACES = ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3))
WIDTH_COMPONENT = 'estimated_equivalent_crack_width'
DAMAGE_SURFACE_LABEL = 'Smeared damage, not a crack face'


def _matched(elements, records):
    if len(elements) != len(records) or any(element['id'] != record['id'] for element, record in zip(elements, records)):
        raise ValueError('Derived solid displays require matching element IDs and order')
    return zip(elements, records)


def _weights(record, points):
    weights = np.asarray(record.get('integration_weights', [point.get('weight', 1.) for point in points]), dtype=float)
    if weights.shape != (len(points),) or not np.all(np.isfinite(weights)) or np.any(weights <= 0):
        raise ValueError('Damage recovery requires finite positive integration weights')
    return weights


def _tet_corner_damage(elements, records):
    """Bounded weighted IP-to-corner fit, volume averaged at shared corners."""
    totals, weights_at_nodes = {}, {}
    for element, record in _matched(elements, records):
        if len(element['node_indices']) != 10:
            raise ValueError('Smeared damage surfaces currently require a Tet10 mesh')
        points = record.get('integration_points', [])
        if not points or any('tensile_damage' not in point for point in points):
            return {}
        damage = np.asarray([point['tensile_damage'] for point in points], dtype=float)
        if not np.all(np.isfinite(damage)) or np.any((damage < 0) | (damage > 1)):
            raise ValueError('Stored tensile damage must lie in [0, 1]')
        weight = _weights(record, points)
        natural = np.asarray([point.get('natural_coordinates', [np.nan]*3) for point in points], dtype=float)
        design = np.column_stack((np.ones(len(points)), natural))
        if natural.shape == (len(points), 3) and np.all(np.isfinite(natural)) and np.linalg.matrix_rank(design) == 4:
            coefficients = np.linalg.lstsq(design*np.sqrt(weight)[:, None], damage*np.sqrt(weight), rcond=None)[0]
            corners = np.column_stack((np.ones(4), np.vstack((np.eye(3), np.zeros(3))))) @ coefficients
            corners = np.clip(corners, 0., 1.)
        else:
            corners = np.full(4, np.average(damage, weights=weight))
        volume = float(record.get('volume', np.sum(weight)))
        if not np.isfinite(volume) or volume <= 0:
            raise ValueError('Damage recovery requires positive element volumes')
        for node, value in zip(element['node_indices'][:4], corners):
            totals[node] = totals.get(node, 0.)+volume*float(value)
            weights_at_nodes[node] = weights_at_nodes.get(node, 0.)+volume
    return {node: totals[node]/weights_at_nodes[node] for node in totals}



def recover_corner_damage(elements, records):
    """Bounded weighted linear IP fit, volume averaged over all Hex8 corners."""
    if not elements or not any(element.get('element_type') == 'Hex8 B-bar' for element in elements):
        return _tet_corner_damage(elements, records)
    try:
        from .hex8_kinematics import NATURAL_CORNERS
        from .hex8_visualization import _hex_indices
    except ImportError:
        from hex8_kinematics import NATURAL_CORNERS
        from hex8_visualization import _hex_indices
    totals, weights_at_nodes = {}, {}
    for element, record in _matched(elements, records):
        indices = _hex_indices(element)
        points = record.get('integration_points', [])
        if not points or any('tensile_damage' not in point for point in points):
            return {}
        damage = np.asarray([point['tensile_damage'] for point in points], dtype=float)
        if not np.all(np.isfinite(damage)) or np.any((damage < 0) | (damage > 1)):
            raise ValueError('Stored tensile damage must lie in [0, 1]')
        weight = _weights(record, points)
        natural = np.asarray([point.get('natural_coordinates', [np.nan]*3) for point in points], dtype=float)
        design = np.column_stack((np.ones(len(points)), natural))
        if natural.shape == (len(points), 3) and np.all(np.isfinite(natural)) and np.linalg.matrix_rank(design) == 4:
            coefficients = np.linalg.lstsq(design*np.sqrt(weight)[:, None], damage*np.sqrt(weight), rcond=None)[0]
            corners = np.clip(np.column_stack((np.ones(8), NATURAL_CORNERS)) @ coefficients, 0., 1.)
        else:
            corners = np.full(8, np.average(damage, weights=weight))
        volume = float(record.get('volume', np.sum(weight)))
        if not np.isfinite(volume) or volume <= 0:
            raise ValueError('Damage recovery requires positive element volumes')
        for node, value in zip(indices, corners):
            totals[node] = totals.get(node, 0.)+volume*float(value)
            weights_at_nodes[node] = weights_at_nodes.get(node, 0.)+volume
    return {node: totals[node]/weights_at_nodes[node] for node in totals}

def damage_isosurface(elements, records, U_full=None, level=.5):
    damage = recover_corner_damage(elements, records)
    if not damage:
        return np.empty((0, 3)), np.empty((0, 3)), np.empty(0, dtype=int), np.empty(0)
    if elements and elements[0].get('element_type') == 'Hex8 B-bar':
        try:
            from .hex8_visualization import damage_isosurface as hex8_isosurface
        except ImportError:
            from hex8_visualization import damage_isosurface as hex8_isosurface
        count = max(damage)+1
        coordinates, values = np.zeros((count, 3)), np.zeros(count)
        for element in elements:
            coordinates[np.asarray(element['node_indices'])] = element['coords']
        for node, value in damage.items():
            values[node] = value
        return hex8_isosurface(elements, coordinates, values, displacement=U_full, level=level)
    return phase_isosurface(elements, damage, U_full=U_full, level=level)


def equivalent_crack_width(records):
    """Return IP arrays of estimated d_t*kappa_t*h; absent data remains absent."""
    result = []
    for record in records:
        values = []
        for point in record.get('integration_points', []):
            state = point.get('state', {})
            damage = point.get('tensile_damage')
            kappa = state.get('kappa_t')
            length = state.get('characteristic_length', record.get('characteristic_length'))
            if damage is None or kappa is None or length is None:
                raise KeyError('Estimated crack width requires tensile_damage, kappa_t and characteristic_length')
            if not all(np.isfinite(value) for value in (damage, kappa, length)) or not 0 <= damage <= 1 or kappa < 0 or length <= 0:
                raise ValueError('Invalid estimated crack-width inputs')
            values.append(float(damage*kappa*length))
        if not values:
            raise KeyError('Estimated crack width requires stored integration points')
        result.append(np.asarray(values, dtype=float))
    return result


def native_equivalent_crack_width(step):
    """Read native numeric state/output arrays without formatting IP histories."""
    try:
        from .solid_viewer_history import unresolved_record_ids
    except ImportError:
        from solid_viewer_history import unresolved_record_ids
    if unresolved_record_ids(step) is None:
        return None
    records = dict.__getitem__(step, 'element_results')
    values = []
    for _, _, _, response in records.entries:
        if response._integration_points is not None:
            values.extend(equivalent_crack_width([{'integration_points': response._integration_points}]))
            continue
        data = response._record_data
        states, outputs = data['record_states'], data['outputs']
        if isinstance(getattr(states, 'state', None), dict) and isinstance(getattr(outputs, 'outputs', None), dict):
            values.append(np.asarray(outputs.outputs['tensile_damage'])*np.asarray(states.state['kappa_t'])
                          *np.asarray(states.state['characteristic_length']))
        elif isinstance(states, list) and isinstance(outputs, list):
            values.append(np.asarray([output['tensile_damage']*state['kappa_t']*state['characteristic_length']
                                      for state, output in zip(states, outputs)]))
        else:
            return None
    return values


def retained_damage_elements(records, threshold=.5):
    if not np.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError('Damage filter threshold must lie in [0, 1]')
    maxima = []
    for record in records:
        points = record.get('integration_points', [])
        if not points or any('tensile_damage' not in point for point in points):
            raise KeyError('Damage filtering requires maximum integration-point tensile damage')
        values = np.asarray([point['tensile_damage'] for point in points], dtype=float)
        if not np.all(np.isfinite(values)) or np.any((values < 0) | (values > 1)):
            raise ValueError('Stored tensile damage must lie in [0, 1]')
        maxima.append(float(np.max(values)))
    return np.asarray(maxima) >= threshold


def retained_surface_triangles(elements, retained):
    """Boundary of the retained domain, exposing faces against removed elements.

    Owners are indices in the original mesh, so picking never renumbers elements.
    """
    retained = np.asarray(retained, dtype=bool)
    if retained.shape != (len(elements),):
        raise ValueError('Damage filter mask must match the original element mesh')
    if elements and any(element.get('element_type') == 'Hex8 B-bar' for element in elements):
        try:
            from .hex8_visualization import surface_faces
        except ImportError:
            from hex8_visualization import surface_faces
        return surface_faces(elements, set(np.flatnonzero(retained)))
    counts = Counter(tuple(sorted(element['node_indices'][i] for i in face))
        for index, element in enumerate(elements) if retained[index] for face in _CORNER_FACES)
    triangles, owners = [], []
    for owner, element in enumerate(elements):
        if not retained[owner]:
            continue
        indices = element['node_indices']
        if len(indices) not in (4, 10):
            raise ValueError('Damage filtering currently supports tetrahedral meshes')
        for number, face in enumerate(tetrahedron_surface_triangles(len(indices))):
            corners = _CORNER_FACES[number//4 if len(indices) == 10 else number]
            if counts[tuple(sorted(indices[i] for i in corners))] == 1:
                triangles.append([indices[i] for i in face])
                owners.append(owner)
    return np.asarray(triangles, dtype=int).reshape(-1, 3), np.asarray(owners, dtype=int)


def principal_tensile_glyphs(elements, records, U_full=None, maximum=128):
    """Sample reference-basis strain axes; translate centers without rotating axes.

    Green-Lagrange strains are stored in the material/reference basis. These
    glyphs intentionally retain that basis rather than claiming spatial axes.
    Small-strain records use the original global coordinate basis.
    """
    if isinstance(maximum, bool) or int(maximum) != maximum or maximum < 1:
        raise ValueError('Maximum glyph count must be a positive integer')
    candidates = []
    for owner, (element, record) in enumerate(_matched(elements, records)):
        points = record.get('integration_points', [])
        if not points or any('strain' not in point for point in points):
            continue
        strain = np.asarray([point['strain'] for point in points], dtype=float)
        if strain.shape != (len(points), 6) or not np.all(np.isfinite(strain)):
            raise ValueError('Direction glyphs require finite engineering strain')
        e = np.average(strain, axis=0, weights=_weights(record, points))
        tensor = np.array([[e[0], e[3]/2, e[5]/2], [e[3]/2, e[1], e[4]/2], [e[5]/2, e[4]/2, e[2]]])
        values, vectors = np.linalg.eigh(tensor)
        if values[-1] <= 0:
            continue
        repeated = np.abs(values-values[-1]) <= max(abs(values[-1])*1e-10, 1e-15)
        if np.count_nonzero(repeated) > 1:
            projector = vectors[:, repeated] @ vectors[:, repeated].T
            norms = np.linalg.norm(projector, axis=0)
            direction = projector[:, int(np.argmax(norms))]
            direction /= np.linalg.norm(direction)
        else:
            direction = vectors[:, -1]
        if direction[int(np.argmax(np.abs(direction)))] < 0:
            direction = -direction
        indices = np.asarray(element['node_indices'], dtype=int)
        interpolation = shape_functions([.25, .25, .25]) if len(indices) == 10 else np.full(len(indices), 1/len(indices))
        center = interpolation @ np.asarray(element['coords'], dtype=float)
        delta = np.zeros(3) if U_full is None else interpolation @ np.asarray(U_full)[
            (indices[:, None]*3+np.arange(3)).ravel()].reshape(-1, 3)
        candidates.append((str(element['id']), owner, center, delta, direction, float(values[-1])))
    candidates.sort(key=lambda row: (row[0], row[1]))
    selected = np.linspace(0, len(candidates)-1, min(int(maximum), len(candidates)), dtype=int) if candidates else []
    rows = [candidates[index] for index in selected]
    return (np.asarray([row[2] for row in rows], dtype=float).reshape(-1, 3),
            np.asarray([row[3] for row in rows], dtype=float).reshape(-1, 3),
            np.asarray([row[4] for row in rows], dtype=float).reshape(-1, 3),
            np.asarray([row[1] for row in rows], dtype=int), np.asarray([row[5] for row in rows], dtype=float))


class DerivedGeometryCache:
    def __init__(self, maximum_entries=6, maximum_bytes=32*1024*1024):
        self.maximum_entries, self.maximum_bytes = int(maximum_entries), int(maximum_bytes)
        if self.maximum_entries < 1 or self.maximum_bytes < 1:
            raise ValueError('Derived cache bounds must be positive')
        self._entries = OrderedDict()
        self.byte_count = 0

    @staticmethod
    def _bytes(value):
        if isinstance(value, np.ndarray):
            return value.nbytes
        if isinstance(value, dict):
            return sum(DerivedGeometryCache._bytes(item) for item in value.values())
        if isinstance(value, (list, tuple)):
            return sum(DerivedGeometryCache._bytes(item) for item in value)
        return 0

    def get(self, key, factory):
        if key in self._entries:
            value, size = self._entries.pop(key)
            self._entries[key] = value, size
            return value
        value = factory()
        size = self._bytes(value)
        if size > self.maximum_bytes:
            return value
        while self._entries and (len(self._entries) >= self.maximum_entries or self.byte_count+size > self.maximum_bytes):
            _, (_, removed) = self._entries.popitem(last=False)
            self.byte_count -= removed
        self._entries[key] = value, size
        self.byte_count += size
        return value
