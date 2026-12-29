"""
Plot Function Data Layer — OpenCivil Time History Plot System.

Generalized so any analysis type (LTHA now, later nonlinear/pushover/IDA)
can plug results in by implementing the PlotFunctionSource interface. The
dialog/canvas layer never touches raw npz/json — it only ever asks a
PlotFunctionSource for (time, values, label).

Data assumptions (LTHA v1, per ltha_engine.py):
    <case>_LTHA_history.npz holds full per-step time series:
        node_<id>              -> relative displacement   (n_steps, 6)
        vel_node_<id>          -> relative velocity        (n_steps, 6)
        acc_node_<id>          -> relative acceleration    (n_steps, 6)
        reac_node_<id>         -> reaction history, restrained nodes only
        base_reaction_history  -> total base reaction      (n_steps, 6)

    <case>_results.json holds:
        info: {dt, n_steps, directions, case_name, type}
        accel_history: {direction: [n_steps]}   ground motion, m/s^2

OpenSees direct integration records a separate archive with actual step times,
member end forces and energy terms. OpenSeesTHCaseData reads that archive.
"""

import json
import numpy as np

DOF_INDEX = {"UX": 0, "UY": 1, "UZ": 2, "RX": 3, "RY": 4, "RZ": 5}
DOF_LABELS = list(DOF_INDEX.keys())
DIR_TO_DOF = {"X": "UX", "Y": "UY", "Z": "UZ"}
DOF_TO_DIR = {v: k for k, v in DIR_TO_DOF.items()}

class LTHACaseData:
    """
    Loads and caches one LTHA case's result files. One instance is shared by
    every PlotFunctionSource plotted against that case, so the npz is only
    read from disk once per dialog session.
    """

    def __init__(self, results_json_path):
        with open(results_json_path, 'r') as f:
            self.results = json.load(f)

        if self.results.get("status") != "SUCCESS":
            raise ValueError(f"Cannot plot — case did not complete successfully: {results_json_path}")

        info = self.results.get("info", {})
        self.case_name = info.get("case_name", "Unknown")

        if "saved_states" in self.results:
            self.is_multistep = True
            states = self.results["saved_states"]
            self.n_steps = len(states)
            self.dt = 1.0 
            self.time = np.array([st["step_frac"] for st in states])
            self.directions = []
            self.ground_accel = {}
            self._ground_vel_cache = {}
            self._npz = {}
            
            if self.n_steps > 0:
                for nid in states[0].get("displacements", {}):
                    self._npz[f"node_{nid}"] = np.zeros((self.n_steps, 6))
                for nid in states[0].get("reactions", {}):
                    self._npz[f"reac_node_{nid}"] = np.zeros((self.n_steps, 6))
                self._npz["base_reaction_history"] = np.zeros((self.n_steps, 6))
                
                for i, st in enumerate(states):
                    for nid, dofs in st.get("displacements", {}).items():
                        self._npz[f"node_{nid}"][i] = dofs
                    for nid, dofs in st.get("reactions", {}).items():
                        self._npz[f"reac_node_{nid}"][i] = dofs
                    br = st.get("base_reaction", {})
                    self._npz["base_reaction_history"][i] = [
                        br.get("Fx", 0), br.get("Fy", 0), br.get("Fz", 0), 
                        br.get("Mx", 0), br.get("My", 0), br.get("Mz", 0)
                    ]
        else:
            self.is_multistep = False
            self.dt = info.get("dt", 0.01)
            self.n_steps = info.get("n_steps", 0)
            self.directions = info.get("directions", [])
            self.time = np.arange(self.n_steps) * self.dt
            history_path = self.results.get("history_path", "")
            if history_path and __import__("os").path.exists(history_path):
                self._npz = np.load(history_path)
            else:
                self._npz = {}
                
            self.ground_accel = {
                d: np.array(v, dtype=float)
                for d, v in self.results.get("accel_history", {}).items()
            }
            self._ground_vel_cache = {}

    def npz_array(self, key):
        if key not in self._npz:
            return None
        return self._npz[key]

    def ground_velocity(self, direction):
        """Ground velocity, integrated once from ground accel and cached."""
        if direction in self._ground_vel_cache:
            return self._ground_vel_cache[direction]
        accel = self.ground_accel.get(direction)
        if accel is None:
            return None
        v = np.zeros(self.n_steps)
        n = min(self.n_steps, len(accel))
        for j in range(n - 1):
            v[j + 1] = v[j] + 0.5 * (accel[j] + accel[j + 1]) * self.dt
        self._ground_vel_cache[direction] = v
        return v

