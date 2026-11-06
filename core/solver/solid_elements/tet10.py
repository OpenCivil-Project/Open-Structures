"""Small-strain, isoparametric quadratic tetrahedron geometry.

Natural coordinates are ``(L1,L2,L3)``, with ``L4=1-L1-L2-L3``.
Corners are 0,1,2,3; edges are 01,12,20,03,13,23.  Strain rows
are [xx, yy, zz, gamma_xy, gamma_yz, gamma_xz] (engineering shear).

The four-point rule is degree-two exact and integrates straight-sided
elastic Tet10 stiffness exactly. Positive Duffy product rules are also
available for curved geometry and nonlinear integration convergence studies.
The displacement formulation can lock as nu approaches 0.5; no unverified
reduced-integration or mean-dilation stabilization is silently applied.
"""

import math
from itertools import permutations
import numpy as np


EDGES = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
NATURAL_CORNERS = np.array(((1., 0., 0.), (0., 1., 0.),
                            (0., 0., 1.), (0., 0., 0.)))
NATURAL_NODES = np.vstack((NATURAL_CORNERS,
    [(NATURAL_CORNERS[i] + NATURAL_CORNERS[j]) / 2 for i, j in EDGES]))
_DL = np.array(((1., 0., 0.), (0., 1., 0.), (0., 0., 1.), (-1., -1., -1.)))


def _barycentric(natural):
    natural = np.asarray(natural, dtype=float)
    if natural.shape != (3,) or not np.all(np.isfinite(natural)):
        raise ValueError("Tet10 natural coordinates must be three finite values.")
    return np.r_[natural, 1. - np.sum(natural)]


def shape_functions(natural):
    """Return the ten quadratic Lagrange shape values at a natural point."""
    L = _barycentric(natural)
    return np.r_[L * (2 * L - 1), [4 * L[i] * L[j] for i, j in EDGES]]


def shape_gradients(natural):
    """Return dN/d(L1,L2,L3), shape (3,10)."""
    L = _barycentric(natural)
    out = np.empty((3, 10))
    out[:, :4] = ((4 * L - 1)[:, None] * _DL).T
    for k, (i, j) in enumerate(EDGES, 4):
        out[:, k] = 4 * (L[j] * _DL[i] + L[i] * _DL[j])
    return out


def strain_displacement(gradients):
    """Build the engineering-shear B matrix from Cartesian gradients."""
    dN = np.asarray(gradients, dtype=float)
    if dN.shape != (3, 10):
        raise ValueError("Tet10 Cartesian gradients must have shape (3,10).")
    B = np.zeros((6, 30))
    B[0, 0::3] = dN[0]
    B[1, 1::3] = dN[1]
    B[2, 2::3] = dN[2]
    B[3, 0::3] = dN[1]; B[3, 1::3] = dN[0]
    B[4, 1::3] = dN[2]; B[4, 2::3] = dN[1]
    B[5, 0::3] = dN[2]; B[5, 2::3] = dN[0]
    return B


def tetrahedron_quadrature(rule="four"):
    """Return natural points and reference weights summing to 1/6.

    Duffy n-point products use L1=a, L2=(1-a)b,
    L3=(1-a)(1-b)c and Jacobian (1-a)^2(1-b).
    They are positive and integrate all polynomials of total degree
    <=2*n-3 exactly. Higher orders (``duffy5``, etc.) support convergence QA.
    """
    if rule == "four":
        a = (5 + 3 * np.sqrt(5)) / 20
        b = (5 - np.sqrt(5)) / 20
        return np.array(((a, b, b), (b, a, b), (b, b, a), (b, b, b))), np.full(4, 1 / 24)
    if rule == "keast14":
        # Positive degree-five Keast rule. Published normalized weights sum
        # to one; reference tetrahedron weights below sum to its volume 1/6.
        points, weights = [], []
        for barycentric, weight in (
                ((.7217942490673264, .0927352503108912, .0927352503108912, .0927352503108912),
                 .07349304311636195),
                ((.06734224221009817, .3108859192633006, .3108859192633006, .3108859192633006),
                 .11268792571801585),
                ((.45449629587435035, .45449629587435035, .04550370412564965, .04550370412564965),
                 .042546020777081466)):
            for point in sorted(set(permutations(barycentric))):
                points.append(point[:3])
                weights.append(weight/6)
        return np.asarray(points), np.asarray(weights)
    if isinstance(rule, str) and rule.startswith("duffy"):
        try:
            order = int(rule[5:])
        except ValueError:
            order = 0
        if not 2 <= order <= 12:
            raise ValueError("Duffy quadrature order must be between 2 and 12.")
        xi, wi = np.polynomial.legendre.leggauss(order)
        xi, wi = (xi + 1) / 2, wi / 2
        points, weights = [], []
        for i, a in enumerate(xi):
            for j, b in enumerate(xi):
                for k, c in enumerate(xi):
                    points.append((a, (1-a)*b, (1-a)*(1-b)*c))
                    weights.append(wi[i]*wi[j]*wi[k]*(1-a)**2*(1-b))
        return np.asarray(points), np.asarray(weights)
    raise ValueError(f"Unknown Tet10 quadrature rule: {rule!r}")


