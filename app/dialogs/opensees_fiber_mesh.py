"""Recover drawable OpenSees fiber cells from saved centroids and areas.

This is a viewer helper: it never rebuilds a section from the editable model or
changes recorded responses. Rectangular patch ordering and full circular rings
provide enough geometry to recover cell boundaries. Ambiguous cells stay None.
All polygons use the map frame, x=-OpenSees y and y=OpenSees z, in metres.
"""

import math

import numpy as np


_RTOL = 2e-5


def _same(a, b, atol):
    return bool(np.allclose(a, b, rtol=_RTOL, atol=atol))


def _circle(point, area):
    angles = np.linspace(0.0, 2.0 * math.pi, 65)[:-1]
    radius = math.sqrt(area / math.pi)
    return point + radius * np.column_stack((np.cos(angles), np.sin(angles)))


def _looks_circular(points, areas, indices, tol):
    """Keep incomplete or inconsistent circular rings out of the rect fallback."""
    if len(indices) < 8:
        return False
    radii = np.hypot(points[indices, 0], points[indices, 1])
    groups = []
    for position in np.argsort(radii):
        if not groups or not _same(radii[position], radii[groups[-1][0]], tol):
            groups.append([int(position)])
        else:
            groups[-1].append(int(position))
    return all(len(group) >= 8
               and _same(areas[[indices[i] for i in group]], areas[indices[group[0]]], 1e-16)
               for group in groups)


def _annular_cells(points, areas, indices, cells, tol):
    """Accept complete concentric sector rings only when their centroids match.

    For angle d and radii a,b, A=d*(b²-a²)/2 and the radial centroid is
    4*sin(d/2)*(b³-a³)/(3*d*(b²-a²)). Both checks distinguish circular
    sectors from a rectangular grid whose centers happen to lie on a ring.
    """
    if len(indices) < 3:
        return False
    radii = np.hypot(points[indices, 0], points[indices, 1])
    ordered = np.argsort(radii)
    rings = []
    for position in ordered:
        if not rings or not _same(radii[position], radii[rings[-1][0]], tol):
            rings.append([int(position)])
        else:
            rings[-1].append(int(position))
    inner = 0.0
    recovered = {}
    for ring in rings:
        members = np.asarray([indices[position] for position in ring], dtype=int)
        count = len(members)
        if count < 3 or not _same(areas[members], areas[members[0]], 1e-16):
            return False
        angles = np.arctan2(points[members, 1], points[members, 0])
        sorted_angles = np.sort(angles)
        delta = 2.0 * math.pi / count
        gaps = np.diff(np.r_[sorted_angles, sorted_angles[0] + 2.0 * math.pi])
        if not _same(gaps, delta, 1e-7):
            return False
        area = float(np.mean(areas[members]))
        outer = math.sqrt(inner * inner + 2.0 * area / delta)
        centroid = (4.0 * math.sin(delta / 2.0) / (3.0 * delta)
                    * (outer ** 3 - inner ** 3) / (outer ** 2 - inner ** 2))
        if not _same(np.hypot(points[members, 0], points[members, 1]), centroid, tol):
            return False
        intervals = max(8, int(math.ceil(delta / (math.pi / 128.0))))
        for index, angle in zip(members, angles):
            arc = np.linspace(angle - delta / 2.0, angle + delta / 2.0, intervals + 1)
            directions = np.column_stack((np.cos(arc), np.sin(arc)))
            outside = outer * directions
            inside = inner * directions[::-1] if inner else np.zeros((1, 2))
            recovered[int(index)] = np.vstack((outside, inside))
        inner = outer
    for index, polygon in recovered.items():
        cells[index] = polygon
    return True


