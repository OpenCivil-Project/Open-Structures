"""OpenSees direct integration. All reported member forces are live element responses."""
import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np
import openseespy.opensees as ops

from core.opensees_port.OS_OP import OpenCivilToOpenSees, build_nonlinear_domain, run_static_preloads
from core.opensees_port.os_case_scope import time_history_subtype
from core.opensees_port.os_dynamic_equilibrium import DynamicBalance
from core.opensees_port import os_force_recovery as forces
from core.opensees_port.os_story_shear import StoryAggregator
from core.opensees_port.os_th_input import (
    apply_masses, damping, estimate_undamaged_periods, excitation, resolved_mass_source_name,
)

COMPONENTS = ("Fx","Fy","Fz","Mx","My","Mz")
DIAGRAM = ("P","T","V2","V3","M2","M3")


def as_nodes(ids, values):
    return {str(n): v.tolist() for n,v in zip(ids, values)}


def setup_system():
    ops.wipeAnalysis()
    ops.constraints("Transformation")
    ops.numberer("RCM")
    ops.system("BandGeneral")


class DriftChecks:
    def __init__(self, conv, case):
        from core.opensees_port.os_drift_events import DriftEventMonitor
        nl = case.get("nl_params") or {}
        self.node = nl.get("disp_control_node_id")
        self.dof = conv._dof_index(nl.get("disp_control_dof", "U1"))
        if self.node is not None:
            self.node = int(self.node)
            if self.node not in conv.nodes:
                raise ValueError(f"Unknown monitored joint: {self.node}")
        self.monitor = (DriftEventMonitor(conv, ops, self.node, self.dof)
                        if self.node is not None and self.dof <= 3 else None)
        self.limit = case.get("th_collapse_drift_limit")
        self.pairs = []
        self.roof = None
        self.max_drift = 0.
        self.times = []
        if self.limit is not None:
            if not math.isfinite(self.limit) or self.limit <= 0:
                raise ValueError("Collapse drift limit must be a positive drift ratio.")
            for el in conv.elements.values():
                i,j = el["n1_id"],el["n2_id"]
                h = abs(conv.nodes[j]["z"]-conv.nodes[i]["z"])
                if h > 1e-8:
                    self.pairs.append((i,j,h))
            if self.node is not None and self.dof <= 2:
                roof = conv.nodes[self.node]
                anchors = {n for n, nd in conv.nodes.items() if nd["restraints"][self.dof-1]}
                anchors.update(s["id"] for s in conv.spring_nodes_static if s["K"][self.dof-1,self.dof-1] > 0)
                below = [n for n in anchors if roof["z"] - conv.nodes[n]["z"] > 1.e-8]
                if below:
                    base = min(below, key=lambda n: (conv.nodes[n]["z"],
                               (conv.nodes[n]["x"]-roof["x"])**2+(conv.nodes[n]["y"]-roof["y"])**2))
                    self.roof = (base, roof["z"] - conv.nodes[base]["z"])
            if not self.pairs and not self.roof:
                raise ValueError("Collapse drift monitoring needs joints at different story elevations.")

    def capture(self, rec):
        self.times.append(rec.row["time"])
        if self.monitor:
            self.monitor.capture(rec.step,ops.nodeDisp(self.node,self.dof),rec.row["base_reaction_history"])
        u = rec.state["displacements"]
        if self.limit is None:
            return False
        ratio = max((max(abs(u[str(i)][d]-u[str(j)][d]) for d in (0,1))/h for i,j,h in self.pairs), default=0.)
        if self.roof:
            base, height = self.roof
            d = self.dof - 1
            ratio = max(ratio, abs(u[str(self.node)][d]-u[str(base)][d])/height)
        self.max_drift = max(self.max_drift, ratio)
        return ratio >= self.limit

    def finish(self, info):
        info.update(disp_control_node_id=self.node, disp_control_dof=("U1","U2","U3","R1","R2","R3")[self.dof-1],
                    accepted_times=self.times)
        if self.limit is not None:
            info.update(collapse_drift_limit=self.limit, max_drift_ratio=self.max_drift)
        if self.monitor:
            drift = self.monitor.drift_record()
            if drift is not None:
                drift["time_s"] = [self.times[k] for k in drift["steps"]]
            events = self.monitor.event_list()
            for event in events:
                event["time_s"] = self.times[event["step"]]
            info.update(opensees_drift_history=drift,opensees_damage_events=events)


