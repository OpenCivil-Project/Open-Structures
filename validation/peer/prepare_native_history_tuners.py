"""Add future-only native history-control tuners from preserved adaptive files."""
import sys
sys.dont_write_bytecode=True
from pathlib import Path

PEER=Path(__file__).resolve().parent


def add(source_name,target_name,old_import,new_import,old_prefix,new_prefix):
    source=(PEER/source_name).read_text(encoding="utf-8")
    if source.count(old_import)!=1:
        raise RuntimeError("Native history builder import marker differs")
    source=source.replace(old_import,new_import).replace(old_prefix,new_prefix)
    marker='    active=[record for record in records'
    if source.count(marker)!=1:
        raise RuntimeError("Native history active-record marker differs")
    normalization='''    # A legacy absent history_mode is FULL only when its actual saved controls
    # exactly match every experimental reference displacement in SI. In-memory
    # default inheritance does not modify the protected parent MF or its log.
    for record in records:
        params=record["params"]
        if "history_mode" in params or record["data"].get("info",{}).get("analysis_engine","native")!="native":
            continue
        cases={case["name"]:case for case in record["data"].get("load_cases",[])}
        references=record["data"].get("reference_curves") or []
        if references and (cases.get("Cyclic",{}).get("nl_params") or {}).get("disp_history")==[x/1000 for x in references[0]["raw_x"]]:
            record["params"]=dict(params,history_mode="full")
    active=[record for record in records'''
    source=source.replace(marker,normalization)
    marker='    choices=numerical_choices+['
    if source.count(marker)!=1:
        raise RuntimeError("Native history choice menu marker differs")
    source=source.replace(marker,'    history_choices=[("history_mode","exact_monotonic_reversals"),("native_steps",500),("use_event_stepping",True)]\n    choices=numerical_choices+history_choices+[')
    marker='        validation=data["peer_validation"]\n'
    if source.count(marker)!=1:
        raise RuntimeError("Native history validation marker differs")
    source=source.replace(marker,marker+'        validation["legacy_full_history_default_inheritance"]="A missing parent history_mode is treated asfull only when its saved controls exactly equal allreference displacements/1000; parentfileunchanged"\n')
    target=PEER/target_name
    compile(source,str(target),"exec")
    with target.open("x",encoding="utf-8",newline="\n") as stream:
        stream.write(source)
    print("Added "+target_name,flush=True)


add("tune_peer_native_adaptive.py","tune_peer_native_history.py","import build_peer_native_v2 as builder","from build_peer_native_history import rectangular as builder","native_adaptive_trial_","native_history_trial_")
add("tune_peer_native_circular_adaptive.py","tune_peer_native_circular_history.py","import build_peer_native_circular as builder","from build_peer_native_history import circular as builder","native_circular_adaptive_trial_","native_circular_history_trial_")
source=(PEER/"tune_peer_native_routes_v2.py").read_text(encoding="utf-8")
source=source.replace('"tune_peer_native_adaptive"','"tune_peer_native_history"').replace('"tune_peer_native_circular_adaptive"','"tune_peer_native_circular_history"')
target=PEER/"tune_peer_native_routes_v3.py"
compile(source,str(target),"exec")
with target.open("x",encoding="utf-8",newline="\n") as stream:
    stream.write(source)
print("Added tune_peer_native_routes_v3.py; active controllers unchanged",flush=True)
