"""Opt-in longitudinal spacing for rectangular OpenSees columns."""
import json
import math
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from app.dialogs.reinforcement_dialog import ReinforcementDialog
from core.mander_model import rectangular_confinement
from core.opensees_port.os_confinement import calculate_confinement
from core.opensees_port.os_nonlinear import (ConfinementError, NonlinearSectionBuilder,
                                            build_mander_for_section)
from core.properties import ReinforcementData
from core.reinforcement_geometry import section_tie_geometry
from test_opensees_python_export import cyclic_column_model


class LongitudinalBarGapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.data = cyclic_column_model()
        self.section = self.data["sections"][0]
        self.bars = self.section["reinforcement"]
        self.bars.update(num_bars_3dir=4, num_ties_3dir=4, num_ties_2dir=3,
                         long_bar_gaps_local3=[.115, .078, .115])

    def coordinates(self):
        plan = NonlinearSectionBuilder(self.data).plan_section(self.section["name"])
        return {(round(y, 9), round(z, 9)) for y, z, _ in plan.bars}

    def test_use_gaps_in_local_3_and_keep_local_2_uniform(self):
        expected = {(y, z) for y in (-.104, 0., .104) for z in (-.154, .154)}
        expected.update((y, z) for y in (-.104, .104) for z in (-.039, .039))
        self.assertEqual(self.coordinates(), expected)
        self.bars.pop("long_bar_gaps_local3")
        uniform = {round(.308 * i / 3 - .154, 9) for i in range(4)}
        self.assertEqual({z for _, z in self.coordinates()}, uniform)
        self.assertNotIn("long_bar_gaps_local3", ReinforcementData.from_dict(self.bars).to_dict())

    def test_bad_gaps_are_rejected_without_uniform_fallback(self):
        for gaps in ([.12, .075, .12], [.115, .193], [.15, .008, .15], [True, .07, .11],
                     [.11, math.nan, .11], None):
            with self.subTest(gaps=gaps):
                self.bars["long_bar_gaps_local3"] = gaps
                with self.assertRaisesRegex(ConfinementError, "bar gap"):
                    self.coordinates()

    def test_tie_stations_and_confinement_follow_the_bars(self):
        builder = NonlinearSectionBuilder(self.data)
        drawn = section_tie_geometry(self.section, self.bars, builder.dia)
        horizontal = [seg[0][1] for seg in drawn["segments"] if seg[0][1] == seg[1][1]]
        self.assertEqual(sorted(round(z, 9) for z in horizontal), [-.039, .039])
        steel = self.data["materials"][1]
        reinforcement = ReinforcementData.from_dict(self.bars)
        geometry = build_mander_for_section(self.section, reinforcement, builder.dia, steel, None, [])
        sr = calculate_confinement("SaatciogluRazvi", 30e6, geometry, builder.area, builder.dia)
        self.assertAlmostEqual(sr["sl_x"], .115)
        self.assertAlmostEqual(sr["sl_y"], .104)
        b, h, pitch = .232, .332, .12
        as_long = 10 * builder.area["D16"]
        wi2 = 2 * sum((gap - .016) ** 2 for gap in (.104, .104, .115, .078, .115))
        ke = (1 - wi2 / (6 * b * h)) * (1 - (pitch - .008) / (2 * b)) * (1 - (pitch - .008) / (2 * h))
        ke /= 1 - as_long / (b * h)
        self.assertAlmostEqual(rectangular_confinement(geometry, builder.area, effective_legs=True)[3], ke)

    def test_editor_round_trip_and_span_validation(self):
        model = SimpleNamespace(analysis_engine="opensees", rebar_sizes=self.data["rebar_sizes"],
                                materials={"Rebar": SimpleNamespace(mat_type="rebar")})
        editor = ReinforcementDialog(model, "rectangular", ReinforcementData.from_dict(self.bars),
                                     core_dims=(.232, .332))
        self.addCleanup(editor.close)
        self.assertEqual(editor.col_bar_gaps[3].text(), "0.115 0.078 0.115")
        self.assertEqual(editor.col_bar_gaps[2].text(), "")
        with patch("app.dialogs.reinforcement_dialog.QMessageBox.critical") as invalid:
            editor.col_bar_gaps[3].setText("0.12, 0.075, 0.12")
            editor._save()
            invalid.assert_called_once()
            self.assertIsNone(editor.result_data)
        editor.col_bar_gaps[3].setText("0.11, 0.088, 0.11")
        editor._save()
        saved = ReinforcementData.from_dict(json.loads(json.dumps(editor.result_data.to_dict())))
        self.assertEqual(saved.long_bar_gaps_local3, [.11, .088, .11])
        self.assertEqual(saved.long_bar_gaps_local2, [])
