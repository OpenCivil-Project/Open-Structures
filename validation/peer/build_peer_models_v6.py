"""Future OS baselines prioritize mechanisms explicitly named by PEER.

Source numbers remain fixed. Shear/Bond_SP01 parameters are recorded existing
modeling choices, not measured failure envelopes or additional test data.
"""
from __future__ import annotations

import copy
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
PEER_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER_ROOT))
import build_peer_models_v4 as base


def reported_failure_mechanisms(spec):
    results = spec.get("metadata_sections", {}).get("Test Results", "")
    found = re.search(r"^Failure Type:[ \t]*([^\r\n]*)", results, re.M | re.I)
    label = found.group(1).strip() if found else ""
    # Read the failure label only. P-D='Shear provided' defines the observable,
    # and never establishes a shear failure. References/comments do not trigger.
    negated = bool(re.search(r"\b(?:no|without|not)\b", label, re.I))
    shear = not negated and bool(re.search(r"\bshear\b", label, re.I))
    slip = not negated and bool(re.search(r"\b(?:slip|bond)\b", label, re.I))
    rectangular = spec.get("shape") == "rectangular"
    controls = []
    route_notes = []
    if shear:
        if rectangular:
            controls.append("shear_spring")
        else:
            route_notes.append("This automatic converter derives its in-series shear spring only for rectangular sections; the circular flexural/spiral route and software shear features still exist.")
    if slip:
        if rectangular:
            controls.append("bar_slip")
        else:
            route_notes.append("This future priority policy is scoped to rectangular OS columns; no circular/native bond mechanism is silently added.")
    return {"failure_type_source": label, "source_field": "Test Results / Failure Type",
            "explicit_shear_failure": shear, "explicit_slip_or_bond_failure": slip,
            "priority_controls": controls, "route_notes": route_notes,
            "interpretation": "Failure labels prioritize bounded existing mechanism hypotheses; they do not provide measured spring envelope, damage, pinching, bond or anchorage parameters."}


def load_specimen(folder):
    spec = base.load_specimen(folder)
    spec["reported_failure_mechanisms"] = reported_failure_mechanisms(spec)
    return spec


def parameter_defaults(spec):
    params = copy.deepcopy(base.parameter_defaults(spec))
    priority = reported_failure_mechanisms(spec)
    for name in priority["priority_controls"]:
        params[name] = True
    # These are inherited empty dictionaries. Do not insert law-specific
    # overrides which would remove catalog parent eligibility.
    if params["concrete_os_params"] or params["steel_os_params"]:
        raise RuntimeError("Future baseline must preserve empty catalog override dictionaries")
    return params


def build_model(folder, parameters=None):
    spec = load_specimen(folder)
    requested = parameter_defaults(spec) if parameters is None else copy.deepcopy(parameters)
    model = base.build_model(folder, requested)
    pv = model["peer_validation"]
    pv["builder"] = Path(__file__).name
    priority = reported_failure_mechanisms(spec)
    pv["reported_failure_mechanisms"] = priority
    pv["mechanism_priority_defaults"] = {name: True for name in priority["priority_controls"]}
    if "shear_spring" in priority["priority_controls"]:
        pv["constitutive_assumptions"].append(
            "Reported Failure Type contains Shear. Future v6 defaults prioritize the existing rectangular in-series Hysteretic shear spring. ACI Vc+Vs and stiffness use unchanged source section/rebar/axial inputs; cracked stiffness, pinching, damage, hardening and scales are explicit constitutive trial choices, not measured test quantities. Requested child parameters remain exact.")
    if "bar_slip" in priority["priority_controls"]:
        pv["constitutive_assumptions"].append(
            "Reported Failure Type explicitly contains Slip/Bond. Bond_SP01 is an existing strain-penetration/anchorage-slip hypothesis derived from unchanged db/fy/fu/fc with recorded slip multipliers. The label does not establish lap-splice, splitting or pullout geometry; source insufficiency/unsupported arrangement gates are preserved.")
    pv["constitutive_assumptions"].extend(priority["route_notes"])
    return model


change_parameter = base.change_parameter
write_new_json = base.write_new_json
planned_fiber_count = base.planned_fiber_count
SpecimenBuildError = base.SpecimenBuildError


def __getattr__(name):
    return getattr(base, name)