def _rectangular_cells(points, areas, tags, indices, cells, tol):
    """Read regular rows in OpenSees patch order; never assume square fibers."""
    position = 0
    count = len(indices)
    while position < count:
        index = indices[position]
        point, area, tag = points[index], areas[index], tags[index]

        def compatible(other):
            return tags[other] == tag and _same(areas[other], area, 1e-16)

        # Within a rect patch, OpenSees emits varying y followed by the next
        # z row. In display coordinates these are horizontal x rows.
        end = position + 1
        while (end < count and compatible(indices[end])
               and abs(points[indices[end], 1] - point[1]) <= tol):
            end += 1
        row_indices = indices[position:end]
        row_x = points[row_indices, 0]
        members = []
        if len(row_indices) >= 2:
            differences = np.diff(row_x)
            width = abs(float(differences[0]))
            if width > tol and _same(differences, differences[0], tol):
                height = float(area / width)
                members.extend(row_indices)
                next_position = end
                previous_y = float(point[1])
                while next_position + len(row_indices) <= count:
                    next_row = indices[next_position:next_position + len(row_indices)]
                    next_points = points[next_row]
                    if (not all(compatible(i) for i in next_row)
                            or not _same(next_points[:, 0], row_x, tol)
                            or not _same(next_points[:, 1], previous_y + height, tol)):
                        break
                    members.extend(next_row)
                    previous_y += height
                    next_position += len(row_indices)
        elif end < count:
            # A one-cell-wide strip still has a measurable height if it has
            # consecutive regularly spaced centers in the next z rows.
            next_index = indices[end]
            height = float(points[next_index, 1] - point[1])
            if (compatible(next_index) and height > tol
                    and abs(points[next_index, 0] - point[0]) <= tol):
                width = float(area / height)
                members = [index, next_index]
                next_position = end + 1
                while next_position < count:
                    next_index = indices[next_position]
                    expected = point + (0.0, height * len(members))
                    if not compatible(next_index) or not _same(points[next_index], expected, tol):
                        break
                    members.append(next_index)
                    next_position += 1
        if members:
            offsets = np.array([[-width / 2, -height / 2], [width / 2, -height / 2],
                                [width / 2, height / 2], [-width / 2, height / 2]])
            cand_polys = [points[member] + offsets for member in members]
            overlap = False
            for existing in cells:
                if existing is None or len(existing) < 3:
                    continue
                ex0, ex1 = float(np.min(existing[:, 0])), float(np.max(existing[:, 0]))
                ey0, ey1 = float(np.min(existing[:, 1])), float(np.max(existing[:, 1]))
                for poly in cand_polys:
                    cx0, cx1 = float(np.min(poly[:, 0])), float(np.max(poly[:, 0]))
                    cy0, cy1 = float(np.min(poly[:, 1])), float(np.max(poly[:, 1]))
                    if min(ex1, cx1) - max(ex0, cx0) > tol and min(ey1, cy1) - max(ey0, cy0) > tol:
                        overlap = True
                        break
                if overlap:
                    break
            if not overlap:
                for member, poly in zip(members, cand_polys):
                    cells[member] = poly
                position = next_position
            else:
                position += 1
        else:
            position += 1


def build_fiber_cells(fibers, kinds):
    """Return a polygon or None for each saved fiber, preserving its index.

    Reinforcement uses circles with the recorded area. Concrete uses verified
    rectangular grids or full concentric annular-sector grids. Missing geometry
    information leaves a None entry for the viewer's existing dot fallback.
    Circular arcs are tessellated with a maximum interval of pi/128 radians.
    """
    cells = [None] * len(fibers)
    if not fibers:
        return cells
    points = np.array([(-float(f["y"]), float(f["z"])) for f in fibers], dtype=float)
    areas = np.array([float(f["area"]) for f in fibers])
    tags = [str(f.get("material_tag")) for f in fibers]
    extent = max(float(np.max(np.abs(points))), math.sqrt(float(np.max(areas))), 1e-6)
    tol = max(1e-10, extent * 1e-7)
    indices = []
    for index, (point, area) in enumerate(zip(points, areas)):
        if index < len(kinds) and kinds[index] == "Rebar":
            cells[index] = _circle(point, float(area))
        elif "polygon" in fibers[index]:
            try:
                polygon = np.asarray(fibers[index]["polygon"], dtype=float)
                if polygon.ndim == 2 and polygon.shape[1] == 2 and len(polygon) >= 3 and np.all(np.isfinite(polygon)):
                    cells[index] = np.column_stack((-polygon[:,0], polygon[:,1]))
                else:
                    indices.append(index)
            except (TypeError, ValueError):
                indices.append(index)
        else:
            indices.append(index)
    if (not _annular_cells(points, areas, indices, cells, tol)
            and not _looks_circular(points, areas, indices, tol)):
        _rectangular_cells(points, areas, tags, indices, cells, tol)
    return cells
