"""Independent, dependency-free geometry and surface loads for solid benchmarks.

These fixtures use a structured Freudenthal tetrahedralization, not Gmsh or
the production mesher. The six-point triangle rule is exact through degree 4.
"""

from itertools import combinations, permutations
from types import SimpleNamespace

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import spsolve

EDGES = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))


def block_mesh(divisions=(1, 1, 1), lengths=(1., 1., 1.), material=None,
               coordinate_map=None):
    """Make conforming straight-sided Tet10 mesh, shared midsides included."""
    divisions = np.asarray(divisions, dtype=int)
    lengths = np.asarray(lengths, dtype=float)
    coords, corners, tets = [], {}, []
    for i in range(divisions[0] + 1):
        for j in range(divisions[1] + 1):
            for k in range(divisions[2] + 1):
                corners[i, j, k] = len(coords)
                coords.append(np.array((i, j, k)) / divisions * lengths)
    for i in range(divisions[0]):
        for j in range(divisions[1]):
            for k in range(divisions[2]):
                for axes in permutations(range(3)):
                    p = np.array((i, j, k))
                    tet = [corners[tuple(p)]]
                    for axis in axes:
                        p = p.copy()
                        p[axis] += 1
                        tet.append(corners[tuple(p)])
                    tets.append(tet)
    midsides = {}
    for tet in tets:
        for i, j in EDGES:
            edge = tuple(sorted((tet[i], tet[j])))
            if edge not in midsides:
                midsides[edge] = len(coords)
                coords.append((coords[edge[0]] + coords[edge[1]]) / 2.)
            tet.append(midsides[edge])
    coords = np.array(coords)
    if coordinate_map is not None:
        coords = np.array([coordinate_map(p) for p in coords])
    material = dict(material or {"E": 30000., "nu": .2})
    nodes = [dict(id=i + 1, idx=i, coords=p,
                  restraints=[False] * 6) for i, p in enumerate(coords)]
    elements = [dict(id=i + 1, node_indices=tet, coords=coords[tet],
                     material=material.copy()) for i, tet in enumerate(tets)]
    dm = SimpleNamespace(nodes=nodes, elements=elements,
                         total_dofs=len(nodes) * 3, raw={"nodes": []})
    dm.build_load_vector = lambda: np.zeros(dm.total_dofs)
    return dm


def exterior_faces(dm):
    """Yield face node IDs: 3 corners, then edges 01,12,20."""
    face_map = {}
    for el in dm.elements:
        tet = el["node_indices"]
        edge_nodes = {tuple(sorted((tet[i], tet[j]))): tet[4 + n]
                      for n, (i, j) in enumerate(EDGES)}
        for local in combinations(range(4), 3):
            face = [tet[n] for n in local]
            face += [edge_nodes[tuple(sorted((face[i], face[j])))]
                     for i, j in ((0, 1), (1, 2), (2, 0))]
            key = tuple(sorted(face[:3]))
            if key in face_map:
                face_map[key] = None
            else:
                face_map[key] = face
    return [face for face in face_map.values() if face is not None]


def surface_load(dm, predicate, traction):
    """Independent consistent traction integration on flat quadratic faces."""
    a, b = .445948490915965, .091576213509771
    rule = []
    for value, weight in ((a, .223381589678011), (b, .109951743655322)):
        third = 1. - 2. * value
        for p in ((third, value, value), (value, third, value),
                  (value, value, third)):
            rule.append((np.array(p), weight))
    force = np.zeros(dm.total_dofs)
    for face in exterior_faces(dm):
        coords = np.array([dm.nodes[n]["coords"] for n in face])
        if not all(predicate(p) for p in coords[:3]):
            continue
        area = np.linalg.norm(np.cross(coords[1] - coords[0],
                                       coords[2] - coords[0])) / 2.
        for l, weight in rule:
            shape = np.r_[l * (2. * l - 1.),
                          4. * l[0] * l[1], 4. * l[1] * l[2],
                          4. * l[2] * l[0]]
            load = np.outer(shape, traction(l @ coords[:3])) * area * weight
            for n, vector in zip(face, load):
                force[n * 3:n * 3 + 3] += vector
    return force


def assemble_elastic(dm):
    """Independent COO assembly of production element stiffness only."""
    from core.solver.solid_elements.solid_element_library import (
        get_tet10_stiffness_matrix)
    rows, cols, data = [], [], []
    for el in dm.elements:
        mat = el["material"]
        stiffness, _ = get_tet10_stiffness_matrix(mat["E"], mat["nu"], el["coords"])
        dofs = np.array([3 * n + i for n in el["node_indices"] for i in range(3)])
        rows.extend(np.repeat(dofs, 30))
        cols.extend(np.tile(dofs, 30))
        data.extend(stiffness.ravel())
    return coo_matrix((data, (rows, cols)), shape=(dm.total_dofs,) * 2).tocsc()


def solve_elastic(dm, force, prescribed):
    stiffness = assemble_elastic(dm)
    free = np.ones(dm.total_dofs, dtype=bool)
    displacement = np.zeros(dm.total_dofs)
    for dof, value in prescribed.items():
        free[dof] = False
        displacement[dof] = value
    displacement[free] = spsolve(stiffness[free][:, free],
                                (force - stiffness @ displacement)[free])
    return displacement, stiffness @ displacement - force, stiffness


def anchor_uniaxial(dm):
    """Symmetry planes suppress rigid motion while allowing Poisson contraction."""
    prescribed = {}
    for n in dm.nodes:
        for i in range(3):
            if np.isclose(n["coords"][i], 0.):
                prescribed[3 * n["idx"] + i] = 0.
    return prescribed
