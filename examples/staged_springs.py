"""Create/run the analytical 100/0 -> 125/25 staged spring example.

python examples/staged_springs.py --backend native --directory <output folder>
The output is generated user data; it is not a checked-in result fixture.
"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.staged_analysis import new_stage
from core.solver.staged_analysis import run_staged_analysis


def build_model(backend):
    stiffness = [[1000. if i == j == 0 else 0. for j in range(6)] for i in range(6)]
    first, second, third = (new_stage(name) for name in
        ("Load first spring", "Install second spring", "Add 50"))
    second["actions"] = [{"op": "activate", "targets": ["links:2"]}]
    load = {"type": "nodal", "pattern": "P", "node_id": 1,
            "fx": 100., "fy": 0., "fz": 0., "mx": 0., "my": 0., "mz": 0.}
    third["actions"] = [{"op": "load", "id": "load:0", "value": {**load, "fx": 150.}}]
    return {"info": {"name": "staged_springs", "analysis_engine": backend, "active_dofs": [True] * 6},
        "grid": {"x_lines": [0.], "y_lines": [0.], "z_lines": [0.]},
        "nodes": [{"id": 1, "x": 0., "y": 0., "z": 0.,
                   "restraints": [False, True, True, True, True, True]}],
        "elements": [], "materials": [], "sections": [], "constraints": [],
        "link_properties": [{"name": "Elastic spring", "stiffness": stiffness,
                             "is_fixed": [False] * 6, "weight": 0.}],
        "links": [{"id": i, "nodes": [1], "prop_name": "Elastic spring", "beta": 0.} for i in (1, 2)],
        "loads": [load], "load_patterns": [{"name": "P", "type": "Other", "sw_mult": 0.}],
        "load_cases": [{"name": "Assembly", "type": "Staged Analysis", "loads": [["P", 1.]],
                        "staged_initial_active": ["links:1"], "stages": [first, second, third]}]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("native", "opensees"), default="native")
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    path = args.directory / "staged_springs.mf"
    out = args.directory / "staged_springs_Assembly_results.json"
    path.write_text(json.dumps(build_model(args.backend), indent=2), encoding="utf-8")
    if not run_staged_analysis(str(path), str(out), "Assembly", lambda message, pct: print(message)):
        raise SystemExit(f"Analysis failed; inspect {out}")
    result = json.loads(out.read_text(encoding="utf-8"))
    for stage in result["stages"]:
        forces = stage["results"]["link_forces"]
        # Native links list the active joint first; OpenSees ground links list it second.
        index = 0 if args.backend == "native" else 6
        print(stage["name"], {key: value[index] for key, value in forces.items()})


if __name__ == "__main__":
    main()