class Recorder:
    def __init__(self, conv, balance, motions, duration, case, count):
        self.conv, self.balance, self.motions, self.duration = conv, balance, motions, duration
        self.nodes = [balance.tags[i] for i in balance.physical]
        self.history = defaultdict(list)
        self.bounds, self.frame_bounds = {}, {}
        self.states, self.step, self.row = [], -1, {}
        self.stride = int(case.get("th_output_stride", 1))
        if self.stride < 1:
            raise ValueError("Time series output stride must be at least one.")
        nl = case.get("nl_params") or {}
        cap = int(nl.get("max_saved_states", 100))
        self.multiple = nl.get("results_saved") == "Multiple States"
        self.cap = cap if self.multiple else 1
        self.snap_stride = max(1, math.ceil(count / max(1,cap-1))) if cap > 0 else 1
        self.hinges = None
        self.stories = StoryAggregator(conv, self.nodes)
        self.last_saved_step = self.last_snapshot = None

    def envelope(self, name, arr):
        if name not in self.bounds:
            self.bounds[name] = [arr.copy(), arr.copy()]
        else:
            low, high = self.bounds[name]
            np.minimum(low,arr,out=low)
            np.maximum(high,arr,out=high)

    def sample(self):
        self.step += 1
        t = ops.getTime()
        ag,vg,ug = np.zeros(6),np.zeros(6),np.zeros(6)
        for m in self.motions:
            ag[m.dof-1],vg[m.dof-1] = m.at(t)
            ug[m.dof-1] = m.ground_displacement(t)
        force_ground = ag
        if self.balance.alpha != 1. and self.row:
            previous = self.row["time"]
            force_time = previous + self.balance.alpha*(t-previous)
            force_ground = np.zeros(6)
            for m in self.motions:
                force_ground[m.dof-1] = m.at(force_time)[0]
        u,v,a,reactions,base,base_damp,total,energy = self.balance.capture(ag, force_ground)
        self.supports = list(reactions)
        r = np.array(list(reactions.values())).reshape(-1,6)
        for name,arr in (("displacements",u),("velocities_rel",v),("accelerations_rel",a),
                         ("velocities",v+vg),("accelerations",a+ag),("reactions",r),("base_reaction",base)):
            self.envelope(name,arr)
        member = forces.capture_member_forces(self.conv,ops)
        self.row = dict(time=t,base_reaction_history=base,base_damping_history=base_damp,
                        base_dynamic_history=total,ground_acceleration=ag,ground_velocity=vg,ground_displacement=ug,**energy)
        if self.stories.active:
            self.row.update(self.stories.compute(ops, u))
        for key,ids,values in (("node_",self.nodes,u),("vel_node_",self.nodes,v),("acc_node_",self.nodes,a),
                               ("reac_node_",self.supports,r)):
            self.row.update({key+str(n): vals for n,vals in zip(ids,values)})
        for eid,record in member.items():
            for segment in record["segments"]:
                if segment["tag"] in getattr(self.conv, "th_geometric_elements", ()):
                    segment["kind"] = "forceBeamColumn (elastic section)"
            self.row["force_elem_"+eid] = np.asarray(record["end_forces"])
            # Envelopes must be taken after recovering diagrams: extrema at the
            # two ends can occur at different instants. Keep both sides of split nodes.
            diagram = forces.recover_member_forces(record)
            values = np.column_stack([diagram[k] for k in DIAGRAM])
            ends = self.row["force_elem_"+eid]
            if eid not in self.frame_bounds:
                self.frame_bounds[eid] = (diagram["stations"],diagram["L_clear"],values.copy(),values.copy(),
                                          ends.copy(),ends.copy())
            _,_,lo,hi,elo,ehi = self.frame_bounds[eid]
            np.minimum(lo,values,out=lo); np.maximum(hi,values,out=hi)
            np.minimum(elo,ends,out=elo); np.maximum(ehi,ends,out=ehi)
        self.state = dict(step=self.step,step_frac=t/self.duration,time_s=t,displacements=as_nodes(self.nodes,u),
                          reactions=as_nodes(self.supports,r),base_reaction=dict(zip(COMPONENTS,base.tolist())),
                          opensees_forces=member,hinge_states={})
        if self.multiple and self.cap != 1 and self.step % self.snap_stride == 0:
            self.snapshot()
        if self.hinges:
            self.hinges.capture_light(self.step)
        if self.step % self.stride == 0:
            self.save_row()

    def save_row(self):
        if self.last_saved_step != self.step:
            for key,value in self.row.items():
                self.history[key].append(value)
            self.last_saved_step = self.step

    def snapshot(self):
        if self.last_snapshot != self.step:
            if self.hinges:
                self.state["hinge_states"] = self.hinges.capture(self.step)
            self.states.append(self.state)
            self.last_snapshot = self.step

    def write(self, path, info, outcome):
        self.save_row()
        self.snapshot()
        if 0 < self.cap < len(self.states):
            ids = np.linspace(0,len(self.states)-1,self.cap).round().astype(int) if self.cap>1 else [-1]
            self.states = [self.states[i] for i in ids]
        history = path.with_name(path.stem.removesuffix("_results") + "_OSTH_history.npz")
        np.savez_compressed(history, **self.history)
        info.update(analysis_outcome=outcome,n_steps=len(self.history["time"]),steps_accepted=self.step,
                    stopped_time_s=self.row["time"],opensees_dynamic_equilibrium=self.balance.report)
        if self.stories.active:
            info["stories"] = self.stories.metadata()
        accel = np.array(self.history["ground_acceleration"])
        result = dict(status="SUCCESS" if outcome=="complete" else "INCOMPLETE", info=info,
                      history_path=str(history.resolve()),restrained_nodes=list(map(str,self.supports)),
                      accel_history={"XYZ"[m.dof-1]:accel[:,m.dof-1].tolist() for m in self.motions},
                      saved_states=self.states,**self.state)
        if self.stories.active:
            result.update(self.stories.envelopes())
        for name,(low,high) in self.bounds.items():
            for ext,val in (("min",low),("max",high),("abs",np.maximum(-low,high))):
                result[name+"_"+ext] = (dict(zip(COMPONENTS,val.tolist())) if name=="base_reaction"
                                       else as_nodes(self.supports if name=="reactions" else self.nodes,val))
        for ext in ("min","max","abs"):
            records = {}
            for eid,(x,length,lo,hi,elo,ehi) in self.frame_bounds.items():
                v,e = {"min":(lo,elo),"max":(hi,ehi),"abs":(np.maximum(-lo,hi),np.maximum(-elo,ehi))}[ext]
                records[eid] = dict(stations=x.tolist(),L_clear=length,end_forces=e.tolist(),
                                    **{k:y.tolist() for k,y in zip(DIAGRAM,v.T)})
            result["opensees_forces_"+ext] = records
        with path.open("w",encoding="utf8") as f:
            json.dump(result,f,allow_nan=False,separators=(",",":"))


