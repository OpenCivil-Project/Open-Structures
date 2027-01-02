"""V6-compatible future builds with source guards and form provenance only.

No analysis is run here. Physics, defaults and requested trial parameters are
delegated unchanged to v6. Existing source/model files are never rewritten.
"""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
PEER_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER_ROOT))
import build_peer_models_v6 as base
from peer_loading_detail_guard import loading_detail_reason


LOADING_SOURCE_SNAPSHOTS = {
    278: {
        "folder": "Ang et al. 1985, No. 12 (Spiral)",
        "comment": "Flexible base, axial load lowered after m=1.5",
        "metadata.txt": "1a1f3bc0aaa7313f6500769be6b60057f73aa8d96442b4690bd0d55c9aadb40a",
        "force_displacement.txt": "246be89cf2e3a533d4189dd446f7b678b1021f42a8591261972e16e6edf5e089",
    },
    296: {
        "folder": "Wong et al. 1990, No. 1 (Spiral)",
        "comment": "Axial load reduced after failure",
        "metadata.txt": "5de84d6e55ecfa8141c016e898f82913294c4f09b04ef2162fa06f5f6daf36d9",
        "force_displacement.txt": "7f092555f3dee3bf0117bd52efb38c6f1594251075dbba01c7d8f9fe4009d2e9",
    },
    297: {
        "folder": "Wong et al. 1990, No. 2 (Spiral)",
        "comment": "Axial load reduced after failure",
        "metadata.txt": "bef95387287f21b49eb2922a7fb2f7de92005cb73de0971cf4498cee56f9ee10",
        "force_displacement.txt": "bc0cde2ca0a9403d5bdd3b6571384b2e742ff8b72ca5f85bfec49480eae70dd5",
    },
}
ORDINARY_CIRCULAR_FORM_AUDIT_IDS = frozenset({
    267, 268, 269, 270, 271, 272, 273, 274, 275, 276, 277, 278,
    279, 280, 281, 282, 283, 284, 285, 286, 287, 288, 289, 290,
    296, 297, 298, 346, 347, 348, 349, 350, 351, 352, 353, 354,
    355, 356, 359, 377, 378, 379, 408, 409, 411, 412, 413, 414,
    415, 416,
})
CIRCULAR_FORM_ASSUMPTION = (
    "Current Spiral confinement is an explicit model hypothesis selected from "
    "PEER's broad Type=Spiral category and spiral/hoop field vocabulary. These "
    "labels do not establish measured continuous spiral construction. No "
    "explicit contradictory hoop evidence was found in the audited metadata. "
    "Existing Mander circular hoop and circular spiral features both exist. "
    "Form provenance uncertainty alone is not a discard condition. V7 adds no "
    "confinement-form trial parameter and preserves V6 mechanics/defaults and "
    "all requested trial parameters."
)


class SourceLoadingDetailUnavailable(base.SpecimenBuildError):
    """Complete numeric FD data lacks the audited loading/support schedule."""
    status = "source_loading_detail_unavailable"


class SourceAuditSnapshotChanged(base.SpecimenBuildError):
    """A changed audited source needs review before its old decision is reused."""
    status = "source_audit_snapshot_changed"


def loading_source_guard(folder):
    """Guard exactly three audited specimen/comment/source-byte snapshots."""
    folder = Path(folder).resolve()
    if folder.parent != PEER_ROOT:
        raise ValueError("Specimen folder must be directly under validation/peer")
    known = next(((sid, record) for sid, record in LOADING_SOURCE_SNAPSHOTS.items()
                  if record["folder"] == folder.name), None)
    if known is None:
        return
    sid, snapshot = known
    hashes = {name: hashlib.sha256((folder / name).read_bytes()).hexdigest()
              for name in ("metadata.txt", "force_displacement.txt")}
    text = (folder / "metadata.txt").read_text(encoding="utf-8-sig")
    match = re.search(r"^Comments:[ \t]*([^\r\n]*)", text, re.MULTILINE)
    comment = match.group(1).strip() if match else ""
    if comment != snapshot["comment"] or any(hashes[name] != snapshot[name] for name in hashes):
        raise SourceAuditSnapshotChanged(
            f"ID {sid}: comment/source SHA256 differs from the exact audited "
            "loading-detail snapshot; review the changed source before reuse.")
    reason = loading_detail_reason(folder)
    if reason is None:
        raise SourceAuditSnapshotChanged(f"ID {sid}: exact loading-detail guard no longer agrees with the audited snapshot")
    raise SourceLoadingDetailUnavailable("SourceLoadingDetailUnavailable: " + reason)


def circular_confinement_form_provenance(spec):
    if spec.get("shape") != "circular" or spec.get("id") not in ORDINARY_CIRCULAR_FORM_AUDIT_IDS:
        return None
    return {
        "current_selected_form": "Spiral",
        "selection_basis": "Broad PEER Type=Spiral category and spiral/hoop field vocabulary",
        "interpretation": "explicit model hypothesis; not measured fabrication",
        "continuous_spiral_construction_evidence": "not established by audited metadata",
        "contradictory_hoop_evidence": "none found in audited metadata",
        "existing_features": ["Mander circular hoop", "Mander circular spiral"],
        "discard_for_form_uncertainty_alone": False,
        "form_trial_parameter_added": False,
        "audit": "INPUT_INVARIANT_AUDIT_20261107T235515Z.json",
        "assumption": CIRCULAR_FORM_ASSUMPTION,
    }


def load_specimen(folder):
    spec = base.load_specimen(folder)
    form = circular_confinement_form_provenance(spec)
    if form is not None:
        spec["circular_confinement_form_provenance"] = form
    return spec


def build_model(folder, parameters=None):
    loading_source_guard(folder)  # Must precede the V6 model builder.
    model = base.build_model(folder, parameters)
    validation = model["peer_validation"]
    validation["builder"] = Path(__file__).name
    form = circular_confinement_form_provenance(load_specimen(folder))
    if form is not None:
        validation["circular_confinement_form_provenance"] = copy.deepcopy(form)
        validation["constitutive_assumptions"].append(CIRCULAR_FORM_ASSUMPTION)
    return model


parameter_defaults = base.parameter_defaults
change_parameter = base.change_parameter
write_new_json = base.write_new_json
planned_fiber_count = base.planned_fiber_count
SpecimenBuildError = base.SpecimenBuildError


def __getattr__(name):
    return getattr(base, name)
