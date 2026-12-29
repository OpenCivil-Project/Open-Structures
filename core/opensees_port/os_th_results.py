"""Read-only Time History result selectors. No OpenSees or Qt dependency."""
from pathlib import Path
import numpy as np


def is_opensees_th(info):
    return isinstance(info, dict) and info.get("engine") == "opensees" and info.get("type") == "Time History"


def is_native_th(info):
    return isinstance(info, dict) and info.get("engine") == "native" and info.get("type") == "Time History"


def is_direct_th(info):
    return is_opensees_th(info) or is_native_th(info)


def nearest_time(times, target):
    """Index of the closest recorded instant, including a partial last increment."""
    from bisect import bisect_left
    i = bisect_left(times, target)
    if i == 0 or i == len(times):
        return max(0, min(i, len(times) - 1))
    return i if times[i] - target < target - times[i - 1] else i - 1


def history_file(result, json_path):
    name = result.get("history_path")
    if not name:
        return None
    path = Path(name)
    adjacent = Path(json_path).with_name(path.name)
    return adjacent if adjacent.is_file() else path


def force_state(results, selection):
    from core.opensees_port.os_force_recovery import select_opensees_force_state
    if is_opensees_th(results.get("info")) and selection in ("min","max","abs"):
        return {"opensees_forces":results["opensees_forces_"+selection]}
    return select_opensees_force_state(results,selection)


def diagram(results, selection, record, stations):
    from core.opensees_port.os_force_recovery import recover_member_forces
    if is_opensees_th(results.get("info")) and selection in ("min","max","abs"):
        return {k:np.asarray(v) if k!="L_clear" else v for k,v in record.items()}
    return recover_member_forces(record,num_stations=stations)

