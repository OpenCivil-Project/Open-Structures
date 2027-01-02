"""Regression tests for v0.8.60 release polish:
1. Recent project thumbnail capture on Save/Open, timestamp-preserving updates, and .mf backfill.
2. Link property & per-link display color defaults, persistence, undo/redo, and 3D VBO/LTHA rendering.
3. Consistent soft light-blue theme tokens in Light and Dark modes and dialog styling.
4. Removal of SAP2000/ETABS/CSI mentions across UI dialogs, app/, and README.md.
"""

import os
import re
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QApplication, QGroupBox

from app.commands import CmdAssignLinkColor, CmdUpdateLinkProperties
from app.dialogs.assign_joint_local_axis_dialog import AssignJointLocalAxisDialog
from app.dialogs.define_link_dialog import LinkManagerDialog, LinkPropertyDataDialog
from app.graphic._vbo_supports import build_boundary_visuals, build_ltha_spring_plates
from app.ui.theme import COLORS, DARK_COLORS, LIGHT_COLORS, set_theme
from core.io_manager import (
    RecentProjectsManager,
    render_model_thumbnail,
    render_project_file_thumbnail,
)
from core.model import StructuralModel
from core.properties import DEFAULT_LINK_COLOR, normalize_link_color, resolve_link_color


_APP = QApplication.instance() or QApplication([])


def _build_link_model():
    model = StructuralModel("LinkColorTest")
    n1 = model.add_node(0.0, 0.0, 0.0)
    n2 = model.add_node(3.0, 0.0, 3.0)
    n3 = model.add_node(6.0, 0.0, 0.0)
    model.link_properties["L_DEFAULT"] = {
        "mass": 0.0,
        "weight": 0.0,
        "r1": 0.0,
        "r2": 0.0,
        "r3": 0.0,
        "is_fixed": [False] * 6,
        "stiffness": np.diag([1e4, 0.0, 0.0, 0.0, 0.0, 0.0]),
        "damping": np.zeros((6, 6)),
    }
    model.link_properties["L_ORANGE"] = {
        "mass": 0.0,
        "weight": 0.0,
        "r1": 0.0,
        "r2": 0.0,
        "r3": 0.0,
        "is_fixed": [False] * 6,
        "stiffness": np.diag([2e4, 0.0, 0.0, 0.0, 0.0, 0.0]),
        "damping": np.zeros((6, 6)),
        "color": [1.0, 0.5, 0.0, 1.0],
    }
    model.links[1] = {"id": 1, "prop_name": "L_DEFAULT", "nodes": [n1.id, n2.id], "beta": 0.0}
    model.links[2] = {"id": 2, "prop_name": "L_ORANGE", "nodes": [n2.id, n3.id], "beta": 0.0}
    model.links[3] = {"id": 3, "prop_name": "L_ORANGE", "nodes": [n1.id], "beta": 0.0}
    return model


class TestLinkColors(unittest.TestCase):
    def test_defaults_and_normalization(self):
        self.assertEqual(normalize_link_color(None), list(DEFAULT_LINK_COLOR))
        self.assertEqual(normalize_link_color("#ff8000")[:3], [1.0, 128 / 255.0, 0.0])
        self.assertEqual(resolve_link_color({}, {}), [0.0, 0.0, 0.0, 1.0])
        self.assertEqual(
            resolve_link_color({"color": [0.1, 0.2, 0.3, 1.0]}, {"color": [1.0, 0.0, 0.0, 1.0]}),
            [0.1, 0.2, 0.3, 1.0],
        )

    def test_save_load_roundtrip_and_undo(self):
        model = _build_link_model()
        cmd = CmdAssignLinkColor(model, [1], [0.0, 0.8, 0.2, 1.0])
        cmd.redo()
        self.assertEqual(model.links[1]["color"], [0.0, 0.8, 0.2, 1.0])

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "links_color.mf")
            model.save_to_file(path)

            reloaded = StructuralModel("Reloaded")
            reloaded.load_from_file(path)
            self.assertEqual(reloaded.link_properties["L_DEFAULT"]["color"], [0.0, 0.0, 0.0, 1.0])
            self.assertEqual(reloaded.link_properties["L_ORANGE"]["color"], [1.0, 0.5, 0.0, 1.0])
            self.assertEqual(reloaded.links[1]["color"], [0.0, 0.8, 0.2, 1.0])
            self.assertNotIn("color", reloaded.links[2])

        cmd.undo()
        self.assertNotIn("color", model.links[1])

    def test_vbo_and_ltha_link_colors(self):
        model = _build_link_model()
        model.links[1]["color"] = [0.2, 0.6, 0.9, 1.0]
        mesh_item, line_item = build_boundary_visuals(
            model.nodes, links_dict=model.links, link_props=model.link_properties, scale=0.1
        )
        self.assertIsNotNone(mesh_item)
        self.assertIsNotNone(line_item)
        cols = np.asarray(line_item.color)
        # Should contain both the custom per-link blue and property orange (not just black)
        has_blue = np.any(np.all(np.isclose(cols[:, :3], [0.2, 0.6, 0.9], atol=1e-3), axis=1))
        has_orange = np.any(np.all(np.isclose(cols[:, :3], [1.0, 0.5, 0.0], atol=1e-3), axis=1))
        self.assertTrue(has_blue)
        self.assertTrue(has_orange)

        plate_mesh = build_ltha_spring_plates(
            model.nodes, links_dict=model.links, link_props=model.link_properties, scale=0.1
        )
        self.assertIsNotNone(plate_mesh)

    def test_link_property_dialogs(self):
        model = _build_link_model()
        dlg = LinkPropertyDataDialog(prop_name="L_NEW", prop_data={"color": [0.25, 0.5, 0.75, 1.0]})
        self.assertEqual(dlg.selected_color, [0.25, 0.5, 0.75, 1.0])
        si = dlg._extract_si_from_ui()
        self.assertEqual(si["color"], [0.25, 0.5, 0.75, 1.0])
        dlg.close()

        mgr = LinkManagerDialog(model)
        self.assertEqual(mgr.list_widget.count(), 2)
        mgr.close()


