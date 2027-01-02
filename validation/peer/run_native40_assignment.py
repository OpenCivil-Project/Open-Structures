"""Authorized bounded native ID40 assignment; queue one new compact result."""
import csv
import json
import os
from pathlib import Path
import sys
import uuid

sys.dont_write_bytecode=True
PEER=Path(__file__).resolve().parent
sys.path.insert(0,str(PEER))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    print("NATIVE40 PID "+str(os.getpid()),flush=True)
    from tune_peer_native_routes import tune
    manifest=list(csv.DictReader((PEER/"specimens_manifest.csv").open(encoding="utf-8-sig")))
    folder=PEER/next(row["folder"] for row in manifest if int(row["id"])==40)
    result=tune(folder,max_trials=25,specimen_timeout=1800,trial_timeout=120)
    queue=PEER/"parallel_results"
    queue.mkdir(exist_ok=True)
    output=queue/("id040_"+uuid.uuid4().hex+".json")
    with output.open("x",encoding="utf-8",newline="\n") as stream:
        json.dump({"id":40,"result":result,"next_id":41,"owner":"native40"},stream,ensure_ascii=False,indent=2,allow_nan=False)
        stream.write("\n")
    print("QUEUED "+str(output),flush=True)


if __name__=="__main__":
    main()
