"""Chronological PEER comparisons in SI; reference forces are already corrected FH."""
from __future__ import annotations

import math


class MetricError(ValueError):
    pass


def _history(u, force, name):
    if len(u) != len(force) or not u:
        raise MetricError(f"{name} displacement/force history is empty or mismatched")
    if not all(math.isfinite(float(v)) for v in (*u, *force)):
        raise MetricError(f"{name} history contains a nonfinite value")


def campaign_metadata(model):
    """App saves preserve the campaign mirror inside peer_validation."""
    return model.get("peer_v3") or (model.get("peer_validation") or {}).get("peer_v3") or {}


def reference_si(model):
    """Read the audited force observable without applying its conversion twice."""
    metadata = campaign_metadata(model)
    reference = metadata.get("reference") or {}
    persisted = (model.get("reference_curves") or [{}])[0]
    quantity = reference.get("force_quantity")
    equivalent = (quantity == "PEER Eq. 3.7 base moment equivalent force"
                  and persisted.get("ram_to_fh") is True and persisted.get("ram_moment_mode") == "peer_eq37_equivalent")
    if (quantity != "FH" and not equivalent) or reference.get("already_corrected") is not True:
        raise MetricError("peer_v3.reference must declare already-corrected FH or a declared PEER equivalent force in m and N")
    u, force = reference.get("displacement_m", []), reference.get("force_N", [])
    _history(u, force, "Experimental")
    x, y = persisted.get("x", []), persisted.get("y", [])
    _history(x, y, "Persisted reference")
    if len(x) != len(u) or any(not math.isclose(float(a), float(b), rel_tol=1e-11, abs_tol=1e-12)
                              for a, b in zip(x, u)) or any(
            not math.isclose(float(a), float(b), rel_tol=1e-11, abs_tol=1e-7) for a, b in zip(y, force)):
        raise MetricError("Audited force reference disagrees with persisted reference_curves[0] x/y")
    mirrored = (model.get("peer_validation") or {}).get("peer_v3") or {}
    if model.get("peer_v3") and mirrored:
        saved_reference = mirrored.get("reference") or {}
        if saved_reference != reference:
            raise MetricError("Top-level and app-persisted campaign references disagree")
    return list(map(float, u)), list(map(float, force))


def match_targets(targets, sim_u, sim_force, initial=(0.0, 0.0)):
    """Interpolate only within the corresponding chronological loading branch."""
    _history(sim_u, sim_force, "Simulation")
    if not targets or not all(math.isfinite(float(v)) for v in targets):
        raise MetricError("Experimental targets are empty or nonfinite")
    u, force = [float(initial[0])], [float(initial[1])]
    u.extend(map(float, sim_u))
    force.extend(map(float, sim_force))
    index, previous, previous_force = 0, u[0], force[0]
    matched = []
    tolerance = 1e-10
    for target in targets:
        if abs(target - previous) <= tolerance:
            matched.append(previous_force)
            previous = target
            continue
        direction = 1 if target > previous else -1
        while index + 1 < len(u):
            following = index + 1
            a, b = u[index], u[following]
            if direction * (b - a) < -tolerance:
                raise MetricError("Simulation reversed before experimental target; incomplete path")
            if direction * (b - target) >= -tolerance:
                if abs(b - target) <= tolerance:
                    value = force[following]
                    index = following
                elif min(a, b) - tolerance <= target <= max(a, b) + tolerance and abs(b - a) > tolerance:
                    value = force[index] + (force[following] - force[index]) * (target - a) / (b - a)
                else:
                    raise MetricError("Target is not bracketed on its chronological branch")
                matched.append(value)
                previous_force = value
                break
            index = following
        else:
            raise MetricError(f"Converged history ended before target {len(matched) + 1}/{len(targets)}")
        previous = target
    return matched


