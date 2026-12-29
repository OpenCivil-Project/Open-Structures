"""Native staged equilibrium using existing element assemblers and static drivers.

Runtime state is independent of result/model snapshots. Installation references,
support positions and displacements use persistent node/object IDs, never equation
numbers. Removed objects are reinstalled as virgin, stress-free objects.
"""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile

import numpy as np

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.append(_HERE)
from assembler import GlobalAssembler
from data_manager import DataManager
from element_library import (get_link_stiffness_matrix, get_rotation_matrix,
                             get_eccentricity_matrix)
from solver_kernel import LinearSolver, build_imposed_displacements


def validate_native_stage(raw, stage, transition=None, has_prior_nonlinear=False):
    """Fail before running combinations the native formulations cannot represent."""
    np_sec_names = {s['name'] for s in raw.get('sections', []) if s.get('type') == 'nonprismatic'}
    if np_sec_names and any(el.get('sec_name') in np_sec_names for el in raw.get('elements', [])):
        raise ValueError('Native staged analysis does not support nonprismatic frame elements')
    if raw.get('tendons'):
        raise ValueError('Native staged analysis cannot run tendons: the native tendon load generator is disabled')
    if any(load.get('_is_tendon_auto') for load in raw.get('loads', [])):
        raise ValueError('Native staged analysis cannot preserve untagged generated tendon loads')
    if raw.get('_cable_deactivated_segments'):
        raise ValueError('Native staged analysis does not support the cable near-zero-EA tension-only iteration')
    for load in raw.get('loads', []):
        if load.get('type') not in ('nodal', 'ground_displacement', 'member_dist', 'member_point',
                                    'area_uniform', 'area_gravity'):
            raise ValueError(f"Native staged analysis cannot apply load type {load.get('type')!r}; the cable bridge supports joint loads and generated selfweight, not cable_dist assignments")
    area_sections = {s['name']: s for s in raw.get('area_sections', [])}
    materials = {m['name']: m for m in raw.get('materials', [])}
    nodes = {n['id'] for n in raw.get('nodes', [])}
    from shell_element import _UNSUPPORTED
    for area in raw.get('area_elements', []):
        section = area_sections.get(area.get('sec_name'), {})
        if not section:
            raise ValueError(f"Native area {area['id']} references a missing section")
        modeling = str(section.get('modeling_type', 'True FEM (Shell)'))
        if modeling == 'Tributary Area' or modeling.startswith('Code Based'):
            raise ValueError('Staged analysis requires a FEM area section; Tributary Area objects are not solver elements')
        if section.get('type') in _UNSUPPORTED:
            raise ValueError(f"Native staged area section {section['name']} has unsupported type {section['type']}")
        kind = section.get('shell_type', 'Shell - Thin')
        if kind not in ('Shell - Thin', 'Shell - Thick', 'Plate - Thin', 'Plate - Thick', 'Plate Thick', 'Membrane'):
            raise ValueError(f'Native staged analysis cannot represent area law {kind}')
        if len(area.get('node_ids', [])) != 4 or len(set(area['node_ids'])) != 4 or any(n not in nodes for n in area['node_ids']):
            raise ValueError(f"Native staged area {area['id']} requires four distinct existing nodes")
        if section.get('material') not in materials:
            raise ValueError(f"Native staged area section {section['name']} references a missing material")
        if max(float(section.get('membrane_thickness', 0)), float(section.get('bending_thickness', 0))) <= 0:
            raise ValueError(f"Native staged area section {section['name']} requires positive thickness")
    active_link_properties = {link['prop_name'] for link in raw.get('links', [])}
    for prop in raw.get('link_properties', []):
        if prop['name'] in active_link_properties and any(prop.get('is_fixed', [False] * 6)):
            raise ValueError('Native staged links require finite physical stiffness; use supports or exact diaphragm constraints instead of the ordinary fixed-link penalty')
    cable_sections = {s['name']: s for s in raw.get('cable_sections', [])}
    for cable in raw.get('cables', []):
        sec = cable_sections.get(cable.get('sec_name'), {})
        if any(float(sec.get(field, 0.) or 0.) <= 0 for field in ('area', 'I', 'J', 'As')):
            raise ValueError('Native staged cable bridge requires positive physical area, I, J and As; hidden stiffness floors are disabled')
    settings = stage.get('settings', {})
    method = stage.get('method', 'Linear Static')
    geom = settings.get('geom_nonlin', 'None')
    assignments = raw.get('frame_hinges', [])
    assignments = list(assignments.values()) if isinstance(assignments, dict) else assignments
    hinged = {str(a['element_id']) for a in assignments}
    if hinged and method == 'Nonlinear Static' and geom != 'P-Delta':
        raise ValueError('Native staged fiber-hinge history requires P-Delta; material-only stages do not commit hysteresis/failure history in the existing driver')
    if method == 'Nonlinear Static' and geom == 'Large Displacements':
        if raw.get('links') or raw.get('area_elements') or any(n.get('spring_matrix') for n in raw.get('nodes', [])):
            raise ValueError('Native Large Displacements supports frame/cable elements only; links, joint springs and shells are not in its nonlinear residual')
        if settings.get('nl_params', {}).get('formulation', 'Corotational') != 'Corotational':
            raise ValueError('Staged native Large Displacements requires the verified Corotational continuation formulation')
        if raw.get('frame_hinges'):
            raise ValueError('Native Large Displacements does not use fiber hinges in its corotational residual')
        for el in raw.get('elements', []):
            if (any(el.get('off_i', [])) or any(el.get('off_j', [])) or
                    any(el.get('rel_i', [])) or any(el.get('rel_j', [])) or
                    el.get('end_off_i', 0.) * el.get('rz_factor', 0.) or
                    el.get('end_off_j', 0.) * el.get('rz_factor', 0.)):
                raise ValueError('Native Large Displacements does not represent frame releases or rigid offsets in its corotational residual; use P-Delta or the supported OpenSees formulation')
    if has_prior_nonlinear or raw.get('frame_hinges'):
        assignments = raw.get('frame_hinges', [])
        assignments = list(assignments.values()) if isinstance(assignments, dict) else assignments
        hinged = {str(a['element_id']) for a in assignments}
        if hinged:
            for action in (transition or {}).get('actions', []):
                if action.get('op') == 'property' and set(action.get('targets', [])) & {'elements:' + eid for eid in hinged}:
                    changes = {k:v for k,v in action.items() if k not in ('op','targets')}
                    if set(changes) != {'material'} or set(changes.get('material', {})) - {'rho'}:
                        raise ValueError('Native explicit property changes on fiber-hinged elements require a verified constitutive/history transformation; only density may change')
    if has_prior_nonlinear and method == 'Linear Static' and not settings.get('frozen_history', False):
        raise ValueError('A linear stage after a nonlinear stage must explicitly select frozen_history linearization')
    previous_stage = (transition or {}).get('previous_stage')
    previous_history = (transition or {}).get('previous_nonlinear_stage') or previous_stage
    if hinged and method == 'Nonlinear Static' and previous_history and previous_history.get('method') == 'Nonlinear Static':
        _check_hinge_controls(previous_history.get('settings', {}), settings)
    if previous_stage and previous_stage.get('method') == 'Linear Static' and method == 'Nonlinear Static' and geom == 'Large Displacements':
        raise ValueError('Native Linear Static to Large Displacements requires a verified rotation/reference transformation; use P-Delta continuation or begin with Large Displacements')
    if has_prior_nonlinear and method == 'Linear Static' and previous_stage and previous_stage.get('settings', {}).get('geom_nonlin') == 'Large Displacements':
        raise ValueError('Native frozen-history linearization after Large Displacements requires verified local tangent force recovery and is not supported')
    if previous_stage and previous_stage.get('method') == 'Nonlinear Static':
        old_geom = previous_stage.get('settings', {}).get('geom_nonlin', 'None')
        if method == 'Nonlinear Static' and (old_geom == 'Large Displacements') != (geom == 'Large Displacements'):
            raise ValueError('Native staging cannot switch between corotational Large Displacements and small-rotation P-Delta/material-only formulations')
    if method == 'Nonlinear Static' and settings.get('nl_params', {}).get('load_application', 'Full Load') == 'Displacement Control':
        raise ValueError('Native staged analysis currently requires load control; cumulative displacement-control load-factor semantics are not verified')


