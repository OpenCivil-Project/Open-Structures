"""Signed Type III/IV reference-force geometry and its ordinary GUI lifecycle."""

import contextlib
import copy
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QUndoStack
from PyQt6.QtWidgets import QApplication, QDialog

from app.commands import CmdEditPushoverParamSets
from app.dialogs.reference_curve_import_dialog import ReferenceCurveImportDialog
from core.model import StructuralModel
from core.reference_curve import (
    FORCE_UNITS, LENGTH_UNITS, RAM_TYPES, curve_raw, make_reference_curve,
    ram_correction_unavailable, ram_force_adjustment, read_peer_reference_metadata,
    reference_curve_label, sanitize_loaded_curves,
)


def ram_fields(kind="III", **changes):
    fields = dict(p_delta_label="P Ram rotation increases V" if kind == "III"
                  else "P Ram rotation decreases V", axial_load_N=180000.,
                  Lmeas_m=.8, L_inflection_m=.8, L_top=200. if kind == "III" else 0.,
                  L_bottom=120., arm_unit="mm")
    fields.update(changes)
    return fields


def reference(kind="III", **changes):
    fields = ram_fields(kind)
    fields.update(changes)
    return make_reference_curve("Experiment", [-40., 0., 30.], [-80., 0., 85.],
                                "mm", "kN", configuration="Cantilever", **fields)


