"""
core/reference_curve.py

Qt-free helpers for importing an experimental / literature force-displacement
curve (e.g. from the PEER structural performance database) and turning it
into a plain dict that is saved with the model (model.reference_curves).

Stored curve (all arrays in BASE units: x in m, y in N):
    {"name", "x": [...], "y": [...], "x_unit", "y_unit",   # units of the SOURCE file
     "source", "notes", "p_delta_label", "axial_load_N", "Lmeas_m", "feff_to_fh",
     "L_top", "L_bottom", "arm_unit", "configuration", "L_inflection_m", "ram_to_fh",
     "ram_moment_mode"}
"""

import math
import os
import re
from collections import Counter

import numpy as np

LENGTH_UNITS = {"mm": 1e-3, "cm": 1e-2, "m": 1.0, "in": 0.0254, "ft": 0.3048}
FORCE_UNITS = {"N": 1.0, "kN": 1e3, "MN": 1e6, "lbf": 4.4482216152605,
               "kip": 4448.2216152605, "kgf": 9.80665, "tonf": 9806.65}

_SPLIT = re.compile(r"[,\s;]+")
_FORTRAN = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)[dD][+-]?\d+$")

def _tok_to_float(tok):
    """float(tok), also accepting Fortran 'D' exponents. Raises ValueError if not a finite number."""
    if _FORTRAN.match(tok):
        tok = tok.replace("D", "E").replace("d", "e")
    v = float(tok)
    if not math.isfinite(v) or "_" in tok:
        raise ValueError(tok)
    return v

def parse_numeric_table(path):
    """
    Reads any text file and keeps only lines in which EVERY token is a number
    (separators: whitespace, tab, comma, semicolon). Everything else is a header.

    Returns dict:
        data            (n, ncols) float array of the dominant-width numeric rows
        header          list of skipped non-numeric lines (title, column names, ...)
        declared_count  a lone integer line before the data (PEER 'npts'), or None
        skipped_rows    numeric rows dropped because their width differed from the data
    """
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        lines = f.read().splitlines()

    header, numeric = [], []                                           
    for i, raw in enumerate(lines):
        s = raw.strip()
        if not s:
            continue
        toks = [t for t in _SPLIT.split(s) if t]
        try:
            numeric.append((i, [_tok_to_float(t) for t in toks]))
        except ValueError:
            header.append(s)

    widths = Counter(len(v) for _, v in numeric if len(v) >= 2)
    if not widths:
        raise ValueError("No numeric table with at least 2 columns was found in this file.")
    ncols = max(widths, key=lambda w: (widths[w], w))

    rows = [v for _, v in numeric if len(v) == ncols]
    skipped = sum(1 for _, v in numeric if len(v) >= 2 and len(v) != ncols)

    declared = None
    first_idx = next(i for i, v in numeric if len(v) == ncols)
    for i, v in numeric:
        if i < first_idx and len(v) == 1 and float(v[0]).is_integer():
            declared = int(v[0])

    return {"data": np.array(rows, dtype=float), "header": header,
            "declared_count": declared, "skipped_rows": skipped}

