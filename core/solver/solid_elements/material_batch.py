"""Array-backed built-in material laws with the scalar APIs as their oracle.

The six spectral basis rotations use stacked matmul in the SAME association
as the scalar implementation. This preserves its per-point arithmetic while
moving the Python point/column loops into NumPy. Histories and output fields
remain arrays until an accepted response or export requests dictionaries.
"""

from copy import deepcopy
from collections.abc import Mapping

import numpy as np

from .materials import (ConcreteDamage3D, J2Steel3D, LinearElastic3D,
                        UniaxialElastic, UniaxialSteel, _BATCH_ORIGINAL_METHODS)
from .viscous_concrete import (ViscoConcreteDamage3D, _VISCO_ORIGINAL_METHODS,
                               pack_viscous_states)


def builtin_batch_material(material):
    methods = (_VISCO_ORIGINAL_METHODS if type(material) is ViscoConcreteDamage3D
               else _BATCH_ORIGINAL_METHODS.get(type(material)))
    return methods is not None and all(
        getattr(getattr(material, name), "__func__", None) is original
        for name, original in methods.items())


def state_fingerprint(states):
    """Detect list entry AND nested built-in history edits between evaluations."""
    rows = []
    for state in states:
        if state is None:
            rows.append(None)
            continue
        fields = []
        for key, value in sorted(state.items()):
            if isinstance(value, (np.ndarray, list)):
                array = np.asarray(value)
                value = (array.dtype.str, array.shape, array.tobytes())
            fields.append((key, value))
        rows.append(tuple(fields))
    return tuple(rows)


def _row_fields(fields, index):
    result = {}
    for key, values in fields.items():
        value = values[index]
        result[key] = value.copy() if isinstance(value, np.ndarray) else value.item() if isinstance(value, np.generic) else value
    return result


class MaterialPointData:
    """Only state/output array slices; never retains a parent batch or tangent."""
    def __init__(self, state, outputs, count=None):
        self.state, self.outputs = state, outputs
        self._count = count

    def point_state(self, index):
        return _row_fields(self.state, index)

    def point_outputs(self, index):
        return _row_fields(self.outputs, index)

    def state_dicts(self):
        count = self._count
        if count is None:
            count = len(next(iter(self.state.values()))) if self.state else len(next(iter(self.outputs.values()))) if self.outputs else 0
        return [self.point_state(i) for i in range(count)]


class BatchMaterialResponse(MaterialPointData):
    def __init__(self, state, outputs, stress, tangent, scalar_records=None):
        super().__init__(state, outputs, len(stress))
        self.stress, self.tangent = stress, tangent
        self._scalar_records = scalar_records

    def point_state(self, index):
        if self._scalar_records is not None:
            return deepcopy(self._scalar_records[index].state)
        return super().point_state(index)

    def point_outputs(self, index):
        if self._scalar_records is not None:
            return deepcopy(self._scalar_records[index].outputs)
        return super().point_outputs(index)

    def state_dicts(self):
        return [self.point_state(i) for i in range(len(self.stress))]

    def point_data(self):
        if self._scalar_records is not None:
            return self
        return MaterialPointData(self.state, self.outputs, len(self.stress))


def _field(fields, key, count, default, shape=()):
    value = np.asarray(fields.get(key, default), dtype=float)
    return np.ascontiguousarray(np.broadcast_to(value, (count,)+shape))


