"""Isolated zeroLength analyses of the unmodified, actual specimen envelope tables."""
import bisect
import json
import math
from pathlib import Path
import sys

from validation.peerV3 import source_model as source
from validation.peerV3.prepare_specimen import _manifest_row
from validation.peerV3.runtime import HERE, LOCK, digest, require_runtime
from core.opensees_port import os_materials as materials
from core.opensees_port.os_nonlinear import NonlinearSectionBuilder


def verify():
    runtime = require_runtime()
    folder = source.PEER_ROOT / _manifest_row(3)["folder"]
    model = source.build_model(source.load_specimen(folder))
    concrete = model["materials"][0]["nonlinear"]
    concrete["os_concrete_model"] = "ConfinementEnvelope"
    from validation.peerV3.confinement_geometry import apply_geometry, manual_evidence
    apply_geometry(model, source.load_specimen(folder), 3, {"metadata.txt": digest(folder/"metadata.txt")},
                   manual_evidence(HERE.parents[1]))
    import openseespy.opensees as ops
    checks = []
    for calculator in ("Mander", "ModifiedKentPark", "SaatciogluRazvi"):
        concrete["os_confinement_model"] = calculator
        plan = NonlinearSectionBuilder(model).plan_section("PEER_section")
        for role in ("cover", "core"):
            ctx = plan.concrete[role]["params"]
            points = ctx["envelope_points"]
            xs, ys = map(list, zip(*points))
            assert len(xs) > 64 and all(b > a for a, b in zip(xs, xs[1:]))
            def emit(engine, tag):
                return materials.emit_material(engine, "concrete", "ConfinementEnvelope", tag, ctx)
            ops.wipe()
            emit(ops, 1)
            ops.testUniaxialMaterial(1)
            for x, y in points:
                ops.setStrain(x)
                assert math.isclose(ops.getStress(), y, rel_tol=2e-9, abs_tol=1e-4)
            # Every knot AND every midpoint, unload/reload and zero-tangent tail.
            midpoints = [(a+b)/2 for a, b in zip(xs, xs[1:])]
            path = [0., *reversed(xs), *midpoints, xs[-1], xs[0], 0.]
            strain, stress, ok = materials.run_uniaxial(emit, path)
            assert ok and len(stress) == len(path)
            worst = 0.
            for target, x, actual in zip(path, strain, stress):
                assert math.isclose(x, target, abs_tol=1e-13)
                i = max(0, min(len(xs)-2, bisect.bisect_right(xs, x)-1))
                expected = ys[i] + (ys[i+1]-ys[i])*(x-xs[i])/(xs[i+1]-xs[i])
                worst = max(worst, abs(actual-expected))
            assert worst < 1e-4, (calculator, role, worst)
            checks.append(dict(calculator=calculator, role=role, points=len(xs),
                               analysis_steps=len(path)-1, max_stress_difference_Pa=worst))
    report = {"specimen_id": 3, "runtime": runtime, "lock_sha256": digest(LOCK), "checks": checks,
              "point_count_changed": False, "native_material": "ElasticMultiLinear",
              "upstream_fix": "https://github.com/zhuminjie/OpenSeesPy/commit/673444ff718a85febb2fde3ca7f47240be34a5ed"}
    return report


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2, allow_nan=False))
