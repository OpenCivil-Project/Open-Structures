"""Build ordinary desktop models while pinning the measured specimen and load path."""

from copy import deepcopy
from math import dist

from core.reinforcement_geometry import OPEN_TIE_LAYOUT
from core.opensees_port.os_nonlinear import hinge_length
from validation.V13 import models as previous
from validation.V13.models import (CONCRETE, DIMENSIONS, ENDPOINT_LAWS, FATIGUE, INTEGRATION,
                                  RAD, RIGS, SAKAI_ES, Incompatible, assumed_bond, chain,
                                  cyclic, eligible, integration, materials, physical)
from validation.peerV3.metrics import reference_si
from validation.V14 import common as c

CONFINEMENT = (*previous.CONFINEMENT, "Unconfined")


def steel_groups(m):
    return [r for r in m["materials"] if r["name"] in ("PEER_longitudinal", "PEER_longitudinal_intermediate")]


def can_harden(m):
    return all(s["fu"] > s["fy"] > 0 for s in steel_groups(m))


def immutable_record(m):
    old = previous.immutable_record(m)
    old["strengths"] = [[x.get(k) for k in ("name", "type", "fy", "fu", "nu")]
                        for x in (materials(m)[0], *steel_groups(m))]
    old["source_options"] = m["peer_v3"].get("v14_source_options", {})
    if old["source_options"].get("open_tie_volumetric"):
        old["sections"] = deepcopy(old["sections"])
        for sec in old["sections"]:
            sec["reinforcement"].pop("rho_s_scale", None)
    return old


def guard_model(m, spec, *, watchdog=False):
    sid = spec["id"]
    label = m["peer_v3"].get("failure_type")
    c.need(m["peer_v3"]["specimen_id"] == sid and label == "Flexure",
           f"#{sid}: model does not represent the pinned Flexure specimen")
    c.need(c.signature(immutable_record(m)) == spec["immutable_sha256"],
           f"#{sid}: changed pinned geometry, measured strengths or path")
    shear = [r["opensees"].get("shear_spring") for r in m["load_cases"]]
    c.need(previous.c.native_policy(m) and (not any(shear) or (sid == 24 and shear == spec.get("pinned_replay_shear"))),
           f"#{sid}: model must use strict equilibrium recovery; only #24 can replay its pinned compliance spring")
    for case in m["load_cases"]:
        if watchdog:
            block = case["opensees"]
            c.need(block.get(c.MARCHING_SETTING) is True and block.get(c.STALL_SETTING) == c.DEFAULT_STALL_SECONDS
                   and block.get(c.WALL_SETTING, c.DEFAULT_WALL_SECONDS) == c.DEFAULT_WALL_SECONDS,
                   f"#{sid}: wrong marching watchdog settings")
    for mat in steel_groups(m):
        permitted = {spec["steel_E_Pa"][mat["name"]]}
        if sid == 70 and mat["name"] == "PEER_longitudinal":
            permitted.add(SAKAI_ES)
        c.need(mat["E"] in permitted, f"#{sid}: unverified modulus for {mat['name']}")
    if spec.get("open_tie_volumetric"):
        law = materials(m)[0]["nonlinear"]["os_confinement_model"]
        scale = 0. if law == "Unconfined" else 1.
        c.need(law in ("ModifiedKentPark", "Unconfined") and
               all(s["reinforcement"]["tie_layout"] == OPEN_TIE_LAYOUT and s["reinforcement"]["rho_s_scale"] == scale
                   for s in m["sections"]), f"#{sid}: unsupported open cage confinement or steel volume scale")
    targets, _ = reference_si(m)
    cy = cyclic(m)
    c.need(targets == cy["opensees"]["disp_history"] and len(targets) == spec["reference_samples"]
           and cy["nl_params"]["disp_control_dof"] == "U1", f"#{sid}: reference and displacement control disagree")


