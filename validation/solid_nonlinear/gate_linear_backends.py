"""Real-beam full-run agreement gates for optional solid linear backends.

Uses the frozen 0.6 m beam mesh and its explicitly overridden TWO small steps
to -1e-5 m. This is not the saved-case/-10 mm acceptance benchmark. It never
writes models or frozen fixtures, and reports direct fallbacks separately.
"""
from copy import deepcopy
import argparse
from contextlib import ExitStack, redirect_stdout, redirect_stderr
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'tests'))


def numbers(value):
    import numpy as np
    if isinstance(value, dict):
        return [number for key in sorted(value) for number in numbers(value[key])]
    if isinstance(value, (list, tuple, np.ndarray)):
        return [number for item in value for number in numbers(item)]
    if isinstance(value, (int, float, np.integer, np.floating)):
        return [float(value)]
    return []


def relative_difference(actual, expected):
    import numpy as np
    first, second = np.asarray(numbers(actual)), np.asarray(numbers(expected))
    if first.shape != second.shape or not np.all(np.isfinite(first)) or not np.all(np.isfinite(second)):
        return float('inf')
    difference, scale = float(np.linalg.norm(first-second)), float(np.linalg.norm(second))
    return difference/scale if scale else (0. if difference == 0 else float('inf'))


def run_gate(log=print):
    from core.solver.solid_elements import linear_backends as backends
    from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver, NewtonOptions
    from solid_performance_real_support import load_real_mesh
    dm, setup, arrays = load_real_mesh()
    source = ROOT/setup['source']
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    mesh_hash = hashlib.sha256((ROOT/'tests/fixtures/solid_performance/real_beam_mesh.npz').read_bytes()).hexdigest()
    report = {'workload': 'Frozen real 0.6 m beam; TWO explicit steps [.5,1]; target -1e-5 m; '
                         'not the saved1000-step or -10mm acceptance run.',
              'source_sha256': before, 'mesh_fixture_sha256': mesh_hash,
              'runs': [], 'timing_note': 'Informational gate wall time includes solver/bar construction; not a speedup benchmark.'}
    registry = backends.BackendValidationRegistry()
    baseline = None
    fields_to_check = ('displacements', 'reactions', 'external_loads', 'load_factor',
                       'path_factor', 'control_displacement', 'element_results', 'reinforcement_results')
    with backends.solid_thread_limits(1, log=log) as threads:
        report['threads'] = threads
        for method, ordering in (('legacy', False), ('scipy', False), ('scipy', True),
                                ('pardiso', False), ('cholmod', False), ('gmres', False),
                                ('cg', False), ('minres', False)):
            label = method+('_cached_ordering' if ordering else '')
            events, selected = [], None
            if method != 'legacy':
                candidate = backends.select_backend(method, validation_mode=True,
                    cached_ordering=ordering, log=events.append)
                if candidate.name != method:
                    report['runs'].append({'requested_backend': label, 'status': 'unavailable',
                        'selected_backend': candidate.name, 'events': events,
                        'note': 'Optional adapter not available; its actual backend gate was not run.'})
                    candidate.cleanup()
                    continue
                selected = backends.FallbackBackend(candidate)
            log(f'Backend agreement gate beginning {label}')
            started = time.perf_counter()
            row = {'requested_backend': label, 'status': 'incomplete'}
            solver = None
            try:
                solver = NonlinearSolidSolver(dm, quadrature='keast14',
                    options=NewtonOptions(**setup['options']), reinforcement=deepcopy(setup['reinforcement']),
                    geometric_nonlinearity=True, linear_backend=selected)
                result = solver.solve_displacement_control(arrays['reference_load'], arrays['control_vector'],
                    setup['target_displacement'], load_factors=setup['load_factors'],
                    control_tolerance=setup['control_tolerance'])
                values = {field: getattr(result, field) for field in fields_to_check}
                traces = {'iterations': [step['iterations'] for step in result.steps],
                    'targets': [step['path_factor'] for step in result.steps],
                    'rejections': solver.failed_attempts,
                    'residual_histories': [step['residual_history'] for step in result.steps],
                    'control_histories': [step['control_residual_history'] for step in result.steps]}
                if method == 'legacy':
                    baseline = values, traces
                if baseline is None or not result.converged:
                    row['note'] = 'No complete final-target baseline; comparison unavailable.'
                    row['solution_gate'] = False
                else:
                    differences = {field: relative_difference(value, baseline[0][field]) for field, value in values.items()}
                    row.update(status='complete', complete=True, relative_field_differences=differences,
                        solution_gate=all(value <= 1e-9 for value in differences.values()),
                        identical_iterations=traces['iterations'] == baseline[1]['iterations'],
                        identical_targets=traces['targets'] == baseline[1]['targets'],
                        identical_rejections=traces['rejections'] == baseline[1]['rejections'],
                        identical_residual_histories=traces['residual_histories'] == baseline[1]['residual_histories'],
                        identical_control_histories=traces['control_histories'] == baseline[1]['control_histories'],
                        residual_history_relative_difference=relative_difference(
                            traces['residual_histories'], baseline[1]['residual_histories']),
                        iterations=traces['iterations'], accepted_steps=len(result.steps),
                        rejected_attempts=len(solver.failed_attempts), final_lambda=result.load_factor)
                    row['exact_trace_gate'] = all(row[key] for key in ('identical_iterations', 'identical_targets',
                        'identical_rejections', 'identical_residual_histories', 'identical_control_histories'))
                    if selected is not None and row['solution_gate']:
                        effective = selected.metadata()['effective_backend']
                        if effective == method:
                            for field, value in values.items():
                                registry.record(method, numbers(value), numbers(baseline[0][field]),
                                    source_sha256=before, mesh_sha256=mesh_hash, real_beam=True,
                                    complete=True, effective_backend=effective)
                            row['environment_validation_gate'] = registry.validated(method, before, mesh_hash)
                        else:
                            row['environment_validation_gate'] = False
                            row['note'] = 'Fallback-only/mixed run validates recovery, not the requested backend for Auto selection.'
            except Exception as failure:
                row.update(status='incomplete', complete=False, solution_gate=False, error=str(failure),
                           accepted_steps=len(solver.result.steps) if solver is not None and solver.result is not None else 0)
            finally:
                if selected is not None:
                    row['backend_metadata'] = selected.metadata()
                    try:
                        selected.cleanup()
                    except Exception as failure:
                        row.update(status='backend_error', complete=False, solution_gate=False, error=str(failure))
                row['seconds'] = time.perf_counter()-started
                row['events'] = events
                report['runs'].append(row)
            log(f'Backend gate {label}: {row["status"]}; agreement {row.get("solution_gate", False)}; '
                f'effective {row.get("backend_metadata", {}).get("effective_backend", method)}; '
                f'{row["seconds"]:.3f}s')
    report['source_sha256_after'] = hashlib.sha256(source.read_bytes()).hexdigest()
    if report['source_sha256_after'] != before:
        raise AssertionError('Protected real-beam source changed during backend gates')
    report['gate_passed'] = all(row.get('solution_gate', False) for row in report['runs'] if row['status'] != 'unavailable')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--log', type=Path)
    args = parser.parse_args()
    with ExitStack() as stack:
        if args.log:
            logged = stack.enter_context(args.log.open('w', encoding='utf-8'))
            stack.enter_context(redirect_stdout(logged))
            stack.enter_context(redirect_stderr(logged))
        report = run_gate()
        if args.output:
            args.output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
    print(f'Backend gate passed: {report["gate_passed"]}; output {args.output}; log {args.log}')
    return 0 if report['gate_passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
