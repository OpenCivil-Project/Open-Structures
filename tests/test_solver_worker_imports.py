"""Worker startup keeps unrelated solvers cold and preserves dispatch contracts."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from app import solver_worker
from core.solver.linear_static.data_manager import DataManager


class SolverWorkerImportTests(unittest.TestCase):
    def child_json(self, source):
        result = subprocess.run([sys.executable, "-B", "-c", source], cwd=ROOT,
                                capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def test_fresh_worker_import_does_not_load_engines_or_plotting(self):
        result = self.child_json("""
import json, sys
import app.solver_worker
import progress
suffixes = ('main_engine', 'modal_engine', 'rsa_engine', 'ltha_engine',
            'buckling_engine', 'nonlinear_engine')
print(json.dumps({'engines': [name for name in sys.modules if name.endswith(suffixes)],
                  'scipy': 'scipy' in sys.modules, 'matplotlib': 'matplotlib' in sys.modules,
                  'progress': callable(progress.make_callback)}))
""")
        self.assertEqual(result, {"engines": [], "scipy": False,
                                  "matplotlib": False, "progress": True})

    def test_lazy_public_callables_forward_arguments_and_return_values(self):
        targets = (
            ("run_linear_static_analysis", "core.solver.linear_static.main_engine"),
            ("run_modal_analysis", "core.solver.modal.modal_engine"),
            ("RSAEngine", "core.solver.RSA.rsa_engine"),
            ("run_ltha_analysis", "core.solver.LTHA.ltha_engine"),
            ("run_buckling_analysis", "core.solver.buckling.buckling_engine"),
            ("run_nonlinear_analysis", "core.solver.linear_static.nonlinear_engine"),
        )
        args = (object(), object(), "case")
        kwargs = {"progress_callback": object(), "case_states_out": {"prior": object()}}
        for name, module_name in targets:
            with self.subTest(engine=name):
                sentinel = object()
                dispatch = Mock(return_value=sentinel)
                with patch.dict(sys.modules, {module_name: SimpleNamespace(**{name: dispatch})}):
                    self.assertIs(getattr(solver_worker, name)(*args, **kwargs), sentinel)
                dispatch.assert_called_once_with(*args, **kwargs)

    def test_lazy_callable_keeps_solver_exception(self):
        error = ValueError("original solver failure")
        dispatch = Mock(side_effect=error)
        module = SimpleNamespace(run_linear_static_analysis=dispatch)
        with patch.dict(sys.modules, {"core.solver.linear_static.main_engine": module}):
            with self.assertRaises(ValueError) as raised:
                solver_worker.run_linear_static_analysis("input", "output")
        self.assertIs(raised.exception, error)

    def test_worker_reports_preparation_before_cleanup_and_lazy_dispatch(self):
        worker = solver_worker.SolverWorker("input.mf", "output_results.json", "Linear Static", "DEAD")
        events = []
        worker.signal_progress.connect(lambda message, percent: events.append(("progress", message, percent)))
        worker.signal_finished.connect(lambda ok, message: events.append(("finished", ok)))

        def dispatch(*args, **kwargs):
            events.append(("dispatch",))
            self.assertEqual(args, ("input.mf", "output_results.json", "DEAD"))
            self.assertTrue(callable(kwargs["progress_callback"]))
            return True

        with patch.object(solver_worker, "purge_old_project_files", side_effect=lambda _: events.append(("purge",))), \
                patch.object(solver_worker, "run_linear_static_analysis", side_effect=dispatch), \
                contextlib.redirect_stdout(io.StringIO()):
            worker.run()
        self.assertEqual(events, [("progress", "Preparing analysis engine...", 1),
                                  ("purge",), ("dispatch",), ("finished", True)])

    def test_empty_cable_preparation_resets_existing_state_without_import(self):
        dm = object.__new__(DataManager)
        dm.raw = {"cables": []}
        previous = {"stale": object()}
        dm.cable_segments = previous
        dm.cable_solve_results = previous
        dm.cable_meta = previous
        with patch.dict(sys.modules, {"cable_elements": None}):
            dm._parse_cables()
            dm._generate_cable_self_weight()
        for attribute in ("cable_segments", "cable_solve_results", "cable_meta"):
            self.assertEqual(getattr(dm, attribute), {})
            self.assertIsNot(getattr(dm, attribute), previous)
        self.assertIsNot(dm.cable_segments, dm.cable_meta)

    def test_populated_cable_paths_still_call_original_helpers(self):
        dm = object.__new__(DataManager)
        dm.raw = {"cables": [{"id": "existing"}]}
        build = Mock()
        weight = Mock()
        module = SimpleNamespace(build_cable_elements=build,
                                 generate_cable_self_weight_loads=weight)
        with patch.dict(sys.modules, {"cable_elements": module}):
            dm._parse_cables()
            dm.cable_meta = {"existing": object()}
            dm._generate_cable_self_weight()
        build.assert_called_once_with(dm)
        weight.assert_called_once_with(dm)

    def test_frame_example_preparation_does_not_import_catenary_optimization(self):
        result = self.child_json("""