def confinement_choices(m, spec):
    geometry = m["peer_v3"]["confinement_preflight"]["candidates"]
    return [v for v in CONFINEMENT if geometry.get(v, {}).get("supported_geometry") is True
            and (v != "Unconfined" or spec.get("open_tie_volumetric"))]


def configure_integration(m, spec, choice, has_bond=False):
    if len(m["elements"]) == 1:
        return previous.configure_integration(m, spec, choice, has_bond)
    eligible(choice in INTEGRATION and spec["unlock_tier"] == "ram_lmeas_two_node", "Unrecognized member arrangement")
    elems = m["elements"]
    base, = (e for e in elems if e["n1_id"] == 1)
    nodes = {n["id"]: tuple(n[k] for k in ("x", "y", "z")) for n in m["nodes"]}
    if choice == RAD:
        _, steel = materials(m)
        eligible(can_harden(m), "A base hinge needs reported longitudinal fu > fy")
        span = m["peer_v3"]["mechanisms"]["hinge"]["shear_span_m"]
        lp = hinge_length(span, steel["fy"], steel["fu"])
        if not has_bond:
            lp += .022 * steel["fy"] / 1e6 * previous.db(m)
        eligible(0 < 4 * lp < dist(nodes[base["n1_id"]], nodes[base["n2_id"]]),
                 "CantileverRadau must have 0 < 4*Lp < length of the lower member")
    for case in m["load_cases"]:
        b = case["opensees"]
        b.update(integration="Lobatto", n_int_pts=5 if choice == RAD else int(choice.split()[1]), hinge_length=0.)
        for elem in elems:
            opt = b.setdefault("member_options", {}).setdefault(str(elem["id"]), {})
            for k in ("integration", "hinge_end", "hinge_length", "shear_span_m",
                      "hinge_interior_points", "length_source", "allow_signed_hinge_radau"):
                opt.pop(k, None)
            if choice == RAD and elem == base:
                opt.update(integration=RAD, hinge_end="I", shear_span_m=span, hinge_interior_points=1,
                           length_source="PEER loading height; empirical base Lp with" + ("out" if has_bond else "") + " penetration")


def apply_bond(m, spec):
    mech = m["peer_v3"]["mechanisms"]
    eligible(mech["bond"]["applicability"] != "no" and not spec.get("flag"), "Source does not allow assumed bond")
    eligible(can_harden(m), "Bond_SP01 requires reported fu > fy for all bar groups")
    base, = (e for e in m["elements"] if e["n1_id"] == 1)
    conc, _ = materials(m)
    msg = "V14 assumed full anchorage; adjoining concrete strength = assumed_monolithic_fc"
    for case in m["load_cases"]:
        b = case["opensees"]
        b.pop("bar_slip", None)
        b["slip_concrete"] = "stiff"
        opt = b.setdefault("member_options", {}).setdefault(str(base["id"]), {})
        opt["ends"] = {"I": dict(enabled=True, anchorage="assumed", fc_source="assumed",
                                 fc_adj_Pa=conc["fy"], source=msg)}
    if integration(m) == RAD:
        configure_integration(m, spec, RAD, has_bond=True)
    mech["bond"].update(requested="on", applied="emitted", anchorage="assumed", end="I",
                        adjoining_fc_Pa=conc["fy"], adjoining_fc_source="assumed_monolithic_fc", reason=msg)


