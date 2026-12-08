"""Independent OpenSees confinement property calculators.

Inputs/outputs use Pa, m and m2, with positive compression magnitudes.
Empirical stress coefficients are evaluated in MPa. These envelopes are
reference functions; the selected OpenSees material supplies its own envelope
and cyclic rules. See CONFINEMENT.md for geometry and endpoint conventions.
"""
from __future__ import annotations

import math

from core.mander_model import bar_area_m2, effective_leg_count
from core.reinforcement_geometry import OPEN_TIE_LAYOUT, RJ_LAYOUT, j_hook_stations, rectangular_octagonal_paths


MODELS = {
    "Mander": "Mander",
    "ModifiedKentPark": "Modified Kent-Park (Scott, Park & Priestley, 1982)",
    "SaatciogluRazvi": "Saatcioglu-Razvi (1992)",
    "Unconfined": "Unconfined core",
}


def compatibility_note(model, concrete_model):
    """User-facing description of the properties actually consumed by a law."""
    if model == "Unconfined":
        return "Core and cover keep their fiber geometry and both use unconfined concrete properties."
    if concrete_model == "ConfinementEnvelope":
        sampling = ("MKP/SR compression sampled to 0.01% of peak stress. " if model != "Mander" else
                    "Native Mander reference sampled at 512 compression intervals. ")
        return ("Full reference envelope. " + sampling + "Reversible "
                "unloading/reloading; no cyclic damage or energy dissipation. Core strain limit does not truncate this reference curve.")
    if concrete_model in ("Concrete01", "Concrete02"):
        if model == "ModifiedKentPark":
            return "Matches the MKP compression envelope with automatic residual parameters; uses its own cyclic rules."
        if model == "SaatciogluRazvi":
            return "Uses SR peak and descending slope; the ascending branch remains parabolic."
        return "Uses Mander peak properties and endpoint with a parabolic ascending branch and linear softening."
    if concrete_model == "Concrete04":
        return "Uses calculated peak properties and cutoff strain with the Popovics envelope and Concrete04 cyclic rules."
    return (f"{concrete_model} uses calculated peak properties with its own envelope and cyclic rules. "
            "Calculated eps85, eps20 and core strain limit do not control this material's tail.")


def sampled_compression_envelope(result, *, tolerance=1e-4):
    """Adaptive piecewise-linear approximation of the supplied MKP/SR envelope.

    Refine in strain with checks at quarter/mid/three-quarter points. The SR
    origin can have unbounded analytical tangent; the first finite chord is
    an explicit numerical approximation, not the supplied elastic modulus.
    """
    peak, end, fcc = result["eps_peak"], result["eps20"], result["fcc"]
    points = [(0.0, 0.0)]

    def refine(a, fa, b, fb, depth=0):
        samples = [(a + (b - a) * fraction, fraction) for fraction in (.25, .5, .75)]
        errors = [abs(compression_stress(e, result) - (fa + (fb - fa) * fraction))
                  for e, fraction in samples]
        if max(errors) <= tolerance * fcc:
            points.append((b, fb))
            return
        if depth >= 50 or len(points) >= 16384:
            raise ValueError("confinement envelope cannot be sampled to the requested accuracy")
        middle = (a + b) / 2
        fm = compression_stress(middle, result)
        refine(a, fa, middle, fm, depth + 1)
        refine(middle, fm, b, fb, depth + 1)

    refine(0.0, 0.0, peak, fcc)
    # Keep eps85 as an exact knot as well as peak and residual onset.
    if result.get("eps85"):
        points.append((result["eps85"], .85 * fcc))
    points.extend([(end, .2 * fcc), (2 * end, .2 * fcc)])
    return [(-strain, -stress) for strain, stress in reversed(points)]


def _number(value, name, *, zero=False):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number")
    try:
        value = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not math.isfinite(value) or value < 0.0 or (not zero and value == 0.0):
        raise ValueError(f"{name} must be finite and {'nonnegative' if zero else 'positive'}")
    return value


