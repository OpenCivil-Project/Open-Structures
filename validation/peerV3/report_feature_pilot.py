"""Rebuild the pilot tables and hysteresis figure from a finished run; no solver calls."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path

from validation.peerV3.metrics import compare, match_targets, reference_si


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def checked_history(path, metrics):
    model = read(path)
    x, y = reference_si(model)
    initial = tuple(model["peer_v3"]["initial_lateral_state"])
    info = read(path.with_name(metrics["results_file"]))["info"]
    h = info["opensees_history"]
    assert h["control_dof"] == 1 and not info.get("failed_steps")
    checked = compare(x, y, h["u_m"], h["V_N"], initial=initial)
    for key in ("curve_error", "energy_error"):
        assert math.isclose(checked[key], metrics[key], rel_tol=1e-10, abs_tol=1e-12), path
    assert checked["matched_points"] == metrics["matched_points"] == len(x)
    assert checked["closed_cycles"] == metrics["closed_cycles"]
    return x, y, match_targets(x, h["u_m"], h["V_N"], initial=initial)


def percent(value):
    return None if value is None else 100 * value


def summarize(run, out):
    finished, plan, progress = (read(run / name) for name in ("finished.json", "plan.json", "progress.json"))
    assert finished["campaign_state_unchanged"] and len(progress) == finished["trials"]
    out.mkdir(parents=True, exist_ok=True)
    trials, pairs, targets, loops = [], [], [], []
    charts = {}
    for sid in plan["ids"]:
        groups = plan["scheduled"][str(sid)]
        base = run / groups["default"][0]["model"]
        assert sha256(base) == plan["source_baselines"][str(sid)]["sha256"]
        ux, fy = reference_si(read(base))
        records, traces = {}, {}
        for recipe, configs in groups.items():
            for cfg in configs:
                path = run / cfg["model"]
                assert sha256(path) == cfg["sha256"]
                if cfg["model"] not in progress:  # unused fallback models were prepared, not run
                    continue
                log = progress[cfg["model"]]
                m = read(path.with_name(path.stem + "_metrics.json"))
                role = cfg["geometry"]
                assert m["outcome"] == log["outcome"] and m.get("curve_error") == log["force"] and m.get("energy_error") == log["energy"]
                records[recipe, role] = log
                stop = (m.get("failed_steps") or [{}])[0]
                event = (m.get("validity") or {}).get("first_exceedance") or {}
                trials.append(dict(specimen_id=sid, recipe=recipe, geometry=role,
                    concrete=cfg["settings"]["concrete_law"], steel=cfg["settings"]["steel_law"],
                    confinement=cfg["settings"]["confinement_model"], targets=len(ux),
                    matched=m.get("matched_points"), loops=m.get("closed_cycles"), outcome=m["outcome"],
                    band=log["band"], force_error_pct=percent(log["force"]), energy_error_pct=percent(log["energy"]),
                    wall_seconds=m["wall_seconds"], stop_target=stop.get("target_index"), stop_status=stop.get("status"),
                    reason=m.get("reason") or m.get("review_reason"), review_required=m.get("review_required"),
                    strain_event_step=event.get("step"), strain_event_law=event.get("law"),
                    strain_event_role=event.get("role"), strain_event_strain=event.get("strain"),
                    strain_event_limit=event.get("limit"), strain_event_meaning=event.get("meaning"),
                    width_cover_mm=cfg["covers_mm"][0], depth_cover_mm=cfg["covers_mm"][1],
                    core_width_mm=cfg["core_b_h_mm"][0], core_depth_mm=cfg["core_b_h_mm"][1],
                    bars=cfg["bars"], fibers=cfg["fibers"], rho_s=cfg["rho_s"],
                    confined_peak_MPa=cfg["confined_peak_MPa"], input=cfg["model"]))
                if log["band"] == "unscored":
                    continue
                assert m["complete"] and m["coverage"] == 1.0 and not m.get("review_required") and not m.get("failed_steps")
                x, y, pred = checked_history(path, m)
                assert (x, y) == (ux, fy)
                traces[recipe, role] = pred
                for index, (u, observed, modeled) in enumerate(zip(x, y, pred), 1):
                    targets.append(dict(specimen_id=sid, recipe=recipe, geometry=role, target=index,
                                        displacement_mm=u*1000, measured_FH_kN=observed/1000, modeled_FH_kN=modeled/1000))
                for cycle in m["cycle_errors"]:
                    loops.append(dict(specimen_id=sid, recipe=recipe, geometry=role, cycle=cycle["cycle"],
                                      measured_area_J=cycle["experiment_area_J"], modeled_area_J=cycle["model_area_J"],
                                      modeled_minus_measured_J=cycle["area_difference_J"]))
        primary = groups["fixed"]
        use_fallback = len(primary) > 1 and any(records["fixed", c["geometry"]]["band"] == "unscored" for c in primary)
        assert (("fallback", "source") in records) == use_fallback
        recipe = "fallback" if use_fallback else "fixed"
        source = records[recipe, "source"]
        alt = primary[1]["geometry"] if len(primary) > 1 else None
        control = records[recipe, alt] if alt else {}
        both = bool(alt and (recipe, "source") in traces and (recipe, alt) in traces)
        pairs.append(dict(specimen_id=sid, material_recipe=recipe, concrete=groups[recipe][0]["settings"]["concrete_law"],
            source_band=source["band"], source_outcome=source["outcome"], control=alt, control_outcome=control.get("outcome"),
            comparable=both if alt else None, source_force_pct=percent(source["force"]), control_force_pct=percent(control.get("force")),
            source_minus_control_force_pp=100*(source["force"]-control["force"]) if both else None,
            source_energy_pct=percent(source["energy"]), control_energy_pct=percent(control.get("energy")),
            source_minus_control_energy_pp=100*(source["energy"]-control["energy"]) if both else None))
        charts[sid] = (ux, fy, traces.get((recipe,"source")), traces.get((recipe,alt)), pairs[-1])
    assert len(trials) == finished["trials"]
    write_csv(out / "trials.csv", trials)
    write_csv(out / "comparisons.csv", pairs)
    write_csv(out / "target_histories.csv", targets)
    write_csv(out / "closed_cycles.csv", loops)
    plot(charts, out)
    plot_sections(run, out, plan)


def plot(charts, out):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    from matplotlib.ticker import MaxNLocator

    names = {3:"Gill No. 3",18:"Tanaka Unit 1",22:"Tanaka Unit 5",24:"Tanaka Unit 7",
             175:"Matamoros C10-05N",181:"Matamoros C5-00N"}
    order = (18, 22, 24, 3, 175, 181)
    assert set(charts) == set(order)
    ink, blue, copper = "#202b32", "#0076a6", "#ae511d"
    fig, axes = plt.subplots(2, 3, figsize=(13.5, 8.3))
    fig.subplots_adjust(left=.075, right=.986, top=.775, bottom=.125, wspace=.25, hspace=.66)
    fig.text(.075, .956, "PEER V3  |  Measured and modeled column response", fontsize=19, weight="bold", color=ink)
    fig.text(.075, .911, "Forces at the original displacement targets, in loading order. Each panel uses its own scale.", fontsize=11, color=ink)
    keys = [Line2D([],[],color=ink,lw=1.4),Line2D([],[],color=blue,lw=1.5),Line2D([],[],color=copper,lw=1.3,ls="--")]
    fig.legend(keys, ["PEER experiment","Documented geometry","Diagnostic control"], loc="upper left",
               bbox_to_anchor=(.07,.891), ncol=3, frameon=False, fontsize=10)
    for i, (sid, ax) in enumerate(zip(order, axes.flat)):
        u, obs, src, ctl, row = charts[sid]
        xx = [v * 1000 for v in u]
        ax.axhline(0, color="#c2c8ca", lw=.65, zorder=0)
        ax.axvline(0, color="#c2c8ca", lw=.65, zorder=0)
        ax.plot(xx, [v / 1000 for v in obs], color=ink, lw=1.0, alpha=.9)
        if ctl is not None:
            ax.plot(xx, [v / 1000 for v in ctl], color=copper, lw=.85, ls="--", alpha=.83)
        if src is not None:
            ax.plot(xx, [v / 1000 for v in src], color=blue, lw=.9, alpha=.88)
        ax.text(0, 1.15, f"#{sid}   {names[sid]}", transform=ax.transAxes, color=ink, weight="bold", fontsize=12)
        if src is not None:
            scores = f'force {row["source_force_pct"]:.1f}%   energy {row["source_energy_pct"]:.1f}%'
        else:
            scores = "documented model unscored"
        ax.text(0, 1.045, f'{row["concrete"]}   |   {scores}', transform=ax.transAxes, color=ink, fontsize=9.0)
        if i % 3 == 0:
            ax.set_ylabel("Horizontal force, FH (kN)")
        if i >= 3:
            ax.set_xlabel("Lateral displacement (mm)")
        ax.xaxis.set_major_locator(MaxNLocator(nbins=5))
        ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
        ax.tick_params(labelsize=8.5)
        ax.spines[["top","right"]].set_visible(False)
        for edge in ("bottom","left"):
            ax.spines[edge].set_color("#879195")
    fig.text(.075,.039,"Tanaka control: perimeter hoop only. Matamoros control: width cover in both directions. Gill is a repeatability control. Only complete, scorable curves are drawn.",fontsize=9,color=ink)
    fig.savefig(out / "hysteresis.png", dpi=185, facecolor="white")
    fig.savefig(out / "hysteresis.pdf", facecolor="white")
    plt.close(fig)


def plot_sections(run, out, plan):
    """Draw the actual section-preview coordinates, in millimetres."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Circle, Polygon
    from core.opensees_port.os_fiber_mesh import element_local_axes
    from core.opensees_port.os_nonlinear import NonlinearSectionBuilder

    fig, axes = plt.subplots(2, 2, figsize=(8, 7.8))
    fig.subplots_adjust(left=.10, right=.97, top=.82, bottom=.10, wspace=.34, hspace=.45)
    fig.text(.10,.952,"What changed in the section",fontsize=19,weight="bold",color="#202b32")
    fig.text(.10,.913,"Coordinates from the OpenSees section preview. Both panels in each row use the same scale.",fontsize=9)
    for i, sid in enumerate((18, 175)):
        for j, cfg in enumerate(plan["scheduled"][str(sid)]["fixed"]):
            model = read(run / cfg["model"])
            sec, cyc = model["sections"][0], model["load_cases"][-1]["opensees"]
            builder = NonlinearSectionBuilder(model, fiber_mesh_mode=cyc["fiber_mesh_mode"], fiber_size_ratio=cyc["fiber_size_ratio"])
            geom = builder.preview_section(sec["name"], local_axes=element_local_axes((0,0,0),(0,0,1)))["reinforcement_geometry"]
            ax = axes[i,j]
            def mm(coords):
                return [(x*1000,y*1000) for x,y in coords]
            ax.add_patch(Polygon(mm(geom["outline"]),closed=True,ec="#68777b",fc="#f4f5f4",lw=1.1))
            for path in geom["ties"]["paths"]:
                ax.plot(*zip(*mm(path)), color="#0076a6", lw=1.6)
            for line in geom["ties"]["segments"]:
                ax.plot(*zip(*mm(line)), color="#ae511d", lw=1.8)
            for x,y,diam in geom["rebars"]:
                ax.add_patch(Circle((x*1000,y*1000),diam*500,fc="#243641",ec="white",lw=.5,zorder=3))
            title = ("Documented geometry" if j==0 else "Diagnostic control")
            sub = (("perimeter + two open shanks" if j==0 else "perimeter only") if sid==18 else
                   "covers "+" / ".join(f"{v:g}" for v in cfg["covers_mm"])+" mm")
            ax.set_title(f"#{sid}   {title}\n{sub}", fontsize=10,loc="left")
            half = max(sec["b"],sec["h"])*540
            ax.set(xlim=(-half,half),ylim=(-half,half),aspect="equal")
            ax.tick_params(labelsize=8)
            if j==0:
                ax.set_ylabel("Local 3 (mm)",fontsize=9)
            if i==1:
                ax.set_xlabel("Local 2 (mm)",fontsize=9)
            ax.spines[["top","right"]].set_visible(False)
    fig.text(.10,.027,"Blue: perimeter tie centreline. Orange: open shanks. Dots: longitudinal bars. Unmeasured hook returns are not drawn.",fontsize=8.5)
    fig.savefig(out / "sections.pdf", facecolor="white")
    fig.savefig(out / "sections.png", dpi=170, facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path)
    opts = parser.parse_args()
    summarize(opts.run.resolve(), opts.output.resolve())
