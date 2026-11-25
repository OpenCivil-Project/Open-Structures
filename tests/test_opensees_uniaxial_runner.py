"""Emission and recorded geometry safeguards for opt-in rectangular strips."""

from __future__ import annotations

import copy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT, ROOT / "core/solver/linear_static"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from app.dialogs.opensees_fiber_mesh import build_fiber_cells
from core.opensees_port import OS_OP
from core.opensees_port.os_hinge_results import OpenSeesHingeRecorder
from core.opensees_port.os_staged import validate_opensees_stage
from tests.test_opensees_python_export import cyclic_column_model


class RecordingOps:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def record(*args):
            self.calls.append((name, args))
        return record


class UniaxialRunnerTests(unittest.TestCase):
    def test_opted_in_build_uses_live_dofs_in_both_directions_and_malformed_is_3d(self):
        plane = [True, False, True, False, True, False]
        for initial, changed, expected in ((plane, [True] * 6, [True] * 6),
                                           ([True] * 6, plane, plane),
                                           (plane, [False], [True] * 6),
                                           (plane, None, [True] * 6)):
            with self.subTest(initial=initial, changed=changed):
                data = cyclic_column_model()
                data["info"]["active_dofs"] = initial
                converter = OS_OP.OpenCivilToOpenSees(data)
                converter._nl_builder = SimpleNamespace(fiber_mesh_mode="uniaxial")
                data["info"]["active_dofs"] = changed
                with patch.object(OS_OP, "ops", RecordingOps()), \
                        patch.object(converter, "_collect_imposed"), \
                        patch.object(converter, "_build_nodes"), \
                        patch.object(converter, "_build_diaphragms"), \
                        patch.object(converter, "_build_elements"), \
                        patch.object(converter, "_check_unsupported_data"):
                    converter.build_model()
                self.assertEqual(converter.active_dofs, expected)

    def test_auxiliary_nodes_lock_inactive_dofs_only_for_opted_in_mesh(self):
        axes = OS_OP.element_local_axes((0., 0., 0.), (0., 0., 3.), 0.)
        for mode in ("grid", "uniaxial"):
            with self.subTest(mode=mode):
                data = cyclic_column_model()
                data["info"]["active_dofs"] = [True, False, True, False, True, False]
                converter = OS_OP.OpenCivilToOpenSees(data)
                calls = []
                converter._nl_builder = SimpleNamespace(
                    fiber_mesh_mode=mode,
                    add_slip_spring=lambda *args, **kwargs: calls.append((args, kwargs)) or True,
                    add_shear_spring=lambda *args, **kwargs: True,
                )
                converter._nl_bar_slip = converter._nl_shear = True
                converter._cur_local_axes, converter._cur_vecxz = axes, axes[1]
                converter._cur_L = 3.
                converter.slip_elements, converter.spring_nodes = [], []
                ops = RecordingOps()
                with patch.object(OS_OP, "ops", ops):
                    nodes = converter._slip_nodes(1, 2, data["sections"][0]["name"])
                self.assertNotEqual(nodes, (1, 2))
                self.assertIs(calls[0][1]["local_axes"], axes)
                fixes = [args for name, args in ops.calls if name == "fix"]
                self.assertEqual(len(fixes), 2 if mode == "uniaxial" else 0)
                for fix in fixes:
                    self.assertEqual(fix[1:], (0, 1, 0, 1, 0, 1))

    def test_member_emission_passes_effective_local_axes(self):
        data = cyclic_column_model()
        axes = OS_OP.element_local_axes((0., 0., 0.), (0., 0., 3.), 90.)
        converter = OS_OP.OpenCivilToOpenSees(data)
        converter._cur_local_axes = axes
        calls = []
        converter._nl_builder = SimpleNamespace(
            add_element=lambda *args, **kwargs: calls.append((args, kwargs)) or True,
        )
        converter._nl_hinge = "lobatto"
        converter._emit_beam(7, 1, 2, 1., 1., 1., 1., 1., 1., 1., 1., 1, "C")
        self.assertIs(calls[0][1]["local_axes"], axes)
        self.assertEqual(converter.nl_elements, [7])

    def test_recorder_uses_each_emitted_variant_and_draws_isolated_strip_cells(self):
        cells = {
            10: {"y": 0., "z": 0., "area": .08, "role": "core",
                 "polygon": [[-.2, -.1], [.2, -.1], [.2, .1], [-.2, .1]]},
            11: {"y": 0., "z": 0., "area": .08, "role": "core",
                 "polygon": [[-.1, -.2], [.1, -.2], [.1, .2], [-.1, .2]]},
        }
        built = {tag: {"plan": SimpleNamespace(cap_cells=[]), "tag": tag,
                       "mesh": {"policy": {"mode": "uniaxial", "bending_depth": depth},
                                "patches": [], "concrete_fiber_count": 1}}
                 for tag, depth in ((10, "local3"), (11, "local2"))}
        builder = SimpleNamespace(
            _built={"Shared": built[10]},
            built_for_element=lambda tag: built[tag],
            fiber_cells_for_built=lambda info: [cells[info["tag"]]],
        )
        converter = SimpleNamespace(
            _nl_builder=builder, nl_elements=[10, 11],
            elements={1: {"sec_name": "Shared"}},
            split_info={1: {"ele_tags": [10, 11]}},
        )

        class Ops:
            def eleResponse(self, tag, *args):
                if args == ("integrationPoints",):
                    return [.5]
                if args == ("integrationWeights",):
                    return [1.]
                cell = cells[tag]
                return [cell["y"], cell["z"], cell["area"], 100., 0., 0.]

        with patch.object(OpenSeesHingeRecorder, "_reinforcement_snapshot", return_value=None):
            recorder = OpenSeesHingeRecorder(converter, Ops())
        for tag, depth in ((10, "local3"), (11, "local2")):
            key = f"1:{tag}:1"
            self.assertEqual(recorder.sections[key]["fiber_mesh"]["policy"]["bending_depth"], depth)
            fibers, _, _ = recorder._fibers(key, tag, 1)
            self.assertEqual(fibers[0]["polygon"], cells[tag]["polygon"])
            polygon = build_fiber_cells(fibers, ["Concrete"])[0]
            expected = np.array(cells[tag]["polygon"])
            expected[:, 0] *= -1
            np.testing.assert_array_equal(polygon, expected)
        self.assertFalse(recorder.warnings)

    def test_default_recorded_metadata_and_fibers_have_no_new_mesh_fields(self):
        built = {"plan": SimpleNamespace(cap_cells=[]), "mesh": {"policy": {"mode": "grid"}}}
        builder = SimpleNamespace(_built={"C": built}, built_for_element=lambda tag: built)
        converter = SimpleNamespace(_nl_builder=builder, nl_elements=[1],
                                    elements={1: {"sec_name": "C"}}, split_info={1: {"ele_tags": [1]}})

        class Ops:
            def eleResponse(self, tag, *args):
                return [1.] if len(args) == 1 else [0., 0., .1, 10., 0., 0.]

        with patch.object(OpenSeesHingeRecorder, "_reinforcement_snapshot", return_value=None):
            recorder = OpenSeesHingeRecorder(converter, Ops())
        self.assertNotIn("fiber_mesh", recorder.sections["1:1:1"])
        fibers, _, _ = recorder._fibers("1:1:1", 1, 1)
        self.assertEqual(fibers, [{"y": 0., "z": 0., "area": .1, "material_tag": 10}])

    def test_retained_uniaxial_stage_rejects_dof_unlock_and_mesh_changes(self):
        data = cyclic_column_model()
        case = data["load_cases"][0]
        case.update(name="__staged__", opensees={"fiber_mesh_mode": "uniaxial"})
        data["load_cases"] = [case]
        data["info"]["active_dofs"] = [True, False, True, False, True, False]
        previous = copy.deepcopy(data)
        stage = {"method": "Nonlinear Static"}
        transition = {"previous_snapshot": previous, "actions": []}
        data["info"]["active_dofs"] = [True] * 6
        with self.assertRaisesRegex(ValueError, "unchanged active DOFs"):
            validate_opensees_stage(data, stage, transition, has_prior_nonlinear=True)
        data["info"]["active_dofs"] = previous["info"]["active_dofs"]
        case["opensees"]["strip_bending_depth"] = "local2"
        with self.assertRaisesRegex(ValueError, "unchanged integration, fiber mesh"):
            validate_opensees_stage(data, stage, transition, has_prior_nonlinear=True)


if __name__ == "__main__":
    unittest.main()
