"""Prospective source rules for validation. No experimental force enters these decisions."""
import hashlib
import re
import numpy as np
from core.opensees_port.os_equilibrium import POLICY
from core.opensees_port.os_nonlinear import hinge_length, NonlinearSectionBuilder
from core.opensees_port.os_integration import quadrature

VERSION="positive-static-blind-calib-20261129"

def require_positive_integration(receipts):
    """Validation requires verified positive weights even if a desktop model permits signed Radau."""
    if not receipts:
        raise ValueError("Missing emitted integration receipts")
    for r in receipts:
        weights = r.get("weights_m") or []
        if (r.get("verified") is not True or r.get("signed_interior_weights")
                or not weights or not all(np.isfinite(w) and w > 0 for w in weights)):
            raise ValueError(f"Member {r.get('member')}, element {r.get('element')}: validation requires verified positive integration weights")

def decisions(measured,text):
    rig=measured["loading"]["configuration"]
    cant=rig in ("Cantilever", "Double Ended")
    splice=re.search(r"(?:Length of (?:Lap )?Splice|Splice Length):\s*([0-9.,]+)",text,re.I)
    special=bool((splice and float(splice[1].replace(",",""))>0) or
        re.search(r"splice|pull.?out|splitting|anchorage failure",measured["comments"] or "",re.I))
    source=dict(configuration=rig,citation=measured["citation"],comment=measured["comments"],
                evidence="Specimen metadata: Geometry/Test Configuration, Loading, Longitudinal Reinforcement, Comments; same-ID original XML.")
    fd=measured["reinforcement"]; longitudinal=measured["longitudinal_steel"]
    def convert(v,factor):return None if v is None else v*factor
    return dict(source=source,
        bond=dict(applicability="no" if special else "unknown",requested="off",applied="not emitted",
                  anchorage="unverified",end=None,adjoining_fc_Pa=None,adjoining_fc_source="missing",
                  measured_sy_m=None,reason="Required splice/pullout mechanics are outside fully anchored Bond_SP01." if special else
                  "No verified adjoining concrete / measured slip and fully anchored interface; optional mechanism omitted. No column fc proxy."),
        hinge=dict(applicability="yes" if cant else "no" if rig in ("Double Ended","Double Cantilever","Cantilever with Flexible Base") else "unknown",
                   requested="CantileverRadau" if cant else "Lobatto",applied="not emitted",end="I" if cant else None,
                   measured_Lp_m=None,shear_span_m=measured["loading"]["L_inflection_m"],
                   bar_inputs={"db_m":convert(fd["bar_diameter_mm"],.001),"fy_Pa":convert(longitudinal["fy_MPa"],1e6),
                               "fu_Pa":convert(longitudinal["fu_MPa"],1e6)},
                   input_source="PEER geometry and longitudinal steel fields; null means missing",reason=("Symmetric Double Ended span: loading block at I, zero moment at the pin; recorded H, delta and full axial load." if rig=="Double Ended" else "Physical cantilever in original record; consider empirical Lp.") if cant else
                   f"Original configuration: {rig}. Equivalent scaffold does not establish a single rigid-base cantilever."),
        integration=dict(applicability="yes",requested="source rule",applied="not emitted",receipts=[]),
        equilibrium=dict(applicability="yes",requested="mandatory",applied="not run",scope="nonlinear static preload and cyclic increments",policy=POLICY),
        shear=dict(applicability="unknown",requested="off",applied="not emitted",reason="Source flexural cohort; no separately established series shear law."),
        material_strains=dict(steel_coupon_hardening_strain=None,steel_coupon_ultimate_strain=None,source="not reported; fixed constitutive defaults are assumptions, no measured fracture claimed"),
        close_ties=dict(source=measured["reinforcement"]["transverse_source"],applied="not emitted",
                       limitation="Reported close-set count / pitch do not define the remote detailing or a hinge length."))
def recipe(spec,params,decision):
    h=decision["hinge"]; L=spec["L_inflection"]
    steel=dict(db_m=spec["long_d"],fy_Pa=spec["long_fy"],fu_Pa=spec["long_fu"])
    h.update(shear_span_m=L,bar_inputs=steel,input_source="PEER L-Inflection and longitudinal steel measurements")
    use=h["applicability"]=="yes" and steel["fu_Pa"] is not None
    if use:
        lp=hinge_length(L,steel["fy_Pa"],steel["fu_Pa"])+.022*steel["fy_Pa"]*1e-6*steel["db_m"]
        h.update(estimated_Lp_m=lp,length_source="empirical, including penetration; no separate spring")
        try: quadrature("CantileverRadau",L,5,lp,0.,2)
        except ValueError as exc: use=False; h["reason"]=str(exc)+"; prospective distributed fallback"
        else:
            h["reason"]=("Symmetric Double Ended specimen: one span, block end I, recorded H and delta, full axial load."
                         if decision["source"]["configuration"]=="Double Ended" else "Cantilever: single hinge at the physical support.")
            h["reason"] += " Source strengths and bar diameter give 0 < 4 Lp < L."
    elif h["applicability"]=="yes":
        h["reason"]="Longitudinal fu unavailable; empirical hinge cannot be specified. Distributed fallback."
    params.update(integration="CantileverRadau" if use else "Lobatto",bar_slip=False,shear_spring=False,
                  test_type="NormDispIncr",tolerance=1e-8,algorithm="Newton",relax_on_fail=False,safety_check=True)
    decision["integration"]["requested"]=params["integration"]
    return params