def _hinge_controls(settings):
    params = settings.get('nl_params', {})
    # Read the numerical driver's precedence/defaults, not GUI defaults. Omitted
    # residual_stiffness means the existing hinge routine's own default (None).
    return {'hinge_snap': bool(params.get('hinge_snap', params.get('sap_hinge_snap', True))),
            'hinge_snap_scope': params.get('hinge_snap_scope', params.get('sap_hinge_snap_scope', 'tension')),
            'residual_stiffness': params.get('residual_stiffness', None)}


def _check_hinge_controls(previous, current):
    a, b = _hinge_controls(previous), _hinge_controls(current)
    if a != b:
        raise ValueError('Native retained fiber-hinge history requires unchanged Hinge Snap, snap scope and residual stiffness settings')


def _jsonable(value):
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _vector(dm, nodal):
    result = np.zeros(dm.total_dofs)
    for node in dm.nodes:
        start = node['idx'] * 6
        result[start:start + 6] = nodal.get(str(node['id']), [0.] * 6)
    return result


def _nodal(dm, vector):
    return {str(n['id']): vector[n['idx'] * 6:n['idx'] * 6 + 6].tolist() for n in dm.nodes}


def _reference_reactions(result, dm, state):
    """Recover actual spring reactions using installation displacement references."""
    U = _vector(dm, result['displacements'])
    resultant = np.zeros(6)
    for node in dm.nodes:
        nid, start = str(node['id']), node['idx'] * 6
        key = 'springs:' + nid
        if key in state['references']:
            ref = np.asarray(state['references'][key][nid])
            force = -node['spring_matrix'] @ (U[start:start+6] - ref)
            for j in range(6):
                if not node['restraints'][j]:
                    result['reactions'][nid][j] = float(force[j])
        reaction = np.asarray(result['reactions'][nid])
        resultant += reaction
        resultant[3:] += np.cross(node['coords'], reaction[:3])
    result['base_reaction'] = dict(zip(('Fx','Fy','Fz','Mx','My','Mz'), resultant.tolist()))


