"""Cache result metadata without keeping additional result-history dictionaries.

The GUI owns one cache for its current model. A changed file signature invalidates
its entry; unreadable or malformed results are retried on the next request.
"""
from __future__ import annotations

import copy
import json
import os
from collections.abc import Mapping


def _read_result(path):
    # Match the existing desktop result reader, including its text encoding.
    with open(path, "r") as stream:
        return json.load(stream)


def _metadata(data):
    if not isinstance(data, Mapping):
        raise ValueError("Result data must be a JSON object.")
    info = data.get("info") or {}
    if not isinstance(info, Mapping):
        raise ValueError("Result info must be a JSON object.")
    shapes = data.get("mode_shapes") or {}
    if not isinstance(shapes, Mapping):
        raise ValueError("Result mode_shapes must be a JSON object.")
    states = data.get("saved_states") or []
    if not isinstance(states, (list, tuple)):
        raise ValueError("Result saved_states must be a JSON array.")
    # Keep the original status-bar fields/defaults. Copy only metadata, never
    # the state, fiber, displacement, force, or modal-shape payloads themselves.
    return {
        "status": data.get("status"),
        "type": info.get("type", ""),
        "modes": list(shapes),
        "has_rsa": "rsa_info" in data,
        "geom": info.get("geom_nonlin", "None"),
        "multistep": bool(states),
        "engine": info.get("engine", ""),
        "case_name": info.get("case_name", ""),
        "results_saved_multiple": info.get("results_saved_multiple", False),
        "state_count": len(states),
        "failed_steps": copy.deepcopy(info.get("failed_steps", [])),
        "error": copy.deepcopy(data.get("error", {})),
    }


class ResultMetadataCache:
    """Metadata keyed by normalized absolute path, file size and modification time.

    ``reader`` accepts a path and returns decoded JSON. ``load`` returns a fresh
    full result to its caller, while retaining only its metadata in this cache.
    ``get`` returns ``None`` for missing, unreadable or malformed result files.
    """

    def __init__(self, reader=None):
        self._reader = _read_result if reader is None else reader
        self._entries = {}

    @staticmethod
    def _path(path):
        return os.path.normcase(os.path.abspath(os.fspath(path)))

    @staticmethod
    def _signature(path):
        stat = os.stat(path)
        return stat.st_size, stat.st_mtime_ns

    def clear(self):
        self._entries.clear()

    def _store(self, path, signature, data):
        meta = _metadata(data)
        if self._signature(path) == signature:
            self._entries[path] = (signature, meta)
        else:
            # The file changed while it was being decoded. Do not associate
            # metadata from the earlier version with the replacement file.
            self._entries.pop(path, None)
        return copy.deepcopy(meta)

    def seed(self, path, data):
        """Remember metadata from an already loaded result without reading it again."""
        key = self._path(path)
        try:
            return self._store(key, self._signature(key), data)
        except (OSError, TypeError, ValueError):
            self._entries.pop(key, None)
            return None

    def get(self, path):
        key = self._path(path)
        try:
            signature = self._signature(key)
            hit = self._entries.get(key)
            if hit is not None and hit[0] == signature:
                return copy.deepcopy(hit[1])
            self._entries.pop(key, None)
            return self._store(key, signature, self._reader(key))
        except Exception:
            # Match the existing metadata consumers: skip a bad/missing file,
            # and allow a subsequent request to see it once repaired.
            self._entries.pop(key, None)
            return None

    def load(self, path):
        """Read a full result once, seed its metadata, and return only to the caller.

        Reader/JSON errors propagate to the normal result-loading error handler.
        """
        key = self._path(path)
        self._entries.pop(key, None)
        signature = self._signature(key)
        data = self._reader(key)
        try:
            self._store(key, signature, data)
        except OSError:
            # A valid decoded result remains usable even if the file disappeared
            # after reading. Future metadata requests must not reuse it.
            self._entries.pop(key, None)
        return data
