"""Read existing editable frame-section reinforcement for continuum analysis.

No reinforcement data is added to the model file. Longitudinal bar geometry
comes from its section assignment and saved rebar catalogue. Rectangular beam
rows follow the existing OpenSees section conversion's cover-to-bar-centre
formula; columns use ``core.properties.compute_rebar_positions``.

Coordinates deliberately follow the existing solid mesher: section width is
along rotation row 1, height along row 2, with the same beta, global joint
offsets and cardinal shift. Frame end_off_i/end_off_j specify frame rigid zones;
the solid mesher extrudes the full joint-offset span, as do these bars.

Steel is an axial elastic-perfect-plastic/isotropic-hardening law using saved E
and nominal fy. Existing uniaxial hysteresis/backbone data is not silently
reinterpreted. Ties, hooks, anchorage, confinement and bond slip are not generated
from the incomplete section description. Steel volume is additive to concrete.
"""

from collections.abc import Mapping
from copy import deepcopy

import numpy as np

from core.properties import (
    CircularSection, RectangularSection, ReinforcementData,
    compute_rebar_positions,
)
from ..linear_static.element_library import get_rotation_matrix
from .materials import material_from_dict, uniaxial_material_from_dict


def _positive(value, label):
    value = float(value)
    if not np.isfinite(value) or value <= 0:
        raise ValueError(f"{label} must be finite and positive")
    return value


def _nonnegative(value, label):
    value = float(value)
    if not np.isfinite(value) or value < 0:
        raise ValueError(f"{label} must be finite and nonnegative")
    return value


def _count(value, label):
    result = int(value)
    if isinstance(value, bool) or result != value or result < 0:
        raise ValueError(f"{label} must be a nonnegative integer")
    return result


def _catalogue(raw):
    result = {}
    for bar in raw.get("rebar_sizes", []):
        key = bar["id"]
        if key in result:
            raise ValueError(f"Duplicate reinforcement bar size {key}")
        result[key] = bar
    return result


def _bar(catalogue, size, section_name):
    if size not in catalogue:
        raise ValueError(f"Section {section_name}: saved bar size {size!r} is missing")
    bar = catalogue[size]
    return (_positive(bar["area"], f"Bar {size} area"),
            _positive(bar["diameter"], f"Bar {size} diameter"))


