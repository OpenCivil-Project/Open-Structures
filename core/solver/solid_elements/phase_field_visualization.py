"""Display the computed corner-linear phase field and its regularized band.

Iso geometry comes from the stored continuous phase DOFs, not recovered stress
or integration-point damage. Tet10 geometry/displacement interpolates each
barycentric intersection. A threshold surface is not a displacement jump,
crack aperture, or contact surface.
"""

import numpy as np

try:
    from .tet10 import shape_functions, shape_gradients
except ImportError:  # Existing standalone viewer process.
    from tet10 import shape_functions, shape_gradients


_EDGES = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
_REFERENCE_GRADIENTS = np.array([[1., 0., 0., -1.],
                                [0., 1., 0., -1.], [0., 0., 1., -1.]])


def corner_phase_values(elements, records):
    """Return global corner-node phase; reject discontinuous/shared data."""
    if not records or not any("phase_field" in record for record in records):
        return {}
    if len(records) != len(elements):
        raise ValueError("Phase records do not match the solid mesh")
    output = {}
    for element, record in zip(elements, records):
        field = record.get("phase_field")
        if field is None or record["id"] != element["id"]:
            raise ValueError("Phase field must cover every displayed solid element")
        indices = list(field["corner_indices"])
        values = np.asarray(field["corner_values"], dtype=float)
        if indices != list(element["node_indices"][:4]) or values.shape != (4,):
            raise ValueError("Phase corner indices do not match the Tet10 mesh")
        if not np.all(np.isfinite(values)) or np.any((values < -1e-12) | (values > 1+1e-12)):
            raise ValueError("Fracture phase must lie in [0,1]")
        for index, value in zip(indices, values):
            if index in output and not np.isclose(output[index], value, rtol=0, atol=2e-12):
                raise ValueError("Stored fracture phase is discontinuous at a shared corner")
            output[index] = float(value)
    return output


def phase_display_values(elements, phase, n_nodes):
    """Exact P1 phase at corners and edge midpoints; no IP smoothing."""
    values = np.full(n_nodes, np.nan)
    for element in elements:
        indices = element["node_indices"]
        corners = np.asarray([phase[index] for index in indices[:4]])
        local = np.r_[corners, [(corners[a]+corners[b])*.5 for a, b in _EDGES]]
        for index, value in zip(indices, local):
            if np.isfinite(values[index]) and not np.isclose(values[index], value, rtol=0, atol=2e-12):
                raise ValueError("Fracture phase is inconsistent at a shared midside")
            values[index] = value
    return values


def phase_isosurface(elements, phase, U_full=None, level=.5):
    """Return expanded triangle vertices, Tet10 displacement, owner and normal strain.

    ``normal_strain`` is computed from the current displacement gradient at
    the band intersection. It measures local extension/compression, not crack
    opening width or frictional contact. With total-Lagrangian records callers
    select the corresponding Green strain using ``strain_measure`` below.
    """
    if not np.isfinite(level) or not 0 < level < 1:
        raise ValueError("Phase iso level must lie strictly between zero and one")
    vertices, displacement, owners, strains = [], [], [], []
    seen = set()
    for owner, element in enumerate(elements):
        indices = np.asarray(element["node_indices"], dtype=int)
        values = np.asarray([phase[index] for index in indices[:4]])
        if np.min(values) > level or np.max(values) < level or np.ptp(values) < 1e-14:
            continue
        intersections = {}
        for a, b in _EDGES:
            da, db = values[a]-level, values[b]-level
            for endpoint, distance in ((a, da), (b, db)):
                if abs(distance) <= 1e-14:
                    barycentric = np.eye(4)[endpoint]
                    intersections[("node", int(indices[endpoint]))] = barycentric
            if da*db < 0:
                fraction = -da/(db-da)
                barycentric = (1-fraction)*np.eye(4)[a]+fraction*np.eye(4)[b]
                intersections[("edge", *sorted((int(indices[a]), int(indices[b]))))] = barycentric
        if len(intersections) < 3:
            continue
        keys = list(intersections)
        barycentric = np.asarray(list(intersections.values()))
        coords = np.asarray(element["coords"], dtype=float)
        polygon = barycentric @ coords[:4]
        center = polygon.mean(axis=0)
        normal = np.cross(polygon[1]-polygon[0], polygon[2]-polygon[0])
        norm = np.linalg.norm(normal)
        if norm < 1e-14*max(np.max(np.ptp(coords[:4], axis=0))**2, np.finfo(float).tiny):
            continue
        normal /= norm
        axis = polygon[0]-center; axis /= np.linalg.norm(axis)
        second = np.cross(normal, axis)
        order = np.argsort(np.arctan2((polygon-center) @ second, (polygon-center) @ axis))
        barycentric = barycentric[order]; keys = [keys[i] for i in order]
        local_u = np.zeros((10, 3)) if U_full is None else np.asarray(U_full)[
            (indices[:, None]*3+np.arange(3)).ravel()].reshape(10, 3)
        for i in range(1, len(order)-1):
            triangle = (0, i, i+1)
            identity = tuple(sorted(keys[j] for j in triangle))
            if identity in seen:
                continue
            seen.add(identity)
            q = barycentric[list(triangle), :3].mean(axis=0)
            J = shape_gradients(q) @ coords
            gradient = np.linalg.solve(J, _REFERENCE_GRADIENTS) @ values
            gradient /= np.linalg.norm(gradient)
            displacement_gradient = np.linalg.solve(J, shape_gradients(q)) @ local_u
            F = np.eye(3)+displacement_gradient.T
            green = .5*(F.T @ F-np.eye(3))
            infinitesimal = .5*(displacement_gradient+displacement_gradient.T)
            measure = element.get("strain_measure", "infinitesimal")
            tensor = green if measure == "green_lagrange" else infinitesimal
            normal_strain = float(gradient @ tensor @ gradient)
            for j in triangle:
                N = shape_functions(barycentric[j, :3])
                vertices.append(N @ coords)
                displacement.append(N @ local_u)
            owners.append(owner); strains.append(normal_strain)
    return (np.asarray(vertices, dtype=float).reshape(-1, 3),
            np.asarray(displacement, dtype=float).reshape(-1, 3),
            np.asarray(owners, dtype=int), np.asarray(strains, dtype=float))
