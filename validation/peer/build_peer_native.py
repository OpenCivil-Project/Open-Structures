"""Add-only ordinary native MF construction for metadata-defined RC rectangles.

Populated user hinge fibers preserve distinct bar sizes/materials and directional
covers. This helper does not alter OpenCivil or its nonlinear solver.
"""
from __future__ import annotations
import sys
sys.dont_write_bytecode = True
import argparse
import csv
import hashlib
import json
import math
import re
from pathlib import Path

PEER = Path(__file__).resolve().parent
REPOSITORY = PEER.parents[1]
sys.path.insert(0, str(REPOSITORY))
sys.path.insert(0, str(REPOSITORY / "core" / "solver" / "linear_static"))

import numpy as np
from core.properties import Material, ManderConfinementData, NonlinearMaterialData, RectangularSection
from core.reference_curve import make_reference_curve
from build_peer_models import metadata_sections, value, integer, specimen_id, material_dict, NUMBER, SpecimenBuildError
from audit_peer_resources import cells, NUMBER as SOURCE_NUMBER, inspect as inspect_source


class NativeMetadataError(SpecimenBuildError):
    """Source does not specify a defensible mapping for this native route."""


def source_pairs(path):
    raw = Path(path).read_bytes()
    if raw.startswith(b"UNAVAILABLE"):
        raise NativeMetadataError("source has no force-displacement Resources link")
    facts = inspect_source(raw)
    if facts["source_short"]:
        raise NativeMetadataError("source data incomplete after refetch; missing pairs cannot be fabricated")
    rows = []
    for line in raw.decode("utf-8").splitlines()[2:]:
        fields = cells(line)
        if len(fields) >= 2 and all(SOURCE_NUMBER.fullmatch(field) for field in fields[:2]):
            rows.append([float(field) for field in fields[:2]])
    if len(rows) < 3 or not max(abs(row[1]) for row in rows):
        raise NativeMetadataError("source has no usable nonzero experimental curve")
    return rows, facts


