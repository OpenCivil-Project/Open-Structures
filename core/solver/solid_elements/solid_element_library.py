import numpy as np

try:
    from .tet10 import (Tet10Kinematics, shape_gradients,
                        tetrahedron_quadrature, validate_coordinates_batch)
except ImportError:  # Legacy direct solid-engine invocation.
    from tet10 import (Tet10Kinematics, shape_gradients,
                       tetrahedron_quadrature, validate_coordinates_batch)

def get_tet4_stiffness_matrix(E, nu, coords):
    """
    Linear Tetrahedron (Tet4) - Constant Strain Element.
    12x12 stiffness matrix. 4 nodes x 3 DOF (u, v, w).
    """
    coords = np.array(coords, dtype=float)
    x1,y1,z1 = coords[0]
    x2,y2,z2 = coords[1]
    x3,y3,z3 = coords[2]
    x4,y4,z4 = coords[3]

    edge = coords[1:] - coords[0]
    V = np.linalg.det(edge) / 6.0
    if abs(V) < 1e-14:
        raise ValueError("Tet4: zero or near-zero volume. Check node coordinates.")
    if V < 0: V = abs(V)

    J = np.array([[1, x1, y1, z1], [1, x2, y2, z2], [1, x3, y3, z3], [1, x4, y4, z4]])
    J_inv = np.linalg.inv(J)
    dN_dx, dN_dy, dN_dz = J_inv[1, :], J_inv[2, :], J_inv[3, :]

    B = np.zeros((6, 12))
    for i in range(4):
        col = i * 3
        B[0, col  ] = dN_dx[i]
        B[1, col+1] = dN_dy[i]
        B[2, col+2] = dN_dz[i]
        B[3, col  ] = dN_dy[i];  B[3, col+1] = dN_dx[i]
        B[4, col+1] = dN_dz[i];  B[4, col+2] = dN_dy[i]
        B[5, col  ] = dN_dz[i];  B[5, col+2] = dN_dx[i]

    lam = E * nu / ((1 + nu) * (1 - 2*nu))
    mu  = E / (2 * (1 + nu))
    C = np.array([
        [lam+2*mu, lam,      lam,      0,  0,  0 ],
        [lam,      lam+2*mu, lam,      0,  0,  0 ],
        [lam,      lam,      lam+2*mu, 0,  0,  0 ],
        [0,        0,        0,        mu, 0,  0 ],
        [0,        0,        0,        0,  mu, 0 ],
        [0,        0,        0,        0,  0,  mu],
    ])

    return B.T @ C @ B * V, V

def get_tet10_stiffness_matrix(E, nu, coords):
    """Return elastic Tet10 stiffness and integrated isoparametric volume.

    The established four-point stiffness rule is retained. Singular/folded
    geometry and inadmissible elasticity are rejected explicitly. For curved
    elements use Tet10Kinematics with a higher rule for integration studies.
    """
    geometry = Tet10Kinematics(coords, quadrature="four")
    C = _build_C_batch(np.array([E]), np.array([nu]))[0]
    K = np.einsum("pai,ab,pbj,p->ij", geometry.B_matrices, C,
                  geometry.B_matrices, geometry.weights)
    return K, geometry.volume


def _tet10_dN_dL(L1, L2, L3):
    """Backward-compatible natural derivative helper."""
    return shape_gradients((L1, L2, L3))

def _build_C_batch(E_arr, nu_arr):
    """Vectorized isotropic constitutive matrix, one 6x6 per element -> (n,6,6)."""
    E_arr = np.atleast_1d(np.asarray(E_arr, dtype=float))
    nu_arr = np.broadcast_to(np.asarray(nu_arr, dtype=float), E_arr.shape)
    if (not np.all(np.isfinite(E_arr)) or not np.all(np.isfinite(nu_arr))
            or np.any(E_arr <= 0) or np.any(nu_arr <= -1) or np.any(nu_arr >= 0.5)):
        raise ValueError("Solid elasticity requires E > 0 and -1 < nu < 0.5.")
    lam = E_arr * nu_arr / ((1 + nu_arr) * (1 - 2*nu_arr))
    mu  = E_arr / (2 * (1 + nu_arr))
    n = E_arr.shape[0]
    C = np.zeros((n, 6, 6))
    C[:, 0, 0] = lam + 2*mu; C[:, 0, 1] = lam;        C[:, 0, 2] = lam
    C[:, 1, 0] = lam;        C[:, 1, 1] = lam + 2*mu; C[:, 1, 2] = lam
    C[:, 2, 0] = lam;        C[:, 2, 1] = lam;        C[:, 2, 2] = lam + 2*mu
    C[:, 3, 3] = mu
    C[:, 4, 4] = mu
    C[:, 5, 5] = mu
    return C

def get_tet10_stiffness_matrix_batch(E_arr, nu_arr, coords_arr):
    """Vectorized four-point stiffness, with certified geometry validation.

    Valid straight-sided elements preserve the established formulation.
    Volumes now include curved midside geometry rather than only corners.
    """
    coords_arr = np.asarray(coords_arr, dtype=float)
    validate_coordinates_batch(coords_arr)
    n_elem = coords_arr.shape[0]
    if n_elem == 0:
        return np.zeros((0, 30, 30)), np.zeros(0)
    E_arr = np.broadcast_to(np.asarray(E_arr, dtype=float), (n_elem,))
    nu_arr = np.broadcast_to(np.asarray(nu_arr, dtype=float), (n_elem,))
    C_arr = _build_C_batch(E_arr, nu_arr)
    gauss_pts, weights = tetrahedron_quadrature("four")
    K = np.zeros((n_elem, 30, 30))
    for point, weight in zip(gauss_pts, weights):
        dN_dL = shape_gradients(point)
        J = np.einsum("ik,nkj->nij", dN_dL, coords_arr)
        determinants = np.abs(np.linalg.det(J))
        dN_dx = np.linalg.solve(J, np.broadcast_to(dN_dL, (n_elem, 3, 10)))
        B = np.zeros((n_elem, 6, 30))
        B[:, 0, 0::3] = dN_dx[:, 0, :]
        B[:, 1, 1::3] = dN_dx[:, 1, :]
        B[:, 2, 2::3] = dN_dx[:, 2, :]
        B[:, 3, 0::3] = dN_dx[:, 1, :]; B[:, 3, 1::3] = dN_dx[:, 0, :]
        B[:, 4, 1::3] = dN_dx[:, 2, :]; B[:, 4, 2::3] = dN_dx[:, 1, :]
        B[:, 5, 0::3] = dN_dx[:, 2, :]; B[:, 5, 2::3] = dN_dx[:, 0, :]
        K += np.einsum("nai,nab,nbj,n->nij", B, C_arr, B, determinants * weight)
    volume_pts, volume_weights = tetrahedron_quadrature("duffy3")
    volume_gradients = np.stack([shape_gradients(p) for p in volume_pts])
    volume_J = np.einsum("pij,njk->npik", volume_gradients, coords_arr)
    volume = np.abs(np.linalg.det(volume_J)) @ volume_weights
    return K, volume

if __name__ == "__main__":
    print("Tet10 math initialized and ready.")
