"""Current curve-only acceptance; energy remains a separately reported metric."""
import math
from peer_metrics import cycle_energy, match_targets


def compare(exp_u, exp_f, result, pd_kind, length):
    info = result.get("info", {})
    history = info.get("opensees_history") or {}
    if info.get("failed_steps"):
        raise ValueError("Analysis stopped early: " + str(info["failed_steps"]))
    if info.get("warnings"):
        raise ValueError("Conversion warnings require review: " + str(info["warnings"]))
    sim_u = history.get("u_m", [])
    if pd_kind == "Shear provided":
        sim_f = history.get("V_N", [])
    elif pd_kind == "Feff provided":
        if length <= 0:
            raise ValueError("Equivalent cantilever length missing")
        # Models constructed for this campaign have the support at the origin.
        # Callers with a translated support must supply support-referenced moments.
        sim_f = [-base[4] / length for base in history.get("base_reaction", [])]
    else:
        raise ValueError("Unsupported/unspecified P-D observable: " + pd_kind)
    matched = match_targets(exp_u, sim_u, sim_f)
    peak = max(map(abs, exp_f))
    if peak <= 0 or not all(math.isfinite(v) for v in matched):
        raise ValueError("Zero experimental peak or nonfinite predicted force")
    nrmse = math.sqrt(sum((a - b) ** 2 for a, b in zip(matched, exp_f)) / len(exp_f)) / peak
    output = {"curve_error": nrmse, "energy_error": None, "objective": nrmse, "coverage": 1.0,
              "curve_eligible": nrmse <= 0.2, "relaxed_steps": len(info.get("relaxed_steps", [])),
              "accepted_steps": info.get("steps_accepted"), "force_quantity": "base_shear" if pd_kind == "Shear provided" else "support_moment_over_L",
              "energy_definition": "sum absolute loop work between same-direction crossings of initial displacement; terminal open work excluded"}
    try:
        exp_energy, cycles, exp_open_work = cycle_energy(exp_u, exp_f)
        sim_energy, sim_cycles, sim_open_work = cycle_energy(exp_u, matched)
        if exp_energy <= 1e-9 or cycles != sim_cycles:
            raise ValueError("No positive corresponding closed-cycle energy")
        energy_error = abs(sim_energy - exp_energy) / exp_energy
        output.update(energy_error=energy_error, objective=max(nrmse, energy_error),
                      experiment_energy_J=exp_energy, model_energy_J=sim_energy, closed_cycles=cycles,
                      experiment_open_work_J=exp_open_work, model_open_work_J=sim_open_work)
    except ValueError as exc:
        output["energy_reason"] = str(exc)
    return output


def rank(metrics):
    """Eligible full-curve models rank first; energy informs choice within that set."""
    if not metrics or not metrics.get("complete") or metrics.get("curve_error") is None:
        return (2, float("inf"), float("inf"))
    curve = metrics["curve_error"]
    energy = metrics.get("energy_error")
    if curve <= 0.2:
        return (0, max(curve, energy) if energy is not None else curve, curve)
    return (1, curve, energy if energy is not None else float("inf"))
