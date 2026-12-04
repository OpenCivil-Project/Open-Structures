"""Explicit load patterns which contribute to a case and its predecessor chain."""


def case_patterns(cases, name):
    by_name = cases if isinstance(cases, dict) else {c["name"]: c for c in cases}
    seen, patterns = set(), set()
    while name:
        if name in seen or name not in by_name:
            raise ValueError(f"Circular or missing prerequisite load case: {name}")
        seen.add(name)
        case = by_name[name]
        patterns.update(pattern for pattern, scale in case.get("loads", []) if scale != 0)
        name = (case.get("nl_params") or {}).get("continue_from_case") or case.get("continue_from_case")
    return patterns
