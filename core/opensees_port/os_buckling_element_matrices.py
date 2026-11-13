"""Small local matrices matching OpenSees elastic frame elements.

The formulas are verified against OpenSeesPy 3.8 ElasticTimoshenkoBeam tangents,
including finite shear flexibility and mixed axial member/nodal reference loads.
They allocate only 12 by 12 arrays and never inspect or modify an OpenSees domain.

Local DOFs are [ux, uy, uz, rx, ry, rz] at i, then j, in OpenSees local axes.
For ElasticTimoshenkoBeam, Iyy/Avz govern z/ry and Izz/Avy govern y/rz.
The geometric derivative uses tension-positive axial force: K(N) = K0 + N*dK_dN.
There is no axial or Wagner/warping torsional geometric term in this element.
"""
from __future__ import annotations

from functools import lru_cache
import math

import numpy as np


__all__ = ["local_timoshenko_matrices", "elastic_beam_column_matrix"]
_CACHE_SIZE = 256
_GAUSS = (((1.0 - math.sqrt(3.0 / 5.0)) * 0.5, 5.0 / 18.0),
          (0.5, 4.0 / 9.0),
          ((1.0 + math.sqrt(3.0 / 5.0)) * 0.5, 5.0 / 18.0))


def _parameters(values):
    try:
        result = tuple(float(value) for value in values)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("Elastic beam properties and length must be positive finite numbers.") from error
    if any(isinstance(value, (bool, np.bool_)) for value in values) or any(
        not math.isfinite(value) or value <= 0.0 for value in result
    ):
        raise ValueError("Elastic beam properties and length must be positive finite numbers.")
    return result


def _immutable(matrix):
    if not np.all(np.isfinite(matrix)):
        raise ValueError("Elastic beam properties produce non-finite local matrices.")
    # A bytes-backed array cannot have its WRITEABLE flag restored by a caller.
    return np.frombuffer(matrix.tobytes(), dtype=np.float64).reshape(12, 12)


def _elastic_block(rigidity, length, shear_weight):
    """One y/rz bending block; shear_weight = 1/(1+12EI/(GA_s L^2))."""
    translational = 12.0 * rigidity / length / length / length * shear_weight
    coupling = 6.0 * rigidity / length / length * shear_weight
    rotation = rigidity / length
    diagonal = rotation * (1.0 + 3.0 * shear_weight)
    off_diagonal = rotation * (3.0 * shear_weight - 1.0)
    return np.array([[translational, coupling, -translational, coupling],
                     [coupling, diagonal, -coupling, off_diagonal],
                     [-translational, -coupling, translational, -coupling],
                     [coupling, off_diagonal, -coupling, diagonal]])


def _geometric_block(length, shear_weight):
    """Exact integral of displacement slopes; its products have degree four."""
    block = np.zeros((4, 4))
    shear_part = 1.0 - shear_weight
    for coordinate, weight in _GAUSS:
        square = coordinate * coordinate
        first = (shear_weight * (-6.0 * coordinate + 6.0 * square) - shear_part) / length
        slopes = np.array([first,
                           shear_weight * (1.0 - 4.0 * coordinate + 3.0 * square)
                           + shear_part * (0.5 - coordinate),
                           -first,
                           shear_weight * (-2.0 * coordinate + 3.0 * square)
                           + shear_part * (-0.5 + coordinate)])
        block += length * weight * np.outer(slopes, slopes)
    return block


def _insert(matrix, indices, block, signs):
    signs = np.asarray(signs)
    matrix[np.ix_(indices, indices)] = signs[:, None] * block * signs[None, :]


def _elastic_base(E, G, A, J, length):
    matrix = np.zeros((12, 12))
    pair = np.array([[1.0, -1.0], [-1.0, 1.0]])
    matrix[np.ix_([0, 6], [0, 6])] = E * A / length * pair
    matrix[np.ix_([3, 9], [3, 9])] = G * J / length * pair
    return matrix


@lru_cache(maxsize=_CACHE_SIZE)
def _timoshenko_cached(E, G, A, J, Iyy, Izz, Avy, Avz, length):
    elastic = _elastic_base(E, G, A, J, length)
    geometric = np.zeros((12, 12))
    for inertia, area, indices, signs in (
        (Izz, Avy, [1, 5, 7, 11], [1.0] * 4),
        (Iyy, Avz, [2, 4, 8, 10], [1.0, -1.0, 1.0, -1.0]),
    ):
        rigidity = E * inertia
        shear = G * area
        if shear == 0.0:
            raise ValueError("Elastic beam shear stiffness is below floating-point range.")
        ratio = 12.0 * rigidity / shear / length / length
        shear_weight = 1.0 / (1.0 + ratio)
        _insert(elastic, indices, _elastic_block(rigidity, length, shear_weight), signs)
        _insert(geometric, indices, _geometric_block(length, shear_weight), signs)
    return _immutable(elastic), _immutable(geometric)


@lru_cache(maxsize=_CACHE_SIZE)
def _elastic_beam_cached(E, G, A, J, Iyy, Izz, length):
    elastic = _elastic_base(E, G, A, J, length)
    _insert(elastic, [1, 5, 7, 11], _elastic_block(E * Izz, length, 1.0), [1.0] * 4)
    _insert(elastic, [2, 4, 8, 10], _elastic_block(E * Iyy, length, 1.0), [1.0, -1.0, 1.0, -1.0])
    return _immutable(elastic)


def local_timoshenko_matrices(E, G, A, J, Iyy, Izz, Avy, Avz, L):
    """Return immutable local K0 and tension-positive dK/dN for the actual ET beam.

    Inputs follow the 3D OpenSees ElasticTimoshenkoBeam command's property order.
    Floating-point lengths are cached exactly, without geometry rounding.
    """
    return _timoshenko_cached(*_parameters((E, G, A, J, Iyy, Izz, Avy, Avz, L)))


def elastic_beam_column_matrix(E, G, A, J, Iyy, Izz, L):
    """Return the immutable local Linear elasticBeamColumn matrix, without shear."""
    return _elastic_beam_cached(*_parameters((E, G, A, J, Iyy, Izz, L)))