def _components(dm, assembler):
    """Expose the already assembled element stiffness and its persistent identity."""
    for el in dm.elements:
        mats = assembler.spy.data[el['id']]
        t, k = mats['t'], mats['k']
        yield 'elements:' + str(el['id']), el['node_indices'], t.T @ k @ t, (k, t)
    for sh in dm.shells:
        yield 'area_elements:' + str(sh.id), sh.node_indices, sh.k_global, None
    for link in dm.links_1j:
        prop = link['property']
        k = get_link_stiffness_matrix(prop['stiffness'], prop['is_fixed'], num_joints=1)
        yield 'links:' + str(link['id']), [link['node_idx']], k, (k, np.eye(6))
    for link in dm.links_2j:
        prop = link['property']
        k = get_link_stiffness_matrix(prop['stiffness'], prop['is_fixed'], num_joints=2)
        L = np.linalg.norm(link['p2'] - link['p1'])
        rot = get_rotation_matrix(link['p1'], link['p2'], link['beta'])
        t_rot = np.zeros((12, 12))
        for i in range(4):
            t_rot[i*3:i*3+3, i*3:i*3+3] = rot
        t = get_eccentricity_matrix([0., 0., 0.], [-L, 0., 0.]) @ t_rot
        yield 'links:' + str(link['id']), link['node_indices'], t.T @ k @ t, (k, t)
    for node in dm.nodes:
        if node.get('spring_matrix') is not None:
            yield 'springs:' + str(node['id']), [node['idx']], node['spring_matrix'], None


def _indices(indices):
    return np.asarray([6 * idx + j for idx in indices for j in range(6)], dtype=int)


def _new_node_displacements(raw, prior):
    nodal = copy.deepcopy((prior or {}).get('displacements', {}))
    # Defined but previously disconnected user joints retain their last accepted
    # position, or zero for joints with no prior state. Cable interior joints are
    # installed by interpolation along the current endpoint displacement field.
    for cable in raw.get('cables', []):
        count = max(1, int(cable.get('number_of_segments', 1)))
        a = np.asarray(nodal.get(str(cable['n1_id']), [0.] * 6))
        b = np.asarray(nodal.get(str(cable['n2_id']), [0.] * 6))
        for i in range(1, count):
            nid = f"{cable['id']}~CAB{i}"
            if nid not in nodal:
                nodal[nid] = ((1 - i/count) * a + (i/count) * b).tolist()
    return nodal