def pack_states(material, states, count=None):
    """Convert committed dictionaries at boundaries; do not mutate the input."""
    if type(material) is ViscoConcreteDamage3D:
        if count is None:
            count = len(next(iter(states.values()))) if isinstance(states,Mapping) else len(states)
        return pack_viscous_states(material,states,count)
    if isinstance(states, Mapping):
        if count is None:
            count = len(next(iter(states.values())))
        fields = states
    else:
        if states is None:
            states = [None]*int(count)
        if count is None:
            count = len(states)
        if len(states) != count:
            raise ValueError("Wrong integration-point state count")
        old = [material.initial_state() if row is None else row for row in states]
        if type(material) is ConcreteDamage3D:
            fields = {key: [row.get(key, 0.) for row in old] for key in ("kappa_t", "kappa_c")}
            fields["characteristic_length"] = [0. if row.get("characteristic_length") is None else row["characteristic_length"] for row in old]
            fields["characteristic_length_present"] = [row.get("characteristic_length") is not None for row in old]
        elif type(material) is J2Steel3D:
            fields = {"plastic_strain": [row.get("plastic_strain", np.zeros(6)) for row in old],
                      "equivalent_plastic_strain": [row.get("equivalent_plastic_strain", 0.) for row in old]}
        elif type(material) is UniaxialSteel:
            fields = {key: [row.get(key, 0.) for row in old] for key in ("plastic_strain", "equivalent_plastic_strain")}
        else:
            fields = {}
    if type(material) is ConcreteDamage3D:
        present = fields.get("characteristic_length_present", "characteristic_length" in fields)
        return {"kappa_t": _field(fields, "kappa_t", count, 0.),
                "kappa_c": _field(fields, "kappa_c", count, 0.),
                "characteristic_length": _field(fields, "characteristic_length", count, 0.),
                "characteristic_length_present": np.ascontiguousarray(np.broadcast_to(np.asarray(present, dtype=bool), (count,)))}
    if type(material) in (J2Steel3D, UniaxialSteel):
        shape = (6,) if type(material) is J2Steel3D else ()
        return {"plastic_strain": _field(fields, "plastic_strain", count, np.zeros(shape), shape),
                "equivalent_plastic_strain": _field(fields, "equivalent_plastic_strain", count, 0.)}
    return {}


def _state_at(states, index, count):
    if states is None:
        return None
    if not isinstance(states, Mapping):
        return states[index]
    row = {}
    present = states.get("characteristic_length_present")
    for key, values in states.items():
        if key == "characteristic_length_present":
            continue
        array = np.asarray(values)
        value = array.item() if array.ndim == 0 else array[index]
        if key == "characteristic_length" and present is not None:
            mask = np.asarray(present)
            if not (bool(mask) if mask.ndim == 0 else mask[index]):
                continue
        row[key] = value
    return row


def _length_at(length, index):
    if length is None:
        return None
    array = np.asarray(length)
    return array.item() if array.ndim == 0 else array[index]


def _scalar_batch(material, strains, states, length):
    """Exceptional/custom inputs retain scalar error messages and point order."""
    axial = hasattr(material, "integrate_scalar")
    records = []
    for i, strain in enumerate(strains):
        old = _state_at(states, i, len(strains))
        if axial:
            response = material.integrate_scalar(strain, old)
        else:
            response = material.integrate(strain, old, characteristic_length=_length_at(length, i))
        records.append(deepcopy(response))
    width = () if axial else (6,)
    stiffness_width = () if axial else (6, 6)
    stress = np.array([r.stress for r in records]) if records else np.empty((0,)+width)
    tangent = np.array([r.tangent for r in records]) if records else np.empty((0,)+stiffness_width)
    return BatchMaterialResponse({}, {}, stress, tangent, records)


_SPECTRAL_BASES = np.array([
    [[1,0,0],[0,0,0],[0,0,0]], [[0,0,0],[0,1,0],[0,0,0]],
    [[0,0,0],[0,0,0],[0,0,1]], [[0,1,0],[1,0,0],[0,0,0]],
    [[0,0,0],[0,0,1],[0,1,0]], [[0,0,1],[0,0,0],[1,0,0]],
], dtype=float)


