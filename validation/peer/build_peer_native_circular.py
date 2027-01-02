"""Metadata-driven native circular fiber MF builder; no solver runs on import/build.

Uses existing CircularSection, native User Defined fibers/Takeda, and Mander.
Only explicit write_model()/--output calls write one new file beneath PEER.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import re
import sys
from pathlib import Path
from types import SimpleNamespace

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
REPOSITORY = PEER.parents[1]
for directory in (REPOSITORY, REPOSITORY / "core", REPOSITORY / "core" / "solver" / "linear_static", PEER):
    sys.path.insert(0, str(directory))

import numpy as np
import build_peer_native as native
import build_peer_models_v2 as source
from core.properties import CircularSection, Material, ManderConfinementData, NonlinearMaterialData
from core.reference_curve import make_reference_curve
from core.mander_model import solve_confinement
from fiber_section import get_material_backbone
from hinge_loader import build_hinge_elements


class NativeCircularMetadataError(source.SpecimenBuildError):
    status = "native_circular_route_limit"


def load_circular_specimen(folder):
    folder = Path(folder).resolve()
    if folder.parent != PEER:
        raise ValueError("Specimen must be directly under validation/peer")
    text = (folder / "metadata.txt").read_text(encoding="utf-8-sig")
    sections = source.metadata_sections(text)
    sid = source.specimen_id(folder, text)
    table = source.source_gate(folder, sid)
    info, materials, geometry, loading, long, transverse = (sections.get(key, "") for key in source.HEADINGS[:6])
    def label(pattern, part, name):
        match = re.search(pattern, part, re.I | re.M)
        if not match:
            raise source.MeasuredInputError("missing measured " + name)
        return match.group(1).strip()
    shape = label(r"Cross-Section:[ \t]*([^\n]*)", geometry, "concrete cross-section shape")
    if shape.lower() not in ("circular", "circle", "round"):
        if shape.lower() == "square":
            raise NativeCircularMetadataError("Square outer side equals PEER inscribed D, but this circle helper cannot replace it by a disk; map actual square hoop/ring/bar layout with native custom fibers")
        raise NativeCircularMetadataError("reported " + shape + ": inscribed D alone does not establish polygon regularity, vertices/orientation or reinforcement layout; native arbitrary fibers remain available when those data are supplied")
    comments = re.search(r"^Comments:[ \t]*(.*)$", info, re.M)
    comments = comments.group(1).strip() if comments else ""
    config = label(r"^Test Configuration:[ \t]*([^\n]*)", geometry, "test configuration")
    if re.search(r"eccentric|biaxial|bidirectional|bi-directional|variable axial|varying axial|lap[- ]splice|spliced|hollow|multiple ring|interlocking|overlapping spiral|joint rotation|flexible base", comments + "\n" + config, re.I):
        raise NativeCircularMetadataError("current circular cantilever/ring scaffold lacks source-defined detail for: " + comments + "; configuration " + config)
    pd = label(r"^P-D:[ \t]*([^\n]*)", loading, "force convention")
    if pd.lower() not in ("shear provided", "feff provided"):
        raise NativeCircularMetadataError("source P-D observable " + repr(pd) + " needs a test-specific force/ram mapping; present curve is not assigned an invented convention")
    spec = {"id": sid, "name": label(r"^Name:[ \t]*([^\n]*)", info, "name"), "folder": str(folder),
            "comments": comments, "test_configuration": config, "shape": "circular", "p_delta_source": pd,
            "metadata_sha256": hashlib.sha256((folder / "metadata.txt").read_bytes()).hexdigest()}
    for key, pattern, part, factor, minimum in (
        ("D", r"^Diameter:\s*" + source.NUMBER, geometry, .001, 1e-9),
        ("L", r"L-Inflection:\s*" + source.NUMBER, geometry, .001, 1e-9),
        ("fc", r"Concrete Strength:\s*" + source.NUMBER, materials, 1e6, 1e-9),
        ("P", r"Axial Load:\s*" + source.NUMBER, loading, 1e3, None),
        ("long_d", r"Diameter:\s*" + source.NUMBER, long, .001, 1e-9),
        ("tie_d", r"Diameter Spiral:\s*" + source.NUMBER, transverse, .001, 1e-9),
        ("tie_spacing", r"Hoop Spacing, Sv:\s*" + source.NUMBER, transverse, .001, 1e-9),
        ("center_cover", r"Cover to (?:Center|Ctr\.) of Hoop Bar:\s*" + source.NUMBER, transverse, .001, 0),
    ):
        spec[key] = source.value(pattern, part, key, minimum=minimum) * factor
    spec["num_bars"] = source.integer(r"Number of Bars:\s*" + source.NUMBER, long, "longitudinal count", minimum=3)
    long_mat = re.search(r"Longitudinal Steel:(.*)$", materials, re.S)
    tie_mat = re.search(r"Transverse Steel:(.*?)(?:Longitudinal Steel:|$)", materials, re.S)
    if not long_mat or not tie_mat:
        raise source.MeasuredInputError("missing measured steel properties")
    for role, block in (("long", long_mat.group(1)), ("tie", tie_mat.group(1))):
        spec[role + "_fy"] = source.value(r"Yield Stress:\s*" + source.NUMBER, block, role + " yield stress", minimum=1e-9) * 1e6
        fu = source.value(r"Strength:\s*" + source.NUMBER, block, role + " ultimate stress", minimum=1e-9, optional=True)
        spec[role + "_fu"] = fu * 1e6 if fu is not None else None
    spec["core_radius"] = spec["D"] / 2 - spec["center_cover"]
    spec["bar_radius"] = spec["core_radius"] - spec["tie_d"] / 2 - spec["long_d"] / 2
    if spec["core_radius"] <= 0 or spec["bar_radius"] <= 0:
        raise source.MeasuredInputError("reported cover/tie/bar dimensions leave no core or longitudinal ring")
    # The database category contains both forms. Explicit hoop comments override
    # the broad Spiral category; a tag-based default is labelled as such.
    if re.search(r"\b(?:individual|separate|closed|welded)\s+circular\s+hoops?\b|\bconfined\s+with\s+(?:individual\s+)?circular\s+hoops?\b", comments, re.I):
        form, explicit = "Hoop", True
        evidence = "metadata comments: " + comments
    elif re.search(r"\bspiral\b", comments, re.I):
        form, explicit = "Spiral", True
        evidence = "metadata comments: " + comments
    else:
        kind = label(r"^Type:[ \t]*([^\n]*)", info, "database type")
        if kind.lower() != "spiral":
            raise NativeCircularMetadataError("hoop/spiral form not identified by comments or database Spiral tag")
        form, explicit = "Spiral", False
        evidence = "source Type=Spiral and Diameter Spiral field; fabrication form not separately documented"
    spec.update(confinement_form=form, confinement_form_explicit=explicit, confinement_source_evidence=evidence,
                raw_x=[row[0] for row in table["data"]], raw_y=[row[1] for row in table["data"]],
                pairs=table["data"], source_facts={key: val for key, val in table.items() if key != "data"})
    return spec


def parameter_defaults(spec_or_folder):
    spec = spec_or_folder if isinstance(spec_or_folder, dict) else load_circular_specimen(spec_or_folder)
    travel = sum(abs(b - a) for a, b in zip(spec["raw_x"], spec["raw_x"][1:])) / 1000
    return {"eps_c0": .002, "cover_eps_cu": .005, "concrete_popovics_r": 2., "steel_E": 200e9,
            "steel_eps_sh": .015, "steel_eps_su": .09, "rebar_backbone": "Park", "tie_eps_sh": .015, "tie_eps_su": .09,
            "rho_s_scale": 1., "fiber_divisions": 3, "fiber_sectors": 16, "bar_phase_degrees": 0.,
            "confinement_form": "source", "core_postpeak_strain_scale": 1., "hinge_length_ratio": .08,
            "native_steps": max(500, min(5000, math.ceil(travel / .00025))), "max_nr_iter": 80,
            "iter_conv_tol": 1e-5, "disp_control_tol": 1e-8, "use_event_stepping": False,
            "residual_stiffness": 1e-8, "use_line_search": False}


def validate_parameters(params, spec):
    for key in ("eps_c0", "cover_eps_cu", "steel_E", "steel_eps_sh", "steel_eps_su", "tie_eps_sh", "tie_eps_su", "rho_s_scale",
                "core_postpeak_strain_scale", "iter_conv_tol", "disp_control_tol", "residual_stiffness"):
        if not isinstance(params[key], (int, float)) or not math.isfinite(params[key]) or params[key] <= 0:
            raise source.TrialParameterError(key + " must be finite and positive")
    if params["concrete_popovics_r"] <= 1 or not math.isfinite(params["concrete_popovics_r"]):
        raise source.TrialParameterError("concrete_popovics_r must exceed1")
    if params["steel_eps_su"] <= max(params["steel_eps_sh"], spec["long_fy"] / params["steel_E"]) or params["tie_eps_su"] <= params["tie_eps_sh"]:
        raise source.TrialParameterError("chosen steel/tie strain endpoints are inconsistent")
    if not 0 < params["hinge_length_ratio"] <= 1 or not math.isfinite(params["bar_phase_degrees"]):
        raise source.TrialParameterError("invalid hinge length ratio/bar phase")
    for key, low, high in (("fiber_divisions", 2, 32), ("fiber_sectors", 8, 256), ("native_steps", 1, 100000), ("max_nr_iter", 1, 10000)):
        if isinstance(params[key], bool) or not isinstance(params[key], int) or not low <= params[key] <= high:
            raise source.TrialParameterError(f"{key} must be integer in [{low},{high}]")
    if params["fiber_sectors"] % 4:
        raise source.TrialParameterError("fiber_sectors must be a multiple of4 for symmetric circle quadrature")
    if params["rebar_backbone"] not in ("Park", "Simple") or params["confinement_form"] not in ("source", "Spiral", "Hoop"):
        raise source.TrialParameterError("unknown native backbone/confinement choice")
    if spec["confinement_form_explicit"] and params["confinement_form"] not in ("source", spec["confinement_form"]):
        raise NativeCircularMetadataError("confinement trial contradicts explicitly reported " + spec["confinement_form"] + " arrangement")


def annulus_points(inner, outer, divisions, sectors, material):
    """Positive Gauss quadrature in r² and uniform angle; exact area/I/centroid."""
    roots, weights = np.polynomial.legendre.leggauss(divisions)
    a, b = inner**2, outer**2
    fibers = []
    for root, weight in zip(roots, weights):
        radius = math.sqrt((a + b) / 2 + root * (b - a) / 2)
        area = (b - a) * weight * math.pi / (2 * sectors)
        for i in range(sectors):
            theta = 2 * math.pi * (i + .5) / sectors
            fibers.append({"area": float(area), "coord2": radius * math.cos(theta), "coord3": radius * math.sin(theta), "material": material})
    return fibers


def fibers_from_metadata(spec, params):
    R, Rc, Rb, N = spec["D"] / 2, spec["core_radius"], spec["bar_radius"], spec["num_bars"]
    Ab = math.pi * spec["long_d"]**2 / 4
    phase = math.radians(params["bar_phase_degrees"])
    bars = [{"area": Ab, "coord2": Rb * math.cos(phase + 2 * math.pi * i / N),
             "coord3": Rb * math.sin(phase + 2 * math.pi * i / N), "material": "PEER_longitudinal"} for i in range(N)]
    Acore, Icore = math.pi * Rc**2, math.pi * Rc**4 / 4
    Anet = Acore - N * Ab
    I2net = Icore - sum(f["area"] * f["coord2"]**2 for f in bars)
    I3net = Icore - sum(f["area"] * f["coord3"]**2 for f in bars)
    if min(Anet, I2net, I3net) <= 0:
        raise source.MeasuredInputError("reported steel leaves nonpositive net concrete core area/inertia")
    core = annulus_points(0., Rc, params["fiber_divisions"], params["fiber_sectors"], "PEER_core")
    area_scale = Anet / Acore
    s2, s3 = math.sqrt(I2net / (area_scale * Icore)), math.sqrt(I3net / (area_scale * Icore))
    for f in core:
        f["area"] *= area_scale
        f["coord2"] *= s2
        f["coord3"] *= s3
        if math.hypot(f["coord2"], f["coord3"]) > Rc * (1 + 1e-12):
            raise NativeCircularMetadataError("positive property-preserving core quadrature leaves core boundary for this unusual ring; needs another native integration layout")
    cover = annulus_points(Rc, R, params["fiber_divisions"], params["fiber_sectors"], "PEER_cover") if R > Rc else []
    fibers = bars + core + cover
    invariants = {"area": sum(f["area"] for f in fibers), "I_coord2": sum(f["area"] * f["coord2"]**2 for f in fibers),
                  "I_coord3": sum(f["area"] * f["coord3"]**2 for f in fibers), "first_coord2": sum(f["area"] * f["coord2"] for f in fibers),
                  "first_coord3": sum(f["area"] * f["coord3"] for f in fibers), "bar_area": N * Ab, "bar_count": N,
                  "core_radius_m": Rc, "bar_radius_m": Rb, "core_net_area": Anet,
                  "core_net_I_coord2": I2net, "core_net_I_coord3": I3net, "fiber_count": len(fibers)}
    for actual, target in ((invariants["area"], math.pi * R**2), (invariants["I_coord2"], math.pi * R**4 / 4), (invariants["I_coord3"], math.pi * R**4 / 4)):
        if not math.isclose(actual, target, rel_tol=1e-12, abs_tol=1e-15):
            raise ValueError("Circular quadrature does not preserve reported gross geometry")
    if any(f["area"] <= 0 for f in fibers) or max(abs(invariants["first_coord2"]), abs(invariants["first_coord3"])) > 1e-12 * max(1., invariants["area"] * R):
        raise ValueError("Circular quadrature has a nonpositive area/nonzero centroid")
    return fibers, invariants


def build_model(folder, parameters=None):
    spec = load_circular_specimen(folder)
    params = parameter_defaults(spec)
    if parameters:
        unknown = set(parameters) - set(params)
        if unknown:
            raise source.TrialParameterError("unknown native circular parameters: " + repr(sorted(unknown)))
        params.update(copy.deepcopy(parameters))
    validate_parameters(params, spec)
    fibers, invariants = fibers_from_metadata(spec, params)
    form = spec["confinement_form"] if params["confinement_form"] == "source" else params["confinement_form"]
    E = params["concrete_popovics_r"] / (params["concrete_popovics_r"] - 1) * spec["fc"] / params["eps_c0"]
    mander = ManderConfinementData(mander_type="Confined_Circ_" + form, source_mode="user", bar_size_mode="area",
                bar_area=math.pi * spec["tie_d"]**2 / 4, core_diameter=2 * spec["core_radius"], long_bar_mode="area",
                total_long_area=invariants["bar_area"], confinement_fyh=spec["tie_fy"], tie_spacing=spec["tie_spacing"],
                confinement_fu=spec["tie_fu"] or 0., confinement_E=params["steel_E"], confinement_eps_sh=params["tie_eps_sh"],
                confinement_eps_su=params["tie_eps_su"], confinement_curve_model=params["rebar_backbone"], rho_s_scale=params["rho_s_scale"])
    cover_nl = NonlinearMaterialData(hysteresis_type="Takeda", eps_c0=params["eps_c0"], eps_cu=params["cover_eps_cu"]).to_dict()
    core_nl = copy.deepcopy(cover_nl)
    core_nl["mander"] = mander.to_dict()
    materials = [native.material_dict("PEER_cover", "concrete", E, .2, spec["fc"], 0., cover_nl),
                 native.material_dict("PEER_core", "concrete", E, .2, spec["fc"], 0., core_nl),
                 native.longitudinal_material("PEER_longitudinal", spec["long_fy"], spec["long_fu"], params)]
    if params["core_postpeak_strain_scale"] != 1:
        points = get_material_backbone(materials[1], {})
        peak = min(points, key=lambda p: p[1])[0]
        materials[1]["nonlinear"].update(curve_mode="User Defined", user_points=[
            [peak + params["core_postpeak_strain_scale"] * (strain - peak) if strain < peak else strain, stress, ""] for strain, stress in points])
    section = CircularSection("PEER_section", Material("PEER_cover", E, .2, 0., "concrete", spec["fc"]), spec["D"])
    L = spec["L"]
    common = {"results_saved": "Multiple States", "max_saved_states": 0, "save_positive_disp_only": False, "continue_if_no_converge": False,
              "hinge_snap": False, "stop_on_fiber_failure": False, "formulation": "Corotational", "corot_type": "Commercial Compatibility",
              "max_total_steps": params["native_steps"], "max_nr_iter": params["max_nr_iter"], "iter_conv_tol": params["iter_conv_tol"],
              "disp_control_tol": params["disp_control_tol"], "use_event_stepping": params["use_event_stepping"], "residual_stiffness": params["residual_stiffness"],
              "auto_cutback": True, "min_step_frac": 1e-4, "max_step_attempts": 0, "use_line_search": params["use_line_search"]}
    history = [x / 1000 for x in spec["raw_x"]]
    assumptions = ["Full PEER equivalent-cantilever history, mm/kN converted to SI; no L-Measured or physical test-configuration rescaling.",
                   "D, hoop-center cover, bar diameters/count, transverse pitch/fy, fc, axial load and L remain measured source values.",
                   "Uniform single longitudinal ring and angular phase are explicit standard-layout conventions, not additional measured locations.",
                   "Rc=D/2-center_cover; Rbar=Rc-dtie/2-dlong/2. Core boundary is hoop centerline, not outside-tie cover.",
                   "Positive disk/annulus quadrature has exact gross area/inertias. Concrete core subtracts individual point-bar areas/moments; corrected integration locations are numerical quadrature, not relocated reinforcement.",
                   "E_concrete=r/(r-1)*fc/eps_c0, steel E/strain endpoints, Takeda backbones, hinge length, mesh and confinement scales are constitutive/numerical trial choices; density/selfweight0 add no unreported load.",
                   "Native circular finite fibers do not inherit OpenSees catalog/bond/shear/buckling/fatigue options. Mechanism/route fit limitations require measured curve results, not software-wide missing-shape claims."]
    if spec["long_fu"] is None or spec["long_fu"] <= spec["long_fy"]:
        assumptions.append("Longitudinal fu is absent/invalid for hardening: the existing User Defined native law uses a chosen no-hardening envelope at measured +/-fy and fy/chosen_E yield strain. No fu is fabricated; missing remains0/None.")
    if spec["P"] < 0:
        assumptions.append("Negative measured axial P denotes tension and is preserved: AXIAL nodal fz=-P is positive. It is not missing data or replaced by zero/compression.")
    if spec["tie_fu"] is None:
        assumptions.append("Missing transverse fu remains missing; existing Mander core ultimate-strain fallback is2*eps_c0, not a measured hoop fracture strain.")
    if not spec["confinement_form_explicit"]:
        assumptions.append("Fabrication form is not separately documented: baseline follows the literal database Spiral tag; source evidence and uncertainty are retained. A Hoop alternative is a labelled constitutive choice.")
    if params["confinement_form"] != "source":
        assumptions.append("Explicit trial confinement_form=" + form + "; does not change the saved source evidence.")
    if params["core_postpeak_strain_scale"] != 1:
        assumptions.append("Core User Defined backbone scales postpeak compressive strains about the existing Mander peak; stresses/prepeak/tension are unchanged. This is a constitutive trial, not measured ultimate strain.")
    data = {"info": {"name": spec["name"], "units": "kN, mm, C", "analysis_engine": "native", "active_dofs": [True] * 6},
            "graphics": {}, "grid": {"x": [0.], "y": [0.], "z": [0., L]}, "materials": materials,
            "sections": [{"name": section.name, "type": "circular", "d": spec["D"], "mat_name": "PEER_cover", "reinforcement": None,
                          "modifiers": section.modifiers, "properties": {"A": section.A, "J": section.J, "I22": section.I22, "I33": section.I33,
                          "As2": section.Asy, "As3": section.Asz, "theta_p": 0.}}], "rebar_sizes": [],
            "nodes": [{"id": 1, "x": 0., "y": 0., "z": 0., "restraints": [True] * 6, "diaphragm": None},
                      {"id": 2, "x": 0., "y": 0., "z": L, "restraints": [False] * 6, "diaphragm": None}],
            "elements": [{"id": 1, "n1_id": 1, "n2_id": 2, "sec_name": "PEER_section", "beta": 0., "rel_i": [False] * 6, "rel_j": [False] * 6,
                          "cardinal": 10, "off_i": [0.] * 3, "off_j": [0.] * 3, "end_off_i": 0., "end_off_j": 0., "rz_factor": 0.}],
            "load_patterns": [{"name": name, "type": "OTHER", "sw_mult": 0., "auto_lateral": "None"} for name in ("AXIAL", "LATERAL")],
            "loads": [{"pattern": name, "type": "nodal", "node_id": 2, "fx": fx, "fy": 0., "fz": fz, "mx": 0., "my": 0., "mz": 0.}
                      for name, fx, fz in (("AXIAL", 0., -spec["P"]), ("LATERAL", 1., 0.))],
            "load_cases": [{"name": "AXIAL", "type": "Nonlinear Static", "loads": [["AXIAL", 1.]], "geom_nonlin": "P-Delta",
                            "nl_params": dict(common, max_total_steps=10, continue_from_case=None, load_application="Full Load")},
                           {"name": "Cyclic", "type": "Nonlinear Static", "loads": [["LATERAL", 1.]], "geom_nonlin": "P-Delta",
                            "nl_params": dict(common, continue_from_case="AXIAL", load_application="Displacement Control", disp_control_node_id=2,
                                              disp_control_dof="U1", disp_control_magnitude=max(map(abs, history)), disp_history=history),
                            "opensees": {"path_mode": "History Table", "disp_history": history}}],
            "hinge_properties": [{"name": "PEER_native_circle", "hinge_type": "Fiber P-M2-M3", "behavior": "Deformation Controlled", "fiber_option": "User Defined",
                                  "hinge_length": params["hinge_length_ratio"], "hinge_length_relative": True, "fibers": fibers,
                                  "preview_section": "PEER_section", "cover_material": "PEER_cover"}],
            "frame_hinges": [{"id": 1, "element_id": 1, "hinge_name": "PEER_native_circle", "rel_dist": 0.}],
            "reference_curves": [make_reference_curve(spec["name"] + " PEER experiment", spec["raw_x"], spec["raw_y"], "mm", "kN",
                                  source=spec["source_facts"]["source_file"])],
            "peer_validation": {"builder": Path(__file__).name, "specimen_id": spec["id"], "engine_route": "native_custom_circular_finite_fiber_hinge",
                                "p_delta_source": spec["p_delta_source"], "trial_parameters": params, "constitutive_assumptions": assumptions,
                                "geometry_invariants": invariants, "source_facts": spec["source_facts"], "metadata_sha256": spec["metadata_sha256"],
                                "confinement_form": form, "confinement_source_evidence": spec["confinement_source_evidence"],
                                "confinement_form_explicit": spec["confinement_form_explicit"], "resolved_confinement": solve_confinement(mander, spec["fc"]),
                                "measured_geometry_materials": {key: val for key, val in spec.items() if key not in ("pairs", "raw_x", "raw_y", "source_facts", "folder")}}}
    for key in ("tendon_sections", "cable_sections", "tendons", "cables", "slabs", "area_elements", "area_sections", "constraints", "link_properties", "links",
                "mass_sources", "functions", "th_functions", "plot_functions", "pushover_param_sets", "load_combos"):
        data[key] = []
    data["virtual_measurements"] = {}
    # Minimal ordinary loader input: constructs material histories/hinge only,
    # without assembling or solving a structural model and without filesystem I/O.
    hinges = build_hinge_elements(SimpleNamespace(raw=data, elements=[{"id": "1", "L_clear": L}]))
    if len(hinges) != 1:
        raise NativeCircularMetadataError("ordinary native loader did not construct exactly one circular fiber hinge")
    contexts = {}
    for material in materials:
        backbone = get_material_backbone(material, {})
        if len(backbone) < 2 or not all(math.isfinite(v) for row in backbone for v in row[:2]):
            raise NativeCircularMetadataError("nonfinite/insufficient native material backbone: " + material["name"])
        contexts[material["name"]] = {"E": material["E"], "fy": material["fy"], "fu": material["fu"], "native_backbone": material["nonlinear"]["curve_mode"],
                                     "hysteresis_type": "Takeda", "mander": material["nonlinear"]["mander"], "backbone_points": [list(p[:2]) for p in backbone]}
    data["peer_validation"].update(material_contexts=contexts, preflight_status="ordinary native fiber hinge/backbones constructed; no analysis",
                                   preflight_hinge_length_m=hinges["1"]["length"])
    return data


write_model = native.write_model
write_new_json = source.write_new_json
load_specimen = load_circular_specimen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder")
    parser.add_argument("--output", help="Write exactly one new MF later when the circular phase is released")
    parser.add_argument("--parameters")
    args = parser.parse_args()
    try:
        model = build_model(args.folder, json.loads(args.parameters) if args.parameters else None)
        if args.output:
            write_model(args.output, model)
        validation = model["peer_validation"]
        print(json.dumps({"status": "written" if args.output else "preflight_only", "specimen": validation["specimen_id"],
                          "source_rows": len(model["reference_curves"][0]["raw_x"]), "geometry": validation["geometry_invariants"],
                          "confinement": validation["confinement_form"], "form_explicit": validation["confinement_form_explicit"]}))
    except source.SpecimenBuildError as exc:
        print(json.dumps({"status": exc.status, "reason": str(exc)}))
        return 2
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