def _prepare(raw, stage, prior, transition=None):
    raw = copy.deepcopy(raw)
    raw['_staged_exact'] = True
    case = next((c for c in raw.get('load_cases', []) if c['name'] == '__staged__'), None)
    if case is None:
        case = {'name': '__staged__', 'type': stage.get('method', 'Linear Static'),
                'loads': raw.get('_staged_loads', stage.get('loads', [])), **stage.get('settings', {})}
        raw['load_cases'] = [case]
    with tempfile.TemporaryDirectory(prefix='opencivil-stage-model-') as directory:
        path = os.path.join(directory, 'model.mf')
        with open(path, 'w', encoding='utf-8') as fp:
            json.dump(raw, fp)
        dm = DataManager(path)
    dm.process_all('__staged__')
    assembler = GlobalAssembler(dm, exact_releases=True)
    K, P = assembler.assemble_system(exact_diaphragm=True)
    initial = _vector(dm, _new_node_displacements(raw, prior))
    prior_refs = (prior or {}).get('references', {})
    refs, Q = {}, np.zeros(dm.total_dofs)
    components = list(_components(dm, assembler))
    old_springs = {str(n['id']): n.get('spring_matrix') for n in (prior or {}).get('raw', {}).get('nodes', [])}
    for key, node_indices, k, local in components:
        ids = [str(dm.nodes[i]['id']) for i in node_indices]
        # A spring assignment newly added to an already defined node is also an
        # installation; changing its elastic stiffness retains the old reference.
        old = prior_refs.get(key)
        if key.startswith('springs:') and old_springs.get(key.split(':', 1)[1]) is None:
            old = None
        ref = old if old is not None and list(old) == ids else {
            nid: initial[i*6:i*6+6].tolist() for nid, i in zip(ids, node_indices)}
        if not prior:
            ref = {nid: [0.] * 6 for nid in ids}
        refs[key] = copy.deepcopy(ref)
        q = np.concatenate([ref[nid] for nid in ids])
        dofs = _indices(node_indices)
        Q[dofs] += k @ q
    old_nodes = {str(n['id']): n for n in (prior or {}).get('raw', {}).get('nodes', [])}
    old_supports = (prior or {}).get('support_references', {})
    support_refs = {}
    free = dm.node_free_mask_joint() if getattr(dm, 'has_rotated_nodes', False) else np.ones(dm.total_dofs, dtype=bool)
    initial_joint = np.asarray(dm.Q_joint.T @ initial).ravel() if getattr(dm, 'has_rotated_nodes', False) else initial
    prescribed = np.zeros(dm.total_dofs)
    for node in dm.nodes:
        nid, start = str(node['id']), node['idx']*6
        old = old_nodes.get(nid, {})
        saved = old_supports.get(nid, [0.] * 6)
        pos = np.asarray(saved, dtype=float).copy()
        old_restraints = old.get('restraints', [False] * 6)
        for j in range(6):
            if not getattr(dm, 'has_rotated_nodes', False):
                free[start + j] = not node['restraints'][j] and bool(dm.active_dofs[j])
            if node['restraints'][j] and not old_restraints[j]:
                pos[j] = initial_joint[start + j] if prior else 0.
        support_refs[nid] = pos.tolist()
        prescribed[start:start+6] = pos
    for action in (transition or {}).get('actions', []):
        if action.get('op') == 'support' and 'imposed' in action:
            movement = np.asarray(action['imposed'], dtype=float)
            for nid in action['node_ids']:
                key = str(nid)
                start = dm.node_id_to_idx[nid] * 6
                support_refs[key] = (np.asarray(support_refs[key]) + movement).tolist()
                prescribed[start:start+6] += movement
    imposed, _ = build_imposed_displacements(dm, free)
    prescribed += imposed
    T, kept = assembler.T, assembler.kept_dofs
    old_signature = (prior or {}).get('constraint_signature')
    signature = [(name, dm.diaphragm_axis.get(name, 'Z'), sorted(map(str, ids)))
                 for name, ids in sorted(dm.diaphragm_groups.items()) if len(ids) >= 2]
    if T is None:
        offset = np.zeros(dm.total_dofs)
    elif old_signature == signature:
        offset = _vector(dm, (prior or {}).get('constraint_offsets', {}))
    else:
        offset = initial - T @ initial_joint[kept]
    state = {'references': refs, 'support_references': support_refs,
             'constraint_offsets': _nodal(dm, offset), 'constraint_signature': signature,
             'raw': raw, 'method': stage.get('method', 'Linear Static'),
             'settings': copy.deepcopy(stage.get('settings', {}))}
    return dm, assembler, initial, Q, prescribed, offset, state, components


