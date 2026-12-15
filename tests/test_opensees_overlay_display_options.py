"""Display-only OpenSees overlay controls and project state regression checks."""

import ast
import copy
import os
from pathlib import Path
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QWidget

from app.dialogs.view_options_dialog import ViewOptionsDialog
from app.project_session import VIEW_SETTING_KEYS, apply_project_view_settings, project_canvases
from app.model_history_controller import _VIEW_KEYS


ROOT = Path(__file__).resolve().parents[1]
_tree = ast.parse((ROOT / "app/main.py").read_text(encoding="utf-8-sig"))
_owner = next(node for node in _tree.body
              if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
_namespace = {"project_canvases": project_canvases}
exec(compile(ast.fix_missing_locations(ast.Module(
    body=[node for node in _owner.body if isinstance(node, ast.FunctionDef)
          and node.name in ("apply_view_options", "_apply_canvas_view_settings")],
    type_ignores=[])), str(ROOT / "app/main.py"), "exec"), _namespace)


def _canvas(**overrides):
    values = dict(
        view_extruded=False, show_slabs=True, show_grid=True,
        show_ghost_structure=True, show_joints=True, show_supports=True,
        show_constraints=True, show_releases=True, show_hinges=True,
        show_loads=True, show_local_axes=False, visible_load_patterns=[],
    )
    values.update(overrides)
    return SimpleNamespace(**values)


class _Window(QWidget):
    apply_view_options = _namespace["apply_view_options"]
    _apply_canvas_view_settings = _namespace["_apply_canvas_view_settings"]

    def __init__(self, cases=None, **canvas_settings):
        super().__init__()
        self.canvas = _canvas(**canvas_settings)
        self.canvas2 = _canvas()
        self.active_canvas = self.canvas
        self.model = SimpleNamespace(load_cases=cases or {}, load_patterns={})
        self.graphics_settings = {}
        self.status = SimpleNamespace(showMessage=lambda text: None)
        self.draw_count = 0

    def draw_both_canvases(self):
        self.draw_count += 1

    def update_graphics_settings(self, settings):
        pass


class OpenSeesOverlayDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widgets = []

    def tearDown(self):
        for widget in reversed(self.widgets):
            widget.close()
            widget.deleteLater()
        self.application.processEvents()

    def dialog(self, **kwargs):
        window = _Window(**kwargs)
        dialog = ViewOptionsDialog(window)
        self.widgets.extend((window, dialog))
        return window, dialog

    def test_legacy_defaults_leave_overlay_off_and_native_hinges_unchanged(self):
        _, dialog = self.dialog(cases={"Cyclic": SimpleNamespace(case_type="Nonlinear Static")})
        self.assertFalse(dialog.cb_opensees_sections.isChecked())
        self.assertTrue(dialog.cb_hinges.isChecked())
        self.assertFalse(dialog.combo_opensees_case.isEnabled())
        self.assertFalse(dialog.get_data()["opensees_sections"])
        self.assertEqual(dialog.get_data()["opensees_section_case"], "Cyclic")

    def test_case_filter_and_saved_selection_enable_preview(self):
        cases = {
            "Gravity": SimpleNamespace(case_type="Linear Static"),
            "Push": SimpleNamespace(case_type="Nonlinear Static"),
            "Cycles": {"type": "Nonlinear Static"},
            "Shake": SimpleNamespace(case_type="Time History", th_subtype="Nonlinear"),
            "Elastic": SimpleNamespace(case_type="Time History", th_subtype="Linear"),
            "Saved shake": {"type": "Time History", "time_history": {"subtype": "Nonlinear"}},
            "Saved elastic": {"type": "Time History", "time_history": {"subtype": "Linear"}},
            "Modes": {"type": "Modal"},
        }
        _, dialog = self.dialog(cases=cases, show_opensees_sections=True,
                                opensees_section_case="Shake")
        self.assertEqual([dialog.combo_opensees_case.itemData(i)
                          for i in range(dialog.combo_opensees_case.count())],
                         ["Push", "Cycles", "Shake", "Saved shake"])
        self.assertEqual(dialog.combo_opensees_case.currentData(), "Shake")
        self.assertTrue(dialog.combo_opensees_case.isEnabled())

    def test_no_nonlinear_cases_disable_preview_without_creating_case(self):
        cases = {"Gravity": {"type": "Linear Static"}, "Elastic": {"type": "Time History", "th_subtype": "Linear"}}
        window, dialog = self.dialog(cases=cases,
                                     show_opensees_sections=True,
                                     opensees_section_case="Elastic")
        self.assertFalse(dialog.cb_opensees_sections.isEnabled())
        self.assertFalse(dialog.cb_opensees_sections.isChecked())
        self.assertFalse(dialog.combo_opensees_case.isEnabled())
        self.assertIsNone(dialog.get_data()["opensees_section_case"])
        self.assertIn("nonlinear OpenSees", dialog.combo_opensees_case.currentText())
        self.assertIn("nonlinear OpenSees", dialog.lbl_opensees_help.text())
        self.assertEqual(set(window.model.load_cases), {"Gravity", "Elastic"})

    def test_apply_only_changes_active_view_and_does_not_change_solver_settings(self):
        case = {"type": "Time History", "th_subtype": "Nonlinear", "opensees": {"fiber_mesh_mode": "uniaxial"}}
        window, dialog = self.dialog(cases={"Cycles": case})
        original = copy.deepcopy(window.model.load_cases)
        dialog.cb_opensees_sections.setChecked(True)
        dialog.on_apply()
        self.assertTrue(window.canvas.show_opensees_sections)
        self.assertEqual(window.canvas.opensees_section_case, "Cycles")
        self.assertFalse(getattr(window.canvas2, "show_opensees_sections", False))
        self.assertTrue(window.canvas.show_hinges)
        self.assertEqual(window.model.load_cases, original)
        self.assertEqual(window.draw_count, 1)

    def test_sync_follows_active_canvas_and_deleted_case_falls_back(self):
        window, dialog = self.dialog(cases={"Push": {"type": "Nonlinear Static"},
                                           "Cycles": {"type": "Nonlinear Static"}})
        window.canvas2.show_opensees_sections = True
        window.canvas2.opensees_section_case = "Cycles"
        window.active_canvas = window.canvas2
        dialog._load_from_active_canvas()
        self.assertEqual(dialog.lbl_target.text(), "Canvas 2")
        self.assertTrue(dialog.cb_opensees_sections.isChecked())
        self.assertEqual(dialog.combo_opensees_case.currentData(), "Cycles")
        del window.model.load_cases["Cycles"]
        dialog._load_from_active_canvas()
        self.assertEqual(dialog.combo_opensees_case.currentData(), "Push")

    def test_project_restore_resets_overlay_in_hidden_and_visible_views(self):
        window = _Window()
        self.widgets.append(window)
        window.canvas_2d = _canvas()
        settings = {"show_opensees_sections": True, "opensees_section_case": "Cycles"}
        apply_project_view_settings(window, settings)
        for canvas in project_canvases(window):
            self.assertTrue(canvas.show_opensees_sections)
            self.assertEqual(canvas.opensees_section_case, "Cycles")
        apply_project_view_settings(window, {"show_hinges": False})
        for canvas in project_canvases(window):
            self.assertFalse(canvas.show_opensees_sections)
            self.assertIsNone(canvas.opensees_section_case)
            self.assertFalse(canvas.show_hinges)
        self.assertNotIn("show_opensees_sections", window.graphics_settings)
        self.assertNotIn("opensees_section_case", window.graphics_settings)

    def test_overlay_is_project_state_and_saved_and_copied_to_split_canvas(self):
        for key in ("show_opensees_sections", "opensees_section_case"):
            self.assertIn(key, VIEW_SETTING_KEYS)
            self.assertIn(key, _VIEW_KEYS)
        save_assignments = [node for node in ast.walk(_owner) if isinstance(node, ast.Assign)
                            and any(isinstance(target, ast.Subscript)
                                    and isinstance(target.value, ast.Attribute)
                                    and target.value.attr == "graphics_settings"
                                    and isinstance(target.slice, ast.Constant)
                                    and target.slice.value in ("show_opensees_sections", "opensees_section_case")
                                    for target in node.targets)]
        self.assertEqual(len(save_assignments), 2)
        namespace = {"self": SimpleNamespace(graphics_settings={}),
                     "_cv": _canvas(show_opensees_sections=True, opensees_section_case="Cycles")}
        exec(compile(ast.fix_missing_locations(ast.Module(body=save_assignments, type_ignores=[])),
                     "viewport-save", "exec"), namespace)
        self.assertEqual(namespace["self"].graphics_settings,
                         {"show_opensees_sections": True, "opensees_section_case": "Cycles"})
        split_method = next(node for node in _owner.body
                            if isinstance(node, ast.FunctionDef) and node.name == "_toggle_dual_view")
        copies = [node for node in ast.walk(split_method) if isinstance(node, ast.Assign)
                  and any(isinstance(target, ast.Attribute)
                          and target.attr in ("show_opensees_sections", "opensees_section_case")
                          for target in node.targets)]
        self.assertEqual(len(copies), 2)
        window = SimpleNamespace(canvas=_canvas(show_opensees_sections=True, opensees_section_case="Cycles"),
                                 canvas2=_canvas())
        exec(compile(ast.fix_missing_locations(ast.Module(body=copies, type_ignores=[])),
                     "split-copy", "exec"), {"self": window})
        self.assertTrue(window.canvas2.show_opensees_sections)
        self.assertEqual(window.canvas2.opensees_section_case, "Cycles")


if __name__ == "__main__":
    unittest.main()
