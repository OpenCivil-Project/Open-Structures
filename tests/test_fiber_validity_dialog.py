"""Default-off metric filtering, permanent markers, and existing-read recorder diagnostics."""
import copy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtWidgets import QApplication

from app.dialogs.pushover_curve_dialog import PushoverCurveDialog
from app.dialogs.pushover_parameters_dialog import PLOT_TYPES
from core.model import StructuralModel
from core.opensees_port.os_hinge_results import OpenSeesHingeRecorder


class ValidityRecorderTests(unittest.TestCase):
    def test_missing_member_locations_disable_full_validity_with_good_member(self):
        spec = {"key": ("conc-conf", "Column"), "params": {"epscu": -.01, "os_model": "Concrete04"}}
        plan = SimpleNamespace(concrete={"core": spec}, rebar=None)
        builder = SimpleNamespace(_built={"Column": {"plan": plan}}, _mat_cache={spec["key"]: 42})
        converter = SimpleNamespace(nl_elements=[1, 2],
                                    split_info={1: {"ele_tags": [1]}, 2: {"ele_tags": [2]}},
                                    elements={1: {"sec_name": "Column"}, 2: {"sec_name": "Column"}},
                                    _nl_builder=builder)

        class Responses:
            def eleResponse(self, tag, *args):
                if tag == 2:
                    raise RuntimeError("integration data missing")
                if args == ("integrationPoints",):
                    return [0.]
                if args == ("integrationWeights",):
                    return [1.]
                response = args[-1]
                if response == "deformation":
                    return [0., 0., 0.]
                if response == "force":
                    return [0., 0., 0.]
                if response == "fiberData2":
                    return [0., 0., 1., 42., 0., 0.]
                raise AssertionError(response)

        recorder = OpenSeesHingeRecorder(converter, Responses())
        recorder.capture(0)
        recorder.capture_light(1)
        value = recorder.validity.result()
        self.assertEqual(list(recorder.sections), ["1:1:1"])
        self.assertEqual(recorder.history["1:1:1"]["steps"], [1])
        self.assertFalse(value["available"])
        self.assertIn("integration-section locations", value["reason"])
        self.assertIsNone(value["first_exceedance"])

    def test_existing_reads_only_and_middle_point_first_exceedance(self):
        spec = {"key": ("conc-conf", "Column"), "params": {"epscu": -.01, "os_model": "Concrete04", "fct": 0.}}
        plan = SimpleNamespace(concrete={"core": spec}, rebar=None)
        builder = SimpleNamespace(_built={"Column": {"plan": plan}}, _mat_cache={spec["key"]: 42})
        converter = SimpleNamespace(nl_elements=[1], split_info={1: {"ele_tags": [1]}},
                                    elements={1: {"sec_name": "Column"}}, _nl_builder=builder)

        class Responses:
            def __init__(self):
                self.calls = []
                self.stage = 0

            def eleResponse(self, tag, *args):
                self.calls.append((tag, args))
                if args == ("integrationPoints",):
                    return [0., .5, 1.]
                if args == ("integrationWeights",):
                    return [.2, .6, .2]
                index, response = args[1:]
                axial = -.02 if self.stage and index == 2 else 0.
                if response == "deformation":
                    return [axial, 0., 0.]
                if response == "force":
                    return [0., 10., 0.]
                if response == "fiberData2":
                    return [-.1, 0., 1., 42., 0., axial, .1, 0., 1., 42., 0., axial]
                raise AssertionError(response)

        ops = Responses()
        recorder = OpenSeesHingeRecorder(converter, ops)
        calls_after_discovery = len(ops.calls)
        recorder.capture(0)
        self.assertEqual(len(ops.calls) - calls_after_discovery, 9)
        ops.stage = 1
        previous_calls = len(ops.calls)
        recorder.capture_light(1)
        self.assertEqual(len(ops.calls) - previous_calls, 6)
        self.assertTrue(all(args[-1] in ("deformation", "force") for _, args in ops.calls[previous_calls:]))
        value = recorder.validity.result()
        self.assertTrue(value["available"])
        self.assertEqual(value["first_exceedance"]["section"], "1:1:2")
        self.assertEqual(value["first_exceedance"]["step"], 1)
        self.assertEqual(value["valid_up_to_step"], 0)
        self.assertEqual(recorder.history["1:1:2"]["d"], [[-.02, 0., 0.]])


class ValidityDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, validity=True):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "beam_Cyclic_results.json"
        x, y = [.001, -.001, .002], [1000., -1000., 100000.]
        info = {"type": "Nonlinear Static", "engine": "opensees", "results_saved_multiple": True,
                "disp_control_node_id": 1, "disp_control_dof": "U1",
                "opensees_history": {"control_node": 1, "control_dof": 1, "u_m": x, "V_N": y}}
        if validity:
            info["opensees_fiber_validity"] = {
                "schema": 1, "available": True, "reason": "", "valid_up_to_step": 2, "last_step": 3,
                "first_exceedance": {"step": 3, "strain": -.02, "limit": -.01,
                                     "section": "1:1:2", "fiber": 1, "role": "core", "law": "Concrete04"}}
        data = {"status": "SUCCESS", "info": info,
                "saved_states": [{"step": i + 1, "displacements": {"1": [u, 0., 0., 0., 0., 0.]},
                                  "base_reaction": {"Fx": -v, "Fy": 0., "Fz": 0.}}
                                 for i, (u, v) in enumerate(zip(x, y))]}
        path.write_text(json.dumps(data), encoding="utf-8")
        model = StructuralModel("Validity viewer")
        model.pushover_param_sets = [model.make_pushover_param_set("PO1")]
        dlg = PushoverCurveDialog(None, str(path.parent / "beam"), {"Cyclic": str(path)}, model)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()
        dlg.btn_metrics.setChecked(True)
        self.app.processEvents()
        return dlg

    def test_default_off_full_metrics_then_valid_range_and_marker_always(self):
        dlg = self.dialog()
        panel = dlg.metrics_panel
        self.assertFalse(panel.chk_valid_range.isChecked())
        self.assertTrue(panel.chk_valid_range.isEnabled())
        self.assertEqual(panel.lbl_validity.text(), "Material strain limit reached at step 3")
        full = tuple(np.array(v, copy=True) for v in panel._primary)
        before_model = copy.deepcopy(dlg.model.pushover_param_sets)
        self.assertEqual(len(full[0]), 3)
        self.assertTrue(any(line.get_marker() == "X" for line in dlg.ax.lines))
        panel.chk_valid_range.setChecked(True)
        np.testing.assert_array_equal(panel._primary[0], full[0][:2])
        np.testing.assert_array_equal(panel._primary[1], full[1][:2])
        self.assertTrue(any(line.get_marker() == "X" for line in dlg.ax.lines))
        panel.chk_valid_range.setChecked(False)
        np.testing.assert_array_equal(panel._primary[1], full[1])
        self.assertEqual(dlg.model.pushover_param_sets, before_model)

    def test_old_file_keeps_toggle_disabled_with_reason(self):
        dlg = self.dialog(validity=False)
        self.assertFalse(dlg.metrics_panel.chk_valid_range.isEnabled())
        self.assertEqual(dlg.metrics_panel.lbl_validity.text(), "Material strain limits: unavailable")
        self.assertIn("not recorded", dlg.metrics_panel.lbl_validity.toolTip())
        self.assertEqual(len(dlg.metrics_panel._primary[0]), 3)

    def test_marker_coordinates_follow_selected_units(self):
        dlg = self.dialog()
        labels = [dlg.combo_units.itemText(i) for i in range(dlg.combo_units.count())]
        for label in labels[:2]:
            dlg.combo_units.setCurrentText(label)
            dlg._redraw()
            marker = next(line for line in dlg.ax.lines if line.get_marker() == "X")
            conv = dlg._conv()
            self.assertAlmostEqual(marker.get_xdata()[0], conv.to_display_length(.002))
            self.assertAlmostEqual(marker.get_ydata()[0], conv.to_display_force(100000.))

    def test_invalid_preload_marker_uses_recorded_displacement(self):
        dlg = self.dialog()
        case = dlg._case_data["Cyclic"]
        case["steps"].insert(0, dict(step=0, disp=.0004, Fx=-700., Fy=0., Fz=0., V_resultant=700.))
        case.pop("_steps_arr", None)
        case["validity"]["first_exceedance"]["step"] = 0
        case["validity"]["valid_up_to_step"] = None
        dlg._series_cache.clear()
        dlg._redraw()
        marker = next(line for line in dlg.ax.lines if line.get_marker() == "X")
        self.assertAlmostEqual(marker.get_xdata()[0], dlg._conv().to_display_length(.0004))
        self.assertFalse(dlg.metrics_panel.chk_valid_range.isEnabled())

    def test_non_force_plot_shows_current_validity_disables_filter_and_restores(self):
        dlg = self.dialog()
        pset = dlg.model.pushover_param_sets[0]
        pset["plot_type"] = "Monitored Displacement vs Step Number"
        dlg._redraw()
        panel = dlg.metrics_panel
        self.assertEqual(panel.lbl_validity.text(), "Material strain limit reached at step 3")
        self.assertFalse(panel.chk_valid_range.isEnabled())
        self.assertFalse(panel.chk_valid_range.isChecked())
        self.assertIsNone(panel._primary)
        dlg._case_data["Cyclic"]["validity"]["valid_up_to_step"] = 1
        dlg._case_data["Cyclic"]["validity"]["first_exceedance"]["step"] = 2
        dlg._refresh_metrics()
        self.assertEqual(panel.lbl_validity.text(), "Material strain limit reached at step 2")
        pset["plot_type"] = PLOT_TYPES[0]
        dlg._redraw()
        self.assertTrue(panel.chk_valid_range.isEnabled())
        self.assertFalse(panel.chk_valid_range.isChecked())
        self.assertTrue(any(line.get_marker() == "X" for line in dlg.ax.lines))


if __name__ == "__main__":
    unittest.main()
