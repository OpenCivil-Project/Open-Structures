"""The V13 trial stages, with a full confinement matrix and wider local grids."""

from itertools import product, zip_longest

from validation.V13 import schedule as v13
from validation.V14 import common as c, models

STAGES = (*v13.STAGES, "remaining eligible recipes")
CRUSH = (-.006, -.020, -.050)
TAIL = (1.6, 2., 2.3, 3., 4., 6.)
DM = {"law": "ReinforcingSteel", "buckle": "DM", "alpha": 1.}

proposal, ref = v13.proposal, v13.ref
synergies = v13.synergies


def complete(row):
    return (c.scored(row) or (row.get("analysis_outcome") == "complete" and row.get("coverage") == 1.
            and row.get("equilibrium") == "balanced" and row.get("positive_weights") is True
            and row.get("preload_checked") is True and row.get("relaxed_steps") == 0
            and row.get("checked_increments", 0) > 0
            and row.get("matched_samples") == row.get("reference_samples", -1)))


def best(rows):
    return v13.best(rows)


def seed(rows):
    return best(rows) or next((r for r in rows if complete(r)), None)


def anchors(spec, base):
    reference = dict(model=spec["pinned_baseline"], model_sha256=spec["baseline_sha256"])
    floor, prior = spec.get("carried"), spec.get("best_prior")
    out = [proposal(floor, label="replay pinned carried winner")] if floor else []
    if prior and (not floor or ref(prior) != ref(floor)):
        out.append(proposal(prior, label="best prior completing model"))
    concrete = ["Concrete07", "Concrete02", "Concrete01", "Concrete04", "ConcreteCM"]
    if prior and spec["id"] in (70, 155):
        concrete[:2] = reversed(concrete[:2])
    conf = models.materials(base)[0]["nonlinear"]["os_confinement_model"]
    choices = models.confinement_choices(base, spec)
    choices.sort(key=lambda v: v != conf)
    for confinement, steel, law in product(choices, ("Steel02", "ReinforcingSteel"), concrete):
        change = dict(modulus_pkg="physical", concrete=law, steel={"law": steel})
        if confinement != conf:
            change["confinement"] = confinement
        out.append(proposal(reference, change, f"physical {law} + {steel} / {confinement}"))
    return out


def fallback(spec, base):
    out = v13.fallback(spec, base)
    if spec.get("open_tie_volumetric"):
        parent = dict(model=spec["pinned_baseline"], model_sha256=spec["baseline_sha256"])
        out.extend(proposal(parent, dict(modulus_pkg="physical", concrete=law, steel={"law": "ElasticPP"},
                                         confinement="Unconfined", integration="Lobatto 3"), "unconfined plateau fallback")
                   for law in ("Concrete07", "Concrete02"))
    return out


def extended_concrete(m):
    cn = models.materials(m)[0]["nonlinear"]
    law = cn["os_concrete_model"]
    if law == "Concrete07":
        return [{"concrete07_xn": v} for v in TAIL]
    if law in models.ENDPOINT_LAWS and cn["os_confinement_model"] != "Unconfined":
        return [{"core_endpoint": v} for v in CRUSH]
    return []


def extended_steel(m):
    if not models.can_harden(m):
        return []
    _, mat = models.materials(m)
    steel02 = mat["nonlinear"]["os_steel_model"] == "Steel02"
    r0 = ([{"steel_R0": r} for r in (10., 22.)] if steel02
          else [{"steel": {"law": "Steel02", "R0": r, "cR1": .925}} for r in (10., 22.)])
    cr = ({"steel_cR1": .88} if steel02 else {"steel": {"law": "Steel02", "R0": 18.5, "cR1": .88}})
    return [r0[0], {"steel": DM}, cr, {"steel": {**DM, **models.FATIGUE}}, r0[1],
            {"steel": {"law": "ReinforcingSteel", **models.FATIGUE}}]


def singles(spec, m, anchor):
    old = v13.singles(spec, m, anchor)
    concrete = [proposal(anchor, v, "expanded concrete tail") for v in extended_concrete(m)]
    steel = [proposal(anchor, v, "expanded steel reversals and cyclic degradation") for v in extended_steel(m)]
    return [p for group in zip_longest(old[::2], old[1::2], concrete, steel) for p in group if p is not None]


def refinements(spec, m, center, singles_done):
    old = v13.refinements(spec, m, center, singles_done)
    focused = [proposal(center, v, "expanded local refinement")
               for pair in zip_longest(extended_concrete(m), extended_steel(m)) for v in pair if v is not None]
    # Keep the assumed bond trial at the front when supported. The inherited
    # recipes retain their ordering and are revisited if the budget remains.
    bond = [p for p in old if "bond" in p["settings"]]
    other = [p for p in old if "bond" not in p["settings"]]
    return [*bond, *(p for group in zip_longest(other, focused) for p in group if p is not None)]
