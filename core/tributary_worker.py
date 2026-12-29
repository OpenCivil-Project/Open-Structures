"""
core/tributary_worker.py
------------------------
Background QRunnable for off-thread tributary grid calculations.
Uses pure, high-density brute force for guaranteed stability and zero artifacts.
"""
import numpy as np
from PyQt6.QtCore import QRunnable, QObject, pyqtSignal

class TributaryWorkerSignals(QObject):
    finished = pyqtSignal(dict)

class TributaryWorker(QRunnable):
    def __init__(self, area_id, geom_sig, snap):
        super().__init__()
        self.signals = TributaryWorkerSignals()
        self.area_id = area_id
        self.geom_sig = geom_sig
        self.snap = snap

    def run(self):
        snap = self.snap
        grid_density = snap['grid_density']
        num_bins = snap['num_bins']
        min_x, max_x = snap['min_x'], snap['max_x']
        min_y, max_y = snap['min_y'], snap['max_y']
        
        dx = (max_x - min_x) / grid_density
        dy = (max_y - min_y) / grid_density
        unit_point_force = dx * dy

        xs = np.linspace(min_x + dx/2, max_x - dx/2, grid_density)
        ys = np.linspace(min_y + dy/2, max_y - dy/2, grid_density)
        X, Y = np.meshgrid(xs, ys)
        pts = np.column_stack([X.ravel(), Y.ravel()])

        nodes_xy = snap['nodes_xy']
        px, py = pts[:, 0], pts[:, 1]
        inside = np.zeros(len(pts), dtype=bool)
        n_nodes = len(nodes_xy)
        for i in range(n_nodes):
            j = (i + 1) % n_nodes
            p1x, p1y = nodes_xy[i]
            p2x, p2y = nodes_xy[j]
            dy_edge = p2y - p1y
            if dy_edge == 0: dy_edge = 1e-9
            intersect = ((p1y > py) != (p2y > py)) & (px < (p2x - p1x) * (py - p1y) / dy_edge + p1x)
            inside ^= intersect

        valid_pts = pts[inside]

        # Exact polygon area via Shoelace formula for 100% vertical load conservation.
        x_poly = nodes_xy[:, 0]
        y_poly = nodes_xy[:, 1]
        exact_polygon_area = 0.5 * abs(
            float(np.dot(x_poly, np.roll(y_poly, -1)) - np.dot(y_poly, np.roll(x_poly, -1)))
        )

        potential_beams = snap['beams']
        perimeter_beams = []
        edges = [(nodes_xy[i], nodes_xy[(i + 1) % n_nodes]) for i in range(n_nodes)]
        
        def cross2d(v, w): return v[0]*w[1] - v[1]*w[0]
        
        for b in potential_beams:
            b1 = np.array(b['i'])
            b2 = np.array(b['j'])
            is_perimeter = False
            
            for p1, p2 in edges:
                p1, p2 = np.array(p1), np.array(p2)
                edge_length = np.linalg.norm(p2 - p1)
                if edge_length < 1e-6: continue
                
                d1 = abs(cross2d(p2-p1, p1-b1)) / edge_length
                d2 = abs(cross2d(p2-p1, p1-b2)) / edge_length
                
                dot1 = np.dot(b1-p1, p2-p1)
                dot2 = np.dot(b2-p1, p2-p1)
                
                if d1 < 1e-3 and d2 < 1e-3:
                    if (0 - 1e-3 <= dot1 <= edge_length**2 + 1e-3) and\
                       (0 - 1e-3 <= dot2 <= edge_length**2 + 1e-3):
                        is_perimeter = True
                        break
            
            if is_perimeter:
                perimeter_beams.append(b)
                
        beams = perimeter_beams
        snap['beams'] = beams
                                                
        beam_hists = {}
        beam_lengths = {}
        beams = snap['beams']
        load_dist = snap.get('load_distribution', 'Two-Way')
        is_one_way = str(load_dist).strip().lower().startswith('one')
        raw_d1 = snap.get('local_1_xy', (1.0, 0.0))
        d1 = np.asarray(raw_d1, dtype=float)
        d1_norm = float(np.linalg.norm(d1))
        d1 = (d1 / d1_norm) if d1_norm > 1e-9 else np.array([1.0, 0.0], dtype=float)

        A = np.array([b['i'] for b in beams], dtype=float) if beams else np.zeros((0, 2), dtype=float)
        B = np.array([b['j'] for b in beams], dtype=float) if beams else np.zeros((0, 2), dtype=float)
        AB = B - A
        AB_len = np.linalg.norm(AB, axis=1) if len(beams) else np.zeros((0,), dtype=float)
        AB_sq = np.sum(AB**2, axis=1) if len(beams) else np.zeros((0,), dtype=float)
        if len(AB_sq):
            AB_sq[AB_sq == 0] = 1e-9

        def _assign_one_way(sample_pts):
            """Project each sample point along +/- d1 onto non-parallel perimeter beams.

            Returns (assigned_beam_idx, assigned_t, valid_mask) where invalid points
            have assigned_beam_idx == -1 and valid_mask == False.
            """
            M = len(sample_pts)
            assigned_b = np.full(M, -1, dtype=np.int64)
            assigned_t = np.zeros(M, dtype=np.float64)
            if M == 0 or len(beams) == 0:
                return assigned_b, assigned_t, np.zeros(M, dtype=bool)

            # cross(d1, AB_b) for each beam b; parallel beams have |cross| <= 1e-7 * L_b
            cross_d_E = d1[0] * AB[:, 1] - d1[1] * AB[:, 0]
            active_beams = np.flatnonzero(np.abs(cross_d_E) > 1e-7 * np.maximum(AB_len, 1e-9))
            if len(active_beams) == 0:
                return assigned_b, assigned_t, np.zeros(M, dtype=bool)

            best_pos_dist = np.full(M, np.inf, dtype=np.float64)
            best_pos_b = np.full(M, -1, dtype=np.int64)
            best_pos_t = np.zeros(M, dtype=np.float64)

            best_neg_dist = np.full(M, np.inf, dtype=np.float64)
            best_neg_b = np.full(M, -1, dtype=np.int64)
            best_neg_t = np.zeros(M, dtype=np.float64)

            px_s = sample_pts[:, 0]
            py_s = sample_pts[:, 1]

            for b_idx in active_beams:
                ax, ay = A[b_idx, 0], A[b_idx, 1]
                ex, ey = AB[b_idx, 0], AB[b_idx, 1]
                denom = cross_d_E[b_idx]
                # Solve P + s*d1 = A + t*E:
                #   s = cross(A - P, E) / cross(d1, E)
                #   t = cross(d1, P - A) / cross(d1, E)
                wx = ax - px_s
                wy = ay - py_s
                s_val = (wx * ey - wy * ex) / denom
                t_val = (d1[0] * (-wy) - d1[1] * (-wx)) / denom
                on_seg = (t_val >= -1e-6) & (t_val <= 1.0 + 1e-6)
                if not np.any(on_seg):
                    continue
                t_clip = np.clip(t_val, 0.0, 1.0)

                fwd = on_seg & (s_val >= -1e-9)
                if np.any(fwd):
                    d_fwd = np.maximum(s_val, 0.0)
                    better = fwd & (d_fwd < best_pos_dist)
                    best_pos_dist[better] = d_fwd[better]
                    best_pos_b[better] = b_idx
                    best_pos_t[better] = t_clip[better]

                bwd = on_seg & (s_val <= 1e-9)
                if np.any(bwd):
                    d_bwd = np.maximum(-s_val, 0.0)
                    better = bwd & (d_bwd < best_neg_dist)
                    best_neg_dist[better] = d_bwd[better]
                    best_neg_b[better] = b_idx
                    best_neg_t[better] = t_clip[better]

            has_pos = best_pos_b >= 0
            has_neg = best_neg_b >= 0
            both = has_pos & has_neg
            only_pos = has_pos & ~has_neg
            only_neg = has_neg & ~has_pos

            choose_neg = both & (best_neg_dist < best_pos_dist)
            choose_pos = both & ~choose_neg

            assigned_b[choose_neg] = best_neg_b[choose_neg]
            assigned_t[choose_neg] = best_neg_t[choose_neg]
            assigned_b[choose_pos] = best_pos_b[choose_pos]
            assigned_t[choose_pos] = best_pos_t[choose_pos]

            assigned_b[only_pos] = best_pos_b[only_pos]
            assigned_t[only_pos] = best_pos_t[only_pos]
            assigned_b[only_neg] = best_neg_b[only_neg]
            assigned_t[only_neg] = best_neg_t[only_neg]

            return assigned_b, assigned_t, (assigned_b >= 0)

        if len(valid_pts) > 0 and len(beams) > 0:
            if is_one_way:
                closest_beam_indices, closest_t, assigned_mask = _assign_one_way(valid_pts)
                n_assigned = int(np.count_nonzero(assigned_mask))
                if n_assigned > 0 and exact_polygon_area > 0.0:
                    unit_point_force = exact_polygon_area / n_assigned
            else:
                P = valid_pts[:, np.newaxis, :]
                AP = P - A[np.newaxis, :, :]

                t = np.sum(AP * AB[np.newaxis, :, :], axis=2) / AB_sq[np.newaxis, :]
                t = np.clip(t, 0.0, 1.0)

                Proj = A[np.newaxis, :, :] + t[:, :, np.newaxis] * AB[np.newaxis, :, :]
                Dists = np.linalg.norm(P - Proj, axis=2)

                closest_beam_indices = np.argmin(Dists, axis=1)
                closest_t = t[np.arange(len(valid_pts)), closest_beam_indices]
                if exact_polygon_area > 0.0:
                    unit_point_force = exact_polygon_area / len(valid_pts)

            from scipy.ndimage import gaussian_filter1d

            for b_idx, beam in enumerate(beams):
                mask = (closest_beam_indices == b_idx)
                t_vals = closest_t[mask]
                if len(t_vals) == 0: continue
                hist, _ = np.histogram(t_vals, bins=num_bins, range=(0.0, 1.0))
                
                raw_total = hist.sum()
                if raw_total > 0:
                    smoothed = gaussian_filter1d(hist.astype(np.float64), sigma=2.0, mode='nearest')
                    smoothed_total = smoothed.sum()
                    if smoothed_total > 0:
                        smoothed *= (raw_total / smoothed_total)                               
                    hist = smoothed
                
                beam_hists[b_idx] = hist
                beam_lengths[b_idx] = beam['length']

        palette = np.array([
            [0.85, 0.35, 0.30, 0.55], [0.35, 0.60, 0.45, 0.55],
            [0.30, 0.50, 0.75, 0.55], [0.85, 0.65, 0.25, 0.55],
            [0.55, 0.40, 0.65, 0.55], [0.30, 0.65, 0.65, 0.55],
        ])

        heat_res = 100
        hxs = np.linspace(min_x, max_x, heat_res)
        hys = np.linspace(min_y, max_y, heat_res)
        HX, HY = np.meshgrid(hxs, hys)
        hpx, hpy = HX.ravel(), HY.ravel()

        h_inside = np.zeros(len(hpx), dtype=bool)
        for i in range(n_nodes):
            j = (i + 1) % n_nodes
            p1x, p1y = nodes_xy[i]
            p2x, p2y = nodes_xy[j]
            dy_edge = p2y - p1y
            if dy_edge == 0: dy_edge = 1e-9
            intersect = ((p1y > hpy) != (p2y > hpy)) & (hpx < (p2x - p1x) * (hpy - p1y) / dy_edge + p1x)
            h_inside ^= intersect

        h_faces = np.zeros((0, 3), dtype=np.uint32)
        h_verts_flat = np.zeros((0, 3), dtype=np.float32)
        h_colors_flat = np.zeros((0, 4), dtype=np.float32)

        if len(beams) > 0:
            Hp = np.column_stack([hpx, hpy])
            if is_one_way:
                h_beam_idx, _, h_ok = _assign_one_way(Hp)
                h_colors_flat = np.tile(np.array([0.5, 0.5, 0.5, 0.35], dtype=np.float32), (len(Hp), 1))
                if np.any(h_ok):
                    h_colors_flat[h_ok] = palette[h_beam_idx[h_ok] % len(palette)].astype(np.float32)
            else:
                HAP = Hp[:, np.newaxis, :] - A[np.newaxis, :, :]
                Ht = np.sum(HAP * AB[np.newaxis, :, :], axis=2) / AB_sq[np.newaxis, :]
                Ht = np.clip(Ht, 0.0, 1.0)
                HProj = A[np.newaxis, :, :] + Ht[:, :, np.newaxis] * AB[np.newaxis, :, :]
                HDists = np.linalg.norm(Hp[:, np.newaxis, :] - HProj, axis=2)
                h_beam_idx = np.argmin(HDists, axis=1)
                h_colors_flat = palette[h_beam_idx % len(palette)].astype(np.float32)
            h_verts_flat = np.column_stack([hpx, hpy, np.full(len(hpx), snap['z_val'])]).astype(np.float32)

            h_inside_grid = h_inside.reshape(heat_res, heat_res)
            idx_grid = np.arange(heat_res * heat_res).reshape(heat_res, heat_res)
            tl, tr = idx_grid[:-1, :-1], idx_grid[:-1, 1:]
            bl, br = idx_grid[1:, :-1],  idx_grid[1:, 1:]
            quad_ok = (h_inside_grid[:-1, :-1] & h_inside_grid[:-1, 1:] &
                       h_inside_grid[1:, :-1]  & h_inside_grid[1:, 1:])

            if np.any(quad_ok):
                tl_ok, tr_ok = tl[quad_ok], tr[quad_ok]
                bl_ok, br_ok = bl[quad_ok], br[quad_ok]
                h_faces = np.vstack([
                    np.column_stack([tl_ok, bl_ok, br_ok]),
                    np.column_stack([tl_ok, br_ok, tr_ok]),
                ]).astype(np.uint32)

        heatmap_entry = {'verts': h_verts_flat, 'colors': h_colors_flat, 'faces': h_faces}
        heat_points = h_verts_flat[h_inside] if len(h_verts_flat) > 0 else np.zeros((0, 3))
        heat_colors = h_colors_flat[h_inside] if len(h_colors_flat) > 0 else np.zeros((0, 4))

        result = {
            'area_id': self.area_id,
            'sig': self.geom_sig,
            'perimeter_beam_ids': [b['id'] for b in beams],                  
            'beam_hists': beam_hists,
            'beam_lengths': beam_lengths,
            'unit_point_force': unit_point_force,
            'heatmap_entry': heatmap_entry,
            'heat_points': heat_points,
            'heat_colors': heat_colors,
        }
        
        self.signals.finished.emit(result)