def modified_kent_park(fc, rho_s, fyh, h_core, spacing, *, ultimate_strain=None,
                       eps_c0: float = 0.002):
    """Scott-Park-Priestley equations; automatic epscu uses the Scott rule.

An explicit ultimate_strain (e.g. 0.04) selects the other user-supplied
termination convention. eps20 is the residual onset, distinct from epscu.
"""
    fc = _number(fc, "unconfined strength")
    rho_s = _number(rho_s, "volumetric transverse steel ratio", zero=True)
    fyh = _number(fyh, "transverse steel yield strength")
    h_core = _number(h_core, "core width")
    spacing = _number(spacing, "tie spacing")
    eps_c0 = _number(eps_c0, "unconfined peak strain")
    fc_mpa, fyh_mpa = fc / 1e6, fyh / 1e6
    if fc <= 1000e6 / 145.0:
        raise ValueError("Modified Kent-Park requires f'c > 1000/145 MPa")
    K = 1.0 + rho_s * fyh / fc
    eps_peak = eps_c0 * K
    eps50_unconfined = (3.0 + 0.29 * fc_mpa) / (145.0 * fc_mpa - 1000.0)
    eps50_confinement = 0.75 * rho_s * math.sqrt(h_core / spacing)
    # Keep Scott's empirical softening slope while moving the peak strain.
    denominator = eps50_unconfined + eps50_confinement - 0.002 * K
    if denominator <= 0.0:
        raise ValueError("Modified Kent-Park descending-branch denominator must be positive")
    Z_m = 0.5 / denominator
    eps20 = eps_peak + 0.8 / Z_m
    if ultimate_strain is None:
        epscu = 0.004 + 0.9 * rho_s * fyh_mpa / 300.0
        if eps_c0 > 0.002:
            epscu = max(epscu, eps_peak + (eps_c0 - 0.002))
    else:
        epscu = _number(ultimate_strain, "ultimate strain")
    if epscu <= eps_peak:
        raise ValueError("Modified Kent-Park ultimate strain must exceed peak strain")
    return {"model": "ModifiedKentPark", "fcc": K * fc, "fcc_ratio": K,
            "K": K, "rho_s": rho_s, "eps_peak": eps_peak, "eps20": eps20,
            "epscu": epscu, "Z_m": Z_m, "h_core": h_core,
            "eps50_unconfined": eps50_unconfined,
            "eps50_confinement": eps50_confinement}


def sr_effective_pressure(fl, bc, spacing, sl):
    """SR rectangular direction: (k2, effective pressure), pressure in Pa."""
    fl = _number(fl, "lateral pressure", zero=True)
    bc = _number(bc, "core dimension")
    spacing = _number(spacing, "tie spacing")
    sl = _number(sl, "supported longitudinal bar spacing")
    if fl == 0.0:
        return 0.0, 0.0
    k2 = min(1.0, 0.26 * math.sqrt((bc / spacing) * (bc / sl) / (fl / 1e6)))
    return k2, k2 * fl


def _sr_from_effective_pressure(fc, rho_s, fle, *, eps_c0: float = 0.002):
    fc = _number(fc, "unconfined strength")
    rho_s = _number(rho_s, "volumetric transverse steel ratio", zero=True)
    fle = _number(fle, "effective pressure", zero=True)
    eps_c0 = _number(eps_c0, "unconfined peak strain")
    # Writing k1*fle as 6.7*fle**0.83 makes the zero-pressure limit explicit.
    fle_mpa = fle / 1e6
    k1 = 6.7 * fle_mpa ** -0.17 if fle_mpa > 0.0 else 0.0
    increment = 6.7 * fle_mpa ** 0.83 * 1e6
    K_sr = increment / fc
    eps_peak = eps_c0 * (1.0 + 5.0 * K_sr)
    eps85 = 260.0 * rho_s * eps_peak + max(0.0038, eps_c0 + 0.0018)
    if eps85 <= eps_peak:
        raise ValueError("Saatcioglu-Razvi strain at 85% strength must exceed peak strain")
    eps20 = eps_peak + (0.8 / 0.15) * (eps85 - eps_peak)
    return {"model": "SaatciogluRazvi", "fcc": fc + increment,
            "fcc_ratio": 1.0 + K_sr, "rho_s": rho_s, "fle": fle,
            "k1": k1, "K_sr": K_sr, "eps_peak": eps_peak,
            "eps85": eps85, "eps20": eps20, "epscu": eps20}


