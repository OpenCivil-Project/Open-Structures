"""Build and fingerprint ordinary, unrelaxed OpenSees domains in memory."""

from copy import deepcopy
from math import isclose, isfinite, sqrt

import numpy as np

from core.opensees_port import OS_OP
from core.opensees_port.os_integration import MechanismError
from core.opensees_port.os_nonlinear import ConversionError, hinge_length
from validation.peerV3.mechanism_policy import native_mesh, require_positive_integration
from validation.peerV3.metrics import reference_si
from validation.V13 import common as c

CONCRETE = ("Concrete07", "Concrete02", "Concrete01", "Concrete04", "ConcreteCM", "Concrete06")
ENDPOINT_LAWS = {"Concrete01", "Concrete02", "Concrete04"}
CONFINEMENT = ("Mander", "ModifiedKentPark", "SaatciogluRazvi")
RAD = "CantileverRadau"
RIGS = {"Cantilever", "Double Ended"}
INTEGRATION = ("Lobatto 3", "Lobatto 5", "Lobatto 7", RAD)
MEASURED_E = {
    70: (339000 * 98066.5, "Sakai et al. JCI (1990), printed p. 446, Table 2"),
    155: (47.07e9, "Sugano et al. WCEE (1996), p. 1, Experimental Program"),
}
SAKAI_ES = 1867000 * 98066.5
FATIGUE = dict(fatigue=True, Cf=.26, alpha_f=.506, Cd=.389)
DIMENSIONS = {"modulus_pkg", "concrete", "confinement", "peak_strain", "core_endpoint", "concrete07_xn",
              "cover_endpoint", "concrete_tension", "steel", "steel_R0", "steel_cR1",
              "hardening_onset", "ultimate_strain", "integration", "bond"}


class Incompatible(ValueError):
    """A proposal cannot express the requested law on the pinned specimen."""


def eligible(condition, message):
    if not condition:
        raise Incompatible(message)


def materials(m):
    mats = {r["name"]: r for r in m["materials"]}
    return mats["PEER_concrete"], mats["PEER_longitudinal"]


def cyclic(m):
    return next(x for x in m["load_cases"] if x["name"] == "Cyclic")


def chain(m):
    cases = {x["name"]: x for x in m["load_cases"]}
    names, name = [], "Cyclic"
    while name:
        c.need(name not in names and name in cases, "Invalid preload chain")
        entry = cases[name]
        names.insert(0, name)
        name = (entry.get("nl_params") or {}).get("continue_from_case") or entry.get("continue_from_case")
    return names


def immutable_record(m):
    """Everything required to stay the same, regardless of model law or timeout."""
    record = {k: m[k] for k in ("nodes", "elements", "sections", "rebar_sizes", "loads", "load_patterns", "reference_curves")}
    record["reference"] = m["peer_v3"]["reference"]
    record["active_dofs"] = m["info"]["active_dofs"]
    record["transverse"] = next(x for x in m["materials"] if x["name"] == "PEER_transverse")
    record["strengths"] = [[x.get(k) for k in ("name", "type", "fy", "fu", "nu")] for x in materials(m)]
    record["load_cases"] = [
        ({k: v for k, v in case.items() if k != "opensees"},
         {k: case["opensees"].get(k) for k in ("path_mode", "disp_history", "load_path_mode", "load_history")})
        for case in m["load_cases"]
    ]
    return record


def guard_model(m, spec):
    sid = spec["id"]
    c.need(m["peer_v3"]["specimen_id"] == sid, f"#{sid}: model has a different specimen ID")
    c.need(c.signature(immutable_record(m)) == spec["immutable_sha256"], f"#{sid}: changed pinned measured inputs or path")
    c.need(c.native_policy(m), f"#{sid}: missing mandatory equilibrium policy")
    _, steel = materials(m)
    allowed = {spec["steel_E_Pa"]} | ({SAKAI_ES} if sid == 70 else set())
    c.need(steel["E"] in allowed, f"#{sid}: unverified longitudinal steel modulus")
    u, _ = reference_si(m)
    c.need(u == cyclic(m)["opensees"]["disp_history"] and len(u) == spec["reference_samples"],
           f"#{sid}: audited FH history and native displacement commands differ")


