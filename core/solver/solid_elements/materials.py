"""Small-strain constitutive laws for continuum solids, independent of frame laws.

Voigt order is [xx, yy, zz, xy, yz, xz]. Strain shear entries are engineering
strains (gamma_ij = 2 epsilon_ij); stress shear entries are true tensor stresses.
Consequently ``stress @ strain`` is the stress/strain tensor contraction.

Every ``integrate`` call reads a committed state and returns a separate trial
state. Only the equilibrium driver may accept/commit that returned state. A
failed Newton iteration must discard it. No material has a hidden mutable state.
"""

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

import numpy as np


@dataclass(frozen=True)
class MaterialResponse:
    stress: np.ndarray
    tangent: np.ndarray
    state: dict[str, Any]
    outputs: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ScalarMaterialResponse:
    stress: float
    tangent: float
    state: dict[str, Any]
    outputs: dict[str, Any] = field(default_factory=dict)


class Material3D(Protocol):
    """Pure trial integration contract; tangent is d(stress)/d(total strain)."""

    def initial_state(self) -> dict[str, Any]: ...

    def integrate(self, strain, committed_state=None,
                  characteristic_length=None) -> MaterialResponse: ...


def _strain_vector(strain):
    strain = np.asarray(strain, dtype=float)
    if strain.shape != (6,) or not np.all(np.isfinite(strain)):
        raise ValueError("Solid material strain must be a finite six-component vector")
    return strain


def strain_to_tensor(strain):
    e = _strain_vector(strain)
    return np.array([[e[0], e[3] / 2, e[5] / 2],
                     [e[3] / 2, e[1], e[4] / 2],
                     [e[5] / 2, e[4] / 2, e[2]]])


def stress_to_tensor(stress):
    s = _strain_vector(stress)
    return np.array([[s[0], s[3], s[5]],
                     [s[3], s[1], s[4]],
                     [s[5], s[4], s[2]]])


def tensor_to_stress(tensor):
    a = np.asarray(tensor, dtype=float)
    return np.array([a[0, 0], a[1, 1], a[2, 2],
                     a[0, 1], a[1, 2], a[0, 2]])


def tensor_to_strain(tensor):
    result = tensor_to_stress(tensor)
    result[3:] *= 2.0
    return result


def elastic_matrix(E, nu):
    """Isotropic 3D elasticity in the declared engineering-strain convention."""
    E, nu = float(E), float(nu)
    if not np.isfinite(E) or E <= 0:
        raise ValueError("Young's modulus must be finite and positive")
    if not np.isfinite(nu) or not -1 < nu < 0.5:
        raise ValueError("Poisson's ratio must lie strictly between -1 and 0.5")
    mu = E / (2 * (1 + nu))
    lam = E * nu / ((1 + nu) * (1 - 2 * nu))
    C = np.zeros((6, 6))
    C[:3, :3] = lam
    C[np.arange(3), np.arange(3)] += 2 * mu
    C[3:, 3:] = np.eye(3) * mu
    return C


def _nonnegative(value, name):
    value = float(value)
    if not np.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be finite and nonnegative")
    return value


def _positive(value, name):
    value = _nonnegative(value, name)
    if value == 0:
        raise ValueError(f"{name} must be positive")
    return value


class LinearElastic3D:
    def __init__(self, E, nu):
        self.E, self.nu = float(E), float(nu)
        self.C = elastic_matrix(E, nu)

    def integrate_batch(self, strains, committed_states=None, characteristic_length=None):
        """Array-backed integration alongside the preserved scalar oracle."""
        from .material_batch import integrate_batch
        return integrate_batch(self, strains, committed_states, characteristic_length)

    def initial_state(self):
        return {}

    def integrate(self, strain, committed_state=None, characteristic_length=None):
        e = _strain_vector(strain)
        return MaterialResponse(self.C @ e, self.C.copy(), {}, {})


