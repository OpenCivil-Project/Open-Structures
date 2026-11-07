"""Complete accepted diagnostics and saved-state mapping without history loading."""

import numpy as np


_PAYLOAD_KEYS = frozenset(('displacements', 'reactions', 'element_results',
    'reinforcement_results', 'external_loads', 'phase_node_indices', 'phase_values'))


def accepted_diagnostics(dm, steps=None, supplied=None):
    """Merge complete case/current diagnostics without reading snapshot payloads.

    An incomplete run may only have finalized predecessor cases. Its observer
    retains all accepted current states independently of sparse export samples.
    """
    diagnostics, known = [], set()

    def add(rows, case_name=None):
        for step in rows or ():
            record = {key: step[key] for key in step if key not in _PAYLOAD_KEYS}
            if case_name is not None:
                record['case_name'] = case_name
            identity = (record.get('case_name'), record.get('path_factor'),
                record.get('control_displacement'),
                record.get('lambda', record.get('load_multiplier', record.get('load_factor'))))
            if identity not in known:
                diagnostics.append(record)
                known.add(identity)

    metadata = getattr(dm, 'solid_run_metadata', {}) or {}
    add(supplied)
    cases = metadata.get('case_diagnostics', []) or getattr(dm, 'solid_case_results', [])
    for case in cases:
        add(case.get('steps', case.get('step_diagnostics', ())), case.get('name'))
    solver = getattr(dm, 'solid_solver', None)
    control = getattr(solver, 'run_control', None)
    add(getattr(control, 'accepted_snapshots', ()))
    result = getattr(dm, 'solid_result', None)
    add(getattr(result, 'steps', ()))
    add(steps)
    return diagnostics


def curve_points(diagnostics, ordinate='lambda'):
    x, y, source = [], [], []
    for index, step in enumerate(diagnostics):
        displacement = step.get('control_displacement')
        value = step.get('lambda', step.get('load_multiplier', step.get('load_factor'))) if ordinate == 'lambda' else step.get('reaction_projection', step.get('control_reaction'))
        if displacement is not None and value is not None and np.isfinite(displacement) and np.isfinite(value):
            x.append(float(displacement)); y.append(float(value)); source.append(index)
    return np.asarray(x), np.asarray(y), np.asarray(source, dtype=int)


def snapshot_diagnostic_indices(diagnostics, usable):
    mapped = []
    for number, step in usable:
        same_case = [index for index, candidate in enumerate(diagnostics)
                     if candidate.get('case_name') == step.get('case_name')]
        pool = same_case or list(range(len(diagnostics)))
        if not pool:
            mapped.append(None)
            continue
        def distance(index):
            candidate = diagnostics[index]
            if step.get('path_factor') is not None and candidate.get('path_factor') is not None:
                return abs(float(step['path_factor'])-float(candidate['path_factor']))
            if step.get('control_displacement') is not None and candidate.get('control_displacement') is not None:
                return abs(float(step['control_displacement'])-float(candidate['control_displacement']))
            return abs(index-number)
        mapped.append(min(pool, key=lambda index: (distance(index), index)))
    return mapped


def nearest_saved_state(diagnostic_index, mapped_indices):
    available = [(index, value) for index, value in enumerate(mapped_indices) if value is not None]
    return min(available, key=lambda row: (abs(row[1]-diagnostic_index), row[0]))[0] if available else None


def case_boundaries(diagnostics):
    return [index for index in range(1, len(diagnostics))
            if diagnostics[index].get('case_name') != diagnostics[index-1].get('case_name')]