def load_rectangular_specimen(folder):
    folder = Path(folder).resolve()
    if folder.parent != PEER:
        raise ValueError("Specimen must be directly under validation/peer")
    text = (folder / "metadata.txt").read_text(encoding="utf-8-sig")
    sections = metadata_sections(text)
    info, material, geometry, loading, longitudinal, ties = [sections.get(k, "") for k in (
        "Specimen Information", "Material Properties", "Geometry", "Loading", "Longitudinal Reinforcement", "Transverse Reinforcement")]
    name = re.search(r"^Name:\s*(.+)$", info, re.M)
    kind = re.search(r"^Type:\s*(.+)$", info, re.M)
    if not name or not kind or kind.group(1).strip().lower() != "rectangular":
        raise NativeMetadataError("this native helper currently covers reported rectangular sections; custom fibers exist for other shapes but detailed polygons/rings must be mapped separately")
    comments = re.search(r"^Comments:[ \t]*(.*)$", info, re.M)
    comment = comments.group(1).strip() if comments else ""
    if re.search(r"eccentric|biaxial|bidirectional|bi-directional|variable axial|varying axial|axial[^\n]{0,30}vari|lap[- ]splice|hollow|multiple ring", comment, re.I):
        raise NativeMetadataError("metadata does not specify this native route's required loading/geometry/anchorage detail: " + comment)
    pd = re.search(r"^P-D:\s*(.+)$", loading, re.M)
    if not pd or pd.group(1).strip().lower() not in ("shear provided", "feff provided"):
        raise NativeMetadataError("P-D observable/axial ram geometry is absent or unsupported by the present mapping")
    rows, facts = source_pairs(folder / "force_displacement.txt")
    spec = {"name": name.group(1), "id": specimen_id(folder, text), "folder": str(folder), "comments": comment,
            "p_delta_source": pd.group(1).strip(), "pairs": rows, "source_facts": facts,
            "metadata_sha256": hashlib.sha256((folder / "metadata.txt").read_bytes()).hexdigest()}
    for key, pattern, source, scale, minimum in (
        ("fc", r"Concrete Strength:\s*"+NUMBER, material, 1e6, 1e-9),
        ("P", r"Axial Load:\s*"+NUMBER, loading, 1e3, 0),
        ("L", r"L-Inflection:\s*"+NUMBER, geometry, 1e-3, 1e-9),
        ("b", r"Width:\s*"+NUMBER, geometry, 1e-3, 1e-9),
        ("h", r"Depth:\s*"+NUMBER, geometry, 1e-3, 1e-9),
        ("corner_d", r"Diameter:\s*"+NUMBER+r"\s*\(mm\)\s*corner", longitudinal, 1e-3, 1e-9),
        ("tie_d", r"Bar Diameter:\s*"+NUMBER, ties, 1e-3, 1e-9),
        ("tie_spacing", r"Hoop Spacing:\s*"+NUMBER, ties, 1e-3, 1e-9),
    ):
        spec[key] = value(pattern, source, key, minimum=minimum)*scale
    spec["num_bars"] = integer(r"Number of Bars:\s*"+NUMBER, longitudinal, "bar count", minimum=4)
    spec["tie_legs"] = integer(r"Number of Shear Legs:\s*"+NUMBER, ties, "reported shear legs", minimum=2)
    for label, axis in (("Perpendicular to Load", "b"), ("Parallel to Load", "h")):
        row = re.search(re.escape(label)+r":([^\n]*)", longitudinal)
        if not row:
            raise NativeMetadataError("missing directional bar count and cover: " + label)
        spec["cover_"+axis] = value(r"Clear cover:\s*"+NUMBER, row.group(1), "cover_"+axis, minimum=0)*1e-3
        spec["intermediate_"+axis] = integer(r"Number of intermediate bars:\s*"+NUMBER, row.group(1), "intermediate_"+axis)
    expected = 4+2*(spec["intermediate_b"]+spec["intermediate_h"])
    if expected != spec["num_bars"]:
        raise NativeMetadataError(f"reported total {spec['num_bars']} differs from perimeter-face count {expected}; exact additional layers/locations not supplied")
    steel = re.search(r"Longitudinal Steel:(.*)$", material, re.S)
    transverse = re.search(r"Transverse Steel:(.*?)(?:Longitudinal Steel:|$)", material, re.S)
    if not steel or not transverse:
        raise NativeMetadataError("missing steel metadata")
    spec["corner_fy"] = value(r"Corner Yield Stress:\s*"+NUMBER, steel.group(1), "corner fy", minimum=1e-9)*1e6
    corner_fu = value(r"Corner Yield Stress:[^\n]*Strength:\s*"+NUMBER, steel.group(1), "corner fu", minimum=1e-9, optional=True)
    spec["corner_fu"] = corner_fu*1e6 if corner_fu is not None else None
    spec["intermediate_d"] = spec["intermediate_fy"] = spec["intermediate_fu"] = None
    if spec["intermediate_b"]+spec["intermediate_h"]:
        spec["intermediate_d"] = value(r"\|\s*"+NUMBER+r"\s*\(mm\)\s*intermediate", longitudinal, "intermediate diameter", minimum=1e-9)*1e-3
        spec["intermediate_fy"] = value(r"Intermediate Yield Stress:\s*"+NUMBER, steel.group(1), "intermediate fy", minimum=1e-9)*1e6
        mid_fu = value(r"Intermediate Yield Stress:[^\n]*Strength:\s*"+NUMBER, steel.group(1), "intermediate fu", minimum=1e-9, optional=True)
        spec["intermediate_fu"] = mid_fu*1e6 if mid_fu is not None else None
    spec["tie_fy"] = value(r"Yield Stress:\s*"+NUMBER, transverse.group(1), "tie fy", minimum=1e-9)*1e6
    tie_fu = value(r"Strength:\s*"+NUMBER, transverse.group(1), "tie fu", minimum=1e-9, optional=True)
    spec["tie_fu"] = tie_fu*1e6 if tie_fu is not None else None
    layout = re.search(r"^Type:\s*([^\n]*)", ties, re.M)
    spec["tie_layout_source"] = layout.group(1) if layout else ""
    if "octagonal" in spec["tie_layout_source"].lower():
        spec["tie_layout"] = "rect_octagonal"
    elif "interlocking" in spec["tie_layout_source"].lower():
        spec["tie_layout"] = "rect_interlocking"
    elif "rectangular" in spec["tie_layout_source"].lower():
        spec["tie_layout"] = "rect"
    else:
        raise NativeMetadataError("confinement mapping for reported tie layout is not established: " + spec["tie_layout_source"])
    return spec


