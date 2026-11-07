"""Optional float64 solid arithmetic kernels; no fastmath or material changes."""
import numpy as np
from numba import njit

@njit(cache=False, nogil=True, fastmath=False)
def green_matrices(fs, gradients):
    count, points = fs.shape[:2]
    result = np.empty((count, points, 6, 30), dtype=np.float64)
    pairs = ((0, 1), (1, 2), (0, 2))
    for e in range(count):
        for q in range(points):
            for node in range(10):
                for component in range(3):
                    slot = 3*node+component
                    for row in range(3):
                        result[e, q, row, slot] = gradients[e, q, row, node]*fs[e, q, component, row]
                    for pair in range(3):
                        a, b = pairs[pair]
                        result[e, q, pair+3, slot] = (gradients[e, q, b, node]*fs[e, q, component, a]
                                                      + gradients[e, q, a, node]*fs[e, q, component, b])
    return result

@njit(cache=False, nogil=True, fastmath=False)
def bar_accumulation(bs, stress, tangent, area, weights, gradients, geometric):
    count, points = weights.shape
    stiffness = np.zeros((count, 30, 30), dtype=np.float64)
    force = np.zeros((count, 30), dtype=np.float64)
    for e in range(count):
        for q in range(points):
            for row in range(30):
                force[e, row] += ((bs[e, q, row]*stress[e, q])*area[e])*weights[e, q]
                for column in range(30):
                    value = (((bs[e, q, row]*bs[e, q, column])*tangent[e, q])*area[e])*weights[e, q]
                    stiffness[e, row, column] += value
                    if geometric and row % 3 == column % 3:
                        value = (((gradients[e, q, row//3]*gradients[e, q, column//3])*stress[e, q])*area[e])*weights[e, q]
                        stiffness[e, row, column] += value
    return stiffness, force
