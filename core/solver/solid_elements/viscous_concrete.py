"""Opt-in backward-Euler concrete damage; the inviscid scalar law is untouched.

Viscosity and pseudo-time are expressed in absolute normalized path increments,
not physical seconds. The same increment must be held throughout a trial attempt.
"""

from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
import math

import numpy as np

from .materials import (ConcreteDamage3D, MaterialResponse, _strain_vector,
                        _positive, _nonnegative, _spectral_positive, strain_to_tensor,
                        _BATCH_ORIGINAL_METHODS)


_attempt_increment = ContextVar('solid_attempt_path_increment', default=None)


@contextmanager
def attempt_path_increment(increment):
    value = float(increment)
    if not math.isfinite(value) or value < 0:
        raise ValueError('Attempt pseudo-time must be a finite absolute normalized path increment')
    token = _attempt_increment.set(value)
    try:
        yield
    finally:
        _attempt_increment.reset(token)


def _pseudo_time(explicit):
    value = _attempt_increment.get() if explicit is None else float(explicit)
    if value is None or not math.isfinite(value) or value < 0:
        raise ValueError('Viscous concrete requires a fixed attempt pseudo-time increment')
    return value


def concrete_with_viscosity(E, nu, ft, fc, Gf, Gc, damage_viscosity=0.0):
    value = float(damage_viscosity)
    if not math.isfinite(value) or value < 0:
        raise ValueError('damage_viscosity must be finite and nonnegative')
    if value == 0:
        # The exact original dispatch, type, methods and state keys are retained.
        return ConcreteDamage3D(E, nu, ft, fc, Gf, Gc)
    return ViscoConcreteDamage3D(E, nu, ft, fc, Gf, Gc, value)


def material_with_viscosity(material, damage_viscosity):
    """Apply an explicit run-only choice, including zero over an existing law.

    A supplied choice takes precedence over a built-in material configuration.
    Matching custom laws are retained so scalar-hook fallback remains valid;
    changing an unknown custom law rejects explicitly instead of being ignored.
    """
    value = float(damage_viscosity)
    if not math.isfinite(value) or value < 0:
        raise ValueError('damage_viscosity must be finite and nonnegative')
    if type(material) not in (ConcreteDamage3D, ViscoConcreteDamage3D):
        current = getattr(material,'damage_viscosity',0.)
        if current == value:
            return material
        if isinstance(material, ConcreteDamage3D) or hasattr(material,'damage_viscosity'):
            raise ValueError('Viscosity override cannot replace a custom concrete/material law')
        return material
    if value == 0 and type(material) is ConcreteDamage3D:
        return material
    if type(material) is ViscoConcreteDamage3D and value > 0 and value == material.damage_viscosity:
        return material
    methods = _VISCO_ORIGINAL_METHODS if type(material) is ViscoConcreteDamage3D else _BATCH_ORIGINAL_METHODS[ConcreteDamage3D]
    if any(getattr(getattr(material,name),'__func__',None) is not original for name,original in methods.items()):
        raise ValueError('Viscosity cannot replace an overridden concrete material law')
    return concrete_with_viscosity(material.E, material.nu, material.ft, material.fc,
                                   material.Gf, material.Gc, value)


def _damage_history(old, branch):
    regularized = float(old.get('regularized_'+branch+'_damage', old.get(branch+'_damage', 0.0)))
    inviscid = float(old.get('inviscid_'+branch+'_damage', old.get(branch+'_damage', 0.0)))
    if (not math.isfinite(regularized) or not math.isfinite(inviscid)
            or not 0 <= regularized <= inviscid <= 1):
        raise ValueError('Concrete damage histories require 0 <= regularized <= inviscid <= 1')
    return regularized, inviscid


