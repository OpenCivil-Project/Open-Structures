"""Own one native child directly, with120s cap and scoped numeric thread limits."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.dont_write_bytecode=True
PEER=Path(__file__).resolve().parent
REPOSITORY=PEER.parents[1]
RUNTIME=REPOSITORY/".agent"/"runtime312"/"python.exe"
WORKER=PEER/"run_peer_native_compact.py"


def run(model_path,timeout_seconds=120):
    path=Path(model_path).resolve()
    if not path.is_relative_to(PEER) or path.parent.name!="trials" or path.parent.parent.name!="model":
        raise ValueError("Only validation/peer specimen model/trials files may run")
    metrics_path=path.with_name(path.stem+"_compact_metrics.json")
    curve_path=path.with_name(path.stem+"_curve.csv")
    if metrics_path.exists() or curve_path.exists():
        raise FileExistsError("Existing native trial outputs are protected")
    allowed=min(120.0,float(timeout_seconds))
    if allowed<=0:
        raise ValueError("Remaining native analysis budget must be positive")
    # Scoped to this child; never print or persist the inherited environment.
    environment=os.environ.copy()
    for name in ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS","NUMEXPR_NUM_THREADS","BLIS_NUM_THREADS","OMP_THREAD_LIMIT"):
        environment[name]="1"
    started=time.monotonic()
    process=subprocess.Popen([str(RUNTIME),"-B",str(WORKER),str(path),"--worker"],cwd=str(REPOSITORY),
        env=environment,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    expired=False
    try:
        process.wait(timeout=allowed)
    except subprocess.TimeoutExpired:
        expired=True
        process.kill()
        process.wait()
    if metrics_path.exists():
        return json.loads(metrics_path.read_text(encoding="utf-8"))
    metric={"model":path.name,"complete":False,"engine_route":"native_custom_finite_fiber_hinge",
        "output_mode":"curve_and_metrics_only","elapsed_seconds":time.monotonic()-started,
        "model_sha256":hashlib.sha256(path.read_bytes()).hexdigest(),"numeric_threads_per_library":1,
        "reason":f"Native analysis exceeded its {allowed:g}-second remaining limit and was killed; no full curve scored" if expired
            else f"Native child exited {process.returncode} without compact metrics"}
    with metrics_path.open("x",encoding="utf-8",newline="\n") as stream:
        json.dump(metric,stream,indent=2,allow_nan=False); stream.write("\n")
    return metric


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("model")
    parser.add_argument("--timeout",type=float,default=120)
    args=parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(run(args.model,args.timeout),ensure_ascii=False,allow_nan=False),flush=True)
