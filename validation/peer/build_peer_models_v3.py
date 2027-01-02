"""Signed measured axial-load overlay for the ordinary OpenSees v2 builder.

Preserves all v2 modeling parameters, source/geometry gates and catalog wiring.
Only the measured axial P reader accepts finite signed values. A private copy
of function globals binds the existing pure loader/build implementation; no
existing module globals, source files or solver behavior are patched.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from types import FunctionType

sys.dont_write_bytecode = True
PEER_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PEER_ROOT))
import build_peer_models_v2 as base


def _signed_value(pattern, text, name, *, minimum=None, optional=False):
    # All geometry/strength/count checks keep their original bounds.
    if name == "constant axial load":
        minimum = None
    return base.value(pattern, text, name, minimum=minimum, optional=optional)


_scope = dict(vars(base))
_scope["value"] = _signed_value
_load_signed = FunctionType(base.load_specimen.__code__, _scope, "load_specimen", base.load_specimen.__defaults__)


def load_specimen(folder):
    return _load_signed(folder)


_scope["load_specimen"] = load_specimen
_build_signed = FunctionType(base.build_model.__code__, _scope, "build_model", base.build_model.__defaults__)


def read_signed_axial_load(folder):
    """Read just the measured finite signed P, for source preflight/provenance."""
    folder = Path(folder).resolve()
    if folder.parent != PEER_ROOT:
        raise ValueError("Specimen must be directly under validation/peer")
    text = (folder / "metadata.txt").read_text(encoding="utf-8-sig")
    loading = base.metadata_sections(text).get("Loading", "")
    return _signed_value(r"Axial Load:\s*" + base.NUMBER, loading, "constant axial load") * 1000


def build_model(folder, parameters=None):
    model = _build_signed(folder, parameters)
    model["peer_validation"]["builder"] = Path(__file__).name
    spec_P = read_signed_axial_load(folder)
    model["peer_validation"]["measured_signed_axial_P_N"] = spec_P
    if spec_P < 0:
        model["peer_validation"]["constitutive_assumptions"].append(
            "Negative measured axial P is tension and is retained exactly; AXIAL nodal fz=-P is positive. No load is clamped/replaced and no missing measurement is filled.")
    return model


parameter_defaults = base.parameter_defaults
change_parameter = base.change_parameter
write_new_json = base.write_new_json
SpecimenBuildError = base.SpecimenBuildError
SourceDataError = base.SourceDataError
MeasuredInputError = base.MeasuredInputError
OpenSeesRouteLimit = base.OpenSeesRouteLimit
TrialParameterError = base.TrialParameterError


def __getattr__(name):
    """Keep the public v2 source/catalog API available to existing trial tooling."""
    return getattr(base, name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", required=True)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--filename", default="v3_baseline_000.mf")
    args = parser.parse_args()
    if Path(args.filename).name != args.filename or not args.filename.endswith(".mf"):
        parser.error("filename must be a simple new .mf filename")
    try:
        model = build_model(args.folder)
        if args.write:
            write_new_json(Path(args.folder) / "model" / "trials" / args.filename, model)
        print(json.dumps({"status": "written" if args.write else "preflight_only", "specimen": model["peer_validation"]["specimen_id"],
                          "P_N": model["peer_validation"]["measured_signed_axial_P_N"]}))
    except SpecimenBuildError as exc:
        payload = {"status": exc.status, "reason": str(exc)}
        try:
            payload["measured_signed_axial_P_N"] = read_signed_axial_load(args.folder)
        except (MeasuredInputError, FileNotFoundError):
            pass
        print(json.dumps(payload))
        return 2
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