def _section_bars(section, catalogue):
    """Return (width coordinate, height coordinate, area, row, diameter)."""
    name = section["name"]
    reinforcement = ReinforcementData.from_dict(section.get("reinforcement"))
    if reinforcement is None:
        return []
    shape = section.get("type")
    if shape not in ("rectangular", "circular"):
        raise ValueError(f"Section {name}: longitudinal reinforcement for {shape!r} is unsupported")
    if shape == "rectangular":
        b = _positive(section["b"], f"Section {name} width")
        h = _positive(section["h"], f"Section {name} height")
    else:
        b = h = _positive(section["d"], f"Section {name} diameter")

    if reinforcement.design_type == "beam":
        if shape != "rectangular":
            raise ValueError(f"Section {name}: beam reinforcement requires a rectangular section")
        side = _nonnegative(reinforcement.cover_side, f"Section {name} side centre cover")
        points = []
        for row, count, size, cover, sign in (
                ("top", reinforcement.top_bar_count, reinforcement.top_bar_size,
                 reinforcement.cover_top, 1),
                ("bottom", reinforcement.bottom_bar_count, reinforcement.bottom_bar_size,
                 reinforcement.cover_bottom, -1)):
            count = _count(count, f"Section {name} {row} count")
            if not count:
                continue
            area, diameter = _bar(catalogue, size, name)
            cover = _nonnegative(cover, f"Section {name} {row} centre cover")
            edge = b/2-side
            if edge < 0 or side < diameter/2 or cover < diameter/2 or cover >= h:
                raise ValueError(f"Section {name}: {row} longitudinal bar cover is outside the section")
            widths = [0.] if count == 1 else np.linspace(-edge, edge, count)
            if count > 1 and 2*edge/(count-1) < diameter:
                raise ValueError(f"Section {name}: {row} longitudinal bars overlap")
            points.extend((float(y), sign*(h/2-cover), area, row, diameter) for y in widths)
    elif reinforcement.design_type == "column":
        if reinforcement.config != shape:
            raise ValueError(f"Section {name}: reinforcement configuration does not match section shape")
        area, diameter = _bar(catalogue, reinforcement.long_bar_size, name)
        _bar(catalogue, reinforcement.tie_bar_size, name)  # needed for the saved clear-cover geometry
        _nonnegative(reinforcement.clear_cover, f"Section {name} clear cover")
        if shape == "rectangular":
            n2 = _count(reinforcement.num_bars_2dir, f"Section {name} bars in direction 2")
            n3 = _count(reinforcement.num_bars_3dir, f"Section {name} bars in direction 3")
            if min(n2, n3) < 2:
                raise ValueError(f"Section {name}: rectangular column needs at least two bars per face")
        elif _count(reinforcement.num_bars_circ, f"Section {name} circular bars") < 2:
            raise ValueError(f"Section {name}: circular column needs at least two bars")
        # The shared routine needs a real section object, but does not use its
        # material. Avoid fabricating strength/modulus values just to place bars.
        actual = (RectangularSection(name, None, b, h) if shape == "rectangular"
                  else CircularSection(name, None, b))
        actual.reinforcement = reinforcement
        points = [(y, z, area, "column", diameter)
                  for y, z, _ in compute_rebar_positions(actual, list(catalogue.values()))]
    else:
        raise ValueError(f"Section {name}: unknown reinforcement design type {reinforcement.design_type!r}")
    if not points:
        raise ValueError(f"Section {name}: assigned reinforcement produces no longitudinal bars")
    # Require the physical diameter to fit, not merely the embedded centreline.
    for i, (y, z, _, _, diameter) in enumerate(points):
        if shape == "rectangular":
            fits = abs(y)+diameter/2 <= b/2 and abs(z)+diameter/2 <= h/2
        else:
            fits = np.hypot(y, z)+diameter/2 <= b/2
        if not fits:
            raise ValueError(f"Section {name}: longitudinal bar {i+1} does not fit inside concrete")
        for other in points[:i]:
            if np.hypot(y-other[0], z-other[1]) < (diameter+other[4])/2-1e-12:
                raise ValueError(f"Section {name}: longitudinal bars overlap")
    return points


def _cardinal_shift(cardinal, b, h):
    shifts = {1: (b/2, h/2), 2: (0., h/2), 3: (-b/2, h/2),
              4: (b/2, 0.), 5: (0., 0.), 6: (-b/2, 0.),
              7: (b/2, -h/2), 8: (0., -h/2), 9: (-b/2, -h/2),
              10: (0., 0.), 11: (0., 0.)}
    if cardinal not in shifts:
        raise ValueError(f"Unknown frame cardinal point {cardinal}")
    return shifts[cardinal]


