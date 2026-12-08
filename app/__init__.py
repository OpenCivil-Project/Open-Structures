
def prefer_checkout_imports(project_dir):
    """Keep a shared embedded Python's preconfigured OpenCivil imports in this checkout."""
    import sys
    from pathlib import Path

    project = Path(project_dir)
    paths = [Path(entry) for entry in sys.path]
    # Some Windows ._pth files explicitly list another project root and its
    # legacy bare solver imports. Identify those entries by name only.
    other_roots = {p.parent.parent for p in paths
                   if p.parent.name.lower() == "core" and p.name.lower() in ("solver", "opensees_port")
                   and p.parent.parent != project}
    for i, path in enumerate(paths):
        for other in other_roots:
            if path == other or path.is_relative_to(other / "core") or path.is_relative_to(other / "app"):
                sys.path[i] = str(project / path.relative_to(other))
                break
    sys.path[:] = list(dict.fromkeys(sys.path))