def _spectral_positive_batch(values, vectors):
    positive = np.maximum(values, 0.)
    transpose = vectors.swapaxes(-1, -2)
    result = (vectors*positive[:, None, :]) @ transpose
    delta = values[:, :, None]-values[:, None, :]
    mean = (values[:, :, None]+values[:, None, :])/2
    divided = np.where(mean > 0, 1., np.where(mean < 0, 0., .5))
    scale = np.maximum(1., np.max(np.abs(values), axis=1))
    np.divide(positive[:, :, None]-positive[:, None, :], delta,
              out=divided, where=np.abs(delta) > 1e-12*scale[:, None, None])
    rotated = (transpose[:, None] @ _SPECTRAL_BASES) @ vectors[:, None]
    back = (vectors[:, None] @ (divided[:, None]*rotated)) @ transpose[:, None]
    derivative = np.stack((back[:,:,0,0], back[:,:,1,1], back[:,:,2,2],
                           back[:,:,0,1], back[:,:,1,2], back[:,:,0,2]), axis=1)
    voigt = np.stack((result[:,0,0], result[:,1,1], result[:,2,2],
                      result[:,0,1], result[:,1,2], result[:,0,2]), axis=1)
    return voigt, derivative


def _damage_batch(kappa, strength, length, E):
    onset = strength/E
    damage, derivative = np.zeros_like(kappa), np.zeros_like(kappa)
    active = kappa > onset
    remaining = onset/kappa[active]*np.exp(-(kappa[active]-onset)/length[active])
    damage[active] = 1-remaining
    derivative[active] = remaining*(1/kappa[active]+1/length[active])
    return damage, derivative


def _dissipation_batch(kappa, strength, length, material):
    onset = strength/material.E
    result = np.zeros_like(kappa)
    active = kappa > onset
    delta = kappa[active]-onset
    integral = -delta-(kappa[active]+2*length[active])*np.expm1(-delta/length[active])
    # Python max(0., nan) in the scalar oracle chooses zero.
    result[active] = material.E*material.energy_scale*onset/2*np.fmax(0., integral)
    return result