class ViscoConcreteDamage3D(ConcreteDamage3D):
    def __init__(self, E, nu, ft, fc, Gf, Gc, damage_viscosity):
        super().__init__(E, nu, ft, fc, Gf, Gc)
        self.damage_viscosity = float(damage_viscosity)
        if not math.isfinite(self.damage_viscosity) or self.damage_viscosity <= 0:
            raise ValueError('ViscoConcreteDamage3D requires positive damage_viscosity; use the factory for zero')

    def initial_state(self):
        return {**super().initial_state(), 'regularized_tensile_damage': 0.0,
                'regularized_compression_damage': 0.0, 'inviscid_tensile_damage': 0.0,
                'inviscid_compression_damage': 0.0, 'regularized_damage_dissipation': 0.0}

    def integrate(self, strain, committed_state=None, characteristic_length=None,
                  pseudo_time_increment=None):
        e = _strain_vector(strain)
        increment = _pseudo_time(pseudo_time_increment)
        relaxation = increment/(increment+self.damage_viscosity)
        if characteristic_length is None:
            raise ValueError('Concrete damage integration requires characteristic_length')
        h = _positive(characteristic_length, 'Characteristic length')
        lt = self._softening_length(self.ft, self.Gf, h)
        lc = self._softening_length(self.fc, self.Gc, h)
        old = committed_state if committed_state is not None else self.initial_state()
        old_h = old.get('characteristic_length')
        if old_h is not None and not np.isclose(float(old_h), h, rtol=1e-12, atol=0):
            raise ValueError('Cannot change concrete characteristic length after integration')
        kt_old = _nonnegative(old.get('kappa_t', 0.0), 'Tensile damage history')
        kc_old = _nonnegative(old.get('kappa_c', 0.0), 'Compression damage history')
        dt_old, dt_inv_old = _damage_history(old, 'tensile')
        dc_old, dc_inv_old = _damage_history(old, 'compression')
        values, directions = np.linalg.eigh(strain_to_tensor(e))
        positive_strain, Ppositive = _spectral_positive(values, directions)
        strain_tensor_vector = e.copy()
        strain_tensor_vector[3:] *= .5
        negative_strain = strain_tensor_vector-positive_strain
        trace = float(np.sum(e[:3]))
        positive_trace, negative_trace = max(trace, 0.), min(trace, 0.)
        identity = np.array([1., 1., 1., 0., 0., 0.])
        positive = self.lam*positive_trace*identity+2*self.mu*positive_strain
        negative = self.lam*negative_trace*identity+2*self.mu*negative_strain
        Wt = .5*self.lam*positive_trace**2+self.mu*float(np.sum(np.maximum(values, 0.)**2))
        Wc = .5*self.lam*negative_trace**2+self.mu*float(np.sum(np.minimum(values, 0.)**2))
        kt_trial = float(np.sqrt(2*Wt/(self.E*self.energy_scale)))
        kc_trial = float(np.sqrt(2*Wc/(self.E*self.energy_scale)))
        kt, kc = max(kt_old, kt_trial), max(kc_old, kc_trial)
        dt_envelope, ddt = self._damage(kt, self.ft, lt)
        dc_envelope, ddc = self._damage(kc, self.fc, lc)
        dt_inv, dc_inv = max(dt_inv_old, dt_envelope), max(dc_inv_old, dc_envelope)
        dt = min(1., max(dt_old, dt_old+relaxation*(dt_inv-dt_old)))
        dc = min(1., max(dc_old, dc_old+relaxation*(dc_inv-dc_old)))
        stress = (1-dt)*positive+(1-dc)*negative
        engineering_map = np.diag([1., 1., 1., .5, .5, .5])
        trace_derivative = 1. if trace > 0 else (0. if trace < 0 else .5)
        Dpositive = (2*self.mu*Ppositive @ engineering_map
                     +self.lam*trace_derivative*np.outer(identity, identity))
        tangent = (1-dt)*Dpositive+(1-dc)*(self.C-Dpositive)
        if kt_trial > kt_old and dt_envelope >= dt_inv_old and ddt:
            gradient = positive/(self.E*self.energy_scale*kt_trial)
            tangent -= np.outer(positive, relaxation*ddt*gradient)
        if kc_trial > kc_old and dc_envelope >= dc_inv_old and ddc:
            gradient = negative/(self.E*self.energy_scale*kc_trial)
            tangent -= np.outer(negative, relaxation*ddc*gradient)
        dissipation_increment = max(0., Wt*(dt-dt_old)+Wc*(dc-dc_old))
        dissipated = _nonnegative(old.get('regularized_damage_dissipation', 0.),
                                 'Regularized damage dissipation')+dissipation_increment
        inviscid_dissipated = self._dissipation(kt, self.ft, lt)+self._dissipation(kc, self.fc, lc)
        state = {'kappa_t': kt, 'kappa_c': kc, 'tensile_damage': dt, 'compression_damage': dc,
                 'regularized_tensile_damage': dt, 'regularized_compression_damage': dc,
                 'inviscid_tensile_damage': dt_inv, 'inviscid_compression_damage': dc_inv,
                 'regularized_damage_dissipation': dissipated, 'characteristic_length': h}
        outputs = {'tensile_damage': dt, 'compression_damage': dc,
                   'regularized_tensile_damage': dt, 'regularized_compression_damage': dc,
                   'inviscid_tensile_damage': dt_inv, 'inviscid_compression_damage': dc_inv,
                   'damage_viscosity': self.damage_viscosity, 'pseudo_time_increment': increment,
                   'damage_relaxation_factor': relaxation,
                   'crack_indicator': float(kt > self.ft/self.E),
                   'crushing_indicator': float(kc > self.fc/self.E),
                   'tensile_energy': Wt, 'compression_energy': Wc,
                   'stored_energy': (1-dt)*Wt+(1-dc)*Wc,
                   'damage_dissipation': dissipated, 'damage_dissipation_increment': dissipation_increment,
                   'inviscid_damage_dissipation': inviscid_dissipated}
        return MaterialResponse(stress, tangent, state, outputs)

    def integrate_batch(self, strains, committed_states=None, characteristic_length=None,
                        pseudo_time_increment=None):
        e = np.asarray(strains, dtype=float)
        if e.ndim != 2 or e.shape[1:] != (6,) or not np.all(np.isfinite(e)):
            raise ValueError('Solid material strain must be a finite six-component vector')
        increment = _pseudo_time(pseudo_time_increment)
        if characteristic_length is None:
            raise ValueError('Concrete damage integration requires characteristic_length')
        h = np.ascontiguousarray(np.broadcast_to(np.asarray(characteristic_length, dtype=float), (len(e),)))
        from .material_batch import builtin_batch_material, _scalar_batch
        if not builtin_batch_material(self) or e.size and np.max(np.abs(e)) > 1e40:
            with attempt_path_increment(increment):
                return _scalar_batch(self,e,committed_states,characteristic_length)
        try:
            old = pack_viscous_states(self, committed_states, len(e))
            return viscous_concrete_batch(self, e, old, h, increment)
        except (ValueError,TypeError,AttributeError,IndexError,OverflowError):
            with attempt_path_increment(increment):
                return _scalar_batch(self,e,committed_states,characteristic_length)


