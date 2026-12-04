"""Real desktop worker runs must produce OpenSees buckling factors without native matrices."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
from tests.scratch_paths import workspace_scratch
import unittest

from test_opensees_buckling import ROOT, column_model, euler_factor
from app.solver_worker import SolverWorker


class OpenSeesBucklingWorkerIntegrationTests(unittest.TestCase):
    def run_worker(self, batch):
        data = column_model(segments=12)
        data["grid"] = {"x": [0.0], "y": [0.0], "z": [0.0, 3.0]}
        data["load_combos"] = []
        if batch:
            data["load_cases"].insert(0, {"name": "Reference", "type": "Linear Static",
                                          "loads": [["Compression", 1.0]]})
        with tempfile.TemporaryDirectory(prefix="buckling-worker-", dir=workspace_scratch()) as folder:
            source = Path(folder) / "column.mf"
            source.write_text(json.dumps(data), encoding="utf-8")
            snapshot = source.read_bytes()
            output = Path(folder) / "column_BUCKLING_results.json"
            worker = SolverWorker(str(source), str(output),
                                  "Batch Run" if batch else "Buckling", "BUCKLING")
            completion = []
            worker.signal_finished.connect(lambda success, message: completion.append((success, message)))
            with contextlib.redirect_stdout(io.StringIO()):
                worker.run()
            self.assertEqual(len(completion), 1)
            self.assertTrue(completion[0][0], completion[0][1])
            self.assertEqual(source.read_bytes(), snapshot)
            result = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "SUCCESS")
            self.assertEqual(result["info"]["engine"], "opensees")
            self.assertEqual(result["info"]["case_name"], "BUCKLING")
            self.assertEqual(result["info"]["buckling_force_state"], "reference")
            self.assertIn("53", result["opensees_forces"])
            end_forces = result["opensees_forces"]["53"]["end_forces"]
            self.assertAlmostEqual(end_forces[0], 1.0)
            self.assertAlmostEqual(end_forces[6], -1.0)
            self.assertEqual(result["displacements"], result["buckling_reference_displacements"])
            factors = result["tables"]["buckling_factors"]
            self.assertEqual(len(factors), 2)
            self.assertAlmostEqual(factors[0]["lambda"] / euler_factor(2.0), 1.0, delta=.003)
            self.assertGreater(len(result["buckling_mesh"]["nodes"]), len(data["nodes"]))
            self.assertFalse(list(Path(folder).glob("*STATIC_TEMP*")))
            self.assertFalse(list(Path(folder).glob("*_matrices.json")))
            if batch:
                static = json.loads((Path(folder) / "column_Reference_results.json").read_text(encoding="utf-8"))
                self.assertEqual(static["info"]["engine"], "opensees")

    def test_single_case_worker_runs_real_opensees_buckling(self):
        self.run_worker(False)

    def test_batch_worker_runs_static_and_buckling_without_native_matrix_artifacts(self):
        self.run_worker(True)


if __name__ == "__main__":
    unittest.main()
