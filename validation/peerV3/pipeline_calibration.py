"""Predeclared calibration design. Only explicitly listed, unreported properties can vary."""
from copy import deepcopy
from itertools import combinations
from math import isfinite

from validation.peerV3.run_specimen import materials
from validation.peerV3.pipeline_common import CAP, signature

# Order, candidates and cap are fixed before any analysis; ties retain the earlier attempt.
GRID = {
    "concrete": ("Concrete01", "Concrete02", "Concrete04", "Concrete07", "ConcreteCM"),
    "steel": ("ReinforcingSteel", "Steel02", "ElasticPP"),
    "hardening_onset": (.008, .015, .025), "ultimate_strain": (.06, .09, .12),
    "peak_strain": (.0018, .002, .0025), "cover_endpoint": (.004, .005, .008),
    "confinement": ("Mander", "ModifiedKentPark", "SaatciogluRazvi"),
    "core_endpoint": ("inherited", -.015, -.025, -.035),
    "concrete_tension": ("model default", "no tension"),
}
CONCRETE={"concrete":"os_concrete_model","peak_strain":"eps_c0","cover_endpoint":"eps_cu",
          "confinement":"os_confinement_model"}
STEEL={"steel":"os_steel_model","hardening_onset":"rebar_eps_sh","ultimate_strain":"rebar_eps_su"}
BOND_MPA=21.4
SLIP_LAWS=("stiff","full","scaled")
def optional_plan():
    return [("optional assumed bond",{"bond_assumption_MPa":BOND_MPA,"slip_section_concrete":law}) for law in SLIP_LAWS]

UNT = ("Lobatto 3","Lobatto 5","Lobatto 7","CantileverRadau")
def settings(model):
    concrete,steel=materials(model); c=concrete["nonlinear"]; s=steel["nonlinear"]
    b=model["load_cases"][-1]["opensees"]
    return {**{k:c[v] for k,v in CONCRETE.items()},**{k:s[v] for k,v in STEEL.items()},
            "core_endpoint":c["core_eps_cu_user"] if c["core_eps_cu_mode"]=="User" else "inherited",
            "concrete_tension":"no tension" if c.get("os_params",{}).get("ft") == 0. else "model default",
            "integration":("Lobatto "+str(b["n_int_pts"])) if b["integration"]=="Lobatto" else b["integration"]}

def singles(model):
    baseline=settings(model);grid=dict(GRID)
    if model["peer_v3"]["mechanisms"]["source"]["configuration"] not in {"Double Ended","Cantilever"}:
        grid["integration"]=UNT
    return [("baseline",{})]+[("single",{k:v}) for k,values in grid.items() for v in values if baseline[k]!=v]

def scored(row):
    return (row.get("status") in ("passed","scored miss") and row.get("equilibrium")=="balanced" and
            row.get("coverage")==1 and all(type(row.get(k)) in (float,int) and isfinite(row[k]) and row[k]>=0
                                           for k in ("force_error","energy_error")))

def rank(row):
    return (row["force_error"]+row["energy_error"],max(row["force_error"],row["energy_error"]),row["attempt"])

def combination_plan(rows, budget):
    # Best complete single trial for each dimension. Pairs precede triples; no feedback inside this stage.
    if budget<=0:return []
    winners={}
    for row in sorted((r for r in rows if r["phase"]=="single" and scored(r)),key=rank):
        k,=row["settings"]
        winners.setdefault(k,row["settings"])
    out=[]
    for count in (2,3):
        for group in combinations(winners.values(),count):
            out.append(("combination",{k:v for choice in group for k,v in choice.items()}))
            if len(out)==budget:return out
    return out

def select(rows):
    eligible=[r for r in rows if scored(r)]
    passes=[r for r in eligible if max(r["force_error"],r["energy_error"])<=.15]
    winner=min(passes or eligible,key=rank) if eligible else None
    return winner, ("accepted" if passes else "best calibrated, not accepted" if winner else "no scored attempt")

def candidate(base,changes):
    """Start each attempt from the independently prepared CALIBRATED baseline."""
    if base["peer_v3"]["label"]!="CALIBRATED":raise ValueError("Calibration baseline label required")
    m=deepcopy(base)
    c,s=(mat["nonlinear"] for mat in materials(m))
    if "slip_section_concrete" in changes or "bond_assumption_MPa" in changes:
        if set(changes)!={"slip_section_concrete","bond_assumption_MPa"} or changes["bond_assumption_MPa"]!=BOND_MPA or changes["slip_section_concrete"] not in SLIP_LAWS:
            raise ValueError("Optional bond branch requires the declared strength and slip-section concrete law")
    if set(changes)-set(GRID)-{"integration","bond_assumption_MPa","slip_section_concrete"}:raise ValueError("Undeclared calibration setting")
    for k,v in changes.items():
        if k in GRID and v not in GRID[k]:raise ValueError(f"Out-of-grid value for {k}")
        if k=="confinement":
            # Applicability of a transverse geometry is independent of the later material trial.
            # The chosen law's strain compatibility is separately checked by native construction.
            checks=base["peer_v3"].get("confinement_preflight",{}).get("candidates",{})
            if v in checks and checks[v].get("supported_geometry") is False:
                raise ValueError(f"Source cage cannot support {v}: {checks[v].get('geometry_reason','unavailable')}")
        if k in CONCRETE:c[CONCRETE[k]]=v
        elif k in STEEL:s[STEEL[k]]=v
        elif k=="core_endpoint":
            c["core_eps_cu_mode"]="Mander" if v=="inherited" else "User"
            if v!="inherited":c["core_eps_cu_user"]=v
        elif k=="concrete_tension":
            if v=="no tension":c.setdefault("os_params",{})["ft"]=0.
            else:c.setdefault("os_params",{}).pop("ft",None)
        elif k=="integration":
            rig=m["peer_v3"]["mechanisms"]["source"]["configuration"]
            if rig in ("Double Ended","Cantilever") or v not in UNT:raise ValueError("Fixed integration decision")
            for case in m["load_cases"]:
                b=case["opensees"]
                if v.startswith("Lobatto "):b.update(integration="Lobatto",n_int_pts=int(v.split()[1]))
                else:
                    if materials(m)[1]["fu"]<=0:raise ValueError("Automatic one-end hinge requires measured fu")
                    b.update(integration="CantileverRadau",hinge_length=0.,hinge_end="Supported",hinge_interior_points=1)
        elif k=="bond_assumption_MPa":
            if v!=BOND_MPA:raise ValueError("Unregistered adjoining concrete strength")
            if m["peer_v3"]["mechanisms"]["bond"]["applicability"]=="no":raise ValueError("Splice/anchorage outside this law")
            for case in m["load_cases"]:
                b=case["opensees"]; b.pop("bar_slip",None); b["slip_concrete"]=changes["slip_section_concrete"]
                for frame in m["elements"]:
                    opt=b.setdefault("member_options",{}).setdefault(str(frame["id"]),{})
                    opt["ends"]={"I":{"enabled":True,"anchorage":"assumed","fc_source":"assumed","fc_adj_Pa":v*1e6,
                                     "source":"CALIBRATED optional bond branch: assumed full base anchorage and 21.4 MPa adjoining concrete"}}
    return m

