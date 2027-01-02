from app.graphic.opensees_section_plan import build_section_overlay
from core.opensees_port.OS_OP import OpenCivilToOpenSees, ops
from core.opensees_port.os_case_scope import case_patterns
from tests.test_opensees_section_plan import display_model


def test_member_splits_and_unsupported_patterns_follow_requested_chain():
    raw = display_model(integration="Lobatto")
    base,target = raw["load_cases"]
    base["loads"] = [["Axial", 1]]
    target["nl_params"]["continue_from_case"] = base["name"]
    raw["load_patterns"].append({"name":"Unused", "auto_lateral":"Auto", "sw_mult":0})
    point={"element_id":1,"pattern":"Unused","type":"member_point","force":1.0,
           "dist":.5,"is_rel":True,"coord":"Global","dir":"X","l_type":"Force"}
    raw["loads"].append(point)
    def count():
        converter=OpenCivilToOpenSees(raw)
        try:
            converter.configure_nonlinear("Corotational",target["opensees"])
            converter.build_model(target["name"])
            assert not converter.unsupported
            return len(converter.split_info[1]["ele_tags"])
        finally:ops.wipe()
    assert case_patterns(raw["load_cases"],target["name"])=={"Axial"}
    assert count()==len(build_section_overlay(raw,target["name"])["frames"][0]["segments"])==1
    point["pattern"]="Axial"
    assert count()==len(build_section_overlay(raw,target["name"])["frames"][0]["segments"])==2


def test_export_warning_scope_for_selected_case(tmp_path):
    from core.opensees_port.python_export import export_opensees_package
    raw=display_model(integration="Lobatto")
    raw["load_patterns"].append({"name":"unused","sw_mult":0,"auto_lateral":"Auto"})
    manifest=export_opensees_package(raw,tmp_path/"package",[raw["load_cases"][0]["name"]])
    assert not any("auto-lateral" in warning for warning in manifest["warnings"])
