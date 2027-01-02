"""Validate member overrides at both public input boundaries, using a desktop model that opens."""
import json
import re

import pytest

from core.api.adapter_cases import coerce_value
from core.model import LoadCase, StructuralModel
from core.opensees_port.os_bond import connection_settings
from core.properties import Material, RectangularSection


@pytest.fixture
def desktop_member(tmp_path):
    model = StructuralModel("Member settings")
    model.analysis_engine = "opensees"
    material = Material("Concrete", E=3.0e10, nu=0.2, density=2400., mat_type="Concrete")
    section = RectangularSection("Column", material, b=.3, h=.5)
    model.add_material(material)
    model.add_section(section)
    member = model.add_element(model.add_node(0., 0., 0.), model.add_node(0., 0., 3.), section)
    case = LoadCase("Cyclic", "Nonlinear Static")
    case.opensees = {"member_options": {str(member.id): {"integration": "Lobatto"}}}
    model.add_load_case(case)
    filename = tmp_path / "member.mf"
    model.save_to_file(str(filename))
    reopened = StructuralModel()
    reopened.load_from_file(str(filename))
    assert member.id in reopened.elements
    assert reopened.load_cases[case.name].opensees["member_options"][str(member.id)]["integration"] == "Lobatto"
    return filename, reopened, case.name, str(member.id)


@pytest.mark.parametrize(("member", "message"), [
    ({"intergration": "Lobatto"}, "intergration"),
    ({"allow_signed_hinge_radau": "true"}, "allow_signed_hinge_radau must be true or false"),
    ({"ends": {"J": {"enabled": "false"}}}, "ends.J.enabled must be true or false"),
    ({"ends": {"I": {"enabeld": False}}}, "enabeld"),
    ({"ends": {"X": {"enabled": False}}}, "ends key(s): X"),
])
def test_api_and_model_reader_reject_bad_member_settings(desktop_member, member, message):
    filename, model, case_name, key = desktop_member
    block = {"member_options": {key: member}}
    with pytest.raises(ValueError, match=re.escape(message)):
        coerce_value(model.load_cases[case_name], "opensees", block, model, "load_cases")

    saved = json.loads(filename.read_text(encoding="utf-8"))
    saved_case = next(case for case in saved["load_cases"] if case["name"] == case_name)
    saved_case["opensees"].update(block)
    filename.write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape(message)):
        StructuralModel().load_from_file(str(filename))


def test_legacy_switch_preserves_dormant_assignment_and_rejects_truthy_strings():
    member = {"ends": {"J": {"enabled": True, "source": "original connection"}}}
    options = connection_settings({"bar_slip": False, "member_options": {"1": member}})
    assert options["member_options"]["1"]["ends"]["J"] == {"enabled": False, "source": "original connection"}
    for key in ("bar_slip", "relax_on_fail", "safety_check", "equilibrium_recovery"):
        with pytest.raises(ValueError, match=key):
            connection_settings({key: "false"})


@pytest.mark.parametrize("invalid",[True,0,-1,1.5,"90",86401])
def test_rung_limit_rejected_at_api_and_file_boundaries(desktop_member,invalid):
    filename,model,case_name,_=desktop_member
    key="recovery_rung_timeout_seconds"
    with pytest.raises(ValueError,match=key):
        coerce_value(model.load_cases[case_name],"opensees",{key:invalid},model,"load_cases")
    saved=json.loads(filename.read_bytes())
    next(c for c in saved["load_cases"] if c["name"]==case_name)["opensees"][key]=invalid
    filename.write_text(json.dumps(saved),encoding="utf8")
    with pytest.raises(ValueError,match=key):
        StructuralModel().load_from_file(str(filename))