def candidate(parent, spec, changes):
    eligible(set(changes) <= DIMENSIONS, "Unregistered calibration dimension")
    m = deepcopy(parent)
    if not changes:
        c.watchdog_model(m)
        guard_model(m, spec, watchdog=True)
        return m
    if spec.get("pinned_replay_shear"):
        for case in m["load_cases"]:
            case["opensees"].pop("shear_spring", None)
        m["peer_v3"]["mechanisms"]["shear"].update(requested="off", applied="not emitted",
                                                   reason="V14 parameter trials use the direct flexural member")
    conc, _ = materials(m)
    cn = conc["nonlinear"]
    p = spec["physical"]
    if "modulus_pkg" in changes:
        pkg = changes["modulus_pkg"]
        eligible(pkg in ("physical", "V4"), "Unknown modulus package")
        ec = p["Ec_Pa"] if pkg == "physical" else 1000 * conc["fy"]
        conc.update(E=ec, G=ec / (2 * (1 + conc["nu"])))
        cn["eps_c0"] = p["eps_c0_compat"] if pkg == "physical" else p["base_eps_c0"]
    law = changes.get("concrete", cn["os_concrete_model"])
    if law != cn["os_concrete_model"]:
        eligible(law in CONCRETE, "Unknown concrete law")
        keep_no_tension = cn.get("os_params", {}).get("ft") == 0 and law != "Concrete01"
        cn.update(os_concrete_model=law, os_params={"ft": 0.} if keep_no_tension else {})
    if "confinement" in changes:
        mode = changes["confinement"]
        eligible(mode in confinement_choices(m, spec), f"The pinned cage lacks geometry for {mode}")
        cn["os_confinement_model"] = mode
        if spec.get("open_tie_volumetric"):
            for sec in m["sections"]:
                sec["reinforcement"]["rho_s_scale"] = 0. if mode == "Unconfined" else 1.
    if "peak_strain" in changes:
        value = changes["peak_strain"]
        cn["eps_c0"] = (p["eps_c0_compat"] if value == "compatible" else
                        1.25 * p["eps_c0_compat"] if value == "1.25 compatible" else value)
    if "core_endpoint" in changes:
        eligible(law in ENDPOINT_LAWS and cn["os_confinement_model"] != "Unconfined", "No independent core endpoint for this law")
        value = changes["core_endpoint"]
        cn["core_eps_cu_mode"] = "Mander" if value == "inherited" else "User"
        if value != "inherited":
            cn["core_eps_cu_user"] = value
    if "cover_endpoint" in changes:
        eligible(law in ENDPOINT_LAWS, "Cover endpoint is inactive for this concrete law")
        cn["eps_cu"] = changes["cover_endpoint"]
    params = cn.setdefault("os_params", {})
    if "concrete07_xn" in changes:
        eligible(law == "Concrete07", "xn requires Concrete07")
        params["xn"] = changes["concrete07_xn"]
    if "concrete_tension" in changes:
        eligible(law != "Concrete01", "Concrete01 already has no tension branch")
        params.pop("ft", None)
        params.pop("et", None)
        if changes["concrete_tension"] == "no tension":
            params["ft"] = 0.
    eligible(law not in ENDPOINT_LAWS or cn["eps_c0"] < cn["eps_cu"], "Cover endpoint must follow peak compression")

    reinforcement = m["sections"][0]["reinforcement"]
    for steel in steel_groups(m):
        sn = steel["nonlinear"]
        hardens = steel["fu"] > steel["fy"] > 0
        if "steel" in changes:
            choice = dict(changes["steel"])
            sn.update(os_steel_model=choice.pop("law"), os_params=choice)
            if choice.get("buckle") == "DM":
                eligible(hardens, "DM buckling requires reported fu > fy")
                size = (reinforcement.get("intermediate_bar_size") if steel["name"].endswith("_intermediate") else None)
                d = next((b["diameter"] for b in m["rebar_sizes"] if b["id"] == size), None) if size else previous.db(m)
                choice["lsr"] = reinforcement["tie_spacing"] / d
            if choice.get("fatigue"):
                eligible(hardens, "Coffin-Manson fatigue requires reported fu > fy")
        for dimension, field in (("hardening_onset", "rebar_eps_sh"), ("ultimate_strain", "rebar_eps_su")):
            if dimension in changes:
                eligible(hardens, f"{dimension} requires reported fu > fy")
                sn[field] = changes[dimension]
        for dimension, field in (("steel_R0", "R0"), ("steel_cR1", "cR1")):
            if dimension in changes:
                eligible(sn["os_steel_model"] == "Steel02", f"{field} requires Steel02")
                sn.setdefault("os_params", {})[field] = changes[dimension]
        if sn["os_steel_model"] == "Hysteretic":
            eligible(hardens, "Hysteretic requires reported fu > fy")
        if hardens and sn["os_steel_model"] == "ReinforcingSteel":
            eligible(steel["fy"] / steel["E"] < sn["rebar_eps_sh"] < sn["rebar_eps_su"],
                     "Steel strains must satisfy yield < hardening onset < ultimate")
    if "integration" in changes:
        configure_integration(m, spec, changes["integration"], assumed_bond(m) or bool(changes.get("bond")))
    if changes.get("bond"):
        apply_bond(m, spec)
    c.watchdog_model(m)
    guard_model(m, spec, watchdog=True)
    return m


