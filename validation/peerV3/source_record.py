"""Inventory physical fields before any route exclusion. Null means unreported."""
import re

from validation.peerV3.source_common import NUMBER, metadata_sections


def measured_record(text, reference, table, history_error):
    parts = metadata_sections(text)
    info, geom, long, tie, mat = (parts[k] for k in (
        "Specimen Information", "Geometry", "Longitudinal Reinforcement", "Transverse Reinforcement", "Material Properties"))

    def field(block, label):
        m = re.search(r"^" + re.escape(label) + r":[ \t]*([^\n]*)", block, re.M)
        return m[1].strip() if m and m[1].strip() else None

    def num(block, prefix):
        m = re.search(prefix + r"[ \t]*" + NUMBER, block or "", re.I)
        return float(m[1].replace(",", "")) if m else None

    def steel(block):
        # PEER uses 0 for unreported steel strengths. Preserve the literal
        # values separately; a missing coupon is not a measured zero MPa.
        fy, fu = num(block, "Yield Stress:"), num(block, "Strength:")
        return {"fy_MPa": fy or None, "fu_MPa": fu or None, "source_text": block.strip() or None}

    transverse, _, longitudinal = mat.partition("Longitudinal Steel:")
    transverse = transverse.partition("Transverse Steel:")[2]
    corner, _, mid = longitudinal.partition("Intermediate Yield Stress:")
    perp, parallel = field(long, "Perpendicular to Load"), field(long, "Parallel to Load")
    close = field(tie, "Region of Close Spacing")
    comment = field(info, "Comments") or ""
    tie_material = steel(transverse)
    if "fy not measured for spiral" in comment.lower():
        tie_material.update(source_nominal_fy_MPa=tie_material["fy_MPa"], fy_MPa=None,
                            qualification=comment)
    fc = num(mat, "Concrete Strength:")
    perpendicular = num(perp, "Clear cover:")
    parallel_cover = num(parallel, "Clear cover:")
    centre = num(tie, r"Cover to (?:Center|Ctr\.) of Hoop Bar:")
    covers = {"perpendicular_to_load_local2": perpendicular, "parallel_to_load_local3": parallel_cover,
              "to_hoop_centre": centre}
    if "unknown concrete cover" in comment.lower():
        covers.update(source_placeholder_to_hoop_centre=centre, to_hoop_centre=None, qualification=comment)
    elif "cover scaled" in comment.lower():
        covers["qualification"] = comment
    qualified_fc = "not reported for test day" in comment.lower()
    fd = {"declared_pairs": None, "numeric_pairs": None, "error": history_error}
    if table:
        fd.update(declared_pairs=table["declared_count"], numeric_pairs=len(table["data"]),
                  first_pair_mm_kN=table["data"][0], last_pair_mm_kN=table["data"][-1],
                  header=table["header"], count_mismatch=table["count_mismatch"])
    return {
        "source_name": field(info, "Name"), "classification": field(info, "Type"),
        "shape": field(geom, "X-Section") and "Rectangular" or
                 (re.search(r"Cross-Section:[ \t]*(.*)", geom)[1].strip() if "Cross-Section:" in geom else None),
        "geometry_mm": {k: num(geom, k + ":") for k in ("Width", "Depth", "Diameter")},
        "concrete_fc_MPa": None if qualified_fc else fc,
        "concrete_reported_other_age_MPa": fc if qualified_fc else None,
        "concrete_strength_qualification": comment if qualified_fc else None,
        "longitudinal_steel": steel(corner), "intermediate_steel": steel("Yield Stress:" + mid if mid else ""),
        "transverse_steel": tie_material,
        "reinforcement": {"total_bars": num(long, "Number of Bars:"), "bar_diameter_mm": num(long, "Diameter:"),
            "intermediate_diameter_mm": num(long, r"\|"), "layout": field(tie, "Type"),
            "intermediate_on_perpendicular_face": num(perp, "Number of intermediate bars:"),
            "intermediate_on_parallel_face": num(parallel, "Number of intermediate bars:"),
            "tie_diameter_mm": num(close, "Bar Diameter:") if close else num(tie, "Diameter Spiral:"),
            "tie_spacing_mm": num(close, "Hoop Spacing:") if close else num(tie, "Hoop Spacing, Sv:"),
            "shear_legs": num(tie, "Number of Shear Legs:"), "transverse_source": tie},
        "cover_mm": covers,
        "loading": reference, "history": fd,
        "comments": comment or None, "citation": field(info, "Reference"),
    }