def native_mesh(builder, engine, receipt):
    """Read all stations in this uniform PEER section, including the steel layout."""
    tag = receipt["element"]
    info = builder.built_for_element(tag)
    mesh, plan = info["mesh"], info["plan"]
    section_tags = list(engine.eleResponse(tag, "sectionTags"))
    count = len(receipt["stations_m"])
    if section_tags != [info["section_tag"]] * count:
        raise RuntimeError(f"Member {receipt['member']} element {tag}: unexpected section tags {section_tags}")
    expected_bars = np.array([(*builder._to_os(y,z),a) for y,z,a in plan.bars])
    bar_tags = {info["steel_tag"], info.get("intermediate_steel_tag", info["steel_tag"])}
    expected_tags = [info.get("intermediate_steel_tag", info["steel_tag"]) if i in plan.intermediate_bars
                     else info["steel_tag"] for i in range(len(plan.bars))]
    first = None
    for station in range(1, count+1):
        raw = np.asarray(engine.eleResponse(tag, "section", station, "fiberData2"), dtype=float)
        if raw.size != 6 * mesh["fiber_count"] or not np.isfinite(raw).all():
            raise RuntimeError(f"Member {receipt['member']} element {tag}, station {station}: missing or invalid fiber rows")
        geometry = raw.reshape((-1,6))[:, :4]  # OS y, z, area, native material tag
        if first is not None:
            if not np.array_equal(first, geometry):
                raise RuntimeError(f"Member {receipt['member']} element {tag}: fiber geometry differs at station {station}")
            continue
        first = geometry.copy()
        native_bars = geometry[np.isin(geometry[:,3], list(bar_tags))]
        steel = native_bars[:, :3]
        materials = set(geometry[:,3])
        if (np.any(geometry[:,2] <= 0.) or materials != bar_tags | set(info["concrete_tags"].values())
                or not np.array_equal(native_bars[:, 3], expected_tags)
                or steel.shape != expected_bars.shape or not np.allclose(steel, expected_bars, rtol=1e-12, atol=1e-14)):
            raise RuntimeError(f"Member {receipt['member']} element {tag}: emitted areas, tags or bar coordinates differ from section")
    return dict(element_type=engine.eleType(tag), section_tags=section_tags, mesh=mesh["policy"]["mode"],
                fiber_count=len(first), concrete_count=len(first)-len(steel), steel_tag=info["steel_tag"],
                concrete_tags=info["concrete_tags"], bars_y_z_area_m_m_m2=steel.tolist(),
                stations_checked=count, geometry_sha256=hashlib.sha256(first.astype("<f8").tobytes()).hexdigest(),
                **({"intermediate_steel_tag": info["intermediate_steel_tag"], "steel_tags_by_bar": expected_tags}
                   if plan.intermediate_bars else {}))

def construct(model,decision):
    """Real ordinary domain, including the shared validator. Never call analyze."""
    from core.opensees_port.OS_OP import OpenCivilToOpenSees, ops
    c=OpenCivilToOpenSees(model)
    block=next(x["opensees"] for x in model["load_cases"] if x["name"]=="Cyclic")
    try:
        c.configure_nonlinear("Corotational",block)
        c.build_model("Cyclic")
        receipts=list(c._nl_builder.integration_receipts.values())
        require_positive_integration(receipts)
        if c.unsupported or len(receipts)!=len(model["elements"]) or not all(v["verified"] for v in receipts):
            raise ValueError(f"Construction did not verify every requested fiber member: {c.unsupported}")
        for receipt in receipts:
            receipt["native_section"] = native_mesh(c._nl_builder, ops, receipt)
        decision["integration"].update(applied=block["integration"],receipts=receipts)
        decision["hinge"]["applied"]=block["integration"] if block["integration"]=="CantileverRadau" else "off"
        decision["bond"]["emitted_interfaces"]=c.bond_receipts
        decision["equilibrium"]["applied"]="enforced at launch; no increments during preparation"
        decision["close_ties"]["applied"]="single source section at every station; reported pitch retained"
        return list(c._nl_builder.material_commands)
    finally:
        ops.wipe()
