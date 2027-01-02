"""Add-only metadata-driven OpenCivil/OpenSees trial builder, after feature survey.

Importing or build_model() performs pure section preflight, never an analysis.
Measured source values remain fixed; constitutive/numerical choices are logged.
Automatic-adapter limits are explicitly distinct from whole-software limits.
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import math
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
PEER_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(PEER_ROOT))

import build_peer_models as v1
from core.properties import CircularSection, OctagonalSection, Material, NonlinearMaterialData, RectangularSection, ReinforcementData
from core.reference_curve import make_reference_curve
from core.opensees_port.os_nonlinear import ConversionError, NonlinearSectionBuilder, bond_slip_params, hinge_length, MISSING_FU_CONVENTION
from core.opensees_port.os_materials import CONCRETE_MODELS, STEEL_MODELS, emit_material, resolve_params

metadata_sections = v1.metadata_sections
specimen_id = v1.specimen_id
HEADINGS = v1.HEADINGS
NUMBER = v1.NUMBER
NUMERIC = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eEdD][+-]?\d+)?$")
KNOWN_INCOMPLETE = {165, 169, 170, 171, 410}
KNOWN_UNAVAILABLE = {235, 236}


class SpecimenBuildError(ValueError):
    status = "build_blocked"
    native_candidate = False


class SourceDataError(SpecimenBuildError):
    status = "source_data_incomplete"


class MeasuredInputError(SpecimenBuildError):
    status = "measured_input_missing"


class OpenSeesRouteLimit(SpecimenBuildError):
    status = "opensees_route_limit"
    native_candidate = True


class TrialParameterError(SpecimenBuildError):
    status = "invalid_trial_parameter"


def value(pattern, text, name, *, minimum=None, optional=False):
    try:
        return v1.value(pattern, text, name, minimum=minimum, optional=optional)
    except v1.SpecimenBuildError as exc:
        raise MeasuredInputError(str(exc)) from exc


def integer(pattern, text, name, minimum=0):
    result = value(pattern, text, name, minimum=minimum)
    if not result.is_integer():
        raise MeasuredInputError("noninteger measured " + name)
    return int(result)


def longitudinal_ultimate(pattern, text, name):
    """Only absent/zero strength is missing; a negative reported value is invalid."""
    result = value(pattern, text, name, optional=True)
    if result is None or result == 0:
        return None
    if result < 0:
        raise MeasuredInputError(name + " must be positive or zero/unreported")
    return result


def reported_effective_legs(ties):
    """Keep the source's directional equivalent; do not replace 3.4 by geometry.

    RD records use a rounded equivalent-steel convention consistent with
    2 + sqrt(2), rather than a count of physical supports or shear cut legs.
    """
    result = value(r"Number of Shear Legs:\s*" + NUMBER, ties, "shear leg count", minimum=2)
    return int(result) if result.is_integer() else result


def source_cells(line):
    # Preserve empty leading tab cells: a blank displacement/load plus an index
    # is source padding, not a measured row with the index as displacement.
    return [part.strip() for part in line.split("\t")] if "\t" in line else line.split()


def parse_force_displacement(path):
    path = Path(path)
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    if text.lstrip().upper().startswith("UNAVAILABLE"):
        raise SourceDataError("PEER source has no force-displacement Resources link; no experimental curve exists")
    lines = text.splitlines()
    if len(lines) < 5:
        raise SourceDataError("insufficient measured force-displacement resource")
    header_fields = source_cells(lines[1])
    declared = None
    if header_fields and NUMERIC.fullmatch(header_fields[0]):
        count = float(header_fields[0].replace("D", "E").replace("d", "e"))
        if math.isfinite(count) and count >= 0 and count.is_integer():
            declared = int(count)
    rows, extras, padding, malformed = [], [], [], []
    for source_line, line in enumerate(lines[2:], start=3):
        cells = source_cells(line)
        if len(cells) >= 2 and all(NUMERIC.fullmatch(cell) for cell in cells[:2]):
            pair = [float(cell.replace("D", "E").replace("d", "e")) for cell in cells[:2]]
            if not all(math.isfinite(number) for number in pair):
                raise SourceDataError(f"nonfinite measured source pair at row {source_line}")
            rows.append(pair)
            if len(cells) > 2:
                extras.append({"source_row": source_line, "additional_columns": cells[2:]})
        elif len(cells) >= 2 and not cells[0] and not cells[1]:
            padding.append({"source_row": source_line, "additional_columns": cells[2:]})
        elif line.strip():
            malformed.append({"source_row": source_line, "text": line})
    if malformed:
        raise SourceDataError(f"{len(malformed)} nonnumeric/nonblank measured source rows; first row {malformed[0]['source_row']}")
    if len(rows) < 3 or not any(pair[1] for pair in rows):
        raise SourceDataError("insufficient measured force-displacement path")
    return {"data": rows, "declared_count": declared, "header": lines[:2],
            "header_extra_tokens": header_fields[1:], "count_mismatch": declared is not None and declared != len(rows),
            "source_short": declared is not None and len(rows) < declared,
            "extra_columns": extras, "excluded_padding_rows": padding,
            "sha256": hashlib.sha256(raw).hexdigest(), "source_file": path.name}


def source_gate(folder, sid):
    original = folder / "force_displacement.txt"
    if sid in KNOWN_UNAVAILABLE:
        raise SourceDataError("PEER metadata has no Resources link; force-displacement data unavailable")
    table = parse_force_displacement(original)
    if table["source_short"] or sid in KNOWN_INCOMPLETE:
        refetch = folder / "force_displacement_refetch.txt"
        if not refetch.exists():
            raise SourceDataError(f"source data incomplete: {len(table['data'])}/{table['declared_count']} measured rows; one refetch required")
        second = parse_force_displacement(refetch)
        if second["source_short"] or sid in KNOWN_INCOMPLETE:
            raise SourceDataError(f"source data incomplete after one refetch: {len(second['data'])}/{second['declared_count']} measured rows; no filling permitted")
        second["original_sha256"] = table["sha256"]
        second["source_refetched_once"] = True
        return second
    table["source_refetched_once"] = False
    return table


def load_specimen(folder):
    folder = Path(folder).resolve()
    if folder.parent != PEER_ROOT:
        raise ValueError("Specimen folder must be directly under validation/peer")
    text = (folder / "metadata.txt").read_text(encoding="utf-8-sig")
    sid = specimen_id(folder, text)
    table = source_gate(folder, sid)
    sections = metadata_sections(text)
    info, material, geometry, loading, long, ties = (sections.get(key, "") for key in HEADINGS[:6])
    def label(pattern, part, name):
        match = re.search(pattern, part, re.I | re.M)
        if not match:
            raise MeasuredInputError("missing measured " + name)
        return match.group(1).strip()
    spec = {"id": sid, "name": label(r"^Name:[ \t]*(.+)$", info, "name"),
            "type": label(r"^Type:[ \t]*(.+)$", info, "type"),
            "test_configuration": label(r"^Test Configuration:[ \t]*(.+)$", geometry, "test configuration"),
            "folder": str(folder), "metadata_sections": sections, "metadata_text": text}
    spec["fc"] = value(r"Concrete Strength:\s*" + NUMBER, material, "concrete strength", minimum=1e-9) * 1e6
    spec["P"] = value(r"Axial Load:\s*" + NUMBER, loading, "constant axial load", minimum=0) * 1e3
    spec["L_inflection"] = value(r"L-Inflection:\s*" + NUMBER, geometry, "equivalent cantilever length", minimum=1e-9) * 1e-3
    length = value(r"L-Measured:\s*" + NUMBER, geometry, "measurement length", minimum=1e-9, optional=True)
    spec["L_measured"] = length * 1e-3 if length is not None else None
    spec["p_delta_source"] = label(r"^P-D:[ \t]*(.+)$", loading, "P-D force convention")
    if spec["p_delta_source"].lower() not in ("shear provided", "feff provided"):
        raise OpenSeesRouteLimit("source ram/P-D force convention requires additional test geometry: " + spec["p_delta_source"])
    transverse = re.search(r"Transverse Steel:(.*?)(?:Longitudinal Steel:|$)", material, re.S)
    longitudinal = re.search(r"Longitudinal Steel:(.*)$", material, re.S)
    if not transverse or not longitudinal:
        raise MeasuredInputError("missing measured steel properties")
    spec["tie_fy"] = value(r"Yield Stress:\s*" + NUMBER, transverse.group(1), "transverse yield stress", minimum=1e-9) * 1e6
    fu = value(r"Strength:\s*" + NUMBER, transverse.group(1), "transverse ultimate stress", minimum=1e-9, optional=True)
    spec["tie_fu"] = fu * 1e6 if fu is not None else None
    ls = longitudinal.group(1)
    corner = "Corner Yield Stress:" in ls
    spec["long_fy"] = value((r"Corner Yield Stress:\s*" if corner else r"Yield Stress:\s*") + NUMBER, ls, "longitudinal yield stress", minimum=1e-9) * 1e6
    fu = longitudinal_ultimate((r"Corner Yield Stress:[^\n]*Strength:\s*" if corner else r"Strength:\s*") + NUMBER, ls, "longitudinal ultimate stress")
    spec["long_fu"] = fu * 1e6 if fu is not None else None
    if spec["long_fu"] is not None and spec["long_fu"] <= spec["long_fy"]:
        raise OpenSeesRouteLimit("reported longitudinal fu must exceed fy; only unreported fu uses the plateau convention")
    spec["intermediate_fy"] = value(r"Intermediate Yield Stress:\s*" + NUMBER, ls, "intermediate yield stress", minimum=1e-9, optional=True) if corner else None
    spec["intermediate_fu"] = longitudinal_ultimate(r"Intermediate Yield Stress:[^\n]*Strength:\s*" + NUMBER, ls, "intermediate ultimate stress") if corner else None
    spec["num_bars"] = integer(r"Number of Bars:\s*" + NUMBER, long, "longitudinal bar count", minimum=2)
    if spec["type"].lower() == "rectangular":
        spec["shape"] = "rectangular"
        spec["b"] = value(r"Width:\s*" + NUMBER, geometry, "section width", minimum=1e-9) * 1e-3
        spec["h"] = value(r"Depth:\s*" + NUMBER, geometry, "section depth", minimum=1e-9) * 1e-3
        spec["long_d"] = value(r"Diameter:\s*" + NUMBER + r"\s*\(mm\)\s*corner", long, "corner bar diameter", minimum=1e-9) * 1e-3
        mid_d = value(r"\|\s*" + NUMBER + r"\s*\(mm\)\s*intermediate", long, "intermediate diameter", minimum=1e-9, optional=True)
        perp = label(r"Perpendicular to Load:([^\n]*)", long, "perpendicular reinforcement layout")
        parallel = label(r"Parallel to Load:([^\n]*)", long, "parallel reinforcement layout")
        spec["n2"] = integer(r"Number of intermediate bars:\s*" + NUMBER, perp, "perpendicular bar count") + 2
        spec["n3"] = integer(r"Number of intermediate bars:\s*" + NUMBER, parallel, "parallel bar count") + 2
        expected = 2 * spec["n2"] + 2 * (spec["n3"] - 2)
        if expected != spec["num_bars"]:
            raise OpenSeesRouteLimit(f"standard perimeter mapping emits {expected} versus {spec['num_bars']} measured bars; assess native custom fibers")
        if spec["n2"] + spec["n3"] > 4:
            if mid_d is None:
                raise MeasuredInputError("missing measured intermediate diameter")
            if not math.isclose(mid_d * 1e-3, spec["long_d"], rel_tol=1e-9):
                raise OpenSeesRouteLimit("mixed longitudinal diameters require the existing native custom-fiber route")
            for name in ("fy", "fu"):
                mid = spec["intermediate_" + name]
                if name == "fu" and mid is None and spec["long_fu"] is None:
                    continue
                if mid is None:
                    raise OpenSeesRouteLimit("missing intermediate " + name + " for standard adapter; assess native measured backbone")
                if spec["long_" + name] is None:
                    raise OpenSeesRouteLimit("mixed reported and missing longitudinal fu require separate measured materials")
                if not math.isclose(mid * 1e6, spec["long_" + name], rel_tol=1e-9):
                    raise OpenSeesRouteLimit("mixed longitudinal materials require the existing native custom-fiber route")
        cover2 = value(r"Clear cover:\s*" + NUMBER, perp, "perpendicular cover", minimum=0) * 1e-3
        cover3 = value(r"Clear cover:\s*" + NUMBER, parallel, "parallel cover", minimum=0) * 1e-3
        if not math.isclose(cover2, cover3, rel_tol=1e-9, abs_tol=1e-12):
            raise OpenSeesRouteLimit("unequal directional covers require the existing native custom-fiber route")
        spec["cover"] = cover2
        spec["tie_d"] = value(r"Bar Diameter:\s*" + NUMBER, ties, "tie diameter", minimum=1e-9) * 1e-3
        spec["tie_spacing"] = value(r"Hoop Spacing:\s*" + NUMBER, ties, "tie pitch", minimum=1e-9) * 1e-3
        spec["tie_legs"] = reported_effective_legs(ties)
        tie_type = label(r"^Type:[ \t]*([^\n]*)", ties, "transverse arrangement").lower()
        spec["tie_layout"] = "rect_octagonal" if "octagonal" in tie_type else "rect_interlocking" if "interlocking" in tie_type else "rect" if "rectangular" in tie_type else None
        if spec["tie_layout"] is None:
            raise OpenSeesRouteLimit("unmapped transverse arrangement: " + tie_type)
    elif spec["type"].lower() in ("spiral", "circular"):
        spec["shape"] = "circular"
        cross = label(r"Cross-Section:[ \t]*([^\n]*)", geometry, "concrete cross-section shape")
        if cross.lower() == "octagonal":
            spec["shape"] = "octagonal"
            spec["shape_assumptions"] = [
                "Reported Octagonal is represented as a regular octagon (regularity assumed).",
                "Reported depth is assumed to be the regular octagon's flat-to-flat distance.",
                "Circular hoop/spiral core diameter equals depth minus twice cover to hoop center; bars lie on a circle.",
            ]
        elif cross.lower() not in ("circular", "circle", "round"):
            raise OpenSeesRouteLimit("reported " + cross + " is not circular concrete; assess native custom fibers without approximating shape")
        if spec["shape"] == "octagonal":
            spec["d"] = value(r"(?:Diameter|Depth):\s*" + NUMBER, geometry, "octagonal flat-to-flat depth", minimum=1e-9) * 1e-3
        else:
            spec["d"] = value(r"Diameter:\s*" + NUMBER, geometry, "section diameter", minimum=1e-9) * 1e-3
        spec["long_d"] = value(r"Diameter:\s*" + NUMBER, long, "longitudinal diameter", minimum=1e-9) * 1e-3
        spec["tie_d"] = value(r"Diameter Spiral:\s*" + NUMBER, ties, "spiral diameter", minimum=1e-9) * 1e-3
        spec["tie_spacing"] = value(r"Hoop Spacing, Sv:\s*" + NUMBER, ties, "spiral pitch", minimum=1e-9) * 1e-3
        center = value(r"Cover to (?:Center|Ctr\.) of Hoop Bar:\s*" + NUMBER, ties, "hoop-center cover", minimum=0) * 1e-3
        spec["cover"] = center - spec["tie_d"] / 2
        if spec["cover"] < 0:
            raise MeasuredInputError("reported hoop-center cover smaller than half hoop diameter")
        spec["tie_layout"], spec["tie_legs"] = "rect", 2
    else:
        raise OpenSeesRouteLimit("unmapped measured specimen type: " + spec["type"])
    comments = re.search(r"^Comments:[ \t]*(.*)$", info, re.M)
    spec["comments"] = comments.group(1).strip() if comments else ""
    if re.search(r"eccentric|biaxial|bidirectional|bi-directional|variable axial|varying axial|lap splice|lap-splice|hollow|multiple ring", spec["comments"], re.I):
        raise OpenSeesRouteLimit("standard equivalent-cantilever scaffold needs a test-specific/native route for metadata feature: " + spec["comments"])
    spec.update(raw_x=[row[0] for row in table["data"]], raw_y=[row[1] for row in table["data"]],
                source_declared_count=table["declared_count"], source_row_count=len(table["data"]),
                source_count_mismatch=table["count_mismatch"], source_header_extra_tokens=table["header_extra_tokens"],
                source_format={key: val for key, val in table.items() if key != "data"})
    return spec


def parameter_defaults(spec):
    params = v1.parameter_defaults(spec)
    params.update(concrete_hysteresis_type="Takeda", rebar_hysteresis_type="Kinematic", os_rupture=False,
                  final_slope_mult=-0.1, rebar_parametric_model="Park", geom_nonlin="Large Displacements",
                  test_type="NormDispIncr", relax_on_fail=True, relax_ceiling=1e-5, safety_check=True,
                  load_steps=10, num_elements=1,
                  shear_parameters={"shear_stiffness": "cracked", "alpha": 0.01, "pinchX": 0.5, "pinchY": 0.5,
                                    "damage1": 0.0, "damage2": 0.0, "beta": 0.0, "e3_mult": 3.0,
                                    "k0_scale": 1.0, "Vy_scale": 1.0})
    return params


def change_parameter(parameters, dotted_key, new_value):
    """Return one-control child, accepting catalog/shear dotted field paths."""
    result = copy.deepcopy(parameters)
    keys = dotted_key.split(".")
    current = result
    for key in keys[:-1]:
        if key not in current or not isinstance(current[key], dict):
            raise TrialParameterError("unknown nested trial parameter: " + dotted_key)
        current = current[key]
    if len(keys) == 1 and keys[-1] not in current:
        raise TrialParameterError("unknown trial parameter: " + dotted_key)
    current[keys[-1]] = new_value
    return result


def validate_parameters(params, spec):
    for key in ("eps_c0", "eps_cu", "steel_E", "steel_eps_sh", "steel_eps_su", "step_size", "tolerance", "relax_ceiling"):
        if not isinstance(params[key], (float, int)) or not math.isfinite(params[key]) or params[key] <= 0:
            raise TrialParameterError(key + " must be finite and positive")
    if not isinstance(params["rho_s_scale"], (float, int)) or not math.isfinite(params["rho_s_scale"]) or params["rho_s_scale"] <= 0:
        raise TrialParameterError("rho_s_scale must be finite and positive; converter maps literal zero back to1")
    for key in ("core_eps_cu_user", "final_slope_mult"):
        if not isinstance(params[key], (float, int)) or not math.isfinite(params[key]):
            raise TrialParameterError(key + " must be finite")
    for key in ("bar_slip", "shear_spring", "os_rupture", "relax_on_fail", "safety_check"):
        if not isinstance(params[key], bool):
            raise TrialParameterError(key + " must be boolean")
    if params["concrete_popovics_r"] <= 1 or not math.isfinite(params["concrete_popovics_r"]):
        raise TrialParameterError("concrete_popovics_r must exceed one")
    if params["steel_eps_su"] <= params["steel_eps_sh"]:
        raise TrialParameterError("steel ultimate strain must exceed hardening onset")
    for key, low, high in (("fiber_size_ratio", 1, 999), ("n_int_pts", 2, 20), ("num_elements", 1, 20), ("max_iter", 1, 10000), ("load_steps", 1, 10000)):
        if isinstance(params[key], bool) or not isinstance(params[key], int) or not low <= params[key] <= high:
            raise TrialParameterError(f"{key} must be integer in [{low},{high}]")
    options = {"integration": ("HingeRadau", "Lobatto"), "geom_nonlin": ("None", "P-Delta", "Large Displacements"),
               "test_type": ("NormDispIncr", "NormUnbalance", "EnergyIncr"),
               "algorithm": ("Newton", "ModifiedNewton", "NewtonLineSearch", "KrylovNewton", "BFGS", "Broyden"),
               "slip_concrete": ("stiff", "full", "scaled"), "core_eps_cu_mode": ("Mander", "User"),
               "concrete_hysteresis_type": ("Takeda", "Concrete", "Elastic"),
               "rebar_hysteresis_type": ("Kinematic", "Elastic"), "rebar_parametric_model": ("Park", "Simple")}
    for key, choices in options.items():
        if params[key] not in choices:
            raise TrialParameterError(key + " has no verified mapping: " + str(params[key]))
    if params["concrete_model"] not in CONCRETE_MODELS or params["steel_model"] not in STEEL_MODELS:
        raise TrialParameterError("unknown catalog material")
    for key, catalog, selected in (("concrete_os_params", CONCRETE_MODELS, "concrete_model"), ("steel_os_params", STEEL_MODELS, "steel_model")):
        if not isinstance(params[key], dict):
            raise TrialParameterError(key + " must be a dictionary")
        allowed = {entry["key"] for entry in catalog[params[selected]]["params"]}
        unknown = set(params[key]) - allowed
        if unknown:
            raise TrialParameterError(f"{key}: inactive/unknown controls for {params[selected]}: {sorted(unknown)}")
    expected = set(parameter_defaults(spec)["shear_parameters"])
    if set(params["shear_parameters"]) != expected:
        raise TrialParameterError("shear_parameters must contain exactly the surveyed active controls")
    if params["shear_parameters"]["shear_stiffness"] not in ("cracked", "uncracked"):
        raise TrialParameterError("unknown shear stiffness choice")
    if params["shear_spring"] and spec["shape"] != "rectangular":
        raise OpenSeesRouteLimit("circular automatic shear-spring derivation unavailable; circular flexural/spiral confinement is supported")
    if params["hinge_length"] < 0 or not math.isfinite(params["hinge_length"]):
        raise TrialParameterError("hinge_length must be finite and nonnegative")
    for key in ("slip_R", "slip_b", "slip_sy_mult", "slip_su_mult"):
        if not isinstance(params[key], (float, int)) or not math.isfinite(params[key]) or params[key] <= 0:
            raise TrialParameterError(key + " must be finite and positive")
    for key, val in params["shear_parameters"].items():
        if key != "shear_stiffness" and (not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0):
            raise TrialParameterError("shear_parameters." + key + " must be finite and nonnegative")
    if spec["long_fu"] is None and params["bar_slip"]:
        raise OpenSeesRouteLimit("bar slip unavailable: longitudinal fu not reported in the PEER record")


class _MaterialRecorder:
    """Pure recorder: captures exact catalog arguments without an OpenSees domain."""
    def __init__(self):
        self.calls = []

    def uniaxialMaterial(self, *arguments):
        self.calls.append(list(arguments))


def record_material_emission(kind, name, context, wrap=False, rupture=False):
    recorder = _MaterialRecorder()
    tag = emit_material(recorder, kind, name, 1, context, context["user"], rupture=rupture, next_tag=lambda: 2)
    if wrap:
        recorder.uniaxialMaterial("PathIndependent", 3, tag)
    return recorder.calls


def build_model(folder, parameters=None):
    spec = load_specimen(folder)
    params = parameter_defaults(spec)
    if parameters:
        unknown = set(parameters) - set(params)
        if unknown:
            raise TrialParameterError("unknown trial parameters: " + ", ".join(sorted(unknown)))
        params.update(copy.deepcopy(parameters))
    validate_parameters(params, spec)
    E = params["concrete_popovics_r"] / (params["concrete_popovics_r"] - 1) * spec["fc"] / params["eps_c0"]
    concrete_nl = NonlinearMaterialData(hysteresis_type=params["concrete_hysteresis_type"], eps_c0=params["eps_c0"],
                    eps_cu=params["eps_cu"], final_slope_mult=params["final_slope_mult"],
                    core_eps_cu_mode=params["core_eps_cu_mode"], core_eps_cu_user=params["core_eps_cu_user"],
                    os_concrete_model=params["concrete_model"], os_params=params["concrete_os_params"]).to_dict()
    rebar_nl = NonlinearMaterialData(hysteresis_type=params["rebar_hysteresis_type"], rebar_parametric_model=params["rebar_parametric_model"],
                    rebar_eps_sh=params["steel_eps_sh"], rebar_eps_su=params["steel_eps_su"],
                    os_steel_model=params["steel_model"], os_rupture=params["os_rupture"], os_params=params["steel_os_params"]).to_dict()
    # Transverse cyclic catalog options are not emitted as hoop fibers. Keep
    # their confinement backbone independent of a longitudinal catalog trial.
    tie_nl = NonlinearMaterialData(hysteresis_type="Kinematic", rebar_eps_sh=params["steel_eps_sh"],
                    rebar_eps_su=params["steel_eps_su"], rebar_parametric_model=params["rebar_parametric_model"]).to_dict()
    materials = [v1.material_dict("PEER_concrete", "concrete", E, .2, spec["fc"], 0., concrete_nl),
                 v1.material_dict("PEER_longitudinal", "rebar", params["steel_E"], .3, spec["long_fy"], spec["long_fu"] or 0., rebar_nl),
                 v1.material_dict("PEER_transverse", "rebar", params["steel_E"], .3, spec["tie_fy"], spec["tie_fu"] or 0.,
                    tie_nl if spec["tie_fu"] is not None and spec["tie_fu"] > spec["tie_fy"] else None)]
    dummy = Material("PEER_concrete", E, .2, 0., "concrete", spec["fc"])
    if spec["shape"] == "rectangular":
        section = RectangularSection("PEER_section", dummy, spec["b"], spec["h"])
        shape_fields = {"b": spec["b"], "h": spec["h"]}
    elif spec["shape"] == "octagonal":
        try:
            section = OctagonalSection("PEER_section", dummy, spec["d"])
        except ValueError as exc:
            raise OpenSeesRouteLimit(str(exc)) from exc
        shape_fields = {"d": spec["d"]}
    else:
        section = CircularSection("PEER_section", dummy, spec["d"])
        shape_fields = {"d": spec["d"]}
    reinforcement = ReinforcementData(long_bar_material="PEER_longitudinal", tie_bar_material="PEER_transverse", design_type="column",
                    config="circular" if spec["shape"] == "octagonal" else spec["shape"], confinement_type="spiral" if spec["shape"] in ("circular", "octagonal") else "ties",
                    clear_cover=spec["cover"], num_bars_2dir=spec.get("n2", 0), num_bars_3dir=spec.get("n3", 0),
                    num_bars_circ=spec["num_bars"] if spec["shape"] in ("circular", "octagonal") else 0,
                    long_bar_size="PEER_long_bar", tie_bar_size="PEER_tie_bar", tie_spacing=spec["tie_spacing"],
                    num_ties_2dir=spec["tie_legs"], num_ties_3dir=spec["tie_legs"], tie_layout=spec["tie_layout"], rho_s_scale=params["rho_s_scale"]).to_dict()
    section_data = {"name": section.name, "type": spec["shape"], "mat_name": "PEER_concrete", "color": [.3, .5, .8, 1.],
                    "modifiers": section.modifiers, "properties": {"A": section.A, "J": section.J, "I22": section.I22, "I33": section.I33,
                    "As2": section.Asy, "As3": section.Asz, "theta_p": 0.}, "reinforcement": reinforcement, **shape_fields}
    shear = {"k0": "auto", "Vy": "auto", "N": spec["P"], **params["shear_parameters"]} if params["shear_spring"] else None
    osblock = {key: params[key] for key in ("test_type", "tolerance", "max_iter", "algorithm", "step_size", "load_steps", "n_int_pts",
                    "fiber_size_ratio", "integration", "hinge_length", "bar_slip", "safety_check", "slip_R", "slip_b", "slip_sy_mult",
                    "slip_su_mult", "slip_concrete", "relax_on_fail", "relax_ceiling")}
    osblock.update(path_mode="History Table", disp_history=[x * .001 for x in spec["raw_x"]], load_path_mode="Monotonic", load_history=[], shear_spring=shear)
    axialblock = copy.deepcopy(osblock)
    axialblock.update(path_mode="Single Target", disp_history=[])
    L, ne = spec["L_inflection"], params["num_elements"]
    node_ids = [1] + list(range(3, ne + 2)) + [2]
    nodes = [{"id": nid, "x": 0., "y": 0., "z": L * i / ne, "restraints": [i == 0] * 6, "diaphragm": None}
             for i, nid in enumerate(node_ids)]
    elements = [{"id": i + 1, "n1_id": node_ids[i], "n2_id": node_ids[i + 1], "sec_name": "PEER_section", "beta": 0.,
                 "rel_i": [False] * 6, "rel_j": [False] * 6, "cardinal": 10, "off_i": [0.] * 3, "off_j": [0.] * 3,
                 "end_off_i": 0., "end_off_j": 0., "rz_factor": 0.} for i in range(ne)]
    nlbase = {"results_saved": "Final State Only", "max_saved_states": 1, "save_positive_disp_only": False, "continue_if_no_converge": False}
    assumptions = ["Measured geometry, strengths, bar counts/diameters/cover, axial load and all first-two-column source pairs are fixed.",
                   "PEER source is already equivalent cantilever, displacement mm and force kN; L-Inflection is used without L-Measured rescaling.",
                   "Support at global origin; Shear uses lateral base reaction and Feff uses support-referenced base moment/L.",
                   "Concrete E=r/(r-1)*fc/eps_c0, steel E, all strain/backbone/catalog/spring parameters and hinge length are constitutive trial choices, not measured values.",
                   "Poisson ratios0.2/0.3 are software defaults; density0 and selfweight multiplier0 avoid adding unreported axial load.",
                   "Bar area=pi*d^2/4 is derived from diameter. Reported rectangular shear-leg count maps to both transverse directions; no independent second-direction measurement claimed.",
                   "Circular cover is converted from hoop-center cover to outside-tie cover by subtracting tie_d/2.",
                   "Transverse steel catalog options are not emitted as cyclic hoop fibers; its measured strengths and chosen backbone feed confinement.",
                   "Mesh count and quadrature/fiber/convergence settings are numerical trial parameters; changing mesh can alter hinge localization."]
    assumptions.extend(spec.get("shape_assumptions", []))
    if spec["long_fu"] is None:
        assumptions.append("longitudinal fu not reported in the PEER record. " + MISSING_FU_CONVENTION)
    if spec["tie_fu"] is None or spec["tie_fu"] <= spec["tie_fy"]:
        assumptions.append("Missing/invalid transverse fu remains missing (fu=0 sentinel if absent, nonlinear=None); use documented Mander ultimate-strain fallback without inventing strength.")
    inactive = ["final_slope_mult: get_control_points accepts it but does not use it in automatic OpenSees contexts"]
    if params["integration"] != "Lobatto":
        inactive.append("n_int_pts: HingeRadau uses fixed quadrature")
    if params["integration"] != "HingeRadau":
        inactive.append("hinge_length: Lobatto has no end-hinge rule")
    if params["concrete_model"] in ("ConcreteCM", "Concrete06", "Concrete07", "ConcreteD"):
        inactive.extend(["eps_cu: selected law has no crushing cutoff", "core_eps_cu_mode/user: selected law has no crushing cutoff"])
    if params["core_eps_cu_mode"] != "User":
        inactive.append("core_eps_cu_user: core_eps_cu_mode is not User")
    if not params["bar_slip"]:
        inactive.append("slip_*: bar_slip is disabled")
    if not params["shear_spring"]:
        inactive.append("shear_parameters.*: shear_spring is disabled")
    if not params["relax_on_fail"]:
        inactive.append("relax_ceiling: relaxation is disabled")
    if params["steel_model"] == "ReinforcingSteel":
        steel_choices = params["steel_os_params"]
        if steel_choices.get("buckle", "None") == "None":
            inactive.append("steel_os_params.lsr/beta/r/gama/alpha: steel buckling is disabled")
        elif steel_choices.get("buckle") == "GA":
            inactive.append("steel_os_params.alpha: GA buckling uses beta/r/gama instead")
        elif steel_choices.get("buckle") == "DM":
            inactive.append("steel_os_params.beta/r/gama: DM buckling uses alpha instead")
        if not steel_choices.get("fatigue", False):
            inactive.append("steel_os_params.Cf/alpha_f/Cd: steel fatigue is disabled")
        if not steel_choices.get("iso", False):
            inactive.append("steel_os_params.a1/limit: steel isotropic hardening is disabled")
    data = {"info": {"name": spec["name"], "units": "kN, mm, C", "analysis_engine": "opensees", "active_dofs": [True] * 6},
            "graphics": {}, "grid": {"x": [0.], "y": [0.], "z": [node["z"] for node in nodes]}, "materials": materials,
            "sections": [section_data], "nodes": nodes, "elements": elements,
            "rebar_sizes": [{"id": "PEER_long_bar", "diameter": spec["long_d"], "area": math.pi * spec["long_d"]**2 / 4},
                            {"id": "PEER_tie_bar", "diameter": spec["tie_d"], "area": math.pi * spec["tie_d"]**2 / 4}],
            "load_patterns": [{"name": "AXIAL", "type": "DEAD", "sw_mult": 0., "auto_lateral": "None"}],
            "loads": [{"pattern": "AXIAL", "type": "nodal", "node_id": 2, "fx": 0., "fy": 0., "fz": -spec["P"], "mx": 0., "my": 0., "mz": 0.}],
            "load_cases": [{"name": "AXIAL", "type": "Nonlinear Static", "loads": [["AXIAL", 1.]], "geom_nonlin": params["geom_nonlin"],
                            "nl_params": {**nlbase, "continue_from_case": None, "load_application": "Full Load"}, "opensees": axialblock},
                           {"name": "Cyclic", "type": "Nonlinear Static", "loads": [], "geom_nonlin": params["geom_nonlin"],
                            "nl_params": {**nlbase, "continue_from_case": "AXIAL", "load_application": "Displacement Control", "disp_control_node_id": 2,
                                          "disp_control_dof": "U1", "disp_control_magnitude": max(map(abs, spec["raw_x"])) * .001}, "opensees": osblock}],
            "reference_curves": [make_reference_curve(spec["name"] + " PEER experiment", spec["raw_x"], spec["raw_y"], "mm", "kN",
                                source=spec["source_format"]["source_file"], notes="Full chronological first-two-column source path unchanged.")],
            "peer_validation": {"builder": "build_peer_models_v2.py", "specimen_id": spec["id"], "metadata_source": "../metadata.txt",
                                "force_displacement_source": "../" + spec["source_format"]["source_file"], "trial_parameters": params,
                                "constitutive_assumptions": assumptions, "source_declared_count": spec["source_declared_count"],
                                "source_row_count": spec["source_row_count"], "source_format": spec["source_format"],
                                "p_delta_source": spec["p_delta_source"], "test_configuration": spec["test_configuration"],
                                "inactive_parameters": inactive, "engine_route": "ordinary OpenSees fiber column"}}
    if spec["shape"] == "octagonal":
        data["peer_validation"]["section_shape_assumptions"] = list(spec["shape_assumptions"])
        reference = data["reference_curves"][0]
        reference["configuration"] = spec["test_configuration"] + "; " + " ".join(spec["shape_assumptions"])
        reference["notes"] += " " + " ".join(spec["shape_assumptions"])
    for key in ("hinge_properties", "frame_hinges", "tendon_sections", "cable_sections", "tendons", "cables", "slabs", "area_elements",
                "area_sections", "constraints", "link_properties", "links", "mass_sources", "plot_functions", "pushover_param_sets", "load_combos"):
        data[key] = []
    data.update(functions={}, th_functions={}, virtual_measurements={})
    if spec["long_fu"] is None:
        from core.model import StructuralModel
        notes_set = StructuralModel.make_pushover_param_set("Default")
        notes_set["notes"] = "longitudinal fu not reported in the PEER record. " + MISSING_FU_CONVENTION
        data["pushover_param_sets"] = [notes_set]
    builder = NonlinearSectionBuilder(data, ops=None, fiber_size_ratio=params["fiber_size_ratio"], n_int_pts=params["n_int_pts"])
    try:
        plan = builder.plan_section("PEER_section")
    except ConversionError as exc:
        raise OpenSeesRouteLimit("section converter preflight: " + str(exc)) from exc
    if plan is None or len(plan.bars) != spec["num_bars"]:
        raise OpenSeesRouteLimit("standard section preflight failed or emitted bar count differs from measured count")
    contexts, resolved, emission = {}, {}, {}
    for role in ("cover", "core"):
        context = plan.concrete[role]["params"]
        contexts[role] = {key: context[key] for key in ("fpc", "epsc0", "epscu", "Ec", "fct", "et")}
        resolved[role] = resolve_params(CONCRETE_MODELS[params["concrete_model"]], context, context["user"])
        emission[role] = record_material_emission("concrete", params["concrete_model"], context, plan.concrete[role]["wrap"])
    context = plan.rebar["params"]
    contexts["longitudinal"] = {key: context[key] for key in ("fy", "fu", "Es", "esh", "eu", "Esh", "P")}
    if context.get("fu_missing"):
        contexts["longitudinal"].update(fu_missing=True, emitted_model="ElasticPP")
    resolved["longitudinal"] = resolve_params(STEEL_MODELS[params["steel_model"]], context, context["user"])
    emission["longitudinal"] = record_material_emission("steel", params["steel_model"], context, plan.rebar["wrap"], params["os_rupture"])
    data["peer_validation"].update(preflight_warnings=builder.warnings, confined_fc_ratio=plan.concrete["core"]["params"]["fcc_ratio"],
                                   material_contexts=contexts, resolved_catalog_parameters=resolved, material_emission_arguments=emission,
                                   material_wrappers={"cover": plan.concrete["cover"]["wrap"], "core": plan.concrete["core"]["wrap"],
                                                      "longitudinal": plan.rebar["wrap"], "rupture": params["os_rupture"]})
    numerical = {"member_lengths_m": [L / ne] * ne, "integration": params["integration"],
                 "active_gauss_count": params["n_int_pts"] if params["integration"] == "Lobatto" else "fixed HingeRadau"}
    if params["integration"] == "HingeRadau":
        lp = params["hinge_length"] or (0.08 * L / ne if spec["long_fu"] is None else hinge_length(L / ne, spec["long_fy"], spec["long_fu"]))
        if params["hinge_length"] == 0 and not params["bar_slip"] and spec["long_fu"] is not None:
            lp += .022 * spec["long_fy"] * 1e-6 * spec["long_d"]
        numerical["hinge_lengths_m"] = [lp] * ne
    if params["bar_slip"]:
        numerical["bond_slip"] = bond_slip_params(spec["long_d"], spec["long_fy"], spec["long_fu"], spec["fc"],
                                        b=params["slip_b"], R=params["slip_R"], su_mult=params["slip_su_mult"], sy_mult=params["slip_sy_mult"])
        numerical["strain_penetration_length_m"] = max(.022 * spec["long_fy"] * 1e-6 * spec["long_d"], .001)
    if params["shear_spring"]:
        builder.shear_spring = shear
        numerical["shear_spring"] = builder.shear_spring_params("PEER_section", L / ne)
    data["peer_validation"]["resolved_model_parameters"] = numerical
    return data


def write_new_json(path, data):
    v1.write_new_json(path, data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", required=True)
    parser.add_argument("--write", action="store_true", help="Write exactly one new trial model; otherwise preflight only")
    parser.add_argument("--filename", default="v2_baseline_000.mf")
    args = parser.parse_args()
    if Path(args.filename).name != args.filename or not args.filename.endswith(".mf"):
        parser.error("filename must be a simple new .mf filename")
    try:
        data = build_model(args.folder)
        if args.write:
            write_new_json(Path(args.folder) / "model" / "trials" / args.filename, data)
        print(json.dumps({"status": "written" if args.write else "preflight_only", "specimen_id": data["peer_validation"]["specimen_id"],
                          "source_rows": data["peer_validation"]["source_row_count"], "warnings": data["peer_validation"]["preflight_warnings"]}))
    except SpecimenBuildError as exc:
        print(json.dumps({"status": exc.status, "reason": str(exc), "native_candidate": exc.native_candidate}))
        return 2
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