def cycle_work(u, force):
    """Corresponding loops end at same-direction crossings of initial displacement.

    Count chronological crossings even when two loops have identical or zero
    work. A vertical force closing segment contributes no displacement work.
    Loop area is observable; degrading-state stored energy is not inferred.
    """
    _history(u, force, "Cycle")
    if len(u) < 3:
        raise MetricError("Insufficient history for closed cycles")
    tolerance = 1e-12
    direction = next((1 if b > a else -1 for a, b in zip(u, u[1:]) if abs(b - a) > tolerance), None)
    if direction is None:
        raise MetricError("No displacement excursions")
    origin = u[0]
    boundaries = [(0.0, 0.0)]
    work = 0.0
    for i, (a, b) in enumerate(zip(u, u[1:])):
        delta = b - a
        if direction * delta > tolerance and direction * (a - origin) < -tolerance and direction * (b - origin) >= -tolerance:
            fraction = (origin - a) / delta
            crossing_force = force[i] + fraction * (force[i + 1] - force[i])
            crossing_work = work + 0.5 * (force[i] + crossing_force) * (origin - a)
            boundaries.append((i + fraction, crossing_work))
        work += 0.5 * (force[i] + force[i + 1]) * delta
    if len(boundaries) < 2:
        raise MetricError("No complete closed displacement cycle; energy unavailable")
    cycles = [{"start_index": a[0], "end_index": b[0], "signed_work_J": b[1] - a[1],
               "area_J": abs(b[1] - a[1])} for a, b in zip(boundaries, boundaries[1:])]
    return {"cycles": cycles, "total_signed_work_J": work,
            "terminal_open_work_J": work - boundaries[-1][1]}


def compare(exp_u, exp_force, sim_u, sim_force, *, failed_steps=None, initial=(0.0, 0.0), equilibrium=None):
    if not equilibrium or equilibrium.get("status")!="balanced" or not equilibrium.get("checked_increments"):
        raise MetricError("No accuracy score: static equilibrium invalid or unverified")
    _history(exp_u, exp_force, "Experimental")
    if failed_steps:
        raise MetricError("Analysis stopped early: " + str(failed_steps))
    predicted = match_targets(exp_u, sim_u, sim_force, initial)
    peak = max(map(abs, exp_force))
    if peak <= 0:
        raise MetricError("Experimental peak force is zero")
    errors = [a - b for a, b in zip(predicted, exp_force)]
    curve_error = math.sqrt(sum(v * v for v in errors) / len(errors)) / peak
    travel = sum(abs(b - a) for a, b in zip(exp_u, exp_u[1:]))
    squared_work = sum(abs(b - a) * (e0 * e0 + e0 * e1 + e1 * e1) / 3
                       for a, b, e0, e1 in zip(exp_u, exp_u[1:], errors, errors[1:]))
    output = {"complete": True, "coverage": 1.0, "curve_error": curve_error,
              "curve_definition": "chronological sample RMSE / experimental peak absolute FH",
              "displacement_weighted_curve_error": math.sqrt(squared_work / travel) / peak if travel else None,
              "energy_error": None, "legacy_energy_error": None, "energy_scorable": False,
              "accepted": False, "force_quantity": "FH", "reference_units": {"displacement": "m", "force": "N"},
              "energy_definition": "sum absolute corresponding cycle-area differences / sum experimental cycle areas; terminal open work excluded",
              "experimental_points": len(exp_u), "matched_points": len(predicted)}
    try:
        experiment, simulation = cycle_work(exp_u, exp_force), cycle_work(exp_u, predicted)
        exp_cycles, model_cycles = experiment["cycles"], simulation["cycles"]
        exp_total = sum(c["area_J"] for c in exp_cycles)
        model_total = sum(c["area_J"] for c in model_cycles)
        if len(exp_cycles) != len(model_cycles) or exp_total <= max(1e-12, peak * travel * 1e-12):
            raise MetricError("No positive corresponding experimental closed-cycle energy")
        differences = [m["area_J"] - e["area_J"] for e, m in zip(exp_cycles, model_cycles)]
        energy_error = sum(map(abs, differences)) / exp_total
        output.update(energy_error=energy_error, legacy_energy_error=abs(model_total - exp_total) / exp_total,
                      energy_signed_bias=(model_total - exp_total) / exp_total, energy_scorable=True,
                      experiment_energy_J=exp_total, model_energy_J=model_total, closed_cycles=len(exp_cycles),
                      experiment_terminal_open_work_J=experiment["terminal_open_work_J"],
                      model_terminal_open_work_J=simulation["terminal_open_work_J"],
                      experiment_total_signed_work_J=experiment["total_signed_work_J"],
                      model_total_signed_work_J=simulation["total_signed_work_J"],
                      cycle_errors=[{"cycle": i + 1, "experiment_area_J": e["area_J"], "model_area_J": m["area_J"],
                                     "experiment_signed_work_J": e["signed_work_J"], "model_signed_work_J": m["signed_work_J"],
                                     "area_difference_J": d} for i, (e, m, d) in enumerate(zip(exp_cycles, model_cycles, differences))],
                      accepted=curve_error <= 0.15 and energy_error <= 0.15,
                      objective=max(curve_error, energy_error))
    except MetricError as exc:
        output["energy_reason"] = str(exc)
    return output