# det(dN/dL @ coords) is cubic. Its degree-three Bernstein coefficients
# bound it over the complete reference tetrahedron, including its boundary.
# Subdivision gives a conservative validity certificate, unlike checking only
# the four interior integration points and taking abs(detJ).
_MULTI = [(i, j, k, 3-i-j-k) for i in range(4)
          for j in range(4-i) for k in range(4-i-j)]
_BERNSTEIN_LATTICE = np.asarray(_MULTI, dtype=float) / 3
_BERNSTEIN_MATRIX = np.array([
    [math.factorial(3) / math.prod(math.factorial(a) for a in alpha)
     * math.prod(L[q] ** alpha[q] for q in range(4)) for alpha in _MULTI]
    for L in _BERNSTEIN_LATTICE])
_BERNSTEIN_INVERSE = np.linalg.inv(_BERNSTEIN_MATRIX)
_VALIDATION_GRADIENTS = np.stack([shape_gradients(L[:3]) for L in _BERNSTEIN_LATTICE])


def _children(vertices):
    m01, m02, m03, m12, m13, m23 = [
        (vertices[i] + vertices[j]) / 2 for i, j in
        ((0,1),(0,2),(0,3),(1,2),(1,3),(2,3))]
    v0, v1, v2, v3 = vertices
    return np.array(((v0,m01,m02,m03), (m01,v1,m12,m13),
        (m02,m12,v2,m23), (m03,m13,m23,v3),
        (m01,m23,m02,m03), (m01,m23,m03,m13),
        (m01,m23,m13,m12), (m01,m23,m12,m02)))


def _certify_subdomain(coords, vertices, sign, threshold, depth):
    points = _BERNSTEIN_LATTICE @ vertices
    determinants = np.linalg.det(np.stack([shape_gradients(p) @ coords for p in points])) * sign
    if np.min(determinants) <= threshold:
        raise ValueError("Tet10 has a singular or folded isoparametric mapping.")
    coefficients = _BERNSTEIN_INVERSE @ determinants
    if np.min(coefficients) > threshold:
        return
    if depth == 0:
        raise ValueError("Tet10 mapping validity could not be certified; refine or repair the element.")
    for child in _children(vertices):
        _certify_subdomain(coords, child, sign, threshold, depth-1)


def validate_coordinates_batch(coords):
    """Validate mappings; return one orientation sign per element.

    Either constant orientation is accepted because the legacy barycentric
    parameterization permits both corner orderings. Zero determinants and
    sign changes anywhere certified by Bernstein subdivision are rejected.
    The tolerance scales with element size, so small valid elements are allowed.
    """
    coords = np.asarray(coords, dtype=float)
    if coords.ndim != 3 or coords.shape[1:] != (10, 3) or not np.all(np.isfinite(coords)):
        raise ValueError("Tet10 coordinates must have finite shape (n,10,3).")
    if len(coords) == 0:
        return np.empty(0)
    scales = np.linalg.norm(np.ptp(coords, axis=1), axis=1)
    thresholds = np.maximum(scales ** 3 * 1e-12, np.finfo(float).tiny)
    J = np.einsum("pij,njk->npik", _VALIDATION_GRADIENTS, coords)
    det = np.linalg.det(J)
    center_gradient = shape_gradients((.25, .25, .25))
    signs = np.sign(np.linalg.det(np.einsum("ij,njk->nik", center_gradient, coords)))
    signed = det * signs[:, None]
    invalid = np.any(signed <= thresholds[:, None], axis=1) | (signs == 0)
    if np.any(invalid):
        raise ValueError(f"Tet10 singular or folded mapping at element {np.flatnonzero(invalid)[0]}.")
    coefficients = signed @ _BERNSTEIN_INVERSE.T
    ambiguous = np.flatnonzero(np.any(coefficients <= thresholds[:, None], axis=1))
    for idx in ambiguous:
        _certify_subdomain(coords[idx], NATURAL_CORNERS, signs[idx], thresholds[idx], 5)
    return signs