class PlotFunctionSource:
    """
    Interface every plot function type implements. A source is a small,
    picklable-ish config object (joint id, component, options) that resolves
    to one trace once handed an LTHACaseData. Nothing here holds numpy arrays
    directly — everything is re-read/re-derived from the case on demand, so
    switching the Load Case dropdown just means calling get_series() again.
    """
    type_name = "Base"

    def get_series(self, case: LTHACaseData):
        """Return (time: np.ndarray, values: np.ndarray, label: str)."""
        raise NotImplementedError

    def display_name(self):
        raise NotImplementedError

class JointResponseSource(PlotFunctionSource):
    """Joint Displacement / Velocity / Acceleration — relative or absolute."""
    type_name = "Joint Response"
    _NPZ_PREFIX = {"Displ": "node_", "Vel": "vel_node_", "Accel": "acc_node_"}

    def __init__(self, joint_id, vector_type="Displ", component="UX", absolute=False, name=None):
        if vector_type not in self._NPZ_PREFIX:
            raise ValueError(f"vector_type must be one of {list(self._NPZ_PREFIX)}")
        if component not in DOF_LABELS:
            raise ValueError(f"component must be one of {DOF_LABELS}")
        if absolute and vector_type == "Displ":
            raise ValueError(
                "Absolute displacement isn't physically meaningful for modal-superposition "
                "LTHA — use Absolute Velocity or Absolute Acceleration instead."
            )
        self.joint_id = str(joint_id)
        self.vector_type = vector_type
        self.component = component
        self.absolute = absolute
        self.name = name or self._auto_name()

    def _auto_name(self):
        prefix = "Abs " if self.absolute else ""
        return f"{prefix}{self.vector_type} {self.component} - Joint {self.joint_id}"

    def display_name(self):
        return self.name

    def get_series(self, case: LTHACaseData):
        key = self._NPZ_PREFIX[self.vector_type] + self.joint_id
        arr = case.npz_array(key)
        if arr is None:
            raise ValueError(f"No {self.vector_type} history for Joint {self.joint_id} in this case.")

        values = arr[:, DOF_INDEX[self.component]].copy()

        if self.absolute:
            direction = DOF_TO_DIR.get(self.component)
            if isinstance(case, OpenSeesTHCaseData) and direction not in case.ground_accel:
                # Ground motion has no rotational or unexcited translational component.
                return case.time[:len(values)], values, self.display_name()
            if direction is None or direction not in case.ground_accel:
                raise ValueError(
                    f"No ground motion drives component {self.component}; "
                    f"absolute response is undefined for it in this case."
                )
            ground = (case.ground_accel[direction] if self.vector_type == "Accel"
                      else case.ground_velocity(direction))
            n = min(len(ground), len(values))
            values = values[:n] + ground[:n]

        n = len(values)
        return case.time[:n], values, self.display_name()

class ReactionSource(PlotFunctionSource):
    """Joint reaction time history — restrained joints only."""
    type_name = "Joint Reaction"
    _FORCE_TO_DOF = {"FX": "UX", "FY": "UY", "FZ": "UZ", "MX": "RX", "MY": "RY", "MZ": "RZ"}

    def __init__(self, joint_id, component="FX", name=None):
        if component not in self._FORCE_TO_DOF:
            raise ValueError(f"component must be one of {list(self._FORCE_TO_DOF)}")
        self.joint_id = str(joint_id)
        self.component = component
        self.name = name or f"Reaction {component} - Joint {self.joint_id}"

    def display_name(self):
        return self.name

    def get_series(self, case: LTHACaseData):
        key = f"reac_node_{self.joint_id}"
        arr = case.npz_array(key)
        if arr is None:
            raise ValueError(f"Joint {self.joint_id} is not restrained — no reaction history exists.")
        values = arr[:, DOF_INDEX[self._FORCE_TO_DOF[self.component]]].copy()
        n = len(values)
        return case.time[:n], values, self.display_name()

