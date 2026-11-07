"""Logged incremental solid-assembly benchmarks; never writes models or frozen fixtures."""
from pathlib import Path
import argparse
import contextlib
import cProfile
import gc
import hashlib
import io
import json
import pstats
import statistics
from types import SimpleNamespace
import sys
import time
import numpy as np
import scipy

root = next(parent for parent in Path(__file__).resolve().parents if (parent / 'core/solver/solid_elements').is_dir() and (parent / 'tests').is_dir())
sys.path.insert(0, str(root / 'tests'))
sys.path.insert(0, str(root / 'validation/solid_nonlinear'))
from benchmark_solver_performance import synthetic_mesh
import solid_performance_real_support as real
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver
from core.solver.solid_elements.batch_assembler import BatchedSolidEvaluator
from core.solver.solid_elements import batch_assembler
from core.solver.solid_elements.solid_run_control import SolidRunControl
from core.solver.solid_elements.linear_backends import solid_thread_limits
from core.solver.solid_elements.linear_backends import native_openblas_providers
from scipy.sparse.linalg import splu

from core.solver.solid_elements import assembly_acceleration as module
ParallelSolidRunControl = SolidRunControl

def equivalent(a, b):
    ak, af, ar, ab = a
    bk, bf, br, bb = b
    np.testing.assert_array_equal(ak.indices, bk.indices)
    np.testing.assert_array_equal(ak.indptr, bk.indptr)
    metrics = {}
    for label, left, right in (('stiffness', ak.data, bk.data), ('force', af, bf)):
        error = np.linalg.norm(left-right)
        scale = np.linalg.norm(right)
        metrics[label] = float(error/scale if scale else error)
        assert metrics[label] <= 1e-10
    assert len(ar) == len(br) and len(ab) == len(bb)
    # Compare all native point arrays without formatting point dictionaries or
    # paying a NumPy-testing dispatch for every small element/field leaf.
    for left_collection, right_collection in ((ar, br), (ab, bb)):
        for field in ('state', 'outputs'):
            groups = {}
            for left, right in zip(left_collection, right_collection):
                values_a = getattr(left._state_source, field)
                values_b = getattr(right._state_source, field)
                assert set(values_a) == set(values_b)
                layout = tuple((key, values_a[key].shape[1:], values_a[key].dtype.str)
                               for key in sorted(values_a))
                first, second = groups.setdefault(layout, ([], []))
                first.append(values_a)
                second.append(values_b)
            for layout, (first, second) in groups.items():
                for key, _, _ in layout:
                    np.testing.assert_array_equal(np.concatenate([row[key] for row in first]),
                                                  np.concatenate([row[key] for row in second]))
    return metrics

def profile(solver, u, tag, output_dir):
    # Warm immutable geometry/history caches before measuring numerical work.
    cold_started = time.perf_counter()
    solver.assemble(u)
    cold_seconds = time.perf_counter()-cold_started
    observer = SolidRunControl(callback=lambda *args: None)
    profiler = cProfile.Profile()
    with observer.activate():
        profiler.enable()
        baseline = solver.assemble(u)
        profiler.disable()
    profiler.dump_stats(str(output_dir / (tag+'.prof')))
    stream = io.StringIO()
    stats = pstats.Stats(profiler, stream=stream).sort_stats('cumulative')
    stats.print_stats(35)
    (output_dir / (tag+'.profile.txt')).write_text(stream.getvalue())
    interesting = {name: {'calls': row[1], 'own_seconds': row[2], 'cumulative_seconds': row[3]}
                   for (_, _, name), row in stats.stats.items()
                   if name in ('_green_matrices', '_bars', '_elements', 'integrate_batch', 'assemble')}
    return baseline, {'profile_paths': [str(output_dir / (tag+'.prof')), str(output_dir / (tag+'.profile.txt'))], 'cache_state': 'warm', 'cold_first_assembly_seconds': cold_seconds,
                      'exclusive_wall_seconds': observer.timings, 'functions': interesting}

