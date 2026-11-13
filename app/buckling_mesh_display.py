"""Draw internal buckling modes through the original editable frame members."""
import numpy as np
from types import SimpleNamespace

from post.deflection import get_deflected_points_batch


class BucklingCurve:
    """Existing curve sequence backed by packed arrays, without per-point storage."""
    def __init__(self, positions, tangents, twists, rest_positions):
        self.positions = positions
        self.tangents = tangents
        self.twists = twists
        self.rest_positions = rest_positions

    def __len__(self):
        return len(self.positions)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        return self.positions[index], self.tangents[index], float(self.twists[index])

    def __iter__(self):
        return ((position, tangent, float(twist))
                for position, tangent, twist in zip(self.positions, self.tangents, self.twists))


class BucklingDisplaySegment:
    """Render-only segment with the editable parent's current section properties."""
    __slots__ = ("parent", "id", "node_i", "node_j")
    # The physical mesh already contains joint offsets and rigid end zones.
    joint_offset_i = joint_offset_j = np.zeros(3)

    def __init__(self, parent, index, node_i, node_j):
        self.parent = parent
        self.id = f"buckling:{parent.id}:{index}"
        self.node_i, self.node_j = node_i, node_j

    @property
    def section(self):
        return self.parent.section

    def get_cardinal_offsets(self):
        return self.parent.get_cardinal_offsets()


class BucklingDisplayCache:
    """Canvas-owned mesh geometry; never included in a result or saved model."""
    def __init__(self):
        self.clear()

    def clear(self):
        self.results = None
        self._sources = None
        self._edges = {}
        self._paths = {}
        self._display_model = None
        self._display_segments = None
        self._mode_keys = {}
        self.invalidate_mode()

    def invalidate_mode(self):
        self._active = None
        self._selected = None

    def prepare(self, results):
        if not isinstance(results, dict):
            self.clear()
            return False
        info = results.get("info", {})
        if info.get("type") != "Buckling Analysis" or info.get("engine") != "opensees":
            self.clear()
            return False
        mesh = results.get("buckling_mesh") or {}
        sources = (results, mesh, mesh.get("nodes"), mesh.get("elements"),
                   results.get("mode_shapes"), mesh.get("mode_shapes"))
        if self._sources is not None and all(a is b for a, b in zip(sources, self._sources)):
            return True
        self.clear()
        self.results = results
        self._sources = sources
        self._mode_keys = {id(vectors): key for key, vectors in (sources[4] or {}).items()}
        # Index the entire mesh once; individual members only inspect their own edges.
        for item in sources[3] or ():
            self._edges.setdefault(str(item.get("parent_id")), []).append(item)
        return True

    def selected_mode(self, results):
        if not self.prepare(results):
            return None
        active = results.get("displacements")
        if active is self._active and self._selected is not None:
            return self._selected
        self._active = active
        mesh_shapes = self._sources[5] or {}
        key = self._mode_keys.get(id(active))
        if key is None:
            # Compatibility with separately decoded displacement maps. Normal mode
            # switching assigns the original map directly, preserving identity even
            # when all original endpoints are fixed and every mode has zero vectors.
            key = next((key for key, vectors in (self._sources[4] or {}).items()
                        if active == vectors), None)
        self._selected = mesh_shapes.get(key)
        return self._selected

    def member_geometry(self, element, v2, v3, num_points):
        key = (str(element.id), str(element.node_i.id), str(element.node_j.id),
               tuple(v2), tuple(v3), int(num_points))
        if key not in self._paths:
            self._paths[key] = self._build_geometry(element, v2, v3, num_points)
        return self._paths[key]

    def display_segments(self, model, get_axes):
        """Reuse actual mesh edges for solid GPU rendering, without editing model."""
        if self._display_model is model and self._display_segments is not None:
            return self._display_segments
        segments, axes, nodes = [], [], {}
        for element in model.elements.values():
            _, v2, v3 = get_axes(element)
            geometry = self.member_geometry(element, v2, v3, 0)
            if geometry is None:
                return None
            for index, (a, b, p1, p2, frame) in enumerate(zip(
                    geometry["starts"], geometry["ends"], geometry["p1"],
                    geometry["p2"], geometry["axes"])):
                for tag, point in ((a, p1), (b, p2)):
                    if tag not in nodes:
                        nodes[tag] = SimpleNamespace(id=tag, x=point[0], y=point[1], z=point[2])
                segments.append(BucklingDisplaySegment(element, index, nodes[a], nodes[b]))
                axes.append(frame)
        self._display_model = model
        self._display_segments = (segments, np.asarray(axes)) if segments else None
        return self._display_segments

    def _build_geometry(self, element, v2, v3, num_points):
        edges = self._edges.get(str(element.id), ())
        nodes = self._sources[2] or {}
        if not edges:
            return None
        adjacency = {}
        for index, item in enumerate(edges):
            a, b = str(item["n1_id"]), str(item["n2_id"])
            adjacency.setdefault(a, []).append((index, b))
            adjacency.setdefault(b, []).append((index, a))
        current, end = str(element.node_i.id), str(element.node_j.id)
        used, path = set(), []
        while current != end or not path:
            available = [(index, other) for index, other in adjacency.get(current, []) if index not in used]
            if len(available) != 1:
                return None
            index, other = available[0]
            used.add(index)
            if current not in nodes or other not in nodes:
                return None
            p1, p2 = np.asarray(nodes[current], dtype=float), np.asarray(nodes[other], dtype=float)
            length = float(np.linalg.norm(p2 - p1))
            if length > 1e-10:
                path.append((current, other, p1, p2, length))
            current = other
        if len(used) != len(edges) or not path:
            return None
        p1 = np.asarray([item[2] for item in path])
        p2 = np.asarray([item[3] for item in path])
        lengths = np.asarray([item[4] for item in path])
        axis1 = (p2 - p1) / lengths[:, None]
        axis2 = np.asarray(v2) - np.einsum("i,ni->n", v2, axis1)[:, None] * axis1
        fallback = np.linalg.norm(axis2, axis=1) < 1e-8
        axis2[fallback] = np.asarray(v3) - np.einsum("i,ni->n", v3, axis1[fallback])[:, None] * axis1[fallback]
        axis2 /= np.linalg.norm(axis2, axis=1)[:, None]
        axes = np.stack((axis1, axis2, np.cross(axis1, axis2)), axis=1)
        geometry = {"starts": [item[0] for item in path], "ends": [item[1] for item in path],
                    "p1": p1, "p2": p2, "axes": axes}
        if num_points <= 0:
            return geometry  # GPU topology needs edges; sample only selected curves.
        cumulative = np.concatenate(([0.], np.cumsum(lengths)))
        samples = np.linspace(0., cumulative[-1], max(int(num_points), 10 * len(path) + 1))
        # Shared positions use the outgoing segment, including its released rotation.
        indices = np.minimum(np.searchsorted(cumulative, samples, side="right") - 1, len(path) - 1)
        relative = (samples - cumulative[indices]) / lengths[indices]
        relative = np.clip(relative, 0., 1.)
        relative[0], relative[-1] = 0., 1.
        rest = p1[indices] + relative[:, None] * (p2[indices] - p1[indices])
        rest[0], rest[-1] = p1[0], p2[-1]
        geometry.update(indices=indices, relative=relative, rest=rest)
        return geometry