def _concrete(material, e, old, h):
    m = material
    if not np.all(np.isfinite(h)) or np.any(h <= 0):
        return None
    lt = m.Gf/(h*m.ft*m.energy_scale)-m.ft/(2*m.E)
    lc = m.Gc/(h*m.fc*m.energy_scale)-m.fc/(2*m.E)
    kt_old, kc_old = old["kappa_t"], old["kappa_c"]
    invalid = (not np.all(np.isfinite(h)) or np.any(h <= 0) or np.any(lt <= 0) or np.any(lc <= 0)
               or not np.all(np.isfinite(kt_old)) or np.any(kt_old < 0)
               or not np.all(np.isfinite(kc_old)) or np.any(kc_old < 0)
               or kt_old.size and (np.max(np.abs(kt_old)) > 1e40 or np.max(np.abs(kc_old)) > 1e40)
               or np.any(old["characteristic_length_present"] & ~np.isclose(old["characteristic_length"], h, rtol=1e-12, atol=0)))
    if invalid:
        return None
    tensor = np.empty((len(e), 3, 3))
    tensor[:,0,0], tensor[:,1,1], tensor[:,2,2] = e[:,:3].T
    tensor[:,0,1] = tensor[:,1,0] = e[:,3]/2
    tensor[:,1,2] = tensor[:,2,1] = e[:,4]/2
    tensor[:,0,2] = tensor[:,2,0] = e[:,5]/2
    values, directions = np.linalg.eigh(tensor)
    positive_strain, Ppositive = _spectral_positive_batch(values, directions)
    strain_vector = e.copy(); strain_vector[:,3:] *= .5
    negative_strain = strain_vector-positive_strain
    trace = np.sum(e[:,:3], axis=1)
    positive_trace, negative_trace = np.maximum(trace, 0.), np.minimum(trace, 0.)
    identity = np.array([1.,1.,1.,0.,0.,0.])
    positive = m.lam*positive_trace[:,None]*identity+2*m.mu*positive_strain
    negative = m.lam*negative_trace[:,None]*identity+2*m.mu*negative_strain
    Wt = .5*m.lam*positive_trace**2+m.mu*np.sum(np.maximum(values,0.)**2, axis=1)
    Wc = .5*m.lam*negative_trace**2+m.mu*np.sum(np.minimum(values,0.)**2, axis=1)
    kt_trial, kc_trial = np.sqrt(2*Wt/(m.E*m.energy_scale)), np.sqrt(2*Wc/(m.E*m.energy_scale))
    kt, kc = np.maximum(kt_old, kt_trial), np.maximum(kc_old, kc_trial)
    dt, ddt = _damage_batch(kt, m.ft, lt, m.E)
    dc, ddc = _damage_batch(kc, m.fc, lc, m.E)
    stress = (1-dt[:,None])*positive+(1-dc[:,None])*negative
    trace_derivative = np.where(trace > 0, 1., np.where(trace < 0, 0., .5))
    engineering_map = np.diag([1.,1.,1.,.5,.5,.5])
    Dpositive = ((2*m.mu*Ppositive) @ engineering_map
                 + m.lam*trace_derivative[:,None,None]*np.outer(identity,identity))
    tangent = (1-dt[:,None,None])*Dpositive+(1-dc[:,None,None])*(m.C-Dpositive)
    active = (kt_trial > kt_old) & (ddt != 0)
    gradient = positive[active]/(m.E*m.energy_scale*kt_trial[active,None])
    tangent[active] -= positive[active,:,None]*(ddt[active,None]*gradient)[:,None,:]
    active = (kc_trial > kc_old) & (ddc != 0)
    gradient = negative[active]/(m.E*m.energy_scale*kc_trial[active,None])
    tangent[active] -= negative[active,:,None]*(ddc[active,None]*gradient)[:,None,:]
    dissipated = _dissipation_batch(kt,m.ft,lt,m)+_dissipation_batch(kc,m.fc,lc,m)
    old_dissipated = _dissipation_batch(kt_old,m.ft,lt,m)+_dissipation_batch(kc_old,m.fc,lc,m)
    state = dict(kappa_t=kt, kappa_c=kc, tensile_damage=dt, compression_damage=dc, characteristic_length=h.copy())
    outputs = dict(tensile_damage=dt, compression_damage=dc, crack_indicator=(kt > m.ft/m.E).astype(float),
                   crushing_indicator=(kc > m.fc/m.E).astype(float), tensile_energy=Wt, compression_energy=Wc,
                   stored_energy=(1-dt)*Wt+(1-dc)*Wc, damage_dissipation=dissipated,
                   damage_dissipation_increment=np.maximum(0.,dissipated-old_dissipated))
    return BatchMaterialResponse(state, outputs, stress, tangent)


def _j2(material, e, old):
    m = material
    ep, alpha = old["plastic_strain"].copy(), old["equivalent_plastic_strain"].copy()
    if (ep.shape != e.shape or not np.all(np.isfinite(ep))
            or not np.all(np.isfinite(alpha)) or np.any(alpha < 0)
            or ep.size and (np.max(np.abs(ep)) > 1e40 or np.max(np.abs(alpha)) > 1e40)):
        return None
    # Scalar np.linalg.norm on a vector uses its dot product. Keep that
    # association at the admissibility threshold instead of an axis reduction.
    ep_norm = np.sqrt((ep[:,None,:] @ ep[...,None])[:,0,0])
    if np.any(np.abs(np.sum(ep[:,:3],axis=1)) > 1e-10*np.maximum(1.,ep_norm)):
        return None
    trial = (m.C @ (e-ep)[...,None])[...,0]
    s = (m._Pdev @ trial[...,None])[...,0]
    metric = s.copy(); metric[:,3:] *= 2
    q = np.sqrt(np.maximum(0.,1.5*(s[:,None,:] @ metric[...,None])[:,0,0]))
    f = q-(m.fy+m.H*alpha)
    plastic_increment = np.zeros(len(e))
    stress = trial.copy(); tangent = np.array(np.broadcast_to(m.C,(len(e),6,6)),dtype=float,copy=True)
    active = f > 0
    denominator = 3*m.G+m.H
    dp = f[active]/denominator; qa, sa = q[active], s[active]
    plastic_increment[active] = dp
    beta = 1-3*m.G*dp/qa
    stress[active] = trial[active]-sa+beta[:,None]*sa
    ep[active] += (1.5*dp/qa)[:,None]*metric[active]
    alpha[active] += dp
    dq = ((1.5/qa)[:,None]*metric[active]) @ m._Ddev
    dbeta = (-3*m.G*(1/(denominator*qa)-dp/qa**2))[:,None]*dq
    tangent[active] = m._Dvol+beta[:,None,None]*m._Ddev+sa[:,:,None]*dbeta[:,None,:]
    state = dict(plastic_strain=ep, equivalent_plastic_strain=alpha)
    outputs = dict(equivalent_plastic_strain=alpha, equivalent_stress=q-3*m.G*plastic_increment, yield_stress=m.fy+m.H*alpha)
    return BatchMaterialResponse(state, outputs, stress, tangent)