def rectangle_points(ylo, yhi, zlo, zhi, divisions, material):
    points, weights = np.polynomial.legendre.leggauss(divisions)
    return [{"area": (yhi-ylo)*(zhi-zlo)*wy*wz/4,
             "coord2": (zlo+zhi)/2+z*(zhi-zlo)/2,
             "coord3": (ylo+yhi)/2+y*(yhi-ylo)/2, "material": material}
            for y, wy in zip(points, weights) for z, wz in zip(points, weights)]


def fibers_from_metadata(spec, divisions):
    b,h,td = spec["b"],spec["h"],spec["tie_d"]
    cb,ch = b-2*spec["cover_b"]-td, h-2*spec["cover_h"]-td
    if cb <= 0 or ch <= 0:
        raise NativeMetadataError("cover and hoop dimensions leave no concrete core")
    xc = b/2-spec["cover_b"]-td-spec["corner_d"]/2
    zc = h/2-spec["cover_h"]-td-spec["corner_d"]/2
    if xc <= 0 or zc <= 0:
        raise NativeMetadataError("reported corner bars cannot fit inside section/ties")
    bars = [{"area": math.pi*spec["corner_d"]**2/4, "coord2": z, "coord3": y, "material": "PEER_corner"}
            for y in (-xc,xc) for z in (-zc,zc)]
    if spec["intermediate_d"] is not None:
        diameter = spec["intermediate_d"]
        area = math.pi*diameter**2/4
        for i in range(1,spec["intermediate_b"]+1):
            y = -xc+2*xc*i/(spec["intermediate_b"]+1)
            z = h/2-spec["cover_h"]-td-diameter/2
            bars += [{"area":area,"coord2":side*z,"coord3":y,"material":"PEER_intermediate"} for side in (-1,1)]
        for i in range(1,spec["intermediate_h"]+1):
            z = -zc+2*zc*i/(spec["intermediate_h"]+1)
            y = b/2-spec["cover_b"]-td-diameter/2
            bars += [{"area":area,"coord2":z,"coord3":side*y,"material":"PEER_intermediate"} for side in (-1,1)]
    if len(bars) != spec["num_bars"] or any(abs(f["coord3"]) >= cb/2 or abs(f["coord2"]) >= ch/2 for f in bars):
        raise NativeMetadataError("bar coordinates do not fit reported core/count")
    steel_area = sum(f["area"] for f in bars)
    net_area = cb*ch-steel_area
    net_iy = ch*cb**3/12-sum(f["area"]*f["coord3"]**2 for f in bars)
    net_iz = cb*ch**3/12-sum(f["area"]*f["coord2"]**2 for f in bars)
    if min(net_area,net_iy,net_iz) <= 0:
        raise NativeMetadataError("reported steel leaves nonpositive core area/inertia")
    core = rectangle_points(-cb/2,cb/2,-ch/2,ch/2,divisions,"PEER_core")
    sy = math.sqrt(net_iy/(net_area*cb**2/12))
    sz = math.sqrt(net_iz/(net_area*ch**2/12))
    for fiber in core:
        fiber["area"] *= net_area/(cb*ch)
        fiber["coord3"] *= sy
        fiber["coord2"] *= sz
    ncover = max(2,math.ceil(divisions/2))
    cover = []
    for ylo,yhi,zlo,zhi in ((-b/2,b/2,ch/2,h/2),(-b/2,b/2,-h/2,-ch/2),(-b/2,-cb/2,-ch/2,ch/2),(cb/2,b/2,-ch/2,ch/2)):
        cover += rectangle_points(ylo,yhi,zlo,zhi,ncover,"PEER_cover")
    fibers = bars+core+cover
    invariants = {"area":sum(f["area"] for f in fibers), "I_width":sum(f["area"]*f["coord3"]**2 for f in fibers),
                  "I_depth":sum(f["area"]*f["coord2"]**2 for f in fibers), "bar_area":steel_area, "bar_count":len(bars),
                  "core_net_area":net_area,"core_net_I_width":net_iy,"core_net_I_depth":net_iz}
    for actual,target in ((invariants["area"],b*h),(invariants["I_width"],h*b**3/12),(invariants["I_depth"],b*h**3/12)):
        if not math.isclose(actual,target,rel_tol=1e-12,abs_tol=1e-15):
            raise ValueError("Native quadrature does not preserve measured gross geometry")
    return fibers,invariants,(cb,ch)