def make_reference_curve(name, raw_x, raw_y, x_unit, y_unit, flip_x=False, flip_y=False,
                         scale_x=1.0, scale_y=1.0, source="", notes="",
                         color="", linewidth=1.2, linestyle="--",
                         p_delta_label="", axial_load_N=None, Lmeas_m=None, feff_to_fh=False,
                         L_top=None, L_bottom=None, arm_unit="", configuration="",
                         L_inflection_m=None, ram_to_fh=False, ram_moment_mode=""):
    """
    Builds the storable dict. The RAW columns (in the source file's units) are kept
    together with the unit/flip/scale settings, and x/y (base units m, N) are derived
    from them -- so a later Modify can change units/flip/scale exactly, never
    compounding conversions. color "" = automatic (palette by order in the viewer).
    The optional specimen Feff correction uses signed converted displacement,
    with compression-positive axial_load_N and Lmeas_m in base units. It never
    changes the retained source columns.
    """
    if x_unit not in LENGTH_UNITS:
        raise ValueError(f"Unknown length unit: {x_unit}")
    if y_unit not in FORCE_UNITS:
        raise ValueError(f"Unknown force unit: {y_unit}")
    rx = np.asarray(raw_x, dtype=float)
    ry = np.asarray(raw_y, dtype=float)
    xs = rx * float(scale_x) * (-1.0 if flip_x else 1.0) * LENGTH_UNITS[x_unit]
    ys = ry * float(scale_y) * (-1.0 if flip_y else 1.0) * FORCE_UNITS[y_unit]
    if feff_to_fh:
        ys = ys - _feff_correction_ratio(p_delta_label, axial_load_N, Lmeas_m) * xs
    if ram_to_fh:
        if feff_to_fh:
            raise ValueError("Choose one reference force convention.")
        ys = ys + ram_force_adjustment(xs, p_delta_label, axial_load_N, Lmeas_m,
                                      L_inflection_m, L_top, L_bottom, arm_unit, ram_moment_mode=ram_moment_mode)
    return {
        "name": name.strip(),
        "x": xs.tolist(), "y": ys.tolist(),                                                             
        "raw_x": rx.tolist(), "raw_y": ry.tolist(),                                
        "x_unit": x_unit, "y_unit": y_unit,
        "flip_x": bool(flip_x), "flip_y": bool(flip_y),
        "scale_x": float(scale_x), "scale_y": float(scale_y),
        "source": os.path.basename(source) if source else "",
        "notes": notes,
        "color": color or "", "linewidth": float(linewidth), "linestyle": linestyle,
        "p_delta_label": p_delta_label,
        "axial_load_N": axial_load_N, "Lmeas_m": Lmeas_m,
        "feff_to_fh": bool(feff_to_fh),
        "L_top": L_top, "L_bottom": L_bottom, "arm_unit": arm_unit,
        "configuration": configuration,
        "L_inflection_m": L_inflection_m, "ram_to_fh": bool(ram_to_fh),
        **({"ram_moment_mode": ram_moment_mode} if ram_moment_mode else {}),
    }


def _feff_correction_ratio(p_delta_label, axial_load_N, Lmeas_m):
    """P/L in N/m. Only the explicitly recorded Feff convention can be corrected."""
    if p_delta_label != "Feff provided":
        raise ValueError("Feff to FH correction requires the specimen label 'Feff provided'.")
    try:
        axial_load = float(axial_load_N)
        measured_length = float(Lmeas_m)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Feff to FH correction requires the specimen's axial load and measured length.") from exc
    if not math.isfinite(axial_load) or axial_load < 0:
        raise ValueError("Specimen axial load must be finite and compression-positive (or zero).")
    if not math.isfinite(measured_length) or measured_length <= 0:
        raise ValueError("Specimen measured length must be finite and positive.")
    ratio = axial_load / measured_length
    if not math.isfinite(ratio):
        raise ValueError("Specimen axial load divided by measured length must be finite.")
    return ratio


RAM_TYPES = {"P Ram rotation increases V": "III", "P Ram rotation decreases V": "IV"}
RAM_MOMENT_MODES = {
    "strict_fh": "Net horizontal force (same measurement and load height)",
    "peer_eq37_equivalent": "PEER Eq. 3.7 base moment equivalent force",
    "lmeas_chord_fh": "Net horizontal force (separate measurement node)",
}
RAM_FIELDS = ("p_delta_label", "axial_load_N", "Lmeas_m", "L_inflection_m",
              "L_top", "L_bottom", "arm_unit", "ram_moment_mode")


def ram_correction_unavailable(p_delta_label, axial_load_N, Lmeas_m, L_inflection_m,
                               L_top, L_bottom, arm_unit, ram_moment_mode=""):
    """One-line reason, or empty when the reference alone defines net FH.

    Eq. 3.7 reduces to FH*L + P*Delta only when measurement and lateral-load
    heights coincide, and (IV) the axial load has no extra application height.
    In Fig. 3.2(c), III's upper arm is a fixed pin separation, not a load offset.
    """
    if p_delta_label not in RAM_TYPES:
        return "Requires a Type III or Type IV reported ram-force label."
    if L_top is None or L_bottom is None:
        return "Both L-Top and L-Bottom must be present."
    if arm_unit not in LENGTH_UNITS:
        return "Choose the unit of the recorded arm values."
    try:
        p, lm, length, a, b = map(float, (axial_load_N, Lmeas_m, L_inflection_m, L_top, L_bottom))
    except (TypeError, ValueError, OverflowError):
        return "Requires axial load, lateral-load height and measured-displacement height."
    if not all(map(math.isfinite, (p, lm, length, a, b))) or p < 0 or min(lm, length) <= 0 or min(a, b) < 0:
        return "Requires finite compression-positive P, positive heights and nonnegative arms."
    mode = ram_moment_mode or "strict_fh"
    equal = math.isclose(lm, length, rel_tol=1e-10, abs_tol=0.)
    if mode not in RAM_MOMENT_MODES:
        return "Choose a supported ram force conversion."
    if mode != "strict_fh" and RAM_TYPES[p_delta_label] != "IV":
        return "This force conversion requires Type IV (lower rotating pin)."
    if mode == "lmeas_chord_fh":
        if a != 0 or equal or lm >= length:
            return "The separate measurement node requires Type IV with L-Top = 0 and 0 < Lmeas < L."
        return ""
    if not equal:
        return "Displacement must be measured at the lateral-load height (Lmeas = L)."
    if mode == "strict_fh" and RAM_TYPES[p_delta_label] == "IV" and a != 0:
        return "Axial and lateral loads must act at the same height (Type IV: L-Top = 0)."
    if RAM_TYPES[p_delta_label] == "III" and a <= 0:
        return "Type III requires a positive upper ram-pin separation."
    return ""


