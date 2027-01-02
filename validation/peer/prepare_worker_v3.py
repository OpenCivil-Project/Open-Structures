"""Add support-aware compact export without changing older worker files."""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
root = Path(__file__).resolve().parent
source = (root / "run_peer_trial_compact_v2.py").read_text(encoding="utf-8")
old = '            length = data["nodes"][1]["z"]\n'
new = '''            nodes_by_id = {node["id"]: node for node in data["nodes"]}
            control_node = nodes_by_id[int(cases["Cyclic"]["nl_params"]["disp_control_node_id"])]
            support_node = nodes_by_id[1]
            support = [float(support_node[axis]) for axis in ("x", "y", "z")]
            length = sum((float(control_node[axis]) - float(support_node[axis])) ** 2 for axis in ("x", "y", "z")) ** 0.5
            # Shift aggregate moments from global origin to the specimen support.
            support_bases = []
            for base in bases:
                corrected = list(base)
                rx, ry, rz = support
                fx, fy, fz = base[:3]
                corrected[3] -= ry * fz - rz * fy
                corrected[4] -= rz * fx - rx * fz
                corrected[5] -= rx * fy - ry * fx
                support_bases.append(corrected)
            metrics["material_warnings"] = list(getattr(converter._nl_builder, "warnings", []))
            metrics["monitor_warnings"] = list(getattr(info.get("monitor"), "warnings", []))
            metrics["equivalent_length_m"] = length
'''
if source.count(old) != 1:
    raise ValueError("Unexpected length export block")
source = source.replace(old, new)
source = source.replace('forces = [-base[4] / length for base in bases]', 'forces = [-base[4] / length for base in support_bases]')
source = source.replace('"base_reaction": bases}', '"base_reaction": support_bases}')
with (root / "run_peer_trial_compact_v3.py").open("x", encoding="utf-8", newline="\n") as stream:
    stream.write(source)
print("Added support-aware run_peer_trial_compact_v3.py")
