"""Read-only runtime/catalog/source readiness audit; no analysis is executed."""
from __future__ import annotations
import csv
import hashlib
import importlib
import inspect
import json
import math
from pathlib import Path
import re
import sys

sys.dont_write_bytecode=True
PEER=Path(__file__).resolve().parent
REPOSITORY=PEER.parents[1]
for directory in (REPOSITORY,REPOSITORY/"core",REPOSITORY/"core"/"solver"/"linear_static",PEER):
    sys.path.insert(0,str(directory))


def main():
    output=PEER/"NATIVE_RUNTIME_READINESS.json"
    if output.exists():
        raise FileExistsError("Existing readiness report is protected")
    imports={}
    modules={}
    for name in ("numpy","scipy.sparse.linalg","data_manager","hinge_loader","fiber_section","fiber_hysteresis",
                 "nonlinear_engine","result_writer","peer_metrics_v2","build_peer_native_v2","run_peer_native_compact","tune_peer_native",
                 "core.opensees_port.os_materials"):
        module=importlib.import_module(name)
        modules[name]=module
        imports[name]={"imported":True,"file":str(Path(module.__file__).resolve()) if getattr(module,"__file__",None) else None}
    engine=modules["nonlinear_engine"]
    fs_module=modules["fiber_section"]
    catalog=modules["core.opensees_port.os_materials"]
    native_backbone_source=inspect.getsource(fs_module.get_material_backbone)
    entries=[]
    for kind,group in (("concrete",catalog.CONCRETE_MODELS),("steel",catalog.STEEL_MODELS)):
        for name,entry in group.items():
            entries.append({"kind":kind,"name":name,"emitter":entry["emit"].__name__,
                "auto_function":entry["auto"].__name__ if entry.get("auto") else None,
                "native_fiber_route_consumes_catalog_choice":False,
                "reason":"Native FiberSection dispatches stored User Defined/Mander/Park/Simple backbones and Takeda; it does not emit OpenSees catalog materials."})
    for name in ("os_concrete_model","os_steel_model","os_params"):
        if name in native_backbone_source:
            raise RuntimeError("Native dispatch changed; inspect catalog readiness before reporting")
    from build_peer_models import metadata_sections,value,NUMBER,integer
    from core.properties import ManderConfinementData
    from core.mander_model import rectangular_confinement,solve_confinement
    manifest=list(csv.DictReader((PEER/"specimens_manifest.csv").open(encoding="utf-8-sig")))
    fractional=[]
    for row in manifest[:253]:
        text=(PEER/row["folder"]/"metadata.txt").read_text(encoding="utf-8-sig")
        sections=metadata_sections(text)
        ties=sections.get("Transverse Reinforcement","")
        match=re.search(r"Number of Shear Legs:\s*([0-9.]+)",ties)
        if not match or float(match.group(1))==int(float(match.group(1))):
            continue
        info=sections.get("Specimen Information","")
        loading=sections.get("Loading","")
        def field(label,section):
            item=re.search(r"^"+re.escape(label)+r":[ \t]*([^\n]*)",section,re.M)
            return item.group(1).strip() if item else None
        fractional.append({"id":int(row["id"]),"folder":row["folder"],"reported_effective_shear_legs":match.group(1),
            "tie_layout":field("Type",ties),"comments":field("Comments",info),"P-D":field("P-D",loading),
            "source_sha256":hashlib.sha256((PEER/row["folder"]/"metadata.txt").read_bytes()).hexdigest()})
    source_row=next(row for row in manifest if int(row["id"])==41)
    text=(PEER/source_row["folder"]/"metadata.txt").read_text(encoding="utf-8-sig")
    sections=metadata_sections(text)
    geometry,steel,longitudinal,ties=[sections[k] for k in ("Geometry","Material Properties","Longitudinal Reinforcement","Transverse Reinforcement")]
    width=value(r"Width:\s*"+NUMBER,geometry,"width")*1e-3
    depth=value(r"Depth:\s*"+NUMBER,geometry,"depth")*1e-3
    tie_d=value(r"Bar Diameter:\s*"+NUMBER,ties,"tie diameter")*1e-3
    pitch=value(r"Hoop Spacing:\s*"+NUMBER,ties,"tie pitch")*1e-3
    directions=[]
    for label in ("Perpendicular to Load","Parallel to Load"):
        line=re.search(re.escape(label)+r":([^\n]*)",longitudinal).group(1)
        directions.append((value(r"Clear cover:\s*"+NUMBER,line,"cover")*1e-3,integer(r"Number of intermediate bars:\s*"+NUMBER,line,"intermediate count")+2))
    diameter=value(r"Diameter:\s*"+NUMBER,longitudinal,"longitudinal diameter")*1e-3
    fy=value(r"Transverse Steel:[\s\S]*?Yield Stress:\s*"+NUMBER,steel,"tie fy")*1e6
    fc=value(r"Concrete Strength:\s*"+NUMBER,steel,"fc")*1e6
    reported_legs=value(r"Number of Shear Legs:\s*"+NUMBER,ties,"effective shear legs")
    mander=ManderConfinementData(mander_type="Confined_Rect",source_mode="user",bar_size_mode="area",bar_area=math.pi*tie_d**2/4,
        num_x_legs=reported_legs,num_y_legs=reported_legs,x_leg_spacing=width-2*directions[0][0]-tie_d,
        y_leg_spacing=depth-2*directions[1][0]-tie_d,num_long_x=directions[0][1],num_long_y=directions[1][1],
        long_bar_size_rect="reported_long_area",confinement_fyh=fy,tie_spacing=pitch,tie_layout="rect",rho_s_scale=1)
    lookup={"reported_long_area":math.pi*diameter**2/4}
    raw=rectangular_confinement(mander,lookup)
    raw_strength=solve_confinement(mander,fc,lookup)
    integer_mander=ManderConfinementData.from_dict(mander.to_dict())
    integer_mander.num_x_legs=integer_mander.num_y_legs=int(reported_legs)
    truncated=rectangular_confinement(integer_mander,lookup)
    if raw!=truncated:
        raise RuntimeError("Native fractional handling changed; inspect the current implementation")
    report={"analysis_executed":False,"material_preview_executed":False,"imports":imports,
        "runtime_API":{"native_analysis":str(inspect.signature(engine.run_nonlinear_analysis)),
            "hinge_loader":str(inspect.signature(modules["hinge_loader"].build_hinge_elements)),
            "backbone":str(inspect.signature(fs_module.get_material_backbone)),
            "compact_controller":str(inspect.signature(modules["run_peer_native_compact"].run)),
            "native_tuner":str(inspect.signature(modules["tune_peer_native"].tune))},
        "native_catalog_choices":entries,"native_catalog_field_reads":False,
        "native_active_backbones":["User Defined strain/stress table","Mander (Exact)","Rebar Park","Rebar Simple","Steel Simple"],
        "native_cyclic_memory":["Takeda"],"fractional_sources":fractional,
        "fractional_count":len(fractional),
        "fractional_direct_runtime_probe":{"source_id":41,"reported_leg_value":reported_legs,
            "calculation_only_no_analysis":True,"passed_float_value":reported_legs,"effective_integer_value":int(reported_legs),
            "float_and_truncated_integer_outputs_exactly_equal":raw==truncated,
            "returned_fl_avg_fl_x_fl_y_ke_rho_s":raw,"returned_strength_context":raw_strength,
            "interpretation":"This is the current software's truncated calculation, not a valid3.4-leg specimen model. No source number was changed."},
        "fractional_alternate_mapping_ready":False,
        "fractional_reason":"Mander int casts both leg fields; rho_s_scale preserves ratio only and does not preserve leg-dependent arching ke. Altering bar_area also changes inferred tie diameter and vertical clear spacing. RD diagonal anchor geometry/clear-gap mapping is not established by effective3.4 alone; RO octagonal mapping is a different layout.",
        "software_hashes":{str(Path(module.__file__).resolve().relative_to(REPOSITORY)):hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
            for name,module in modules.items() if name in ("nonlinear_engine","hinge_loader","fiber_section","fiber_hysteresis","core.opensees_port.os_materials")}}
    with output.open("x",encoding="utf-8",newline="\n") as stream:
        json.dump(report,stream,ensure_ascii=False,indent=2,allow_nan=False)
        stream.write("\n")
    print(json.dumps({"output":str(output),"imports":len(imports),"catalog_entries":len(entries),"fractional_sources":len(fractional),
        "fractional_float_exactly_truncated":raw==truncated,"analyses":0,"material_previews":0}),flush=True)


if __name__=="__main__":
    main()
