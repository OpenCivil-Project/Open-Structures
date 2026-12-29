"""OpenSees load case selection and predecessor load patterns."""


def time_history_subtype(case):
    """Read the live or saved subtype, with the transient solver's default."""
    if isinstance(case, dict):
        subtype, settings = case.get("th_subtype"), case.get("time_history")
    else:
        subtype = getattr(case, "th_subtype", None)
        settings = getattr(case, "time_history", None)
    if subtype is not None:
        return subtype
    settings = settings or {}
    return settings.get("th_subtype", settings.get("subtype", "Nonlinear"))


def section_mesh_case_type(case):
    """Return the type of a case that builds nonlinear fiber sections."""
    kind = (case.get("type", case.get("case_type")) if isinstance(case, dict)
            else getattr(case, "case_type", None))
    if kind == "Nonlinear Static" or (kind == "Time History" and time_history_subtype(case) == "Nonlinear"):
        return kind
    return None


def case_patterns(cases, name):
    by_name = cases if isinstance(cases, dict) else {c["name"]: c for c in cases}
    seen, patterns = set(), set()
    while name:
        if name in seen or name not in by_name:
            raise ValueError(f"Circular or missing prerequisite load case: {name}")
        seen.add(name)
        case = by_name[name]
        patterns.update(pattern for pattern, scale in case.get("loads", []) if scale != 0)
        for row in case.get("th_pattern_loads") or []:
            if len(row) >= 3 and float(row[2]) != 0:
                patterns.add(row[0])
        name = (case.get("nl_params") or {}).get("continue_from_case") or case.get("continue_from_case")
    return patterns