class Tet10Kinematics:
    """Cached reference-configuration integration data for one Tet10."""

    def __init__(self, coords, quadrature="four"):
        self.coords = np.array(coords, dtype=float, copy=True)
        if self.coords.shape != (10, 3):
            raise ValueError("Tet10 requires ten 3D node coordinates.")
        self.orientation = validate_coordinates_batch(self.coords[None])[0]
        self.quadrature = quadrature
        self.quadrature_points, reference_weights = tetrahedron_quadrature(quadrature)
        self.shape_values = np.stack([shape_functions(p) for p in self.quadrature_points])
        natural_gradients = np.stack([shape_gradients(p) for p in self.quadrature_points])
        J = natural_gradients @ self.coords
        self.determinants = np.linalg.det(J)
        self.gradients = np.linalg.solve(J, natural_gradients)
        self.B_matrices = np.stack([strain_displacement(g) for g in self.gradients])
        self.weights = np.abs(self.determinants) * reference_weights
        # detJ is cubic for curved Tet10: four-point quadrature is not sufficient
        # for volume, even if retained deliberately for elastic stiffness legacy.
        volume_points, volume_weights = tetrahedron_quadrature("duffy3")
        volume_det = np.linalg.det(np.stack([shape_gradients(p) @ self.coords for p in volume_points]))
        self.volume = float(np.abs(volume_det) @ volume_weights)
        self.characteristic_length = (6 * self.volume) ** (1/3)

    def evaluate(self, natural):
        """Return (N, B, signed detJ) at one natural point."""
        gradient = shape_gradients(natural)
        J = gradient @ self.coords
        return shape_functions(natural), strain_displacement(np.linalg.solve(J, gradient)), float(np.linalg.det(J))

    def natural_coordinates(self, physical, require_inside=True, tolerance=1e-10, max_iterations=30):
        """Invert the isoparametric map, rejecting an outside embedded point."""
        physical = np.asarray(physical, dtype=float)
        if physical.shape != (3,) or not np.all(np.isfinite(physical)):
            raise ValueError("Embedded position must contain three finite coordinates.")
        if not np.isfinite(tolerance) or tolerance <= 0 or max_iterations < 1:
            raise ValueError("Invalid inverse-mapping tolerance or iteration limit.")
        # Corner-affine initial guess; quadratic geometry is solved by Newton.
        natural = np.linalg.solve((self.coords[:3] - self.coords[3]).T, physical-self.coords[3])
        scale = np.linalg.norm(np.ptp(self.coords, axis=0))
        for _ in range(max_iterations):
            residual = shape_functions(natural) @ self.coords - physical
            if np.linalg.norm(residual) <= tolerance * scale:
                if require_inside and np.min(_barycentric(natural)) < -10*tolerance:
                    raise ValueError("Embedded reinforcement point is outside its host Tet10.")
                return natural
            J = shape_gradients(natural) @ self.coords
            natural -= np.linalg.solve(J.T, residual)
        raise ValueError("Tet10 physical-to-natural mapping did not converge.")

    def body_force(self, force_per_volume):
        """Consistent nodal body force, integrated with degree-five quadrature."""
        force = np.asarray(force_per_volume, dtype=float)
        if force.shape != (3,) or not np.all(np.isfinite(force)):
            raise ValueError("Body force must contain three finite values.")
        points, weights = tetrahedron_quadrature("duffy4")
        nodal = np.zeros((10, 3))
        for p, w in zip(points, weights):
            N, _, determinant = self.evaluate(p)
            nodal += N[:, None] * force * abs(determinant) * w
        return nodal.ravel()