def run_mesh(dm, u, setup, label, args):
    report = {'elements': len(dm.elements), 'nodes': len(dm.nodes), 'configurations': {}}
    for geometric, quadrature in ((False, 'four'), (True, 'keast14')):
        config = ('tl' if geometric else 'small')+'_'+quadrature
        print('Preparing', label, config, flush=True)
        solver = (real.make_real_solver(dm, setup, geometric, quadrature) if setup else
                  NonlinearSolidSolver(dm, quadrature=quadrature, geometric_nonlinearity=geometric,
                                       reinforcement=[]))
        started = time.perf_counter()
        baseline, profile_report = profile(solver, u, args.output.stem+'_'+label+'_'+config, args.output.parent)
        row = {'profile': profile_report, 'profile_assembly_seconds': time.perf_counter()-started,
               'bars': len(solver.bars), 'timings': {}}
        print(json.dumps({'profile': label+'_'+config, **row}, indent=2), flush=True)
        if not args.profile_only:
            paths = [(1, False), (2, False), (4, False)]
            if args.jit:
                paths += [(1, True), (2, True), (4, True)]
            for workers, use_numba in paths:
                observer = ParallelSolidRunControl(callback=lambda *args: None)
                module.configure_assembly(solver, SimpleNamespace(assembly_workers=workers, use_numba=use_numba), observer)
                cold_started = time.perf_counter()
                with observer.activate():
                    actual = solver.assemble(u)
                first_seconds = time.perf_counter()-cold_started
                norms = equivalent(actual, baseline)
                del actual
                samples = []
                for repeat in range(args.repeats):
                    gc.collect()
                    started = time.perf_counter()
                    with observer.activate():
                        assembled = solver.assemble(u)
                    samples.append(time.perf_counter()-started)
                    del assembled
                median = statistics.median(samples)
                path = f'workers{workers}'+('_jit' if use_numba else '_numpy')
                row['timings'][path] = {'samples_seconds': samples, 'median_seconds': median,
                    'first_assembly_including_optional_compilation_seconds': first_seconds,
                    'effective_assembly': dict(solver.solid_assembly_metadata),
                    'milliseconds_per_element': 1000*median/len(solver.elements),
                    'relative_norm_differences': norms}
                print(label, config, path, samples, flush=True)
            serial = row['timings']['workers1_numpy']['median_seconds']
            for result in row['timings'].values():
                result['incremental_speedup_over_current_serial_batching'] = serial/result['median_seconds']
        report['configurations'][config] = row
        del baseline, solver
        gc.collect()
    return report

def benchmark_cpu_threads(dm, setup, arrays, repeats, progress=None):
    """Current serial batching plus virgin constrained SuperLU, scoped counts."""
    results = {}
    baseline_matrix, baseline_solutions = None, None
    providers = native_openblas_providers()
    original_counts = [provider.get_threads() for provider in providers]
    cpu_report = dict(configuration='fresh actual 0.15m beam; small strain/four; serial current batching; virgin tangent; raw SuperLU',
        rhs='actual initial displacement-control residual=0 and physical reference load; control c is not a force RHS',
        outer_counts=original_counts, runs=results,
        agreement_gates={'relative_matrix': 1e-10, 'relative_solution': 1e-9},
        extra_residual_note='The original benchmark incorrectly added a 1e-9 absolute direct-RHS residual gate. '
                            'The unchanged raw Legacy baseline failed it with 1.10159e-8 and backward error 2.20358e-19. '
                            'It remains a reported failed diagnostic; requested matrix/solution/trace gates are unchanged.')
    solver = real.make_real_solver(dm, setup, False, 'four')
    module.configure_assembly(solver, SimpleNamespace(assembly_workers=1, use_numba=False))
    free = solver._free_mask(solver._boundary_values(None))
    reference = arrays['reference_load'][free]
    rhs = np.column_stack((np.zeros_like(reference), reference))
    for choice in (1, 2, 4, 'all'):
        with solid_thread_limits(choice, log=lambda text: print(text, flush=True)) as limits:
            zero = np.zeros(solver.total_dofs)
            solver.assemble(zero)
            assembly_samples, factorization_samples, combined_samples = [], [], []
            for repetition in range(repeats):
                gc.collect()
                started = time.perf_counter()
                stiffness, force, responses, bars = solver.assemble(zero)
                assembly_seconds = time.perf_counter()-started
                constrained = solver._free_tangent(stiffness, free)
                started = time.perf_counter()
                factorization = splu(constrained)
                factorization_seconds = time.perf_counter()-started
                solutions = factorization.solve(rhs)
                if baseline_matrix is None:
                    baseline_matrix, baseline_solutions = constrained.copy(), solutions.copy()
                relative_matrix = float(np.linalg.norm(constrained.data-baseline_matrix.data)/np.linalg.norm(baseline_matrix.data))
                relative_solution = float(np.linalg.norm(solutions-baseline_solutions)/np.linalg.norm(baseline_solutions))
                true_residual = float(np.linalg.norm(constrained @ solutions-rhs)/np.linalg.norm(rhs))
                backward_error = float(np.linalg.norm(constrained @ solutions-rhs)/(
                    np.linalg.norm(constrained.data)*np.linalg.norm(solutions)+np.linalg.norm(rhs)))
                print('CPU metric', choice, repetition, json.dumps(dict(relative_matrix=relative_matrix,
                      relative_solution=relative_solution, true_residual=true_residual,
                      normwise_backward_error=backward_error)), flush=True)
                assert relative_matrix <= 1e-10
                assert relative_solution <= 1e-9
                assembly_samples.append(assembly_seconds)
                factorization_samples.append(factorization_seconds)
                combined_samples.append(assembly_seconds+factorization_seconds)
                del factorization, stiffness, force, responses, bars, constrained, solutions
            results[str(choice)] = dict(limits=limits, assembly_samples_seconds=assembly_samples,
                factorization_samples_seconds=factorization_samples, combined_samples_seconds=combined_samples,
                assembly_median_seconds=statistics.median(assembly_samples),
                factorization_median_seconds=statistics.median(factorization_samples),
                combined_median_seconds=statistics.median(combined_samples),
                relative_matrix_difference=relative_matrix, relative_solution_difference=relative_solution,
                true_residual=true_residual, normwise_backward_error=backward_error,
                extra_absolute_residual_diagnostic={'threshold': 1e-9, 'passed': true_residual <= 1e-9})
            print('CPU threads', choice, json.dumps(results[str(choice)]), flush=True)
        restored = [provider.get_threads() for provider in providers]
        assert restored == original_counts
        results[str(choice)]['restored_counts'] = restored
        if progress is not None:
            progress(cpu_report)
    cpu_report['fastest_measured_count'] = min(results, key=lambda key:results[key]['combined_median_seconds'])
    return cpu_report