def _configure_transient_step(conv, case, case_name, linear):
    blk = {**conv.NL_DEFAULT_BLOCK, **(case.get("opensees") or {})}
    ops.test(blk["test_type"], float(blk["tolerance"]), int(blk["max_iter"]))
    conv._primary_alg = "Linear" if linear and conv._transf_kind == "Linear" else blk["algorithm"]
    conv._test = (blk["test_type"], float(blk["tolerance"]), int(blk["max_iter"]))
    conv._relax_on = blk.get("relax_on_fail", True)
    conv._relax_ceil = float(blk.get("relax_ceiling", 1e-5))
    conv.active_case, conv._relaxed, conv.recovery = case_name, [], []
    conv._perf = dict(analyze_n=0, analyze_s=0.0, fail_n=0)
    ops.algorithm(conv._primary_alg)
    method = case.get("th_integrator", "Newmark")
    if method == "Newmark":
        gamma, beta = float(case.get("th_gamma", 0.5)), float(case.get("th_beta", 0.25))
        if not all(math.isfinite(x) and x > 0 for x in (gamma, beta)):
            raise ValueError("Newmark gamma and beta must be positive and finite.")
        ops.integrator(method, gamma, beta)
    elif method == "HHT":
        alpha = float(case.get("th_alpha", 0.9))
        if not 2 / 3 <= alpha <= 1:
            raise ValueError("OpenSees HHT alpha must be between 2/3 and 1.")
        ops.integrator(method, alpha)
    else:
        raise ValueError("Unknown transient integrator: " + str(method))
    ops.analysis("Transient")
    return method, (float(case.get("th_alpha", 0.9)) if method == "HHT" else None)