def ram_force_adjustment(displacement_m, p_delta_label, axial_load_N, Lmeas_m,
                         L_inflection_m, L_top, L_bottom, arm_unit, ram_moment_mode="", *, small_angle=False):
    """Signed additive correction to FRep, in N. No model/analysis state is used."""
    reason = ram_correction_unavailable(p_delta_label, axial_load_N, Lmeas_m,
                                       L_inflection_m, L_top, L_bottom, arm_unit, ram_moment_mode)
    if reason:
        raise ValueError(reason)
    delta = np.asarray(displacement_m, dtype=float)
    a, b = float(L_top) * LENGTH_UNITS[arm_unit], float(L_bottom) * LENGTH_UNITS[arm_unit]
    length = float(L_inflection_m)
    if RAM_TYPES[p_delta_label] == "III":
        t = delta / a
        sign = 1.
    else:
        measured = length if not ram_moment_mode or ram_moment_mode == "strict_fh" else float(Lmeas_m)
        t = delta * (length + a) / (measured * (length + a + b))
        sign = -1.
    if not np.all(np.isfinite(t)):
        raise ValueError("Ram geometry and signed displacement must produce finite angles.")
    # sin(atan(t)); hypot avoids overflow in the exact signed component.
    p = float(axial_load_N)
    force = sign * p * (t if small_angle else t / np.hypot(1., t))
    if ram_moment_mode == "peer_eq37_equivalent":
        force = force + (p * a / (length * float(Lmeas_m))) * delta
    return force


def reference_curve_label(curve):
    if not curve.get("ram_to_fh"):
        return curve["name"]
    mode = curve.get("ram_moment_mode")
    observable = {"peer_eq37_equivalent": "PEER Eq. 3.7 base moment equivalent force",
                  "lmeas_chord_fh": "FH at separate measurement height"}.get(mode, "FH")
    return f"{curve['name']} (Type {RAM_TYPES[curve['p_delta_label']]} → {observable})"


def read_peer_reference_metadata(data_path=None, metadata_path=None):
    """Read correction inputs from the explicitly selected data file's sibling metadata.txt.

    P and heights require declared units. Arm numbers remain unconverted until
    the user chooses their unit; missing units are never assumed from conventions.
    Returned force and length are in the model's base units (N and m).
    """
    if metadata_path is None:
        if data_path is None:
            return {}
        metadata_path = os.path.join(os.path.dirname(os.path.abspath(os.fspath(data_path))), "metadata.txt")
    try:
        with open(metadata_path, "r", encoding="utf-8-sig") as handle:
            text = handle.read()
    except (OSError, UnicodeError):
        return {}
    result = {}
    label = re.search(r"^[ \t]*P-D:[ \t]*([^\r\n]*)", text, re.M)
    if label:
        result["p_delta_label"] = label.group(1).strip()
    configuration = re.search(r"^[ \t]*Test Configuration:[ \t]*([^\r\n]*)", text, re.M)
    if configuration:
        result["configuration"] = configuration.group(1).strip()
    number = r"[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d*)?|\.\d+)(?:[eEdD][+-]?\d+)?"
    # PEER arms have no declared unit. Retain numbers; the user must choose it.
    for source_label, key in (("L-Top", "L_top"), ("L-Bottom", "L_bottom")):
        match = re.search(r"^[ \t]*" + source_label + r":[ \t]*(" + number + r")[ \t]*$", text, re.M)
        if match:
            value = float(match.group(1).replace(",", "").replace("D", "E").replace("d", "e"))
            if math.isfinite(value):
                result[key] = value
    for source_label, key, units in (("Axial Load", "axial_load_N", FORCE_UNITS),
                                     ("L-Measured", "Lmeas_m", LENGTH_UNITS),
                                     ("L-Inflection", "L_inflection_m", LENGTH_UNITS)):
        match = re.search(re.escape(source_label) + r":[ \t]*(" + number
                          + r")[ \t]*\([ \t]*([^()\r\n]+?)[ \t]*\)", text)
        if not match:
            continue
        unit = match.group(2).strip()
        if unit not in units:
            continue
        value = float(match.group(1).replace(",", "").replace("D", "E").replace("d", "e")) * units[unit]
        if math.isfinite(value):
            result[key] = value
    return result


