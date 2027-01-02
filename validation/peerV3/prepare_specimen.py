"""Prepare source-audited ordinary OpenSees flexural specimens for peerV3.

Preparation never launches an analysis. Expected source/mapping limits produce
an explicit unsupported.json; existing source files and historical runs remain
untouched. Every V3 baseline starts with the same declared source-builder policy.
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import math
from pathlib import Path
from functools import lru_cache
import re
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from core.model import StructuralModel
from core.reference_curve import make_reference_curve, read_peer_reference_metadata
from core.reinforcement_geometry import OPEN_TIE_LAYOUT
from core.opensees_port.os_nonlinear import ConversionError, NonlinearSectionBuilder
from core.opensees_port.os_nonlinear import build_mander_for_section
from core.opensees_port.os_materials import CONCRETE_MODELS
from core.opensees_port.os_confinement import MODELS as CONFINEMENT_MODELS, calculate_confinement
from core.properties import NonlinearMaterialData, ReinforcementData
from core import mander_model
from validation.peerV3 import mechanism_policy
from validation.peerV3 import source_model as source_reader
from validation.peerV3 import campaign_mesh
from validation.peerV3.source_record import measured_record
from validation.peerV3.artifacts import _copy_exact, _equal, _sha, _write_json
from validation.peerV3.confinement_geometry import apply_geometry, manual_evidence, POLICY_VERSION


class PreparationUnavailable(ValueError):
    """An explicit source/modeling limit, rather than an implementation error."""


def _manifest_row(specimen_id: int) -> dict:
    with (ROOT / "validation" / "peer" / "specimens_manifest.csv").open(encoding="utf-8-sig", newline="") as handle:
        row = next((item for item in csv.DictReader(handle) if int(item["id"]) == specimen_id), None)
    if row is None:
        raise PreparationUnavailable(f"Unknown PEER specimen ID {specimen_id}")
    return row


def _label(text: str, label: str) -> str:
    match = re.search(r"^" + re.escape(label) + r":[ \t]*([^\r\n]*)", text, re.MULTILINE | re.IGNORECASE)
    return match.group(1).strip() if match else ""


def _folder(row: dict, output_root: Path | None = None) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "_", row["folder"].lower()).strip("_")[:95]
    return Path(output_root if output_root is not None else HERE / "specimens") / f"{int(row['id']):03d}_{slug}"


@lru_cache(maxsize=1)
def preparation_policy() -> dict:
    """Fingerprint inputs that can change a prepared baseline or its audit."""
    paths = (
        "validation/peerV3/prepare_specimen.py", "validation/peerV3/artifacts.py",
        "validation/peerV3/confinement_geometry.py", "validation/peerV3/campaign_mesh.py",
        "validation/peerV3/evidence/tanaka_detail.pdf", "validation/peerV3/source_record.py",
        "validation/peerV3/evidence/peer_original_xml.zip",
        "validation/peerV3/source_model.py", "validation/peerV3/source_common.py", "validation/peer/specimens_manifest.csv",
        "core/properties.py", "core/model.py", "core/units.py", "core/reference_curve.py",
        "core/mander_model.py", "core/reinforcement_geometry.py",
        "core/opensees_port/os_confinement.py", "core/opensees_port/os_nonlinear.py",
        "core/opensees_port/os_materials.py", "core/opensees_port/os_fiber_mesh.py", "core/octagonal_geometry.py",
    )
    from core.opensees_port.python_export import collect_runtime_source_files
    runtime={p.relative_to(ROOT).as_posix() for p in collect_runtime_source_files(ROOT)}
    runtime.update("validation/peerV3/"+p for p in ("mechanism_policy.py","runtime.py","runtime.lock.json","run_specimen.py","worker.py",
        "metrics.py","atomic_io.py","campaign_controller.py","verify_sources.py","validation_generation.py"))
    runtime.update(("core/api/adapter_cases.py","app/dialogs/load_case_dialog.py","app/dialogs/opensees_member_ends.py",
        "app/main.py","core/metrics.py","app/dialogs/opensees_diagnostics_dialog.py","app/dialogs/opensees_hinge_results_dialog.py","app/graphic/opensees_section_plan.py",
        "core/opensees_port/os_staged.py","core/opensees_port/python_export.py","core/opensees_port/harness.py",
        "app/canvas.py","app/graphic/opensees_section_overlay.py","app/graphic/section_warning_legend.py",
        "app/dialogs/view_options_dialog.py","app/dialogs/pushover_curve_dialog.py","app/solver_worker.py","app/solver_process.py",
        "app/solver_runner.py","app/dialogs/analysis_progress_dialog.py","core/solver/linear_static/nonlinear_engine.py",
        "core/opensees_port/os_curve_metrics.py","core/api/adapter_families.py","app/dialogs/material_dialog.py",
        "app/dialogs/section_dialog.py","app/dialogs/reinforcement_dialog.py","app/ui/details_panel.py"))
    paths=sorted(runtime|set(paths))
    return {"version": 4,"validation_policy":mechanism_policy.VERSION, "geometry_policy": POLICY_VERSION,
            "code_sha256": {path: _sha(ROOT / path) for path in paths},
            "manual_evidence": manual_evidence(ROOT)}


def _source_guards(text: str, record: dict, sid: int, *, reviewed_ang=False, options=None) -> None:
    options = options or {}
    if _label(text, "Failure Type").casefold() != "flexure":
        raise PreparationUnavailable("Source Failure Type is not exactly Flexure; this campaign excludes mixed/shear failures")
    comments = _label(text, "Comments")
    if re.search(r"\bverify\b|missing FD data", comments, re.I):
        raise PreparationUnavailable("Unresolved original source note: " + comments)
    if re.search(r"fy not measured for spiral|unknown concrete cover|missing key steel properties|not reported for test day", comments, re.I):
        raise PreparationUnavailable("Required measured material or cover is unavailable: " + comments)
    if ((not reviewed_ang and re.search(r"bar spacing\s+\d", comments, re.I))
            or re.search(r"bundled in two layers", comments, re.I)
            or (not options.get("open_tie_volumetric") and
                re.search(r"irregular tie|atypical transverse|spiraled ties", comments, re.I))):
        raise PreparationUnavailable("The standard evenly spaced cage cannot reproduce the reported layout: " + comments)
    if re.search(r"tested again|axial load varies|flexible support", comments, re.I):
        raise PreparationUnavailable("The ordinary fresh fixed-base model would omit the reported test condition: " + comments)
    if re.search(r"flexible\s+base|pier\s*cap|pre.?stress|axial load (?:lowered|reduced)|re.?test.*axial|splice|splitting|pullout", comments, re.IGNORECASE):
        raise PreparationUnavailable("Source describes support/loading/anchorage detail not reconstructed by the ordinary equivalent-column route: " + comments)
    # A positive structured splice field must not be lost just because the
    # corresponding comment happens to be empty.
    splice = re.search(r"(?:Splice Length|Length of (?:Lap )?Splice):\s*([0-9.,+-]+)", text, re.IGNORECASE)
    splice_length = float(splice.group(1).replace(",", "")) if splice else 0.
    if splice_length > 0 and not (sid in (193, 194, 195) and options.get("open_tie_volumetric")
                                   and options.get("monolithic_trial_splice_mm") == splice_length == 40.):
        raise PreparationUnavailable("Positive source splice length requires splice mechanics unavailable in this ordinary fiber/Bond_SP01 route")
    tie = re.search(r"^Type:[ \t]*(R(?:IJ|I|J|U|D|O)?|I|UJ):", text, re.MULTILINE | re.IGNORECASE)
    if tie and tie.group(1).upper() in {"I", "RU", "RIJ", "UJ"} and not options.get("open_tie_volumetric"):
        raise PreparationUnavailable(
            f"Source confinement {tie.group(1).upper()} lacks a reviewed hoop/anchorage mapping; "
            "its classification cannot be replaced by rectangular or RI closed hoops")
    force_label = record.get("p_delta_label", "")
    if not options.get("ram_fields") and force_label in ("P Ram rotation increases V", "P Ram rotation decreases V") and record.get("axial_load_N") != 0:
        lm, length = record.get("Lmeas_m"), record.get("L_inflection_m")
        top, bottom = record.get("L_top"), record.get("L_bottom")
        if lm != length:
            detail = "measurement and loading heights differ or are unavailable"
        elif top is None or bottom is None:
            detail = "one or both actuator-arm fields are unreported"
        elif top == bottom == 0:
            detail = "both arm entries are zero (units cancel); the apparatus and recorded-force interpretation remain unverified"
        elif force_label.endswith("decreases V") and top != 0:
            detail = "the axial load acts at a different height"
        else:
            detail = "the arm unit and apparatus/force mapping are not established for this model"
        raise PreparationUnavailable("Rotating axial-load rig outside the ordinary model: " + detail)
    if force_label not in ("Shear provided", "Feff provided", "P Ram rotation increases V", "P Ram rotation decreases V"):
        raise PreparationUnavailable(f"Unidentified source force convention {force_label!r}; no generic P-Delta conversion is assumed")
    lm, length = record.get("Lmeas_m"), record.get("L_inflection_m")
    if options.get("ram_fields", {}).get("ram_moment_mode") != "lmeas_chord_fh" and (
            lm is None or length is None or not math.isclose(lm, length, rel_tol=1e-10, abs_tol=1e-14)):
        raise PreparationUnavailable("Source L-Measured differs from or does not establish the model loading height; measured-monitor/geometry mapping needs source-specific remodeling")


def _material_endpoint_check(model: dict) -> None:
    block = next(case for case in model["load_cases"] if case["name"] == "Cyclic")["opensees"]
    builder = NonlinearSectionBuilder(model, ops=None, fiber_size_ratio=block["fiber_size_ratio"], n_int_pts=block["n_int_pts"])
    plan = builder.plan_section(model["elements"][0]["sec_name"])
    if plan is None:
        raise PreparationUnavailable("Current adapter could not plan a nonlinear fiber section")
    for role in ("cover", "core"):
        context = plan.concrete[role]["params"]
        law = context["os_model"]
        if law in ("Concrete01", "Concrete02", "Concrete04"):
            ultimate = context.get("user", {}).get("epsU", context["epscu"]) if law != "Concrete04" else context["epscu"]
            if not math.isfinite(float(ultimate)) or ultimate >= context["epsc0"]:
                raise PreparationUnavailable(f"{role} {law} endpoint {ultimate} must lie beyond peak compression strain {context['epsc0']}")


def _physical_checks(model: dict, spec: dict) -> list:
    section = model["sections"][0]
    r = section["reinforcement"]
    materials = {item["name"]: item for item in model["materials"]}
    sizes = {item["id"]: item for item in model["rebar_sizes"]}
    checks = []
    def eq(actual, expected, name):
        checks.append(_equal(actual, expected, name))
    for role, field, key in (("PEER_concrete", "fy", "fc"), ("PEER_longitudinal", "fy", "long_fy"),
                             ("PEER_longitudinal", "fu", "long_fu"), ("PEER_transverse", "fy", "tie_fy"),
                             ("PEER_transverse", "fu", "tie_fu")):
        eq(materials[role][field], spec[key] or 0.0, f"{role}_{field}_Pa")
    eq(sizes["PEER_long_bar"]["diameter"], spec["long_d"], "longitudinal_diameter_m")
    if spec.get("intermediate_d"):
        mid = materials["PEER_longitudinal_intermediate"]
        eq(mid["fy"], spec["intermediate_fy"], "intermediate_fy_Pa")
        eq(mid["fu"], spec["intermediate_fu"], "intermediate_fu_Pa")
        eq(sizes["PEER_intermediate_bar"]["diameter"], spec["intermediate_d"], "intermediate_diameter_m")
    eq(sizes["PEER_tie_bar"]["diameter"], spec["tie_d"], "tie_diameter_m")
    eq(r["tie_spacing"], spec["tie_spacing"], "tie_pitch_m")
    eq(r["clear_cover"], spec["cover"], "outside_tie_clear_cover_m")
    eq(r["rho_s_scale"], 1.0, "unscaled_source_confinement")
    if spec["shape"] == "rectangular":
        eq(r["clear_cover_local3"], spec["cover_local3"], "outside_tie_cover_local3_m")
        eq(section["b"], spec["b"], "width_m")
        eq(section["h"], spec["h"], "depth_m")
        eq(r["num_bars_2dir"], spec["n2"], "face_bar_count_2")
        eq(r["num_bars_3dir"], spec["n3"], "face_bar_count_3")
    else:
        eq(section["d"], spec["d"], "diameter_or_octagonal_flat_depth_m")
        eq(r["num_bars_circ"], spec["num_bars"], "ring_bar_count")
    eq(r["num_ties_2dir"], spec["tie_legs"], "effective_tie_quantity_2")
    eq(r["num_ties_3dir"], spec["tie_legs"], "effective_tie_quantity_3")
    eq(model["loads"][0]["fz"], -spec["P"], "axial_nodal_fz_N")
    nodes = {node["id"]: node for node in model["nodes"]}
    eq(nodes[2]["z"] - nodes[1]["z"], spec["L_inflection"], "equivalent_column_span_m")
    if spec.get("ram_fields", {}).get("ram_moment_mode") == "lmeas_chord_fh":
        cy = next(case for case in model["load_cases"] if case["name"] == "Cyclic")
        eq(cy["nl_params"]["disp_control_node_id"], 3, "measurement_control_node")
        eq(nodes[3]["z"], spec["L_measured"], "measurement_node_height_m")
        eq(model["loads"][1]["node_id"], 2, "lateral_load_node")
        eq(model["loads"][1]["fx"], 1., "horizontal_reference_load_N")
    if not all(nodes[1]["restraints"]) or any(nodes[2]["restraints"]):
        raise PreparationUnavailable("Current model fails the declared equivalent fixed-base cantilever support check")
    for node in nodes.values():
        eq(node["x"], 0.0, "node_x_m")
        eq(node["y"], 0.0, "node_y_m")
    return checks


def _confinement_preflight(model: dict) -> dict:
    """Audit geometry separately from the baseline concrete law, with no domain."""
    section = next(item for item in model["sections"]
                   if item["name"] == model["elements"][0]["sec_name"])
    reinforcement = ReinforcementData.from_dict(section["reinforcement"])
    materials = {item["name"]: item for item in model["materials"]}
    concrete = materials[section["mat_name"]]
    tie = materials[reinforcement.tie_bar_material]
    tie_nl = NonlinearMaterialData.from_dict(tie.get("nonlinear"))
    sizes = model["rebar_sizes"]
    areas = {item["id"]: item["area"] for item in sizes}
    diameters = {item["id"]: item["diameter"] for item in sizes}
    candidates = {}
    for choice in CONFINEMENT_MODELS:
        if choice == "Unconfined" and reinforcement.tie_layout != OPEN_TIE_LAYOUT:
            continue
        warnings = []
        row = {"structural_analysis_performed": False,
               "selected_concrete_law": concrete["nonlinear"]["os_concrete_model"]}
        try:
            geometry = build_mander_for_section(section, reinforcement, diameters, tie,
                                                tie_nl, warnings, choice)
            if choice == "Mander" and reinforcement.tie_layout == "rect_j_hooks":
                raise ValueError("RJ needs Modified Kent–Park; hook anchorage pressure is unreported")
            if choice == "Mander" and reinforcement.tie_layout == OPEN_TIE_LAYOUT:
                raise ValueError("Open/unreviewed ties do not define Mander arching or hook anchorage")
            if choice == "Mander":
                nl = NonlinearMaterialData.from_dict(concrete["nonlinear"])
                _, derived = mander_model.get_control_points(
                    concrete["fy"], nl.eps_c0, nl.eps_cu, nl.final_slope_mult,
                    concrete["E"], geometry, areas, effective_legs=True)
            else:
                derived = calculate_confinement(choice, concrete["fy"], geometry, areas, diameters)
            row.update(supported_geometry=True, geometry_status="supported", derived=derived)
        except ValueError as error:
            row.update(supported_geometry=False, geometry_status="unavailable",
                       geometry_reason=str(error))
        if row["supported_geometry"]:
            candidate = copy.deepcopy(model)
            next(item for item in candidate["materials"]
                 if item["name"] == concrete["name"])["nonlinear"]["os_confinement_model"] = choice
            block = next(case for case in candidate["load_cases"] if case["name"] == "Cyclic")["opensees"]
            builder = NonlinearSectionBuilder(candidate, ops=None,
                                              fiber_size_ratio=block["fiber_size_ratio"],
                                              n_int_pts=block["n_int_pts"])
            try:
                builder.preflight_confinement()
                _material_endpoint_check(candidate)
                plan = builder.plan_section(section["name"])
                context = plan.concrete["core"]["params"]
                row.update(compatible_with_selected_concrete_law=True,
                           current_law_status="supported",
                           core_material={key: context[key] for key in
                                          ("fpc", "epsc0", "epscu", "fcc_ratio", "os_model")},
                           section_notes=plan.notes)
            except (ValueError, ConversionError) as error:
                row.update(compatible_with_selected_concrete_law=False,
                           current_law_status="unavailable", current_law_reason=str(error))
            warnings.extend(builder.warnings)
        else:
            row.update(compatible_with_selected_concrete_law=False,
                       current_law_status="not_checked_geometry_unavailable")
        row["warnings"] = warnings
        if choice == "Mander" and reinforcement.tie_layout == "rect_interlocking":
            row["topology_treatment"] = "RI directional count approximation; explicit paths/supports ignored"
        candidates[choice] = row
    return {"performed": "Geometry calculation and current-law section preflight only; no domain or analysis",
            "candidates": candidates}


def prepare(specimen_id: int, output_root: Path | None = None, *, label="BLIND", reviewed_ang=False, options=None) -> dict:
    if label not in ("BLIND","CALIBRATED"): raise ValueError("Unknown pipeline label")
    sid = int(specimen_id)
    row = _manifest_row(sid)
    folder = _folder(row, output_root)
    original = ROOT / "validation" / "peer" / row["folder"]
    metadata, source = original / "metadata.txt", original / "force_displacement.txt"
    audit_path = folder / "preparation_audit.json"
    hashes = {"metadata.txt": _sha(metadata), "force_displacement.txt": _sha(source)}
    policy = preparation_policy()
    options = options or {}
    if options:
        if output_root is None or not Path(output_root).resolve().is_relative_to(ROOT / "validation" / "V14"):
            raise ValueError("V14 source assumptions require a separate validation/V14 output directory")
        policy = {**policy, "source_options": options}
    if reviewed_ang:
        from validation.peerV3 import ang_geometry
        if sid not in ang_geometry.METADATA or output_root is None:
            raise ValueError("The Ang drawing applies only to IDs 5 and 6 in a separate output folder")
        policy = {**policy, "reviewed_ang_sha256": _sha(Path(ang_geometry.__file__)),
                  "reviewed_ang_drawing_sha256": _sha(ROOT / ang_geometry.SOURCE)}
    result = {"specimen_id": sid, "folder": str(folder), "audit_path": str(audit_path)}
    for cached in (audit_path, folder / "unsupported.json"):
        if cached.exists():
            old = json.loads(cached.read_text(encoding="utf-8"))
            if old.get("label") != label or old.get("source_hashes") != hashes:
                raise RuntimeError(f"Source changed after peerV3 preparation; preserved artifacts require review: ID {sid}")
            if old.get("preparation_policy") != policy:
                raise RuntimeError(f"Preparation code, manual or geometry policy changed; use a fresh preparation directory: ID {sid}")
            if old.get("status") == "unsupported":
                return {**result, "status": "unsupported", "reason": old["reason"], "audit_path": str(cached)}
            baseline = folder / "baseline.mf"
            if not baseline.is_file() or _sha(baseline) != old.get("baseline_sha256"):
                raise RuntimeError(f"Prepared baseline missing/changed: ID {sid}")
            return {**result, "status": "prepared", "baseline_model_path": str(baseline)}
    text = metadata.read_text(encoding="utf-8-sig")
    record = read_peer_reference_metadata(data_path=source)
    table, history_error = None, None
    try:
        table = source_reader.parse_force_displacement(source)
    except source_reader.SourceDataError as exc:
        history_error = str(exc)
    measured = measured_record(text, record, table, history_error)
    decision=mechanism_policy.decisions(measured,text)
    provenance = {"id": sid, "url": row["url"], "measured": measured,
                  "xml_crosscheck": {"archive": "validation/peerV3/evidence/peer_original_xml.zip",
                                     "member": f"{sid}.xml", "url": row["url"].replace("format=html", "format=xml")},
                  "paths": [p.relative_to(ROOT).as_posix() for p in (metadata, source)], "sha256": hashes}
    try:
        if history_error:
            raise PreparationUnavailable(history_error + ("; " + measured["comments"] if measured["comments"] else ""))
        if table["count_mismatch"]:
            raise PreparationUnavailable(f"Original FD count mismatch: {len(table['data'])}/{table['declared_count']} pairs. No trimming or filling.")
        _source_guards(text, record, sid, reviewed_ang=reviewed_ang, options=options)
        zero_P_ram = record["p_delta_label"].startswith("P Ram rotation") and record["axial_load_N"] == 0
        spec = source_reader.load_specimen(original, table, options=options)
        if spec["id"] != sid:
            raise PreparationUnavailable("Source specimen ID differs from manifest")
        if reviewed_ang:
            ang_fields, ang_audit = ang_geometry.reviewed_geometry(spec, sid, hashes, ROOT)

        def apply_source_geometry(model):
            audit, assumptions = apply_geometry(model, spec, sid, hashes, policy["manual_evidence"])
            if reviewed_ang:
                model["sections"][0]["reinforcement"].update(copy.deepcopy(ang_fields))
                audit.update(status="reviewed_ang_drawing", longitudinal_layout=ang_audit)
                assumptions += [ang_audit["layout_assumption"], ang_audit["tie_assumption"]]
            return audit, assumptions

        parameters=mechanism_policy.recipe(spec,source_reader.parameter_defaults(spec),decision)
        ram = options.get("ram_fields", {})
        two_node = ram.get("ram_moment_mode") == "lmeas_chord_fh"
        if two_node:
            parameters.update(num_elements=2, integration="Lobatto")
            decision["integration"]["requested"] = "Lobatto"
        origin={"origin":"One source recipe, before comparison", "prepared_recipe":"source defaults: Concrete04 + ReinforcingSteel; missing fu uses the published plateau convention",
                "strain_source":"Fixed existing modeling defaults; no coupon strain measurements available",
                "source_confinement_multiplier":1., "mode":"validation", "material_search":False}
        if parameters["integration"]=="CantileverRadau" and spec["test_configuration"] not in ("Cantilever","Double Ended"):
            raise RuntimeError("single hinge on non-cantilever source")
        model=source_reader.build_model(spec,parameters)
        geometry_audit,geometry_assumptions=apply_source_geometry(model)
        # Predetermined constitutive-domain rule. Concrete04 cannot take a
        # crushing endpoint on the wrong side of its peak; do not invent one.
        try:
            _material_endpoint_check(model)
        except PreparationUnavailable as exc:
            origin["constitutive_domain_rule"]=str(exc)
            parameters["concrete_model"]="ConcreteCM"
            origin["prepared_recipe"]="ConcreteCM (no crushing cutoff) when the derived Concrete04 endpoint is inadmissible; same source steel"
            model=source_reader.build_model(spec,parameters)
            geometry_audit,geometry_assumptions=apply_source_geometry(model)
            _material_endpoint_check(model)
        model["info"]["name"] = label + " | " + spec["name"]
        origin.update(label=label,mode="validation" if label=="BLIND" else "calibration baseline")
        for case in model["load_cases"]:
            case["opensees"].update(equilibrium_recovery=True, safety_check=True, relax_on_fail=False)
            if options:
                case["opensees"].update(recovery_marching_watchdog=True, recovery_stall_timeout_seconds=60,
                                        recovery_max_wall_seconds=1800)
            if spec["test_configuration"]=="Double Ended" and parameters["integration"]=="CantileverRadau":
                case["opensees"]["hinge_interior_points"]=1
        checks = _physical_checks(model, spec)
        confinement_audit = _confinement_preflight(model)
        initial = model["materials"][0]["nonlinear"]["os_confinement_model"]
        if not confinement_audit["candidates"][initial]["compatible_with_selected_concrete_law"]:
            raise PreparationUnavailable(f"Prepared {initial} baseline did not pass current-law confinement preflight")
        mesh = campaign_mesh.configure(model, spec)
        if parameters["integration"]=="CantileverRadau":
            for case in model["load_cases"]:
                case["opensees"]["member_options"]={"1":{"hinge_end":"I","shear_span_m":spec["L_inflection"],
                    "length_source":"PEER shear span; empirical Lp, unmeasured"}}
        commands=mechanism_policy.construct(model,decision)
        # Refresh the role-wise receipt AFTER applying the source topology, plus
        # the actual domain tags (no speculative trial command in either mirror).
        from validation.peerV3.run_specimen import fingerprint
        _,role_commands,notes=fingerprint(model)
        pv=model["peer_validation"]
        builder=NonlinearSectionBuilder(model)
        plan=builder.plan_section(model["elements"][0]["sec_name"])
        for role in ("cover","core"):
            ctx=plan.concrete[role]["params"]
            pv["material_contexts"][role]={key:ctx[key] for key in ("fpc","epsc0","epscu","Ec","fct","et")}
            pv["resolved_catalog_parameters"][role]=source_reader.resolve_params(CONCRETE_MODELS[ctx["os_model"]],ctx,ctx["user"])
        pv.update(material_emission_arguments=role_commands,actual_material_commands=commands,preflight_warnings=notes,
                  confined_fc_ratio=plan.concrete["core"]["params"]["fcc_ratio"],
                  resolved_model_parameters={"integration":parameters["integration"],"verified_elements":decision["integration"]["receipts"]})
        model["peer_validation"]["planned_mesh"] = mesh
        cyclic = next(case for case in model["load_cases"] if case["name"] == "Cyclic")
        raw_x, raw_y = spec["raw_x"], spec["raw_y"]
        targets = cyclic["opensees"]["disp_history"]
        if len(targets) != len(raw_x) or any(not math.isclose(t, x * 1e-3, rel_tol=1e-12, abs_tol=1e-14) for t, x in zip(targets, raw_x)):
            raise PreparationUnavailable("Current builder did not retain complete chronological source displacement targets")
        feff = record["p_delta_label"] == "Feff provided"
        observable = options.get("ram_observable", "FH")
        conversion = ("FH = Feff - P*delta/Lmeas" if feff else "FH = source ram force because P=0 exactly"
                      if zero_P_ram else "FH = source shear")
        if ram:
            mode = ram["ram_moment_mode"]
            conversion = ("Feq = FRep - P*sin(alpha) + P*delta*Ltop/(L*Lmeas); Feq*L + P*delta = PEER Eq. 3.7 base moment"
                          if mode == "peer_eq37_equivalent" else "FH = FRep - P*sin(atan(delta*L/(Lmeas*(L+Lbottom))))"
                          if two_node else "FH = FRep + P*sin(atan(delta/Ltop))" if record["p_delta_label"].endswith("increases V")
                          else "FH = FRep - P*sin(atan(delta/(L+Lbottom)))")
        fields = dict(p_delta_label=record["p_delta_label"], axial_load_N=record["axial_load_N"], Lmeas_m=record["Lmeas_m"],
                      L_top=record.get("L_top"), L_bottom=record.get("L_bottom"), arm_unit="", L_inflection_m=record["L_inflection_m"])
        fields.update(ram)
        curve = make_reference_curve(
            spec["name"] + " experiment (" + observable + ")", raw_x, raw_y, "mm", "kN", source=source,
            notes="Original chronological source pairs retained; documented source force conversion only; no fitted scale or sign reversal."
                  + (" " + options.get("ram_evidence", conversion) if ram else ""),
            feff_to_fh=feff, ram_to_fh=bool(ram), configuration=record.get("configuration", ""), **fields)
        model["reference_curves"] = [curve]
        preset = StructuralModel.make_pushover_param_set("PEER FH comparison")
        preset.update(units="kN, mm, C", overlay_curves=[curve["name"]],
                      label_x="Measured lateral displacement (mm)",
                      label_y="Horizontal force FH (kN)" if observable == "FH" else "PEER Eq. 3.7 equivalent force (kN)",
                      notes="OpenSees U1 default plot is signed -base Fx; full accepted history drives comparison metrics."
                            + (" " + conversion if ram else ""))
        model["pushover_param_sets"] = [preset]
        cyclic["nl_params"].update(results_saved="Multiple States", max_saved_states=40, save_positive_disp_only=False,
                                  continue_if_no_converge=False)
        assumptions = [
            "Original source geometry/strengths/bars/cover/pitch/axial load were rebuilt; source confinement multiplier is 1.0.",
            ("Two-element cantilever with loads at L-Inflection and exact measured path controlled at L-Measured."
             if two_node else "Equivalent cantilever at L-Inflection with L-Measured equal to it is the accepted scaffold; configuration labels do not reconstruct complete apparatus."),
            "Reported hoop-set counts and reinforcement ratios remain source annotations; geometric quantities drive the current confinement recipe.",
            "Material moduli/strain definitions, integration, slip/shear spring law parameters and circular confinement form hypotheses are explicit modeling choices rather than source measurements.",
            "An open final cycle and nonzero first recorded source point are retained; no force offset, synthetic closure or tail trimming is applied.",
            "Metric initial lateral state is the unloaded analysis state [0 m,0 N]; it is not inserted into the experimental source curve.",
        ]
        assumptions.extend(geometry_assumptions)
        if options.get("splice_scope"):
            assumptions.append(options["splice_scope"])
        if ram:
            assumptions.extend([conversion, options.get("ram_evidence", "Arm entries are interpreted in mm per the declared V14 policy.")])
        if spec["comments"]:
            assumptions.append("Original specimen note: " + spec["comments"])
        if spec.get("tie_legs") and not float(spec["tie_legs"]).is_integer():
            assumptions.append("Reported fractional tie quantity is preserved for confinement steel amount; integer support-gap convention is retained and no physical RD topology reconstruction is claimed.")
        rd = re.search(r"^Type:[ \t]*RD:", text, re.MULTILINE | re.IGNORECASE)
        if rd:
            assumptions.append("Source RD diagonal ties use the explicitly accepted Mander count-equivalent treatment with reported effective steel quantities; actual diagonal hoop paths and anchorage topology are not imported or claimed reconstructed, including integer-leg records.")
        model["peer_v3"] = {
            "material_emission_arguments":role_commands, "label":label, "schema_version": 5, "mode":origin["mode"], "mechanisms":decision,"actual_material_commands":commands,"specimen_id": sid, "specimen_name": spec["name"], "case_name": "Cyclic",
            "failure_type": "Flexure",
            "source_folder": str(original), "source_hashes": hashes, "baseline_origin": origin, "source_record": provenance,
            "preparation_policy": policy, "confinement_geometry": geometry_audit,
            "confinement_preflight": confinement_audit,
            "initial_lateral_state": [0.0, 0.0], "assumptions": assumptions,
            "reference": {"displacement_m": curve["x"], "force_N": curve["y"], "force_quantity": observable, "already_corrected": True,
                          "source_force_quantity": "Feff" if feff else "Ram" if zero_P_ram or ram else "Shear",
                          "conversion": conversion,
                          "axial_load_N": record["axial_load_N"], "Lmeas_m": record["Lmeas_m"], "point_count": len(raw_x)},
        }
        if options:
            model["peer_v3"]["v14_source_options"] = options
        model["peer_validation"].update(builder="peerV3/prepare_specimen.py", metadata_source="source/metadata.txt",
                                        force_displacement_source="source/force_displacement.txt",
                                        p_delta_source=record["p_delta_label"])
        if zero_P_ram:
            assumptions.append("Source ram label is retained; its horizontal axial-force correction is identically zero at measured P=0. No arm units/actuator geometry are inferred.")
        model["peer_validation"]["constitutive_assumptions"].extend(assumptions)
        model["peer_validation"]["peer_v3"] = copy.deepcopy(model["peer_v3"])
        audit = {"label":label,"mechanisms":decision,"actual_material_commands":commands,"specimen_id": sid, "name": spec["name"], "status": "prepared", "source_hashes": hashes, "source_record": provenance,
                 "preparation_policy": policy, "confinement_geometry": geometry_audit,
                 "confinement_preflight": confinement_audit,
                 "structural_analysis_performed": False, "current_builder": "peerV3/source_model.py",
                 "baseline_origin": origin, "physical_source_checks": checks, "assumptions": assumptions,
                 "source_metadata_lines": [{"line": n, "text": line} for n, line in enumerate(text.splitlines(), 1)],
                 "history": {"declared_count": table["declared_count"], "retained_count": len(raw_x),
                    "first_pair_mm_kN": [raw_x[0], raw_y[0]], "last_pair_mm_kN": [raw_x[-1], raw_y[-1]],
                    "extra_source_columns": table["extra_columns"], "excluded_source_padding": table["excluded_padding_rows"],
                    "zero_rows_added": 0, "source_endpoint_is_closed": raw_x[-1] == raw_x[0] and raw_y[-1] == raw_y[0]},
                 "reference_conversion": {"source_label": record["p_delta_label"], "target": observable, "converted": feff or bool(ram),
                    "max_absolute_force_correction_N": max(abs(y * 1000 - f) for y, f in zip(raw_y, curve["y"])),
                    "raw_columns_retained": True, "scales": [1.0, 1.0], "sign_flips": [False, False]},
                 "current_section_preflight": {key: model["peer_validation"].get(key) for key in
                    ("preflight_warnings", "material_contexts", "resolved_catalog_parameters", "material_emission_arguments", "planned_mesh")}}
    except (source_reader.SpecimenBuildError, ConversionError, ValueError) as error:
        if getattr(error, "record", {}).get("outcome") == "invalid_integration":
            raise RuntimeError(f"Native integration invalid during preparation of {sid}") from error
        # Source parsing/build errors have their concrete message preserved; do
        # not claim a successful launch or call a native model catalog-compatible.
        if hasattr(error,"record"):decision["integration"]["rejection"]=error.record
        payload = {"label":label,"mechanisms":decision,"specimen_id": sid, "name": row["name"], "status": "unsupported", "reason": str(error),
                   "preparation_policy": policy, "source_record": provenance,
                   "source_hashes": hashes, "structural_analysis_performed": False,
                   "force_convention": record.get("p_delta_label"),
                   "source_metadata_lines": [{"line": n, "text": line} for n, line in enumerate(text.splitlines(), 1)]}
        _copy_exact(metadata, folder / "source" / "metadata.txt")
        _copy_exact(source, folder / "source" / "force_displacement.txt")
        _write_json(folder / "unsupported.json", payload)
        return {**result, "status": "unsupported", "reason": str(error), "audit_path": str(folder / "unsupported.json")}
    _copy_exact(metadata, folder / "source" / "metadata.txt")
    _copy_exact(source, folder / "source" / "force_displacement.txt")
    _write_json(folder / "baseline.mf", model)
    audit["baseline_sha256"] = _sha(folder / "baseline.mf")
    _write_json(audit_path, audit)
    if hashes != {"metadata.txt": _sha(metadata), "force_displacement.txt": _sha(source)}:
        raise RuntimeError("Original specimen source changed during preparation")
    return {**result, "status": "prepared", "baseline_model_path": str(folder / "baseline.mf")}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--specimen-id", type=int, required=True)
    parser.add_argument("--output-root", type=Path, help="Separate preparation directory; no analyses are launched")
    arguments = parser.parse_args()
    print(json.dumps(prepare(arguments.specimen_id, output_root=arguments.output_root), indent=2))
