"""Logged structured Hex8 gate on an unchanged editable frame model.

This runner always selects small-strain Hex8 B-bar/eight-point quadrature.
The result timings include full accepted-state sampling/export/reload and must
not be compared directly with the Tet acceptance runner's solve-only timings.
"""
import argparse
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def atomic_json(path, data):
    temporary = path.with_name(path.name+'.writing')
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    os.replace(temporary, path)


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument('--model', type=Path, required=True)
    result.add_argument('--case', default='GRAV')
    result.add_argument('--mesh-size', type=float, default=.15, help='Maximum structured cell size in m')
    result.add_argument('--targets', type=float, nargs='+', default=[-.01], help='Absolute control displacement targets in m')
    result.add_argument('--mode', choices=('legacy', 'adaptive', 'robust'), default='legacy')
    result.add_argument('--viscosity', type=float, help='Explicit damage viscosity, normalized pseudo-time units')
    result.add_argument('--cpu-threads', choices=('auto', '1', '2', '4', 'all'), default='1')
    result.add_argument('--convergence-criterion', choices=('legacy', 'force'),
                        default=None, help='Explicit Custom criterion; force/control tolerances stay saved')
    result.add_argument('--log', type=Path, required=True)
    result.add_argument('--output', type=Path, required=True)
    result.add_argument('--concurrent-work', action='store_true',
                        help='Label wall timings as concurrent and noncomparative')
    result.add_argument('--stop-file', type=Path, help='Existing file requests Stop between attempts')
    return result


def apply_convergence_choice(choices, args):
    """Record only an explicit criterion; old hand-built namespaces stay valid."""
    criterion = getattr(args, 'convergence_criterion', None)
    if criterion is not None:
        choices['convergence_criterion'] = criterion


def completion_gate(row, diagnostic, path_factor, target_tolerance, control_tolerance):
    """Require the exact target and physical equilibrium, including final export."""
    reasons = []
    if not row['converged'] or row['termination_reason'] != 'complete':
        reasons.append('Solver did not complete')
    if not row['snapshot_json_roundtrip']:
        reasons.append('Result JSON did not roundtrip')
    q = row['control_displacement']
    target_error = None if q is None else abs(q-row['target'])
    if target_error is None or not math.isfinite(target_error) or target_error > target_tolerance:
        reasons.append('Actual control displacement did not reach the exact target')
    if path_factor != 1.:
        reasons.append('Actual path did not reach one')
    residual, force_tolerance = diagnostic.get('residual_norm'), diagnostic.get('force_tolerance')
    control_residual = diagnostic.get('control_residual')
    if (residual is None or force_tolerance is None or not math.isfinite(residual)
            or not math.isfinite(force_tolerance) or force_tolerance <= 0 or residual > force_tolerance):
        reasons.append('Mandatory physical force equilibrium did not pass')
    if (control_residual is None or not math.isfinite(control_residual)
            or abs(control_residual) > control_tolerance):
        reasons.append('Mandatory control equilibrium did not pass')
    return dict(gate=not reasons, gate_failures=reasons, target_error=target_error,
        target_tolerance=target_tolerance, final_force_tolerance=force_tolerance,
        final_control_residual=control_residual, final_control_tolerance=control_tolerance,
        path_factor=path_factor)


def check_snapshot_roundtrip(row, result, destination, load_result,
                             incomplete_reload_limit_bytes=128 * 1024**2):
    """Reload successes and small partials; preserve large partials without a pass claim."""
    row['snapshot_json_roundtrip_attempted'] = False
    try:
        row['result_json_exists'] = destination.is_file()
        row['result_json_bytes'] = destination.stat().st_size if row['result_json_exists'] else None
    except OSError:
        row['result_json_exists'] = None
        row['result_json_bytes'] = None
    if (not row['converged'] and row['result_json_bytes'] is not None
            and row['result_json_bytes'] > incomplete_reload_limit_bytes):
        row['snapshot_json_roundtrip'] = False
        row['snapshot_json_roundtrip_not_attempted_reason'] = (
            'Large incomplete run: full accepted-state JSON is preserved; whole-history reload was not attempted.')
        return
    row['snapshot_json_roundtrip_attempted'] = True
    success = row['converged']
    import numpy as np
    try:
        restored = load_result(destination)
        if result is not None:
            np.testing.assert_array_equal(restored['U_full'], result.displacements)
        if not all(element['element_type'] == 'Hex8 B-bar' and len(element['node_indices']) == 8
                   for element in restored['elements']):
            raise AssertionError('Hex8 snapshot connectivity did not roundtrip')
        if not all(len(record.get('integration_points', [])) == 8 for record in restored['stress_results']):
            raise AssertionError('Hex8 eight-point material histories did not roundtrip')
        if restored['analysis']['converged'] != success:
            raise AssertionError('Result completion does not match solver completion')
        if (restored['analysis']['material_models'] != ['concrete_damage']
                or restored['analysis']['nonlinearity'] != 'material'):
            raise AssertionError('Result material classification differs from the consumed concrete damage law')
        row.update(snapshot_json_roundtrip=True)
    except Exception as exc:
        row['export_or_reload_error'] = f'{type(exc).__name__}: {exc}'
        traceback.print_exc()