def physical(base, sid):
    mat, _ = materials(base)
    fc = mat["fy"]
    ec, source = MEASURED_E.get(sid, (4.7e9 * sqrt(fc / 1e6), "4.7 sqrt(fc in MPa) GPa"))
    n = .8 + fc / 17e6
    eligible(n > 1, "Popovics n must exceed 1")
    eps0 = mat["nonlinear"]["eps_c0"]
    return dict(Ec_Pa=ec, Ec_source=source, base_eps_c0=eps0,
                popovics_n=n, eps_c0_compat=max(eps0, (fc / ec) * n / (n - 1)))


def db(m):
    name = m["sections"][0]["reinforcement"]["long_bar_size"]
    return next(x["diameter"] for x in m["rebar_sizes"] if x["id"] == name)


def configure_integration(m, spec, choice, has_bond=False):
    eligible(choice in INTEGRATION, f"Invalid integration: {choice}")
    _, steel = materials(m)
    for case in m["load_cases"]:
        b = case["opensees"]
        opts = b.setdefault("member_options", {})
        for member in m["elements"]:
            opt = opts.setdefault(str(member["id"]), {})
            for k in ("integration", "hinge_end", "hinge_length", "shear_span_m",
                      "hinge_interior_points", "length_source", "allow_signed_hinge_radau"):
                opt.pop(k, None)
        if choice.startswith("Lobatto "):
            b.update(integration="Lobatto", n_int_pts=int(choice.split()[1]), hinge_length=0.)
        else:
            eligible(spec["rig"] in RIGS, "The source rig does not establish a single physical or symmetric block-end hinge")
            eligible(steel["fu"] > steel["fy"] > 0, "The empirical hinge requires reported fy and fu > fy")
            span = m["peer_v3"]["mechanisms"]["hinge"]["shear_span_m"]
            penetration = .022 * steel["fy"] / 1e6 * db(m)
            lp = hinge_length(span, steel["fy"], steel["fu"]) + (0. if has_bond else penetration)
            eligible(0 < 4 * lp < spec["member_length_m"], "CantileverRadau must have 0 < 4*Lp < L")
            b.update(integration=RAD, hinge_end="I", hinge_length=0., hinge_interior_points=1)
            for opt in opts.values():
                opt.update(hinge_end="I", shear_span_m=span,
                           length_source=("PEER shear span; flexural length only with separate bond interface"
                                          if has_bond else "PEER shear span; empirical Lp including penetration"))
    return choice


def integration(m):
    b = cyclic(m)["opensees"]
    opt = b.get("member_options", {}).get(str(m["elements"][0]["id"]), {})
    rule = opt.get("integration", b["integration"])
    return f"Lobatto {b['n_int_pts']}" if rule == "Lobatto" else rule


def assumed_bond(m):
    return any(x.get("enabled") and x.get("anchorage") == "assumed"
               for opt in cyclic(m)["opensees"].get("member_options", {}).values()
               for x in (opt.get("ends") or {}).values())


def apply_bond(m, spec):
    mech = m["peer_v3"]["mechanisms"]
    conc, steel = materials(m)
    eligible(mech["bond"]["applicability"] != "no", "Source records a splice or other unsupported anchorage")
    eligible(steel["fu"] > steel["fy"], "Bond_SP01 requires reported fu > fy")
    msg = "V13 assumed full anchorage; adjoining concrete strength = assumed_monolithic_fc"
    for case in m["load_cases"]:
        b = case["opensees"]
        b.pop("bar_slip", None)
        b["slip_concrete"] = "stiff"
        for member in m["elements"]:
            opt = b.setdefault("member_options", {}).setdefault(str(member["id"]), {})
            opt["ends"] = {"I": dict(enabled=True, anchorage="assumed", fc_source="assumed",
                                     fc_adj_Pa=conc["fy"], source=msg)}
    if integration(m) == RAD:
        # Automatic length now excludes 0.022 fy db at the end carrying a slip joint.
        configure_integration(m, spec, RAD, has_bond=True)
    mech["bond"].update(requested="on", applied="emitted", anchorage="assumed", end="I",
                        adjoining_fc_Pa=conc["fy"], adjoining_fc_source="assumed_monolithic_fc", reason=msg)


