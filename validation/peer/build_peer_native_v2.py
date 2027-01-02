"""New native builder overlay: zero-P observable and active core/tie choices.

The earlier helper and all software files are preserved. Derived user backbones
are ordinary native material definitions, not solver modifications.
"""
from __future__ import annotations
import argparse
import inspect
import json
import sys
sys.dont_write_bytecode = True
from pathlib import Path

PEER=Path(__file__).resolve().parent
sys.path.insert(0,str(PEER))
import build_peer_native as base
sys.path.insert(0,str(base.REPOSITORY / "core"))

# Reuse the exact earlier metadata parser, changing only its documented zero-P
# normalization gate in this NEW helper. No source text is rewritten on disk.
parser_source=inspect.getsource(base.load_rectangular_specimen)
old_gate='    if not pd or pd.group(1).strip().lower() not in ("shear provided", "feff provided"):\n'
new_gate='''    raw_pd = pd.group(1).strip() if pd else None
    raw_p = value(r"Axial Load:\\s*"+NUMBER, loading, "axial load for observable", minimum=0)
    standard_pd = raw_pd is not None and raw_pd.lower() in ("shear provided", "feff provided")
    zero_p_derived = not standard_pd and raw_p == 0
    derived_pd = raw_pd if standard_pd else "Shear provided"
    if not standard_pd and not zero_p_derived:
'''
old_field='"p_delta_source": pd.group(1).strip(), "pairs": rows, "source_facts": facts,'
new_field='"p_delta_source": derived_pd, "p_delta_source_raw": raw_pd, "zero_axial_observable_derivation": zero_p_derived, "pairs": rows, "source_facts": facts,'
if parser_source.count(old_gate)!=1 or parser_source.count(old_field)!=1:
    raise RuntimeError("Native v1 parser signature changed; preserve files and inspect the new route")
namespace=dict(vars(base))
exec(compile(parser_source.replace(old_gate,new_gate).replace(old_field,new_field),str(Path(__file__)),"exec"),namespace)
load_rectangular_specimen=namespace["load_rectangular_specimen"]
NativeMetadataError=base.NativeMetadataError
EXTRA_KEYS={"tie_eps_sh","tie_eps_su","core_postpeak_strain_scale"}


def build_model(folder,parameters=None):
    requested=dict(parameters or {})
    original_loader=base.load_rectangular_specimen
    try:
        base.load_rectangular_specimen=load_rectangular_specimen
        model=base.build_model(folder,{key:value for key,value in requested.items() if key not in EXTRA_KEYS})
    finally:
        base.load_rectangular_specimen=original_loader
    validation=model["peer_validation"]
    params=validation["trial_parameters"]
    params.update(tie_eps_sh=requested.get("tie_eps_sh",params["steel_eps_sh"]),
                  tie_eps_su=requested.get("tie_eps_su",params["steel_eps_su"]),
                  core_postpeak_strain_scale=requested.get("core_postpeak_strain_scale",1.0))
    if not 0<params["tie_eps_sh"]<params["tie_eps_su"] or params["core_postpeak_strain_scale"]<=0:
        raise ValueError("Tie strain endpoints/positive postpeak scale are invalid")
    core=next(mat for mat in model["materials"] if mat["name"]=="PEER_core")
    mander=core["nonlinear"]["mander"]
    mander.update(confinement_eps_sh=params["tie_eps_sh"],confinement_eps_su=params["tie_eps_su"])
    validation["constitutive_assumptions"].append("Native v2 separates chosen confining-tie hardening/ultimate strains from longitudinal strain choices. Mander tie energy uses these only when measured tie fu is available.")
    if params["core_postpeak_strain_scale"]!=1.0:
        from fiber_section import get_material_backbone
        lookup={r["id"]:r["area"] for r in model["rebar_sizes"]}
        points=get_material_backbone(core,lookup)
        peak=min(points,key=lambda p:p[1])[0]
        scale=params["core_postpeak_strain_scale"]
        transformed=[(peak+scale*(strain-peak) if strain<peak else strain,stress) for strain,stress in points]
        core["nonlinear"].update(curve_mode="User Defined",user_points=[[strain,stress,""] for strain,stress in transformed])
        validation["constitutive_assumptions"].append("core_postpeak_strain_scale selects an existing User Defined native core backbone derived from the current Mander table: compressive postpeak strains are scaled about the unchanged peak strain, all stresses/prepeak/tension points preserved. This is an explicit constitutive trial, not a measured ultimate strain or an inactive core_eps_cu UI override.")
    measured=validation["measured_geometry_materials"]
    validation["p_delta_source_raw"]=measured.get("p_delta_source_raw",measured["p_delta_source"])
    if measured.get("zero_axial_observable_derivation"):
        validation["comparison_force_quantity_derived"]="Shear: measured P==0 makes axial ram/P-Delta force correction identically zero"
        validation["constitutive_assumptions"].append("Source P-D label is preserved verbatim; with reported axial P exactly zero, all axial-ram and P-Delta force correction terms are exactly zero, so the supplied PEER force compares directly with shear. No source label or number was overwritten.")
        measured["p_delta_source"]=measured["p_delta_source_raw"]
    validation["engine_route"]="native_custom_finite_fiber_hinge_v2"
    validation["material_contexts"]={mat["name"]:{"native_backbone":mat["nonlinear"]["curve_mode"],
        "parametric_model":mat["nonlinear"].get("parametric_model"),"rebar_backbone":mat["nonlinear"].get("rebar_parametric_model"),
        "hysteresis_type":mat["nonlinear"].get("hysteresis_type"),"E":mat["E"],"fy":mat["fy"],"fu":mat["fu"],
        "mander":mat["nonlinear"].get("mander"),"user_point_count":len(mat["nonlinear"].get("user_points") or [])} for mat in model["materials"]}
    return model


def parameter_defaults(folder):
    return build_model(folder)["peer_validation"]["trial_parameters"]


write_model=base.write_model


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("folder")
    parser.add_argument("--output",required=True)
    parser.add_argument("--parameters")
    args=parser.parse_args()
    model=build_model(args.folder,json.loads(args.parameters) if args.parameters else None)
    write_model(args.output,model)
    print(json.dumps({"output":args.output,"specimen":model["peer_validation"]["specimen_id"],"parameters":model["peer_validation"]["trial_parameters"]}),flush=True)
