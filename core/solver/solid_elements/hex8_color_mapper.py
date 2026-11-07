"""Separate Hex8 volume-weighted IP-mean display recovery."""
import numpy as np

def hex8_element_to_node_stresses(elements_stress, node_count, node_indices_list,
                                  integration_weights=None, element_volumes=None):
    if isinstance(node_count,bool) or int(node_count) != node_count or node_count < 1:
        raise ValueError('Hex8 display requires a positive integer node count')
    if len(elements_stress) != len(node_indices_list):
        raise ValueError('One result vector is required for every Hex8 element')
    if integration_weights is not None and len(integration_weights) != len(elements_stress):
        raise ValueError('Integration weight and Hex8 element counts differ')
    if element_volumes is not None and len(element_volumes) != len(elements_stress):
        raise ValueError('Volume and Hex8 element counts differ')
    total, node_weight = np.zeros(node_count), np.zeros(node_count)
    for number, connected in enumerate(node_indices_list):
        indices = np.asarray(connected)
        if (indices.shape != (8,) or indices.dtype.kind not in 'iu' or len(set(indices.tolist())) != 8
                or np.any(indices < 0) or np.any(indices >= node_count)):
            raise ValueError('Hex8 display requires eight distinct valid node indices')
        values = np.atleast_1d(np.asarray(elements_stress[number],dtype=float))
        weights = np.ones_like(values) if integration_weights is None else np.asarray(integration_weights[number],dtype=float)
        if (values.ndim != 1 or not len(values) or weights.shape != values.shape
                or not np.all(np.isfinite(values)) or not np.all(np.isfinite(weights)) or np.any(weights <= 0)):
            raise ValueError('Hex8 result values require finite matching positive integration weights')
        mean = float(weights @ values/weights.sum())
        volume = float(element_volumes[number]) if element_volumes is not None else float(weights.sum()) if integration_weights is not None else 1.
        if not np.isfinite(volume) or volume <= 0:
            raise ValueError('Hex8 display requires a finite positive volume')
        np.add.at(total,indices,mean*volume)
        np.add.at(node_weight,indices,volume)
    result = np.zeros(node_count)
    included = node_weight > 0
    result[included] = total[included]/node_weight[included]
    return result
