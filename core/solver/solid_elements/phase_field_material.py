"""Potential-based small-strain 3D elasticity at a prescribed fracture phase.

Engineering Voigt order is [xx, yy, zz, xy, yz, xz], with gamma=2*epsilon
for strain shear and true tensor stress shear. The mechanical potential is

    psi(e,d) = g(d) psi_plus(e) + psi_minus(e),
    g(d) = (1-k)*(1-d)**2 + k,
    psi_plus/minus = lambda/2 <trace(e)>_plus/minus**2
                     + mu e_plus/minus:e_plus/minus.

This is the Miehe spectral STRAIN-energy split. Stress, fixed-phase tangent
and phase coupling all derive from the same potential. At intact phase d=0
the original elastic stiffness is recovered exactly; negative-definite strain
is undegraded at every phase. Positive transverse strain during free lateral
compression can be degraded: this split does not give arbitrary contact or
friction/aggregate interlock, nor a displacement jump or concrete plasticity.

Gc denotes tensile crack-surface fracture energy (J/m2), and length_scale the
spatial regularization length (m). They belong to the global AT1/AT2 crack
functional, not this local mechanical density. A spatial solver must enforce
phase irreversibility and include that functional; a local call alone cannot
model crack propagation. No local tensile-damage law is superimposed here.
"""

from dataclasses import dataclass

import numpy as np

from .materials import (
    _positive, _spectral_positive, _strain_vector, elastic_matrix,
    strain_to_tensor,
)


_IDENTITY = np.array([1., 1., 1., 0., 0., 0.])
_ENGINEERING_MAP = np.diag([1., 1., 1., .5, .5, .5])


@dataclass(frozen=True)
class SpectralStrainEnergySplit:
    tensile_energy: float
    compressive_energy: float
    positive_stress: np.ndarray
    negative_stress: np.ndarray
    positive_tangent: np.ndarray
    negative_tangent: np.ndarray

    @property
    def positive_energy(self):
        return self.tensile_energy

    @property
    def negative_energy(self):
        return self.compressive_energy


def _split(strain, C, lam, mu):
    e = _strain_vector(strain)
    eigenvalues, eigenvectors = np.linalg.eigh(strain_to_tensor(e))
    # Positive projection is homogeneous of degree one; its derivative is
    # invariant under positive scaling. Normalization makes the existing
    # helper's repeated-eigenvalue tolerance relative to the actual strain,
    # avoiding a spurious repeated-eigenvalue classification during closure
    # when small, distinct principal strains have opposite signs.
    scale = float(np.max(np.abs(eigenvalues)))
    if scale:
        positive_strain, spectral_derivative = _spectral_positive(eigenvalues/scale, eigenvectors)
        positive_strain *= scale
    else:
        positive_strain, spectral_derivative = _spectral_positive(eigenvalues, eigenvectors)
    trace = float(np.sum(e[:3]))
    positive_trace = max(trace, 0.)
    negative_trace = min(trace, 0.)
    positive_stress = lam*positive_trace*_IDENTITY+2*mu*positive_strain
    negative_stress = C @ e-positive_stress
    tensile_energy = (.5*lam*positive_trace**2
                      + mu*float(np.sum(np.maximum(eigenvalues, 0.)**2)))
    compressive_energy = (.5*lam*negative_trace**2
                          + mu*float(np.sum(np.minimum(eigenvalues, 0.)**2)))
    # The spectral routine maps tensor shear input. The 1/2 conversion applies
    # to columns only: stress output already has true tensor shear components.
    trace_derivative = 1. if trace > 0 else (0. if trace < 0 else .5)
    positive_tangent = (2*mu*spectral_derivative @ _ENGINEERING_MAP
                        + lam*trace_derivative*np.outer(_IDENTITY, _IDENTITY))
    return SpectralStrainEnergySplit(tensile_energy, compressive_energy,
                                    positive_stress, negative_stress,
                                    positive_tangent, C-positive_tangent)


def spectral_strain_energy_split(strain, E, nu):
    """Return the two undegraded energy branches and their exact derivatives.

    At zero principal strain or zero trace use the centered generalized
    derivative; the stress law is continuous but not classically differentiable
    there. Repeated nonzero eigenvalues have a regular spectral derivative.
    """
    C = elastic_matrix(E, nu)
    E, nu = float(E), float(nu)
    if nu < 0:
        raise ValueError("Spectral fracture split requires 0 <= nu < 0.5")
    mu = E/(2*(1+nu))
    lam = E*nu/((1+nu)*(1-2*nu))
    return _split(strain, C, lam, mu)


@dataclass(frozen=True)
class PhaseFieldMaterialResponse:
    stress: np.ndarray
    tangent: np.ndarray
    energy: float
    tensile_energy: float
    compressive_energy: float
    positive_stress: np.ndarray
    stress_phase_coupling: np.ndarray
    energy_phase_derivative: float
    energy_phase_second_derivative: float
    degradation: float
    degradation_derivative: float
    degradation_second_derivative: float

    @property
    def positive_energy(self):
        return self.tensile_energy

    @property
    def negative_energy(self):
        return self.compressive_energy

    @property
    def stored_energy(self):
        return self.energy

    @property
    def outputs(self):
        return {"stored_energy": self.energy, "tensile_energy": self.tensile_energy,
                "compressive_energy": self.compressive_energy,
                "degradation": self.degradation}


class PhaseFieldMaterial3D:
    """History-free mechanical law; the global solver owns the fracture field.

    residual_stiffness k lies in [0,1); k=0 is mathematically valid but loses
    tensile coercivity at d=1. The parameter does not regularize compression.
    No phase clipping or history updates occur inside ``evaluate``.
    """

    def __init__(self, E, nu, Gc, length_scale, residual_stiffness=1e-8):
        self.E, self.nu = float(E), float(nu)
        self.C = elastic_matrix(E, nu)
        if self.nu < 0:
            raise ValueError("Spectral fracture split requires 0 <= nu < 0.5")
        self.Gc = _positive(Gc, "Crack-surface fracture energy")
        self.length_scale = _positive(length_scale, "Fracture length scale")
        self.residual_stiffness = float(residual_stiffness)
        if not np.isfinite(self.residual_stiffness) or not 0 <= self.residual_stiffness < 1:
            raise ValueError("Residual tensile stiffness must lie in [0, 1)")
        self.mu = self.E/(2*(1+self.nu))
        self.lam = self.E*self.nu/((1+self.nu)*(1-2*self.nu))

    def evaluate(self, strain, phase):
        phase = float(phase)
        if not np.isfinite(phase) or not 0 <= phase <= 1:
            raise ValueError("Fracture phase must be finite and lie in [0, 1]")
        split = _split(strain, self.C, self.lam, self.mu)
        k = self.residual_stiffness
        degradation = (1-k)*(1-phase)**2+k
        first = -2*(1-k)*(1-phase)
        second = 2*(1-k)
        return PhaseFieldMaterialResponse(
            degradation*split.positive_stress+split.negative_stress,
            degradation*split.positive_tangent+split.negative_tangent,
            degradation*split.tensile_energy+split.compressive_energy,
            split.tensile_energy, split.compressive_energy, split.positive_stress,
            first*split.positive_stress, first*split.tensile_energy,
            second*split.tensile_energy, degradation, first, second,
        )