class J2Steel3D(LinearElastic3D):
    """Associative von Mises plasticity with linear isotropic hardening.

    ``H`` is d(yield stress)/d(equivalent plastic strain), not the uniaxial
    post-yield tangent. The backward-Euler radial return and its exact tangent
    use total strain and the last committed plastic strain/accumulated strain.
    Isotropic hardening gives elastic unloading but no Bauschinger effect.
    """

    def __init__(self, E, nu, fy, H=0.0):
        super().__init__(E, nu)
        self.fy = _positive(fy, "Yield stress")
        self.H = _nonnegative(H, "Isotropic hardening modulus")
        self.G = self.E / (2 * (1 + self.nu))
        self._Pdev = np.eye(6)
        self._Pdev[:3, :3] -= np.ones((3, 3)) / 3
        self._Ddev = self._Pdev @ self.C
        self._Dvol = self.C - self._Ddev

    def initial_state(self):
        return {"plastic_strain": np.zeros(6), "equivalent_plastic_strain": 0.0}

    def integrate(self, strain, committed_state=None, characteristic_length=None):
        e = _strain_vector(strain)
        old = committed_state if committed_state is not None else self.initial_state()
        ep = _strain_vector(old.get("plastic_strain", np.zeros(6))).copy()
        alpha = _nonnegative(old.get("equivalent_plastic_strain", 0.0),
                             "Equivalent plastic strain")
        if abs(np.sum(ep[:3])) > 1e-10 * max(1.0, np.linalg.norm(ep)):
            raise ValueError("J2 plastic strain must be deviatoric")
        trial = self.C @ (e - ep)
        s = self._Pdev @ trial
        s_metric = s.copy()
        s_metric[3:] *= 2
        q = float(np.sqrt(max(0.0, 1.5 * (s @ s_metric))))
        yield_stress = self.fy + self.H * alpha
        f = q - yield_stress
        plastic_increment = 0.0
        stress = trial
        tangent = self.C.copy()
        if f > 0:
            denominator = 3 * self.G + self.H
            plastic_increment = f / denominator
            beta = 1 - 3 * self.G * plastic_increment / q
            stress = trial - s + beta * s
            # Engineering plastic strain representation doubles tensor shear.
            ep += 1.5 * plastic_increment / q * s_metric
            alpha += plastic_increment
            dq = (1.5 / q * s_metric) @ self._Ddev
            dbeta = -3 * self.G * (1 / (denominator * q)
                                         - plastic_increment / q**2) * dq
            tangent = self._Dvol + beta * self._Ddev + np.outer(s, dbeta)
        state = {"plastic_strain": ep, "equivalent_plastic_strain": alpha}
        outputs = {"equivalent_plastic_strain": alpha,
                   "equivalent_stress": q - 3 * self.G * plastic_increment,
                   "yield_stress": self.fy + self.H * alpha}
        return MaterialResponse(stress.copy(), tangent, state, outputs)


class UniaxialSteel:
    """Embedded-bar axial steel, perfect bond supplied by the element.

    This is a one-dimensional return mapping for actual reinforcement bars;
    it is intentionally separate from the continuum J2 law.
    """

    def __init__(self, E, fy, H=0.0):
        self.E = _positive(E, "Young's modulus")
        self.fy = _positive(fy, "Yield stress")
        self.H = _nonnegative(H, "Isotropic hardening modulus")

    def integrate_batch(self, strains, committed_states=None, characteristic_length=None):
        """Array-backed axial return mapping; integrate_scalar stays unchanged."""
        from .material_batch import integrate_batch
        return integrate_batch(self, strains, committed_states, characteristic_length)

    def initial_state(self):
        return {"plastic_strain": 0.0, "equivalent_plastic_strain": 0.0}

    def integrate_scalar(self, strain, committed_state=None):
        strain = float(strain)
        if not np.isfinite(strain):
            raise ValueError("Bar strain must be finite")
        old = committed_state if committed_state is not None else self.initial_state()
        ep = float(old.get("plastic_strain", 0.0))
        if not np.isfinite(ep):
            raise ValueError("Bar plastic strain must be finite")
        alpha = _nonnegative(old.get("equivalent_plastic_strain", 0.0),
                             "Equivalent plastic strain")
        trial = self.E * (strain - ep)
        f = abs(trial) - (self.fy + self.H * alpha)
        stress, tangent = trial, self.E
        if f > 0:
            dg = f / (self.E + self.H)
            direction = np.sign(trial)
            ep += direction * dg
            alpha += dg
            stress = trial - self.E * dg * direction
            tangent = self.E * self.H / (self.E + self.H)
        return ScalarMaterialResponse(float(stress), float(tangent),
                                      {"plastic_strain": ep,
                                       "equivalent_plastic_strain": alpha},
                                      {"equivalent_plastic_strain": alpha,
                                       "yield_stress": self.fy + self.H * alpha})


