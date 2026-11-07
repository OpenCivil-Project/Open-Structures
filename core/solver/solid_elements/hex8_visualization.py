"""Hex8 surface/host adapters; quad diagonals agree across shared caps."""
import numpy as np
try:
    from .tet10 import EDGES
    from .phase_field_visualization import phase_isosurface
    from .hex8_kinematics import FACES, Hex8Kinematics
except ImportError:
    try:
        from tet10 import EDGES
        from phase_field_visualization import phase_isosurface
        from hex8_kinematics import FACES, Hex8Kinematics
    except ImportError:
        from core.solver.solid_elements.tet10 import EDGES
        from core.solver.solid_elements.phase_field_visualization import phase_isosurface
        from core.solver.solid_elements.hex8_kinematics import FACES, Hex8Kinematics

def voigt_tensor(values,engineering_strain=False):
    v=np.asarray(values,dtype=float)
    shear=.5 if engineering_strain else 1.
    return np.array([[v[0],shear*v[3],shear*v[5]],
                     [shear*v[3],v[1],shear*v[4]],
                     [shear*v[5],shear*v[4],v[2]]])

def _hex_indices(element, total_nodes=None):
    indices = np.asarray(element.get('node_indices', ()))
    if (element.get('element_type') != 'Hex8 B-bar' or indices.shape != (8,)
            or indices.dtype.kind not in 'iu' or len(set(indices.tolist())) != 8
            or np.any(indices < 0) or (total_nodes is not None and np.any(indices >= total_nodes))):
        raise ValueError('Hex8 viewer adapter requires eight distinct valid Hex8 node indices and rejects mixed meshes')
    return indices.tolist()

def split_quad(indices):
    """Choose the same physical diagonal for either ordering of a shared quad."""
    a, b, c, d = map(int, indices)
    if tuple(sorted((a, c))) <= tuple(sorted((b, d))):
        return ((a, b, c), (a, c, d))
    return ((a, b, d), (b, c, d))

def surface_faces(elements, retained=None):
    retained = set(range(len(elements))) if retained is None else set(retained)
    counts, entries = {}, []
    for owner, element in enumerate(elements):
        _hex_indices(element)
        if owner not in retained:
            continue
        for face in FACES:
            indices = tuple(element['node_indices'][index] for index in face)
            key = tuple(sorted(indices))
            counts[key] = counts.get(key, 0)+1
            entries.append((owner, indices, key))
    triangles, owners = [], []
    for owner, indices, key in entries:
        if counts[key] == 1:
            triangles.extend(split_quad(indices))
            owners.extend((owner, owner))
    return np.asarray(triangles, dtype=np.uint32).reshape(-1, 3), np.asarray(owners, dtype=int)

def display_tet10_subdivision(elements, coordinates, corner_values):
    """Twelve positive-volume linear tetrahedra per Hex, represented as Tet10.

    Cell centres and common quad diagonals make shared-face linear damage
    recovery continuous, including reversed compatible member orientations.
    Tet10 midsides lie on straight edges and carry the linear field exactly.
    This is a visual interpolation of smeared damage, not a crack face.
    """
    points = [np.array(point, dtype=float) for point in coordinates]
    values = [float(value) for value in corner_values]
    if len(points) != len(values) or not np.all(np.isfinite(values)):
        raise ValueError('Hex8 damage display needs one finite value per corner node')
    if np.asarray(points).shape != (len(points), 3) or not np.all(np.isfinite(points)):
        raise ValueError('Hex8 damage display requires finite three-dimensional corner coordinates')
    original_nodes = len(points)
    tetrahedra, owners = [], []
    for owner, element in enumerate(elements):
        indices = _hex_indices(element, original_nodes)
        center = len(points)
        points.append(np.mean([points[index] for index in indices], axis=0))
        values.append(float(np.mean([values[index] for index in indices])))
        for face in FACES:
            global_face = [indices[index] for index in face]
            for triangle in split_quad(global_face):
                tet = list(triangle)+[center]
                # Tet10 convention uses corners0,1,2 relative to corner3.
                coords = np.array([points[index] for index in tet])
                if np.linalg.det(np.stack((coords[0]-coords[3], coords[1]-coords[3], coords[2]-coords[3]), axis=1)) < 0:
                    tet[0], tet[1] = tet[1], tet[0]
                tetrahedra.append(tet)
                owners.append(owner)
    midpoint_nodes = {}
    output = []
    for tet in tetrahedra:
        indices = list(tet)
        for a, b in EDGES:
            key = tuple(sorted((tet[a], tet[b])))
            midpoint = midpoint_nodes.get(key)
            if midpoint is None:
                midpoint = len(points)
                midpoint_nodes[key] = midpoint
                points.append((points[key[0]]+points[key[1]])/2)
                values.append((values[key[0]]+values[key[1]])/2)
            indices.append(midpoint)
        output.append({'node_indices': indices, 'coords': np.array([points[index] for index in indices])})
    return output, dict(enumerate(values)), np.asarray(owners, dtype=int)

def damage_isosurface(elements, coordinates, corner_values, displacement=None, level=.5):
    tets, values, tet_owners = display_tet10_subdivision(elements, coordinates, corner_values)
    vertices, _, owners, _ = phase_isosurface(tets, values, level=level)
    # A level exactly through a generated cell centre can leave zero-area
    # polygons in the shared marching helper. Discard them before normals,
    # deformation and picking; keep every positive-area physical triangle.
    triangles = vertices.reshape(-1, 3, 3)
    scale = max(float(np.linalg.norm(np.ptp(np.asarray(coordinates), axis=0))), np.finfo(float).tiny)
    areas = np.linalg.norm(np.cross(triangles[:,1]-triangles[:,0], triangles[:,2]-triangles[:,0]), axis=1)
    retained = areas > scale*scale*128*np.finfo(float).eps
    vertices = triangles[retained].reshape(-1, 3)
    owners = owners[retained]
    hex_owners = tet_owners[owners]
    movements = np.zeros_like(vertices)
    strains = np.zeros(len(hex_owners))
    if displacement is not None:
        displacement = np.asarray(displacement, dtype=float)
        kinematics = {}
        for triangle, owner in enumerate(hex_owners):
            kin = kinematics.get(int(owner))
            if kin is None:
                kin = Hex8Kinematics(elements[owner]['coords'])
                kinematics[int(owner)] = kin
            indices = np.asarray(elements[owner]['node_indices'])
            local_u = displacement[(indices[:, None]*3+np.arange(3)).ravel()]
            polygon = vertices[3*triangle:3*triangle+3]
            for local, point in enumerate(polygon):
                shape, _, _ = kin.evaluate(kin.natural_coordinates(point, require_inside=True))
                movements[3*triangle+local] = shape @ local_u.reshape(8, 3)
            normal = np.cross(polygon[1]-polygon[0], polygon[2]-polygon[0])
            normal /= np.linalg.norm(normal)
            _, b, _ = kin.evaluate(kin.natural_coordinates(polygon.mean(axis=0), require_inside=True))
            strains[triangle] = float(normal @ voigt_tensor(b @ local_u, engineering_strain=True) @ normal)
    return vertices, movements, hex_owners, strains
