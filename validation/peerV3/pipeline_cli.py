"""Prepare, inspect or operate one prospective PEER pipeline."""
import argparse
import json
import os
from pathlib import Path
import sys
from validation.peerV3.pipeline_common import ROOT, GENERATIONS, LABEL, read, write, generation, verify, prepare, digest
from validation.peerV3.pipeline_runner import controller, execute_specimen, dry_plan

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("blind","v4"));p.add_argument("action",choices=("prepare","verify","status","run","plan","smoke","compare"))
    p.add_argument("--scratch",type=Path);p.add_argument("--ids",type=int,nargs="+",default=[])
    p.add_argument("--assumed-bond",action="store_true")
    a=p.parse_args();mode,action={"v4":"calib","blind":"blind"}[a.mode],a.action;root=generation(mode)
    if not (sys.flags.ignore_environment and sys.flags.isolated):
        raise RuntimeError("An isolated qualified interpreter is required")
    if a.assumed_bond and mode!="calib":p.error("Only the optional calibration branch permits an assumed connection")
    if action=="run":controller(mode,a.assumed_bond);return
    if action=="compare":
        if mode!="calib" or a.assumed_bond or a.scratch or a.ids:p.error("Use v4 compare")
        from validation.peerV3.pipeline_runner import report
        verify(mode)
        if (generation("blind")/"pins.json").exists():
            verify("blind");report(mode,root)
        print(json.dumps({"comparison":str(root/"results"/"BLIND_vs_CALIBRATED.csv"),
              "available":(root/"results"/"BLIND_vs_CALIBRATED.csv").is_file()}));return
    if action in ("prepare","verify","status"):
        out=prepare(mode) if action=="prepare" else verify(mode,native=action=="verify")
        if action=="status":
            c=out["controller"]
            from validation.peerV3.pipeline_runner import alive
            out["controller_alive"]=bool(c and alive(c["pid"],c["created"]))
            out["stale_controller_record"]=bool(c and not out["controller_alive"])
    else:
        if a.scratch is None or not a.scratch.resolve().is_relative_to((ROOT/"scratch").resolve()):
            p.error("Scratch verification requires a new directory under repo scratch")
        if a.scratch.exists():raise FileExistsError("Preserving existing scratch evidence: "+str(a.scratch))
        if action=="plan":
            if mode!="calib" or len(set(a.ids))<2:p.error("Use v4 plan and at least two specimen IDs")
            out={"label":LABEL[mode],"planned_rows":dry_plan(a.ids,a.scratch,a.assumed_bond),"analyses":0}
        else:
            if mode!="blind" or not a.ids:p.error("Use blind smoke and specimen IDs")
            verify(mode);manifest=read(root/"manifest.json");out={}
            for sid in a.ids:
                pin=manifest["specimens"][str(sid)]
                out[sid]=execute_specimen(mode,sid,root/pin["baseline"],pin["baseline_sha256"],a.scratch/f"{sid:03d}",False,lambda *args:None)
            write(a.scratch/"smoke.json",out,create=True)
    print(json.dumps(out,indent=2,allow_nan=False),flush=True)

if __name__=="__main__":main()

