                                                                                    
import sys, copy, io, contextlib
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import numpy as np
from core.opensees_port import OS_OP
from core.opensees_port.OS_OP import OpenCivilToOpenSees, load_oc_model

def run_case(mf, case='Cyclic', opensees_over=None, mat_over=None,
             nl_over=None, builder_over=None, shear_over=None):
    oc = copy.deepcopy(load_oc_model(mf))
    lcs = {l['name']: l for l in oc['load_cases']}
    if opensees_over: lcs[case].setdefault('opensees', {}).update(opensees_over)
    if shear_over and lcs[case]['opensees'].get('shear_spring'):
        lcs[case]['opensees']['shear_spring'].update(shear_over)
    if nl_over: lcs[case].setdefault('nl_params', {}).update(nl_over)
    if mat_over: mat_over(oc)
    chain, cur = [], case
    while cur:
        chain.insert(0, cur)
        lc = lcs[cur]
        cur = (lc.get('nl_params') or {}).get('continue_from_case') or lc.get('continue_from_case')
    rank = {"None": 0, "P-Delta": 1, "Large Displacements": 2}
    kinds = ["Linear", "PDelta", "Corotational"]
    worst = max(rank.get(lcs[c].get('geom_nonlin', 'None'), 0) for c in chain)
    blk = dict(OpenCivilToOpenSees.NL_DEFAULT_BLOCK); blk.update(lcs[case].get('opensees') or {})
    conv = OpenCivilToOpenSees(oc)
    conv.configure_nonlinear(kinds[worst],blk)
    for k, v in (builder_over or {}).items(): setattr(conv._nl_builder, k, v)
    with contextlib.redirect_stdout(io.StringIO()):
        conv.build_model(case)
        info = conv.run_nonlinear_static_chain(chain, lambda m, p: None, want_states=False)
    if info.get("failed") or (info.get("equilibrium") or {}).get("status")!="balanced":
        raise ValueError(f"Unscored nonlinear static run: {info.get('failed') or 'unverified equilibrium'}")
    h = info['history']; dof = info['control_dof']
    u = np.array(h['u']) * 1e3
    V = np.array([-b[dof - 1] for b in h['base']]) / 1e3
    return u, V, info, conv, oc
