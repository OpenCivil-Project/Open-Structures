"""Summarize existing PEER V2 records and plot saved force histories. No solver imports."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
V2_ROOT = HERE.parents[1] / "validation" / "peerV2"
ARCHIVED = V2_ROOT / "_archive_v2" / "campaign"
BASE = ARCHIVED if (ARCHIVED / "campaign_state.json").is_file() else V2_ROOT
FROZEN_METRICS = BASE / "_maintenance/frozen_runtime_20261125/repo/validation/peerV2/metrics.py"
TERMINAL = {"accepted", "rejected", "unsupported", "worker_failure", "preparation_failure"}


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def case_folder(record):
    # The stopped state retains historical absolute paths. Use the matching
    # specimen under the archive; the archived records themselves stay intact.
    saved = Path(record["folder"]) if record.get("folder") else Path(record["summary_path"]).parent
    return BASE / saved.name


def unsupported(reason):
    for token, label in (
        ("Source confinement ", "Tie layout / anchorage"),
        ("actuator-arm unit", "Axial-load rig / force reference"),
        ("unequal directional covers", "Unequal concrete covers"),
        ("Positive source splice", "Lap-splice mechanics"),
        ("Flexible base", "Flexible support"),
        ("count-inconsistent", "Source history count"),
    ):
        if token in reason:
            return label
    return "Other unsupported reason"


def usable(m):
    return (m.get("complete") is True and m.get("coverage") == 1 and
            m.get("energy_scorable") is True and not m.get("review_required") and
            not m.get("failed_steps") and all(m.get(k) is not None for k in ("curve_error", "energy_error")))


def support_reason(m):
    msg = m.get("reason") or ""
    if m.get("preflight_failed"):
        return "Failed before solve"
    if m.get("timed_out"):
        return "300-second limit"
    if m.get("failed_steps"):
        return "Solver stop " + str(m["failed_steps"][0].get("status"))
    if "without metrics" in msg:
        return "No metrics, exit " + str(m.get("worker_exit_code"))
    return msg


def quantify(state, module):
    names = {str(q["specimen_id"]): q["name"] for q in state["inventory"]}
    counts, details = Counter(), Counter()
    rows = []
    for sid, r in sorted(state["specimens"].items(), key=lambda pair: int(pair[0])):
        status = r["status"]
        if status not in TERMINAL:
            continue
        row = dict(specimen_id=sid, name=names[sid], campaign_status=status)
        if status == "unsupported":
            row.update(subgroup=unsupported(r["reason"]), recorded_reason=r["reason"])
            rows.append(row)
            continue
        if status not in ("accepted", "rejected"):
            row.update(subgroup=status, recorded_reason=r.get("reason", ""))
            rows.append(row)
            continue

        folder = case_folder(r)
        m = r["selected_metrics"] or {}
        trials = read(folder / "specimen_state.json")["trials"]
        audit = read(folder / "preparation_audit.json")
        missing = any("fu is missing" in w for w in
                      audit["current_section_preflight"].get("preflight_warnings", []))
        n_valid = sum(usable(t.get("metrics") or {}) for t in trials)
        n_pass = sum(usable(t.get("metrics") or {}) and
                     max(t["metrics"]["curve_error"], t["metrics"]["energy_error"]) <= .15 for t in trials)
        losses = Counter()
        for trial in trials:
            tm = trial.get("metrics") or {}
            is_env = trial["settings"]["concrete_law"] == "ConfinementEnvelope"
            if tm.get("analysis_attempted") and is_env:
                counts["attempted_envelope"] += 1
                counts["envelope_specimen_" + status] += 1
                counts["envelope_0xC0000409"] += tm.get("worker_exit_code") == 0xC0000409
            if tm.get("worker_exit_code") == 0xC0000409 and not is_env:
                counts["other_law_0xC0000409"] += 1
            if status == "rejected" and not n_valid:
                losses[support_reason(tm)] += 1
                if tm.get("preflight_failed"):
                    details["preflight: " + str(tm.get("reason"))] += 1
        if losses:
            details.update(losses)
        row.update(trials_with_usable_scores=n_valid, trials_meeting_both_limits=n_pass,
                   saved_trial_rows=len(trials), analyses_attempted=r.get("attempted_analyses"),
                   reported_missing_fu_fallback=missing)
        if not n_valid:
            row.update(subgroup="No complete scorable history", incomplete_trial_reasons=json.dumps(losses, sort_keys=True))
        elif usable(m):
            c, e = m["curve_error"], m["energy_error"]
            group = ("Meets both limits" if c <= .15 and e <= .15 else
                     "Both errors over 15%" if c > .15 and e > .15 else
                     "Curve error over 15% only" if c > .15 else "Energy error over 15% only")
            model = read(folder / "selected_model.mf")
            u, fh = module.reference_si(model)
            j = module.cycle_work(u, fh)["cycles"][-1]["end_index"]
            i = int(j)
            distances = [abs(v - w) for w, v in zip(u, u[1:])]
            represented = sum(distances[:i]) + ((j - i) * distances[i] if i < len(distances) else 0)
            row.update(subgroup=group, curve_pct=round(c*100, 4), energy_pct=round(e*100, 4),
                       total_loop_area_bias_pct=round(m["energy_signed_bias"]*100, 4),
                       cycles_scored=m["closed_cycles"], scored_displacement_travel_pct=round(100*represented/sum(distances), 4))
        else:
            row["subgroup"] = "Review selected score"
        rows.append(row)
    return rows, counts, details


def figure(state, module, outfile):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    from matplotlib.lines import Line2D
    from matplotlib.ticker import MaxNLocator

    cases = [
        (104, "U1  |  wide simulated loops"),
        (124, "AB4  |  one scored cycle"),
        (94, "No. 9  |  close to both limits"),
        (69, "B4  |  force error alone exceeds 15%"),
    ]
    blue, orange = "#145a86", "#c05a25"
    with plt.rc_context({"font.size": 9, "axes.spines.top": False, "axes.spines.right": False,
                         "font.family": "DejaVu Sans", "svg.fonttype": "none"}):
        fig, axes = plt.subplots(2, 2, figsize=(10, 7.9))
        fig.subplots_adjust(left=.091, right=.98, bottom=.105, top=.835, wspace=.28, hspace=.54)
        fig.text(.09, .958, "Where the selected models miss", fontsize=21, fontweight="bold", color="#192c3a")
        fig.text(.09, .922, "Measured horizontal force compared with the selected simulation along the same displacement history.",
                 fontsize=10, color="#364a53")
        fig.legend([Line2D([0], [0], color=blue, lw=2), Line2D([0], [0], color=orange, ls="--", lw=1.8)],
                   ["Experiment", "Selected simulation"], loc="upper right", bbox_to_anchor=(.987,.922),
                   frameon=False, ncol=2)
        for ax,(sid,title) in zip(axes.flat,cases):
            r = state["specimens"][str(sid)]
            folder = case_folder(r)
            model = read(folder / "selected_model.mf")
            hist = read(folder / "selected_model_Cyclic_results.json")["info"]["opensees_history"]
            u,f = module.reference_si(model)
            predicted = module.match_targets(u, hist["u_m"], hist["V_N"],
                                             tuple(module.campaign_metadata(model).get("initial_lateral_state", (0,0))))
            x = [1000*v for v in u]
            ax.grid(color="#dddeda", linewidth=.55)
            ax.axhline(0, color="#aab4b6", lw=.7); ax.axvline(0, color="#aab4b6", lw=.7)
            ax.plot(x, [v/1000 for v in f], color=blue, linewidth=1.1, alpha=.91)
            ax.plot(x, [v/1000 for v in predicted], color=orange, linewidth=.95, ls="--", alpha=.9)
            ax.set_title(f"#{sid}  {title}", loc="left", fontsize=11, fontweight="bold", pad=19, color="#192c3a")
            m = r["selected_metrics"]
            ax.text(0,1.022,f"Force error {100*m['curve_error']:.1f}%   ·   Energy error {100*m['energy_error']:.1f}%",
                    transform=ax.transAxes, color="#405763", fontsize=9)
            ax.set_xlabel("Displacement (mm)"); ax.set_ylabel("Horizontal force (kN)")
            ax.xaxis.set_major_locator(MaxNLocator(nbins=6)); ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
        fig.text(.09,.028, "Each panel uses its own axes. Force uses every measured sample; energy compares the areas of corresponding closed loops.",
                 fontsize=9, color="#364a53")
        fig.savefig(outfile, dpi=170, facecolor="white")
        plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE)
    dest = parser.parse_args().output
    dest.mkdir(exist_ok=True, parents=True)
    state = read(BASE / "campaign_state.json")  # one consistent atomic checkpoint
    spec = importlib.util.spec_from_file_location("frozen_peer_metrics", FROZEN_METRICS)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    rows, counts, details = quantify(state, module)
    fields = ("specimen_id","name","campaign_status","subgroup","curve_pct","energy_pct","total_loop_area_bias_pct",
              "cycles_scored","scored_displacement_travel_pct","trials_with_usable_scores","trials_meeting_both_limits",
              "saved_trial_rows","analyses_attempted","reported_missing_fu_fallback","incomplete_trial_reasons","recorded_reason")
    with (dest / "specimen_diagnoses.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields); writer.writeheader(); writer.writerows(rows)
    figure(state, module, dest / "selected_hysteresis.png")
    print("Snapshot:", datetime.fromisoformat(state["updated_utc"]).astimezone().isoformat(timespec="seconds"))
    print("Terminal records:", len(rows), " First outcomes:", dict(Counter(r["subgroup"] for r in rows)))
    print("Material outcomes:", dict(counts))
    print("Incomplete specimen diagnostics:", dict(details))


if __name__ == "__main__":
    main()
