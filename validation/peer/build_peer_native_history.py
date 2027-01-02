"""Future native builders with exact reversal/hold control-history option.

Full experimental reference curves and measured source fields are unchanged.
This changes control vertices only; numerical integration resolution may change.
"""
from __future__ import annotations
import copy
import importlib
import math
from pathlib import Path
import sys

sys.dont_write_bytecode=True
PEER=Path(__file__).resolve().parent
sys.path.insert(0,str(PEER))


def exact_reversal_hold_indices(history):
    values=list(history)
    if not all(math.isfinite(float(value)) for value in values):
        raise ValueError("Control history contains nonfinite displacement")
    if len(values)<3:
        return list(range(len(values)))
    return [0]+[i for i in range(1,len(values)-1)
        if (values[i]-values[i-1])*(values[i+1]-values[i])<=0]+[len(values)-1]


class HistoryBuilder:
    def __init__(self,module_name):
        self.module_name=module_name
        self._base=None

    @property
    def base(self):
        if self._base is None:
            self._base=importlib.import_module(self.module_name)
        return self._base

    def __getattr__(self,name):
        return getattr(self.base,name)

    def parameter_defaults(self,spec_or_folder):
        return dict(self.base.parameter_defaults(spec_or_folder),history_mode="full")

    def build_model(self,folder,parameters=None):
        supplied=dict(parameters or {})
        mode=supplied.pop("history_mode","full")
        if mode not in ("full","exact_monotonic_reversals"):
            raise ValueError("Unknown native control history_mode")
        model=self.base.build_model(folder,supplied)
        validation=model["peer_validation"]
        validation["trial_parameters"]["history_mode"]=mode
        cyclic=next(case for case in model["load_cases"] if case["name"]=="Cyclic")
        full=list(cyclic["nl_params"]["disp_history"])
        indices=list(range(len(full))) if mode=="full" else exact_reversal_hold_indices(full)
        controls=[full[i] for i in indices]
        if not controls:
            raise ValueError("Native control history is empty")
        holds_before=sum(a==b for a,b in zip(full,full[1:]))
        holds_after=sum(a==b for a,b in zip(controls,controls[1:]))
        reversal_indices=[i for i in range(1,len(full)-1) if (full[i]-full[i-1])*(full[i+1]-full[i])<0]
        if holds_before!=holds_after or not set(reversal_indices).issubset(indices):
            raise ValueError("Exact history mapping lost a hold/reversal")
        reference_before=copy.deepcopy(model["reference_curves"])
        cyclic["nl_params"]["disp_history"]=controls
        cyclic["opensees"]["disp_history"]=list(controls)
        if model["reference_curves"]!=reference_before:
            raise ValueError("Native control mapping altered the experimental reference")
        validation["history_controls"]={"mode":mode,"full_targets":len(full),"retained_targets":len(controls),
            "removed_strict_monotonic_interior_targets":len(full)-len(controls),"retained_source_control_indices":indices,
            "reversal_count":len(reversal_indices),"hold_pairs_preserved":holds_after,"reference_curve_unchanged":True,
            "note":"Only strictly monotonic interior control targets removed; no smoothing, tolerance threshold or source resampling. Native internal step resolution can change; comparison retains all experimental reference points."}
        validation["constitutive_assumptions"].append("history_mode is a numerical control choice. exact_monotonic_reversals retains every original reversal and all repeated/held displacement targets, plus first/last. It preserves the same quasistatic geometric displacement trajectory; solver subdivision and fiber-history integration resolution can change. The full original experiment/reference curve remains the comparison target. No hold time is invented; native static history already removes zero-length segments internally.")
        return model


rectangular=HistoryBuilder("build_peer_native_v2")
circular=HistoryBuilder("build_peer_native_circular")