def saatcioglu_razvi(fc, rho_s, fl, *, bc=None, spacing=None, sl=None, circular=False,
                    eps_c0: float = 0.002):
    """Single uniform/directional SR pressure; rectangular inputs require sl.

Circular hoops/spirals use uniform pressure (k2=1). Rectangular geometry
is evaluated per direction by calculate_confinement before averaging.
"""
    fl = _number(fl, "lateral pressure", zero=True)
    k2, fle = (1.0, fl) if circular else sr_effective_pressure(fl, bc, spacing, sl)
    result = _sr_from_effective_pressure(fc, rho_s, fle, eps_c0=eps_c0)
    result.update(fl=fl, k2=k2)
    return result


def compression_stress(strain, result):
    """Supplied monotonic equation, including the constant 20% tail.

Positive compression magnitude; epscu is metadata and does not truncate
this reference envelope. The selected OpenSees material controls termination.
"""
    strain = _number(strain, "compression strain", zero=True)
    fcc, peak = result["fcc"], result["eps_peak"]
    x = strain / peak
    if strain <= peak:
        parabola = max(0.0, 2.0 * x - x * x)
        exponent = 1.0 if result["model"] == "ModifiedKentPark" else 1.0 / (1.0 + 2.0 * result["K_sr"])
        return fcc * parabola ** exponent
    slope = (result["Z_m"] if result["model"] == "ModifiedKentPark"
             else 0.15 / (result["eps85"] - peak))
    return max(0.2 * fcc, fcc * (1.0 - slope * (strain - peak)))


def _tie_area(geometry, area_lookup):
    mode = getattr(geometry, "bar_size_mode", "size")
    if mode == "area":
        area = geometry.bar_area
    elif mode == "size":
        area = bar_area_m2(geometry.bar_size, area_lookup)
    else:
        raise ValueError(f"unsupported transverse bar input mode '{mode}'")
    return _number(area, "transverse bar area")


def _count(value, name):
    value = _number(value, name)
    if not value.is_integer() or value < 2:
        raise ValueError(f"{name} must be an integer >= 2")
    return int(value)


