"""Reference-only force correction and source-unit/provenance regression checks."""
import copy
import json
import math
from pathlib import Path
import tempfile
import unittest

import numpy as np

from core import metrics
from core.reference_curve import (
    FORCE_UNITS, LENGTH_UNITS, curve_raw, make_reference_curve,
    read_peer_reference_metadata, sanitize_loaded_curves,
)


class ReferenceForceCorrectionTests(unittest.TestCase):
    def curve(self, **kwargs):
        options = dict(p_delta_label="Feff provided", axial_load_N=2176000., Lmeas_m=.5)
        options.update(kwargs)
        return make_reference_curve("Test", [-5., 0., 5.], [-400., 0., 360.], "mm", "kN", **options)

    def test_signed_displacement_and_raw_source_preserved(self):
        off, on = self.curve(), self.curve(feff_to_fh=True)
        np.testing.assert_allclose(on["y"], [-378240., 0., 338240.])
        self.assertEqual(on["raw_x"], off["raw_x"])
        self.assertEqual(on["raw_y"], off["raw_y"])
        self.assertEqual(on["x"], off["x"])

    def test_equivalent_physical_curves_in_every_supported_unit(self):
        x_m, y_N = np.array([-.005, 0., .005]), np.array([-400000., 0., 360000.])
        expected = self.curve(feff_to_fh=True)
        for xu, x_factor in LENGTH_UNITS.items():
            for yu, y_factor in FORCE_UNITS.items():
                with self.subTest(xu=xu, yu=yu):
                    curve = make_reference_curve("Test", x_m / x_factor, y_N / y_factor, xu, yu,
                                                 p_delta_label="Feff provided", axial_load_N=2176000.,
                                                 Lmeas_m=.5, feff_to_fh=True)
                    np.testing.assert_allclose(curve["x"], expected["x"], atol=1e-15)
                    np.testing.assert_allclose(curve["y"], expected["y"], atol=1e-9)

    def test_correction_follows_existing_sign_and_scale_transforms(self):
        curve = self.curve(feff_to_fh=True, flip_x=True, flip_y=True, scale_x=2., scale_y=.5)
        np.testing.assert_allclose(curve["x"], [.01, 0., -.01])
        np.testing.assert_allclose(curve["y"], [156480., 0., -136480.])

    def test_toggle_roundtrip_does_not_compound_correction(self):
        on = self.curve(feff_to_fh=True, flip_x=True, scale_x=2.)
        raw = curve_raw(on)
        off = make_reference_curve("Test", *raw, p_delta_label=on["p_delta_label"],
                                   axial_load_N=on["axial_load_N"], Lmeas_m=on["Lmeas_m"])
        again = make_reference_curve("Test", *curve_raw(off), p_delta_label=on["p_delta_label"],
                                     axial_load_N=on["axial_load_N"], Lmeas_m=on["Lmeas_m"], feff_to_fh=True)
        self.assertEqual(again["x"], on["x"])
        self.assertEqual(again["y"], on["y"])
        np.testing.assert_allclose(off["y"], [-400000., 0., 360000.])

    def test_rawless_corrected_legacy_curve_reverses_correction(self):
        on = self.curve(feff_to_fh=True, flip_x=True, scale_x=2., flip_y=True)
        del on["raw_x"], on["raw_y"]
        again = make_reference_curve("Test", *curve_raw(on), p_delta_label=on["p_delta_label"],
                                     axial_load_N=on["axial_load_N"], Lmeas_m=on["Lmeas_m"], feff_to_fh=True)
        np.testing.assert_allclose(again["x"], on["x"])
        np.testing.assert_allclose(again["y"], on["y"])
        off = make_reference_curve("Test", *curve_raw(on))
        np.testing.assert_allclose(off["y"], [400000., 0., -360000.])

    def test_active_requires_exact_label_and_physical_record_inputs(self):
        invalid = [dict(p_delta_label="feff provided"), dict(p_delta_label="Shear provided"),
                   dict(axial_load_N=None), dict(axial_load_N=-1), dict(axial_load_N=math.inf),
                   dict(axial_load_N=math.nan), dict(Lmeas_m=None), dict(Lmeas_m=0),
                   dict(Lmeas_m=-.5), dict(Lmeas_m=math.nan), dict(Lmeas_m=math.inf)]
        for fields in invalid:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.curve(feff_to_fh=True, **fields)
        zero = self.curve(feff_to_fh=True, axial_load_N=0)
        self.assertEqual(zero["y"], self.curve()["y"])

    def test_inactive_curve_needs_no_specimen_metadata(self):
        curve = make_reference_curve("Test", [-5, 0, 5], [-400, 0, 360], "mm", "kN")
        np.testing.assert_allclose(curve["y"], [-400000., 0., 360000.])
        self.assertFalse(curve["feff_to_fh"])

    def test_saved_metadata_rederives_active_curve_without_mutating_input(self):
        curve = self.curve(feff_to_fh=True)
        saved = json.loads(json.dumps(curve))
        saved["y"] = [999, 999, 999]
        saved["notes"] = "Retain source note"
        original = copy.deepcopy(saved)
        loaded = sanitize_loaded_curves([saved])[0]
        self.assertEqual(loaded["y"], curve["y"])
        self.assertEqual(saved, original)
        self.assertEqual(loaded["notes"], saved["notes"])
        for key in ("p_delta_label", "axial_load_N", "Lmeas_m", "feff_to_fh", "raw_x", "raw_y"):
            self.assertEqual(loaded[key], saved[key])

    def test_invalid_active_saved_curve_is_rejected(self):
        for fields in (dict(Lmeas_m=0), dict(p_delta_label="Shear provided"),
                       dict(axial_load_N=None), dict(raw_y=[1]), dict(raw_x=[math.nan, 0, 1])):
            saved = self.curve(feff_to_fh=True)
            saved.update(fields)
            with self.subTest(fields=fields):
                self.assertEqual(sanitize_loaded_curves([saved]), [])

    def test_valid_rawless_saved_correction_is_not_applied_twice(self):
        saved = self.curve(feff_to_fh=True)
        del saved["raw_x"], saved["raw_y"]
        loaded = sanitize_loaded_curves([saved])[0]
        self.assertEqual(loaded["y"], saved["y"])

    def test_closed_loop_energy_is_invariant_and_secant_shift_is_P_over_L(self):
        displacement = np.array([0., 5., 0., -5., 0.])
        force = np.array([0., 360., 80., -400., 0.])
        off = make_reference_curve("Test", displacement, force, "mm", "kN")
        on = make_reference_curve("Test", displacement, force, "mm", "kN",
                                  p_delta_label="Feff provided", axial_load_N=2176000.,
                                  Lmeas_m=.5, feff_to_fh=True)
        off_row, on_row = metrics.cycle_table(off["x"], off["y"])[0], metrics.cycle_table(on["x"], on["y"])[0]
        self.assertTrue(off_row.closed)
        self.assertAlmostEqual(off_row.E_D, on_row.E_D)
        self.assertAlmostEqual(off_row.K_sec - on_row.K_sec, 2176000. / .5)


