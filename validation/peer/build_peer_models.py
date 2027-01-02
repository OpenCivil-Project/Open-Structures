"""Construct metadata-driven native OpenCivil beam/fiber trial models.

Only writes new files beneath validation/peer. Measured specimen fields are
never changed by trial parameters. Constitutive defaults are recorded as
assumptions, separately from the verbatim source metadata.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
PEER_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from core.properties import (
    CircularSection, Material, NonlinearMaterialData, RectangularSection,
    ReinforcementData,
)
from core.reference_curve import make_reference_curve
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder


class SpecimenBuildError(ValueError):
    """A measured input or supported ordinary OpenCivil mapping is missing."""


HEADINGS = (
    "Specimen Information", "Material Properties", "Geometry", "Loading",
    "Longitudinal Reinforcement", "Transverse Reinforcement",
    "Non-Dimensional Properties", "Test Results", "Record Information",
)
NUMBER = r"([+-]?(?:\d[\d,]*\.?\d*|\.\d+)(?:[eEdD][+-]?\d+)?)"


def metadata_sections(text):
    result, current = {}, None
    for line in text.splitlines():
        line = line.strip()
        if line in HEADINGS:
            current = line
            result[current] = []
        elif current is not None:
            result[current].append(line)
    return {key: "\n".join(lines) for key, lines in result.items()}


def value(pattern, text, name, *, minimum=None, optional=False):
    match = re.search(pattern, text, re.I | re.M)
    if not match:
        if optional:
            return None
        raise SpecimenBuildError("missing measured " + name)
    result = float(match.group(1).replace(",", "").replace("D", "E").replace("d", "e"))
    if not math.isfinite(result) or (minimum is not None and result < minimum):
        if optional:
            return None
        raise SpecimenBuildError("invalid/missing measured " + name)
    return result


def integer(pattern, text, name, minimum=0):
    result = value(pattern, text, name, minimum=minimum)
    if not result.is_integer():
        raise SpecimenBuildError("noninteger measured " + name)
    return int(result)


def specimen_id(folder, metadata):
    direct = re.search(r"Source specimen URL:\s*[^\n]*[?&]id=(\d+)", metadata)
    if direct:
        return int(direct.group(1))
    manifest = PEER_ROOT / "specimens_manifest.csv"
    if manifest.exists():
        with manifest.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                if row["folder"] == Path(folder).name:
                    return int(row["id"])
    return None


def parse_force_displacement(path):
    """PEER's first two nonblank rows are headers, never measured pairs.

    About.html explicitly places displacement/load pairs from the third row.
    Preserve all subsequent pairs, even when an erroneous header count differs.
    """
    text = Path(path).read_text(encoding="utf-8-sig")
    if text.lstrip().upper().startswith("UNAVAILABLE"):
        raise SpecimenBuildError("PEER source has no force-displacement resource; no experimental curve exists")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 5:
        raise SpecimenBuildError("insufficient measured force-displacement resource")
    header_tokens = re.split(r"[\s,;]+", lines[1])
    declared = None
    try:
        count = float(header_tokens[0])
        if count.is_integer() and count >= 0:
            declared = int(count)
    except ValueError:
        pass
    rows = []
    for source_line, line in enumerate(lines[2:], start=3):
        tokens = re.split(r"[\s,;]+", line)
        if len(tokens) != 2:
            raise SpecimenBuildError(f"malformed experimental numeric row {source_line}; expected two columns, found {len(tokens)}")
        try:
            pair = [float(token.replace("D", "E").replace("d", "e")) for token in tokens]
        except ValueError as exc:
            raise SpecimenBuildError(f"nonnumeric experimental row {source_line}") from exc
        if not all(math.isfinite(number) for number in pair) or any("_" in token for token in tokens):
            raise SpecimenBuildError(f"nonfinite/invalid experimental row {source_line}")
        rows.append(pair)
    return {"data": rows, "declared_count": declared, "header": lines[:2],
            "header_extra_tokens": header_tokens[1:], "count_mismatch": declared is not None and declared != len(rows)}


def load_specimen(folder):
    folder = Path(folder).resolve()
    if folder.parent != PEER_ROOT:
        raise ValueError("Specimen folder must be directly under validation/peer")
    text = (folder / "metadata.txt").read_text(encoding="utf-8-sig")
    table = parse_force_displacement(folder / "force_displacement.txt")
    sections = metadata_sections(text)
    info, material, geometry, loading, long, ties = (
        sections.get(key, "") for key in HEADINGS[:6]
    )
    name_match = re.search(r"^Name:\s*(.+)$", info, re.M)
    type_match = re.search(r"^Type:\s*(.+)$", info, re.M)
    config_match = re.search(r"^Test Configuration:\s*(.+)$", geometry, re.M)
    if not name_match or not type_match or not config_match:
        raise SpecimenBuildError("missing specimen name, type, or test configuration")
    spec = {
        "name": name_match.group(1), "type": type_match.group(1),
        "test_configuration": config_match.group(1), "folder": str(folder),
        "metadata_sections": sections, "metadata_text": text,
    }
    spec["id"] = specimen_id(folder, text)
    spec["fc"] = value(r"Concrete Strength:\s*" + NUMBER, material, "concrete strength", minimum=1e-9) * 1e6
    spec["P"] = value(r"Axial Load:\s*" + NUMBER, loading, "constant axial load", minimum=0) * 1e3
    spec["L_inflection"] = value(r"L-Inflection:\s*" + NUMBER, geometry, "inflection length", minimum=1e-9) * 1e-3
    measured_length = value(r"L-Measured:\s*" + NUMBER, geometry, "measurement length", minimum=1e-9, optional=True)
    spec["L_measured"] = measured_length * 1e-3 if measured_length is not None else None
    pd = re.search(r"^P-D:\s*(.+)$", loading, re.M)
    spec["p_delta_source"] = pd.group(1) if pd else ""
    transverse = re.search(r"Transverse Steel:(.*?)(?:Longitudinal Steel:|$)", material, re.S)
    longitudinal = re.search(r"Longitudinal Steel:(.*)$", material, re.S)
    if not transverse or not longitudinal:
        raise SpecimenBuildError("missing measured steel properties")
    spec["tie_fy"] = value(r"Yield Stress:\s*" + NUMBER, transverse.group(1), "transverse yield stress", minimum=1e-9) * 1e6
    tie_fu = value(r"Strength:\s*" + NUMBER, transverse.group(1), "transverse ultimate strength", minimum=1e-9, optional=True)
    spec["tie_fu"] = tie_fu * 1e6 if tie_fu is not None else None
    ls = longitudinal.group(1)
    if "Corner Yield Stress:" in ls:
        spec["long_fy"] = value(r"Corner Yield Stress:\s*" + NUMBER, ls, "corner yield stress", minimum=1e-9) * 1e6
        spec["long_fu"] = value(r"Corner Yield Stress:[^\n]*Strength:\s*" + NUMBER, ls, "corner ultimate strength", minimum=1e-9) * 1e6
        spec["intermediate_fy"] = value(r"Intermediate Yield Stress:\s*" + NUMBER, ls, "intermediate yield stress", minimum=1e-9, optional=True)
        spec["intermediate_fu"] = value(r"Intermediate Yield Stress:[^\n]*Strength:\s*" + NUMBER, ls, "intermediate ultimate strength", minimum=1e-9, optional=True)
    else:
        spec["long_fy"] = value(r"Yield Stress:\s*" + NUMBER, ls, "longitudinal yield stress", minimum=1e-9) * 1e6
        spec["long_fu"] = value(r"Strength:\s*" + NUMBER, ls, "longitudinal ultimate strength", minimum=1e-9) * 1e6
        spec["intermediate_fy"] = spec["intermediate_fu"] = None
    if spec["long_fu"] <= spec["long_fy"]:
        raise SpecimenBuildError("longitudinal ultimate strength absent/not greater than yield; OpenCivil rebar converter requires both")
    spec["num_bars"] = integer(r"Number of Bars:\s*" + NUMBER, long, "longitudinal bar count", minimum=2)
    if spec["type"].lower() == "rectangular":
        spec["shape"] = "rectangular"
        spec["b"] = value(r"Width:\s*" + NUMBER, geometry, "section width", minimum=1e-9) * 1e-3
        spec["h"] = value(r"Depth:\s*" + NUMBER, geometry, "section depth", minimum=1e-9) * 1e-3
        spec["long_d"] = value(r"Diameter:\s*" + NUMBER + r"\s*\(mm\)\s*corner", long, "corner diameter", minimum=1e-9) * 1e-3
        mid_d = value(r"\|\s*" + NUMBER + r"\s*\(mm\)\s*intermediate", long, "intermediate diameter", minimum=1e-9, optional=True)
        perpendicular = re.search(r"Perpendicular to Load:([^\n]*)", long)
        parallel = re.search(r"Parallel to Load:([^\n]*)", long)
        if not perpendicular or not parallel:
            raise SpecimenBuildError("missing measured directional reinforcement layout")
        n2 = integer(r"Number of intermediate bars:\s*" + NUMBER, perpendicular.group(1), "perpendicular intermediate count")
        n3 = integer(r"Number of intermediate bars:\s*" + NUMBER, parallel.group(1), "parallel intermediate count")
        spec["n2"], spec["n3"] = n2 + 2, n3 + 2
        expected = 2 * spec["n2"] + 2 * (spec["n3"] - 2)
        if expected != spec["num_bars"]:
            raise SpecimenBuildError(f"reported {spec['num_bars']} bars conflict with perimeter face counts ({expected}); unsupported irregular/multilayer layout")
        if n2 + n3:
            if mid_d is None:
                raise SpecimenBuildError("missing measured intermediate bar diameter")
            if not math.isclose(mid_d * 1e-3, spec["long_d"], rel_tol=1e-9):
                raise SpecimenBuildError("missing software feature: mixed corner/intermediate longitudinal diameters in ordinary OpenCivil fiber-column sections")
            for field, measured in (("yield", spec["intermediate_fy"]), ("ultimate", spec["intermediate_fu"])):
                if measured is None:
                    raise SpecimenBuildError("missing measured intermediate " + field + " strength")
                if not math.isclose(measured * 1e6, spec["long_fy" if field == "yield" else "long_fu"], rel_tol=1e-9):
                    raise SpecimenBuildError("missing software feature: mixed corner/intermediate longitudinal materials in ordinary OpenCivil fiber-column sections")
        cover2 = value(r"Clear cover:\s*" + NUMBER, perpendicular.group(1), "perpendicular cover", minimum=0) * 1e-3
        cover3 = value(r"Clear cover:\s*" + NUMBER, parallel.group(1), "parallel cover", minimum=0) * 1e-3
        if not math.isclose(cover2, cover3, rel_tol=1e-9, abs_tol=1e-12):
            raise SpecimenBuildError("missing software feature: unequal directional cover in ordinary OpenCivil fiber-column sections")
        spec["cover"] = cover2
        spec["tie_d"] = value(r"Bar Diameter:\s*" + NUMBER, ties, "tie diameter", minimum=1e-9) * 1e-3
        spec["tie_spacing"] = value(r"Hoop Spacing:\s*" + NUMBER, ties, "tie spacing", minimum=1e-9) * 1e-3
        spec["tie_legs"] = integer(r"Number of Shear Legs:\s*" + NUMBER, ties, "shear-leg count", minimum=2)
        layout_match = re.search(r"^Type:\s*([^\n]*)", ties, re.M)
        layout_text = layout_match.group(1) if layout_match else ""
        if "octagonal" in layout_text.lower():
            spec["tie_layout"] = "rect_octagonal"
        elif "interlocking" in layout_text.lower():
            spec["tie_layout"] = "rect_interlocking"
        elif "rectangular" in layout_text.lower():
            spec["tie_layout"] = "rect"
        else:
            raise SpecimenBuildError("unsupported/unknown measured transverse tie arrangement: " + layout_text)
    elif spec["type"].lower() in ("spiral", "circular"):
        spec["shape"] = "circular"
        cross = re.search(r"Cross-Section:\s*([^\n]*)", geometry)
        if cross and cross.group(1).strip().lower() not in ("circular", "circle", "round"):
            raise SpecimenBuildError("missing software feature: " + cross.group(1).strip() + " reinforced section in ordinary OpenCivil OpenSees conversion")
        if not cross:
            raise SpecimenBuildError("missing measured cross-section shape; spiral reinforcement does not establish circular concrete geometry")
        spec["d"] = value(r"Diameter:\s*" + NUMBER, geometry, "section diameter", minimum=1e-9) * 1e-3
        spec["long_d"] = value(r"Diameter:\s*" + NUMBER, long, "longitudinal diameter", minimum=1e-9) * 1e-3
        spec["tie_d"] = value(r"Diameter Spiral:\s*" + NUMBER, ties, "spiral diameter", minimum=1e-9) * 1e-3
        spec["tie_spacing"] = value(r"Hoop Spacing, Sv:\s*" + NUMBER, ties, "spiral pitch", minimum=1e-9) * 1e-3
        center_cover = value(r"Cover to Center of Hoop Bar:\s*" + NUMBER, ties, "hoop-center cover", minimum=0) * 1e-3
        spec["cover"] = center_cover - spec["tie_d"] / 2
        if spec["cover"] < 0:
            raise SpecimenBuildError("reported hoop-center cover is less than half the hoop diameter")
        spec["tie_layout"] = "rect"
        spec["tie_legs"] = 2
    else:
        raise SpecimenBuildError("unsupported measured specimen type: " + spec["type"])
    comments = re.search(r"^Comments:[ \t]*(.*)$", info, re.M)
    spec["comments"] = comments.group(1).strip() if comments else ""
    if re.search(r"eccentric|biaxial|bidirectional|bi-directional|variable axial|varying axial|lap splice|lap-splice|hollow|multiple ring", spec["comments"], re.I):
        raise SpecimenBuildError("unsupported or incompletely specified loading/reinforcement feature in metadata comments: " + spec["comments"])
    spec["raw_x"] = [pair[0] for pair in table["data"]]
    spec["raw_y"] = [pair[1] for pair in table["data"]]
    spec["source_declared_count"] = table["declared_count"]
    spec["source_row_count"] = len(spec["raw_x"])
    spec["source_count_mismatch"] = table["declared_count"] is not None and table["declared_count"] != len(spec["raw_x"])
    spec["source_header_extra_tokens"] = table["header_extra_tokens"]
    if len(spec["raw_x"]) < 3 or max(map(abs, spec["raw_y"])) == 0:
        raise SpecimenBuildError("insufficient measured force-displacement path")
    return spec


def parameter_defaults(spec):
    return {
        "concrete_model": "Concrete04", "steel_model": "ReinforcingSteel",
        "eps_c0": 0.002, "eps_cu": 0.005, "concrete_popovics_r": 2.0,
        "steel_E": 200e9, "steel_eps_sh": 0.015, "steel_eps_su": 0.09,
        "core_eps_cu_mode": "Mander", "core_eps_cu_user": -0.035,
        "rho_s_scale": 1.0, "fiber_size_ratio": 16, "n_int_pts": 5,
        "integration": "HingeRadau", "hinge_length": 0.0,
        "bar_slip": False, "shear_spring": False,
        "slip_R": 0.5, "slip_b": 0.3, "slip_sy_mult": 1.0,
        "slip_su_mult": 35.0, "slip_concrete": "stiff",
        "concrete_os_params": {}, "steel_os_params": {},
        "step_size": min(0.00025, max(spec["L_inflection"] * 1e-4, 1e-5)),
        "algorithm": "Newton", "tolerance": 1e-8, "max_iter": 200,
    }


def material_dict(name, kind, E, nu, fy, fu, nonlinear):
    return {
        "name": name, "type": kind, "E": E, "nu": nu,
        "G": E / (2 * (1 + nu)), "rho": 0.0,
        "fy": fy, "fu": fu, "fye": fy, "fue": fu,
        "grade": "", "derived_from": "", "nonlinear": nonlinear,
        "damping": None,
    }


def build_model(folder, parameters=None):
    spec = load_specimen(folder)
    params = parameter_defaults(spec)
    if parameters:
        unknown = set(parameters) - set(params)
        if unknown:
            raise ValueError("Unknown trial parameters: " + ", ".join(sorted(unknown)))
        params.update(parameters)
    if params["concrete_popovics_r"] <= 1:
        raise ValueError("Popovics r must exceed one")
    E_conc = params["concrete_popovics_r"] / (params["concrete_popovics_r"] - 1) * spec["fc"] / params["eps_c0"]
    concrete_nl = NonlinearMaterialData(
        eps_c0=params["eps_c0"], eps_cu=params["eps_cu"],
        core_eps_cu_mode=params["core_eps_cu_mode"], core_eps_cu_user=params["core_eps_cu_user"],
        os_concrete_model=params["concrete_model"], os_params=params["concrete_os_params"],
    ).to_dict()
    rebar_nl = NonlinearMaterialData(
        hysteresis_type="Kinematic", rebar_eps_sh=params["steel_eps_sh"],
        rebar_eps_su=params["steel_eps_su"], os_steel_model=params["steel_model"],
        os_params=params["steel_os_params"],
    ).to_dict()
    materials = [
        material_dict("PEER_concrete", "concrete", E_conc, 0.2, spec["fc"], 0.0, concrete_nl),
        material_dict("PEER_longitudinal", "rebar", params["steel_E"], 0.3, spec["long_fy"], spec["long_fu"], rebar_nl),
        material_dict("PEER_transverse", "rebar", params["steel_E"], 0.3, spec["tie_fy"], spec["tie_fu"] or 0.0,
                      rebar_nl if spec["tie_fu"] is not None and spec["tie_fu"] > spec["tie_fy"] else None),
    ]
    dummy_mat = Material("PEER_concrete", E_conc, 0.2, 0.0, "concrete", spec["fc"])
    if spec["shape"] == "rectangular":
        section = RectangularSection("PEER_section", dummy_mat, spec["b"], spec["h"])
        shape_fields = {"b": spec["b"], "h": spec["h"]}
    else:
        section = CircularSection("PEER_section", dummy_mat, spec["d"])
        shape_fields = {"d": spec["d"]}
    reinforcement = ReinforcementData(
        long_bar_material="PEER_longitudinal", tie_bar_material="PEER_transverse",
        design_type="column", config=spec["shape"],
        confinement_type="spiral" if spec["shape"] == "circular" else "ties",
        clear_cover=spec["cover"], num_bars_2dir=spec.get("n2", 0),
        num_bars_3dir=spec.get("n3", 0), num_bars_circ=spec["num_bars"] if spec["shape"] == "circular" else 0,
        long_bar_size="PEER_long_bar", tie_bar_size="PEER_tie_bar",
        tie_spacing=spec["tie_spacing"], num_ties_2dir=spec["tie_legs"],
        num_ties_3dir=spec["tie_legs"], tie_layout=spec["tie_layout"],
        rho_s_scale=params["rho_s_scale"],
    ).to_dict()
    section_dict = {
        "name": section.name, "type": spec["shape"], "mat_name": "PEER_concrete",
        "color": [0.3, 0.5, 0.8, 1.0], "modifiers": section.modifiers,
        "properties": {"A": section.A, "J": section.J, "I22": section.I22, "I33": section.I33,
                       "As2": section.Asy, "As3": section.Asz, "theta_p": 0.0},
        "reinforcement": reinforcement, **shape_fields,
    }
    opensees = {
        "test_type": "NormDispIncr", "tolerance": params["tolerance"],
        "max_iter": params["max_iter"], "algorithm": params["algorithm"],
        "step_size": params["step_size"], "path_mode": "History Table",
        "disp_history": [x * 1e-3 for x in spec["raw_x"]],
        "load_steps": 10, "load_path_mode": "Monotonic", "load_history": [],
        "n_int_pts": params["n_int_pts"], "fiber_size_ratio": params["fiber_size_ratio"],
        "integration": params["integration"], "hinge_length": params["hinge_length"],
        "bar_slip": params["bar_slip"], "safety_check": True,
        **{key: params[key] for key in ("slip_R", "slip_b", "slip_sy_mult", "slip_su_mult", "slip_concrete")},
        "shear_spring": ({"k0": "auto", "Vy": "auto", "shear_stiffness": "cracked", "N": spec["P"],
                          "Vy_scale": 1.0, "k0_scale": 1.0, "alpha": 0.01, "pinchX": 0.5,
                          "pinchY": 0.5, "damage1": 0.0, "damage2": 0.0, "beta": 0.0, "e3_mult": 3.0}
                         if params["shear_spring"] else None),
    }
    axial_opensees = dict(opensees)
    axial_opensees.update(path_mode="Single Target", disp_history=[])
    nl_base = {
        "results_saved": "Final State Only", "max_saved_states": 1,
        "save_positive_disp_only": False, "continue_if_no_converge": False,
    }
    assumptions = [
        "E_concrete is a trial constitutive parameter, not a measured modulus: E=r/(r-1)*fc/eps_c0; baseline Popovics r=2.",
        "Concrete eps_c0/eps_cu, rebar E and hardening/ultimate strains are explicit software constitutive trial parameters, not measured values.",
        "Poisson ratios are numerical defaults (concrete0.2, steel0.3); zero density avoids adding an unreported selfweight to the measured axial load.",
        "Bar areas are geometric pi*d^2/4 from reported diameters; no independent measured area is inserted.",
        "Closed transverse layout maps the reported shear-leg count to both directions; no independent second-direction shear-leg measurement is claimed.",
        "Per PEER about.html, every reported force-displacement path is already an equivalent cantilever with top displacement in mm and lateral force in kN, regardless of actual test geometry. The trial uses L-Inflection with no L-Measured displacement rescaling.",
        "All raw experimental samples are retained in chronological order. P-D 'Shear provided' requires lateral base reaction; 'Feff provided' requires base bending moment divided by equivalent cantilever length.",
        "Automatic hinge length and optional bond/shear law parameters are software trial choices, not measured hinge/bond/shear properties.",
    ]
    if spec["tie_fu"] is None:
        assumptions.append("Transverse ultimate strength is absent: stored fu=0 sentinel and nonlinear=None; OpenCivil uses its documented confined ultimate-strain fallback. No transverse ultimate strength is fabricated.")
    if spec["source_count_mismatch"]:
        assumptions.append(f"Source header declares {spec['source_declared_count']} points but full fetched resource contains {spec['source_row_count']}; all fetched points are used, without filling/trimming.")
    if spec["source_header_extra_tokens"]:
        assumptions.append("Source count header has extra token(s), excluded because PEER's measured pairs begin on row three: " + repr(spec["source_header_extra_tokens"]))
    if spec["p_delta_source"].lower() not in ("shear provided", "feff provided"):
        raise SpecimenBuildError("unsupported/incompletely specified P-D force convention: " + spec["p_delta_source"])
    L = spec["L_inflection"]
    data = {
        "info": {"name": spec["name"], "units": "kN, mm, C", "analysis_engine": "opensees", "active_dofs": [True] * 6},
        "graphics": {}, "grid": {"x": [0.0], "y": [0.0], "z": [0.0, L]},
        "materials": materials, "sections": [section_dict],
        "rebar_sizes": [{"id": "PEER_long_bar", "diameter": spec["long_d"], "area": math.pi * spec["long_d"]**2 / 4},
                        {"id": "PEER_tie_bar", "diameter": spec["tie_d"], "area": math.pi * spec["tie_d"]**2 / 4}],
        "nodes": [{"id": 1, "x": 0.0, "y": 0.0, "z": 0.0, "restraints": [True] * 6, "diaphragm": None},
                  {"id": 2, "x": 0.0, "y": 0.0, "z": L, "restraints": [False] * 6, "diaphragm": None}],
        "elements": [{"id": 1, "n1_id": 1, "n2_id": 2, "sec_name": "PEER_section", "beta": 0.0,
                      "rel_i": [False] * 6, "rel_j": [False] * 6, "cardinal": 10,
                      "off_i": [0.0] * 3, "off_j": [0.0] * 3, "end_off_i": 0.0, "end_off_j": 0.0, "rz_factor": 0.0}],
        "load_patterns": [{"name": "AXIAL", "type": "DEAD", "sw_mult": 0.0, "auto_lateral": "None"}],
        "loads": [{"pattern": "AXIAL", "type": "nodal", "node_id": 2, "fx": 0.0, "fy": 0.0,
                   "fz": -spec["P"], "mx": 0.0, "my": 0.0, "mz": 0.0}],
        "load_cases": [
            {"name": "AXIAL", "type": "Nonlinear Static", "loads": [["AXIAL", 1.0]],
             "geom_nonlin": "Large Displacements", "nl_params": {**nl_base, "continue_from_case": None, "load_application": "Full Load"},
             "opensees": axial_opensees},
            {"name": "Cyclic", "type": "Nonlinear Static", "loads": [], "geom_nonlin": "Large Displacements",
             "nl_params": {**nl_base, "continue_from_case": "AXIAL", "load_application": "Displacement Control",
                           "disp_control_node_id": 2, "disp_control_dof": "U1", "disp_control_magnitude": max(map(abs, spec["raw_x"])) * 1e-3},
             "opensees": opensees},
        ],
        "reference_curves": [make_reference_curve(spec["name"] + " PEER experiment", spec["raw_x"], spec["raw_y"], "mm", "kN",
                                                   source="force_displacement.txt", notes="Full source path; experimental data unchanged.")],
        "peer_validation": {
            "specimen_id": spec["id"], "metadata_source": "../metadata.txt", "force_displacement_source": "../force_displacement.txt",
            "trial_parameters": params, "constitutive_assumptions": assumptions,
            "source_declared_count": spec["source_declared_count"], "source_row_count": spec["source_row_count"],
            "p_delta_source": spec["p_delta_source"], "test_configuration": spec["test_configuration"],
        },
    }
    for key in ("hinge_properties", "frame_hinges", "tendon_sections", "cable_sections", "tendons", "cables", "slabs",
                "area_elements", "area_sections", "constraints", "link_properties", "links", "mass_sources", "plot_functions",
                "pushover_param_sets", "load_combos"):
        data[key] = []
    data.update(functions={}, th_functions={}, virtual_measurements={})
    builder = NonlinearSectionBuilder(data, ops=None, fiber_size_ratio=params["fiber_size_ratio"], n_int_pts=params["n_int_pts"])
    plan = builder.plan_section("PEER_section")
    if plan is None:
        raise SpecimenBuildError("OpenCivil fiber-section preflight failed: " + "; ".join(builder.warnings))
    if len(plan.bars) != spec["num_bars"]:
        raise SpecimenBuildError("OpenCivil emitted longitudinal bar count differs from measured count")
    data["peer_validation"]["preflight_warnings"] = builder.warnings
    data["peer_validation"]["confined_fc_ratio"] = plan.concrete["core"]["params"]["fcc_ratio"]
    return data


def write_new_json(path, data):
    path = Path(path).resolve()
    if not path.is_relative_to(PEER_ROOT):
        raise ValueError("New output must remain within validation/peer")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--start-id", type=int, default=1)
    parser.add_argument("--end-id", type=int, default=999999)
    parser.add_argument("--filename", default="baseline_000.mf")
    args = parser.parse_args()
    if bool(args.folder) == bool(args.all):
        parser.error("Choose --folder or --all")
    folders = [Path(args.folder)] if args.folder else sorted(path for path in PEER_ROOT.iterdir() if path.is_dir() and (path / "metadata.txt").exists())
    counts = {"built": 0, "unsupported": 0, "existing": 0}
    for folder in folders:
        text = (folder / "metadata.txt").read_text(encoding="utf-8-sig")
        sid = specimen_id(folder, text)
        if sid is None or not args.start_id <= sid <= args.end_id:
            continue
        target = folder / "model" / "trials" / args.filename
        if target.exists():
            counts["existing"] += 1
            continue
        try:
            data = build_model(folder)
        except (SpecimenBuildError, FileNotFoundError) as exc:
            reason_path = folder / "model" / "build_status.txt"
            reason_path.parent.mkdir(parents=True, exist_ok=True)
            if not reason_path.exists():
                with reason_path.open("x", encoding="utf-8") as handle:
                    handle.write("Model not built: " + str(exc) + "\nNo experimental error was measured.\n")
            counts["unsupported"] += 1
            print("UNSUPPORTED", folder.name, "=>", str(exc), flush=True)
            continue
        write_new_json(target, data)
        counts["built"] += 1
        print("BUILT", folder.name, "=>", target.name, flush=True)
    print(json.dumps(counts), flush=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