def _linear(raw, stage, prior, transition=None):
    dm, assembler, initial, Q, prescribed, offset, state, components = _prepare(raw, stage, prior, transition)
    solver = LinearSolver(assembler.K, assembler.P, dm, assembler.T, assembler.kept_dofs)
    U, reactions = solver.solve_increment(initial, Q, prescribed, offset)
    result = solver.get_results_dict()
    result = _jsonable(result)
    _reference_reactions(result, dm, state)
    result['element_forces'], result['link_forces'], result['shell_forces'] = {}, {}, {}
    for key, node_indices, k, local in components:
        dofs = _indices(node_indices)
        q = np.concatenate(list(state['references'][key].values()))
        rel = U[dofs] - q
        if key.startswith('elements:'):
            eid = key.split(':', 1)[1]
            # MatrixSpy retains the true reference FEF and immutable stage stiffness.
            el = next(e for e in dm.elements if str(e['id']) == eid)
            mats = assembler.spy.data[el['id']]
            kl, t = local
            f = kl @ (t @ rel) + mats['fef']
            result['element_forces'][eid] = f.tolist()
            mats['f_final'] = f.copy()
            mats['installation_displacements'] = q.copy()
        elif key.startswith('links:'):
            kl, t = local
            result['link_forces'][key.split(':', 1)[1]] = (kl @ (t @ rel)).tolist()
        elif key.startswith('area_elements:'):
            sh = next(s for s in dm.shells if str(s.id) == key.split(':', 1)[1])
            result['shell_forces'][str(sh.id)] = sh.recover(rel)
    state['displacements'] = _nodal(dm, U)
    state['applied_loads'] = _nodal(dm, assembler.P)
    state['internal_forces'] = _nodal(dm, assembler.K @ U - Q)
    state['nonlinear'] = False
    result.update(status='SUCCESS', info={'type': 'Linear Static', 'backend': 'native',
                  'case_name': '__staged__', 'geom_nonlin': 'None', 'stage_equilibrium': True})
    return result, state, _jsonable(assembler.spy.data)


def _remap_end_state(dm, assembler, prior, initial):
    """Remap the existing nonlinear driver's state to the current equation system."""
    from nl_chaining_and_disp_control import CaseEndState
    old = prior.get('case_end_state')
    if old is None:
        return None
    old_ids = prior.get('solver_node_ids', [])
    by_id = {nid: old.node_rot_R.get(i) for i, nid in enumerate(old_ids)}
    node_rot = {n['idx']: by_id[str(n['id'])].copy() for n in dm.nodes
                if by_id.get(str(n['id'])) is not None}
    active = {str(el['id']) for el in dm.elements}
    initial_j = np.asarray(dm.Q_joint.T @ initial).ravel() if getattr(dm, 'has_rotated_nodes', False) else initial
    U_sys = initial_j[assembler.kept_dofs] if assembler.T is not None else initial.copy()
    # Carried nonlinear history belongs to retained elements only. Removing and
    # later activating an element is defined as reinstallation, with virgin history.
    return CaseEndState(U_sys=U_sys.copy(), node_rot_R=node_rot,
                        corot_Rr={k: v.copy() for k, v in old.corot_Rr.items() if k in active},
                        axial_force={k: v for k, v in old.axial_force.items() if k in active},
                        P_final_full=_vector(dm, prior.get('applied_loads', {})),
                        case_name='__staged__', converged=True, formulation=old.formulation,
                        hinge_state={k: copy.deepcopy(v) for k, v in old.hinge_state.items() if k in active})