import contextlib, io, json, sys
import app.solver_worker
from core.solver.linear_static.data_manager import DataManager
dm = DataManager('Example_Project/Example_File.mf')
with contextlib.redirect_stdout(io.StringIO()):
    dm.process_all('DEAD')
print(json.dumps({'nodes': len(dm.nodes), 'elements': len(dm.elements),
                  'cables': dm.cable_segments, 'cable_meta': dm.cable_meta,
                  'catenary_imported': 'cable_elements' in sys.modules or 'cable_catenary_solver' in sys.modules,
                  'optimize_imported': 'scipy.optimize' in sys.modules}))
""")
        self.assertEqual(result, {"nodes": 100, "elements": 204, "cables": {},
                                  "cable_meta": {}, "catenary_imported": False,
                                  "optimize_imported": False})

    def test_linear_finalization_only_checks_existing_cable_segments(self):
        from core.solver.linear_static import main_engine
        for has_cables in (False, True):
            with self.subTest(has_cables=has_cables):
                dm = SimpleNamespace(raw={}, nodes=[], elements=[], total_dofs=0,
                                     load_case={"patterns": []}, diaphragm_groups={},
                                     process_all=Mock(),
                                     cable_segments={"cable": ["segment"]} if has_cables else {})
                stiffness = SimpleNamespace(nnz=0, diagonal=lambda: np.array([]))
                assembler = Mock(T=None, kept_dofs=None)
                assembler.assemble_system.return_value = (stiffness, np.array([]))
                solution = Mock(num_free_dofs=0, K_ff_nnz=0, U_full=object())
                solution.solve.return_value = (np.array([]), np.array([]))
                result = {"displacements": {}, "base_reaction": {}}
                solution.get_results_dict.return_value = result
                checker = Mock(return_value=["existing compression warning"])
                module = SimpleNamespace(check_cable_tension_state=checker) if has_cables else None
                messages = []
                log = io.StringIO()
                writer = Mock()
                with patch.object(main_engine, "DataManager", return_value=dm), \
                        patch.object(main_engine, "GlobalAssembler", return_value=assembler), \
                        patch.object(main_engine, "LinearSolver", return_value=solution), \
                        patch.object(main_engine, "ResultWriter", return_value=writer), \
                        patch.dict(sys.modules, {"cable_elements": module}), \
                        contextlib.redirect_stdout(log):
                    ok = main_engine.run_linear_static_analysis(
                        "unused-input", "unused-output_results.json", "DEAD",
                        lambda message, percent: messages.append((message, percent)))
                self.assertTrue(ok, log.getvalue())
                self.assertNotIn("Cable tension-state check skipped", log.getvalue())
                self.assertIs(writer.write_results.call_args.args[0], result)
                if has_cables:
                    checker.assert_called_once_with(dm, solution.U_full)
                    self.assertIn(("  [!] existing compression warning", 78), messages)
                else:
                    checker.assert_not_called()
                    self.assertFalse(any("compression warning" in message for message, _ in messages))


if __name__ == "__main__":
    unittest.main()