def longitudinal_material(name, fy, fu, params):
    nl = NonlinearMaterialData(hysteresis_type="Takeda",rebar_parametric_model=params["rebar_backbone"],
                               rebar_eps_sh=params["steel_eps_sh"],rebar_eps_su=params["steel_eps_su"]).to_dict()
    if fu is None or fu <= fy:
        # A chosen no-hardening law uses measured fy; no ultimate strength is inserted.
        ey = fy/params["steel_E"]
        endpoint = params["steel_eps_su"]
        if endpoint <= ey:
            raise ValueError("Chosen steel strain endpoint must exceed yield strain")
        nl.update(curve_mode="User Defined",user_points=[[-endpoint,-fy,""],[-ey,-fy,""],[0,0,""],[ey,fy,""],[endpoint,fy,""]])
    return material_dict(name,"rebar",params["steel_E"],0.3,fy,fu or 0,nl)


def build_model(folder, parameters=None):
    spec = load_rectangular_specimen(folder)
    travel = sum(abs(b[0]-a[0]) for a,b in zip(spec["pairs"],spec["pairs"][1:]))/1000
    params = {"eps_c0":0.002,"cover_eps_cu":0.005,"concrete_popovics_r":2.0,"steel_E":200e9,"steel_eps_sh":0.015,
              "steel_eps_su":0.09,"rebar_backbone":"Park","rho_s_scale":1.0,"fiber_divisions":3,"hinge_length_ratio":0.08,
              "native_steps":max(500,min(5000,math.ceil(travel/0.00025))),"max_nr_iter":80,"iter_conv_tol":1e-5,
              "disp_control_tol":1e-8,"use_event_stepping":False,"residual_stiffness":1e-8,"use_line_search":False}
    if parameters:
        if set(parameters)-set(params):
            raise ValueError("Unknown native parameters: "+str(sorted(set(parameters)-set(params))))
        params.update(parameters)
    if params["fiber_divisions"] < 2 or int(params["fiber_divisions"]) != params["fiber_divisions"]:
        raise ValueError("fiber_divisions must be an integer >=2")
    if params["concrete_popovics_r"] <= 1 or not 0 < params["hinge_length_ratio"] <= 1:
        raise ValueError("Invalid constitutive r or hinge length ratio")
    fibers,invariants,(cb,ch) = fibers_from_metadata(spec,int(params["fiber_divisions"]))
    E = params["concrete_popovics_r"]/(params["concrete_popovics_r"]-1)*spec["fc"]/params["eps_c0"]
    mander = ManderConfinementData(mander_type="Confined_Rect",source_mode="user",bar_size_mode="area",bar_area=math.pi*spec["tie_d"]**2/4,
        num_x_legs=spec["tie_legs"],num_y_legs=spec["tie_legs"],x_leg_spacing=cb,y_leg_spacing=ch,
        num_long_x=spec["intermediate_b"]+2,num_long_y=spec["intermediate_h"]+2,long_bar_size_rect="PEER_total_long_area_per_count",
        confinement_fyh=spec["tie_fy"],tie_spacing=spec["tie_spacing"],confinement_fu=spec["tie_fu"] or 0,
        confinement_E=params["steel_E"],confinement_eps_sh=params["steel_eps_sh"],confinement_eps_su=params["steel_eps_su"],
        confinement_curve_model=params["rebar_backbone"],tie_layout=spec["tie_layout"],rho_s_scale=params["rho_s_scale"])
    cover_nl = NonlinearMaterialData(hysteresis_type="Takeda",eps_c0=params["eps_c0"],eps_cu=params["cover_eps_cu"]).to_dict()
    core_nl = dict(cover_nl,mander=mander.to_dict())
    materials = [material_dict("PEER_cover","concrete",E,0.2,spec["fc"],0,cover_nl),material_dict("PEER_core","concrete",E,0.2,spec["fc"],0,core_nl),
                 longitudinal_material("PEER_corner",spec["corner_fy"],spec["corner_fu"],params)]
    if spec["intermediate_d"] is not None:
        materials.append(longitudinal_material("PEER_intermediate",spec["intermediate_fy"],spec["intermediate_fu"],params))
    section = RectangularSection("PEER_section",Material("PEER_cover",E,0.2,0,"concrete",spec["fc"]),spec["b"],spec["h"])
    section_data = {"name":section.name,"type":"rectangular","b":spec["b"],"h":spec["h"],"mat_name":"PEER_cover","reinforcement":None,
                    "modifiers":section.modifiers,"properties":{"A":section.A,"J":section.J,"I22":section.I22,"I33":section.I33,"As2":section.Asy,"As3":section.Asz,"theta_p":0}}
    L = spec["L"]
    common = {"results_saved":"Multiple States","max_saved_states":0,"save_positive_disp_only":False,"continue_if_no_converge":False,
              "hinge_snap":False,"stop_on_fiber_failure":False,"formulation":"Corotational","corot_type":"Commercial Compatibility",
              "max_total_steps":params["native_steps"],"max_nr_iter":params["max_nr_iter"],"iter_conv_tol":params["iter_conv_tol"],
              "disp_control_tol":params["disp_control_tol"],"use_event_stepping":params["use_event_stepping"],"residual_stiffness":params["residual_stiffness"],
              "auto_cutback":True,"min_step_frac":1e-4,"max_step_attempts":0,"use_line_search":params["use_line_search"]}
    history = [row[0]/1000 for row in spec["pairs"]]
    assumptions = ["PEER supplies equivalent-cantilever displacement/force; no measurement-length or physical-test-configuration scaling.",
        "Width is the perpendicular extent; depth is parallel to lateral load. Directional covers map to those respective extents, symmetrically on opposite faces.",
        "Ideal perimeter layout: each reported intermediate-face count is evenly distributed between corner centers. Individual bar radius determines its face-center setback. Spacing is a modeling convention, not an additional measurement.",
        "Core boundary is the reported hoop centerline in each direction. Concrete quadrature preserves exact net core area/inertias after subtracting individual measured bar areas; cover quadrature integrates the exact rectangular complement.",
        "Mander area-only alias equals total individual longitudinal area divided by count, used only to recover exact rho_cc. It never replaces individual bar diameters/materials/coordinates.",
        "Closed tie-layout model assigns reported shear-leg count in both directions; this is an explicit confinement-model convention, not a second measured directional count.",
        "Moduli, Poisson ratios, strain endpoints, Takeda backbone, mesh density, effective confinement and finite hinge length are trial model choices; density zero adds no unreported selfweight.",
        "Native finite fiber hinge has elastic member shear/torsion and no added Bond_SP01/slip/shear-damage mechanism. Those absent mechanisms may limit fit; custom geometry remains implemented."]
    for key in ("corner_fu","intermediate_fu","tie_fu"):
        if spec.get(key) is None:
            assumptions.append(key+" is absent, stored as a zero/None missing sentinel. Missing longitudinal fu uses chosen no-hardening User Defined/Takeda law based on measured fy only; missing tie fu uses Mander's existing ultimate-strain fallback.")
    data = {"info":{"name":spec["name"],"units":"kN, mm, C","analysis_engine":"native","active_dofs":[True]*6},"graphics":{},"grid":{"x":[0],"y":[0],"z":[0,L]},
        "materials":materials,"sections":[section_data],"rebar_sizes":[{"id":"PEER_total_long_area_per_count","area":invariants["bar_area"]/spec["num_bars"],"diameter":0}],
        "nodes":[{"id":1,"x":0,"y":0,"z":0,"restraints":[True]*6,"diaphragm":None},{"id":2,"x":0,"y":0,"z":L,"restraints":[False]*6,"diaphragm":None}],
        "elements":[{"id":1,"n1_id":1,"n2_id":2,"sec_name":"PEER_section","beta":0,"rel_i":[False]*6,"rel_j":[False]*6,"cardinal":10,"off_i":[0]*3,"off_j":[0]*3,"end_off_i":0,"end_off_j":0,"rz_factor":0}],
        "load_patterns":[{"name":name,"type":"OTHER","sw_mult":0,"auto_lateral":"None"} for name in ("AXIAL","LATERAL")],
        "loads":[{"pattern":name,"type":"nodal","node_id":2,"fx":fx,"fy":0,"fz":fz,"mx":0,"my":0,"mz":0} for name,fx,fz in (("AXIAL",0,-spec["P"]),("LATERAL",1,0))],
        "load_cases":[{"name":"AXIAL","type":"Nonlinear Static","loads":[["AXIAL",1]],"geom_nonlin":"P-Delta","nl_params":dict(common,max_total_steps=10,continue_from_case=None,load_application="Full Load")},
                      {"name":"Cyclic","type":"Nonlinear Static","loads":[["LATERAL",1]],"geom_nonlin":"P-Delta","nl_params":dict(common,continue_from_case="AXIAL",load_application="Displacement Control",disp_control_node_id=2,disp_control_dof="U1",disp_control_magnitude=max(map(abs,history)),disp_history=history),"opensees":{"path_mode":"History Table","disp_history":history}}],
        "hinge_properties":[{"name":"PEER_native_fiber","hinge_type":"Fiber P-M2-M3","behavior":"Deformation Controlled","fiber_option":"User Defined","hinge_length":params["hinge_length_ratio"],"hinge_length_relative":True,"fibers":fibers,"preview_section":"PEER_section","cover_material":"PEER_cover"}],
        "frame_hinges":[{"id":1,"element_id":1,"hinge_name":"PEER_native_fiber","rel_dist":0}],
        "reference_curves":[make_reference_curve(spec["name"]+" PEER experiment",[row[0] for row in spec["pairs"]],[row[1] for row in spec["pairs"]],"mm","kN",source="force_displacement.txt")],
        "peer_validation":{"specimen_id":spec["id"],"engine_route":"native_custom_finite_fiber_hinge","p_delta_source":spec["p_delta_source"],"trial_parameters":params,"constitutive_assumptions":assumptions,"geometry_invariants":invariants,
            "source_facts":spec["source_facts"],"metadata_sha256":spec["metadata_sha256"],"measured_geometry_materials":{k:v for k,v in spec.items() if k not in ("pairs","source_facts","folder")}}}
    for key in ("tendon_sections","cable_sections","tendons","cables","slabs","area_elements","area_sections","constraints","link_properties","links","mass_sources","functions","th_functions","plot_functions","pushover_param_sets","load_combos"):
        data[key] = []
    data["virtual_measurements"] = {}
    return data


def write_model(path, data):
    path = Path(path).resolve()
    if not path.is_relative_to(PEER):
        raise ValueError("New native models must stay under validation/peer")
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("x",encoding="utf-8",newline="\n") as stream:
        json.dump(data,stream,ensure_ascii=False,indent=2,allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder")
    parser.add_argument("--output",required=True)
    parser.add_argument("--parameters",help="JSON object of explicit native trial parameters")
    args = parser.parse_args()
    model = build_model(args.folder,json.loads(args.parameters) if args.parameters else None)
    write_model(args.output,model)
    print(json.dumps({"output":args.output,"specimen":model["peer_validation"]["specimen_id"],"fibers":len(model["hinge_properties"][0]["fibers"]),"geometry":model["peer_validation"]["geometry_invariants"]}),flush=True)
