"""Native Tet10 model surfaces for the ordinary OpenCivil viewport.

This draws the mesh geometry before analysis. It does not infer cracks or
reuse frame/shell formulations. Quadratic faces are faceted through their
midside nodes; coincident shared six-node faces are removed from the exterior.
"""

from dataclasses import dataclass
import numpy as np


# (corners a,b,c; midsides ab,bc,ca; opposite tetrahedron corner)
_FACES = ((0,1,2,4,5,6,3), (0,1,3,4,8,7,2),
          (0,2,3,6,9,7,1), (1,2,3,5,9,8,0))


@dataclass
class SolidSurfaceGeometry:
    vertices: np.ndarray
    faces: np.ndarray
    edges: np.ndarray
    node_ids: tuple
    triangle_element_ids: tuple
    face_states: np.ndarray
    edge_states: np.ndarray


def _coordinates(node):
    if hasattr(node, "get_coords"):
        value = node.get_coords()
    else:
        value = (node.x, node.y, node.z)
    value = np.asarray(value, dtype=float)
    if value.shape != (3,) or not np.all(np.isfinite(value)):
        raise ValueError("Native solid nodes need three finite coordinates")
    return value


def build_solid_surface(model, visibility=None, displacements=None, scale=0.):
    """Return exterior Tet10 triangles and quadratic-edge segments.

    ``visibility(node)`` uses canvas states 0 hidden,1 ghost,2 normal.
    ``displacements`` maps node IDs (or their strings) to translational values.
    Topology and outward face orientation are determined in the rest geometry.
    """
    definitions = getattr(model, "solid_elements", []) or []
    if isinstance(definitions, dict):
        definitions = list(definitions.values())
    candidates = {}
    coordinates = {}
    for element in definitions:
        ids = tuple(element["node_ids"])
        if len(ids) != 10 or len(set(ids)) != 10:
            raise ValueError("Native solid display requires ten distinct node IDs")
        for nid in ids:
            if nid not in model.nodes:
                raise ValueError(f"Native solid references missing node {nid}")
            coordinates.setdefault(nid, _coordinates(model.nodes[nid]))
        for local in _FACES:
            ids_face = tuple(ids[i] for i in local[:6])
            key = tuple(sorted(ids_face))
            candidates.setdefault(key, []).append((element["id"], ids_face, ids[local[6]]))
    vertex_ids, vertex_lookup = [], {}
    triangles, triangle_ids, face_states = [], [], []
    edge_lookup = {}
    for sharing in candidates.values():
        if len(sharing) == 2:
            continue
        if len(sharing) > 2:
            raise ValueError("Native solid mesh has a nonmanifold shared face")
        eid, face_ids, opposite_id = sharing[0]
        state = min(int(visibility(model.nodes[nid])) for nid in face_ids) if visibility else 2
        if state <= 0:
            continue
        a,b,c,ab,bc,ca = face_ids
        for nid in face_ids:
            if nid not in vertex_lookup:
                vertex_lookup[nid] = len(vertex_ids)
                vertex_ids.append(nid)
        face_center = np.mean([coordinates[nid] for nid in face_ids], axis=0)
        outward = face_center - coordinates[opposite_id]
        for triangle in ((a,ab,ca), (ab,b,bc), (ca,bc,c), (ab,bc,ca)):
            p,q,r = (coordinates[nid] for nid in triangle)
            if np.dot(np.cross(q-p,r-p), outward) < 0:
                triangle = (triangle[0],triangle[2],triangle[1])
            triangles.append(tuple(vertex_lookup[nid] for nid in triangle))
            triangle_ids.append(eid)
            face_states.append(state)
        for pair in ((a,ab),(ab,b),(b,bc),(bc,c),(c,ca),(ca,a)):
            key = tuple(sorted(pair))
            edge_lookup[key] = max(edge_lookup.get(key,0),state)
    if not np.isfinite(scale):
        raise ValueError("Solid display deformation scale must be finite")
    vertices = []
    displacements = displacements or {}
    for nid in vertex_ids:
        point = coordinates[nid].copy()
        displacement = displacements.get(str(nid), displacements.get(nid))
        if displacement is not None:
            delta = np.asarray(displacement,dtype=float)
            if delta.ndim != 1 or len(delta) < 3 or not np.all(np.isfinite(delta[:3])):
                raise ValueError("Solid display displacement must have three finite translations")
            point += scale*delta[:3]
        vertices.append(point)
    return SolidSurfaceGeometry(
        np.asarray(vertices,dtype=float).reshape(-1,3),
        np.asarray(triangles,dtype=np.uint32).reshape(-1,3),
        np.asarray([(vertex_lookup[a],vertex_lookup[b]) for a,b in edge_lookup],
                   dtype=np.uint32).reshape(-1,2),
        tuple(vertex_ids),tuple(triangle_ids),np.asarray(face_states,dtype=np.int8),
        np.asarray(list(edge_lookup.values()),dtype=np.int8))