class TestRecentProjectThumbnails(unittest.TestCase):
    def test_open_save_backfill_and_update_thumbnail(self):
        model = _build_link_model()
        with tempfile.TemporaryDirectory() as tmp:
            mf_path = os.path.join(tmp, "sample_links.mf")
            model.save_to_file(mf_path)

            # Live and disk offscreen renderers both return crisp non-null QImages
            live_img = render_model_thumbnail(model)
            self.assertIsNotNone(live_img)
            self.assertFalse(live_img.isNull())
            disk_img = render_project_file_thumbnail(mf_path)
            self.assertIsNotNone(disk_img)
            self.assertFalse(disk_img.isNull())

            mgr = RecentProjectsManager(storage_dir=os.path.join(tmp, "cache"))
            # Open with image=None must still generate a fallback thumbnail
            self.assertTrue(mgr.record_project(mf_path, project_name=model.name, image=None, saved=False))
            items = mgr.get_recent_projects()
            self.assertEqual(len(items), 1)
            self.assertTrue(os.path.isfile(items[0]["thumbnail"]))
            opened_ts = items[0]["last_opened"]

            # update_thumbnail refreshes preview without mutating timestamps
            custom_img = QImage(64, 36, QImage.Format.Format_ARGB32)
            custom_img.fill(QColor("#123456"))
            self.assertTrue(mgr.update_thumbnail(mf_path, custom_img))
            items2 = mgr.get_recent_projects()
            self.assertEqual(items2[0]["last_opened"], opened_ts)
            self.assertTrue(os.path.isfile(items2[0]["thumbnail"]))

            # Deleting thumbnail file on disk -> get_recent_projects lazily backfills from .mf
            os.remove(items2[0]["thumbnail"])
            items3 = mgr.get_recent_projects()
            self.assertTrue(os.path.isfile(items3[0]["thumbnail"]))


class TestThemeAndBranding(unittest.TestCase):
    def test_soft_blue_theme_tokens_and_switching(self):
        self.assertEqual(LIGHT_COLORS["accent_bg"], "#D6E4F0")
        self.assertEqual(DARK_COLORS["accent_bg"], "#263849")
        self.assertEqual(DARK_COLORS["accent_border"], "#3B5B7A")

        set_theme("Dark")
        self.assertEqual(COLORS["accent_bg"], "#263849")
        self.assertEqual(COLORS["selection_bg"], "#263849")

        set_theme("Light")
        self.assertEqual(COLORS["accent_bg"], "#D6E4F0")
        self.assertEqual(COLORS["selection_bg"], "#D6E4F0")

    def test_joint_local_axis_dialog_has_no_sap2000_text(self):
        dlg = AssignJointLocalAxisDialog()
        titles = [gb.title() for gb in dlg.findChildren(QGroupBox)]
        for t in titles:
            self.assertNotIn("sap2000", t.lower())
            self.assertNotIn("etabs", t.lower())
        dlg.close()

    def test_no_commercial_branding_in_app_or_readme(self):
        pat = re.compile(r"sap\s*2000|etabs|csibridge|\bcsi\b", re.I)
        hits = []
        for dp, dn, fn in os.walk(os.path.join(ROOT, "app")):
            dn[:] = [d for d in dn if d != "__pycache__"]
            for f in fn:
                if not f.endswith(".py"):
                    continue
                p = os.path.join(dp, f)
                with open(p, encoding="utf-8", errors="ignore") as fh:
                    txt = fh.read()
                if pat.search(txt):
                    hits.append(p)
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8", errors="ignore") as fh:
            readme = fh.read()
        if pat.search(readme):
            hits.append("README.md")
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
