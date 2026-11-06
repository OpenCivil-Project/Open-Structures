"""Non-gating timings and explicit frozen-original-fixture generation.

Run from the repository root using the existing build interpreter. Fixture
recording is intentionally allowed only before any performance source changes.
"""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/"tests"))

from solid_performance_support import (
    assembly_case, median_seconds, record_original_fixtures, scalar_assemble,
    short_run, source_provenance,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record-goldens", action="store_true")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.record_goldens:
        print(json.dumps(record_original_fixtures(), indent=2), flush=True)
        return
    report = dict(provenance=source_provenance(), workload="six-Tet10 curved damaged concrete with two embedded steel segments",
                  timings={})
    for geometric in (False, True):
        name = "total_lagrangian_keast14" if geometric else "small_strain_keast14"
        solver, u = assembly_case(curved=True, geometric=geometric, damaged=True)
        element, dofs = solver.elements[0], solver.dofs[0]
        element_time = median_seconds(lambda: element.evaluate(u[dofs]), args.repeats)
        scalar_time = median_seconds(lambda: scalar_assemble(solver, u), args.repeats)
        selected_time = median_seconds(lambda: solver.assemble(u), args.repeats)
        report["timings"][name] = dict(scalar_element_ms=element_time*1000,
                                      scalar_assembly_ms=scalar_time*1000,
                                      selected_assembly_ms=selected_time*1000)
    report["timings"]["short_displacement_control"] = {
        "selected_seconds": median_seconds(lambda: short_run(False), args.repeats),
        "scalar_assembly_seconds": median_seconds(lambda: short_run(False, scalar=True), args.repeats),
    }
    text = json.dumps(report, indent=2)
    print(text, flush=True)
    if args.output:
        args.output.write_text(text+"\n", encoding="utf-8")


if __name__ == "__main__":
    main()
