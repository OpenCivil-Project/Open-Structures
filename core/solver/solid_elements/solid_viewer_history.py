"""Viewer access to native deferred histories without formatting other steps."""

import numpy as np

try:
    from .result_snapshots import SnapshotStep, DeferredRecords
    from .nonlinear_element import TrialElementResponse
except ImportError:  # Standalone viewer loading ordinary JSON dictionaries.
    # The native solver modules require package-relative imports. Standalone
    # JSON uses ordinary dictionaries and needs none of those native classes.
    SnapshotStep = DeferredRecords = TrialElementResponse = None


def unresolved_record_ids(step):
    """Return verified built-in record IDs, or None for normal full validation.

DeferredRecords.resolve uses NonlinearTet10.result_record, which does not emit
the corner phase_field data. Spatial-phase and custom scalar records therefore
keep the viewer's existing complete phase/irreversibility validation.
"""
    if type(step) is not SnapshotStep:
        return None
    records = dict.__getitem__(step, "element_results")
    if type(records) is not DeferredRecords or records.value is not None:
        return None
    identifiers = []
    for entry in records.entries:
        if (type(entry) is not tuple or len(entry) != 4 or entry[0] != "element"
                or type(entry[3]) is not TrialElementResponse
                or type(entry[3]._record_data) is not dict
                or entry[3]._record_data.get("kind") not in ("small_strain", "total_lagrangian")):
            return None
        identifiers.append(entry[2])
    return identifiers


def history_displacements(step):
    if type(step) is SnapshotStep:
        return np.asarray(step.array_value("displacements"), dtype=float)
    return np.asarray(step["displacements"], dtype=float)


def native_component_records(step, component):
    """Thin array records for global ranges; leave point dictionaries deferred."""
    identifiers = unresolved_record_ids(step)
    if identifiers is None:
        return None
    records = dict.__getitem__(step,"element_results")
    thin = []
    for identifier,(_,view,_,response) in zip(identifiers,records.entries):
        if response._integration_points is not None:
            thin.append({"id": identifier,"integration_points": response._integration_points,
                         "volume": view.kinematics.volume,"integration_weights": view.kinematics.weights})
            continue
        data = response._record_data
        stress = np.asarray(data["stresses"],dtype=float)
        if data["kind"] == "total_lagrangian":
            tensors = np.empty(stress.shape[:-1]+(3,3))
            tensors[...,0,0],tensors[...,1,1],tensors[...,2,2] = stress[...,0],stress[...,1],stress[...,2]
            tensors[...,0,1] = tensors[...,1,0] = stress[...,3]
            tensors[...,1,2] = tensors[...,2,1] = stress[...,4]
            tensors[...,0,2] = tensors[...,2,0] = stress[...,5]
            fs = np.asarray(data["deformation_gradients"])
            cauchy = ((fs @ tensors) @ fs.swapaxes(-1,-2))/np.asarray(data["jacobians"])[...,None,None]
            stress = np.stack((cauchy[...,0,0],cauchy[...,1,1],cauchy[...,2,2],
                               cauchy[...,0,1],cauchy[...,1,2],cauchy[...,0,2]),axis=-1)
        record = {"id": identifier,"stress": stress,"strain": data["strains"],
                  "volume": view.kinematics.volume,"integration_weights": view.kinematics.weights}
        outputs = data["outputs"]
        output_arrays = getattr(outputs,"outputs",None)
        if isinstance(output_arrays,dict) and component in output_arrays:
            record[component] = output_arrays[component]
        elif isinstance(outputs,list) and all(component in point for point in outputs):
            record[component] = np.asarray([point[component] for point in outputs])
        thin.append(record)
    return thin