def _nonlinear(raw, stage, prior, callback, transition=None):
    from nonlinear_engine import run_nonlinear_analysis
    if prior and not prior.get('nonlinear') and stage.get('settings', {}).get('geom_nonlin') == 'Large Displacements':
        raise ValueError('Native Linear Static to Large Displacements requires a verified rotation/reference transformation')
    if prior and prior.get('nonlinear'):
        old_geom = prior.get('settings', {}).get('geom_nonlin', 'None')
        new_geom = stage.get('settings', {}).get('geom_nonlin', 'None')
        if (old_geom == 'Large Displacements') != (new_geom == 'Large Displacements'):
            raise ValueError('Native staging cannot switch between corotational and small-rotation formulations')
    dm, assembler, initial, Q, prescribed, offset, state, components = _prepare(raw, stage, prior, transition)
    old = (prior or {}).get('case_end_state')
    if old is not None and old.hinge_state:
        _check_hinge_controls(prior.get('history_settings', prior.get('settings', {})), stage.get('settings', {}))
        if any(v.get('mat_state') is not None for v in old.hinge_state.values()) and os.environ.get('MF_NO_HYSTERESIS', '0') not in ('','0'):
            raise ValueError('Native retained hysteresis history cannot continue with MF_NO_HYSTERESIS enabled')
        # A law/section change is incompatible until its parameter/history
        # transformation is demonstrated. Elastic properties on other objects
        # can still change without resetting retained hinge memory.
        old_raw = prior['raw']
        old_elements = {str(e['id']): e for e in old_raw.get('elements', [])}
        for el in raw.get('elements', []):
            if str(el['id']) not in old.hinge_state:
                continue
            before = old_elements.get(str(el['id']))
            if before is not None and {k:v for k,v in before.items() if k != 'sec_name'} != {k:v for k,v in el.items() if k != 'sec_name'}:
                raise ValueError(f"Nonlinear history on element {el['id']} is incompatible with assignment changes")
            section = el['sec_name']
            old_sec = next(s for s in old_raw['sections'] if s['name'] == before['sec_name'])
            new_sec = next(s for s in raw['sections'] if s['name'] == section)
            if {k:v for k,v in old_sec.items() if k not in ('name', 'mat_name')} != {k:v for k,v in new_sec.items() if k not in ('name','mat_name')}:
                raise ValueError(f"Nonlinear section-property changes on element {el['id']} require a verified history transformation")
            mat = new_sec['mat_name']
            old_mat = next(m for m in old_raw['materials'] if m['name'] == old_sec['mat_name'])
            new_mat = next(m for m in raw['materials'] if m['name'] == mat)
            if {k:v for k,v in old_mat.items() if k not in ('name','rho')} != {k:v for k,v in new_mat.items() if k not in ('name','rho')}:
                raise ValueError(f"Nonlinear material-property changes on element {el['id']} require a verified history transformation")
    state['displacements'] = _nodal(dm, initial)
    ctx = {'state': state, 'prescribed': _nodal(dm, prescribed),
           'applied_loads': (prior or {}).get('applied_loads', {}),
           'corot_references': (prior or {}).get('corot_references', {})}
    carried = _remap_end_state(dm, assembler, prior, initial) if prior else None
    states = {}
    with tempfile.TemporaryDirectory(prefix='opencivil-stage-nonlinear-') as directory:
        path, out = os.path.join(directory, 'model.mf'), os.path.join(directory, 'stage_results.json')
        with open(path, 'w', encoding='utf-8') as fp:
            json.dump(state['raw'], fp)
        run_nonlinear_analysis(path, out, '__staged__', callback,
                               prior_case_state=carried, case_states_out=states, staged_context=ctx)
        if not os.path.exists(out):
            raise ValueError('Native nonlinear stage did not produce a result')
        with open(out, encoding='utf-8') as fp:
            result = json.load(fp)
        if result.get('status') != 'SUCCESS':
            raise ValueError(f"Native nonlinear stage failed: {result.get('error')}")
        end = states.get('__staged__')
        if end is None or not end.converged or result['info'].get('stopped_at_fiber_failure') or result['info'].get('failed_steps'):
            raise ValueError('Native nonlinear stage did not reach the accepted complete end state')
        with open(out.replace('_results.json', '_matrices.json'), encoding='utf-8') as fp:
            matrices = json.load(fp)
    state['case_end_state'] = end
    state['solver_node_ids'] = end.staged_node_ids
    state['corot_references'] = end.staged_corot_references
    state['displacements'] = result['displacements']
    state['applied_loads'] = _nodal(dm, end.P_final_full)
    state['internal_forces'] = _nodal(dm, end.staged_internal)
    # Sparse tangent is stored as serializable COO triplets, independent of the
    # runtime CaseEndState used by the ordinary continuation driver.
    tangent = end.staged_tangent.tocoo()
    state['tangent'] = {'rows': tangent.row.tolist(), 'cols': tangent.col.tolist(),
                        'data': tangent.data.tolist(), 'shape': list(tangent.shape)}
    state['local_tangents'] = _jsonable(end.staged_local_tangents)
    state['matrices'] = copy.deepcopy(matrices)
    state['element_forces'] = {eid: m['f_final'] for eid, m in matrices.items() if m.get('f_final') is not None}
    del end.staged_tangent
    state['nonlinear'] = True
    state['history_settings'] = copy.deepcopy(stage.get('settings', {}))
    result['element_forces'] = {eid: m['f_final'] for eid, m in matrices.items() if m.get('f_final') is not None}
    result['link_forces'], result['shell_forces'] = {}, {}
    _reference_reactions(result, dm, state)
    U = _vector(dm, result['displacements'])
    for key, indices, k, local in components:
        ref = np.concatenate(list(state['references'][key].values()))
        relative = U[_indices(indices)] - ref
        if key.startswith('links:'):
            kl, t = local
            result['link_forces'][key.split(':', 1)[1]] = (kl @ (t @ relative)).tolist()
        elif key.startswith('area_elements:'):
            sh = next(s for s in dm.shells if str(s.id) == key.split(':', 1)[1])
            result['shell_forces'][str(sh.id)] = sh.recover(relative)
    state['result'] = copy.deepcopy(result)
    U_j = np.asarray(dm.Q_joint.T @ U).ravel() if getattr(dm, 'has_rotated_nodes', False) else U
    state['case_end_state'].U_sys = U_j[assembler.kept_dofs].copy() if assembler.T is not None else U.copy()
    state['case_end_state'].P_final_full = assembler.P.copy()
    for eid, force in result['element_forces'].items():
        state['case_end_state'].axial_force[eid] = float(.5 * (force[6] - force[0]))
    return result, state, matrices


