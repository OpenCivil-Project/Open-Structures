"""Stage recipes, priority within each specimen, and adaptive combinations."""

from itertools import combinations, product, zip_longest

from validation.V13 import common as c, models

STAGES = ("stage 0 anchors", "stage 0 fallback", "stage 1 singles", "stage 2 combinations", "stage 2 refinement")


def ref(row):
    return {k: row[k] for k in ("model", "model_sha256", "receipt") if k in row}


def proposal(parent, change=None, label=None):
    return dict(parent=ref(parent), settings=change or {}, label=label or "calibration")


def best(rows):
    return min((r for r in rows if c.scored(r)), key=lambda r: (*c.rank(r), r["receipt"]), default=None)


def anchors(spec, base):
    original = dict(model=spec["pinned_baseline"], model_sha256=spec["baseline_sha256"])
    prior = spec["best_prior"]
    result = [proposal(prior, label="best prior completing model")] if prior else []
    first = ["Concrete07", "Concrete02", "Concrete01", "Concrete04", "ConcreteCM"]
    if prior and spec["id"] in (70, 155):
        first = ["Concrete02", "Concrete07", "Concrete01", "Concrete04", "ConcreteCM"]
    for steel, concrete in product(("Steel02", "ReinforcingSteel"), first):
        result.append(proposal(original, dict(modulus_pkg="physical", concrete=concrete,
                                              steel={"law": steel}), f"physical {concrete} + {steel}"))
    return result


def fallback(spec, base):
    original = dict(model=spec["pinned_baseline"], model_sha256=spec["baseline_sha256"])
    conf = models.materials(base)[0]["nonlinear"]["os_confinement_model"]
    modes = [v for v in models.CONFINEMENT if v != conf]
    out = []
    for law in ("Concrete07", "Concrete02", "Concrete01", "ConcreteCM"):
        for changes in (dict(concrete_tension="no tension"), dict(integration="Lobatto 3"),
                        *[dict(confinement=v) for v in modes]):
            out.append(proposal(original, dict(modulus_pkg="physical", concrete=law, steel={"law": "Steel02"}, **changes),
                                "physical anchor fallback"))
    # Stage 0 cannot seed downstream tuning with a model that only timed out.
    out.extend(proposal(original, dict(modulus_pkg="physical", concrete=law, steel={"law": "ElasticPP"}),
                        "plateau anchor fallback") for law in ("Concrete07", "Concrete02"))
    return out


def steel_choices(m, spec, anchor, *, cross=True):
    _, mat = models.materials(m)
    s = mat["nonlinear"]
    law = s["os_steel_model"]
    choices = []
    if mat["fu"] <= mat["fy"]:
        return [{"steel": {"law": "ElasticPP"}}]
    if law == "Steel02":
        choices.extend({"steel_R0": x} for x in (12.0, 15.0, 18.5, 20.0))
        choices.extend({"steel_cR1": x} for x in (.90, .925))
    else:
        choices.extend({"steel": {"law": "Steel02", "R0": x, "cR1": .925}}
                       for x in (18.5, 12., 15., 20.))
    choices += [{"steel": {"law": "ReinforcingSteel", **models.FATIGUE}},
                {"steel": {"law": "ReinforcingSteel"}}, {"steel": {"law": "Steel4"}},
                {"steel": {"law": "ElasticPP"}}]
    if spec["large_drift_loss"] > .25:
        dm = {"law": "ReinforcingSteel", "buckle": "DM", "alpha": 1.}
        choices += [{"steel": dm}, {"steel": {**dm, **models.FATIGUE}}]
    ratio = anchor.get("total_energy_ratio")
    if ratio is not None and (ratio > 1.25 or ratio < .85):
        choices.extend({"steel": dict(law="Hysteretic", pinchX=x, pinchY=y, s3_ratio=z)}
                       for z, (x, y) in product((1., .85), ((.8, .85), (.65, .75), (.5, .5))))
    if cross:
        # This is one steel-package dimension when comparing a complete
        # Menegotto-Pinto reversal setting to the anchor.
        choices.extend({"steel": {"law": "Steel02", "R0": x, "cR1": .90}}
                       for x in (18.5, 12., 15., 20.))
    return choices


