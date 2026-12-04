"""Run an exported OpenSees package using its traveling OpenCivil core files."""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys


def _progress(message, percent):
    print(message, flush=True)


def main(argv=None):
    package = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Run the OpenSees cases in this exported model folder.")
    parser.add_argument("--case", action="append", dest="case_names", help="Run a selected exported case; repeat for multiple cases.")
    parser.add_argument("--output-dir", type=Path, help="Results directory (default: this export's results folder).")
    parser.add_argument("--list-cases", action="store_true", help="List exported cases without running an analysis.")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("schema_version") != 1:
            raise ValueError("Unsupported export manifest version.")
        cases = manifest["cases"]
        by_name = {case["name"]: case for case in cases}
        if args.case_names:
            unknown = [name for name in args.case_names if name not in by_name]
            if unknown:
                raise ValueError("Case was not selected for this export: " + ", ".join(unknown))
            cases = [by_name[name] for name in dict.fromkeys(args.case_names)]
        if args.list_cases:
            for case in cases:
                print(f"{case['name']} ({case['type']})")
            return 0
        model_path = package / manifest["model_file"]
        model = json.loads(model_path.read_text(encoding="utf-8"))
        if (model.get("info") or {}).get("analysis_engine") != "opensees":
            raise ValueError("The exported model must use the OpenSees engine.")
        runtime = package / "runtime"
        sys.path[:0] = [str(runtime), str(runtime / "core/solver"),
                       str(runtime / "core/solver/linear_static"),
                       str(runtime / "core/solver/modal"), str(runtime / "core/opensees_port")]
        # OpenSeesPy is the only solver used; no OpenCivil installation or GUI.
        import openseespy.opensees as ops
        from core.opensees_port.OS_OP import run_opensees_linear_static, run_opensees_nonlinear_static
        from core.units import unit_registry
        units = (model.get("info") or {}).get("units")
        if units:
            unit_registry.set_unit_system(units)
        output = (args.output_dir or package / "results").expanduser().resolve()
        output.mkdir(parents=True, exist_ok=True)
        print(f"OpenSees {ops.version()} | {len(cases)} selected case(s)", flush=True)
        outcomes = []
        for case in cases:
            filename = case["result_file"]
            if Path(filename).name != filename:
                raise ValueError("Result filename must stay inside the output directory.")
            result_path = output / filename
            print(f"\nRunning {case['name']} ({case['type']})", flush=True)
            try:
                if case["type"] == "Linear Static":
                    run_opensees_linear_static(copy.deepcopy(model), str(result_path), case["name"], _progress)
                elif case["type"] == "Nonlinear Static":
                    run_opensees_nonlinear_static(copy.deepcopy(model), str(result_path), case["name"], _progress)
                elif case["type"] == "Modal":
                    from core.solver.modal.modal_engine import run_modal_analysis
                    run_modal_analysis(str(model_path), str(result_path), case["name"], _progress)
                elif case["type"] == "Buckling":
                    from core.opensees_port.os_buckling import run_opensees_buckling
                    run_opensees_buckling(copy.deepcopy(model), str(result_path), case["name"], _progress)
                else:
                    raise ValueError(f"Unsupported case type: {case['type']}")
                result = json.loads(result_path.read_text(encoding="utf-8"))
                state = "complete"
                if (result.get("info") or {}).get("analysis_outcome"):
                    state=result["info"]["analysis_outcome"]
                elif result.get("status") != "SUCCESS":
                    state = "failed"
                elif (result.get("info") or {}).get("failed_steps"):
                    state = "incomplete"
                entry = {"name": case["name"], "status": state, "result_file": filename}
                preloads = [rec for rec in (result.get("info") or {}).get("verified_cases", ())
                            if rec.get("role") == "internal preload" and rec.get("status") == "balanced"
                            and rec.get("checked_increments", 0) > 0]
                if preloads:
                    entry["verified_preloads"] = preloads
                outcomes.append(entry)
            except Exception as exc:
                details = (exc.get_details() if callable(getattr(exc, "get_details", None))
                           else {"message": str(exc), "exception": type(exc).__name__})
                result_path.write_text(json.dumps({"status": "FAILED", "error": details}, indent=2) + "\n", encoding="utf-8")
                outcomes.append({"name": case["name"], "status": "failed", "result_file": filename,
                                 "error": str(exc)})
                print(f"Failed: {exc}", file=sys.stderr, flush=True)
        done = sum(c["status"]=="complete" for c in outcomes)
        batch = "complete" if done==len(outcomes) else "partial success" if done else "failed"
        summary = {"status":batch, "completed":done, "failed":len(outcomes)-done, "finished_utc": datetime.now(timezone.utc).isoformat(), "engine": "opensees", "cases": outcomes}
        (output / "run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\nBatch {batch}: {done}/{len(outcomes)} completed. Results: {output}", flush=True)
        return 0 if all(case["status"] == "complete" for case in outcomes) else 1
    except (ImportError, OSError, ValueError, KeyError) as exc:
        print(f"OpenSees export could not run: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
