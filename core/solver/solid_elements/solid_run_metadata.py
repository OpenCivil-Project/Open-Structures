"""Reproducibility records for solid runs; no arbitrary model/object dumps."""

from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
import json
import os
import tempfile

import numpy as np


def source_hash(path):
    try:
        return sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def mesh_hash(dm):
    digest = sha256()
    for node in dm.nodes:
        digest.update(str((node.get('id'), node['idx'])).encode('utf-8'))
        digest.update(np.asarray(node['coords'], dtype='<f8').tobytes())
        digest.update(str(tuple(node.get('restraints', ()))).encode('utf-8'))
    for element in dm.elements:
        digest.update(str(element['id']).encode('utf-8'))
        digest.update(np.asarray(element['node_indices'], dtype='<i8').tobytes())
        digest.update(np.asarray(element['coords'], dtype='<f8').tobytes())
    return digest.hexdigest()


def plan_metadata(plan, quadrature=None):
    return {'name': plan.name, 'options': asdict(plan.options),
            'steps': len(plan.load_factors), 'load_factors': plan.load_factors.tolist(),
            'geometry': plan.kinematics, 'quadrature': quadrature,
            'requested_saved_geometry': plan.requested_geometry,
            'target_displacement': plan.target_displacement,
            'control_tolerance': plan.control_tolerance,
            'results_saved': plan.results_saved, 'min_saved_states': plan.min_saved_states,
            'max_saved_states': plan.max_saved_states,
            'notes': list(plan.notes)}


def material_parameters(solver):
    parameters = []
    seen = set()
    for obj in solver.elements+[bar for _, bar in solver.bars]:
        material = obj.material
        item = {'model': type(material).__name__}
        item.update({name: float(getattr(material, name)) for name in
            ('E', 'nu', 'fy', 'H', 'ft', 'fc', 'Gf', 'Gc', 'length_scale',
             'residual_stiffness', 'damage_viscosity') if hasattr(material, name)})
        key = json.dumps(item, sort_keys=True)
        if key not in seen:
            parameters.append(item)
            seen.add(key)
    return parameters


def save_run_metadata(path, metadata, result_path):
    from core.solver.solid_elements.solid_result_io import _json_value
    payload = {'schema': {'name': 'opencivil.solid_run', 'version': 1},
               'result_path': os.fspath(result_path), 'metadata': metadata}
    encoded = json.dumps(_json_value(payload), ensure_ascii=False, allow_nan=False,
                         separators=(',', ':'))
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=destination.name+'.', suffix='.tmp',
                                        dir=str(destination.parent))
    try:
        with os.fdopen(handle, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write(encoded+'\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise
    return destination
