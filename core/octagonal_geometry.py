"""Regular octagon geometry in SI; depth means flat-to-flat distance.

These helpers preserve circular core/hoop machinery while adding the actual
unconfined gross-section caps outside the octagon's inscribed circle.
"""

import math
from functools import lru_cache


def _depth(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Octagonal flat-to-flat depth must be finite and positive.")
    return value


def octagon_vertices(depth):
    r = _depth(depth) / 2.
    c = r * math.tan(math.pi / 8.)
    return [(r, c), (c, r), (-c, r), (-r, c),
            (-r, -c), (-c, -r), (c, -r), (r, -c)]


def octagon_properties(depth):
    """Exact gross area/inertias; J and shear need the existing section FEM.

    Derive from a square of side d minus four corner triangles of leg
    d*(1-1/sqrt(2)). Eightfold symmetry gives equal centroidal inertias.
    """
    d = _depth(depth)
    leg = d * (1. - 1. / math.sqrt(2.))
    area = d*d - 2.*leg*leg
    inertia = d**4 / 12. - 4.*(d*d*leg*leg/8. - d*leg**3/6. + leg**4/12.)
    # Plastic modulus about either centroidal axis, from the same removed corners.
    plastic = d**3/4. - 4.*(d*leg*leg/4. - leg**3/6.)
    return {"A": area, "I22": inertia, "I33": inertia,
            "S22": inertia/(d/2.), "S33": inertia/(d/2.),
            "Z22": plastic, "Z33": plastic,
            "r22": math.sqrt(inertia/area), "r33": math.sqrt(inertia/area)}


def octagon_cap_cells(depth, size):
    """Exact cap-cell area/centroid plus drawable curved-boundary polygons.

    Eight wedges outside incircle r=d/2 and inside sides R=r/cos(u).
    Equal-angle bands satisfy the selected maximum tangential size. Areas and
    centroids integrate the circle analytically; polygon tessellation is visual.
    Each cell is JSON-safe {y,z,area,polygon}. No area is assigned to missing data.
    """
    r = _depth(depth)/2.
    size = float(size)
    if not math.isfinite(size) or size <= 0:
        raise ValueError("Octagonal fiber size must be finite and positive.")
    half_angle = math.pi/8.
    # Always divide at the tangent point u=0, which otherwise has zero thickness.
    half_count = max(1, int(math.ceil(r*half_angle/size)))
    cells = []
    for side in range(8):
        phi = side*math.pi/4.
        cos_phi, sin_phi = math.cos(phi), math.sin(phi)
        def rotate(x, y):
            return [x*cos_phi - y*sin_phi, x*sin_phi + y*cos_phi]
        for band in range(2*half_count):
            lo = -half_angle + band*half_angle/half_count
            hi = -half_angle + (band+1)*half_angle/half_count
            area = .5*r*r*((math.tan(hi)-hi) - (math.tan(lo)-lo))
            # Integral R^3 cos(u)du and R^3 sin(u)du, subtracting inner r^3.
            moment_x = r**3/3.*((math.tan(hi)-math.sin(hi)) - (math.tan(lo)-math.sin(lo)))
            moment_y = r**3/3.*((.5/math.cos(hi)**2+math.cos(hi)) -
                                (.5/math.cos(lo)**2+math.cos(lo)))
            centroid = rotate(moment_x/area, moment_y/area)
            vertices = [rotate(r, r*math.tan(lo)), rotate(r, r*math.tan(hi))]
            segments = max(1, int(math.ceil((hi-lo)/(math.pi/128.))))
            vertices += [rotate(r*math.cos(hi-(hi-lo)*i/segments),
                                r*math.sin(hi-(hi-lo)*i/segments)) for i in range(segments+1)]
            cells.append({"y": centroid[0], "z": centroid[1], "area": area,
                          "polygon": vertices})
    return cells


@lru_cache(maxsize=8)
def _unit_fem_properties(nu):
    try:
        from app.section_designer.section_worker import SectionWorker
    except (ImportError, OSError) as exc:
        raise ValueError("Octagonal section FEM unavailable: " + str(exc)) from exc
    responses, failures = [], []
    worker = SectionWorker("regular_octagon", octagon_vertices(1.), mesh_size=1./32., nu=float(nu))
    worker.signals.finished.connect(responses.append)
    worker.signals.error.connect(failures.append)
    worker.run()
    if failures or not responses:
        raise ValueError("Octagonal section FEM unavailable: " + (failures[0] if failures else "no result"))
    computed = responses[0]
    if computed.get("torsion_fallback") or computed.get("shear_fallback"):
        raise ValueError("Octagonal section FEM unavailable: torsion or shear calculation used a fallback.")
    values = (float(computed["J_exact"]), float(computed["Asy"]), float(computed["Asz"]))
    if not all(math.isfinite(value) and value > 0 for value in values):
        raise ValueError("Octagonal section FEM did not provide positive finite torsion/shear properties.")
    return values


def octagon_fem_properties(depth, nu=.2):
    """Reuse SectionWorker's existing St Venant/shear FEM; never use polar J.

    The normalized unit-depth mesh makes shape coefficients reusable and makes
    scaled copies use the same quadrature. FEM failure keeps the section unavailable.
    The existing worker's nu handling is intentionally retained.
    """
    d = _depth(depth)
    j, a2, a3 = _unit_fem_properties(float(nu))
    return {"J": j*d**4, "As2": a2*d*d, "As3": a3*d*d}
