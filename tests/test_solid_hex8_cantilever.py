"""Structured Hex8 cantilever refinement gate; no model writeback."""
from pathlib import Path
import contextlib
import hashlib
import io
import json
import sys
import tempfile
from tests.scratch_paths import workspace_scratch
import time
import unittest
import numpy as np

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
sys.path.insert(0, str(root / 'tests'))
from test_solid_frame_loads import frame_model
from core.solver.solid_elements.hex8_mesher import StructuredHex8Mesher
from core.solver.solid_elements.hex8_solver import NonlinearHex8Solver
from core.solver.solid_elements.solid_data_manager import SolidDataManager
from core.solver.solid_elements.nonlinear_solver import NewtonOptions
from core.solver.solid_elements.linear_backends import solid_thread_limits

class Hex8CantileverTests(unittest.TestCase):
    def test_refinement_converges_without_source_writeback(self):
        length, width, height, force = 3., .2, .3, 200.
        young, poisson = 30e9, .2
        shear = young/(2*(1+poisson))
        area, inertia = width*height, width*height**3/12
        reference = force*length**3/(3*young*inertia)+force*length/(5/6*shear*area)
        rows = []
        with tempfile.TemporaryDirectory(dir=workspace_scratch()) as folder, solid_thread_limits(1):
            source = Path(folder)/'cantilever.mf'
            data = frame_model(p2=(length, 0., 0.))
            data['loads'] = [dict(type='nodal', node_id=2, pattern='D', fz=-force/2)]
            source.write_text(json.dumps(data))
            before = hashlib.sha256(source.read_bytes()).hexdigest()
            for size in (.3, .15, .075):
                started = time.perf_counter()
                dm = SolidDataManager(str(source))
                with contextlib.redirect_stdout(io.StringIO()):
                    dm.process_all('C1')
                    StructuredHex8Mesher(dm, mesh_size=size).mesh_all()
                options = NewtonOptions(store_history=True)
                solver = NonlinearHex8Solver(dm, options=options, reinforcement=[])
                result = solver.solve(load_factors=[1.])
                assert result.converged
                # Work-conjugate mean section displacement uses the same load
                # projection that applies a centroid force to this cap.
                vector = dm.build_load_vector()
                mean_deflection = float(vector @ result.displacements)/force
                error = abs(mean_deflection-reference)/reference
                rows.append(dict(mesh_size=size, elements=len(dm.elements), nodes=len(dm.nodes),
                                 wall_seconds=time.perf_counter()-started,
                                 tip_deflection_m=mean_deflection, relative_reference_error=error,
                                 iterations=[step['iterations'] for step in result.steps]))
                print(json.dumps(rows[-1]), flush=True)
            assert rows[1]['relative_reference_error'] < rows[0]['relative_reference_error']
            assert rows[2]['relative_reference_error'] < rows[1]['relative_reference_error']
            assert rows[2]['relative_reference_error'] < .05
            assert hashlib.sha256(source.read_bytes()).hexdigest() == before

if __name__ == '__main__':
    unittest.main(verbosity=2)