def pack_viscous_states(material, states, count):
    keys = ('kappa_t', 'kappa_c', 'tensile_damage', 'compression_damage',
            'inviscid_tensile_damage', 'inviscid_compression_damage',
            'regularized_damage_dissipation')
    if isinstance(states, Mapping):
        fields = states
    else:
        rows = [material.initial_state() if row is None else row for row in
                ([None]*count if states is None else states)]
        if len(rows) != count:
            raise ValueError('Wrong integration-point state count')
        fields = {key: [row.get(key, row.get(key.replace('inviscid_', ''), 0.)) for row in rows] for key in keys}
        for branch in ('tensile', 'compression'):
            fields[branch+'_damage'] = [row.get('regularized_'+branch+'_damage', row.get(branch+'_damage', 0.)) for row in rows]
        fields['characteristic_length'] = [0. if row.get('characteristic_length') is None else row['characteristic_length'] for row in rows]
        fields['characteristic_length_present'] = [row.get('characteristic_length') is not None for row in rows]
    result = {key: np.ascontiguousarray(np.broadcast_to(np.asarray(fields.get(key,
        fields.get(key.replace('inviscid_', ''), 0.)), dtype=float), (count,))) for key in keys}
    for branch in ('tensile', 'compression'):
        result[branch+'_damage'] = np.ascontiguousarray(np.broadcast_to(np.asarray(
            fields.get('regularized_'+branch+'_damage', fields.get(branch+'_damage', 0.)), dtype=float), (count,)))
    result['characteristic_length'] = np.ascontiguousarray(np.broadcast_to(np.asarray(
        fields.get('characteristic_length', 0.), dtype=float), (count,)))
    result['characteristic_length_present'] = np.ascontiguousarray(np.broadcast_to(np.asarray(
        fields.get('characteristic_length_present', 'characteristic_length' in fields), dtype=bool), (count,)))
    return result