def integration_label(receipts):
    from validation.peerV3.mechanism_policy import require_positive_integration

    require_positive_integration(receipts)
    labels = []
    for r in receipts:
        rule, n = r["emitted_rule"], len(r["weights_m"])
        if rule == "Lobatto" and n in (3, 5, 7):
            label = f"Lobatto {n}"
        elif (rule == RAD and 0 < 4 * sum(r["hinge_lengths_m"]) < r["segment_length_m"]
              and len([v for v in r["hinge_lengths_m"] if v > 0]) == 1):
            label = RAD
        else:
            raise Incompatible(f"{rule} with {n} weights is outside the positive V14 integration policy")
        if label not in labels:
            labels.append(label)
    return " + ".join(labels)


def preflight(m, *, enforce_strains=True):
    fp = previous.preflight(m, enforce_strains=enforce_strains)
    fp["integration"] = integration_label(fp["native_integration"])
    return fp


def preflight_proposal(parent, spec, changes, stage):
    m = candidate(parent, spec, changes)
    try:
        return m, preflight(m, enforce_strains=bool(changes) or stage > 0), changes
    except Incompatible as exc:
        if not (stage in (0, 1) and changes.get("concrete") in ENDPOINT_LAWS and
                "core: compression endpoint must follow peak" in str(exc)):
            raise
        fc = materials(parent)[0]["fy"]
        for ep in ((-.012, -.015, -.025, -.035) if fc >= 60e6 else (-.015, -.025, -.035)):
            adapted = {**changes, "core_endpoint": ep}
            m = candidate(parent, spec, adapted)
            try:
                return m, preflight(m), adapted
            except Incompatible:
                continue
        raise exc


def law_fields(m, native, spec):
    conc, steel = materials(m)
    return dict(concrete_law=conc["nonlinear"]["os_concrete_model"], steel_law=steel["nonlinear"]["os_steel_model"],
                confinement_law=conc["nonlinear"]["os_confinement_model"], integration=native["integration"],
                modulus_pkg=("physical" if conc["E"] == spec["physical"]["Ec_Pa"] else "V4" if conc["E"] == 1000 * conc["fy"]
                             else "carried or inherited"), assumed_bond=native["assumed_bond"],
                ram_mode=spec.get("ram_mode", ""), open_tie_volumetric=spec.get("open_tie_volumetric", False),
                mixed_longitudinal_bars=spec.get("mixed_longitudinal_bars", False))


def tag_model(m, fp, spec, phase, changes):
    p = m["peer_v3"]
    p["actual_material_commands"] = fp["native_material_commands"]
    receipts = [{**r, "native_section": g} for r, g in zip(fp["native_integration"], fp["native_geometry"], strict=True)]
    mech = p["mechanisms"]
    mech["integration"].update(requested=integration(m), applied=fp["integration"], receipts=receipts)
    mech["hinge"]["applied"] = RAD if any(r["emitted_rule"] == RAD for r in receipts) else "off"
    mech["bond"]["emitted_interfaces"] = fp["native_bond_interfaces"]
    p["v14"] = dict(phase=phase, settings=changes, native_domain_sha256=fp["native_domain_sha256"], **law_fields(m, fp, spec))
    m["peer_validation"].update(peer_v3=deepcopy(p), actual_material_commands=p["actual_material_commands"],
                                preflight_warnings=fp["warnings"])