def _path_ratios(paths, bc, hc, area, spacing):
    """Actual tie volume and directional axial-stress averages, no ke factor.

For each straight segment, the average steel stress contribution is
As*length*fy*(n tensor n)/core_volume. Rectangular legs recover the usual
As/(s*core_dimension); trace gives actual steel volume including diagonals.
"""
    lx = ly = lxy = total = 0.0
    normalized = []
    tolerance = 1e-10 * max(bc, hc)
    for path in paths:
        if not isinstance(path, (list, tuple)) or len(path) < 3:
            raise ValueError("each tie hoop path needs at least three centerline points")
        points = []
        for point in path:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise ValueError("tie hoop points must be [x, y] centerline coordinates")
            x = _number(point[0], "tie path x", zero=True)
            y = _number(point[1], "tie path y", zero=True)
            if x > bc + tolerance or y > hc + tolerance:
                raise ValueError("tie hoop coordinates must stay inside the core centerline dimensions")
            points.append((x, y))
        if points[0] == points[-1]:
            points.pop()
        if len(set(points)) != len(points) or len(points) < 3:
            raise ValueError("tie hoop needs at least three distinct corners without repeated vertices")
        signed_area = sum(a[0] * b[1] - b[0] * a[1]
                          for a, b in zip(points, points[1:] + points[:1]))
        if abs(signed_area) <= tolerance * tolerance:
            raise ValueError("tie hoop path must enclose a nonzero area")
        edges = list(zip(points, points[1:] + points[:1]))
        def orientation(a, b, c):
            return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        for i, (a, b) in enumerate(edges):
            for j in range(i + 1, len(edges)):
                if j == i + 1 or (i == 0 and j == len(edges) - 1):
                    continue
                c, d = edges[j]
                if (orientation(a, b, c) * orientation(a, b, d) <= 0.0 and
                        orientation(c, d, a) * orientation(c, d, b) <= 0.0 and
                        max(min(a[0], b[0]), min(c[0], d[0])) <= min(max(a[0], b[0]), max(c[0], d[0])) and
                        max(min(a[1], b[1]), min(c[1], d[1])) <= min(max(a[1], b[1]), max(c[1], d[1]))):
                    raise ValueError("tie hoop path must not cross itself")
        for a, b in edges:
            dx, dy = b[0] - a[0], b[1] - a[1]
            length = math.hypot(dx, dy)
            if length <= tolerance:
                raise ValueError("tie hoop contains a zero-length segment")
            lx += dx * dx / length
            ly += dy * dy / length
            lxy += dx * dy / length
            total += length
        normalized.append([[x, y] for x, y in points])
    if not normalized:
        raise ValueError("supply the actual interlocking hoop centerline paths in Confinement Geometry")
    if abs(lxy) > 1e-9 * total:
        raise ValueError("tie geometry must have balanced diagonal directions for biaxial confinement")
    factor = area / (bc * hc * spacing)
    return lx * factor, ly * factor, total * factor, normalized


def _rectangular_ratios(geometry, bc, hc, area, spacing):
    layout = getattr(geometry, "tie_layout", "rect")
    paths = getattr(geometry, "tie_paths", [])
    if layout not in ("rect", "rect_octagonal", "rect_interlocking"):
        raise ValueError(f"unsupported tie layout '{layout}'")
    if paths:
        return _path_ratios(paths, bc, hc, area, spacing)
    if layout == "rect_interlocking":
        raise ValueError("interlocking ties need their actual hoop centerline paths; "
                         "open Modify/Show Confinement Geometry or section reinforcement")
    if layout == "rect_octagonal":
        nx = _count(geometry.num_long_y, "horizontal-face longitudinal bar count")
        ny = _count(geometry.num_long_x, "vertical-face longitudinal bar count")
        if nx < 3 or ny < 3:
            raise ValueError("rectangular + octagonal ties require at least 3 longitudinal bars per face")
        return _path_ratios(rectangular_octagonal_paths(bc, hc, nx, ny), bc, hc, area, spacing)
    nx = effective_leg_count(geometry.num_x_legs)
    ny = effective_leg_count(geometry.num_y_legs)
    rho_x, rho_y = nx * area / (spacing * hc), ny * area / (spacing * bc)
    return rho_x, rho_y, rho_x + rho_y, []


