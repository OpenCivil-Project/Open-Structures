"""Control tolerance for exact terminal attempts in opt-in path controllers."""
import math
import sys


def terminal_control_tolerance(requested, target, current):
    requested=float(requested)
    target,current=float(target),float(current)
    if not math.isfinite(requested) or requested<=0 or not math.isfinite(target) or not math.isfinite(current):
        raise ValueError('Terminal control values and positive tolerance must be finite')
    # Metres: keep a small absolute floor while allowing representable error
    # when the absolute control displacement itself has a large magnitude.
    exact=1e-12+16*sys.float_info.epsilon*max(abs(target),abs(current))
    return min(requested,exact)
