"""Read-only metadata and actual native-loader preflight; never runs an analysis."""
import sys
sys.dont_write_bytecode = True
import argparse
import builtins
import csv
import io
import json
from pathlib import Path

PEER = Path(__file__).resolve().parent
sys.path.insert(0,str(PEER))
import build_peer_native as builder
sys.path.insert(0,str(builder.REPOSITORY / "core"))
from data_manager import DataManager
from hinge_loader import build_hinge_elements


def check(folder):
    model = builder.build_model(folder)
    original_open = builtins.open
    model_text = json.dumps(model,allow_nan=False)
    try:
        def read_model(path,*args,**kwargs):
            if str(path) == "__native_preflight_memory__":
                return io.StringIO(model_text)
            return original_open(path,*args,**kwargs)
        builtins.open = read_model
        dm = DataManager("__native_preflight_memory__")
    finally:
        builtins.open = original_open
    dm.process_all("Cyclic")
    hinges = build_hinge_elements(dm)
    if len(hinges) != 1 or "1" not in hinges:
        raise ValueError("Actual loader did not produce the one assigned fiber hinge")
    fs = hinges["1"]["fiber_section"]
    if fs.hysteresis is None or not fs.takeda_mask.all():
        raise ValueError("Actual native loader did not attach Takeda for all fibers")
    expected = model["hinge_properties"][0]["fibers"]
    if fs.n_fibers != len(expected):
        raise ValueError("Actual native loader changed the fiber count")
    measured = model["peer_validation"]["measured_geometry_materials"]
    return {"status":"native_loader_ready_not_analyzed","fibers":fs.n_fibers,"all_takeda":True,
            "hinge_length_m":hinges["1"]["length"],"geometry":model["peer_validation"]["geometry_invariants"],
            "corners":{"diameter_m":measured["corner_d"],"fy_Pa":measured["corner_fy"],"fu_Pa":measured["corner_fu"]},
            "intermediate":{"diameter_m":measured["intermediate_d"],"fy_Pa":measured["intermediate_fy"],"fu_Pa":measured["intermediate_fu"]},
            "directional_clear_cover_m":[measured["cover_b"],measured["cover_h"]],
            "source_facts":model["peer_validation"]["source_facts"],"parameters":model["peer_validation"]["trial_parameters"]}


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--start",type=int,default=1)
    parser.add_argument("--end",type=int,default=253)
    parser.add_argument("--output",required=True)
    args=parser.parse_args()
    output=(PEER/args.output).resolve()
    if not output.is_relative_to(PEER) or output.exists():
        raise ValueError("Preflight report must be a new file under validation/peer")
    manifest=list(csv.DictReader((PEER/"specimens_manifest.csv").open(encoding="utf-8-sig")))
    report=[]
    for row in manifest:
        if not args.start<=int(row["id"])<=args.end:
            continue
        record={"id":int(row["id"]),"folder":row["folder"]}
        try:
            record.update(check(PEER/row["folder"]))
        except Exception as exc:
            record.update(status="mapping_not_ready_not_analyzed",reason=type(exc).__name__+": "+str(exc))
        report.append(record)
        print(json.dumps({key:record[key] for key in ("id","status","reason") if key in record}),flush=True)
    with output.open("x",encoding="utf-8",newline="\n") as stream:
        json.dump({"analysis_run":False,"route":"native custom fibers, reported rectangles only","specimens":report},stream,ensure_ascii=False,indent=2,allow_nan=False)
        stream.write("\n")
    print(json.dumps({"output":str(output),"checked":len(report),"native_loader_ready":sum(row["status"]=="native_loader_ready_not_analyzed" for row in report)}),flush=True)
