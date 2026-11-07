"""Unchanged editable-beam acceptance, separate from frozen small-step gates.

Mesh once, independently copy virgin data for each run, log every trial, and
compare neutral acceleration against the complete Legacy trace without changing
saved controls, material calibration, models, or frozen reference results.
"""
import argparse
from contextlib import ExitStack, redirect_stdout, redirect_stderr
from copy import deepcopy
from dataclasses import asdict
import gc
import hashlib
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def atomic_json(path, data):
    temporary = path.with_name(path.name+'.writing')
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    os.replace(temporary, path)


def protected_inventory():
    directories = [f'core/solver/{name}' for name in ('linear_static', 'modal', 'RSA', 'LTHA', 'buckling')]
    directories += ['tests/fixtures/solid_performance', 'tests/fixtures/solid_existing_beam.mf']
    files = subprocess.run(['git', 'ls-files', '--', *directories], cwd=ROOT,
                           check=True, capture_output=True, text=True).stdout.splitlines()
    return {name: sha256(ROOT/name) for name in files}


def numeric_payload(value, prefix=''):
    """Native numerical history leaves, without formatting deferred IP dicts."""
    import numpy as np
    from core.solver.solid_elements.result_snapshots import DeferredList, DeferredRecords
    from core.solver.solid_elements.material_batch import MaterialPointData
    if isinstance(value, DeferredList):
        yield prefix, value.array
    elif isinstance(value, DeferredRecords):
        for i, (kind, view, identifier, response) in enumerate(value.entries):
            yield from numeric_payload(response._record_data, f'{prefix}/{i}/{kind}/{identifier}')
    elif isinstance(value, MaterialPointData):
        if getattr(value, '_scalar_records', None) is not None:
            for index in range(len(value.stress)):
                yield from numeric_payload(value.point_state(index), f'{prefix}/{index}/state')
                yield from numeric_payload(value.point_outputs(index), f'{prefix}/{index}/outputs')
        else:
            yield from numeric_payload(value.state, prefix+'/state')
            yield from numeric_payload(value.outputs, prefix+'/outputs')
    elif isinstance(value, dict):
        for key in sorted(value):
            # Bypass SnapshotStep's public materialization.
            yield from numeric_payload(dict.__getitem__(value, key), prefix+'/'+str(key))
    elif isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            yield from numeric_payload(item, prefix+'/'+str(i))
    elif isinstance(value, np.ndarray):
        if value.dtype.kind in 'fiub':
            yield prefix, value
    elif isinstance(value, (float, int, np.floating, np.integer)) and not isinstance(value, bool):
        yield prefix, np.asarray(value)


def write_history(directory, snapshots):
    import numpy as np
    keys = []
    for i, step in enumerate(snapshots):
        arrays = dict(numeric_payload(step))
        np.savez(directory/f'{i}.npz', **arrays)
        keys.append(sorted(arrays))
    return keys


def compare_history(directory, keys, snapshots):
    import numpy as np
    if len(keys) != len(snapshots):
        return {'gate': False, 'reason': 'Accepted-state counts differ'}
    maximum_relative, maximum_absolute, worst = 0., 0., None
    for i, step in enumerate(snapshots):
        actual = dict(numeric_payload(step))
        if sorted(actual) != keys[i]:
            return {'gate': False, 'reason': 'Native accepted-history fields differ', 'state': i}
        with np.load(directory/f'{i}.npz', allow_pickle=False) as expected:
            for key, first in actual.items():
                second = expected[key]
                if (first.shape != second.shape or not np.all(np.isfinite(first)) or
                        not np.all(np.isfinite(second))):
                    return {'gate': False, 'reason': 'Nonfinite or unequal history shapes', 'field': key}
                difference = float(np.linalg.norm(np.asarray(first, dtype=float)-second))
                scale = float(np.linalg.norm(second))
                relative = difference/scale if scale else difference
                if not np.isfinite(relative):
                    return {'gate': False, 'reason': 'Nonfinite comparison norm', 'field': key}
                absolute = float(np.max(np.abs(first-second))) if first.size else 0.
                maximum_absolute = max(maximum_absolute, absolute)
                if relative > maximum_relative:
                    maximum_relative, worst = relative, [i, key]
    return {'gate': maximum_relative <= 1e-9, 'maximum_relative_leaf_difference': maximum_relative,
            'maximum_absolute_difference': maximum_absolute, 'worst_state_field': worst,
            'zero_reference_note': 'Zero-reference leaves use absolute norm <=1e-9.'}