class UniaxialElastic:
    def __init__(self, E):
        self.E = _positive(E, "Young's modulus")

    def integrate_batch(self, strains, committed_states=None, characteristic_length=None):
        """Array-backed axial elasticity alongside integrate_scalar."""
        from .material_batch import integrate_batch
        return integrate_batch(self, strains, committed_states, characteristic_length)

    def initial_state(self):
        return {}

    def integrate_scalar(self, strain, committed_state=None):
        strain = float(strain)
        if not np.isfinite(strain):
            raise ValueError("Bar strain must be finite")
        return ScalarMaterialResponse(self.E * strain, self.E, {}, {})


def _spectral_positive(eigenvalues, eigenvectors):
    """Positive tensor part and derivative wrt tensor-shear Voigt entries.

    The divided-difference spectral derivative remains regular for repeated
    eigenvalues away from zero. At a zero eigenvalue we choose the centered
    generalized derivative; the constitutive law is nonsmooth there.
    """
    positive = np.maximum(eigenvalues, 0.0)
    result = (eigenvectors * positive) @ eigenvectors.T
    divided = np.empty((3, 3))
    scale = max(1.0, float(np.max(np.abs(eigenvalues))))
    for i in range(3):
        for j in range(3):
            delta = eigenvalues[i] - eigenvalues[j]
            if abs(delta) > 1e-12 * scale:
                divided[i, j] = (positive[i] - positive[j]) / delta
            else:
                mean = (eigenvalues[i] + eigenvalues[j]) / 2
                divided[i, j] = 1.0 if mean > 0 else (0.0 if mean < 0 else 0.5)
    derivative = np.empty((6, 6))
    for j in range(6):
        basis = np.zeros(6)
        basis[j] = 1.0
        rotated = eigenvectors.T @ stress_to_tensor(basis) @ eigenvectors
        derivative[:, j] = tensor_to_stress(
            eigenvectors @ (divided * rotated) @ eigenvectors.T)
    return tensor_to_stress(result), derivative


