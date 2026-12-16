"""Built-in story shear and inter-story drift aggregation for OpenSees TH."""

from __future__ import annotations

import numpy as np


def _cluster_levels(z_values, tol):
    ordered = sorted(float(z) for z in z_values)
    if not ordered:
        return []
    clusters = [[ordered[0]]]
    for z in ordered[1:]:
        if abs(z - clusters[-1][-1]) <= tol:
            clusters[-1].append(z)
        else:
            clusters.append([z])
    return [float(np.mean(c)) for c in clusters]


def detect_stories(conv, z_tol=1e-3):
    """Detect building stories from vertical/inclined frame elements.

    Returns a bottom-to-top list of story dicts. Returns [] when the model has
    no vertical/story-spanning frame elements (e.g. a horizontal beam).
    """
    vertical_elems = []
    endpoint_zs = []
    for eid, el in conv.elements.items():
        zi = float(conv.nodes[el["n1_id"]]["z"])
        zj = float(conv.nodes[el["n2_id"]]["z"])
        if abs(zj - zi) > z_tol:
            vertical_elems.append((eid, el, zi, zj))
            endpoint_zs.extend((zi, zj))

    levels = _cluster_levels(endpoint_zs, z_tol)
    if len(levels) < 2:
        return []

    stories = []
    story_num = 0
    for k in range(len(levels) - 1):
        z_bot = levels[k]
        z_top = levels[k + 1]
        height = z_top - z_bot
        if height <= z_tol:
            continue
        crossing = []
        z_cut = 0.5 * (z_bot + z_top)
        for eid, el, zi, zj in vertical_elems:
            z_lo, z_hi = (zi, zj) if zi < zj else (zj, zi)
            if z_lo <= z_bot + z_tol and z_hi >= z_top - z_tol:
                chain = conv.split_info[eid]
                tags = chain["ele_tags"]
                bounds = chain["boundaries"]
                seg_tag = tags[0] if zi < zj else tags[-1]
                za, zb = zi, zj
                for idx, tag in enumerate(tags):
                    z0 = zi + bounds[idx] * (zj - zi)
                    z1 = zi + bounds[idx + 1] * (zj - zi)
                    if min(z0, z1) - z_tol <= z_cut <= max(z0, z1) + z_tol:
                        seg_tag, za, zb = tag, z0, z1
                        break
                bot_xy = slice(0, 2) if za < zb else slice(6, 8)
                crossing.append((int(eid), int(seg_tag), bot_xy))
        if not crossing:
            continue

        story_num += 1
        nodes_bot = sorted(nid for nid, n in conv.nodes.items() if abs(float(n["z"]) - z_bot) <= z_tol)
        nodes_top = sorted(nid for nid, n in conv.nodes.items() if abs(float(n["z"]) - z_top) <= z_tol)
        stories.append(
            {
                "story": story_num,
                "label": f"Story {story_num}",
                "z_bot": float(z_bot),
                "z_top": float(z_top),
                "height": float(height),
                "elements": sorted(item[0] for item in crossing),
                "nodes_bot": nodes_bot,
                "nodes_top": nodes_top,
                "_elem_specs": [(seg_tag, bot_xy) for _, seg_tag, bot_xy in crossing],
            }
        )
    return stories


class StoryAggregator:
    """Computes story shears, inter-story displacements, and drift ratios per TH step."""

    def __init__(self, conv, physical_node_ids):
        self.stories = detect_stories(conv)
        node_idx = {int(nid): i for i, nid in enumerate(physical_node_ids)}
        usable = []
        for st in self.stories:
            bot_idx = [node_idx[nid] for nid in st["nodes_bot"] if nid in node_idx]
            top_idx = [node_idx[nid] for nid in st["nodes_top"] if nid in node_idx]
            if not bot_idx or not top_idx:
                continue
            st["_bot_idx"] = np.asarray(bot_idx, dtype=int)
            st["_top_idx"] = np.asarray(top_idx, dtype=int)
            usable.append(st)
        self.stories = usable
        self.active = bool(self.stories)
        self._bounds = {}

    def _update_bound(self, key, vec):
        if key not in self._bounds:
            self._bounds[key] = [vec.copy(), vec.copy()]
        else:
            lo, hi = self._bounds[key]
            np.minimum(lo, vec, out=lo)
            np.maximum(hi, vec, out=hi)

    def compute(self, ops_mod, u_nodes):
        """Return dict of per-story global shear (N), disp (m), and drift ratio arrays."""
        if not self.active:
            return {}
        out = {}
        for st in self.stories:
            k = st["story"]
            shear = np.zeros(2, dtype=float)
            for seg_tag, bot_xy in st["_elem_specs"]:
                ef_global = np.asarray(ops_mod.eleForce(seg_tag), dtype=float)
                shear -= ef_global[bot_xy]

            u_top = u_nodes[st["_top_idx"], :2].mean(axis=0)
            u_bot = u_nodes[st["_bot_idx"], :2].mean(axis=0)
            disp = u_top - u_bot
            drift = disp / st["height"]

            out[f"story_shear_{k}"] = shear
            out[f"story_disp_{k}"] = disp
            out[f"story_drift_{k}"] = drift

            self._update_bound(("shear", str(k)), shear)
            self._update_bound(("disp", str(k)), disp)
            self._update_bound(("drift", str(k)), drift)
        return out

    def metadata(self):
        return [
            {
                "story": st["story"],
                "label": st["label"],
                "z_bot": st["z_bot"],
                "z_top": st["z_top"],
                "height": st["height"],
                "elements": st["elements"],
                "nodes_bot": st["nodes_bot"],
                "nodes_top": st["nodes_top"],
            }
            for st in self.stories
        ]

    def envelopes(self):
        if not self.active:
            return {}
        res = {
            "story_shear_min": {},
            "story_shear_max": {},
            "story_shear_abs": {},
            "story_disp_abs": {},
            "story_drift_min": {},
            "story_drift_max": {},
            "story_drift_abs": {},
        }
        for st in self.stories:
            sk = str(st["story"])
            lo, hi = self._bounds[("shear", sk)]
            res["story_shear_min"][sk] = lo.tolist()
            res["story_shear_max"][sk] = hi.tolist()
            res["story_shear_abs"][sk] = np.maximum(-lo, hi).tolist()

            dlo, dhi = self._bounds[("disp", sk)]
            res["story_disp_abs"][sk] = np.maximum(-dlo, dhi).tolist()

            rlo, rhi = self._bounds[("drift", sk)]
            res["story_drift_min"][sk] = rlo.tolist()
            res["story_drift_max"][sk] = rhi.tolist()
            res["story_drift_abs"][sk] = np.maximum(-rlo, rhi).tolist()
        return res