def neutral_settings(recommendation=None, target_displacement=-.01):
    """Apply measured CPU acceleration while retaining every Legacy choice."""
    from core.solver.solid_elements.solid_run_presets import preset_settings
    return preset_settings('Legacy (exact)', target_displacement=target_displacement,
        cpu_threads=preset_settings('Fast', recommendation=recommendation).cpu_threads)


def operational_trace_equivalence(baseline, actual, accepted_history):
    keys=set(baseline['traces'])|set(actual['traces'])
    same_traces={key:key in baseline['traces'] and key in actual['traces'] and
        baseline['traces'][key]==actual['traces'][key] for key in sorted(keys)}
    counter_keys=('newton_iterations','accepted_steps','rejected_attempts')
    def count(row,key):
        value=row.get('effective_metadata',{}).get('counters',{}).get(key,row.get(key))
        return value if type(value) is int and value>=0 else None
    same_operational={key:count(baseline,key) is not None and count(baseline,key)==count(actual,key)
                      for key in counter_keys}
    reason=baseline.get('termination_reason')
    same_operational['termination_reason']=isinstance(reason,str) and reason==actual.get('termination_reason')
    matched=all(same_traces.values()) and all(same_operational.values()) and accepted_history['gate']
    result={'identical_traces':same_traces,'identical_operational_trace':same_operational,
            'accepted_history':accepted_history,'operational_trace_gate':matched,
            'full_target_gate':bool(baseline.get('complete_final_target') and actual.get('complete_final_target') and matched)}
    if not baseline.get('complete_final_target'):
        result['note']='Incomplete Legacy baseline: operational/history comparison is partial; no final-target equivalence claim.'
    return result


def run_terminal_candidates(trial, make_preset, make_settings, recommendation, legacy, fast, robust):
    candidates=[row for row in (fast,robust,legacy) if row['complete_final_target']]
    tuned=False
    def tune():
        nonlocal tuned
        tuned=True
        for viscosity in (1e-4,1e-2):
            row=trial(f'Robust viscosity {viscosity:g} -10mm',make_preset('Robust cracking',
                recommendation=recommendation,damage_viscosity=viscosity,target_displacement=-.01))
            if row['complete_final_target']:
                candidates.append(row)
    if not robust['complete_final_target']:
        tune()
    while candidates:
        candidates.sort(key=lambda row:row['seconds'])
        candidate=candidates.pop(0)
        settings=dict(candidate['settings']); settings['target_displacement']=-.03
        row=trial(candidate['label'].replace('-10mm','-30mm'),make_settings(**settings))
        if row['complete_final_target']:
            return row
        # A preset which completed -10mm can still need viscosity tuning at
        # -30mm. Qualify the remaining viscosities at -10mm before retrying.
        if candidate['settings'].get('preset')=='Robust cracking' and not tuned:
            tune()
    return None


