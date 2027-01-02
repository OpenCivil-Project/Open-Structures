"""Compare the prepared source inventory to independent PEER XML and original histories.

This is read-only with respect to specimen inputs and campaign state.
"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from validation.peerV3.artifacts import _sha
from validation.peerV3.runtime import HERE, ROOT
from validation.peerV3.source_model import parse_force_displacement


def _number(text):
    return float(text.strip().replace(",", "")) if text and text.strip() else None


def verify(generation=HERE, *, source_inventory=None):
    catalog = json.loads((generation / "inventory.json").read_text(encoding="utf8"))
    if source_inventory is None:
        source_inventory = json.loads((generation / "campaign_state.json").read_text(encoding="utf8"))["inventory"]
    counts, checks, missing, withheld, differences = Counter(), Counter(), {}, {}, []
    xml_path = HERE / "evidence" / "peer_original_xml.zip"
    with ZipFile(xml_path) as originals:
        for rec in catalog:
            sid, source = rec["id"], rec["source"]
            m = source["measured"]
            folder = (generation / rec["audit"]).parent
            meta, history = [ROOT / p for p in source["paths"]]
            for path in (meta, history):
                assert _sha(path) == source["sha256"][path.name] == _sha(folder / "source" / path.name)
            x = ET.fromstring(originals.read(f"{sid}.xml")).find("columnTest")
            assert x.get("id") == f"PEER-SPD-{sid}" and x.findtext("failureType") == "Flexure"
            rect = m["classification"] == "Rectangular"
            def check(label, actual, xml, factor=1, strength=False, numeric=True):
                value = x.findtext(xml)
                if numeric:
                    value = _number(value)
                    value = None if value is None or (strength and not value) else value * factor
                    same = (value is actual if None in (value, actual) else
                            math.isclose(value, actual, rel_tol=1e-12, abs_tol=1e-15))
                else:
                    value = (value or "").strip() or None
                    same = value == (actual or None)
                if not same:
                    differences.append(dict(id=sid, field=label, local=actual, original=value))
                if value is None:
                    missing.setdefault(label, []).append(sid)
                checks[label] += 1
            for label, prop in (("name","source_name"), ("type","classification"), ("comments","comments")):
                check(label, m[prop], "specimen/"+label, numeric=False)
            check("concrete_fc", m.get("concrete_reported_other_age_MPa") or m["concrete_fc_MPa"], "materialProperties/concreteStrength")
            if m.get("concrete_strength_qualification"):
                withheld.setdefault("concrete_test_day_strength_MPa", []).append(sid)
            steel = [("transverse", m["transverse_steel"], "transverseSteel/"),
                     ("longitudinal", m["longitudinal_steel"], "longitudinalSteel/" + ("corner/" if rect else ""))]
            if rect:
                steel.append(("intermediate", m["intermediate_steel"], "longitudinalSteel/intermediate/"))
            for label, s, branch in steel:
                for key, prop in (("fy_MPa","yieldStress"), ("fu_MPa","strength")):
                    # A nominal (unmeasured) fy can be printed as a number in both sources.
                    val = s.get("source_nominal_fy_MPa", s[key]) if key == "fy_MPa" else s[key]
                    check(label+"_"+key, val, "materialProperties/"+branch+prop, strength=True)
                    if val is not None and s[key] is None:
                        withheld.setdefault(label+"_"+key, []).append(sid)
            if rect:
                for key in ("Width", "Depth"):
                    check(key, m["geometry_mm"][key], "geometry/"+key.lower())
            else:
                check("shape", m["shape"], "geometry/crossSection", numeric=False)
                # PEER HTML sometimes labels the octagonal extent Depth; the XML calls it diameter.
                dims = m["geometry_mm"]
                check("diameter_or_octagon_depth", dims["Diameter"] or dims["Depth"], "geometry/diameter")
            ld = m["loading"]
            for key, xml, factor in (("axial_load_N","loading/axialLoad",1000), ("Lmeas_m","geometry/lMeasured",.001),
                                     ("L_inflection_m","geometry/lInflection",.001), ("L_top","loading/lTop",1),
                                     ("L_bottom","loading/lBottom",1)):
                check(key, ld.get(key), xml, factor)
            check("configuration", ld.get("configuration"), "geometry/configuration", numeric=False)
            check("force_convention", ld.get("p_delta_label"), "loading/PDCode", numeric=False)
            b, cover = m["reinforcement"], m["cover_mm"]
            for key, xml in (("total_bars","numberOfBars"), ("bar_diameter_mm","diameter")):
                check(key, b[key], "longitudinalReinforcement/"+xml)
            if rect:
                check("intermediate_diameter_mm", b["intermediate_diameter_mm"], "longitudinalReinforcement/diameterIntermediate")
                check("tie_layout", b["layout"], "transverseReinforcement/type", numeric=False)
                check("Nv", b["shear_legs"], "transverseReinforcement/numberShearLegs")
                for axis, tag, local in (("perpendicular","perpendicularToLoad","local2"), ("parallel","parallelToLoad","local3")):
                    prefix = "longitudinalReinforcement/"+tag+"/"
                    check(axis+"_cover", cover[axis+"_to_load_"+local], prefix+"clearCover")
                    check(axis+"_intermediate_bars", b["intermediate_on_"+axis+"_face"], prefix+"numberIntermediateBars")
            else:
                check("cover_to_spiral_centre", cover.get("source_placeholder_to_hoop_centre", cover["to_hoop_centre"]),
                      "transverseReinforcement/coverToCenter")
                if "source_placeholder_to_hoop_centre" in cover:
                    withheld.setdefault("cover_to_spiral_centre", []).append(sid)
            for name, node in (("tie_diameter_mm","closeSpacing/barDiameter" if rect else "diameterSpiral"),
                               ("tie_spacing_mm","closeSpacing/hoopSpacing" if rect else "hoopSpacing")):
                check(name, b[name], "transverseReinforcement/"+node)

            if rec["status"]=="unsupported":
                from validation.peerV3.source_model import SourceDataError
                try: source_table=parse_force_displacement(history)
                except SourceDataError as exc:
                    if not m["history"].get("error"):raise ValueError(f"Undocumented history error: {sid}") from exc
                    counts["unsupported_unreadable_histories"]+=1
                else:
                    assert len(source_table["data"])==m["history"]["numeric_pairs"]
                    counts["unsupported_original_numeric_pairs_audited"]+=len(source_table["data"])
            counts[rec["status"]] += 1
            if rec["status"] == "unsupported":
                assert not (folder / "baseline.mf").exists()
                continue
            baseline = folder / "baseline.mf"
            audit = json.loads((folder / "preparation_audit.json").read_text(encoding="utf8"))
            assert audit["baseline_sha256"] == _sha(baseline)
            model = json.loads(baseline.read_text(encoding="utf8"))
            assert model["peer_v3"]["specimen_id"] == sid
            sec = model["sections"][0]
            bars = sec["reinforcement"]
            mats = {s["name"]:s for s in model["materials"]}
            same = lambda a,b: math.isclose(a,b,rel_tol=1e-12,abs_tol=1e-15)
            assert same(mats[sec["mat_name"]]["fy"], m["concrete_fc_MPa"]*1e6)
            for field, role in (("long_bar_material","longitudinal_steel"), ("tie_bar_material","transverse_steel")):
                for strength in ("fy","fu"):
                    assert same(mats[bars[field]][strength], (m[role][strength+"_MPa"] or 0)*1e6)
            assert same(model["loads"][0]["fz"], -ld["axial_load_N"]) and same(model["nodes"][-1]["z"], ld["Lmeas_m"])
            assert same(bars["tie_spacing"], b["tie_spacing_mm"]*.001)
            if rect:
                assert same(sec["b"],m["geometry_mm"]["Width"]*.001) and same(sec["h"],m["geometry_mm"]["Depth"]*.001)
                assert same(bars["clear_cover"],cover["perpendicular_to_load_local2"]*.001)
                assert same(bars["clear_cover_local3"],cover["parallel_to_load_local3"]*.001)
            else:
                assert same(bars["clear_cover"]+b["tie_diameter_mm"]*.0005,cover["to_hoop_centre"]*.001)
            curve = model["peer_v3"]["reference"]
            disp = next(c for c in model["load_cases"] if c["name"]=="Cyclic")["opensees"]["disp_history"]
            pairs = parse_force_displacement(history)["data"]
            assert len(disp)==len(curve["force_N"])==len(pairs)==m["history"]["numeric_pairs"], sid
            assert m["history"]["declared_pairs"] in (None, len(pairs)), sid
            for (mm, kn), target, force in zip(pairs, disp, curve["force_N"]):
                assert same(target, mm*.001)
                correction = ld["axial_load_N"]*target/ld["Lmeas_m"] if ld["p_delta_label"]=="Feff provided" else 0
                assert math.isclose(force, kn*1000-correction, rel_tol=1e-12, abs_tol=1e-8)
            counts["chronological_pairs_checked"] += len(disp)
    assert {r["id"] for r in catalog}=={r["specimen_id"] for r in source_inventory}
    assert len(catalog)==len(source_inventory)==298
    if differences:
        raise ValueError("PEER XML and local records differ: "+json.dumps(differences[:18],ensure_ascii=True))
    return {"records":len(catalog), "checked":dict(counts), "xml_archive_sha256":_sha(xml_path),
            "original_fields_checked":dict(checks), "missing_or_zero_strength_sentinel":missing,
            "nominal_values_withheld":withheld, "unexplained_differences":differences}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = verify()
    if args.report:
        args.report.write_text(json.dumps(report,indent=2)+"\n",encoding="utf8")
    print(json.dumps({"records":report["records"], **report["checked"],
                      "unexplained_differences":report["unexplained_differences"]},indent=2))
