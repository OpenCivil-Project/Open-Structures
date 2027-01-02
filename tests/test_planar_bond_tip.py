import copy
import json
import pytest
from core.opensees_port.OS_OP import run_opensees_nonlinear_static
from tests.test_opensees_section_plan import display_model

def planar_tip():
    model=display_model(integration="Lobatto")
    for c in model["load_cases"]:
        b=c["opensees"]; b.pop("bar_slip",None)
        b.update(relax_on_fail=False,member_options={"1":{"ends":{"J":{"anchorage":"assumed","fc_source":"assumed",
                    "fc_adj_Pa":21.4e6,"source":"test fixture: unmeasured adjoining concrete"}}}})
    model["load_cases"][-1]["opensees"].update(disp_history=[0.,1e-5,0.],path_mode="History Table",
                                    test_type="NormUnbalance",tolerance=1.,step_size=.00006)
    return model

def test_physically_free_planar_tip_transmits_force_and_checks_balance(tmp_path):
    m=planar_tip();p=tmp_path/"tip_results.json"
    assert run_opensees_nonlinear_static(m,str(p),"Cyclic")
    info=json.loads(p.read_bytes())["info"];bond,=info["opensees_bond_interfaces"]
    assert bond["end"]=="J" and bond["bars"] and info["opensees_equilibrium"]["status"]=="balanced"
    assert info["opensees_equilibrium"]["checked_increments"]>0 and not info["relaxed_steps"]
    assert max(abs(x) for x in info["opensees_history"]["V_N"])>0

def test_physically_restrained_tip_is_rejected(tmp_path):
    m=planar_tip();m["nodes"][-1]["restraints"][0]=True;p=tmp_path/"mixed_results.json"
    assert not run_opensees_nonlinear_static(m,str(p),"Cyclic")
    failure=json.loads(p.read_bytes())["info"]["failed_steps"][0]
    assert failure["outcome"]=="unsupported_mechanism" and "mixed restraints" in failure["reason"]
