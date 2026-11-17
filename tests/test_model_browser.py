"""Model-browser searches and assignment details must follow the live model."""

import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from core.loads import AreaGravityLoad, AreaUniformLoad, GroundDisplacement, MemberPointLoad
from core.mesh import Node
from core.model import MemberLoad, NodalLoad
from core.model_tree import ModelTreeDock, ModelTreeReader


def geometry(entity_id, label):
    return SimpleNamespace(id=entity_id, label=label)


class ModelBrowserReaderTests(unittest.TestCase):
    def test_overlapping_ids_show_only_the_correct_hosts_loads(self):
        joint = Node(1, 0, 0, 0)
        member = geometry(1, "Beam A")
        area = geometry(1, "Floor A")
        cable = geometry(1, "Cable A")
        tendon = geometry(1, "Tendon A")
        nodal = NodalLoad(1, "DEAD", fz=-10)
        displacement = GroundDisplacement(1, "LIVE", ux=0.001)
        frame = MemberLoad(1, "DEAD", wz=-20)
        point = MemberPointLoad(1, "LIVE", -5, 0.5, True, "Global", "Gravity", "Force")
        gravity = AreaGravityLoad(1, "DEAD", gz=-1)
        pressure = AreaUniformLoad(1, "LIVE", uniform_load=-4)
        cable_load = SimpleNamespace(cable_id=1, pattern_name="LIVE", value=-6)
        tendon_load = SimpleNamespace(tendon_id=1, pattern_name="LIVE", value=12)
        model = SimpleNamespace(
            loads=[nodal, frame, displacement, point, gravity, pressure, cable_load, tendon_load])
        reader = ModelTreeReader(model)
        for collection, obj, expected in (
            ("nodes", joint, [nodal, displacement]),
            ("elements", member, [frame, point]),
            ("area_elements", area, [gravity, pressure]),
            ("cables", cable, [cable_load]),
            ("tendons", tendon, [tendon_load]),
        ):
            with self.subTest(collection=collection):
                details = dict(reader.details_for(collection, 1, obj))
                self.assertEqual(details["Loads"], expected)
                self.assertTrue(all(actual is saved for actual, saved in zip(details["Loads"], expected)))

    def test_definitions_and_unloaded_geometry_do_not_inherit_matching_id_loads(self):
        assigned = NodalLoad(1, "DEAD", fz=-10)
        reader = ModelTreeReader(SimpleNamespace(loads=[assigned]))
        for collection in ("sections", "materials", "links", "load_patterns", "future_objects"):
            with self.subTest(collection=collection):
                self.assertNotIn("Loads", dict(reader.details_for(collection, 1, geometry(1, "Definition"))))
        self.assertNotIn("Loads", dict(reader.details_for("nodes", 2, Node(2, 0, 0, 0))))

    def test_object_owned_tendon_sources_remain_distinct_from_generated_frame_loads(self):
        source = {"pattern": "DEAD", "force": 25}
        tendon = SimpleNamespace(id=1, label="Prestress", loads=[source])
        generated = MemberLoad(1, "DEAD", wz=-15)
        reader = ModelTreeReader(SimpleNamespace(loads=[generated]))
        details = dict(reader.details_for("tendons", 1, tendon))
        self.assertIs(details["loads"], tendon.loads)
        self.assertNotIn("Loads", details)


class ModelBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def browser(self, model):
        window = SimpleNamespace(model=model)
        with patch("core.model_tree.apply_dock_style", lambda dock: None):
            dock = ModelTreeDock(window)
        self.addCleanup(dock.deleteLater)
        self.addCleanup(dock.close)
        dock.refresh()
        return dock, window

    def visible_ids(self, dock, collection):
        return [entity_id for (attr, entity_id), item in dock._id_to_item.items()
                if attr == collection and not item.isHidden() and not item.parent().isHidden()]

    def test_custom_geometry_labels_are_visible_and_searchable_with_id_retained(self):
        joint = Node(27, 0, 0, 0)
        joint.label = "West column base"
        dock, _ = self.browser(SimpleNamespace(nodes={27: joint, 83: Node(83, 1, 0, 0)}))
        self.assertEqual(dock._id_to_item[("nodes", 27)].text(0), "West column base (#27)")
        for query in ("west COLUMN", "#27", "27", "West column base (#27)"):
            with self.subTest(query=query):
                dock.search_box.setText(query)
                self.assertEqual(self.visible_ids(dock, "nodes"), [27])

    def test_definition_names_keep_existing_text_but_ids_and_labels_are_searchable(self):
        section = SimpleNamespace(name="RC 30x50", label="Transfer beam")
        dock, _ = self.browser(SimpleNamespace(sections={72: section, 90: {"name": "Steel"}}))
        self.assertEqual(dock._id_to_item[("sections", 72)].text(0), "RC 30x50")
        for query in ("rc 30", "transfer", "#72"):
            with self.subTest(query=query):
                dock.search_box.setText(query)
                self.assertEqual(self.visible_ids(dock, "sections"), [72])

    def test_dictionary_labels_names_and_anonymous_records_remain_supported(self):
        model = SimpleNamespace(custom={
            "A": {"label": "Survey point"},
            "B": {"name": "Named record", "label": "Alternative"},
            "C": {},
            "D": {"id": "Legacy identifier"},
        })
        dock, _ = self.browser(model)
        self.assertEqual(dock._id_to_item[("custom", "A")].text(0), "Survey point (#A)")
        self.assertEqual(dock._id_to_item[("custom", "B")].text(0), "Named record")
        self.assertEqual(dock._id_to_item[("custom", "C")].text(0), "#C")
        dock.search_box.setText("alternative")
        self.assertEqual(self.visible_ids(dock, "custom"), ["B"])
        dock.search_box.setText("legacy identifier")
        self.assertEqual(self.visible_ids(dock, "custom"), ["D"])

    def test_active_filter_survives_refresh_and_uses_changed_live_labels(self):
        first, second = Node(1, 0, 0, 0), Node(2, 1, 0, 0)
        first.label, second.label = "West base", "East base"
        model = SimpleNamespace(nodes={1: first, 2: second})
        dock, _ = self.browser(model)
        dock.search_box.setText("west")
        self.assertEqual(self.visible_ids(dock, "nodes"), [1])
        first.label, second.label = "North base", "West base"
        model.nodes[3] = geometry(3, "West roof")
        dock.refresh()
        self.assertEqual(dock.search_box.text(), "west")
        self.assertEqual(self.visible_ids(dock, "nodes"), [2, 3])
        self.assertTrue(dock._id_to_item[("nodes", 2)].parent().isExpanded())

    def test_active_filter_follows_replaced_model_and_removes_stale_searches(self):
        dock, window = self.browser(SimpleNamespace(nodes={1: geometry(1, "West")}))
        dock.search_box.setText("west")
        window.model = SimpleNamespace(nodes={4: geometry(4, "East")})
        dock.refresh()
        self.assertEqual(self.visible_ids(dock, "nodes"), [])
        self.assertTrue(dock._id_to_item[("nodes", 4)].parent().isHidden())
        dock.search_box.clear()
        self.assertEqual(self.visible_ids(dock, "nodes"), [4])

    def test_category_search_shows_all_hosts_without_matching_count_as_an_id(self):
        dock, _ = self.browser(SimpleNamespace(nodes={2: Node(2, 0, 0, 0), 7: Node(7, 1, 0, 0)}))
        dock.search_box.setText("joints")
        self.assertEqual(self.visible_ids(dock, "nodes"), [2, 7])
        dock.search_box.setText("2")
        self.assertEqual(self.visible_ids(dock, "nodes"), [2])

    def test_filtering_preserves_existing_mixed_selection_and_entity_payloads(self):
        dock, _ = self.browser(SimpleNamespace(
            nodes={1: geometry(1, "West base")}, elements={1: geometry(1, "East beam")}))
        dock.sync_selection(sel_nodes=[1], sel_elems=[1])
        before = dock.selected_entity_ids()
        dock.search_box.setText("west")
        self.assertTrue(dock._id_to_item[("nodes", 1)].isSelected())
        self.assertTrue(dock._id_to_item[("elements", 1)].isSelected())
        self.assertEqual(dock._id_to_item[("elements", 1)].data(0, Qt.ItemDataRole.UserRole),
                         ("entity", "elements", 1))
        dock.search_box.clear()
        self.assertEqual(dock.selected_entity_ids(), before)
        requests = []
        dock.selection_requested.connect(requests.append)
        dock._on_item_clicked(dock._id_to_item[("nodes", 1)], 0)
        self.assertEqual(requests[0]["nodes"], [1])
        self.assertEqual(requests[0]["elements"], [1])


if __name__ == "__main__":
    unittest.main()