def run(args):
    import numpy as np
    from core.solver.solid_elements.solid_data_manager import SolidDataManager
    from core.solver.solid_elements.hex8_mesher import StructuredHex8Mesher
    from core.solver.solid_elements.solid_run_settings import SolidRunSettings
    from core.solver.solid_elements.solid_run_control import SolidRunControl
    from core.solver.solid_elements.solid_main_engine import run_solid_analysis
    from core.solver.solid_elements.solid_result_io import load_result
    from core.solver.solid_elements.solid_terminal_control import terminal_control_tolerance
    from core.solver.solid_elements.frame_case import plan_solid_case
    from core.solver.solid_elements.frame_reinforcement import (
        continuum_material_definition, frame_reinforcement_definitions)

    source = args.model.resolve()
    original = source.read_bytes()
    digest = hashlib.sha256(original).hexdigest()
    started = time.perf_counter()
    dm = SolidDataManager(str(source))
    dm.process_all(args.case)
    StructuredHex8Mesher(dm, mesh_size=args.mesh_size).mesh_all()
    saved_plan = plan_solid_case(dm, args.case)
    materials = []
    frames = {frame['id']: frame for frame in dm.raw['elements']}
    sections = {section['name']: section for section in dm.raw['sections']}
    raw_materials = {material['name']: material for material in dm.raw['materials']}
    for element in dm.elements:
        section = sections[frames[element['source_member_id']]['sec_name']]
        raw_material = raw_materials[section['mat_name']]
        definition = continuum_material_definition(raw_material, model='concrete_damage',
            parameters={'ft': 3e6, 'Gf': 100., 'Gc': 15000.})
        element['material'] = {**element['material'], **definition}
        if definition not in materials:
            materials.append(definition)
    reinforcement = frame_reinforcement_definitions(dm, steel_hardening=0.)
    threads = int(args.cpu_threads) if args.cpu_threads.isdigit() else args.cpu_threads
    choices = dict(preset='Custom Hex8 small-strain', element_type='Hex8 B-bar',
        geometric_nonlinearity=False, quadrature='eight', cpu_threads=threads)
    if args.mode != 'legacy':
        choices.update(stepping_method='adaptive', steps=100, initial_fraction=.01,
            maximum_fraction=.05, minimum_step=1e-4, target_iterations=6, step_growth=1.5)
    if args.mode == 'robust':
        choices.update(damage_viscosity=1e-3, onset_limiting=True, onset_fraction=.001,
            onset_steps=5, newton_method='modified', newton_refresh_interval=3,
            line_search_scheme='cubic', line_search=True, secant_fallback=True)
    if args.viscosity is not None:
        choices['damage_viscosity'] = args.viscosity
    apply_convergence_choice(choices, args)
    report = dict(source=str(source), source_sha256=digest, source_unchanged=True,
        mesh_size=args.mesh_size, mesh_seconds=time.perf_counter()-started,
        nodes=len(dm.nodes), elements=len(dm.elements), total_dofs=dm.total_dofs,
        element_type='Hex8 B-bar', geometry='small_strain', quadrature='eight',
        case_name=args.case, saved_steps=len(saved_plan.load_factors),
        saved_target=saved_plan.target_displacement, saved_geometry=saved_plan.kinematics,
        historical_1000_step_override='Not applied; saved controls used unless the mode explicitly overrides steps.',
        material_inputs=materials, embedded_hardening=0.,
        embedded_materials=[json.loads(item) for item in sorted({json.dumps(bar['material'], sort_keys=True)
                                                              for bar in reinforcement})],
        choices=choices, runs=[], comparison_limit='Full JSON I/O included; different discretization/physics. Incomplete baselines cannot support a final-target comparison.')
    report['timing_context'] = ('Concurrent numerical work; wall times are noncomparative.'
                                if args.concurrent_work else 'No concurrent-work flag supplied.')
    atomic_json(args.output, report)
    print('Hex8 configured inputs', json.dumps({key: report[key] for key in
        ('nodes', 'elements', 'mesh_seconds', 'saved_steps', 'saved_target', 'material_inputs', 'choices')}), flush=True)
    virgin = dm
    for index, target in enumerate(args.targets):
        dm = deepcopy(virgin)
        settings = SolidRunSettings(**choices, target_displacement=target)
        control = SolidRunControl()
        def callback(message, percent):
            print(message, flush=True)
            if args.stop_file is not None and args.stop_file.exists():
                control.request_stop()
        control.callback = callback
        destination = args.output.with_name(args.output.stem+f'_{index+1}_{target*1000:g}mm_results.json')
        started = time.perf_counter()
        run_error = None
        try:
            success, dm, _, _ = run_solid_analysis(source, args.case, args.mesh_size,
                existing_dm=dm, nonlinear=True, reinforcement=deepcopy(reinforcement),
                result_path=destination, settings=settings, run_control=control)
        except Exception as exc:
            success = False
            run_error = f'{type(exc).__name__}: {exc}'
            traceback.print_exc()
        result = getattr(dm, 'solid_result', None)
        accepted = control.accepted_snapshots
        row = dict(target=target, settings=asdict(settings), converged=success,
            accepted_steps=len(accepted),
            rejected_attempts=control.counters['rejected_attempts'],
            newton_iterations=control.counters['newton_iterations'],
            iterations=[step['iterations'] for step in accepted],
            load_factor=None if result is None else result.load_factor,
            control_displacement=None if result is None else result.control_displacement,
            final_residual=accepted[-1]['residual_norm'] if accepted else None,
            error=run_error or getattr(dm, 'solid_error', None), termination_reason=control.termination_reason,
            metadata=getattr(dm, 'solid_run_metadata', {}), result_json=str(destination),
            snapshot_json_roundtrip=False, gate=False)
        check_snapshot_roundtrip(row, result, destination, load_result)
        row['wall_seconds'] = time.perf_counter()-started
        metadata = row['metadata']
        cases = metadata.get('case_diagnostics', [])
        diagnostics = cases[-1].get('steps', []) if cases else []
        diagnostic = diagnostics[-1] if diagnostics else {}
        effective = metadata.get('effective_settings', [])
        saved_control_tolerance = effective[-1]['control_tolerance'] if effective else 1e-6
        target_tolerance = terminal_control_tolerance(saved_control_tolerance, target, target)
        actual_control_tolerance = (accepted[-1].get('terminal_control_tolerance', saved_control_tolerance)
                                    if accepted else saved_control_tolerance)
        row.update(completion_gate(row, diagnostic, None if result is None else result.path_factor,
                                   target_tolerance, actual_control_tolerance))
        report['runs'].append(row)
        report['source_unchanged'] = source.read_bytes() == original
        atomic_json(args.output, report)
        if not report['source_unchanged']:
            raise AssertionError('Editable model bytes changed')
        print('Hex8 run outcome', json.dumps({key: value for key, value in row.items()
              if key not in ('settings', 'metadata', 'iterations')}), flush=True)
    return 0 if all(row['gate'] for row in report['runs']) else 1


def main(argv=None):
    args = parser().parse_args(argv)
    if args.mesh_size <= 0:
        parser().error('--mesh-size must be positive')
    source = args.model.resolve()
    artifacts = [args.log.resolve(), args.output.resolve(),
                 args.output.with_name(args.output.name+'.writing').resolve()]
    results = [args.output.with_name(args.output.stem+f'_{index+1}_{target*1000:g}mm_results.json').resolve()
               for index, target in enumerate(args.targets)]
    artifacts += results+[path.with_suffix('.run.json') for path in results]
    if source in artifacts or len(set(artifacts)) != len(artifacts):
        parser().error('Log, summary, and result paths must differ from each other and the editable model')
    for path in (args.log, args.output):
        path.parent.mkdir(parents=True, exist_ok=True)
    with args.log.open('w', encoding='utf-8', buffering=1) as log:
        with redirect_stdout(log), redirect_stderr(log):
            try:
                return run(args)
            except Exception:
                traceback.print_exc()
                return 1


if __name__ == '__main__':
    raise SystemExit(main())
