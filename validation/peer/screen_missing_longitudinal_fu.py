"""Read-only, bounded missing-fu screen; never constructs a specimen model.

Historical CSVs supply population/path and reporting classifications only.
Engineering values and original FD counts are reread from current source files.
The ordinary loader is checked only for the twelve complete sole-I01 records.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import re

from validation.peer import build_peer_models_v2 as builder

ROOT = Path(__file__).resolve().parents[2]
REFERENCE_IDS = frozenset([30, 31, 32, 98, 99, 100, 101,
                          *range(165, 175), *range(187, 196), *range(215, 221)])
SOLE_I01_IDS = frozenset([104, 105, 106, 303, 304, 305, 308,
                         360, 362, 365, 366, 368])
NUMBER = builder.NUMBER


def read_metadata(path):
    """Keep zeros and undeclared arm units; return values plus source line map."""
    raw = Path(path).read_bytes()
    text = raw.decode("utf-8-sig")
    groups, current = {}, None
    for index, line in enumerate(text.splitlines(), 1):
        if line.strip() in builder.HEADINGS:
            current = line.strip()
            groups[current] = []
        elif current is not None:
            groups[current].append((index, line))
    values, source_lines = {}, {}

    def read(field, section, pattern, numeric=True, optional=False):
        for index, line in groups.get(section, []):
            match = re.search(pattern, line, re.I)
            if match:
                result = match.group(1).strip()
                if numeric:
                    result = float(result.replace(",", "").replace("D", "E").replace("d", "e"))
                    if not math.isfinite(result):
                        raise ValueError(f"nonfinite {field}: {path}:{index}")
                values[field] = result
                source_lines[field] = index
                return result
        values[field] = None
        if not optional:
            raise ValueError(f"missing {field}: {path}")
        return None

    read("name", "Specimen Information", r"Name:[ \t]*(.*)", False)
    read("dataset_type", "Specimen Information", r"Type:[ \t]*(.*)", False)
    read("comment", "Specimen Information", r"Comments:[ \t]*(.*)", False)
    rectangular = values["dataset_type"].lower() == "rectangular"
    read("fc_MPa", "Material Properties", r"Concrete Strength:\s*" + NUMBER + r"\s*\(MPa\)")
    # Rectangle steel values occupy their own lines. Ring steel is on the
    # Longitudinal Steel line; neither can match the transverse yield value.
    read("long_fy_MPa", "Material Properties",
         (r"Corner Yield Stress:\s*" if rectangular else r"Longitudinal Steel:.*?Yield Stress:\s*") + NUMBER + r"\s*\(MPa\)")
    read("long_fu_MPa", "Material Properties",
         (r"Corner Yield Stress:.*?Strength:\s*" if rectangular else r"Longitudinal Steel:.*?Strength:\s*") + NUMBER + r"\s*\(MPa\)", optional=True)
    # Transverse steel may use the following line (rectangle) or the heading
    # line (ring). Restrict the following-line case to the transverse block.
    material_lines = groups["Material Properties"]
    transverse_start = next(i for i, (_, line) in enumerate(material_lines) if "Transverse Steel:" in line)
    longitudinal_start = next(i for i, (_, line) in enumerate(material_lines) if "Longitudinal Steel:" in line)
    groups["Transverse Steel Properties"] = material_lines[transverse_start:longitudinal_start]
    read("tie_fy_MPa", "Transverse Steel Properties", r"Yield Stress:\s*" + NUMBER + r"\s*\(MPa\)")
    read("tie_fu_MPa", "Transverse Steel Properties", r"Strength:\s*" + NUMBER + r"\s*\(MPa\)", optional=True)
    if rectangular:
        read("intermediate_fy_MPa", "Material Properties", r"Intermediate Yield Stress:\s*" + NUMBER + r"\s*\(MPa\)", optional=True)
        read("intermediate_fu_MPa", "Material Properties", r"Intermediate Yield Stress:.*?Strength:\s*" + NUMBER + r"\s*\(MPa\)", optional=True)
    read("L_mm", "Geometry", r"L-Inflection:\s*" + NUMBER + r"\s*\(mm\)")
    read("L_measured_mm", "Geometry", r"L-Measured:\s*" + NUMBER + r"\s*\(mm\)")
    read("test_configuration", "Geometry", r"Test Configuration:[ \t]*(.*)", False)
    read("P_kN", "Loading", r"Axial Load:\s*" + NUMBER + r"\s*\(kN\)")
    read("p_d_label", "Loading", r"P-D:[ \t]*(.*)", False)
    for arm in ("top", "bottom"):
        value = read(f"L_{arm}_raw", "Loading", rf"L-{arm}:[ \t]*(.*)", False, optional=True)
        values[f"L_{arm}_numeric"] = (float(value.replace(",", "")) if value is not None else None)
        values[f"L_{arm}_unit_declared"] = None
    read("num_bars", "Longitudinal Reinforcement", r"Number of Bars:\s*" + NUMBER)
    if rectangular:
        for key, label in (("width_mm", "Width"), ("depth_mm", "Depth")):
            read(key, "Geometry", label + r":\s*" + NUMBER + r"\s*\(mm\)")
        read("long_diameter_mm", "Longitudinal Reinforcement", r"Diameter:\s*" + NUMBER + r"\s*\(mm\)\s*corner")
        read("intermediate_diameter_mm", "Longitudinal Reinforcement", r"\|\s*" + NUMBER + r"\s*\(mm\)\s*intermediate")
        for direction, label in (("perp", "Perpendicular"), ("parallel", "Parallel")):
            read(f"cover_{direction}_mm", "Longitudinal Reinforcement", label + r" to Load:.*?Clear cover:\s*" + NUMBER + r"\s*\(mm\)")
            read(f"intermediate_{direction}", "Longitudinal Reinforcement", label + r" to Load:.*?Number of intermediate bars:\s*" + NUMBER)
        read("tie_description", "Transverse Reinforcement", r"Type:[ \t]*(.*)", False)
        values["tie_code"] = values["tie_description"].split(":", 1)[0].strip()
        read("shear_legs", "Transverse Reinforcement", r"Number of Shear Legs:\s*" + NUMBER)
        for region in ("Close", "Wide"):
            for key, label, unit in (("hoop_sets", "Hoop Sets", ""), ("spacing_mm", "Hoop Spacing", r"\s*\(mm\)"),
                                     ("diameter_mm", "Bar Diameter", r"\s*\(mm\)")):
                read(f"{region.lower()}_{key}", "Transverse Reinforcement",
                     rf"Region of {region} Spacing:.*?{label}:\s*" + NUMBER + unit,
                     optional=region == "Wide")
    else:
        read("cross_section", "Geometry", r"Cross-Section:[ \t]*(.*)", False)
        read("diameter_mm", "Geometry", r"Diameter:\s*" + NUMBER + r"\s*\(mm\)")
        read("long_diameter_mm", "Longitudinal Reinforcement", r"Diameter:\s*" + NUMBER + r"\s*\(mm\)")
        read("spiral_diameter_mm", "Transverse Reinforcement", r"Diameter Spiral:\s*" + NUMBER + r"\s*\(mm\)")
        read("spiral_spacing_mm", "Transverse Reinforcement", r"Hoop Spacing, Sv:\s*" + NUMBER + r"\s*\(mm\)")
        read("hoop_center_cover_mm", "Transverse Reinforcement", r"Cover to Center of Hoop Bar:\s*" + NUMBER + r"\s*\(mm\)")
    return values, source_lines, hashlib.sha256(raw).hexdigest()


def reference_blockers(values, table):
    """Same no-drop requirements, with only the missing-fu adapter gap removed."""
    blockers = []
    kind = {"P Ram rotation increases V": "III", "P Ram rotation decreases V": "IV"}.get(values["p_d_label"])
    if (values["L_mm"] != values["L_measured_mm"] or kind is None
            or (kind == "III" and not (values["L_top_numeric"] is not None and values["L_top_numeric"] > 0))
            or (kind == "IV" and values["L_top_numeric"] != 0)):
        blockers.append("Reference-only reduced vertical-P condition is not satisfied")
    tie = values["tie_code"]
    if tie in ("RJ", "RU"):
        blockers.append("Open U/J hook anchorage/confinement mechanics unavailable")
    elif tie == "RD":
        blockers.append("Diagonal tie topology is not imported")
    elif tie == "RI":
        blockers.append("Interlocking hoop paths/support topology is not imported; baseline Mander uses count math")
    elif tie not in ("R", "I", "RO"):
        blockers.append("Transverse arrangement is not mapped")
    active_middle = values["intermediate_perp"] + values["intermediate_parallel"] > 0
    if active_middle:
        if values["long_diameter_mm"] != values["intermediate_diameter_mm"]:
            blockers.append("Mixed longitudinal diameters require a separate fiber layout")
        if (values["long_fy_MPa"], values["long_fu_MPa"]) != (values["intermediate_fy_MPa"], values["intermediate_fu_MPa"]):
            blockers.append("Mixed longitudinal strengths require separate materials")
    mapped_count = 4 + 2 * (values["intermediate_perp"] + values["intermediate_parallel"])
    if mapped_count != values["num_bars"]:
        blockers.append("Standard perimeter bar count differs from source")
    if values["cover_perp_mm"] != values["cover_parallel_mm"]:
        blockers.append("Unequal directional covers require a separate fiber layout")
    fu = values["long_fu_MPa"]
    if values["long_fy_MPa"] <= 0 or (fu is not None and fu != 0 and fu <= values["long_fy_MPa"]):
        blockers.append("Longitudinal strength data are invalid; missing-fu convention does not apply")
    if values["close_hoop_sets"] > 0:
        blockers.append("Positive measured hoop-set count is not applied structurally")
    if (values.get("wide_hoop_sets") or 0) > 0 or (values.get("wide_spacing_mm") or 0) > 0:
        blockers.append("Active wide confinement region is not imported")
    comment = values["comment"].lower()
    if "welded grid" in comment:
        blockers.append("Welded-grid detail is not reconstructed")
    if "atypical transverse" in comment:
        blockers.append("Atypical transverse detail is not reconstructed")
    if table["source_short"]:
        blockers.append(f"Original FD source incomplete: {len(table['data'])}/{table['declared_count']} pairs")
    return blockers


def screen(root=ROOT, check_loader=True):
    """Return 44 report rows without build_model, source refetch or solver calls."""
    root = Path(root)
    with (root / "docs/PEER_REFERENCE_ONLY_CLEAN_SCREEN.csv").open(encoding="utf-8-sig", newline="") as handle:
        reference = {int(row["specimen_id"]): row for row in csv.DictReader(handle)}
    with (root / "docs/PEER_ELIGIBILITY_RECOUNT.csv").open(encoding="utf-8-sig", newline="") as handle:
        strict = {int(row["specimen_id"]): row for row in csv.DictReader(handle)
                  if row["strict_review_all_gaps"] == "I01"}
    if reference.keys() != REFERENCE_IDS or strict.keys() != SOLE_I01_IDS:
        raise ValueError("Screen populations differ from the requested historical populations")
    rows = []
    for sid, old in sorted({**reference, **strict}.items()):
        path = root / old["metadata_path"]
        values, lines, metadata_hash = read_metadata(path)
        if metadata_hash != old["metadata_sha256"]:
            raise ValueError(f"ID {sid}: source changed since historical screen; review before comparison")
        table = builder.parse_force_displacement(path.with_name("force_displacement.txt"))
        blockers = reference_blockers(values, table) if sid in reference else []
        loader_ready = None
        loader_reason = "Type III/IV P-D label gate remains; explicit reference conversion is separate from loader"
        if sid in strict:
            loader_reason = "Not checked" if not check_loader else ""
            if check_loader:
                spec = builder.load_specimen(path.parent)
                loader_ready = spec["long_fu"] in (None, 0) and spec["long_fy"] > 0
                if not loader_ready:
                    raise ValueError(f"ID {sid}: loader did not preserve absent fu and measured fy")
        missing_fu = values["long_fu_MPa"] in (None, 0)
        rows.append({
            "population": "reference_only_32" if sid in reference else "strict_sole_I01_12",
            "specimen_id": sid, "name": values["name"], "force_type": {"P Ram rotation increases V": "III", "P Ram rotation decreases V": "IV"}.get(values["p_d_label"], "I/II"),
            "tie_code": values.get("tie_code", "Spiral"), "long_fy_MPa": values["long_fy_MPa"], "long_fu_MPa": values["long_fu_MPa"],
            "missing_fu_convention_applies": missing_fu, "zero_drop_mapping_after": not blockers,
            "remaining_mapping_blockers": "; ".join(blockers),
            "ordinary_loader_ready": loader_ready if sid in strict else False, "ordinary_loader_reason": loader_reason,
            "strict_review_gaps_before": old.get("strict_review_all_gaps", ""), "strict_review_gaps_after": "" if sid in strict and missing_fu else old.get("strict_review_all_gaps", ""),
            "reporting_only_conventions": old.get("reporting_only_gaps", old.get("reporting_only_baseline_conventions", "")),
            "original_fd_numeric_pairs": len(table["data"]), "original_fd_declared_pairs": table["declared_count"],
            "metadata_path": old["metadata_path"], "metadata_sha256": metadata_hash, "original_fd_sha256": table["sha256"],
            "measured_fields_json": json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            "source_lines_json": json.dumps(lines, sort_keys=True, separators=(",", ":")),
        })
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write report CSV only; no specimen files are written")
    args = parser.parse_args()
    rows = screen()
    if args.output:
        target = args.output.resolve()
        if target.parent != (ROOT / "docs").resolve() or target.name != "PEER_MISSING_FU_RESCREEN.csv":
            parser.error("output must be docs/PEER_MISSING_FU_RESCREEN.csv")
        with target.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    print(json.dumps({"records_reread": len(rows),
                      "reference_zero_drop_mapping_ids": [row["specimen_id"] for row in rows if row["population"] == "reference_only_32" and row["zero_drop_mapping_after"]],
                      "strict_sole_I01_loader_ready_ids": [row["specimen_id"] for row in rows if row["population"] == "strict_sole_I01_12" and row["ordinary_loader_ready"]],
                      "models_built": 0, "structural_analyses_run": 0}))


if __name__ == "__main__":
    main()