def paired_mesh(dm, setup, u, destination):
    report = {'scope': 'Five interleaved samples on an untouched virgin solver with independent evaluator caches',
              'elements': len(dm.elements), 'configurations': {}}
    for geometric, quadrature in ((False, 'four'), (True, 'keast14')):
        key = ('tl' if geometric else 'small')+'_'+quadrature
        solver = real.make_real_solver(dm, setup, geometric, quadrature)
        solvers = {path: solver for path in ('serial', 'jit')}
        observers = {path: SolidRunControl(callback=lambda *args: None) for path in solvers}
        evaluators, assembly_metadata = {}, {}
        warm = {}
        for path, solver in solvers.items():
            module.configure_assembly(solver, SimpleNamespace(assembly_workers=1, use_numba=path == 'jit'), observers[path])
            evaluators[path] = solver._batch_evaluator
            assembly_metadata[path] = dict(solver.solid_assembly_metadata)
            started = time.perf_counter()
            with observers[path].activate():
                solver.assemble(u)
                warm[path] = solver.assemble(u)
            print('Paired warm', key, path, time.perf_counter()-started, flush=True)
        norms = equivalent(warm['jit'], warm['serial'])
        assert solvers['jit'].solid_assembly_metadata['effective_numba']
        del warm
        row = {'relative_norm_differences': norms, 'pairs': [],
               'assembly_metadata': assembly_metadata}
        report['configurations'][key] = row
        for repetition in range(5):
            order = ('serial', 'jit') if repetition % 2 == 0 else ('jit', 'serial')
            pair = {'order': list(order), 'samples_seconds': {}}
            for path in order:
                gc.collect()
                solver._batch_evaluator = evaluators[path]
                started = time.perf_counter()
                with observers[path].activate():
                    assembled = solvers[path].assemble(u)
                pair['samples_seconds'][path] = time.perf_counter()-started
                del assembled
            pair['incremental_speedup'] = pair['samples_seconds']['serial']/pair['samples_seconds']['jit']
            row['pairs'].append(pair)
            destination.write_text(json.dumps(report, indent=2)+'\n')
            print('Paired sample', key, repetition, json.dumps(pair), flush=True)
        row['median_seconds'] = {path: statistics.median(pair['samples_seconds'][path] for pair in row['pairs']) for path in solvers}
        row['milliseconds_per_element'] = {path: 1000*median/len(dm.elements) for path, median in row['median_seconds'].items()}
        row['incremental_speedup_ratio_of_medians'] = row['median_seconds']['serial']/row['median_seconds']['jit']
        row['median_paired_speedup'] = statistics.median(pair['incremental_speedup'] for pair in row['pairs'])
        row['jit_improves_measured_median'] = row['median_seconds']['jit'] < row['median_seconds']['serial']
        print('Paired completed', key, json.dumps({name: value for name, value in row.items() if name != 'pairs'}), flush=True)
        destination.write_text(json.dumps(report, indent=2)+'\n')
        assert all(state is None for element in solver.elements for state in element.committed_states)
        assert all(state is None for _, bar in solver.bars for state in bar.committed_states)
        del solvers, observers, evaluators, solver
        gc.collect()
    return report

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--synthetic', action='store_true')
    parser.add_argument('--real', action='store_true')
    parser.add_argument('--profile-only', action='store_true')
    parser.add_argument('--jit', action='store_true')
    parser.add_argument('--cpu-threads', action='store_true')
    parser.add_argument('--cpu-only', action='store_true')
    parser.add_argument('--model', type=Path, default=root / 'validation/solid_nonlinear/nonlinearstatic.mf')
    parser.add_argument('--log', type=Path)
    parser.add_argument('--paired', action='store_true')
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--output', type=Path, default=root / 'validation/solid_nonlinear/solid_acceleration_benchmark.json')
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error('--repeats must be positive')
    if args.cpu_only and not (args.real and args.cpu_threads):
        parser.error('--cpu-only requires --real and --cpu-threads')
    if args.paired and not args.real:
        parser.error('--paired requires --real')
    if not (args.synthetic or args.real):
        parser.error('Choose --synthetic and/or --real')
    args.output = args.output.resolve()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.model = args.model.resolve()
    args.log = (args.log or args.output.with_suffix('.log')).resolve()
    args.log.parent.mkdir(parents=True, exist_ok=True)
    with args.log.open('w', encoding='utf-8') as stream:
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            try:
                execute(args)
            except BaseException:
                import traceback
                traceback.print_exc()
                stream.flush()
                raise
    print('Wrote', args.output, 'and', args.log)

