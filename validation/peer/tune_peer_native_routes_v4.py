"""Select native rectangle/circle controller from actual source geometry."""
from __future__ import annotations
import argparse
import importlib
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode=True
PEER=Path(__file__).resolve().parent
sys.path.insert(0,str(PEER))


def route_for(folder):
    from build_peer_models import metadata_sections
    folder=Path(folder).resolve()
    if folder.parent!=PEER:
        raise ValueError("Specimen must be directly under validation/peer")
    sections=metadata_sections((folder/"metadata.txt").read_text(encoding="utf-8-sig"))
    geometry=sections.get("Geometry","")
    info=sections.get("Specimen Information","")
    cross=re.search(r"^Cross-Section:[ \t]*([^\n]*)",geometry,re.I|re.M)
    if cross:
        shape=cross.group(1).strip()
        # The circular controller also audits and rejects non-disk shapes with
        # source-based detail; they are never replaced by a circular model.
        return "circular" if shape.lower() in ("circle","circular","round") else "unmapped_cross_section",shape
    kind=re.search(r"^Type:[ \t]*([^\n]*)",info,re.I|re.M)
    if kind and kind.group(1).strip().lower()=="rectangular" and re.search(r"Width:\s*[0-9]",geometry) and re.search(r"Depth:\s*[0-9]",geometry):
        return "rectangular","reported Width/Depth rectangle"
    return "unmapped_cross_section",cross.group(1).strip() if cross else None


def tune(folder,max_trials=25,specimen_timeout=1800,trial_timeout=120,prior_status=None,stop_request=None):
    if not 0<trial_timeout<=120:
        raise ValueError("Current native analysis cap is120 seconds")
    route,shape=route_for(folder)
    if route=="rectangular":
        controller=importlib.import_module("tune_peer_native_history_v2")
        bounded=importlib.import_module("run_peer_native_compact_v2")
        old_worker=controller.run_native_worker
        # Only this controller's worker boundary changes; existing files and
        # all mechanical solver/material functions remain intact.
        controller.run_native_worker=bounded.run
        try:
            result=controller.tune(folder,max_trials,specimen_timeout,trial_timeout,prior_status,stop_request)
        finally:
            controller.run_native_worker=old_worker
    else:
        controller=importlib.import_module("tune_peer_native_circular_history_v2")
        result=controller.tune(folder,max_trials,specimen_timeout,trial_timeout,prior_status,stop_request)
    result.update(native_router="actual source cross-section",native_router_shape=shape,native_router_controller=route,
        analysis_timeout_cap_seconds=120,
        catalog_coverage_blocked="Native fiber route uses stored Mander/User Defined/Park/Simple backbones with Takeda;15 OpenSees catalog laws are not emitted here. See NATIVE_MATERIAL_ROUTE_READINESS.md")
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--folder",required=True)
    parser.add_argument("--max-trials",type=int,default=25)
    parser.add_argument("--specimen-timeout",type=float,default=1800)
    parser.add_argument("--trial-timeout",type=float,default=120)
    parser.add_argument("--prior-status-json")
    args=parser.parse_args()
    prior=json.loads(Path(args.prior_status_json).read_text(encoding="utf-8")) if args.prior_status_json else None
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(tune(args.folder,args.max_trials,args.specimen_timeout,args.trial_timeout,prior),ensure_ascii=False,allow_nan=False),flush=True)