class ConcreteDamage3D(LinearElastic3D):
    """Energy-consistent spectral strain damage for bounded concrete studies.

    The Miehe strain-energy split defines W+ = lambda/2 <tr(e)>+**2
    + mu e+:e+ and the analogous W-. Nominal stress is the strain derivative
    of (1-dt)W+ + (1-dc)W-. Independent irreversible energy histories drive
    damage. Fixed-history and active tangents derive from that potential;
    unequal damage cannot create work in a closed fixed-history strain cycle.

    Equivalent strain kappa=sqrt(2W/(E*a2)), a2=1-2nu**2/(1+nu), preserves
    virgin uniaxial tensile onset ft. The softening length is
    G/(h*f*a2)-f/(2E), so complete branch damage dissipates G/h. At nu=0,
    uniaxial strength, exponential envelope and full monotonic work calibration
    are exact. At nonzero nu, split energies/Poisson interaction change the
    post-onset uniaxial law; compression can activate transverse tensile energy.

    This is not concrete damage plasticity: no plastic/residual strain,
    confinement surface, dilatancy, aggregate interlock or calibrated cyclic
    hysteresis is provided. Numerical damage is not resolved physical cracks.
    """

    def __init__(self, E, nu, ft, fc, Gf, Gc):
        super().__init__(E, nu)
        self.ft = _positive(ft, "Concrete tensile strength")
        self.fc = _positive(fc, "Concrete compressive strength")
        self.Gf = _positive(Gf, "Tensile fracture energy")
        self.Gc = _positive(Gc, "Compression softening energy")
        if self.nu < 0:
            raise ValueError("Concrete strain-energy damage requires 0 <= nu < 0.5")
        if self.fc <= self.ft:
            raise ValueError("Concrete compressive strength must exceed tensile strength")
        self.mu = self.E / (2 * (1 + self.nu))
        self.lam = self.E * self.nu / ((1 + self.nu) * (1 - 2 * self.nu))
        self.energy_scale = 1 - 2 * self.nu**2 / (1 + self.nu)

    def initial_state(self):
        return {"kappa_t": 0.0, "kappa_c": 0.0,
                "tensile_damage": 0.0, "compression_damage": 0.0}

    def _softening_length(self, strength, energy, h):
        length = energy / (h * strength * self.energy_scale) - strength / (2 * self.E)
        if length <= 0:
            raise ValueError("Characteristic length is too large for the supplied "
                             "fracture energy: require h < 2*E*G/(a2*f**2)")
        return length

    def _damage(self, kappa, strength, softening_length):
        onset = strength / self.E
        if kappa <= onset:
            return 0.0, 0.0
        remaining = onset / kappa * np.exp(-(kappa - onset) / softening_length)
        return float(1 - remaining), float(remaining * (1 / kappa
                                                       + 1 / softening_length))

    def _dissipation(self, kappa, strength, length):
        """Integral W dd along the monotonic energy-history envelope.

        W = E*a2*kappa²/2 on active loading. The closed expression avoids
        attributing negative work to reversible unloading or sign reversal.
        """
        onset = strength / self.E
        if kappa <= onset:
            return 0.0
        delta = kappa - onset
        integral = -delta - (kappa + 2*length) * np.expm1(-delta/length)
        return float(self.E*self.energy_scale*onset/2 * max(0.0, integral))

    def integrate(self, strain, committed_state=None, characteristic_length=None):
        e = _strain_vector(strain)
        if characteristic_length is None:
            raise ValueError("Concrete damage integration requires characteristic_length")
        h = _positive(characteristic_length, "Characteristic length")
        lt = self._softening_length(self.ft, self.Gf, h)
        lc = self._softening_length(self.fc, self.Gc, h)
        old = committed_state if committed_state is not None else self.initial_state()
        old_h = old.get("characteristic_length")
        if old_h is not None and not np.isclose(float(old_h), h, rtol=1e-12, atol=0):
            raise ValueError("Cannot change concrete characteristic length after integration")
        kt_old = _nonnegative(old.get("kappa_t", 0.0), "Tensile damage history")
        kc_old = _nonnegative(old.get("kappa_c", 0.0), "Compression damage history")
        values, directions = np.linalg.eigh(strain_to_tensor(e))
        positive_strain, Ppositive = _spectral_positive(values, directions)
        strain_tensor_vector = e.copy()
        strain_tensor_vector[3:] *= .5
        negative_strain = strain_tensor_vector - positive_strain
        trace = float(np.sum(e[:3]))
        positive_trace, negative_trace = max(trace, 0.), min(trace, 0.)
        identity = np.array([1., 1., 1., 0., 0., 0.])
        positive = self.lam*positive_trace*identity + 2*self.mu*positive_strain
        negative = self.lam*negative_trace*identity + 2*self.mu*negative_strain
        Wt = .5*self.lam*positive_trace**2 + self.mu*float(np.sum(np.maximum(values, 0.)**2))
        Wc = .5*self.lam*negative_trace**2 + self.mu*float(np.sum(np.minimum(values, 0.)**2))
        kt_trial = float(np.sqrt(2*Wt/(self.E*self.energy_scale)))
        kc_trial = float(np.sqrt(2*Wc/(self.E*self.energy_scale)))
        kt, kc = max(kt_old, kt_trial), max(kc_old, kc_trial)
        dt, ddt = self._damage(kt, self.ft, lt)
        dc, ddc = self._damage(kc, self.fc, lc)
        stress = (1 - dt) * positive + (1 - dc) * negative
        # Spectral derivative's columns refer to tensor strain shear, so map
        # engineering input shear by 1/2. Its output already has tensor shear.
        engineering_map = np.diag([1., 1., 1., .5, .5, .5])
        trace_derivative = 1. if trace > 0 else (0. if trace < 0 else .5)
        Dpositive = (2*self.mu*Ppositive @ engineering_map
                     + self.lam*trace_derivative*np.outer(identity, identity))
        tangent = (1 - dt) * Dpositive + (1 - dc) * (self.C - Dpositive)
        if kt_trial > kt_old and ddt:
            gradient = positive / (self.E*self.energy_scale*kt_trial)
            tangent -= np.outer(positive, ddt * gradient)
        if kc_trial > kc_old and ddc:
            gradient = negative / (self.E*self.energy_scale*kc_trial)
            tangent -= np.outer(negative, ddc * gradient)
        dissipated = self._dissipation(kt, self.ft, lt) + self._dissipation(kc, self.fc, lc)
        old_dissipated = (self._dissipation(kt_old, self.ft, lt)
                          + self._dissipation(kc_old, self.fc, lc))
        state = {"kappa_t": kt, "kappa_c": kc, "tensile_damage": dt,
                 "compression_damage": dc, "characteristic_length": h}
        outputs = {"tensile_damage": dt, "compression_damage": dc,
                   # A numerical initiation flag, deliberately not crack geometry.
                   "crack_indicator": float(kt > self.ft / self.E),
                   "crushing_indicator": float(kc > self.fc / self.E),
                   "tensile_energy": Wt, "compression_energy": Wc,
                   "stored_energy": (1-dt)*Wt + (1-dc)*Wc,
                   "damage_dissipation": dissipated,
                   "damage_dissipation_increment": max(0., dissipated-old_dissipated)}
        return MaterialResponse(stress, tangent, state, outputs)


