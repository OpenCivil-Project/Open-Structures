"""Use reviewed source-geometry native router; preserve earlier runner versions."""
from __future__ import annotations
import importlib
import sys
sys.dont_write_bytecode = True
import run_peer_specimen_unattended_v2 as schema


def native_fallback(folder, result, circular_adapter=None):
    router = importlib.import_module("tune_peer_native_routes")
    route, shape = router.route_for(folder)
    if route == "circular":
        # Current live allocation is rectangular31-253. Circular source order
        # starts254; this controller never starts circular fallback early.
        with (schema.original.PEER / "specimens_manifest.csv").open(encoding="utf-8", newline="") as handle:
            import csv
            sid = next(int(row["id"]) for row in csv.DictReader(handle) if row["folder"] == folder.name)
        if sid < 254:
            result = dict(result)
            result.update(status="needs_native_route", reason=str(result.get("reason", "")) +
                          "; reviewed circular native route deferred until circular/spiral phase; actual shape " + str(shape))
            return result
    return router.tune(folder, max_trials=25, specimen_timeout=1800, trial_timeout=120, prior_status=result)


schema.original.native_fallback = native_fallback


if __name__ == "__main__":
    schema.original.main()
