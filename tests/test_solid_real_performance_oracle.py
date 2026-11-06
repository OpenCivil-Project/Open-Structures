"""Opt-in actual editable-beam original-vs-selected solver equivalence.

Set OPENCIVIL_SOLID_REAL_PERFORMANCE_ORACLE=1 to run the two-step real-mesh
test; default unit-test discovery avoids repeatedly running this larger case.
"""

import gzip
import hashlib
import json
import os
import unittest

import numpy as np

from solid_performance_support import FIXTURE_DIR, ORIGINAL_REVISION, ROOT
from solid_performance_real_support import REAL_SOURCE, solve_real_snapshot
from test_solid_performance_oracle import assert_norm_close, assert_record_close


@unittest.skipUnless(os.environ.get("OPENCIVIL_SOLID_REAL_PERFORMANCE_ORACLE") == "1",
                     "explicit actual-mesh performance equivalence run")
class ActualMeshedBeamPerformanceOracleTests(unittest.TestCase):
    def test_selected_two_small_steps_match_original_counts_states_and_results(self):
        payload = json.loads(gzip.decompress((FIXTURE_DIR/"real_beam_original.json.gz").read_bytes()))
        provenance, expected = payload["provenance"], payload["result"]
        self.assertEqual(provenance["original_revision"], ORIGINAL_REVISION)
        self.assertEqual(hashlib.sha256(REAL_SOURCE.read_bytes()).hexdigest(), provenance["source_sha256"])
        self.assertEqual(hashlib.sha256((FIXTURE_DIR/"real_beam_mesh.npz").read_bytes()).hexdigest(),
                         provenance["mesh_snapshot_sha256"])
        # The immutable-original recording already executed this complete run.
        # Verify the selected solver against its frozen output without rerunning
        # the expensive original analysis merely to consume the fixture.
        for original in (False,):
            with self.subTest(original=original):
                solver, result = solve_real_snapshot(original=original)
                self.assertEqual([step["iterations"] for step in result.steps],
                                 [step["iterations"] for step in expected["steps"]])
                self.assertEqual(solver.failed_attempts, expected["failed_attempts"])
                self.assertEqual(len(result.steps), len(expected["steps"]))
                self.assertEqual(result.converged, expected["converged"])
                metrics={}
                for field in ("displacements", "reactions", "external_loads", "load_factor"):
                    a,b=np.asarray(getattr(result,field)),np.asarray(expected[field])
                    scale=float(np.linalg.norm(b)); difference=float(np.linalg.norm(a-b))
                    metrics[field]=difference/scale if scale else difference
                print("Actual beam original-relative norm differences: "+json.dumps(metrics),flush=True)
                # Keep numerical diagnostics local when the checkout supplies
                # its private agent directory; fixture/schema data stays fixed.
                if (ROOT/".agent").is_dir():
                    np.savez_compressed(ROOT/".agent"/"solid_performance_real_selected.npz",
                        displacements=result.displacements,reactions=result.reactions,
                        external_loads=result.external_loads,load_factor=result.load_factor,
                        iterations=np.array([step["iterations"] for step in result.steps]))
                for field in ("displacements", "reactions", "external_loads", "load_factor"):
                    with self.subTest(field=field):
                        assert_norm_close(self, getattr(result, field), expected[field], 1e-9)
                assert_record_close(self, result.element_results, expected["element_results"], 1e-9)
                assert_record_close(self, result.reinforcement_results, expected["reinforcement_results"], 1e-9)


if __name__ == "__main__":
    unittest.main()
