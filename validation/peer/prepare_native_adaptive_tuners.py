"""Add adaptive/coop native controllers; preserve all running helper files."""
import sys
sys.dont_write_bytecode=True
from pathlib import Path

PEER=Path(__file__).resolve().parent


def add_controller(source_name,target_name,old_prefix,new_prefix,old_final,new_final):
    source=(PEER/source_name).read_text(encoding="utf-8")
    if source_name=="tune_peer_native.py":
        changes=[('from run_peer_native_compact import run as run_native_worker','from run_peer_native_compact_v2 import run as run_native_worker'),
            ('trial_timeout=600,prior_status=None','trial_timeout=120,prior_status=None'),
            ('or not 0<trial_timeout<=600:','or not 0<trial_timeout<=120:'),
            ('<=600 seconds/analysis','<=120 seconds/analysis'),
            ('parser.add_argument("--trial-timeout",type=float,default=600)','parser.add_argument("--trial-timeout",type=float,default=120)')]
        for old,new in changes:
            if old not in source:
                raise RuntimeError("Missing adaptive marker: "+old)
            source=source.replace(old,new)
    source=source.replace(old_prefix,new_prefix).replace(old_final,new_final)
    signature='trial_timeout=120,prior_status=None):'
    if source.count(signature)!=1:
        raise RuntimeError("Unexpected adaptive tune signature")
    source=source.replace(signature,'trial_timeout=120,prior_status=None,stop_request=None):')
    marker='    def elapsed():\n'
    if source.count(marker)!=1:
        raise RuntimeError("Unexpected elapsed marker")
    source=source.replace(marker,'    def cooperative_stop():\n        return stop_request is not None and Path(stop_request).exists()\n'+marker)
    source=source.replace('if count>=max_trials or time.monotonic()>=deadline:', 'if count>=max_trials or time.monotonic()>=deadline or cooperative_stop():')
    marker='    choices=[('
    if source.count(marker)!=1:
        raise RuntimeError("Unexpected native choice menu")
    source=source.replace(marker,'    numerical_choices=[] if any(record["metrics"].get("complete") for record in active) else [("iter_conv_tol",1e-4),("use_line_search",True),("max_nr_iter",120)]\n    choices=numerical_choices+['+'(')
    marker='    status=selection_status()\n'
    replacement='''    status=selection_status()
    status["cooperative_stop_requested"]=cooperative_stop()
    if cooperative_stop() and status.get("curve_error") is None:
        status["status"]="needs_native_route"
        status["reason"]="Native controller stopped cooperatively after its owned trial; full-curve scoring remains unavailable and shared budgets are retained for resume"
'''
    if source.count(marker)!=1:
        raise RuntimeError("Unexpected native status marker")
    source=source.replace(marker,replacement)
    target=PEER/target_name
    compile(source,str(target),"exec")
    with target.open("x",encoding="utf-8",newline="\n") as stream:
        stream.write(source)
    print("Added "+target_name,flush=True)


add_controller("tune_peer_native.py","tune_peer_native_adaptive.py","native_v2_trial_","native_adaptive_trial_","MODEL_best_native_v2","MODEL_best_native_adaptive")
add_controller("tune_peer_native_circular.py","tune_peer_native_circular_adaptive.py","native_circular_v1_trial_","native_circular_adaptive_trial_","MODEL_best_native_circular","MODEL_best_native_circular_adaptive")
source=(PEER/"tune_peer_native_routes.py").read_text(encoding="utf-8")
source=source.replace('"tune_peer_native"','"tune_peer_native_adaptive"').replace('"tune_peer_native_circular"','"tune_peer_native_circular_adaptive"')
source=source.replace('trial_timeout=120,prior_status=None):','trial_timeout=120,prior_status=None,stop_request=None):')
source=source.replace('controller.tune(folder,max_trials,specimen_timeout,trial_timeout,prior_status)','controller.tune(folder,max_trials,specimen_timeout,trial_timeout,prior_status,stop_request)')
target=PEER/"tune_peer_native_routes_v2.py"
compile(source,str(target),"exec")
with target.open("x",encoding="utf-8",newline="\n") as stream:
    stream.write(source)
print("Added tune_peer_native_routes_v2.py; existing controllers and active analyses unchanged",flush=True)
