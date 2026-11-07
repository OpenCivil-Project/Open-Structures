import numpy as np
from itertools import product

NATURAL_CORNERS = np.array(((-1., -1., -1.), (1., -1., -1.), (1., 1., -1.),
    (-1., 1., -1.), (-1., -1., 1.), (1., -1., 1.), (1., 1., 1.), (-1., 1., 1.)))
FACES = ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4),
         (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))
TETRAHEDRA = ((0, 1, 2, 6), (0, 2, 3, 6), (0, 3, 7, 6),
              (0, 7, 4, 6), (0, 4, 5, 6), (0, 5, 1, 6))

def shape_functions(natural):
    point = np.asarray(natural, dtype=float)
    if point.shape != (3,) or not np.all(np.isfinite(point)):
        raise ValueError('Hex8 natural coordinates require three finite values')
    return np.prod(1+NATURAL_CORNERS*point, axis=1)/8

def shape_gradients(natural):
    point = np.asarray(natural, dtype=float)
    if point.shape != (3,) or not np.all(np.isfinite(point)):
        raise ValueError('Hex8 natural coordinates require three finite values')
    factors = 1+NATURAL_CORNERS*point
    return np.array([NATURAL_CORNERS[:, axis]*np.prod(factors[:, [i for i in range(3)
                     if i != axis]], axis=1)/8 for axis in range(3)])

def strain_displacement(gradients):
    dN = np.asarray(gradients, dtype=float)
    if dN.shape != (3, 8):
        raise ValueError('Hex8 gradients require shape (3,8)')
    b = np.zeros((6, 24))
    b[0, 0::3], b[1, 1::3], b[2, 2::3] = dN[0], dN[1], dN[2]
    b[3, 0::3], b[3, 1::3] = dN[1], dN[0]
    b[4, 1::3], b[4, 2::3] = dN[2], dN[1]
    b[5, 0::3], b[5, 2::3] = dN[2], dN[0]
    return b

class Hex8Kinematics:
    """Only affine rectangular boxes, using positive 2x2x2 Gauss integration."""
    def __init__(self, coordinates):
        self.coords = np.asarray(coordinates, dtype=float).copy()
        if self.coords.shape != (8, 3) or not np.all(np.isfinite(self.coords)):
            raise ValueError('Hex8 requires eight finite corner coordinates')
        self.axes = np.stack((self.coords[1]-self.coords[0], self.coords[3]-self.coords[0],
                              self.coords[4]-self.coords[0]), axis=1)/2
        self.center = self.coords[0]+self.axes @ np.ones(3)
        scale = np.linalg.norm(np.ptp(self.coords, axis=0))
        if scale <= 0 or not np.allclose(self.coords, self.center+NATURAL_CORNERS @ self.axes.T,
                                        rtol=0, atol=scale*1e-12):
            raise ValueError('Hex8 supports affine rectangular boxes only')
        lengths = np.linalg.norm(self.axes, axis=0)
        if np.any(lengths <= scale*1e-12):
            raise ValueError('Hex8 box has a degenerate axis')
        gram = self.axes.T @ self.axes/(lengths[:, None]*lengths[None, :])
        if not np.allclose(gram, np.eye(3), rtol=0, atol=1e-10):
            raise ValueError('Hex8 supports orthogonal rectangular box axes only')
        self.det_jacobian = float(np.linalg.det(self.axes))
        self.quadrature = 'eight'
        if self.det_jacobian <= 0:
            raise ValueError('Hex8 connectivity must have positive orientation')
        self.quadrature_points = np.array(list(product((-1/np.sqrt(3), 1/np.sqrt(3)), repeat=3)))
        self.weights = np.full(8, self.det_jacobian)
        self.volume = float(self.weights.sum())
        self.characteristic_length = self.volume**(1/3)
        self.shape_values = np.stack([shape_functions(point) for point in self.quadrature_points])
        self.gradients = np.stack([np.linalg.solve(self.axes.T, shape_gradients(point))
                                   for point in self.quadrature_points])
        self.B_matrices = np.stack([strain_displacement(row) for row in self.gradients])
        trace = self.B_matrices[:, 0]+self.B_matrices[:, 1]+self.B_matrices[:, 2]
        mean_trace = self.weights @ trace/self.volume
        self.B_bar_matrices = self.B_matrices.copy()
        self.B_bar_matrices[:, :3] += (mean_trace-trace)[:, None]/3

    def natural_coordinates(self, point, require_inside=False):
        point = np.asarray(point, dtype=float)
        if point.shape != (3,) or not np.all(np.isfinite(point)):
            raise ValueError('Hex8 interpolation needs three finite physical coordinates')
        natural = np.linalg.solve(self.axes, point-self.center)
        if require_inside and np.any(np.abs(natural) > 1+1e-9):
            raise ValueError('Point lies outside its affine Hex8 host')
        return natural

    def evaluate(self, natural):
        return (shape_functions(natural), strain_displacement(np.linalg.solve(
            self.axes.T, shape_gradients(natural))), self.det_jacobian)

    def body_force(self, force_density):
        force = np.asarray(force_density, dtype=float)
        if force.shape != (3,) or not np.all(np.isfinite(force)):
            raise ValueError('Hex8 body force density needs three finite values')
        weights = self.weights @ self.shape_values
        return (weights[:, None]*force).ravel()