class BaseReactionSource(PlotFunctionSource):
    """Total base reaction time history, summed over all restrained joints."""
    type_name = "Base Reaction"
    _COMPONENTS = {"FX": 0, "FY": 1, "FZ": 2, "MX": 3, "MY": 4, "MZ": 5}

    def __init__(self, component="FX", name=None):
        if component not in self._COMPONENTS:
            raise ValueError(f"component must be one of {list(self._COMPONENTS)}")
        self.component = component
        self.name = name or f"Base {component}"

    def display_name(self):
        return self.name

    def get_series(self, case: LTHACaseData):
        arr = case.npz_array("base_reaction_history")
        if arr is None:
            raise ValueError("No base reaction history in this case.")
        values = arr[:, self._COMPONENTS[self.component]].copy()
        n = len(values)
        return case.time[:n], values, self.display_name()

class GroundMotionSource(PlotFunctionSource):
    """The input ground acceleration record itself, per direction."""
    type_name = "Ground Motion"

    def __init__(self, direction="X", name=None):
        if direction not in ("X", "Y", "Z"):
            raise ValueError("direction must be X, Y, or Z")
        self.direction = direction
        self.name = name or f"Ground Accel {direction}"

    def display_name(self):
        return self.name

    def get_series(self, case: LTHACaseData):
        values = case.ground_accel.get(self.direction)
        if values is None:
            raise ValueError(f"No ground motion recorded for direction {self.direction} in this case.")
        n = len(values)
        return case.time[:n], values, self.display_name()

class ElementForceSource(PlotFunctionSource):
    """Element internal force time history at End I or End J."""
    type_name = "Element Force"
                                                        
    _COMPONENTS = {"P": 0, "V2": 1, "V3": 2, "T": 3, "M2": 4, "M3": 5}

    def __init__(self, element_id, station="End I", component="P", name=None):
        if component not in self._COMPONENTS:
            raise ValueError(f"Component must be one of {list(self._COMPONENTS)}")
        self.element_id = str(element_id)
        self.station = station                      
        self.component = component
        self.name = name or f"{component} ({station}) - Elem {self.element_id}"

    def display_name(self):
        return self.name

    def get_series(self, case: LTHACaseData):
        key = f"force_elem_{self.element_id}"
        arr = case.npz_array(key)
        if arr is None:
            raise ValueError(f"No force history for Element {self.element_id} in this case.")

        base_idx = self._COMPONENTS[self.component]
        idx = base_idx if self.station == "End I" else base_idx + 6

        values = arr[:, idx].copy()
        n = len(values)
        return case.time[:n], values, self.display_name()
    
class VirtualMeasurementSource(PlotFunctionSource):
    """Custom linear combination of joint DOFs — drifts, relative story
    responses, etc. — as defined once in the Virtual Measurements dialog
    (Define menu) and reused here as a time-history trace.

    Unlike the other sources, the combination itself (which joints, which
    DOFs, which factors) isn't case data — it lives on the model. So this
    source is handed a frozen snapshot of the measurement's `factors` dict
    at construction time (see plot_function_dialog.py), and from then on
    behaves exactly like the others: everything else is re-derived from the
    case on demand.
    """
    type_name = "Virtual Measurement"

    _VM_DOF_TO_CASE_DOF = {
        "U1": "UX", "U2": "UY", "U3": "UZ",
        "R1": "RX", "R2": "RY", "R3": "RZ",
    }
    _NPZ_PREFIX = {"Displ": "node_", "Vel": "vel_node_", "Accel": "acc_node_"}

    def __init__(self, measurement_id, factors, vector_type="Displ", name=None):
        if vector_type not in self._NPZ_PREFIX:
            raise ValueError(f"vector_type must be one of {list(self._NPZ_PREFIX)}")
        if not factors:
            raise ValueError("This measurement has no joints/factors defined yet.")
        self.measurement_id = measurement_id
        self.factors = factors                                                         
        self.vector_type = vector_type
        self.name = name or self._auto_name()

    def _auto_name(self):
        return f"{self.vector_type} - Virtual Measurement"

    def display_name(self):
        return self.name

    def get_series(self, case: LTHACaseData):
        prefix = self._NPZ_PREFIX[self.vector_type]

        arrays = {}
        for joint_id in self.factors:
            key = prefix + str(joint_id)
            arr = case.npz_array(key)
            if arr is None:
                raise ValueError(
                    f"No {self.vector_type} history for Joint {joint_id} in this case "
                    f"(referenced by this virtual measurement)."
                )
            arrays[joint_id] = arr

        n = min(arr.shape[0] for arr in arrays.values())
        values = np.zeros(n)

        for joint_id, dof_factors in self.factors.items():
            arr = arrays[joint_id]
            for vm_dof, factor in dof_factors.items():
                case_dof = self._VM_DOF_TO_CASE_DOF.get(vm_dof)
                if case_dof is None or not factor:
                    continue
                values += arr[:n, DOF_INDEX[case_dof]] * factor

        return case.time[:n], values, self.display_name()

