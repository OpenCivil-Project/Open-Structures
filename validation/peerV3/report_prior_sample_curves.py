"""Read saved V1 histories after the six V3 searches; never dispatch an analysis."""
import csv
import math
from pathlib import Path

from validation.peerV3.metrics import compare, match_targets, reference_si
from validation.peerV3.report_six_specimen_sweep import DEST, OUTPUT, SHORT, read, style, write_csv
from validation.peerV3.runtime import ROOT, digest


def table(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def run():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    old_state = ROOT / "validation/peerV2/_archive_v2/campaign/campaign_state.json"
    provenance = read(old_state)["scheduling"]
    register = ROOT / provenance["source_path"]
    assert digest(register) == provenance["source_sha256"]
    kept = {int(r["id"]): r for r in table(register) if r["status"] == "kept" and r["engine"] == "opensees"}
    current = {int(r["id"]): r for r in table(OUTPUT / "specimens.csv")}
    current_curves = table(OUTPUT / "selected_histories.csv")
    rows, traces = [], {}
    for sid, new in current.items():
        record = kept.get(sid)
        row = dict(id=sid, specimen=SHORT[sid], v1_kept=bool(record), v1_force_pct=None,
                   v1_original_energy_pct=None, v1_energy_under_v3_metric_pct=None,
                   v3_force_pct=new["force_pct"], v3_energy_pct=new["energy_pct"],
                   v1_matched_targets=None, v1_closed_cycles=None, v1_tie_layout=None,
                   v1_transverse_ratio_multiplier=None, v1_shear_spring_setting=None, v1_integration=None)
        rows.append(row)
        if not record:
            continue
        old = read(ROOT / record["selected_model_path"])
        params = old["peer_validation"]["trial_parameters"]
        new_model = read(DEST / f"{sid:03d}" / "selected_model.mf")
        u, obs = reference_si(new_model)
        assert (old["reference_curves"][0]["x"], old["reference_curves"][0]["y"]) == (u, obs)
        trace = table(ROOT / record["curve_path"])
        old_u = [float(t["u_m"]) for t in trace]
        old_f = [float(t["comparison_force_N"]) for t in trace]
        assert old_f == [float(t["base_shear_N"]) for t in trace]
        initial = tuple(new_model["peer_v3"]["initial_lateral_state"])
        m = compare(u, obs, old_u, old_f, initial=initial)
        assert m["matched_points"] == len(u) and m["energy_scorable"]
        assert math.isclose(100*m["curve_error"], float(record["curve_percent"]), abs_tol=1e-7)
        assert math.isclose(100*m["legacy_energy_error"], float(record["energy_percent"]), abs_tol=1e-7)
        row.update(v1_force_pct=100*m["curve_error"], v1_original_energy_pct=float(record["energy_percent"]),
                   v1_energy_under_v3_metric_pct=100*m["energy_error"], v1_matched_targets=m["matched_points"],
                   v1_closed_cycles=m["closed_cycles"], v1_tie_layout=old["sections"][0]["reinforcement"]["tie_layout"],
                   v1_transverse_ratio_multiplier=params["rho_s_scale"], v1_shear_spring_setting=params["shear_spring"],
                   v1_integration=params["integration"])
        new_trace = [t for t in current_curves if int(t["id"]) == sid]
        x = [v*1000 for v in u]; y = [v/1000 for v in obs]
        assert x == [float(t["displacement_mm"]) for t in new_trace] and y == [float(t["experiment_FH_kN"]) for t in new_trace]
        traces[sid] = (x, y, [v/1000 for v in match_targets(u, old_u, old_f, initial=initial)],
                       [float(t["selected_FH_kN"]) for t in new_trace])
    write_csv(OUTPUT / "v1_saved_histories_comparison.csv", rows)
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.7), sharey=True)
    fig.subplots_adjust(left=.09, right=.98, top=.79, bottom=.18, wspace=.13)
    fig.suptitle("Tanaka and Park  |  Same experiment, two saved models", x=.09, ha="left", weight="bold", fontsize=15)
    for ax, sid in zip(axes, (22, 24)):
        x, y, a, b = traces[sid]
        style(ax)
        ax.plot(x, a, color="#af5d18", lw=1, label="V1 retained")
        ax.plot(x, b, color="#0879a0", lw=1, label="V3 selected")
        ax.plot(x, y, color="#222c31", lw=1, alpha=.9, label="Experiment")
        ax.set_title(f"PEER #{sid} · {SHORT[sid]}", loc="left"); ax.set_xlabel("Displacement (mm)")
    axes[0].set_ylabel("Horizontal force (kN)")
    axes[1].legend(loc="upper left", fontsize=8, framealpha=.95)
    fig.text(.09,.025,"Saved simulations evaluated at every measured target in loading order. Both versions were fitted to these experiments.",fontsize=9)
    fig.savefig(OUTPUT / "v1_v3_tanaka.pdf"); plt.close(fig)


if __name__ == "__main__":
    run()