def _frozen_linear(raw, stage, prior, transition=None):
    """Increment about the committed nonlinear tangent, leaving history frozen."""
    from scipy.sparse import coo_matrix
    for family in ('elements', 'links', 'cables', 'area_elements', 'materials', 'sections', 'area_sections', 'link_properties', 'cable_sections'):
        if raw.get(family, []) != prior['raw'].get(family, []):
            raise ValueError('Native frozen-history linearization requires unchanged element topology and properties; support/constraint/load changes are supported')
    dm, assembler, initial, Q, prescribed, offset, state, components = _prepare(raw, stage, prior, transition)
    old_ids = prior['solver_node_ids']
    data = prior['tangent']
    # IDs may retain connectivity while equation numbering changes (e.g. source
    # node ordering); remap both tangent axes through persistent node IDs.
    remap = [dm.node_id_to_idx[next(n['id'] for n in dm.nodes if str(n['id']) == nid)]*6 + j
             for nid in old_ids for j in range(6)]
    K = coo_matrix((data['data'], ([remap[i] for i in data['rows']], [remap[i] for i in data['cols']])), shape=(dm.total_dofs, dm.total_dofs)).tocsc()
    internal = _vector(dm, prior['internal_forces'])
    old_nodes = {str(n['id']): n for n in prior['raw'].get('nodes', [])}
    K = K.tolil()
    for node in dm.nodes:
        nid, start = str(node['id']), node['idx']*6
        old_matrix = old_nodes.get(nid, {}).get('spring_matrix')
        new_matrix = node.get('spring_matrix')
        old_matrix = np.zeros((6,6)) if old_matrix is None else np.asarray(old_matrix)
        new_matrix = np.zeros((6,6)) if new_matrix is None else np.asarray(new_matrix)
        if not np.array_equal(old_matrix, new_matrix):
            old_ref = prior['references'].get('springs:' + nid, {}).get(nid, [0.]*6)
            new_ref = state['references'].get('springs:' + nid, {}).get(nid, [0.]*6)
            internal[start:start+6] += new_matrix @ (initial[start:start+6] - new_ref) - old_matrix @ (initial[start:start+6] - old_ref)
            K[start:start+6,start:start+6] += new_matrix - old_matrix
    K = K.tocsc()
    solver = LinearSolver(K, assembler.P, dm, assembler.T, assembler.kept_dofs)
    U, R = solver.solve_increment(initial, K @ initial - internal, prescribed, offset)
    result = _jsonable(solver.get_results_dict())
    _reference_reactions(result, dm, state)
    result.update(status='SUCCESS', info={'type': 'Linear Static', 'backend': 'native', 'frozen_history': True,
                                         'case_name': '__staged__', 'stage_equilibrium': True})
    state.update(case_end_state=copy.deepcopy(prior['case_end_state']), nonlinear=True,
                 solver_node_ids=old_ids, corot_references=copy.deepcopy(prior['corot_references']),
                 tangent=copy.deepcopy(data), displacements=_nodal(dm, U), applied_loads=_nodal(dm, assembler.P),
                 internal_forces=_nodal(dm, internal + K @ (U - initial)),
                 local_tangents=copy.deepcopy(prior['local_tangents']))
    state['history_settings'] = copy.deepcopy(prior.get('history_settings', prior.get('settings', {})))
    tangent=K.tocoo()
    state['tangent']={'rows':tangent.row.tolist(),'cols':tangent.col.tolist(),'data':tangent.data.tolist(),'shape':list(tangent.shape)}
    if not prior['local_tangents'] and raw.get('elements'):
        raise ValueError('Native frozen-history linearization after Large Displacements is not supported; a verified local tangent force recovery is required')
    result['element_forces'], result['link_forces'], result['shell_forces'] = {}, {}, {}
    matrices = copy.deepcopy(prior['matrices'])
    for el in dm.elements:
        eid = str(el['id'])
        t = np.asarray(matrices[eid]['t'])
        kl = np.asarray(prior['local_tangents'][eid])
        delta = (U - initial)[_indices(el['node_indices'])]
        dfef = assembler.spy.data[el['id']]['fef'] - np.asarray(matrices[eid]['fef'])
        force = np.asarray(prior['element_forces'][eid]) + kl @ (t @ delta) + dfef
        result['element_forces'][eid] = force.tolist()
        matrices[eid]['f_final'] = force.tolist()
        matrices[eid]['fef'] = assembler.spy.data[el['id']]['fef'].tolist()
    for key, indices, k, local in components:
        relative = U[_indices(indices)] - np.concatenate(list(state['references'][key].values()))
        if key.startswith('links:'):
            kl, t = local
            result['link_forces'][key.split(':', 1)[1]] = (kl @ (t @ relative)).tolist()
        elif key.startswith('area_elements:'):
            sh = next(s for s in dm.shells if str(s.id) == key.split(':', 1)[1])
            result['shell_forces'][str(sh.id)] = sh.recover(relative)
    if 'hinge_states' in prior.get('result', {}):
        result['hinge_states'] = copy.deepcopy(prior['result']['hinge_states'])
    result['frozen_history_note'] = 'Forces use the committed tangent with frozen material history.'
    state['matrices'], state['element_forces'] = matrices, copy.deepcopy(result['element_forces'])
    state['result'] = copy.deepcopy(result)
    U_j = np.asarray(dm.Q_joint.T @ U).ravel() if getattr(dm, 'has_rotated_nodes', False) else U
    state['case_end_state'].U_sys = U_j[assembler.kept_dofs].copy() if assembler.T is not None else U.copy()
    state['case_end_state'].P_final_full = assembler.P.copy()
    for eid, force in result['element_forces'].items():
        state['case_end_state'].axial_force[eid] = float(.5 * (force[6] - force[0]))
    return result, state, matrices


def solve_native_stage(snapshot_raw, stage_definition, prior_state=None, transition=None,
                       progress_callback=None):
    validate_native_stage(snapshot_raw, stage_definition, transition,
                          bool((prior_state or {}).get('nonlinear')))
    if progress_callback:
        progress_callback('Restoring native stage equilibrium...', 5)
    if stage_definition.get('method', 'Linear Static') == 'Nonlinear Static':
        return _nonlinear(snapshot_raw, stage_definition, prior_state, progress_callback, transition)
    if (prior_state or {}).get('nonlinear'):
        return _frozen_linear(snapshot_raw, stage_definition, prior_state, transition)
    return _linear(snapshot_raw, stage_definition, prior_state, transition)
