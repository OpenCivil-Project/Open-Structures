"""Reviewed campaign geometry idealizations; no response fitting or analysis.

The manual classifies RI and sketches a twelve-bar section. It does not give
specimen hoop coordinates. Only the two reviewed Gill source snapshots below
receive the explicitly declared schematic construction; other RI records keep
the existing Mander count treatment and lack MKP/SR polygon inputs.
"""
from __future__ import annotations

import copy
import hashlib
import math
import re
from pathlib import Path


POLICY_VERSION = "V3-directional-cover-reviewed-cages-1"
MANUAL_PATH = "Documentation/performance_database_manual_1-0.pdf"
REVIEWED_RI_METADATA = {
    3: "f3b1064101c8323274c2afdb8871501b45d05711d79313ed58c21d58818dd586",
    4: "bdf260f88927cfc91f045278e726f48c6a9d86a2f872207eb9fa5a226a13bee5",
}
NV_ASSUMPTION = (
    "The source Nv/Number of Shear Legs is one scalar, defined as the number of "
    "transverse shear bars in the cross section (manual Table 2.2, printed p.5 / "
    "PDF p.10). The ordinary Mander mapper uses it in both directions; this is "
    "a directional symmetry/count assumption, not two separately reported counts."
)
MANDER_RI_ASSUMPTION = (
    "RI Mander confinement uses the existing directional count approximation "
    "and ignores explicit hoop paths and supported-bar lists. MKP and SR use "
    "reviewed closed paths when supplied; unavailable topology is recorded for "
    "each candidate rather than excluding the Mander specimen."
)


def manual_evidence(root: Path) -> dict:
    path = Path(root) / MANUAL_PATH
    return {
        "path": MANUAL_PATH,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "figure": "Figure 2.1, confinement Type RI",
        "printed_page": 7,
        "pdf_page": 12,
        "classification": "Table 2.4, printed p.6 / PDF p.11",
        "cover_and_ratio_definitions": "Table 2.2, printed p.5 / PDF p.10",
        "geometry_policy": POLICY_VERSION,
    }