def _material_config(data):
    if not isinstance(data, Mapping):
        raise ValueError("Solid material configuration must be a mapping")
    config = dict(data)
    nested = data.get("solid_material")
    if nested is not None:
        if not isinstance(nested, Mapping):
            raise ValueError("solid_material must be a mapping")
        config.update(nested)
        selector = nested.get("model", nested.get("solid_model",
                                                   data.get("solid_model", "elastic")))
    else:
        # Generic existing material 'type' and uniaxial OS model are not selectors.
        selector = data.get("solid_model", "elastic")
    return config, str(selector).lower().replace("-", "_")


def _required(config, key, alias=None):
    value = config.get(key, config.get(alias) if alias else None)
    if value is None:
        raise ValueError(f"Solid material requires explicit {key}")
    return value


def material_from_dict(data):
    """Solid-only opt-in selector; old E/nu material dictionaries stay elastic.

    Example: {'E': 30e9, 'nu': .2, 'solid_material': {'model':
    'concrete_damage', 'ft': 3e6, 'fc': 30e6, 'Gf': 100, 'Gc': 15000}}.
    Existing frame/OpenSees material types do not activate nonlinear solids.
    """
    config, model = _material_config(data)
    E, nu = _required(config, "E"), _required(config, "nu")
    if model in {"elastic", "linear_elastic", "linearelastic3d"}:
        return LinearElastic3D(E, nu)
    if model in {"j2", "j2_steel", "steel_j2", "j2steel3d"}:
        return J2Steel3D(E, nu, _required(config, "fy", "yield_stress"),
                         config.get("H", config.get("hardening_modulus", 0.0)))
    if model in {"concrete_damage", "concretedamage3d"}:
        if config.get('damage_viscosity',0.) != 0:
            from .viscous_concrete import concrete_with_viscosity
            return concrete_with_viscosity(E,nu,_required(config,'ft'),_required(config,'fc'),
                _required(config,'Gf','fracture_energy'),_required(config,'Gc','compression_fracture_energy'),
                config['damage_viscosity'])
        return ConcreteDamage3D(E, nu, _required(config, "ft"),
                                _required(config, "fc"),
                                _required(config, "Gf", "fracture_energy"),
                                _required(config, "Gc", "compression_fracture_energy"))
    raise ValueError(f"Unsupported 3D solid material model: {model}")


def uniaxial_material_from_dict(data):
    """Factory for actual embedded reinforcement, not continuum materials."""
    config = dict(data)
    model = str(config.get("model", "steel")).lower()
    if model in {"elastic", "uniaxial_elastic"}:
        return UniaxialElastic(_required(config, "E"))
    if model in {"steel", "uniaxial_steel", "bilinear_steel"}:
        return UniaxialSteel(_required(config, "E"),
                             _required(config, "fy", "yield_stress"),
                             config.get("H", config.get("hardening_modulus", 0.0)))
    raise ValueError(f"Unsupported embedded reinforcement material: {model}")


# Capture hooks when the scalar module is loaded. Batch paths must not bypass
# later class or instance overrides, including private concrete-law hooks.
_BATCH_ORIGINAL_METHODS = {
    kind: {name: getattr(kind, name) for name in names}
    for kind, names in (
        (LinearElastic3D, ("integrate", "initial_state")),
        (J2Steel3D, ("integrate", "initial_state")),
        (ConcreteDamage3D, ("integrate", "initial_state", "_softening_length", "_damage", "_dissipation")),
        (UniaxialSteel, ("integrate_scalar", "initial_state")),
        (UniaxialElastic, ("integrate_scalar", "initial_state")),
    )
}