def _supported_spacing(geometry, axis, span):
    bars = _count(getattr(geometry, "num_long_" + axis), "longitudinal bars per face")
    indices = getattr(geometry, "tie_supported_" + axis, [])
    layout = getattr(geometry, "tie_layout", "rect")
    if indices:
        checked = []
        for index in indices:
            if isinstance(index, bool):
                raise ValueError("supported bar indices must be integers")
            try:
                number = float(index)
            except (TypeError, ValueError) as exc:
                raise ValueError("supported bar indices must be integers") from exc
            if not math.isfinite(number) or not number.is_integer() or not 0 <= number < bars:
                raise ValueError("supported bar indices must refer to existing longitudinal bars")
            checked.append(int(number))
        if len(set(checked)) != len(checked):
            raise ValueError("supported bar indices must not repeat")
        stations = sorted(checked)
        if len(stations) < 2 or stations[0] != 0 or stations[-1] != bars - 1:
            raise ValueError("supported bar indices must include both face corner bars")
    elif layout == "rect_octagonal" and not getattr(geometry, "tie_paths", []):
        stations = sorted({0, 1, bars - 2, bars - 1})
    elif layout == "rect_interlocking" or getattr(geometry, "tie_paths", []):
        raise ValueError("enter supported longitudinal bar indices for both faces of the actual tie paths")
    else:
        # Steel equivalents do not create fractional physical support stations.
        legs = round(effective_leg_count(getattr(geometry, "num_" + axis + "_legs")))
        if bars < legs or (bars - 1) % (legs - 1):
            raise ValueError("Saatcioglu-Razvi needs supported bar indices for nonuniform tie supports; "
                             "these face bar/leg counts are incompatible")
        increment = (bars - 1) // (legs - 1)
        stations = list(range(0, bars, increment))
    # Use the largest actual unsupported gap when support gaps are unequal.
    centres = getattr(geometry, "long_bar_stations_local" + ("3" if axis == "x" else "2"), ())
    if centres:
        gap = max(centres[b] - centres[a] for a, b in zip(stations, stations[1:]))
    else:
        gap = max(b - a for a, b in zip(stations, stations[1:])) * span / (bars - 1)
    return gap, stations