def execute(args):
    report = {'python': sys.version, 'numpy': np.__version__, 'scipy': scipy.__version__,
              'timing_basis': 'incremental speedup over current serial batched assembly, BLAS1',
              'model_writeback': False,
              'material_workload': 'Benchmark helper adopts continuum concrete_damage with ft=3MPa, fc=30MPa, Gf=100N/m, Gc=15000N/m; geometry, E/nu, supports, loads and embedded reinforcement come from the unchanged model.'}
    with solid_thread_limits(1, log=lambda message: print(message, flush=True)) as limits:
        report['blas'] = limits
        if args.synthetic:
            dm, u = synthetic_mesh(5000)
            report['synthetic'] = run_mesh(dm, u, None, 'synthetic4998', args)
            args.output.write_text(json.dumps(report, indent=2)+'\n')
            del dm, u
            gc.collect()
        if args.real:
            real.REAL_SOURCE = args.model
            before = hashlib.sha256(real.REAL_SOURCE.read_bytes()).hexdigest()
            dm, setup, arrays = real.meshed_real_beam(.15)
            report['source'] = str(real.REAL_SOURCE)
            report['source_sha256'] = before
            report['mesh_seconds'] = setup['mesh_seconds']
            coords = np.array([node['coords'] for node in dm.nodes])
            gradient = np.array([[1.7e-4, 2e-5, -3e-5], [1e-5, -8e-5, 2e-5], [4e-5, 1e-5, 1.1e-4]])
            u = np.zeros(dm.total_dofs)
            u[:len(coords)*3] = (coords @ gradient.T).ravel()
            if not args.cpu_only:
                report['real'] = run_mesh(dm, u, setup, 'real015', args)
                args.output.write_text(json.dumps(report, indent=2)+'\n')
            if args.paired:
                report['paired'] = paired_mesh(dm, setup, u, args.output.with_suffix('.paired.json'))
                args.output.write_text(json.dumps(report, indent=2)+'\n')
            if args.cpu_threads:
                def preserve_cpu_progress(cpu_report):
                    report['cpu_threads'] = cpu_report
                    args.output.write_text(json.dumps(report, indent=2)+'\n')
                report['cpu_threads'] = benchmark_cpu_threads(dm, setup, arrays, args.repeats, preserve_cpu_progress)
            assert hashlib.sha256(real.REAL_SOURCE.read_bytes()).hexdigest() == before
    report['source_unchanged'] = True if args.real else None
    args.output.write_text(json.dumps(report, indent=2)+'\n')
    print('Wrote', args.output, flush=True)

if __name__ == '__main__':
    main()
