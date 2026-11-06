"""Execute the committed native RC compatibility example and check exact work.

The example prescribes a homogeneous axial field at every node. It is a
constitutive/perfect-bond patch, with nu=0 declared explicitly; it is not a
structural experiment or a calibrated reinforced-concrete strength prediction.
"""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from numpy.testing import assert_allclose

from core.solver.solid_elements.solid_main_engine import run_solid_analysis


EXAMPLE = (Path(__file__).resolve().parents[1] / "validation" /
           "solid_nonlinear" / "rc_tension_patch.mf")


class NativeRcTensionExampleTests(unittest.TestCase):
    def test_native_file_runs_without_meshing_and_matches_analytical_work(self):
        # The same example must parse through the desktop's ordinary model
        # loader as well as the solid runner. Supply its production legacy
        # import alias only within this check; no frame analysis is run.
        from core.model import StructuralModel
        from core.solver.linear_static import element_library
        desktop_model = StructuralModel()
        with patch.dict("sys.modules", {"element_library": element_library}):
            with contextlib.redirect_stdout(io.StringIO()):
                desktop_model.load_from_file(str(EXAMPLE))
        self.assertEqual(len(desktop_model.nodes), 27)
        self.assertEqual(desktop_model.saved_unit_system, "N, m, C")
        self.assertEqual(desktop_model.grid.x_grids, [0, .1, .2])
        self.assertEqual(desktop_model.grid.y_grids, [0, .1, .2])
        self.assertEqual(desktop_model.grid.z_grids, [0, .1, .2])
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "rc_tension_patch_results.json"
            with patch("core.solver.solid_elements.solid_main_engine._mesh_frame_model") as mesh:
                with contextlib.redirect_stdout(io.StringIO()) as log:
                    success, dm, records, displacement = run_solid_analysis(
                        str(EXAMPLE), case_name="RC_TENSION_PATCH", result_path=output)
                self.assertTrue(success, log.getvalue())
                mesh.assert_not_called()
            self.assertEqual(len(dm.elements), 6)
            self.assertEqual(len(dm.nodes), 27)
            self.assertTrue(dm.solid_result.converged)
            self.assertEqual(len(records), 6)
            self.assertEqual(len(dm.solid_result.steps), 5)
            assert_allclose([s["load_factor"] for s in dm.solid_result.steps],
                            [.01, .025, .1, .5, 1], atol=0)

            # Independent constants and scalar envelopes. No constitutive
            # implementation is called when calculating these references.
            side, final_strain, volume = .2, .004, .2**3
            Ec, ft, Gf = 30e9, 3e6, 100.
            Es, fy, H, bar_area, bar_length = 200e9, 400e6, 2e9, 1e-4, .2
            # Every tetrahedron has volume cube_volume/6, so the declared
            # reference characteristic length (6*V_tet)^(1/3) equals side.
            softening_length = Gf/(side*ft) - ft/(2*Ec)
            coords = np.array([node["coords"] for node in dm.nodes])
            virtual_unit_strain = np.zeros((len(coords), 3))
            virtual_unit_strain[:, 0] = coords[:, 0]
            virtual_unit_strain = virtual_unit_strain.ravel()
            top = np.isclose(coords[:, 0], side)
            bottom = np.isclose(coords[:, 0], 0.)
            internal = ~(top | bottom)

            for step in dm.solid_result.steps:
                epsilon = final_strain * step["load_factor"]
                if epsilon <= ft/Ec:
                    sigma_c = Ec * epsilon
                    expected_damage = 0.
                else:
                    sigma_c = ft * np.exp(-(epsilon-ft/Ec)/softening_length)
                    expected_damage = 1-sigma_c/(Ec*epsilon)
                if epsilon <= fy/Es:
                    sigma_s, plastic_strain = Es*epsilon, 0.
                else:
                    plastic_strain = (Es*epsilon-fy)/(Es+H)
                    sigma_s = fy+H*plastic_strain

                u = np.asarray(step["displacements"])
                reactions = np.asarray(step["reactions"]).reshape(-1, 3)
                expected_u = np.zeros_like(coords)
                expected_u[:, 0] = epsilon*coords[:, 0]
                assert_allclose(u.reshape(-1, 3), expected_u, atol=1e-13)
                expected_work_conjugate = sigma_c*volume + sigma_s*bar_area*bar_length
                work_conjugate = reactions.ravel() @ virtual_unit_strain
                self.assertAlmostEqual(work_conjugate/expected_work_conjugate, 1., places=9)

                # Uniform stress and constant axial bar stress give balanced
                # boundary forces in this particular patch. Internal axial
                # actuation would invalidate the end-force interpretation.
                expected_end_force = sigma_c*side**2 + sigma_s*bar_area
                self.assertAlmostEqual(reactions[top, 0].sum()/expected_end_force, 1., places=9)
                self.assertAlmostEqual(reactions[bottom, 0].sum()/expected_end_force, -1., places=9)
                assert_allclose(reactions[internal, 0], 0., atol=1e-6)
                assert_allclose(reactions.sum(axis=0), 0., atol=1e-6)
                self.assertLessEqual(step["residual_norm"], step["force_tolerance"])
                for record in step["element_results"]:
                    self.assertAlmostEqual(record["volume"], volume/6, places=14)
                    self.assertAlmostEqual(record["characteristic_length"], side, places=13)
                    for point in record["integration_points"]:
                        assert_allclose(point["strain"], [epsilon, 0, 0, 0, 0, 0], atol=1e-13)
                        assert_allclose(point["stress"], [sigma_c, 0, 0, 0, 0, 0], atol=.05)
                        self.assertAlmostEqual(point["tensile_damage"], expected_damage, places=10)
                        self.assertEqual(point["compression_damage"], 0.)
                steel_length = sum(bar["length"] for bar in step["reinforcement_results"])
                self.assertAlmostEqual(steel_length, bar_length, places=13)
                for bar in step["reinforcement_results"]:
                    for point in bar["integration_points"]:
                        self.assertAlmostEqual(point["strain"], epsilon, places=12)
                        self.assertAlmostEqual(point["stress"]/sigma_s, 1., places=11)
                        self.assertAlmostEqual(point["state"]["equivalent_plastic_strain"],
                                               plastic_strain, places=12)

            self.assertAlmostEqual(float(np.max(displacement[0::3])), .0008, places=14)
            saved = json.loads(output.read_text(encoding="utf-8"))
            assert_allclose(saved["U_full"], displacement, atol=0)
            self.assertEqual(len(saved["stress_results"]), 6)
            self.assertEqual(len(saved["steps"]), 5)
            self.assertEqual(saved["convergence"]["metadata"]["concrete_formulation"],
                             "spectral_strain_energy_split")
            self.assertEqual(sum(len(s["integration_points"]) for s in saved["stress_results"]), 24)


if __name__ == "__main__":
    unittest.main()