def singles(spec, m, anchor):
    conc, steel = models.materials(m)
    law = conc["nonlinear"]["os_concrete_model"]
    end = (("core_endpoint", ("inherited", -.008, -.012, -.015, -.025, -.035)) if law in models.ENDPOINT_LAWS
           else ("concrete07_xn", (2., 3., 4., 2.3)) if law == "Concrete07" else None)
    if end and end[0] == "core_endpoint" and conc["fy"] >= 60e6:
        end = ("core_endpoint", (-.008, -.012, "inherited", -.015, -.025, -.035))
    grids = [
        end, ("modulus_pkg", ("physical", "V4")), ("confinement", models.CONFINEMENT),
        ("concrete", models.CONCRETE), ("peak_strain", ("compatible", .0018, .002, .0025, "1.25 compatible")),
        ("concrete_tension", ("model default", "no tension")),
        ("integration", models.INTEGRATION),
    ]
    if law in models.ENDPOINT_LAWS:
        grids.insert(5, ("cover_endpoint", (.0035, .004, .005, .008)))
    if steel["fu"] > steel["fy"]:
        grids.extend((("ultimate_strain", (.06, .09, .12)), ("hardening_onset", (.008, .015, .025))))
    queues = [[{name: v} for v in values] for name, values in (g for g in grids if g)]
    queues.insert(1, steel_choices(m, spec, anchor))
    changes = [v for group in zip_longest(*queues) for v in group if v is not None]
    return [proposal(anchor, v, next(iter(v))) for v in changes]


def winners(events, incumbent):
    choices = [e for e in events if c.scored(e.get("score") or {}) and e["settings"]]
    ranked = sorted(choices, key=lambda e: (*c.rank(e["score"]), e["score"]["receipt"]))
    top = {}
    for e in ranked:
        if len(e["settings"]) != 1:
            continue
        dimension, = e["settings"]
        top.setdefault(dimension, e)
    return list(top.values())


def merge(*parts):
    result = {}
    for part in parts:
        for k, v in part.items():
            if k in result and result[k] != v:
                return None
            result[k] = v
    return result


def synergies(anchor, singles_done):
    # Rank verified improvements first. A non-improving single can still
    # partner with a distinct dimension when the optimum is nonseparable.
    top = winners(singles_done, anchor)
    pools = []
    for size, limit in ((2, 12), (3, 12), (4, 8)):
        recipes = []
        for group in combinations(top[:8], size):
            change = merge(*(e["settings"] for e in group))
            if change and len(change) == size:
                recipes.append(proposal(anchor, change, f"{size} dimensions on the anchor"))
            if len(recipes) >= limit:
                break
        pools.append(recipes)
    return [p for group in zip_longest(*pools) for p in group if p is not None]


def refinements(spec, m, center, singles_done):
    conc, steel = models.materials(m)
    nl = conc["nonlinear"]
    law = nl["os_concrete_model"]
    ranked = winners(singles_done, center)
    concrete_keys = {"modulus_pkg", "concrete", "confinement", "core_endpoint", "concrete07_xn", "peak_strain", "cover_endpoint"}
    steel_keys = {"steel", "steel_R0", "steel_cR1", "ultimate_strain", "hardening_onset"}
    groups = [[e["settings"] for e in ranked if set(e["settings"]) <= dims]
              for dims in (concrete_keys, steel_keys, {"concrete_tension", "integration"})]
    a, b, d = groups
    out = []
    if not spec["flag"] and not models.assumed_bond(m) and steel["fu"] > steel["fy"]:
        if m["peer_v3"]["mechanisms"]["bond"]["applicability"] != "no":
            out.append(proposal(center, {"bond": True}, "assumed monolithic bond at the current best"))
    focused = []
    if law == "Concrete07":
        focused.extend({"concrete07_xn": x} for x in (2., 3., 4., 2.3))
    if law in models.ENDPOINT_LAWS:
        focused.extend({"core_endpoint": x} for x in (-.008, -.012, -.015))
    if conc["fy"] >= 60e6 and law != "Concrete02":
        focused += [{"concrete": "Concrete02", "core_endpoint": x} for x in (-.008, -.012)]
    a = focused[:2] + a + focused[2:]
    if steel["nonlinear"]["os_steel_model"] == "Steel02":
        b += [{"steel_R0": x} for x in (12., 15., 20., 18.5)]
    elif steel["fu"] > steel["fy"]:
        b += steel_choices(m, spec, center, cross=False)[:5]
    combinations_by_size = []
    for size, pair_groups in ((2, (a[:4], b[:4])), (3, (a[:4], b[:4], d[:2] or [{"concrete_tension": "no tension"}])),
                              (4, (a[:3], b[:3], d[:2] or [{"concrete_tension": "no tension"}],
                                   [{"integration": "Lobatto 3"}, {"integration": "Lobatto 7"}, {"ultimate_strain": .09}]))):
        group = []
        for settings in product(*pair_groups):
            changes = merge(*settings)
            if changes and len(changes) >= size:
                group.append(proposal(center, changes, f"{len(changes)} dimensions at the new center"))
            if len(group) == 12:
                break
        combinations_by_size.append(group)
    singles_local = [proposal(center, v, "local refinement") for v in (*focused, *[v for seq in groups for v in seq[:3]])]
    sources = [*combinations_by_size, singles_local]
    out.extend(p for group in zip_longest(*sources) for p in group if p is not None)
    return out