def _needs_auto_periods(case):
    if case.get("th_damping_mode", "Rayleigh") != "Rayleigh":
        return False
    if case.get("th_rayleigh_override", False):
        return False
    zeta = float(case.get("th_zeta", 0.05))
    if not zeta:
        return False
    def _p(key):
        val = case.get(key)
        return 0.0 if val in (None, "Auto", "") else float(val)
    return not _p("th_t1") or not _p("th_t2")


class _Cancelled(Exception):
    pass


def _run_settle_buffer(conv, case_name, settle_s, dt, progress, *, cancel_check=None):
    if settle_s <= 0.0:
        return "complete", None
    count = max(1, math.ceil(settle_s / dt - 1e-12))
    progress(f"Case '{case_name}': settling zero-accel buffer ({settle_s:.3g} s)...", 0)

    def analyze(size):
        if cancel_check and cancel_check():
            raise _Cancelled()
        return ops.analyze(1, size)

    def noop_accept(_size):
        return 0

    for k in range(1, count + 1):
        if cancel_check and cancel_check():
            return "cancelled", None
        target = min(k * dt, settle_s)
        size = dt if k < count else max(1e-12, settle_s - (k - 1) * dt)
        try:
            conv._cur_cmd = ops.getTime() + size
            status = conv._robust_step(lambda _: None, size, noop_accept, analyze_step=analyze)
        except _Cancelled:
            return "cancelled", None
        if status:
            return "incomplete", dict(
                case=case_name,
                phase="settle_buffer",
                target_time_s=target,
                status=int(status),
            )
    return "complete", None


def _run_silent_transient(conv, case, case_name, motions, dt, duration, progress, *, cancel_check=None):
    count = max(1, math.ceil(duration / dt - 1e-12))
    limit = case.get("th_collapse_drift_limit")
    pairs = []
    if limit is not None:
        if not math.isfinite(limit) or limit <= 0:
            raise ValueError("Collapse drift limit must be a positive drift ratio.")
        for el in conv.elements.values():
            ni, nj = el["n1_id"], el["n2_id"]
            h = abs(conv.nodes[nj]["z"] - conv.nodes[ni]["z"])
            if h > 1e-8:
                pairs.append((ni, nj, h))

    def _over_limit():
        if limit is None or not pairs:
            return False
        for ni, nj, h in pairs:
            ui = ops.nodeDisp(ni)
            uj = ops.nodeDisp(nj)
            if max(abs(ui[0] - uj[0]), abs(ui[1] - uj[1])) / h >= limit:
                return True
        return False

    if _over_limit():
        return "collapse_limit_reached", None

    outcome = "complete"

    def accepted(_size):
        nonlocal outcome
        if _over_limit():
            outcome = "collapse_limit_reached"
            return -1
        return 0

    def analyze(size):
        if cancel_check and cancel_check():
            raise _Cancelled()
        return ops.analyze(1, size)

    failed = None
    for k in range(1, count + 1):
        if outcome != "complete":
            break
        if cancel_check and cancel_check():
            outcome = "cancelled"
            break
        target = min(k * dt, duration)
        size = target - ops.getTime()
        try:
            conv._cur_cmd = target
            status = conv._robust_step(lambda _: None, size, accepted, analyze_step=analyze)
        except _Cancelled:
            outcome = "cancelled"
            break
        if status:
            if outcome == "complete":
                outcome = "incomplete"
                failed = dict(case=case_name, target_time_s=target, time_s=ops.getTime(), status=int(status))
            break
        pct = min(100, round(100 * target / duration))
        progress(f"Case '{case_name}' (chained preload): t = {target:.2f} / {duration:.2f} s ({pct}%)", pct)
    return outcome, failed


