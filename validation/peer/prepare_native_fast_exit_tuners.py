"""Add future native early-exit controllers under the user's complete-curve5% rule."""
import sys
sys.dont_write_bytecode=True
from pathlib import Path

PEER=Path(__file__).resolve().parent


def add(source_name,target_name,old_prefix,new_prefix,circular=False):
    source=(PEER/source_name).read_text(encoding="utf-8")
    source=source.replace(old_prefix,new_prefix)
    marker='    def cooperative_stop():\n'
    if source.count(marker)!=1:
        raise RuntimeError("Native cooperative-stop marker differs")
    source=source.replace(marker,'    def early_success():\n        return any(record["metrics"].get("complete") and record["metrics"].get("curve_error") is not None and record["metrics"]["curve_error"]<0.05 for record in records)\n'+marker)
    source=source.replace('or cooperative_stop():','or cooperative_stop() or early_success():')
    marker='        selected=min(eligible_records,key=lambda record:rank(record["metrics"])) if eligible_records else None\n'
    replacement='''        fast_records=[record for record in eligible_records if record["metrics"]["curve_error"]<0.05]
        selection=fast_records or eligible_records
        selected=min(selection,key=lambda record:rank(record["metrics"])) if selection else None
'''
    if source.count(marker)!=1:
        raise RuntimeError("Native selected-model marker differs")
    source=source.replace(marker,replacement)
    marker='        return status\n'
    replacement='''        status["stopped_on_user_curve_threshold"]=bool(complete and curve<0.05)
        if status["stopped_on_user_curve_threshold"]:
            status["material_tests_skipped_reason"]="User requested stop after a complete chronological force-curve error below5%; energy remains reported"
            status["reason"]=status["material_tests_skipped_reason"]
        return status
'''
    if source.count(marker)!=1:
        raise RuntimeError("Native status return marker differs")
    source=source.replace(marker,replacement)
    marker='    history_choices=[("history_mode","exact_monotonic_reversals"),("native_steps",500),("use_event_stepping",True)]\n'
    replacement='    history_choices=[("history_mode","exact_monotonic_reversals"),("fiber_divisions",2),'+ ('("fiber_sectors",16),' if circular else '')+'("native_steps",500),("use_event_stepping",True)]\n'
    if source.count(marker)!=1:
        raise RuntimeError("Native performance-pilot marker differs")
    source=source.replace(marker,replacement)
    target=PEER/target_name
    compile(source,str(target),"exec")
    with target.open("x",encoding="utf-8",newline="\n") as stream:
        stream.write(source)
    print("Added "+target_name,flush=True)


add("tune_peer_native_history.py","tune_peer_native_history_v2.py","native_history_trial_","native_history_v2_trial_")
add("tune_peer_native_circular_history.py","tune_peer_native_circular_history_v2.py","native_circular_history_trial_","native_circular_history_v2_trial_",True)
source=(PEER/"tune_peer_native_routes_v3.py").read_text(encoding="utf-8")
source=source.replace('"tune_peer_native_history"','"tune_peer_native_history_v2"').replace('"tune_peer_native_circular_history"','"tune_peer_native_circular_history_v2"')
target=PEER/"tune_peer_native_routes_v4.py"
compile(source,str(target),"exec")
with target.open("x",encoding="utf-8",newline="\n") as stream:
    stream.write(source)
print("Added tune_peer_native_routes_v4.py; currentID40 controller unchanged",flush=True)