def _rectangle(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


# Each entry is individually identified on the drawing, not a rule based on
# study name, Nv, number of bars, or a match to the measured volume ratio.
TANAKA_RJ = {
    18: ("28d89640fcb2e3bcd315d0de81080bc2ebe1515ec82db29e024f8ef8f1a00e48", 3, 400, 80, "Unit 1; welded perimeter hoop, orthogonal single shanks."),
    19: ("b79ea1516732c365aaa97d419f636cdf48923829d2cd0783232df9fd92109fcd", 3, 400, 80, "Unit 2; hook ends alternate sides along the member; shank positions repeat."),
    22: ("569edca1b379aaaf2250f3803044ca53f8a95087f7bcb459d057d9a1c0f5864e", 4, 550, 110, "Unit 5; two single shanks each way at the intermediate stations."),
    24: ("abd01c43f8909f68180d875407b2ed5bddad2781566313088922ddef6f433e00", 4, 550, 90, "Unit 7; two single shanks each way at the intermediate stations."),
}


def reviewed_j_hooks(spec, path):
    sid = spec["id"]
    if sid not in TANAKA_RJ:
        reason = {21: "Unit 4 shows overlapping pieces; single full-span shanks would misrepresent them",
                  107: "NIST IR 5984 p.38 shows double layers of hoops and ties",
                  108: "NIST IR 5984 p.38 shows double layers of hoops and ties"}.get(
                      sid, "No reviewed specimen detail establishes the paths, supported bars and anchorage")
        raise ValueError("Unsupported RJ cage: " + reason)
    digest, n, side, pitch, detail = TANAKA_RJ[sid]
    if (hashlib.sha256(path.read_bytes()).hexdigest() != digest or
            (spec["n2"], spec["n3"], spec["tie_legs"]) != (n, n, n) or
            any(not math.isclose(a*1000, b) for a, b in (
                (spec["b"], side), (spec["h"], side), (spec["tie_spacing"], pitch),
                (spec["tie_d"], 12), (spec["long_d"], 20), (spec["cover"], 40), (spec["cover_local3"], 40)))):
        raise ValueError(f"RJ source does not match reviewed specimen {sid}")
    return {"source": "NIST IR 5984, printed pp.10–11 (PDF 18–19), doi:10.6028/NIST.IR.5984",
            "drawing": "validation/peerV3/evidence/tanaka_detail.pdf", "description": detail,
            "tie_supported_x": list(range(n)), "tie_supported_y": list(range(n)),
            "model": "One perimeter hoop + documented open shanks to opposite face stations; "
                     "bar stations equally spaced. No return lengths, hook efficiency or weld strength assigned."}


def _reported_transverse(spec: dict) -> dict:
    text = spec["metadata_sections"].get("Transverse Reinforcement", "")
    ratio = re.search(r"^Reinforcement Ratio:[ \t]*([0-9.eE+-]+)", text, re.MULTILINE)
    nv = re.search(r"^Number of Shear Legs:[ \t]*([^\r\n]*)", text, re.MULTILINE)
    hoops = re.search(r"Hoop Sets:[ \t]*([0-9]+)", text)
    arrangement = re.search(r"^Type:[ \t]*([^\r\n]*)", text, re.MULTILINE)
    return {
        "type": arrangement.group(1).strip() if arrangement else "",
        "Nv_raw": nv.group(1).strip() if nv else None,
        "modeled_directional_count": spec["tie_legs"],
        "rho_s_raw": ratio.group(1) if ratio else None,
        "rho_s": float(ratio.group(1)) if ratio else None,
        "ratio_normalization_performed": False,
        "ratio_convention": ("Gill rectangular reported value treated as a fraction for comparison only"
                             if spec["id"] in REVIEWED_RI_METADATA else
                             "Source numeric notation retained; fraction/percent convention not normalized or inferred"),
        "hoop_sets": int(hoops.group(1)) if hoops else None,
        "source_text": text,
    }


def apply_geometry(model: dict, spec: dict, sid: int, source_hashes: dict,
                   evidence: dict) -> tuple[dict, list[str]]:
    """Populate only reviewed section topology; preserve all reported inputs."""
    section = next(item for item in model["sections"]
                   if item["name"] == model["elements"][0]["sec_name"])
    reinforcement = section["reinforcement"]
    layout = reinforcement["tie_layout"]
    report = {
        "policy_version": POLICY_VERSION,
        "source_hashes": copy.deepcopy(source_hashes),
        "source_reported_transverse": _reported_transverse(spec),
        "tie_layout": layout,
        "rho_s_scale": reinforcement["rho_s_scale"],
        "response_fitting_performed": False,
        "reported_ratio_used_to_scale_geometry": False,
    }
    assumptions = []
    if layout == "rect_j_hooks":
        report.update(status="specimen_drawing", **spec["rj_detail"])
        return report, [report["description"], report["model"]]
    if spec["shape"] == "rectangular":
        assumptions.append(NV_ASSUMPTION)
        report["Nv_directional_interpretation"] = NV_ASSUMPTION
    if layout == "rect_volumetric_open":
        treatment = ("Reported Nv sets directional steel volume for Modified Kent-Park. No hoop paths, "
                     "supported-bar stations, or hook anchorage effectiveness are inferred.")
        report.update(status="reported_effective_volume", open_tie_volumetric=True, treatment=treatment)
        return report, [*assumptions, treatment]
    if layout != "rect_interlocking":
        report["status"] = "existing_layout_mapping"
        return report, assumptions

    assumptions.append(MANDER_RI_ASSUMPTION)
    report["Mander_treatment"] = MANDER_RI_ASSUMPTION
    reviewed = REVIEWED_RI_METADATA.get(sid)
    if reviewed is None:
        report.update(
            status="no_reviewed_closed_paths",
            candidate_geometry_limitations={name: "No reviewed RI hoop centerline paths or supported-bar lists"
                                           for name in ("ModifiedKentPark", "SaatciogluRazvi")},
        )
        return report, assumptions
    if source_hashes["metadata.txt"] != reviewed:
        raise ValueError(f"Gill RI metadata differs from the reviewed geometry snapshot: ID {sid}")
    if (spec["shape"] != "rectangular" or spec["num_bars"] != 12
            or spec["n2"] != 4 or spec["n3"] != 4 or spec["tie_legs"] != 4
            or not math.isclose(spec["b"], spec["h"], rel_tol=1e-12)):
        raise ValueError("Reviewed Gill RI construction requires square geometry, twelve bars, four per face and Nv=4")

    bc = spec["b"] - 2 * spec["cover"] - spec["tie_d"]
    hc = spec["h"] - 2 * spec["cover_local3"] - spec["tie_d"]
    if min(bc, hc) <= 0:
        raise ValueError("Reviewed RI cover and tie diameter leave no core")
    # The RI drawing visibly has an outer hoop and two orthogonal inner
    # rectangles. Third-point stations are an explicit equal-spacing
    # idealization on the hoop centreline core, not pixel-derived dimensions.
    paths = [_rectangle(0.0, 0.0, bc, hc),
             _rectangle(bc / 3, 0.0, 2 * bc / 3, hc),
             _rectangle(0.0, hc / 3, bc, 2 * hc / 3)]
    reinforcement["tie_paths"] = paths
    reinforcement["tie_supported_x"] = [0, 1, 2, 3]
    reinforcement["tie_supported_y"] = [0, 1, 2, 3]
    length = sum(sum(math.dist(a, b) for a, b in zip(path, path[1:] + path[:1]))
                 for path in paths)
    rho_s = math.pi * spec["tie_d"] ** 2 / 4 * length / (bc * hc * spec["tie_spacing"])
    reported = report["source_reported_transverse"]["rho_s"]
    construction = (
        "Gill RI is a schematic-based idealization of manual Figure 2.1 "
        "(printed p.7 / PDF p.12): one perimeter hoop plus a full-height "
        "central rectangular hoop and a full-width central rectangular hoop. "
        "The two inner hoops overlap orthogonally. Inner edges use one-third "
        "and two-thirds of the tie-centreline core dimensions; all four evenly "
        "spaced bars per face are assumed laterally supported. Cover is measured "
        "to the outside of ties. These are declared coordinates/supports, not "
        "specimen measurements. Hooks, bends and vertical hoop offsets are "
        "idealized away; reported rho_s and hoop-set counts are retained as "
        "annotations, without scaling or response fitting. Scope is Gill IDs 3/4."
    )
    assumptions.append(construction)
    report.update(
        status="reviewed_schematic_idealization",
        evidence=copy.deepcopy(evidence),
        reviewed_metadata_sha256=reviewed,
        construction_assumption=construction,
        coordinate_units="m from tie-centreline core lower-left",
        core_dimensions_m=[bc, hc],
        tie_paths=copy.deepcopy(paths),
        tie_supported_x=[0, 1, 2, 3], tie_supported_y=[0, 1, 2, 3],
        hoop_centerline_length_per_pitch_m=length,
        geometric_rho_s=rho_s,
        reported_rho_s=reported,
        rho_s_difference=rho_s - reported if reported is not None else None,
        rho_s_relative_difference=(rho_s / reported - 1) if reported else None,
    )
    return report, assumptions