def viscous_concrete_batch(m, e, old, h, increment):
    """Separate float64 vector kernel with identical scalar quadrature semantics."""
    from .material_batch import (BatchMaterialResponse, _spectral_positive_batch,
                                 _damage_batch, _dissipation_batch)
    increment = _pseudo_time(increment)
    relaxation = increment/(increment+m.damage_viscosity)
    if not np.all(np.isfinite(h)) or np.any(h <= 0):
        raise ValueError('Characteristic length must be finite and positive')
    lt = m.Gf/(h*m.ft*m.energy_scale)-m.ft/(2*m.E)
    lc = m.Gc/(h*m.fc*m.energy_scale)-m.fc/(2*m.E)
    if np.any(lt <= 0) or np.any(lc <= 0):
        raise ValueError('Characteristic length is too large for the supplied fracture energy')
    if np.any(old['characteristic_length_present'] & ~np.isclose(old['characteristic_length'], h, rtol=1e-12, atol=0)):
        raise ValueError('Cannot change concrete characteristic length after integration')
    if any(not np.all(np.isfinite(value)) or np.any(value < 0) for name, value in old.items()
           if name not in ('characteristic_length', 'characteristic_length_present')):
        raise ValueError('Concrete histories must be finite and nonnegative')
    kt_old, kc_old = old['kappa_t'], old['kappa_c']
    dt_old, dc_old = old['tensile_damage'], old['compression_damage']
    dt_inv_old, dc_inv_old = old['inviscid_tensile_damage'], old['inviscid_compression_damage']
    if (np.any(dt_old > dt_inv_old) or np.any(dc_old > dc_inv_old)
            or np.any(dt_inv_old > 1) or np.any(dc_inv_old > 1)):
        raise ValueError('Concrete damage histories require 0 <= regularized <= inviscid <= 1')
    tensor = np.empty((len(e), 3, 3))
    tensor[:, 0, 0], tensor[:, 1, 1], tensor[:, 2, 2] = e[:, :3].T
    tensor[:, 0, 1] = tensor[:, 1, 0] = e[:, 3]/2
    tensor[:, 1, 2] = tensor[:, 2, 1] = e[:, 4]/2
    tensor[:, 0, 2] = tensor[:, 2, 0] = e[:, 5]/2
    values, directions = np.linalg.eigh(tensor)
    positive_strain, Ppositive = _spectral_positive_batch(values, directions)
    strain_vector = e.copy(); strain_vector[:, 3:] *= .5
    negative_strain = strain_vector-positive_strain
    trace = np.sum(e[:, :3], axis=1)
    positive_trace, negative_trace = np.maximum(trace, 0.), np.minimum(trace, 0.)
    identity = np.array([1., 1., 1., 0., 0., 0.])
    positive = m.lam*positive_trace[:, None]*identity+2*m.mu*positive_strain
    negative = m.lam*negative_trace[:, None]*identity+2*m.mu*negative_strain
    Wt = .5*m.lam*positive_trace**2+m.mu*np.sum(np.maximum(values, 0.)**2, axis=1)
    Wc = .5*m.lam*negative_trace**2+m.mu*np.sum(np.minimum(values, 0.)**2, axis=1)
    kt_trial, kc_trial = np.sqrt(2*Wt/(m.E*m.energy_scale)), np.sqrt(2*Wc/(m.E*m.energy_scale))
    kt, kc = np.maximum(kt_old, kt_trial), np.maximum(kc_old, kc_trial)
    dt_envelope, ddt = _damage_batch(kt, m.ft, lt, m.E)
    dc_envelope, ddc = _damage_batch(kc, m.fc, lc, m.E)
    dt_inv, dc_inv = np.maximum(dt_inv_old, dt_envelope), np.maximum(dc_inv_old, dc_envelope)
    dt = np.minimum(1., np.maximum(dt_old, dt_old+relaxation*(dt_inv-dt_old)))
    dc = np.minimum(1., np.maximum(dc_old, dc_old+relaxation*(dc_inv-dc_old)))
    stress = (1-dt[:, None])*positive+(1-dc[:, None])*negative
    trace_derivative = np.where(trace > 0, 1., np.where(trace < 0, 0., .5))
    engineering_map = np.diag([1., 1., 1., .5, .5, .5])
    Dpositive = ((2*m.mu*Ppositive) @ engineering_map
                 +m.lam*trace_derivative[:, None, None]*np.outer(identity, identity))
    tangent = (1-dt[:, None, None])*Dpositive+(1-dc[:, None, None])*(m.C-Dpositive)
    active = (kt_trial > kt_old) & (dt_envelope >= dt_inv_old) & (ddt != 0)
    gradient = positive[active]/(m.E*m.energy_scale*kt_trial[active, None])
    tangent[active] -= positive[active, :, None]*(relaxation*ddt[active, None]*gradient)[:, None, :]
    active = (kc_trial > kc_old) & (dc_envelope >= dc_inv_old) & (ddc != 0)
    gradient = negative[active]/(m.E*m.energy_scale*kc_trial[active, None])
    tangent[active] -= negative[active, :, None]*(relaxation*ddc[active, None]*gradient)[:, None, :]
    increment_dissipated = np.maximum(0., Wt*(dt-dt_old)+Wc*(dc-dc_old))
    dissipated = old['regularized_damage_dissipation']+increment_dissipated
    inviscid_dissipated = _dissipation_batch(kt, m.ft, lt, m)+_dissipation_batch(kc, m.fc, lc, m)
    state = dict(kappa_t=kt, kappa_c=kc, tensile_damage=dt, compression_damage=dc,
        regularized_tensile_damage=dt, regularized_compression_damage=dc,
        inviscid_tensile_damage=dt_inv, inviscid_compression_damage=dc_inv,
        regularized_damage_dissipation=dissipated, characteristic_length=h.copy())
    outputs = dict(tensile_damage=dt, compression_damage=dc,
        regularized_tensile_damage=dt, regularized_compression_damage=dc,
        inviscid_tensile_damage=dt_inv, inviscid_compression_damage=dc_inv,
        damage_viscosity=np.full(len(e), m.damage_viscosity),
        pseudo_time_increment=np.full(len(e), increment), damage_relaxation_factor=np.full(len(e), relaxation),
        crack_indicator=(kt > m.ft/m.E).astype(float), crushing_indicator=(kc > m.fc/m.E).astype(float),
        tensile_energy=Wt, compression_energy=Wc, stored_energy=(1-dt)*Wt+(1-dc)*Wc,
        damage_dissipation=dissipated, damage_dissipation_increment=increment_dissipated,
        inviscid_damage_dissipation=inviscid_dissipated)
    return BatchMaterialResponse(state, outputs, stress, tangent)


# Capture this separate law, but reuse the original inviscid private hooks from
# materials import time. A later monkeypatch must retain scalar fallback timing.
_VISCO_ORIGINAL_METHODS = {name: getattr(ViscoConcreteDamage3D, name)
    for name in ('integrate', 'integrate_batch', 'initial_state')}
_VISCO_ORIGINAL_METHODS.update({name: _BATCH_ORIGINAL_METHODS[ConcreteDamage3D][name]
    for name in ('_softening_length', '_damage', '_dissipation')})

VISCOUS_STATE_KEYS = frozenset(('kappa_t','kappa_c','tensile_damage','compression_damage',
    'regularized_tensile_damage','regularized_compression_damage',
    'inviscid_tensile_damage','inviscid_compression_damage',
    'regularized_damage_dissipation','characteristic_length'))
