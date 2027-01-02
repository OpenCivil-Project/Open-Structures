"""Chronological full-path force error and closed-cycle dissipated-energy error."""
import math


def match_targets(targets, sim_u, sim_f):
    """Follow targets in order; no sorting, cross-branch interpolation, or extrapolation."""
    if len(sim_u) != len(sim_f):
        raise ValueError("Simulation history length mismatch")
    u = [0.0] + list(sim_u)
    f = [0.0] + list(sim_f)
    index = 0
    previous = 0.0
    previous_force = 0.0
    output = []
    tolerance = 1e-10
    for target in targets:
        if abs(target - previous) <= tolerance:
            output.append(previous_force)
            previous = target
            continue
        direction = 1 if target > previous else -1
        found = False
        while index + 1 < len(u):
            next_index = index + 1
            a, b = u[index], u[next_index]
            if direction * (b - a) < -tolerance:
                raise ValueError("Simulation reversed before experimental target; incomplete path")
            if direction * (b - target) >= -tolerance:
                if abs(b - target) <= tolerance:
                    value = f[next_index]
                    index = next_index
                elif min(a, b) - tolerance <= target <= max(a, b) + tolerance and abs(b - a) > tolerance:
                    value = f[index] + (f[next_index] - f[index]) * (target - a) / (b - a)
                    # Keep the segment available for the next target on this branch.
                else:
                    raise ValueError("Target not bracketed within its chronological branch")
                output.append(value)
                previous_force = value
                found = True
                break
            index = next_index
        if not found:
            raise ValueError(f"Converged history ended before target {len(output)} of {len(targets)}")
        previous = target
    return output


def cycle_energy(u, force):
    """Sum absolute closed-loop work between same-direction crossings of initial u.

    Close only in displacement (the vertical closing segment contributes zero work).
    Exclude the terminal open fragment; it contains unseparated stored energy.
    """
    if len(u) != len(force) or len(u) < 3:
        raise ValueError("Insufficient chronological history")
    origin = u[0]
    sign = next((1 if u[i + 1] > u[i] else -1 for i in range(len(u) - 1) if abs(u[i + 1] - u[i]) > 1e-12), None)
    if sign is None:
        raise ValueError("No displacement excursions")
    crossings = [0.0]
    work = 0.0
    for i in range(len(u) - 1):
        a, b = u[i] - origin, u[i + 1] - origin
        delta = u[i + 1] - u[i]
        # Departure from a zero plateau is the crossing; the initial departure
        # is already represented by crossings[0].
        crossing = None
        if sign * delta > 1e-12:
            if sign * a < -1e-12 and sign * b >= -1e-12:
                fraction = -a / delta
                fc = force[i] + (force[i + 1] - force[i]) * fraction
                crossing = work + 0.5 * (force[i] + fc) * (origin - u[i])
            elif abs(a) <= 1e-12 and i > 0 and any(sign * (v - origin) < -1e-12 for v in u[max(0, i - 2):i]):
                crossing = work
        if crossing is not None and (not crossings or abs(crossing - crossings[-1]) > 1e-12):
            crossings.append(crossing)
        work += 0.5 * (force[i] + force[i + 1]) * delta
    if len(crossings) < 2:
        raise ValueError("No complete closed displacement cycle; dissipated energy unavailable")
    energies = [abs(b - a) for a, b in zip(crossings, crossings[1:])]
    return sum(energies), len(energies), work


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
        sim_f = [-base[4] / length for base in history.get("base_reaction", [])]
    else:
        raise ValueError("Unsupported/unspecified P-D observable: " + pd_kind)
    matched = match_targets(exp_u, sim_u, sim_f)
    peak = max(map(abs, exp_f))
    if peak <= 0 or not all(math.isfinite(v) for v in matched):
        raise ValueError("Zero experimental peak or nonfinite predicted force")
    nrmse = math.sqrt(sum((a - b) ** 2 for a, b in zip(matched, exp_f)) / len(exp_f)) / peak
    exp_energy, cycles, exp_open_work = cycle_energy(exp_u, exp_f)
    sim_energy, sim_cycles, sim_open_work = cycle_energy(exp_u, matched)
    if exp_energy <= 1e-9 or cycles != sim_cycles:
        raise ValueError("No positive corresponding closed-cycle energy")
    energy_error = abs(sim_energy - exp_energy) / exp_energy
    return {"curve_error": nrmse, "energy_error": energy_error, "objective": max(nrmse, energy_error), "experiment_energy_J": exp_energy, "model_energy_J": sim_energy, "closed_cycles": cycles, "experiment_open_work_J": exp_open_work, "model_open_work_J": sim_open_work, "coverage": 1.0, "relaxed_steps": len(info.get("relaxed_steps", [])), "accepted_steps": info.get("steps_accepted"), "force_quantity": "base_shear" if pd_kind == "Shear provided" else "base_moment_over_L"}