def candidate(parent, spec, changes):
    m = deepcopy(parent)
    conc, steel = materials(m)
    cn, sn = conc["nonlinear"], steel["nonlinear"]
    eligible(set(changes) <= DIMENSIONS, "Unregistered calibration dimension")
    par = spec["physical"]
    if "modulus_pkg" in changes:
        family = changes["modulus_pkg"]
        eligible(family in ("physical", "V4"), "Unknown modulus package")
        ec = par["Ec_Pa"] if family == "physical" else 1000 * conc["fy"]
        conc.update(E=ec, G=ec / (2 * (1 + conc["nu"])))
        cn["eps_c0"] = par["eps_c0_compat"] if family == "physical" else par["base_eps_c0"]
    law = changes.get("concrete", cn["os_concrete_model"])
    if "concrete" in changes and law != cn["os_concrete_model"]:
        eligible(law in CONCRETE, "Unknown concrete law")
        old = cn.get("os_params", {})
        cn.update(os_concrete_model=law, os_params={"ft": 0.} if old.get("ft") == 0 and law != "Concrete01" else {})
    if "confinement" in changes:
        mode = changes["confinement"]
        checks = m["peer_v3"]["confinement_preflight"]["candidates"]
        eligible(mode in CONFINEMENT and checks.get(mode, {}).get("supported_geometry") is True,
                 f"The pinned cage lacks geometry for {mode}")
        cn["os_confinement_model"] = mode
    if "peak_strain" in changes:
        value = changes["peak_strain"]
        cn["eps_c0"] = (par["eps_c0_compat"] if value == "compatible" else
                        1.25 * par["eps_c0_compat"] if value == "1.25 compatible" else value)
    if "core_endpoint" in changes:
        eligible(law in ENDPOINT_LAWS, f"Core endpoint is inactive for {law}")
        value = changes["core_endpoint"]
        cn["core_eps_cu_mode"] = "Mander" if value == "inherited" else "User"
        if value != "inherited":
            cn["core_eps_cu_user"] = value
    if "cover_endpoint" in changes:
        eligible(law in ENDPOINT_LAWS, f"Cover endpoint is inactive for {law}")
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
    if cn["eps_c0"] >= cn["eps_cu"] and law in ENDPOINT_LAWS:
        raise Incompatible("Cover endpoint must follow peak compression")

    if "steel" in changes:
        choice = dict(changes["steel"])
        sn.update(os_steel_model=choice.pop("law"), os_params=choice)
        if choice.get("buckle") == "DM":
            eligible(spec["large_drift_loss"] > .25, "DM needs documented large-drift loss >25%")
            choice["lsr"] = m["sections"][0]["reinforcement"]["tie_spacing"] / db(m)
    if "hardening_onset" in changes:
        eligible(steel["fu"] > steel["fy"], "Hardening strain requires fu > fy")
        sn["rebar_eps_sh"] = changes["hardening_onset"]
    if "ultimate_strain" in changes:
        eligible(steel["fu"] > steel["fy"], "Ultimate strain requires fu > fy")
        sn["rebar_eps_su"] = changes["ultimate_strain"]
    for dimension, key in (("steel_R0", "R0"), ("steel_cR1", "cR1")):
        if dimension in changes:
            eligible(sn["os_steel_model"] == "Steel02", f"{key} requires Steel02")
            sn.setdefault("os_params", {})[key] = changes[dimension]
    if sn["os_steel_model"] == "Hysteretic":
        eligible(steel["fu"] > steel["fy"], "Hysteretic requires fu > fy")
    if steel["fu"] > steel["fy"] and sn["os_steel_model"] == "ReinforcingSteel":
        eligible(steel["fy"] / steel["E"] < sn["rebar_eps_sh"] < sn["rebar_eps_su"],
                 "Steel strains must satisfy yield < hardening onset < ultimate")

    if "integration" in changes:
        configure_integration(m, spec, changes["integration"], assumed_bond(m) or bool(changes.get("bond")))
    if changes.get("bond"):
        apply_bond(m, spec)
    guard_model(m, spec)
    return m


