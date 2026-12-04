"""The ordinary mesh legend stays compact even with detailed planner notes."""
import ast
import copy
import os
from pathlib import Path
import sys
from types import MethodType, SimpleNamespace
import unittest

import numpy as np

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QColor, QPen
from PyQt6.QtWidgets import QApplication


ROOT = Path(__file__).resolve().parents[1]
tree = ast.parse((ROOT / 'app/canvas.py').read_text(encoding='utf-8-sig'))
owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'MCanvas3D')
methods = [node for node in owner.body if isinstance(node, ast.FunctionDef)
           and node.name in ('_frame_display_legend_rows', '_draw_frame_display_overlay')]
namespace = {'np': np, 'QColor': QColor, 'QPen': QPen, 'QRect': QRect, 'Qt': Qt}
exec(compile(ast.Module(body=methods, type_ignores=[]), 'compact overlay legend', 'exec'), namespace)


class Painter:
    def __init__(self):
        self.texts = []
        self.panels = []

    def drawText(self, *args):
        self.texts.append(args[-1])

    def drawRoundedRect(self, rect, *_):
        self.panels.append(rect)

    def __getattr__(self, _name):
        return lambda *args: None


def host(**overrides):
    detail = {'element_id': 7, 'section_name': 'Column', 'detailed': True,
              'fiber_count': 140, 'stations': [{}] * 6, 'hinge_regions': [{}],
              'depth_vector': [1., 0., 0.], 'strip_vector': [0., -1., 0.],
              'control_vector': [1., 0., 0.],
              'labels': ['A very long technical planner explanation. ' * 40] * 100}
    values = dict(show_opensees_sections=True, show_local_axes=False,
                  _opensees_overlay_plan={'frames': [detail], 'case_name': 'Cyclic', 'messages': []},
                  _opensees_overlay_labels=[], _local_axis_labels=[],
                  _project_to_screen=lambda *args: (100, 100))
    values.update(overrides)
    instance = SimpleNamespace(**values)
    for name in ('_frame_display_legend_rows', '_draw_frame_display_overlay'):
        setattr(instance, name, MethodType(namespace[name], instance))
    return instance


class CompactOverlayLegendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])
        cls.app_path = str(ROOT / 'app')
        sys.path.insert(0, cls.app_path)

    @classmethod
    def tearDownClass(cls):
        sys.path.remove(cls.app_path)

    def test_detail_uses_metadata_and_short_global_direction_keys(self):
        instance = host()
        before = copy.deepcopy(instance._opensees_overlay_plan)
        rows = instance._frame_display_legend_rows()
        texts = [text for row in rows for text, _color in row]
        self.assertEqual(len(rows), 7)
        self.assertIn('Frame 7 / Column', texts)
        self.assertIn('140 fibers / section  |  6 stations', texts)
        self.assertIn('Depth: +X', texts)
        self.assertIn('Strips: -Y', texts)
        self.assertIn('Control: +X', texts)
        self.assertFalse(any('technical' in text or 'Longitudinal' in text for text in texts))
        self.assertEqual(instance._opensees_overlay_plan, before)

    def test_projected_arrow_labels_remain_short_and_panel_stays_small(self):
        instance = host(show_local_axes=True,
                        _opensees_overlay_labels=[{'position': [0., 0., 0.], 'text': 'Depth',
                                                   'color': (0., 0., 1., 1.)}])
        instance._opensees_overlay_plan['frames'][0]['section_name'] = 'Column_' * 80
        painter = Painter()
        instance._draw_frame_display_overlay(painter, np.eye(4), 1000, 700)
        self.assertIn('Depth', painter.texts)
        self.assertEqual(len(painter.panels), 1)
        self.assertLess(painter.panels[0].height(), 260)
        self.assertLessEqual(painter.panels[0].width(), 305)
        self.assertTrue(any('\u2026' in text for text in painter.texts))
        self.assertFalse(any('technical' in text for text in painter.texts))

    def test_existing_local_axes_are_independent_and_have_only_a_tiny_key(self):
        instance = host(show_opensees_sections=False, show_local_axes=True)
        rows = instance._frame_display_legend_rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual([text for text, _ in rows[1]], ['Local 1', '2', '3'])
        instance.show_local_axes = False
        self.assertEqual(instance._frame_display_legend_rows(), [])

    def test_grid_omits_strip_depth_keys_and_uses_preview_count_fallback(self):
        instance = host()
        detail = instance._opensees_overlay_plan['frames'][0]
        detail.update(depth_vector=None, strip_vector=None, control_vector=None,
                      hinge_regions=[], preview={'fiber_mesh': {'fiber_count': 588}})
        detail.pop('fiber_count')
        rows = instance._frame_display_legend_rows()
        texts = [text for row in rows for text, _ in row]
        self.assertEqual(len(rows), 4)
        self.assertIn('588 fibers / section  |  6 stations', texts)
        self.assertNotIn('Lp', texts)
        self.assertFalse(any(text.startswith(('Depth:', 'Strips:', 'Control:')) for text in texts))

    def test_oblique_directions_use_components(self):
        instance = host()
        instance._opensees_overlay_plan['frames'][0]['depth_vector'] = [.6, .8, 0.]
        rows = instance._frame_display_legend_rows()
        self.assertIn('Depth: +0.60X, +0.80Y', [text for row in rows for text, _ in row])

    def test_unavailable_preview_shows_one_short_state_and_no_mesh_color_keys(self):
        instance = host(_opensees_overlay_plan={'frames': [], 'messages': [
            'Switch to undeformed view to inspect planned section locations.', 'Other details']})
        rows = instance._frame_display_legend_rows()
        self.assertEqual(len(rows), 2)
        self.assertIn('undeformed', rows[1][0][0])
        self.assertFalse(any(color is not None for row in rows for _text, color in row))

    def test_full_warning_remains_readable_when_narrow_and_clears_when_disabled(self):
        from PyQt6.QtCore import QPoint, QPointF
        from PyQt6.QtGui import QImage, QPainter, QWheelEvent
        from PyQt6.QtWidgets import QWidget
        from app.canvas import MCanvas3D

        class Canvas(QWidget):
            _frame_display_legend_rows = MCanvas3D._frame_display_legend_rows
            draw_overlay = MCanvas3D._draw_frame_display_overlay
            wheelEvent = MCanvas3D.wheelEvent

        canvas = Canvas()
        self.addCleanup(canvas.close)
        canvas.current_model = object()
        canvas.show_opensees_sections = True
        canvas.show_local_axes = False
        detail = host()._opensees_overlay_plan['frames'][0]
        detail.update(stations=[], hinge_regions=[], integration_error={
            'rule': 'HingeRadau', 'reason': 'Hinge regions overlap.', 'segment': 1,
            'segment_length_m': 1.6, 'hinge_region_total_m': 2.68, 'hinge_lengths_m': [.335, .335]})
        issue = 'Cyclic, frame 7, segment 1: Hinge regions overlap.'
        other = 'Frame <B> & ' + 'long_identifier_' * 12
        canvas._opensees_overlay_plan = {'case_name': 'Cyclic', 'frames': [detail],
                                         'messages': [other, issue, other, 'Last message.']}
        def paint(width, height):
            canvas.resize(width, height)
            image = QImage(width, height, QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.white)
            with QPainter(image) as painter:
                canvas.draw_overlay(painter, np.eye(4), width, height)

        paint(960, 640)
        legend = canvas._section_warning_legend
        text = legend.doc.toPlainText()
        self.assertEqual(legend.messages, (issue, other, 'Last message.'))
        self.assertEqual(text.count(issue), 1)
        self.assertEqual(text.count(other), 1)
        self.assertLessEqual(legend.doc.size().height(), legend.body.height())
        paint(276, 190)
        self.assertFalse(legend.bar.isHidden())
        self.assertTrue(canvas.rect().contains(legend.panel))
        pos = QPointF(legend.body.center())
        event = QWheelEvent(pos, pos, QPoint(0, -10000), QPoint(), Qt.MouseButton.NoButton,
                            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        canvas.wheelEvent(event)
        self.assertEqual(legend.bar.value(), legend.bar.maximum())
        self.assertLessEqual(legend.doc.size().height()-legend.bar.value(), legend.body.height()+1)
        canvas.show_opensees_sections = False
        paint(276, 190)
        self.assertTrue(legend.bar.isHidden() and legend.panel.isEmpty())
        self.assertIsNone(legend.doc)


if __name__ == '__main__':
    unittest.main()