def run_acceptance(model, case, output, recommendation=None):
    import numpy as np
    from core.solver.solid_elements.solid_main_engine import run_mesh_only, run_solid_analysis
    from core.solver.solid_elements.solid_run_control import SolidRunControl
    from core.solver.solid_elements.solid_run_presets import preset_settings
    from core.solver.solid_elements.solid_run_settings import SolidRunSettings
    from core.solver.solid_elements.frame_reinforcement import reinforcement_from_frame_model
    from core.solver.solid_elements.solid_run_metadata import mesh_hash

    original = model.read_bytes()
    raw = json.loads(original.decode('utf-8-sig'))
    source_hash = hashlib.sha256(original).hexdigest()
    protected_before = protected_inventory()
    saved_case = next(item for item in raw['load_cases'] if item['name'] == case)
    material_name = next(item for item in raw['sections'] if item['name'] == raw['elements'][0]['sec_name'])['mat_name']
    source_material = next(item for item in raw['materials'] if item['name'] == material_name)
    if 'concrete' not in str(source_material['type']).lower():
        raise ValueError('This acceptance workload requires the existing concrete beam material')
    concrete = {'model': 'concrete_damage', 'ft': 3e6,
                'fc': source_material['fy'] if source_material.get('fy', 0.) > 0 else 30e6,
                'Gf': 100., 'Gc': 15000.}
    report = {'model': str(model), 'case': case, 'source_sha256': source_hash,
        'saved_case': saved_case, 'mesh_size_m': .15, 'runs': [],
        'material_inputs': {'selected_uniform_material': material_name, 'E': source_material['E'],
            'nu': source_material['nu'], **concrete, 'embedded_rebar_hardening_Pa': 0.,
            'assumption': 'Current solid-dialog default 3D damage inputs, with fc initialized from saved '
                          'material fy. These are not stored frame hysteresis parameters. No Gf/Gc suggestion '
                          'or material calibration was used; section bars retain saved E/fy and H=0.'},
        'historical_override': 'An older benchmark used 1000 nominal steps. This runner does not apply '
                               'that override: Legacy uses the actual saved controls shown above.',
        'recommendation': recommendation or {}, 'timing_note': 'Solve wall time includes independent data '
            'copy, solver/bar creation and final result formatting, excludes the one shared mesh and '
            'metrics report writes. No full IP JSON export is requested.'}
    atomic_json(output, report)
    started = time.perf_counter()
    ok, virgin = run_mesh_only(str(model), case, .15)
    if not ok:
        raise RuntimeError('Acceptance mesh failed')
    report.update(mesh_seconds=time.perf_counter()-started, nodes=len(virgin.nodes),
                  elements=len(virgin.elements), total_dofs=virgin.total_dofs,
                  mesh_sha256=mesh_hash(virgin))
    selected = dict(virgin.materials[material_name])
    selected['solid_material'] = concrete
    for element in virgin.elements:
        element['material'] = selected
    reinforcement = reinforcement_from_frame_model(virgin.raw)
    report['section_bar_definitions'] = len(reinforcement)
    baseline_traces, baseline_keys = None, None
    with tempfile.TemporaryDirectory(prefix='solid_acceptance_', dir=ROOT/'.agent') as temporary:
        history_directory = Path(temporary)

        def trial(label, settings):
            nonlocal baseline_traces, baseline_keys
            print(f'Acceptance BEGIN {label}: {settings.metadata()}', flush=True)
            control = SolidRunControl(callback=lambda message, percent: print(message, flush=True))
            started = time.perf_counter()
            dm = deepcopy(virgin)
            ok, dm, _, _ = run_solid_analysis(str(model), case, .15, existing_dm=dm,
                nonlinear=True, reinforcement=deepcopy(reinforcement), launch_viewer=False,
                settings=settings, run_control=control, source_identity=str(model))
            seconds = time.perf_counter()-started
            result = getattr(dm, 'solid_result', None)
            metadata = getattr(dm, 'solid_run_metadata', {})
            diagnostics = [dict((key, dict.__getitem__(step, key)) for key in step if key not in
                ('displacements', 'reactions', 'external_loads', 'element_results', 'reinforcement_results'))
                for step in control.accepted_snapshots]
            failures = metadata.get('failed_attempts', getattr(getattr(dm, 'solid_solver', None), 'failed_attempts', []))
            traces = {'accepted_targets': [step.get('path_factor', step.get('load_factor')) for step in diagnostics],
                'iterations': [step['iterations'] for step in diagnostics],
                'residual_histories': [step.get('residual_history', []) for step in diagnostics],
                'control_histories': [step.get('control_residual_history', []) for step in diagnostics],
                'rejected_attempts': failures}
            reached = bool(ok and result is not None and result.converged and
                           result.completion == 'complete' and
                           abs(result.control_displacement-settings.target_displacement) <= 1e-9)
            row = {'label': label, 'settings': settings.metadata(), 'complete_final_target': reached,
                'seconds': seconds, 'accepted_steps': len(diagnostics), 'rejected_attempts': len(failures),
                'newton_iterations': control.counters.get('newton_iterations', sum(traces['iterations'])),
                'final_lambda': float(result.load_factor) if result is not None else None,
                'final_control_displacement_m': float(result.control_displacement) if result is not None else None,
                'final_path_factor': float(result.path_factor) if result is not None else None,
                'termination_reason': control.termination_reason, 'error': getattr(dm, 'solid_error', None),
                'diagnostics': diagnostics, 'traces': traces, 'effective_metadata': metadata}
            if label == 'Legacy -10mm':
                baseline_traces = traces
                baseline_keys = write_history(history_directory, control.accepted_snapshots)
            elif label == 'Neutral acceleration -10mm':
                row['neutral_equivalence']=operational_trace_equivalence(report['runs'][0],row,
                    compare_history(history_directory,baseline_keys,control.accepted_snapshots))
            if reached and report['runs'] and report['runs'][0]['complete_final_target'] and settings.target_displacement == -.01:
                reference = report['runs'][0]['final_lambda']
                absolute = abs(row['final_lambda']-reference)
                row['final_lambda_difference_from_legacy'] = {'absolute': absolute,
                    'relative': absolute/abs(reference) if reference else (0. if absolute == 0 else None)}
            report['runs'].append(row)
            report['source_sha256_after'] = sha256(model)
            if report['source_sha256_after'] != source_hash:
                raise AssertionError('Editable model changed during acceptance')
            atomic_json(output, report)
            print(f'Acceptance END {label}: complete={reached}, seconds={seconds:.3f}, '
                  f'accepted={len(diagnostics)}, rejected={len(failures)}, lambda={row["final_lambda"]}', flush=True)
            del control, dm, result
            gc.collect()
            return row

        legacy = trial('Legacy -10mm', preset_settings('Legacy (exact)', target_displacement=-.01))
        fast = trial('Fast -10mm', preset_settings('Fast', recommendation=recommendation, target_displacement=-.01))
        robust = trial('Robust -10mm', preset_settings('Robust cracking', recommendation=recommendation, target_displacement=-.01))
        # The measured JIT gain is confined to SS/four; the paired TL/keast14
        # gate measured a regression. Neutral Legacy retains its TL physics
        # and uses only the measured thread limit with original direct calls.
        trial('Neutral acceleration -10mm', neutral_settings(recommendation))
        terminal=run_terminal_candidates(trial,preset_settings,SolidRunSettings,recommendation,legacy,fast,robust)
        if terminal is not None:
            report['measured_beam_recommendation']={'label':terminal['label'],'settings':terminal['settings'],
                'seconds':terminal['seconds'],'basis':'Fastest complete -10mm candidate which then completed -30mm; failed -30mm trials and viscosity qualifications are recorded.'}
        if 'measured_beam_recommendation' not in report:
            report['measured_beam_recommendation'] = {'status': 'No tested configuration completed -30mm'}
    report['source_sha256_after'] = sha256(model)
    protected_after = protected_inventory()
    report['protected_source_and_fixture_hashes'] = protected_before
    report['protected_source_and_fixture_hashes_unchanged'] = protected_after == protected_before
    if protected_after != protected_before:
        atomic_json(output, report)
        raise AssertionError('Protected solver or frozen fixture changed during acceptance')
    atomic_json(output, report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', type=Path, default=ROOT/'validation/solid_nonlinear/nonlinearstatic.mf')
    parser.add_argument('--case', default='GRAV')
    parser.add_argument('--log', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--recommendation', type=Path)
    args = parser.parse_args()
    recommendation = json.loads(args.recommendation.read_text(encoding='utf-8')) if args.recommendation else None
    with args.log.open('w', encoding='utf-8') as logged, redirect_stdout(logged), redirect_stderr(logged):
        report = run_acceptance(args.model.resolve(), args.case, args.output, recommendation)
    print(f'Acceptance report: {args.output}; log: {args.log}; '
          f'recommendation: {report["measured_beam_recommendation"]}')


if __name__ == '__main__':
    main()