class AppliedLoadSource(PlotFunctionSource):
    """Total applied dynamic load history (summed across all dynamic load patterns)."""
    type_name = "Applied Dynamic Load"
    _COMPONENTS = {"FX": 0, "FY": 1, "FZ": 2, "MX": 3, "MY": 4, "MZ": 5}

    def __init__(self, component="FX", name=None):
        if component not in self._COMPONENTS:
            raise ValueError(f"component must be one of {list(self._COMPONENTS)}")
        self.component = component
        self.name = name or f"Applied Load {component}"

    def display_name(self):
        return self.name

    def get_series(self, case: LTHACaseData):
        arr = case.npz_array("applied_force_history")
        if arr is None:
            raise ValueError("No applied dynamic load history recorded in this case.")
        values = arr[:, self._COMPONENTS[self.component]].copy()
        n = len(values)
        return case.time[:n], values, self.display_name()


PLOT_FUNCTION_TYPES = {
    "Joint Response": JointResponseSource,
    "Joint Reaction": ReactionSource,
    "Base Reaction": BaseReactionSource,
    "Applied Dynamic Load": AppliedLoadSource,
    "Ground Motion": GroundMotionSource,
    "Element Force": ElementForceSource,
    "Virtual Measurement": VirtualMeasurementSource,
}


class OpenSeesTHCaseData(LTHACaseData):
    """Direct-integration Time History archive (OpenSees or Native) with recorded time grid."""
    def __init__(self, path, result):
        from core.opensees_port.os_th_results import history_file, is_direct_th
        self.results = result
        info = result["info"]
        if not is_direct_th(info) or result["status"] not in ("SUCCESS", "INCOMPLETE"):
            raise ValueError("Time History result unavailable.")
        self.case_name = info["case_name"]
        self.is_multistep = False
        self._npz = np.load(history_file(result, path), allow_pickle=False)
        self.time = self._npz["time"]
        self.n_steps = len(self.time)
        self.dt = info.get("history_dt", info["dt"])
        self.directions = info.get("directions", [])
        self.ground_accel = {d: np.array(a) for d, a in result.get("accel_history", {}).items()}

    def ground_velocity(self, direction):
        return self._npz["ground_velocity"][:, "XYZ".index(direction)]

    def close(self):
        self._npz.close()


def plot_case_data(path):
    from core.opensees_port.os_th_results import is_direct_th
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    return OpenSeesTHCaseData(path, data) if is_direct_th(data.get("info")) else LTHACaseData(path)