class RamForceGeometryTests(unittest.TestCase):
    def test_labels_map_to_manual_types_exactly(self):
        self.assertEqual(RAM_TYPES, {"P Ram rotation increases V": "III",
                                     "P Ram rotation decreases V": "IV"})
        for label in ("Feff provided", "Shear provided", "P Ram rotation Increases V", ""):
            self.assertIn("label", ram_correction_unavailable(**ram_fields(p_delta_label=label)))

    def test_type_iii_uses_figure_geometry_not_inverted_printed_ratio(self):
        delta = np.array([-.12, -.04, 0., .04, .12])
        fields = ram_fields()
        expected = 180000. * np.sin(np.arctan(delta / .2))
        actual = ram_force_adjustment(delta, **fields)
        np.testing.assert_allclose(actual, expected, rtol=1e-14)
        self.assertEqual(actual[2], 0.)
        np.testing.assert_allclose(actual, -actual[::-1], rtol=0, atol=0)
        wrong = 180000. * np.sin(np.arctan(.2 / .04))
        self.assertGreater(abs(wrong - actual[3]), 100000.)

    def test_type_iv_exact_manual_equations_and_signed_subtraction(self):
        delta = np.array([-.08, -.02, 0., .02, .08])
        fields = ram_fields("IV")
        length, a, b = .8, 0., .12
        alpha = np.arctan(delta * (length + a) / (length * (length + a + b)))
        expected = -180000. * np.sin(alpha)
        np.testing.assert_allclose(ram_force_adjustment(delta, **fields), expected, rtol=1e-14)
        curve = make_reference_curve("IV", delta, np.full(5, 10000.), "m", "N",
                                     ram_to_fh=True, **fields)
        np.testing.assert_allclose(curve["y"], 10000. + expected, rtol=1e-14)
        self.assertLess(curve["y"][-1], 10000.)
        self.assertGreater(curve["y"][0], 10000.)

    def test_zero_iv_arms_have_nonzero_signed_correction(self):
        fields = ram_fields("IV", L_top=0., L_bottom=0.)
        self.assertEqual(ram_correction_unavailable(**fields), "")
        expected = -180000. * .04 / np.sqrt(.8**2 + .04**2)
        actual = float(ram_force_adjustment(.04, **fields))
        self.assertAlmostEqual(actual, expected)
        self.assertNotEqual(actual, 0.)

    def test_exact_small_angle_difference_has_expected_sign_and_size(self):
        for kind in ("III", "IV"):
            with self.subTest(kind=kind):
                fields = ram_fields(kind)
                delta = np.array([-.15, 0., .15])
                tangent = delta / .2 if kind == "III" else delta / .92
                sign = 1. if kind == "III" else -1.
                linear = ram_force_adjustment(delta, **fields, small_angle=True)
                exact = ram_force_adjustment(delta, **fields)
                np.testing.assert_allclose(linear, sign * 180000. * tangent)
                difference = 180000. * abs(tangent) * (1. - 1. / np.sqrt(1. + tangent**2))
                np.testing.assert_allclose(abs(exact - linear), difference, atol=1e-10)
                self.assertLess(abs(exact[-1]), abs(linear[-1]))

    def test_all_source_and_arm_units_produce_equivalent_physical_force(self):
        delta_m, force_N = np.array([-.04, 0., .03]), np.array([-80000., 0., 85000.])
        for kind in ("III", "IV"):
            baseline = reference(kind, ram_to_fh=True)
            for xu, xf in LENGTH_UNITS.items():
                for yu, yf in FORCE_UNITS.items():
                    for au, af in LENGTH_UNITS.items():
                        with self.subTest(kind=kind, xu=xu, yu=yu, au=au):
                            fields = ram_fields(kind, L_top=.2 / af if kind == "III" else 0.,
                                                L_bottom=.12 / af, arm_unit=au)
                            actual = make_reference_curve("Experiment", delta_m / xf, force_N / yf,
                                                          xu, yu, ram_to_fh=True, **fields)
                            np.testing.assert_allclose(actual["x"], baseline["x"], atol=1e-16)
                            np.testing.assert_allclose(actual["y"], baseline["y"], atol=1e-9)

    def test_correction_follows_unit_sign_and_scale_conversion(self):
        fields = ram_fields("III")
        curve = make_reference_curve("Signed", [2., -4., 0.], [3., -5., 0.], "cm", "kip",
                                     flip_x=True, flip_y=True, scale_x=1.5, scale_y=.25,
                                     ram_to_fh=True, **fields)
        expected_delta = np.array([-.03, .06, 0.])
        expected_reported = -np.array([3., -5., 0.]) * .25 * FORCE_UNITS["kip"]
        np.testing.assert_allclose(curve["x"], expected_delta)
        np.testing.assert_allclose(curve["y"], expected_reported +
                                   180000. * np.sin(np.arctan(expected_delta / .2)))
        self.assertEqual(curve["raw_x"], [2., -4., 0.])
        self.assertEqual(curve["raw_y"], [3., -5., 0.])

    def test_missing_or_incomplete_geometry_is_unavailable_and_not_guessed(self):
        invalid = [
            ({"L_top": None}, "Both L-Top"), ({"L_bottom": None}, "Both L-Top"),
            ({"arm_unit": ""}, "Choose the unit"), ({"arm_unit": "unknown"}, "Choose the unit"),
            ({"axial_load_N": None}, "Requires axial load"), ({"Lmeas_m": None}, "measured-displacement"),
            ({"L_inflection_m": None}, "lateral-load height"), ({"axial_load_N": -1.}, "compression-positive"),
            ({"axial_load_N": float("nan")}, "finite"), ({"L_top": -1.}, "nonnegative"),
            ({"L_bottom": float("inf")}, "finite"), ({"Lmeas_m": 0.}, "positive heights"),
            ({"Lmeas_m": .7}, "Lmeas = L"), ({"L_top": 0.}, "positive upper"),
        ]
        for changes, message in invalid:
            fields = ram_fields(**changes)
            with self.subTest(changes=changes):
                reason = ram_correction_unavailable(**fields)
                self.assertIn(message, reason)
                self.assertNotIn("\n", reason)
                with self.assertRaisesRegex(ValueError, message):
                    ram_force_adjustment([0., .01], **fields)
        self.assertIn("same height", ram_correction_unavailable(**ram_fields("IV", L_top=1.)))
        self.assertEqual(ram_correction_unavailable(**ram_fields(axial_load_N=0.)), "")

    def test_symmetric_loop_inverse_reported_force_recovers_symmetry_without_worsening(self):
        # Central symmetry is preserved by an odd correction: it cannot improve
        # an already perfectly symmetric fully paired loop, and must not worsen it.
        theta = np.arange(80) * (2. * np.pi / 80.)
        delta = .035 * np.sin(theta)
        physical = 90000. * np.sin(theta + .6)
        for kind in ("III", "IV"):
            fields = ram_fields(kind)
            sign = 1. if kind == "III" else -1.
            ratio = delta / (.2 if kind == "III" else .92)
            reported = physical - sign * 180000. * np.sin(np.arctan(ratio))
            corrected = make_reference_curve("Loop", delta, reported, "m", "N",
                                              ram_to_fh=True, **fields)
            np.testing.assert_allclose(corrected["y"], physical, atol=3e-11)
            def asymmetry(values):
                return max(abs(np.asarray(values)[:40] + np.asarray(values)[40:]))
            self.assertLessEqual(asymmetry(corrected["y"]), asymmetry(reported) + 5e-11)

    def test_unequally_sampled_symmetric_physical_loop_improves_peak_symmetry(self):
        # Experimental sampling need not pair the two sides. Include exact +/-
        # physical-force peaks, plus a reported-force peak on only one side.
        phase = .6
        theta = np.array([0., np.pi / 2. - phase, 2.1, np.pi, 3.6,
                          3. * np.pi / 2. - phase, 4.9, 2. * np.pi])
        delta = .035 * np.sin(theta)
        physical = 90000. * np.sin(theta + phase)
        fields = ram_fields()
        reported = physical - 180000. * np.sin(np.arctan(delta / .2))
        curve = make_reference_curve("Sampled loop", delta, reported, "m", "N",
                                     ram_to_fh=True, **fields)
        before = abs(max(reported) + min(reported))
        after = abs(max(curve["y"]) + min(curve["y"]))
        self.assertGreater(before, 100.)
        self.assertLess(after, 1e-9)
        self.assertLess(after, before)

    def test_metadata_uses_declared_height_force_units_and_never_guesses_arm_unit(self):
        with tempfile.TemporaryDirectory() as folder:
            metadata = Path(folder) / "metadata.txt"
            metadata.write_text("P-D: P Ram rotation increases V\nAxial Load: 12 (kip)\n"
                                "Length: L-Inflection: 20 (in) L-Measured: 20 (in)\n"
                                "L-Top: 1.25D2\nL-Bottom: 0\nTest Configuration: Cantilever\n",
                                encoding="utf-8")
            fields = read_peer_reference_metadata(metadata_path=metadata)
            self.assertAlmostEqual(fields["axial_load_N"], 12. * FORCE_UNITS["kip"])
            self.assertAlmostEqual(fields["Lmeas_m"], 20. * LENGTH_UNITS["in"])
            self.assertAlmostEqual(fields["L_inflection_m"], 20. * LENGTH_UNITS["in"])
            self.assertEqual(fields["L_top"], 125.)
            self.assertEqual(fields["L_bottom"], 0.)
            self.assertNotIn("arm_unit", fields)
            fields.pop("configuration")
            self.assertIn("Choose the unit", ram_correction_unavailable(**fields, arm_unit=""))

    def test_active_legend_has_type_suffix_only_while_active(self):
        for kind in ("III", "IV"):
            with self.subTest(kind=kind):
                self.assertEqual(reference_curve_label(reference(kind)), "Experiment")
                self.assertEqual(reference_curve_label(reference(kind, ram_to_fh=True)),
                                 f"Experiment (Type {kind} → FH)")

    def test_rawless_curve_inverse_and_sanitizer_do_not_compound(self):
        original = reference("IV", ram_to_fh=True, flip_x=True, scale_x=2., scale_y=.5)
        rawless = {key: value for key, value in original.items() if key not in ("raw_x", "raw_y")}
        raw = curve_raw(rawless)
        rebuilt = make_reference_curve(original["name"], *raw[:4], *raw[4:], ram_to_fh=True,
                                        **ram_fields("IV"))
        np.testing.assert_allclose(rebuilt["x"], original["x"], atol=1e-16)
        np.testing.assert_allclose(rebuilt["y"], original["y"], atol=1e-10)
        for _ in range(3):
            rawless = sanitize_loaded_curves([rawless])[0]
            self.assertEqual(rawless["y"], original["y"])
        stale = copy.deepcopy(original)
        stale["y"] = [999., 999., 999.]
        self.assertEqual(sanitize_loaded_curves([stale])[0]["y"], original["y"])
        invalid = copy.deepcopy(original)
        invalid["arm_unit"] = ""
        self.assertEqual(sanitize_loaded_curves([invalid]), [])


class RamForceDialogLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, curve=None, **kwargs):
        dlg = ReferenceCurveImportDialog(None, [], curve=curve, **kwargs)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        return dlg

    def test_switch_disabled_with_reason_until_user_selects_arm_unit(self):
        dlg = self.dialog(reference(arm_unit=""))
        self.assertFalse(dlg.chk_ram_to_fh.isEnabled())
        self.assertFalse(dlg.chk_ram_to_fh.isChecked())
        self.assertIn("Choose the unit", dlg.lbl_ram_reason.text())
        self.assertEqual(dlg.combo_arm_unit.currentData(), "")
        dlg.combo_arm_unit.setCurrentText("mm")
        self.assertTrue(dlg.chk_ram_to_fh.isEnabled())
        self.assertFalse(dlg.chk_ram_to_fh.isChecked())
        dlg.chk_ram_to_fh.setChecked(True)
        self.assertTrue(dlg._build_curve()["ram_to_fh"])

    def test_switch_disabled_for_missing_arm_or_extra_load_height_or_measurement_height(self):
        cases = [(reference(L_bottom=None), "Both L-Top"),
                 (reference("IV", L_top=20.), "same height"),
                 (reference(Lmeas_m=.6), "Lmeas = L"),
                 (reference(p_delta_label="Shear provided"), "label")]
        for curve, message in cases:
            with self.subTest(message=message):
                dlg = self.dialog(curve)
                self.assertFalse(dlg.chk_ram_to_fh.isEnabled())
                self.assertIn(message, dlg.lbl_ram_reason.text())
                self.assertFalse(dlg._build_curve()["ram_to_fh"])

    def test_feff_switch_behavior_is_unchanged_and_corrections_are_exclusive(self):
        dlg = self.dialog(reference(p_delta_label="Feff provided"))
        self.assertFalse(dlg.chk_feff_to_fh.isHidden())
        self.assertFalse(dlg.chk_ram_to_fh.isEnabled())
        dlg.chk_feff_to_fh.setChecked(True)
        actual = dlg._build_curve()
        np.testing.assert_allclose(actual["y"], np.array([-80000., 0., 85000.]) -
                                   180000. / .8 * np.array([-.04, 0., .03]))
        with self.assertRaisesRegex(ValueError, "Choose one"):
            reference(p_delta_label="Feff provided", feff_to_fh=True, ram_to_fh=True)

    def test_preview_peak_changes_exact_small_difference_and_axes_honor_units(self):
        for xu, yu, au in (("mm", "kN", "mm"), ("m", "N", "m"),
                           ("in", "kip", "in"), ("ft", "lbf", "ft")):
            with self.subTest(xu=xu, yu=yu, au=au):
                fields = ram_fields(L_top=.2 / LENGTH_UNITS[au], L_bottom=.12 / LENGTH_UNITS[au], arm_unit=au)
                delta, force = np.array([-.04, 0., .03]), np.array([-80000., 0., 85000.])
                curve = make_reference_curve("Experiment", delta / LENGTH_UNITS[xu], force / FORCE_UNITS[yu],
                                             xu, yu, **fields)
                dlg = self.dialog(curve)
                dlg.chk_ram_to_fh.setChecked(True)
                actual = dlg._build_curve()
                exact = 180000. * np.sin(np.arctan(delta / .2))
                linear = 180000. * delta / .2
                yf = FORCE_UNITS[yu]
                expected = (f"Peak +: {max(force)/yf:.8g} → {max(actual['y'])/yf:.8g}; "
                            f"peak −: {min(force)/yf:.8g} → {min(actual['y'])/yf:.8g} {yu}. "
                            f"Exact vs small-angle max |ΔF| = {max(abs(exact-linear))/yf:.8g} {yu}.")
                self.assertEqual(dlg.lbl_ram_difference.text(), expected)
                self.assertEqual(dlg.ax.get_xlabel(), f"Displacement ({xu})")
                self.assertEqual(dlg.ax.get_ylabel(), f"Force ({yu})")
                self.assertIn("Type III → FH", dlg.ax.get_legend_handles_labels()[1][0])

    def test_modify_toggling_reopening_preserves_raw_data_and_signed_result(self):
        original = reference("III", ram_to_fh=True, flip_x=True, scale_x=1.5, scale_y=.5)
        protected = copy.deepcopy(original)
        dlg = self.dialog(original)
        self.assertTrue(dlg.chk_ram_to_fh.isChecked())
        self.assertEqual(dlg._build_curve()["y"], original["y"])
        dlg.chk_ram_to_fh.setChecked(False)
        off = dlg._build_curve()
        np.testing.assert_allclose(off["y"], [-40000., 0., 42500.])
        dlg = self.dialog(off)
        dlg.chk_ram_to_fh.setChecked(True)
        dlg._on_accept()
        self.assertEqual(dlg.result(), QDialog.DialogCode.Accepted)
        for key in ("raw_x", "raw_y", "x", "y", "ram_to_fh", "configuration", "arm_unit"):
            self.assertEqual(dlg.result_curve()[key], original[key], key)
        self.assertEqual(original, protected)

    def test_replace_file_resets_ram_metadata_arm_unit_and_switch(self):
        dlg = self.dialog(reference(ram_to_fh=True))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "different.txt"
            path.write_text("-1 -2\n0 0\n1 3\n", encoding="utf-8")
            dlg._load_file(str(path))
            self.assertFalse(dlg.chk_ram_to_fh.isEnabled())
            self.assertFalse(dlg.chk_ram_to_fh.isChecked())
            self.assertEqual(dlg.combo_arm_unit.currentData(), "")
            self.assertEqual(dlg._record, {})
            self.assertFalse(dlg._build_curve()["ram_to_fh"])

    def test_reference_command_undo_redo_restores_conversion_and_record(self):
        off, on = reference("IV"), reference("IV", ram_to_fh=True)
        model = SimpleNamespace(pushover_param_sets=[{"name": "PO1"}], reference_curves=[off])
        viewer = SimpleNamespace(isVisible=lambda: True, reload_sets=Mock())
        stack = QUndoStack()
        stack.setClean()
        stack.push(CmdEditPushoverParamSets(model, SimpleNamespace(_pushover_dlg=viewer),
                                           model.pushover_param_sets, new_curves=[on]))
        self.assertEqual(model.reference_curves, [on])
        stack.undo()
        self.assertTrue(stack.isClean())
        self.assertEqual(model.reference_curves, [off])
        stack.redo()
        self.assertEqual(model.reference_curves, [on])
        self.assertFalse(stack.isClean())
        self.assertEqual(viewer.reload_sets.call_count, 3)
        self.assertEqual(model.pushover_param_sets, [{"name": "PO1"}])

    def test_save_load_and_rawless_modify_preserve_active_force_without_compounding(self):
        for kind in ("III", "IV"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as folder:
                original = reference(kind, ram_to_fh=True, flip_x=True, scale_x=1.5)
                model = StructuralModel("Ram roundtrip")
                model.reference_curves = [copy.deepcopy(original)]
                path = Path(folder) / "ram.mf"
                with contextlib.redirect_stdout(io.StringIO()):
                    model.save_to_file(str(path))
                    reloaded = StructuralModel("Reloaded")
                    reloaded.load_from_file(str(path))
                self.assertEqual(reloaded.reference_curves[0], original)
                self.assertEqual(json.loads(path.read_text())["reference_curves"][0], original)
                rawless = {key: value for key, value in original.items() if key not in ("raw_x", "raw_y")}
                for _ in range(3):
                    dlg = self.dialog(rawless)
                    self.assertTrue(dlg.chk_ram_to_fh.isChecked())
                    dlg._on_accept()
                    rebuilt = dlg.result_curve()
                    np.testing.assert_allclose(rebuilt["x"], original["x"], atol=1e-16)
                    np.testing.assert_allclose(rebuilt["y"], original["y"], atol=1e-10)
                    rawless = {key: value for key, value in rebuilt.items() if key not in ("raw_x", "raw_y")}


if __name__ == "__main__":
    unittest.main()
