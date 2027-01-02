"""Parsing and ordinary model conventions inherited by the V3 source builder."""
import math
import re
import csv
from pathlib import Path
PEER_ROOT = Path(__file__).resolve().parents[1] / "peer"

class SpecimenBuildError(ValueError):
    """A measured input or supported ordinary OpenCivil mapping is missing."""


HEADINGS = (
    "Specimen Information", "Material Properties", "Geometry", "Loading",
    "Longitudinal Reinforcement", "Transverse Reinforcement",
    "Non-Dimensional Properties", "Test Results", "Record Information",
)
NUMBER = r"([+-]?(?:\d[\d,]*\.?\d*|\.\d+)(?:[eEdD][+-]?\d+)?)"


def metadata_sections(text):
    result, current = {}, None
    for line in text.splitlines():
        line = line.strip()
        if line in HEADINGS:
            current = line
            result[current] = []
        elif current is not None:
            result[current].append(line)
    return {key: "\n".join(lines) for key, lines in result.items()}


def value(pattern, text, name, *, minimum=None, optional=False):
    match = re.search(pattern, text, re.I | re.M)
    if not match:
        if optional:
            return None
        raise SpecimenBuildError("missing measured " + name)
    result = float(match.group(1).replace(",", "").replace("D", "E").replace("d", "e"))
    if not math.isfinite(result) or (minimum is not None and result < minimum):
        if optional:
            return None
        raise SpecimenBuildError("invalid/missing measured " + name)
    return result


def specimen_id(folder, metadata):
    direct = re.search(r"Source specimen URL:\s*[^\n]*[?&]id=(\d+)", metadata)
    if direct:
        return int(direct.group(1))
    manifest = PEER_ROOT / "specimens_manifest.csv"
    if manifest.exists():
        with manifest.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                if row["folder"] == Path(folder).name:
                    return int(row["id"])
    return None


def parameter_defaults(spec):
    return {
        "concrete_model": "Concrete04", "steel_model": "ReinforcingSteel",
        "eps_c0": 0.002, "eps_cu": 0.005, "concrete_popovics_r": 2.0,
        "steel_E": 200e9, "steel_eps_sh": 0.015, "steel_eps_su": 0.09,
        "core_eps_cu_mode": "Mander", "core_eps_cu_user": -0.035,
        "rho_s_scale": 1.0, "fiber_size_ratio": 16, "n_int_pts": 5,
        "integration": "HingeRadau", "hinge_length": 0.0,
        "bar_slip": False, "shear_spring": False,
        "slip_R": 0.5, "slip_b": 0.3, "slip_sy_mult": 1.0,
        "slip_su_mult": 35.0, "slip_concrete": "stiff",
        "concrete_os_params": {}, "steel_os_params": {},
        "step_size": min(0.00025, max(spec["L_inflection"] * 1e-4, 1e-5)),
        "algorithm": "Newton", "tolerance": 1e-8, "max_iter": 200,
    }


def material_dict(name, kind, E, nu, fy, fu, nonlinear):
    return {
        "name": name, "type": kind, "E": E, "nu": nu,
        "G": E / (2 * (1 + nu)), "rho": 0.0,
        "fy": fy, "fu": fu, "fye": fy, "fue": fu,
        "grade": "", "derived_from": "", "nonlinear": nonlinear,
        "damping": None,
    }