def preflight_proposal(parent, spec, changes, stage):
    m = candidate(parent, spec, changes)
    try:
        return m, preflight(m, enforce_strains=not (stage == 0 and not changes)), changes
    except Incompatible as exc:
        if not (stage == 0 and changes.get("concrete") in ENDPOINT_LAWS and
                "core: compression endpoint must follow peak" in str(exc)):
            raise
        # The inherited Mander endpoint can precede the confined peak on
        # spirals without a reported tie strain. Use a declared strain limit
        # for this clean anchor and record the actual choice in its request.
        fc = materials(parent)[0]["fy"]
        endpoints = (-.012, -.015, -.025, -.035) if fc >= 60e6 else (-.015, -.025, -.035)
        for ep in endpoints:
            adapted = {**changes, "core_endpoint": ep}
            m = candidate(parent, spec, adapted)
            try:
                return m, preflight(m), adapted
            except Incompatible:
                continue
        raise exc


# Record the native operations themselves, rather than the .mf spelling,
# annotations, receipt fields, or only the chosen constitutive model names.
EMIT = {"model", "node", "fix", "mass", "geomTransf", "uniaxialMaterial", "section", "patch",
        "layer", "fiber", "beamIntegration", "element", "equalDOF", "rigidLink", "rigidDiaphragm",
        "timeSeries", "pattern", "load", "eleLoad", "sp", "remove", "parameter", "updateParameter"}


def native_value(value):
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float):
        return int(value) if value.is_integer() else value
    if isinstance(value, (tuple, list, np.ndarray)):
        return [native_value(x) for x in value]
    return value


class NativeRecorder:
    def __init__(self, ops):
        self.ops, self.commands = ops, []

    def __getattr__(self, method):
        if method in {"analyze", "eigen"}:
            raise AssertionError("Preflight cannot run an analysis")
        fn = getattr(self.ops, method)
        if method not in EMIT:
            return fn

        def emit(*args):
            self.commands.append([method, *map(native_value, args)])
            return fn(*args)

        return emit


def numeric_protocol(m, names):
    from core.opensees_port.os_recovery import ALGORITHMS, settings_for_rung
    fixed = ("algorithm", "test_type", "tolerance", "max_iter", "step_size", "path_mode", "disp_history",
             "load_steps", "load_path_mode", "load_history", "relax_on_fail", "safety_check")
    cases = {r["name"]: r for r in m["load_cases"]}
    ladder = []
    for rung in range(len(ALGORITHMS)):
        blocks = {r["name"]: {**OS_OP.OpenCivilToOpenSees.NL_DEFAULT_BLOCK, **r["opensees"]}
                  for r in settings_for_rung(m, "Cyclic", rung)["load_cases"]}
        ladder.append([{k: blocks[name].get(k) for k in fixed} for name in names])
    return dict(ladder=ladder, cases=[{k: v for k, v in cases[name].items() if k != "opensees"} for name in names],
                loads=m["loads"], patterns=m["load_patterns"])


