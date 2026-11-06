"""The fallback solid benchmark remains an ordinary editable frame model."""

import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from core.model import StructuralModel
from core.units import unit_registry
from core.solver.solid_elements.frame_case import resolve_case_chain


class ExistingBeamFixtureTests(unittest.TestCase):
    def test_normal_model_load_save_preserves_grid_beam_rebar_loads_and_case_chain(self):
        root=Path(__file__).resolve().parents[1]
        fixture=root/"tests"/"fixtures"/"solid_existing_beam.mf"
        actual=root/"validation"/"solid_nonlinear"/"nonlinearstatic.mf"
        fixture_bytes=fixture.read_bytes()
        raw=json.loads(fixture_bytes)
        actual_hash=hashlib.sha256(actual.read_bytes()).hexdigest() if actual.exists() else None
        if actual.exists():
            self.assertEqual(raw["grid"],json.loads(actual.read_bytes())["grid"])
        previous_units=unit_registry.current_unit_label
        self.addCleanup(unit_registry.set_unit_system,previous_units)
        model=StructuralModel("Fixture load")
        with contextlib.redirect_stdout(io.StringIO()):
            model.load_from_file(str(fixture))
        self.assertEqual(set(model.nodes),{node["id"] for node in raw["nodes"]})
        self.assertEqual(set(model.elements),{element["id"] for element in raw["elements"]})
        for axis in ("x","y","z"):
            self.assertEqual(getattr(model.grid,axis+"_lines"),raw["grid"][axis+"_lines"])
        for section in raw["sections"]:
            loaded=model.sections[section["name"]]
            self.assertEqual((loaded.b,loaded.h),(section["b"],section["h"]))
            for key,value in section["reinforcement"].items():
                self.assertEqual(getattr(loaded.reinforcement,key),value)
        self.assertEqual(model.rebar_sizes,raw["rebar_sizes"])
        for case in raw["load_cases"]:
            loaded=model.load_cases[case["name"]]
            self.assertEqual(loaded.geom_nonlin,case.get("geom_nonlin","None"))
            self.assertEqual([list(load) for load in loaded.loads],case["loads"])
            for key,value in case.get("nl_params",{}).items():
                self.assertEqual(getattr(loaded,key),value)
        with tempfile.TemporaryDirectory() as folder:
            saved=Path(folder)/"editable_beam.mf"
            with contextlib.redirect_stdout(io.StringIO()):
                model.save_to_file(str(saved))
                reloaded=StructuralModel("Fixture reload")
                reloaded.load_from_file(str(saved))
            saved_raw=json.loads(saved.read_bytes())
            self.assertEqual(saved_raw["grid"],raw["grid"])
            self.assertEqual(saved_raw["loads"],raw["loads"])
            self.assertEqual(saved_raw["nodes"],raw["nodes"])
            self.assertEqual(saved_raw["rebar_sizes"],raw["rebar_sizes"])
            self.assertEqual(set(reloaded.elements),set(model.elements))
            self.assertEqual([case["name"] for case in resolve_case_chain(saved_raw,"GRAV-3")],
                             ["GRAV","GRAV-1","GRAV-2","GRAV-3"])
            for original in raw["load_cases"]:
                case=next(case for case in saved_raw["load_cases"] if case["name"]==original["name"])
                for key,value in original.get("nl_params",{}).items():
                    self.assertEqual(case["nl_params"][key],value)
            for key in ("solid_elements","solid_analysis","solid_reinforcement","solid_prescribed_displacements"):
                self.assertNotIn(key,saved_raw)
        self.assertEqual(fixture.read_bytes(),fixture_bytes)
        if actual_hash is not None:
            self.assertEqual(hashlib.sha256(actual.read_bytes()).hexdigest(),actual_hash)


if __name__ == "__main__":
    unittest.main()
