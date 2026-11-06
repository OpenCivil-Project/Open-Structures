"""Private deferred snapshots; public result access still returns lists/dicts.

Accepted states keep independent numerical record payloads. Formatting a state
is deferred until it is inspected or selected for export, so discarded history
states never build integration-point dictionaries or full-DOF Python lists.
"""

from copy import deepcopy
from types import SimpleNamespace

import numpy as np


class DeferredList:
    def __init__(self, values):
        self.array = np.asarray(values).copy()
        self.value = None

    def resolve(self):
        if self.value is None:
            self.value = self.array.tolist()
        return self.value

    def __deepcopy__(self, memo):
        return deepcopy(self.resolve(), memo)


class DeferredRecords:
    def __init__(self, entries):
        self.entries = entries
        self.value = None

    def fork(self):
        # The private response snapshots are never exposed. Each fork builds
        # independent public records through the existing result_record API.
        return DeferredRecords(self.entries)

    def resolve(self):
        if self.value is None:
            from .nonlinear_element import NonlinearTet10
            from .embedded_reinforcement import EmbeddedBarSegment
            self.value = [
                (NonlinearTet10.result_record(view, identifier, response)
                 if kind == 'element' else
                 EmbeddedBarSegment.result_record(view, identifier, response))
                for kind, view, identifier, response in self.entries
            ]
        return self.value

    def __deepcopy__(self, memo):
        return deepcopy(self.resolve(), memo)


def element_snapshots(elements, identifiers):
    entries = []
    for element, identifier in zip(elements, identifiers):
        response = element.committed_response
        if not hasattr(response, 'record_snapshot'):
            return [obj.result_record(eid) for obj, eid in zip(elements, identifiers)]
        kin = element.kinematics
        view = SimpleNamespace(kinematics=SimpleNamespace(
            volume=float(kin.volume), characteristic_length=float(kin.characteristic_length),
            weights=kin.weights.copy()))
        entries.append(('element', view, identifier, response.record_snapshot()))
    return DeferredRecords(entries)


def bar_snapshots(bars, identifiers):
    entries = []
    for index, bar in bars:
        response = bar.committed_response
        if not hasattr(response, 'record_snapshot'):
            return [obj.result_record(identifiers[i]) for i, obj in bars]
        view = SimpleNamespace(bar_id=bar.bar_id, start=bar.start.copy(), end=bar.end.copy(),
                               area=bar.area, length=bar.length)
        entries.append(('bar', view, identifiers[index], response.record_snapshot()))
    return DeferredRecords(entries)


def independent_records(records):
    return records.fork() if isinstance(records, DeferredRecords) else deepcopy(records)


class SnapshotStep(dict):
    """A dict whose deferred payloads become ordinary values when read."""

    def __iter__(self):
        # Also make dict(step) use mapping access rather than copying raw slots.
        return super().__iter__()

    def __getitem__(self, key):
        value = super().__getitem__(key)
        if isinstance(value, (DeferredList, DeferredRecords)):
            value = value.resolve()
            super().__setitem__(key, value)
        return value

    def get(self, key, default=None):
        return self[key] if key in self else default

    def items(self):
        for key in self:
            yield key, self[key]

    def values(self):
        for key in self:
            yield self[key]

    def copy(self):
        return dict(self.items())

    def array_value(self, key):
        value = super().__getitem__(key)
        return value.array.copy() if isinstance(value, DeferredList) else np.asarray(value)

    def __deepcopy__(self, memo):
        return {deepcopy(key, memo): deepcopy(value, memo) for key, value in self.items()}

    def __repr__(self):
        return repr(self.copy())

    def __eq__(self, other):
        return self.copy() == other

    def __ne__(self, other):
        return not self == other