def preflight(m, *, enforce_strains=True):
    names = chain(m)
    rank = {"None": 0, "P-Delta": 1, "Large Displacements": 2}
    worst = max(rank.get(case.get("geom_nonlin"), 0) for case in m["load_cases"] if case["name"] in names)
    ops = OS_OP.ops
    recorder = NativeRecorder(ops)
    OS_OP.ops = recorder
    try:
        conv = OS_OP.OpenCivilToOpenSees(m)
        conv.configure_nonlinear(("Linear", "PDelta", "Corotational")[worst], cyclic(m)["opensees"])
        builder = conv._nl_builder
        if enforce_strains:
            for el in m["elements"]:
                plan = builder.plan_section(el["sec_name"])
                eligible(plan is not None, "Missing fiber section")
                for role, part in plan.concrete.items():
                    if part is None:
                        continue
                    p = part["params"]
                    eps, fc = -p["epsc0"], -p["fpc"]
                    eligible(eps > 0 and 0 < fc / eps < p["Ec"], f"{role}: require Ec > fcc / eps_peak")
                    if p["os_model"] in ENDPOINT_LAWS:
                        eligible(p.get("eps20", p["epscu"]) < p["epsc0"] < 0,
                                 f"{role}: compression endpoint must follow peak")
        conv.build_model("Cyclic")
        receipts = list(builder.integration_receipts.values())
        require_positive_integration(receipts)
        eligible(not conv.unsupported and len(receipts) == len(m["elements"]), f"Incomplete fiber model: {conv.unsupported}")
        geometry = []
        for rec in receipts:
            li, lj = rec["hinge_lengths_m"]
            if rec["emitted_rule"] == RAD:
                eligible(0 < 4 * (li + lj) < rec["segment_length_m"], "Native Radau hinge does not fit")
            geometry.append(native_mesh(builder, ops, rec))
        cmd = list(builder.material_commands)
        domain = c.signature(recorder.commands)
        if enforce_strains:
            conc_tags = {tag for g in geometry for tag in g["concrete_tags"].values()}
            # Watch for a divisions-by-zero response when turning off tension
            # in models with a strain parameter coupled to tensile strength.
            for row in cmd:
                if row[1] in conc_tags:
                    ops.testUniaxialMaterial(row[1])
                    for eps in (-1e-7, 1e-7):
                        ops.setStrain(eps)
                        eligible(isfinite(ops.getStress()) and isfinite(ops.getTangent()),
                                 f"{row[0]} produced a nonfinite trial material response")
        return dict(command_sha256=c.signature([domain, numeric_protocol(m, names)]),
                    native_domain_sha256=domain, native_material_commands=cmd, native_integration=receipts,
                    native_geometry=geometry, native_bond_interfaces=conv.bond_receipts, expected_chain=names,
                    assumed_bond=assumed_bond(m), warnings=list(builder.warnings))
    except (ConversionError, MechanismError, ValueError, RuntimeError) as exc:
        if isinstance(exc, (c.PinViolation, Incompatible)):
            raise
        raise Incompatible(str(exc)) from exc
    finally:
        OS_OP.ops = ops
        ops.wipe()


def tag_model(m, native, phase, settings, seconds):
    c.assign_timeout(m, seconds)
    p = m["peer_v3"]
    p["actual_material_commands"] = native["native_material_commands"]
    receipts = [{**r, "native_section": g} for r, g in zip(native["native_integration"], native["native_geometry"], strict=True)]
    actual = receipts[0]["emitted_rule"]
    mech = p["mechanisms"]
    mech["integration"].update(requested=integration(m), applied=actual, receipts=receipts)
    mech["hinge"]["applied"] = actual if actual == RAD else "off"
    mech["bond"]["emitted_interfaces"] = native["native_bond_interfaces"]
    p["v13"] = dict(phase=phase, settings=settings, command_sha256=native["command_sha256"],
                    assumed_bond=native["assumed_bond"], rung_timeout_seconds=seconds)
    pv = m["peer_validation"]
    pv.update(peer_v3=deepcopy(p), actual_material_commands=p["actual_material_commands"],
              preflight_warnings=native["warnings"])