def calculate_confinement(model, fc, geometry, area_lookup=None, dia_lookup=None, *,
                          eps_c0: float = 0.002):
    """Adapt the existing SI geometry record without using Mander mechanics.

Rectangular/octagonal/interlocking reinforcement is evaluated independently from
actual steel volume. Explicit hoop paths resolve interlocking geometry;
supported bar indices resolve irregular SR support spacing.
"""
    if model == "Unconfined":
        return dict(fc=fc, fcc=fc, fcc_ratio=1., eps_peak=eps_c0, rho_s=0., rho_x=0., rho_y=0.)
    if model not in ("ModifiedKentPark", "SaatciogluRazvi"):
        raise ValueError(f"unknown independent confinement model '{model}'")
    area = _tie_area(geometry, area_lookup)
    tie_diameter = (dia_lookup.get(geometry.bar_size) if dia_lookup is not None and
                    getattr(geometry, "bar_size_mode", "size") == "size" else None)
    tie_diameter = (_number(tie_diameter, "transverse bar diameter") if tie_diameter is not None
                    else math.sqrt(4.0 * area / math.pi))
    spacing = _number(geometry.tie_spacing, "tie spacing")
    fyh = _number(geometry.confinement_fyh, "transverse steel yield strength")
    scale = _number(getattr(geometry, "rho_s_scale", 1.0), "transverse steel ratio scale", zero=True)
    area *= scale
    shape = geometry.mander_type
    if shape == "Confined_Rect":
        bc = _number(geometry.x_leg_spacing, "x core dimension")
        hc = _number(geometry.y_leg_spacing, "y core dimension")
        if geometry.tie_layout == OPEN_TIE_LAYOUT:
            if model != "ModifiedKentPark":
                raise ValueError("Open/unreviewed cages support Modified Kent-Park by volume or Unconfined")
            nx, ny = (effective_leg_count(x) for x in (geometry.num_x_legs, geometry.num_y_legs))
            rho_x, rho_y = nx * area / (hc * spacing), ny * area / (bc * spacing)
            result = modified_kent_park(fc, rho_x + rho_y, fyh, min(bc, hc), spacing, eps_c0=eps_c0)
            result.update(bc=bc, hc=hc, rho_x=rho_x, rho_y=rho_y, tie_layout=OPEN_TIE_LAYOUT)
            return result
        if geometry.tie_layout == RJ_LAYOUT:
            if model != "ModifiedKentPark":
                raise ValueError("RJ supports Modified Kent–Park by geometric steel volume only; hook anchorage pressure is unreported")
            sx, sy = j_hook_stations(geometry.num_long_x, geometry.num_long_y,
                                     geometry.num_x_legs, geometry.num_y_legs,
                                     geometry.tie_supported_x, geometry.tie_supported_y, geometry.tie_paths)
            # Per pitch: one perimeter plus ONE span per open shank. Never
            # close the shanks or count the unmeasured bend/return lengths.
            rho_x = (2 + len(sx)) * area / (hc * spacing)
            rho_y = (2 + len(sy)) * area / (bc * spacing)
            result = modified_kent_park(fc, rho_x + rho_y, fyh, min(bc, hc), spacing, eps_c0=eps_c0)
            result.update(bc=bc, hc=hc, rho_x=rho_x, rho_y=rho_y, tie_layout=RJ_LAYOUT,
                          perimeter_m=2*(bc+hc), open_shank_length_m=len(sx)*bc + len(sy)*hc,
                          supported_x=list(geometry.tie_supported_x), supported_y=list(geometry.tie_supported_y))
            return result
        rho_x, rho_y, rho_s, paths = _rectangular_ratios(geometry, bc, hc, area, spacing)
        if model == "ModifiedKentPark":
            result = modified_kent_park(fc, rho_s, fyh, min(bc, hc), spacing, eps_c0=eps_c0)
        else:
            fl_x, fl_y = rho_x * fyh, rho_y * fyh
            long_area = _number(bar_area_m2(geometry.long_bar_size_rect, area_lookup),
                                "longitudinal bar area")
            long_diameter = (dia_lookup.get(geometry.long_bar_size_rect)
                             if dia_lookup is not None else None)
            long_diameter = (_number(long_diameter, "longitudinal bar diameter")
                             if long_diameter is not None else math.sqrt(4.0 * long_area / math.pi))
            span_x = _number(hc - tie_diameter - long_diameter, "x supported longitudinal bar span")
            span_y = _number(bc - tie_diameter - long_diameter, "y supported longitudinal bar span")
            sl_x, support_x = _supported_spacing(geometry, "x", span_x)
            sl_y, support_y = _supported_spacing(geometry, "y", span_y)
            k2_x, fle_x = sr_effective_pressure(fl_x, hc, spacing, sl_x)
            k2_y, fle_y = sr_effective_pressure(fl_y, bc, spacing, sl_y)
            fle = (fle_x * bc + fle_y * hc) / (bc + hc)
            result = _sr_from_effective_pressure(fc, rho_s, fle, eps_c0=eps_c0)
            result.update(fl_x=fl_x, fl_y=fl_y, fle_x=fle_x, fle_y=fle_y,
                          k2_x=k2_x, k2_y=k2_y, sl_x=sl_x, sl_y=sl_y,
                          tie_diameter=tie_diameter, long_diameter=long_diameter,
                          supported_x=support_x, supported_y=support_y,
                          fl=(fl_x * bc + fl_y * hc) / (bc + hc))
        result.update(rho_x=rho_x, rho_y=rho_y, bc=bc, hc=hc,
                      tie_layout=getattr(geometry, "tie_layout", "rect"), tie_paths=paths)
        return result
    if shape in ("Confined_Circ_Hoop", "Confined_Circ_Spiral"):
        if model == "ModifiedKentPark":
            raise ValueError("Modified Kent-Park calculator supports rectangular cores")
        diameter = _number(geometry.core_diameter, "core diameter")
        rho_s = 4.0 * area / (diameter * spacing)
        result = saatcioglu_razvi(fc, rho_s, 0.5 * rho_s * fyh, circular=True, eps_c0=eps_c0)
        result["core_diameter"] = diameter
        return result
    raise ValueError(f"unsupported confinement geometry '{shape}'")