class TransientSource(PlotFunctionSource):
    def __init__(self,quantity,component="FX",section=None,fiber=0,name=None):
        self.quantity,self.component,self.section,self.fiber=quantity,component,section,int(fiber)
        suffix = (" "+component if quantity.startswith("Base") else
                  f" · {section}" if section else "")
        self.name=name or quantity+suffix

    def display_name(self):
        return self.name

    def get_series(self,case):
        if not isinstance(case,OpenSeesTHCaseData):
            raise ValueError("Select an OpenSees Time History case.")
        q=self.quantity
        if q.startswith("Energy "):
            y=case.npz_array("energy_"+q.split()[-1].lower())
        elif q.startswith("Base "):
            key={"Base resisting force":"base_reaction_history","Base damping force":"base_damping_history",
                 "Base dynamic reaction":"base_dynamic_history"}[q]
            y=case.npz_array(key)[:,BaseReactionSource._COMPONENTS[self.component]]
        else:
            info=case.results["info"]
            if q in ("Monitored displacement","Monitored base shear"):
                nid=info["disp_control_node_id"]
                dof=info["disp_control_dof"]
                i=int(dof[1])-1+(3 if dof.startswith("R") else 0)
                y=(case.npz_array("node_"+str(nid))[:,i] if q=="Monitored displacement"
                   else -case.npz_array("base_reaction_history")[:,i])
            elif q in ("Hinge moment","Hinge curvature"):
                h=info["opensees_hinge_history"][self.section]
                time=np.array(info["accepted_times"])[h["steps"]]
                k=1 if self.component=="2" else 2
                y=np.array(h["f" if q=="Hinge moment" else "d"])[:,k]*(1 if k==1 else -1)
                return time,y,self.name
            else:
                key="fiber_strain" if q=="Fiber strain" else "fiber_stress"
                pairs=[(s["time_s"],s["hinge_states"][self.section][key][self.fiber])
                       for s in case.results["saved_states"] if self.section in (s.get("hinge_states") or {})]
                if not pairs: raise ValueError("No recorded fiber states.")
                t,y=np.asarray(pairs).T
                return t,y,self.name
        return case.time,y,self.name


class OpenSeesJointSource(JointResponseSource):
    """Absolute translation has a defined origin here: zero initial ground velocity and displacement."""
    def __init__(self, joint_id, vector_type="Displ", component="UX", absolute=False, name=None):
        super().__init__(joint_id, vector_type, component, False, name)
        self.absolute = absolute
        self.name = name or self._auto_name()

    def get_series(self, case):
        if self.absolute and self.vector_type == "Displ":
            if not isinstance(case, OpenSeesTHCaseData):
                raise ValueError("Absolute displacement requires an OpenSees Time History case.")
            index = DOF_INDEX[self.component]
            disp = case.npz_array("node_" + self.joint_id)
            ground = case.npz_array("ground_displacement")
            if disp is None or ground is None:
                raise ValueError("No recorded displacement for this joint or ground motion.")
            return case.time, disp[:, index] + ground[:, index], self.name
        return super().get_series(case)


class StoryShearSource(PlotFunctionSource):
    type_name = "Story Shear"

    def __init__(self, story=1, direction="X", name=None):
        self.story = int(story)
        if self.story < 1:
            raise ValueError("Story number must be at least 1.")
        if direction not in ("X", "Y"):
            raise ValueError("Story shear direction must be 'X' or 'Y'.")
        self.direction = direction
        self.name = name or f"Story {self.story} Shear {self.direction}"

    def display_name(self):
        return self.name

    def get_series(self, case):
        arr = case.npz_array(f"story_shear_{self.story}")
        if arr is None:
            raise ValueError(f"No story shear history for Story {self.story} in this case.")
        col = 0 if self.direction == "X" else 1
        values = arr[:, col].copy()
        n = len(values)
        return case.time[:n], values, self.display_name()


class StoryDriftSource(PlotFunctionSource):
    type_name = "Story Drift"

    def __init__(self, story=1, direction="X", ratio=True, name=None):
        self.story = int(story)
        if self.story < 1:
            raise ValueError("Story number must be at least 1.")
        if direction not in ("X", "Y"):
            raise ValueError("Story drift direction must be 'X' or 'Y'.")
        self.direction = direction
        self.ratio = bool(ratio)
        kind = "Drift Ratio" if self.ratio else "Inter-Story Disp"
        self.name = name or f"Story {self.story} {kind} {self.direction}"

    def display_name(self):
        return self.name

    def get_series(self, case):
        prefix = "story_drift_" if self.ratio else "story_disp_"
        arr = case.npz_array(f"{prefix}{self.story}")
        if arr is None:
            raise ValueError(f"No story drift history for Story {self.story} in this case.")
        col = 0 if self.direction == "X" else 1
        values = arr[:, col].copy()
        n = len(values)
        return case.time[:n], values, self.display_name()