def _uniaxial(material, e, old):
    m = material
    if type(m) is UniaxialElastic:
        return BatchMaterialResponse({}, {}, m.E*e, np.full(len(e),m.E,dtype=float))
    ep, alpha = old["plastic_strain"].copy(), old["equivalent_plastic_strain"].copy()
    if (not np.all(np.isfinite(ep)) or not np.all(np.isfinite(alpha)) or np.any(alpha < 0)
            or ep.size and (np.max(np.abs(ep)) > 1e40 or np.max(np.abs(alpha)) > 1e40)):
        return None
    trial = m.E*(e-ep)
    f = np.abs(trial)-(m.fy+m.H*alpha)
    stress, tangent = trial.copy(), np.full(len(e),m.E,dtype=float)
    active = f > 0
    dg, direction = f[active]/(m.E+m.H), np.sign(trial[active])
    ep[active] += direction*dg
    alpha[active] += dg
    stress[active] = trial[active]-m.E*dg*direction
    tangent[active] = m.E*m.H/(m.E+m.H)
    return BatchMaterialResponse(dict(plastic_strain=ep,equivalent_plastic_strain=alpha),
        dict(equivalent_plastic_strain=alpha,yield_stress=m.fy+m.H*alpha), stress,tangent)


def integrate_batch(material, strains, committed_states=None, characteristic_length=None):
    axial = hasattr(material, "integrate_scalar")
    e = np.asarray(strains,dtype=float)
    if e.ndim != (1 if axial else 2) or not axial and e.shape[1:] != (6,):
        raise ValueError("Bar strain must be finite" if axial else "Solid material strain must be a finite six-component vector")
    if (not builtin_batch_material(material) or not np.all(np.isfinite(e))
            or e.size and np.max(np.abs(e)) > 1e40):
        return _scalar_batch(material,e,committed_states,characteristic_length)
    if type(material) is ViscoConcreteDamage3D:
        return material.integrate_batch(e,committed_states,characteristic_length)
    try:
        old = pack_states(material,committed_states,len(e))
    except (ValueError,TypeError,AttributeError,IndexError,OverflowError):
        return _scalar_batch(material,e,committed_states,characteristic_length)
    if type(material) is ConcreteDamage3D:
        if characteristic_length is None:
            return _scalar_batch(material,e,committed_states,characteristic_length)
        try:
            h = np.ascontiguousarray(np.broadcast_to(np.asarray(characteristic_length,dtype=float),(len(e),)))
        except (ValueError,TypeError,OverflowError):
            return _scalar_batch(material,e,committed_states,characteristic_length)
        response = _concrete(material,e,old,h)
    elif type(material) is J2Steel3D:
        response = _j2(material,e,old)
    elif type(material) is LinearElastic3D:
        response = BatchMaterialResponse({}, {}, (material.C @ e[...,None])[...,0], np.broadcast_to(material.C,(len(e),6,6)).copy())
    else:
        response = _uniaxial(material,e,old)
    if response is None or not np.all(np.isfinite(response.stress)) or not np.all(np.isfinite(response.tangent)):
        return _scalar_batch(material,e,committed_states,characteristic_length)
    return response
