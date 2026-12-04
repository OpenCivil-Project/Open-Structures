"""Archive optional output from the linear/modal verification suites. Source suites are never candidates."""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent
SUITES = ("linear_modal", "linear_modal_150")

def checked(path):
    root=Path(ROOT).absolute(); p=Path(path).absolute()
    if ".." in p.parts or p==root or not p.is_relative_to(root) or not p.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Path escapes validation suite: {p}")
    for node in (p,*p.parents):
        if node==root:break
        if node.is_symlink() or (node.exists() and getattr(os.lstat(node),"st_file_attributes",0)&0x400):
            raise ValueError(f"Linked path: {node}")
    if p.relative_to(root).parts[0] not in SUITES:raise ValueError(f"Not a generated verification suite: {p}")
    return p

def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def plan():
    groups=[]
    for name in SUITES:
        suite=checked(ROOT/name)
        if not suite.is_dir():continue
        work=[p for p in suite.iterdir() if p.name in {"work","__pycache__"} and p.is_dir()]
        old=[p for p in suite.iterdir() if p.name.startswith("baseline_before_") and p.is_dir()]
        for kind,dirs in (("scratch",work),("before_fix",old)):
            files=[checked(p) for d in dirs for p in sorted(checked(d).rglob("*")) if p.is_file()]
            if files:groups.append(dict(suite=suite,kind=kind,files=files,dirs=dirs))
        manifest=suite/"manifest.json";logs=[]
        for row in json.loads(manifest.read_bytes()) if manifest.is_file() else ():
            case=checked(suite/row["mf_file"]).parent;compare=case/"comparison.json"
            if not compare.exists():continue
            metrics=json.loads(compare.read_bytes())
            if metrics and all(isinstance(v,dict) and v.get("passed") is True for v in metrics.values()):
                logs.extend(checked(p) for p in sorted(case.glob("*.log")))
        if logs:groups.append(dict(suite=suite,kind="case_logs",files=logs,dirs=[]))
    return groups

def archive_group(group,stamp):
    suite=checked(group["suite"])
    final=checked(suite/"archives"/(group["kind"]+"_"+stamp+".zip"))
    stage=checked(final.with_suffix(".zip.tmp"));final.parent.mkdir(exist_ok=True)
    if final.exists():raise FileExistsError(final)
    paths=sorted(checked(p) for p in group["files"])
    hashes={p.relative_to(suite).as_posix():digest(p) for p in paths}
    with ZipFile(stage,"x",ZIP_DEFLATED) as z:
        for p,n in zip(paths,hashes):z.write(p,n)
        z.writestr("_archive_manifest.json",json.dumps(dict(original_paths_are_relative_to_suite=True,sha256=hashes)))
    lengths=[]
    with ZipFile(stage) as z:
        for n,h in hashes.items():
            payload=z.read(n)
            if hashlib.sha256(payload).hexdigest()!=h:raise ValueError(f"Archive differs: {n}")
            lengths.append(len(payload))
    for p,h in zip(paths,hashes.values()):
        if digest(checked(p))!=h:raise ValueError(f"Source changed while archiving: {p}")
    # A new name is reserved without overwriting any pre-existing archive, including on Windows.
    os.link(stage,final);stage.unlink()
    for p in paths:checked(p).unlink()
    for root in group["dirs"]:
        for d in sorted((d for d in checked(root).rglob("*") if d.is_dir()),key=lambda x:len(x.parts),reverse=True):
            if not any(checked(d).iterdir()):d.rmdir()
        if not any(checked(root).iterdir()):root.rmdir()
    return dict(archive=final.relative_to(ROOT).as_posix(),files=len(paths),bytes_archived=sum(lengths))

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--dry-run",action="store_true");args=p.parse_args(argv)
    groups=plan()
    if args.dry_run:
        for group in groups:print(group["kind"],len(group["files"]))
    else:
        stamp=datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        records=[archive_group(group,stamp) for group in groups]
        (ROOT/"tidy_report.json").write_text(json.dumps(dict(archives=records),indent=2))
    return 0

if __name__=="__main__":raise SystemExit(main())