def selected_buckling_mode(results, cache=None):
    """Return mesh vectors for the mode selected by the ordinary mode viewer."""
    if cache is not None:
        return cache.selected_mode(results)
    if not isinstance(results, dict):
        return None
    info = results.get("info", {})
    if info.get("type") != "Buckling Analysis" or info.get("engine") != "opensees":
        return None
    active = results.get("displacements")
    originals = results.get("mode_shapes") or {}
    shapes = (results.get("buckling_mesh") or {}).get("mode_shapes") or {}
    # Auto-scale needs only vectors, not an index of the member mesh.
    for key, vectors in originals.items():
        if active is vectors:
            return shapes.get(key)
    return next((shapes.get(key) for key, vectors in originals.items() if active == vectors), None)


def buckling_member_curve(results, element, v1, v2, v3, *, scale=1.0, num_points=11, cache=None):
    """Sample the actual segment path, retaining the original section/member ID.

    Geometry and mode lookup are cached by the canvas. Hermite positions and
    tangents use the existing vectorized interpolation; result/model data stays
    untouched, and internal nodes/releases remain exclusively in result data.
    """
    cache = cache or BucklingDisplayCache()
    vectors = cache.selected_mode(results)
    if not vectors:
        return None
    geometry = cache.member_geometry(element, v2, v3, num_points)
    if geometry is None:
        return None
    try:
        ui = np.asarray([vectors[tag] for tag in geometry["starts"]], dtype=float)
        uj = np.asarray([vectors[tag] for tag in geometry["ends"]], dtype=float)
    except KeyError:
        return None
    indices, relative = geometry["indices"], geometry["relative"]
    axes = geometry["axes"][indices]
    ui, uj = ui[indices], uj[indices]
    positions, tangents = get_deflected_points_batch(geometry["p1"][indices], geometry["p2"][indices],
                                                    ui, uj, axes, relative, scale=scale)
    positions[0] = geometry["p1"][0] + float(scale) * ui[0, :3]
    positions[-1] = geometry["p2"][-1] + float(scale) * uj[-1, :3]
    rotations = ui[:, 3:] + relative[:, None] * (uj[:, 3:] - ui[:, 3:])
    twists = float(scale) * np.einsum("ni,ni->n", axes[:, 0], rotations)
    return BucklingCurve(positions, tangents, twists, geometry["rest"])