def run_opensees_time_history_chain(oc_data, output_paths_by_case, terminal_case_name,
                                    progress_callback=None, *, cancel_check=None):
    """Run an OpenSees Time History case (and any chained predecessors) in a single domain."""
    output_map = {name: Path(p) for name, p in output_paths_by_case.items() if p is not None}
    progress = progress_callback or (lambda message, percent: None)
    lcs = {c["name"]: c for c in oc_data.get("load_cases", [])}
    terminal_case = lcs.get(terminal_case_name, {})
    subtype = time_history_subtype(terminal_case) if terminal_case else "Nonlinear"
    written = set()
    outcomes = {}

    def _write_invalid(cname, err_msg):
        out_p = output_map.get(cname)
        if out_p is None or cname in written:
            return
        cobj = lcs.get(cname, {})
        c_info = dict(
            engine="opensees",
            type="Time History",
            case_name=cname,
            th_subtype=time_history_subtype(cobj) if cobj else subtype,
            analysis_outcome="invalid",
            warnings=[str(err_msg)],
        )
        out_p.write_text(json.dumps(dict(status="INVALID", info=c_info, error=str(err_msg))), encoding="utf8")
        written.add(cname)

    try:
        np_sec_names = {s.get("name") for s in oc_data.get("sections", []) if s.get("type") == "nonprismatic"}
        if np_sec_names and any(el.get("sec_name") in np_sec_names for el in oc_data.get("elements", [])):
            try:
                from error_definitions import SolverException
            except ImportError:
                from core.solver.linear_static.error_definitions import SolverException
            raise SolverException(
                "E209",
                "OpenSees Time History analysis does not support nonprismatic frame elements.",
            )
        if terminal_case.get("type") != "Time History" or subtype not in ("Linear", "Nonlinear"):
            raise ValueError("Expected a Linear or Nonlinear OpenSees Time History case.")
        linear = subtype == "Linear"

        if linear:
            th_chain = [terminal_case_name]
            static_chain = []
            motions, dt, duration = excitation(oc_data, terminal_case)
            count = max(1, math.ceil(duration / dt - 1e-12))
            progress("Building OpenSees model and assembling mass...", 2)
            conv = OpenCivilToOpenSees(oc_data)
            conv.load_cases[terminal_case_name] = dict(terminal_case, loads=[], continue_from_case=None, nl_params={})
            conv._transf_kind = {"None": "Linear", "P-Delta": "PDelta", "Large Displacements": "Corotational"}[
                terminal_case.get("geom_nonlin", "None")
            ]
            conv.build_model(terminal_case_name)
            pre_excitations = {terminal_case_name: (motions, dt, duration, count)}
            preload = {"verified_cases": [], "equilibrium": None, "failed": None}
        else:
            progress("Building OpenSees model and resolving case chain...", 2)
            conv, static_chain, _ = build_nonlinear_domain(
                oc_data, terminal_case_name, progress, for_transient=True
            )
            th_chain = list(getattr(conv, "th_chain", [terminal_case_name]))
            pre_excitations = {}
            chain_mass_source = None
            for cname in th_chain:
                cobj = lcs[cname]
                motions, dt, duration = excitation(oc_data, cobj)
                count = max(1, math.ceil(duration / dt - 1e-12))
                settle_s = float(cobj.get("th_settle_buffer_s") or 0.0)
                if not math.isfinite(settle_s) or settle_s < 0.0:
                    raise ValueError(f"Case '{cname}': th_settle_buffer_s must be finite and nonnegative.")
                ms_name = resolved_mass_source_name(oc_data, cobj)
                if chain_mass_source is None:
                    chain_mass_source = ms_name
                elif ms_name != chain_mass_source:
                    raise ValueError(
                        f"Chained Time History cases must share the same mass source "
                        f"('{chain_mass_source}' vs '{ms_name}' on '{cname}')."
                    )
                pre_excitations[cname] = (motions, dt, duration, count)
            preload = run_static_preloads(conv, static_chain, progress)
            if preload["failed"]:
                raise ValueError(f"Static preload failed: {preload['failed']}")

        if conv.unsupported:
            raise ValueError("; ".join(conv.unsupported))

        first_case = lcs[th_chain[0]]
        anchor_path = output_map.get(th_chain[0]) or output_map[terminal_case_name]
        masses, source = apply_masses(oc_data, first_case, anchor_path)
        setup_system()

        undamaged_periods = None
        if not linear and len(th_chain) > 1 and any(_needs_auto_periods(lcs[c]) for c in th_chain):
            undamaged_periods = estimate_undamaged_periods(conv, masses, n_modes=3)

        next_motion_tag = max(ops.getPatterns(), default=0) + 100

        for idx, cname in enumerate(th_chain):
            cur_case = lcs[cname]
            out_path = output_map.get(cname)
            motions, dt, duration, count = pre_excitations[cname]
            settle_s = float(cur_case.get("th_settle_buffer_s") or 0.0) if (not linear and idx > 0) else 0.0

            if idx > 0:
                ops.rayleigh(0.0, 0.0, 0.0, 0.0)
                setup_system()

            config, modal = damping(
                conv,
                cur_case,
                masses,
                linear,
                cached_periods=undamaged_periods,
                region_base_tag=2 * idx + 1,
            )
            method, hht_alpha = _configure_transient_step(conv, cur_case, cname, linear)

            if idx > 0 and settle_s > 0.0:
                settle_outcome, settle_fail = _run_settle_buffer(
                    conv, cname, settle_s, dt, progress, cancel_check=cancel_check
                )
                if settle_outcome != "complete":
                    if settle_fail is not None:
                        raise ValueError(
                            f"Case '{cname}': settle buffer failed at t = {settle_fail['target_time_s']:.3f} s"
                        )
                    raise ValueError(f"Case '{cname}': settle buffer {settle_outcome}")

            if idx > 0:
                ops.setTime(0.0)

            active_tags = [next_motion_tag + i for i in range(len(motions))]
            next_motion_tag += len(motions)
            for m, ptag in zip(motions, active_tags):
                m.apply(ptag)

            # Initialize relative accelerations for records with a nonzero first sample.
            for nid in masses:
                for m in motions:
                    d = m.dof - 1
                    if conv.active_dofs[d] and not conv.nodes[nid]["restraints"][d] and m.values[0]:
                        base_a = float(ops.nodeAccel(nid, m.dof)) if idx > 0 else 0.0
                        ops.setNodeAccel(nid, m.dof, base_a - float(m.values[0]), "-commit")

            if out_path is None:
                outcome, failed_rec = _run_silent_transient(
                    conv, cur_case, cname, motions, dt, duration, progress, cancel_check=cancel_check
                )
            else:
                info = dict(
                    engine="opensees",
                    type="Time History",
                    case_name=cname,
                    th_subtype=time_history_subtype(cur_case),
                )
                if not linear:
                    info.update(
                        verified_cases=preload["verified_cases"],
                        preload_equilibrium=preload["equilibrium"],
                        chain=[*static_chain, *th_chain[: idx + 1]],
                        th_chain=list(th_chain[: idx + 1]),
                        continue_from_case=(
                            th_chain[idx - 1]
                            if idx > 0
                            else (static_chain[-1] if static_chain else None)
                        ),
                        th_settle_buffer_s=settle_s,
                        element_settings_case=terminal_case_name,
                    )
                balance = DynamicBalance(conv, masses, modal, config.get("alpha_M", 0.0), hht_alpha)
                recorder = Recorder(conv, balance, motions, duration, cur_case, count)
                if not linear:
                    from core.opensees_port.os_hinge_results import OpenSeesHingeRecorder

                    recorder.hinges = OpenSeesHingeRecorder(conv, ops)
                    conv._hinge_recorder = recorder.hinges
                    info.update(
                        opensees_hinge_schema=1,
                        opensees_hinge_sections=recorder.hinges.sections,
                        opensees_hinge_warnings=recorder.hinges.warnings,
                        opensees_hinge_history=recorder.hinges.history,
                        opensees_integration=list(conv._nl_builder.integration_receipts.values()),
                        opensees_bond_interfaces=conv.bond_receipts,
                        fiber_elements=len(conv.nl_elements),
                    )
                drift = DriftChecks(conv, cur_case)
                info.update(
                    mass_source=source,
                    dt=dt,
                    history_dt=dt * recorder.stride,
                    duration_s=duration,
                    directions=["XYZ"[m.dof - 1] for m in motions],
                    damping=config,
                    periods=config["periods"],
                    integrator=method,
                )
                recorder.sample()
                outcome = "complete"

                def accepted(_size):
                    nonlocal outcome
                    recorder.sample()
                    if drift.capture(recorder):
                        outcome = "collapse_limit_reached"
                        return -1
                    return 0

                if drift.capture(recorder):
                    outcome = "collapse_limit_reached"

                def analyze(size):
                    if cancel_check and cancel_check():
                        raise _Cancelled()
                    return ops.analyze(1, size)

                for k in range(1, count + 1):
                    if outcome != "complete":
                        break
                    if cancel_check and cancel_check():
                        outcome = "cancelled"
                        break
                    target = min(k * dt, duration)
                    size = target - ops.getTime()
                    try:
                        if linear and conv._transf_kind == "Linear":
                            status = analyze(size) or accepted(size)
                        else:
                            conv._cur_cmd = target
                            status = conv._robust_step(lambda _: None, size, accepted, analyze_step=analyze)
                    except _Cancelled:
                        outcome = "cancelled"
                        break
                    if status:
                        if outcome == "complete":
                            outcome = "incomplete"
                            info["failed_steps"] = [
                                dict(
                                    case=cname,
                                    target_time_s=target,
                                    time_s=recorder.row["time"],
                                    status=int(status),
                                )
                            ]
                        break
                    pct = min(100, round(100 * target / duration))
                    progress(f"Case '{cname}': t = {target:.2f} / {duration:.2f} s ({pct}%)", pct)

                drift.finish(info)
                info.update(
                    numerical_recovery=conv.recovery,
                    relaxed_steps=conv._relaxed,
                    geom_nonlin=conv._transf_kind,
                )
                if recorder.hinges:
                    info["opensees_fiber_validity"] = recorder.hinges.validity.result()
                if drift.monitor:
                    info.setdefault("warnings", []).extend(f"[monitor] {w}" for w in drift.monitor.warnings)
                if balance.report["status"] == "exceeds_tolerance":
                    note = "The recorded support reaction balance exceeds tolerance. See opensees_dynamic_equilibrium."
                    if not linear and config.get("stiffness") == "Committed" and config.get("beta_K"):
                        note += (
                            " Reactions use the newly committed stiffness; stiffness-proportional damping during"
                            " the increment used the preceding committed stiffness."
                        )
                    info.setdefault("warnings", []).append(note)
                recorder.write(out_path, info, outcome)
                written.add(cname)

            for ptag in active_tags:
                ops.remove("loadPattern", ptag)
                ops.remove("timeSeries", ptag)

            outcomes[cname] = outcome == "complete"
            if outcome != "complete":
                for rem in th_chain[idx + 1 :]:
                    _write_invalid(
                        rem,
                        f"Predecessor Time History case '{cname}' stopped with outcome '{outcome}'; "
                        f"chained case '{rem}' was not run.",
                    )
                    outcomes[rem] = False
                break

        return outcomes
    except Exception as exc:
        for cname in output_map:
            _write_invalid(cname, exc)
            outcomes.setdefault(cname, False)
        progress(f"Case '{terminal_case_name}': {exc}", 100)
        return outcomes
    finally:
        ops.wipe()


def run_opensees_time_history(oc_data, output_json_path, case_name, progress_callback=None, *, cancel_check=None):
    results = run_opensees_time_history_chain(
        oc_data,
        {case_name: output_json_path},
        case_name,
        progress_callback=progress_callback,
        cancel_check=cancel_check,
    )
    return bool(results.get(case_name, False))