def solid_support_scale_limit(model):
    """Cap native-solid boundary symbols relative to the reference mesh.

    The existing support builder uses up to about24world-pixels for a glyph.
    Limiting that footprint to8%of the narrowest nonzero mesh span prevents
    the initial, still-unfitted camera from covering a small continuum model.
    Actual screen scaling remains active when it produces smaller symbols.
    """
    definitions = getattr(model,"solid_elements",[]) or []
    if isinstance(definitions,dict):
        definitions = definitions.values()
    ids = {nid for element in definitions for nid in element["node_ids"]}
    if not ids:
        return float("inf")
    coordinates = np.stack([_coordinates(model.nodes[nid]) for nid in ids])
    spans = np.ptp(coordinates,axis=0)
    positive = spans[spans > np.finfo(float).eps*max(float(spans.max()),1.)]
    return float(positive.min())*.08/24 if len(positive) else float("inf")


class SolidModelDisplayMixin:
    def _solid_support_scale(self, model):
        """Native-only adaptation of the existing screen-size boundary API."""
        cached = getattr(self,"_solid_support_scale_cache",None)
        if cached is None or cached[0] != id(model):
            cached = (id(model),solid_support_scale_limit(model))
            self._solid_support_scale_cache = cached
        return min(self._screen_scale(),cached[1])

    def _draw_solids(self, model):
        """Add native solids to the existing scene-item rendering pass."""
        import pyqtgraph.opengl as gl
        for item in getattr(self,"_solid_items",[]):
            if item in self.items:
                self.removeItem(item)
        self._solid_items = []
        self._solid_surface_geometry = None
        if not getattr(self,"show_solids",True) or not getattr(model,"solid_elements",None):
            return
        can_deflect = (getattr(self,"view_deflected",False) and getattr(model,"has_results",False)
                       and getattr(model,"results",None) is not None)
        displacements = model.results.get("displacements",{}) if can_deflect else {}
        scale = (getattr(self,"deflection_scale",1.)*getattr(self,"anim_factor",1.)) if can_deflect else 0.
        geometry = build_solid_surface(model,visibility=getattr(self,"_node_vis",None),
                                       displacements=displacements,scale=scale)
        self._solid_surface_geometry = geometry
        gpu_vertices = geometry.vertices.astype(np.float32)
        config = getattr(self,"display_config",{})
        color = np.asarray(config.get("solid_color",(.52,.68,.78,1.)),dtype=float)
        if len(color) == 3:
            color = np.r_[color,1.]
        edge_color = tuple(config.get("solid_edge_color",(.12,.2,.26,1.)))
        for state in (2,1):
            faces = geometry.faces[geometry.face_states == state]
            if len(faces):
                face_color = color.copy()
                if state == 1:
                    face_color[3] = .18
                mesh = gl.GLMeshItem(vertexes=gpu_vertices,faces=faces,
                    color=tuple(face_color),smooth=False,drawEdges=False,shader="shaded",
                    glOptions="translucent" if face_color[3] < .999 else "opaque")
                self.addItem(mesh)
                self._solid_items.append(mesh)
            edges = geometry.edges[geometry.edge_states == state]
            if len(edges):
                line_color = edge_color if state == 2 else (.4,.4,.4,.25)
                line = gl.GLLinePlotItem(pos=gpu_vertices[edges].reshape(-1,3),
                    color=line_color,width=float(config.get("edge_width",1.5)),mode="lines",
                    antialias=True,glOptions="opaque" if state == 2 else "translucent")
                self.addItem(line)
                self._solid_items.append(line)
