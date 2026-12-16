"""Read-only, analysis-time fiber strain limits and accepted-step diagnostics.

Validity uses core concrete's compression ultimate strain (sole concrete if
there is no core) and steel's absolute ultimate strain. Cover spalling and
concrete tension remain damage information. Limits never wrap materials,
stop analysis, alter material arguments, or change numerical tolerances.
"""
import copy
import math

import numpy as np


def _finite(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("non-finite strain limit")
    return value


def material_strain_limit(spec, role):
    """Extract a limit from precisely the context used by material emission."""
    params = spec.get("params") or {}
    steel = role == "steel"
    law = str(params.get("os_model") or ("ReinforcingSteel" if steel else "Concrete04"))
    result = {"role": role, "law": law, "limit": None, "reason": ""}
    try:
        if steel:
            limit = _finite(params.get("eu"))
            if limit <= 0:
                raise ValueError("steel ultimate strain must be positive")
            result.update(limit=limit, direction="absolute",
                          meaning="declared steel ultimate strain; diagnostic even without rupture")
        elif law == "Concrete04":
            limit = _finite(params.get("epscu"))
            if limit >= 0:
                raise ValueError("concrete ultimate strain must be negative")
            result.update(limit=limit, direction="compression", meaning="compression strength cutoff")
        elif law in ("Concrete01", "Concrete02"):
            from core.opensees_port.os_materials import CONCRETE_MODELS, resolve_params
            resolved = resolve_params(CONCRETE_MODELS[law], params, params.get("user"))
            limit = _finite(resolved.get("epsU"))
            if limit >= 0:
                raise ValueError("concrete crushing strain must be negative")
            result.update(limit=limit, direction="compression",
                          meaning="law crushing strain at residual-strength onset; not a strength cutoff")
        elif law == "ConfinementEnvelope":
            result["reason"] = "ConfinementEnvelope extrapolates; no law ultimate strain is defined."
        else:
            result["reason"] = f"{law} has no defined ultimate strain."
    except (TypeError, ValueError, KeyError, OverflowError) as exc:
        result["reason"] = f"{law} ultimate strain unavailable: {exc}."
    return result


def section_strain_limits(builder, section_name):
    """Freeze actual section-reference tags, including existing material wrappers."""
    try:
        built = (getattr(builder, "_built", None) or {}).get(section_name) or {}
        plan = built.get("plan")
        if plan is None:
            return {"materials": {}, "reason": "Analysis-time material limits were not available."}
        cache = getattr(builder, "_mat_cache", None) or {}
        materials = {}
        has_core = bool((plan.concrete or {}).get("core"))
        specs = list((plan.concrete or {}).items()) + [("steel", plan.rebar)]
        if getattr(plan, "intermediate_bars", None) and getattr(plan, "intermediate_rebar", None):
            specs.append(("steel", plan.intermediate_rebar))
        if getattr(plan, "slab_bars", None) and getattr(plan, "slab_rebar", None):
            specs.append(("steel", plan.slab_rebar))
        for role, spec in specs:
            if not spec:
                continue
            tag = cache.get(spec.get("key"))
            if tag is None:
                return {"materials": {}, "reason": "An emitted fiber material tag was not available."}
            if role == "cover" and has_core:
                materials[str(int(tag))] = {"role": role, "ignored": True,
                                            "reason": "Cover damage does not define the section's valid range."}
            else:
                materials[str(int(tag))] = material_strain_limit(spec, role)
        return {"materials": copy.deepcopy(materials), "reason": ""}
    except Exception:
        return {"materials": {}, "reason": "Analysis-time material limits were not available."}


def fiber_strains(fibers, deformation, centroid=None):
    """Actual OpenSees axes: eps = eps0 - (y-ybar)*kz + (z-zbar)*ky."""
    points = np.asarray([[fiber["y"], fiber["z"], fiber["area"]] for fiber in fibers], float)
    d = np.asarray(deformation, float)
    if not len(points) or points.ndim != 2 or points.shape[1] != 3 or len(d) < 3:
        raise ValueError("incomplete fiber geometry or section deformation")
    if not np.isfinite(points).all() or not np.isfinite(d[:3]).all() or np.any(points[:, 2] <= 0):
        raise ValueError("invalid fiber geometry or section deformation")
    if centroid is None:
        centroid = np.average(points[:, :2], axis=0, weights=points[:, 2])
    centroid = np.asarray(centroid, float)
    if centroid.shape != (2,) or not np.isfinite(centroid).all():
        raise ValueError("invalid section centroid")
    return d[0] - d[1] * (points[:, 0] - centroid[0]) + d[2] * (points[:, 1] - centroid[1])


class FiberValidityTracker:
    """Observe already-read unrounded responses of every accepted section step."""
    def __init__(self, sections):
        self.sections = sections
        self.first = None
        self.last_step = None
        self._last = {}
        self._issues = {}
        self._checked = set()
        self._geometry = {}
        self._data_issues = set()

    def unavailable(self, key, reason, known_marker_allowed=False):
        self._issues.setdefault(str(key), str(reason))
        if not known_marker_allowed:
            self._data_issues.add(str(key))

    def check_geometry(self, key, deformation, actual_strains):
        """Require reconstruction to match an existing live fiber read."""
        try:
            section = self.sections[key]
            fibers = section["fibers"]
            if not fibers:
                raise ValueError("Fiber geometry was not recorded.")
            points = np.asarray([[f["y"], f["z"], f["area"]] for f in fibers], float)
            centroid = np.average(points[:, :2], axis=0, weights=points[:, 2])
            predicted = fiber_strains(fibers, deformation, centroid)
            actual = np.asarray(actual_strains, float)
            if actual.shape != predicted.shape or not np.isfinite(actual).all():
                raise ValueError("incomplete recorded fiber strains")
            if not np.allclose(predicted, actual, rtol=1e-8, atol=1e-10):
                raise ValueError("recorded fiber strains do not match the section centroid convention")
            section["strain_limits"]["centroid_m"] = centroid.tolist()
            if key not in self._geometry:
                materials = section["strain_limits"].get("materials") or {}
                groups = []
                for tag in dict.fromkeys(str(f.get("material_tag")) for f in fibers):
                    limit = materials.get(tag)
                    if limit and limit.get("ignored"):
                        continue
                    if limit and limit.get("reason"):
                        self.unavailable(key, limit["reason"], known_marker_allowed=True)
                    if not limit or limit.get("limit") is None:
                        self.unavailable(key, (limit or {}).get("reason")
                                         or "An analysis-time fiber ultimate strain was not recorded.",
                                         known_marker_allowed=True)
                        continue
                    indices = np.array([i for i, f in enumerate(fibers) if str(f.get("material_tag")) == tag], int)
                    groups.append((indices, copy.deepcopy(limit)))
                self._geometry[key] = (points[:, 0] - centroid[0], points[:, 1] - centroid[1], groups)
            self._checked.add(key)
        except Exception as exc:
            self.unavailable(key, str(exc))
            if self.first is not None and self.first.get("section") == str(key):
                self.first = None

    def observe(self, key, step, deformation, force=None):
        try:
            step = int(step)
            if step < 0:
                raise ValueError("invalid accepted step")
        except Exception as exc:
            self.unavailable(key, str(exc))
            return
        self.last_step = step if self.last_step is None else max(step, self.last_step)
        previous = self._last.get(key)
        if previous is None and step > 0:
            self.unavailable(key, "Initial section state was not checked.")
        if previous is not None and step > previous + 1:
            self.unavailable(key, "Accepted-step section history has gaps.")
        if previous is not None and step < previous:
            self.unavailable(key, "Accepted-step section history is out of order.")
        self._last[key] = step
        if key not in self._checked:
            self.unavailable(key, "Fiber strain reconstruction was not verified.")
            return
        if self.first is not None and step >= self.first["step"]:
            return
        try:
            d = np.asarray(deformation, float)
            if d.ndim != 1 or len(d) < 3 or not np.isfinite(d[:3]).all():
                raise ValueError("invalid section deformation")
            y, z, groups = self._geometry[key]
            strains = d[0] - d[1] * y + d[2] * z
            for indices, limit in groups:
                values = strains[indices]
                bound = _finite(limit["limit"])
                direction = limit["direction"]
                passed = np.abs(values) > bound if direction == "absolute" else values < bound
                hits = np.flatnonzero(passed)
                if len(hits) and (self.first is None or step < self.first["step"]):
                    index = int(indices[hits[0]])
                    self.first = {"step": step, "valid_up_to_step": previous,
                                  "section": str(key), "fiber": index + 1,
                                  "strain": float(strains[index]), "limit": bound,
                                  "law": limit["law"], "role": limit["role"],
                                  "direction": direction, "meaning": limit.get("meaning", ""),
                                  "section_deformation": list(map(float, deformation[:3])),
                                  "section_force": list(map(float, force[:3])) if force is not None else None}
        except Exception as exc:
            self.unavailable(key, str(exc))

    def result(self):
        issues = dict(self._issues)
        for key, section in self.sections.items():
            if key not in self._checked:
                issues.setdefault(key, "Fiber strain reconstruction was not verified.")
                self._data_issues.add(key)
            metadata = section.get("strain_limits") or {}
            if metadata.get("reason"):
                issues.setdefault(key, metadata["reason"])
            if key not in self._last:
                issues.setdefault(key, "Accepted-step section history was not recorded.")
                self._data_issues.add(key)
            elif self.last_step is not None and self._last[key] < self.last_step:
                issues.setdefault(key, "Accepted-step section history has gaps.")
                self._data_issues.add(key)
        if not self.sections:
            issues[""] = "No fiber sections were recorded."
        return {"schema": 1, "available": not bool(issues),
                "reason": next(iter(issues.values()), ""),
                "first_exceedance": copy.deepcopy(self.first) if not self._data_issues and self._checked == set(self.sections) else None,
                "valid_up_to_step": (self.first["valid_up_to_step"] if self.first else self.last_step) if not issues else None,
                "last_step": self.last_step}


def loaded_validity(value):
    """Old or malformed results remain unavailable; never consult current materials."""
    fallback = {"schema": 1, "available": False,
                "reason": "Analysis-time fiber ultimate-strain diagnostics were not recorded.",
                "first_exceedance": None, "valid_up_to_step": None, "last_step": None}
    if not isinstance(value, dict) or value.get("schema") != 1:
        return fallback
    result = copy.deepcopy(value)
    first = result.get("first_exceedance")
    def step_number(raw):
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValueError("invalid recorded step")
        number = _finite(raw)
        if number < 0 or not number.is_integer():
            raise ValueError("invalid recorded step")
        return int(number)
    try:
        if result.get("available") and result.get("last_step") is None:
            return fallback
        if first is not None:
            if not isinstance(first, dict):
                return fallback
            first["step"] = step_number(first["step"])
            if first.get("valid_up_to_step") is not None:
                first["valid_up_to_step"] = step_number(first["valid_up_to_step"])
            for field in ("strain", "limit"):
                _finite(first[field])
        for field in ("valid_up_to_step", "last_step"):
            if result.get(field) is not None:
                result[field] = step_number(result[field])
        if result.get("available"):
            last = int(result["last_step"])
            end = result.get("valid_up_to_step")
            if first is None and (end is None or int(end) != last):
                return fallback
            if first is not None:
                crossed = int(first["step"])
                if crossed > last or (crossed == 0 and end is not None):
                    return fallback
                if crossed > 0 and (end is None or int(end) >= crossed):
                    return fallback
    except (ValueError, TypeError, KeyError, OverflowError):
        return fallback
    result["available"] = bool(result.get("available"))
    result.setdefault("reason", "")
    return result


def validity_text(value):
    value = loaded_validity(value)
    if not value["available"]:
        return "Validity unavailable: " + (value.get("reason") or "Incomplete fiber diagnostics.")
    end = value.get("valid_up_to_step")
    return "No valid recorded range (ultimate strain passed at step 0)." if end is None else f"Valid up to step {end}"


