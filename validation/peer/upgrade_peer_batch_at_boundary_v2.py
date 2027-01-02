"""Preserve an actual failed worker attempt even if it exits without metrics."""
from __future__ import annotations
from pathlib import Path
import sys
sys.dont_write_bytecode = True

_source = (Path(__file__).resolve().parent / "upgrade_peer_batch_at_boundary.py").read_text(encoding="utf-8")
_before = '''            elif not timed_out:
                # V5 can recover this unlogged, unrun model under the shared budget.
                log("worker_exited_without_metrics", {"model": model.name, "invented_metrics": False})'''
_after = '''            elif not timed_out:
                # An actual analysis was attempted; preserve its failed slot/time.
                # Curve and energy remain absent rather than inventing a result.
                new_json(metrics_path, {"model": model.name, "complete": False, "coverage": None,
                    "curve_error": None, "energy_error": None,
                    "elapsed_seconds": max(0.0, time.time()-epoch(child)),
                    "elapsed_measurement": "worker creation to observed exit",
                    "analysis_attempted": True, "output_mode": "curve_and_metrics_only",
                    "reason": "Actual captured worker exited without metrics during safe parent upgrade; no full curve scored",
                    "guard": Path(__file__).name, "worker_created_filetime": child.created})
                log("recorded_actual_failed_worker", {"model": model.name, "invented_curve_or_energy": False})'''
if _source.count(_before) != 1:
    raise RuntimeError("Reviewed budget recovery site changed")
exec(compile(_source.replace(_before, _after), str(Path(__file__)), "exec"), globals())