def frame_reinforcement_definitions(raw_or_dm, *, frame_elements=None, steel_hardening=0.):
    """Build full longitudinal bars from existing .mf section assignments.

    ``raw_or_dm`` is a saved JSON dictionary or a SolidDataManager. Optional
    ``frame_elements`` restricts conversion to a meshed subset. Hardening H is
    an explicitly chosen scalar or material-name dictionary (missing names
    default to elastic-perfect-plastic H=0), never a fitted frame curve slope.
    The returned dictionaries can be passed directly to NonlinearSolidSolver.
    """
    raw = raw_or_dm.raw if hasattr(raw_or_dm, "raw") else raw_or_dm
    if not isinstance(raw, Mapping):
        raise TypeError("Frame reinforcement requires saved model data or SolidDataManager")
    sections = {s["name"]: s for s in raw.get("sections", [])}
    materials = {m["name"]: m for m in raw.get("materials", [])}
    nodes = {n["id"]: np.array([n["x"], n["y"], n["z"]], dtype=float)
             for n in raw.get("nodes", [])}
    catalogue = _catalogue(raw)
    result = []
    members = raw.get("elements", []) if frame_elements is None else frame_elements
    for member in members:
        section = sections.get(member["sec_name"])
        if section is None:
            raise ValueError(f"Frame {member['id']}: missing assigned section {member['sec_name']!r}")
        if not section.get("reinforcement"):
            continue
        points = _section_bars(section, catalogue)
        name = section["reinforcement"]["long_bar_material"]
        saved = materials.get(name)
        if saved is None:
            raise ValueError(f"Section {section['name']}: longitudinal material {name!r} is missing")
        if str(saved.get("type", "")).lower() not in ("rebar", "steel"):
            raise ValueError(f"Section {section['name']}: longitudinal material must be Rebar or Steel")
        hardening = steel_hardening.get(name, 0.) if isinstance(steel_hardening, Mapping) else steel_hardening
        material = {"model": "steel", "E": _positive(saved["E"], f"Material {name} E"),
                    "fy": _positive(saved["fy"], f"Material {name} fy"),
                    "H": _nonnegative(hardening, f"Material {name} hardening")}
        uniaxial_material_from_dict(material)  # validate actual constitutive interface
        try:
            start = nodes[member["n1_id"]]+np.asarray(member.get("off_i", [0., 0., 0.]), dtype=float)
            end = nodes[member["n2_id"]]+np.asarray(member.get("off_j", [0., 0., 0.]), dtype=float)
        except KeyError as exc:
            raise ValueError(f"Frame {member['id']}: missing endpoint node") from exc
        if start.shape != (3,) or end.shape != (3,) or not np.all(np.isfinite([start, end])):
            raise ValueError(f"Frame {member['id']}: invalid endpoint or global joint offset")
        _positive(np.linalg.norm(end-start), f"Frame {member['id']} length")
        beta = float(member.get("beta", 0.))
        if not np.isfinite(beta):
            raise ValueError(f"Frame {member['id']}: beta must be finite")
        rotation = get_rotation_matrix(start, end, beta)
        b, h = ((float(section["b"]), float(section["h"])) if section["type"] == "rectangular"
                else (float(section["d"]), float(section["d"])))
        shift_y, shift_z = _cardinal_shift(member.get("cardinal", 10), b, h)
        for i, (y, z, area, row, _) in enumerate(points):
            offset = (y+shift_y)*rotation[1]+(z+shift_z)*rotation[2]
            result.append({"id": f"frame:{member['id']}:{row}:{i+1}",
                           "start": (start+offset).tolist(), "end": (end+offset).tolist(),
                           "area": area, "material": deepcopy(material),
                           "frame_element_id": member["id"], "section_name": section["name"],
                           "material_name": name, "reinforcement_role": "longitudinal"})
    return result


reinforcement_from_frame_model = frame_reinforcement_definitions


def continuum_material_definition(saved_material, *, model, parameters=None):
    """Select a valid 3D law while retaining edited frame E, nu and strengths.

    Concrete requires explicit ft, Gf and Gc: the existing Mander/Takeda/
    Concrete04 frame data does not define these 3D fracture parameters. The
    existing Concrete material's nominal ``fy`` means compressive strength fc.
    Only model-specific explicit parameters are added; frame histories/curves
    are not converted. Return a factory-validated ephemeral definition.
    """
    model = str(model).lower().replace("-", "_")
    model = {"concrete": "concrete_damage", "steel": "j2"}.get(model, model)
    data = deepcopy(dict(parameters or {}))
    data.update({"solid_model": model, "E": saved_material["E"], "nu": saved_material["nu"]})
    if model == "concrete_damage":
        if str(saved_material.get("type", "")).lower() != "concrete":
            raise ValueError("Concrete damage requires an existing Concrete material")
        data.setdefault("fc", saved_material.get("fy"))
        missing = [key for key in ("ft", "Gf", "Gc") if key not in data]
        if missing:
            raise ValueError("Concrete 3D damage needs explicit " + ", ".join(missing)
                             + "; existing uniaxial frame curves do not define them")
    elif model in ("j2", "steel", "j2_steel"):
        data["fy"] = saved_material["fy"]
    material_from_dict(data)
    return data