def curve_raw(curve):
    """
    -> (raw_x, raw_y, x_unit, y_unit, flip_x, flip_y, scale_x, scale_y) for the Modify dialog.
    Falls back to deriving raw data from x/y (base units) if a curve has no raw columns.
    """
    xu = curve.get("x_unit") if curve.get("x_unit") in LENGTH_UNITS else "m"
    yu = curve.get("y_unit") if curve.get("y_unit") in FORCE_UNITS else "N"
    if curve.get("raw_x") and len(curve["raw_x"]) == len(curve["x"]) == len(curve.get("raw_y", [])):
        return (np.array(curve["raw_x"], dtype=float), np.array(curve["raw_y"], dtype=float), xu, yu,
                bool(curve.get("flip_x")), bool(curve.get("flip_y")),
                float(curve.get("scale_x", 1.0)), float(curve.get("scale_y", 1.0)))
    xs, ys = np.array(curve["x"], dtype=float), np.array(curve["y"], dtype=float)
    if curve.get("feff_to_fh"):
        ys = ys + _feff_correction_ratio(curve.get("p_delta_label"),
                                        curve.get("axial_load_N"), curve.get("Lmeas_m")) * xs
    if curve.get("ram_to_fh"):
        ys = ys - ram_force_adjustment(xs, **{key: curve.get(key) for key in RAM_FIELDS})
    return (xs / LENGTH_UNITS[xu], ys / FORCE_UNITS[yu], xu, yu, False, False, 1.0, 1.0)

def sanitize_loaded_curves(raw):
    """Used by the model loader: keep only well-formed curves and fill style defaults."""
    out = []
    for c in raw or []:
        if not isinstance(c, dict) or not c.get("name"):
            continue
        x, y = c.get("x"), c.get("y")
        if not isinstance(x, list) or not isinstance(y, list) or len(x) != len(y) or len(x) < 2:
            continue
        c = dict(c)
        c.setdefault("color", "")
        c.setdefault("linewidth", 1.2)
        c.setdefault("linestyle", "--")
        c.setdefault("notes", "")
        if c.get("feff_to_fh") or c.get("ram_to_fh"):
            try:
                if c.get("feff_to_fh"):
                    _feff_correction_ratio(c.get("p_delta_label"), c.get("axial_load_N"), c.get("Lmeas_m"))
                if c.get("ram_to_fh"):
                    ram_force_adjustment([0.], **{key: c.get(key) for key in RAM_FIELDS})
                    if c.get("feff_to_fh"):
                        continue
                if not np.all(np.isfinite(np.asarray([x, y], dtype=float))):
                    continue
                if "raw_x" in c or "raw_y" in c:
                    if (not isinstance(c.get("raw_x"), list) or not isinstance(c.get("raw_y"), list)
                            or len(c["raw_x"]) != len(x) or len(c["raw_y"]) != len(x)):
                        continue
                    derived = make_reference_curve(
                        c["name"], c["raw_x"], c["raw_y"], c.get("x_unit"), c.get("y_unit"),
                        c.get("flip_x", False), c.get("flip_y", False),
                        c.get("scale_x", 1.0), c.get("scale_y", 1.0),
                        p_delta_label=c["p_delta_label"], axial_load_N=c["axial_load_N"],
                        Lmeas_m=c["Lmeas_m"], feff_to_fh=c.get("feff_to_fh", False),
                        ram_to_fh=c.get("ram_to_fh", False),
                        **{key: c.get(key) for key in ("L_inflection_m", "L_top", "L_bottom", "arm_unit", "ram_moment_mode")})
                    if not np.all(np.isfinite(np.asarray([derived["x"], derived["y"]], dtype=float))):
                        continue
                    c["x"], c["y"] = derived["x"], derived["y"]
            except (TypeError, ValueError, OverflowError):
                continue
        out.append(c)
    return out