class PeerCorrectionMetadataTests(unittest.TestCase):
    def read(self, text, *, explicit=False):
        with tempfile.TemporaryDirectory() as folder:
            metadata = Path(folder) / ("record.txt" if explicit else "metadata.txt")
            metadata.write_text(text, encoding="utf-8")
            if explicit:
                return read_peer_reference_metadata(metadata_path=metadata)
            return read_peer_reference_metadata(Path(folder) / "force_displacement.txt")

    def test_sibling_record_comma_values_and_declared_units(self):
        data = self.read("Geometry\nLength: L-Inflection: 500 (mm) L-Measured: 500 (mm)\n"
                         "Loading\nAxial Load:\t2,176 (kN)\nP-D:\tFeff provided\nL-Top: 0\nL-Bottom: 0\n")
        self.assertEqual(data, dict(p_delta_label="Feff provided", axial_load_N=2176000.,
                                    Lmeas_m=.5, L_inflection_m=.5, L_top=0., L_bottom=0.))

    def test_explicit_record_preserves_label_and_uses_all_declared_units(self):
        for xu, x_factor in LENGTH_UNITS.items():
            for yu, y_factor in FORCE_UNITS.items():
                with self.subTest(xu=xu, yu=yu):
                    data = self.read(f"P-D: Shear provided\nAxial Load: {2176000 / y_factor:.16g} ({yu})\n"
                                     f"Length: L-Measured: {.5 / x_factor:.16g} ({xu})\n", explicit=True)
                    self.assertEqual(data["p_delta_label"], "Shear provided")
                    self.assertAlmostEqual(data["axial_load_N"], 2176000., places=7)
                    self.assertAlmostEqual(data["Lmeas_m"], .5, places=12)

    def test_no_units_or_unsupported_units_are_not_assumed(self):
        for text in ("Axial Load: 2176\nL-Measured: 500\n",
                     "Axial Load: 2176 (unknown)\nL-Measured: 500 (unknown)\n",
                     "Axial Load: 0\nL-Measured: 0\n"):
            with self.subTest(text=text):
                self.assertEqual(self.read("P-D: Feff provided\n" + text), {"p_delta_label": "Feff provided"})

    def test_signed_and_fortran_record_numbers_are_preserved(self):
        data = self.read("P-D: Feff provided\nAxial Load: -2.176D3 (kN)\nL-Measured: 5D2 (mm)\n")
        self.assertEqual(data["axial_load_N"], -2176000.)
        self.assertEqual(data["Lmeas_m"], .5)

    def test_absent_record_returns_no_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(read_peer_reference_metadata(Path(folder) / "force_displacement.txt"), {})
        self.assertEqual(read_peer_reference_metadata(), {})


if __name__ == "__main__":
    unittest.main()
