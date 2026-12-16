"""Record the live OpenSees fiber sections without touching native hinges.

Geometry is stored once in info.opensees_hinge_sections; accepted-state
responses use hinge_states, keyed by frame:solver-element:section-index.
Because fiber data is huge, hinge_states is thinned to ~150 snapshots. A second,
light record -- info.opensees_hinge_history -- keeps [eps, kz, ky] and [P, Mz, My]
of EVERY section at EVERY accepted step (no fibers), so moment-curvature loops and
their energy are exact. Layout: {key: {"steps": [n...], "d": [[eps,kz,ky]...],
"f": [[P,Mz,My]...]}} -- each section has its own step list.
The vectors retain OpenSees ordering: [P, Mz, My, T, Vy, Vz] and its
work-conjugate deformations. All values are SI. Actual fiber stresses AND
strains are recorded, including cyclic material history and centroids.
"""

import copy
import math

from core.reinforcement_geometry import section_tie_geometry
from core.fiber_validity import FiberValidityTracker, section_strain_limits

def _finite_vector(values, minimum=1):
    result = [float(v) for v in values]
    if len(result) < minimum or not all(map(math.isfinite, result)):
        raise ValueError("empty, incomplete or non-finite response")
    return result

def _short(values):
    """7 significant digits: enough for plots/tables, ~half the JSON size."""
    return [float(f"{v:.7g}") for v in values]

class OpenSeesHingeRecorder:
    """Read-only recorder; call capture only at a committed solver state.

    A failed response is omitted and reported, never filled with zeros or
    reconstructed from native materials. Springs are deliberately excluded:
    their slip/deformation units differ from beam-section strain/curvature.
    """

    def __init__(self, converter, ops):
        self.converter = converter
        self.ops = ops
        self.sections = {}
        self.warnings = []
        self.history = {}
        self._targets = []
        self._fiber_response = {}
        self._reinforcement_snapshots = {}
        self._discovery_failures = []
        self._discover()
        self.validity = FiberValidityTracker(self.sections)
        for key, reason in self._discovery_failures:
            self.validity.unavailable(key, reason)

    def _warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def _built_for_element(self, element_tag, section_name):
        """Select the emitted mesh variant, retaining support for legacy builders."""
        builder = getattr(self.converter, "_nl_builder", None)
        if builder is None:
            return {}
        lookup = getattr(builder, "built_for_element", None)
        if lookup is not None:
            built = lookup(element_tag)
            if built:
                return built
        return getattr(builder, "_built", {}).get(section_name) or {}

    def _reinforcement_snapshot(self, section_name):
        """Freeze the built section's drawing once, separate from step histories.

        Bar positions/areas come from the emitted SectionPlan. These drawings
        remain reference geometry; transverse steel is not a solver fiber.
        Missing legacy converter data must not interrupt response recording.
        """
        if section_name in self._reinforcement_snapshots:
            return self._reinforcement_snapshots[section_name]
        snapshot = None
        builder = getattr(self.converter, "_nl_builder", None)
        if builder is not None:
            try:
                source = builder.sections[section_name]
                built = builder._built.get(section_name) or {}
                plan = built.get("plan") or builder._plans.get(section_name)
                if plan is not None:
                    if source["type"] == "rectangular":
                        b, h = float(source["b"]), float(source["h"])
                        outline = [[-b / 2, -h / 2], [b / 2, -h / 2],
                                   [b / 2, h / 2], [-b / 2, h / 2]]
                    elif source["type"] == "circular":
                        radius = float(source["d"]) / 2
                        outline = [[radius * math.cos(2 * math.pi * i / 96),
                                    radius * math.sin(2 * math.pi * i / 96)] for i in range(96)]
                    elif source["type"] == "octagonal":
                        from core.octagonal_geometry import octagon_vertices
                        outline = [list(point) for point in octagon_vertices(source["d"])]
                    elif source["type"] == "tee":
                        from core.properties import tee_geometry_from_dict
                        outline = tee_geometry_from_dict(source)["outline"]
                    else:
                        raise ValueError("unsupported reinforcement outline")
                    reinforcement = source.get("reinforcement") or {}
                    bar_meta = getattr(plan, "bar_meta", ())
                    rebars = []
                    for index, (y, z, area) in enumerate(plan.bars):
                        if index < len(bar_meta) and bar_meta[index].get("size"):
                            bar_ids = [bar_meta[index]["size"]]
                        else:
                            if plan.design == "beam":
                                field = ("top_bar_size" if index < reinforcement.get("top_bar_count", 0)
                                         else "bottom_bar_size")
                            else:
                                field = "long_bar_size"
                            bar_ids = [reinforcement.get(field)]
                        diameter = next((builder.dia[bar_id] for bar_id in bar_ids
                                         if bar_id in builder.dia and bar_id in builder.area and
                                         math.isclose(area, builder.area[bar_id], rel_tol=1e-12)),
                                        math.sqrt(4 * area / math.pi))
                        rebars.append([float(y), float(z), float(diameter)])
                    concrete = plan.concrete.get("core") or plan.concrete.get("cover") or {}
                    parameters = concrete.get("params") or {}
                    snapshot = {
                        "outline": outline, "rebars": rebars,
                        "ties": section_tie_geometry(source, reinforcement, builder.dia),
                        "confinement_model": parameters.get("confinement_model", ""),
                        "concrete_model": parameters.get("os_model", ""),
                    }
            except Exception as exc:
                self._warn(f"Section {section_name}: reinforcement drawing unavailable ({exc}).")
        self._reinforcement_snapshots[section_name] = snapshot
        return snapshot

    def _discover(self):
        conv = self.converter
        nonlinear = set(conv.nl_elements)
        for eid, chain in conv.split_info.items():
            element = conv.elements[eid]
            for segment, tag in enumerate(chain["ele_tags"]):
                if tag not in nonlinear:
                    continue
                try:
                    points = _finite_vector(self.ops.eleResponse(tag, "integrationPoints"))
                    weights = _finite_vector(self.ops.eleResponse(tag, "integrationWeights"))
                    if len(points) != len(weights):
                        raise ValueError("integration point/weight count mismatch")
                except Exception as exc:
                    self._warn(f"Frame {eid}, OpenSees element {tag}: section locations unavailable ({exc}).")
                    self._discovery_failures.append((f"{eid}:{tag}",
                        "A nonlinear element's integration-section locations were not available."))
                    continue
                # Legacy observation-only converters can expose native section locations without a rule receipt.
                receipts = getattr(getattr(conv, "_nl_builder", None), "integration_receipts", {})
                receipt = receipts.get(tag) or {}
                integration = receipt.get("emitted_rule", "not recorded")
                lengths = receipt.get("hinge_lengths_m", (0., 0.))
                for index, (point, weight) in enumerate(zip(points, weights), 1):
                    key = f"{eid}:{tag}:{index}"
                    meta = {
                        "element_id": int(eid), "element_tag": int(tag),
                        "section_index": index, "section_name": element["sec_name"],
                        "segment_index": segment + 1, "integration": integration,
                        "position_m": point, "integration_weight_m": weight,
                        "fibers": [],
                    }
                    builder = getattr(conv, "_nl_builder", None)
                    meta["strain_limits"] = section_strain_limits(builder, element["sec_name"])
                    built = self._built_for_element(tag, element["sec_name"])
                    mesh = built.get("mesh") or {}
                    if (mesh.get("policy") or {}).get("mode") == "uniaxial":
                        meta["fiber_mesh"] = copy.deepcopy(mesh)
                    snapshot = self._reinforcement_snapshot(element["sec_name"])
                    if snapshot is not None:
                        meta["reinforcement_geometry"] = snapshot
                                                                         
                    if ((index == 1 and lengths[0] > 0) or
                        (index == len(points) and lengths[1] > 0)):
                        meta["hinge_length_m"] = weight
                    self.sections[key] = meta
                    self._targets.append((key, tag, index))

    def _fibers(self, key, tag, index):
        cached = self._fiber_response.get(key)
        known = self.sections[key]["fibers"]
        if cached and known:
                                                                                           
            response, width = cached
            flat = self.ops.eleResponse(tag, "section", index, response)
            if len(flat) != len(known) * width:
                raise ValueError("fiber count changed during this analysis")
            if flat[0] != known[0]["y"] or flat[1] != known[0]["z"]:
                raise ValueError("fiber geometry/order changed during this analysis")
            stresses = [float(v) for v in flat[width - 2::width]]
            strains = [float(v) for v in flat[width - 1::width]]
            if not (all(map(math.isfinite, stresses)) and all(map(math.isfinite, strains))):
                raise ValueError("non-finite fiber stress/strain")
            return known, stresses, strains
        choices = (cached,) if cached else (("fiberData2", 6), ("fiberData", 5))
        error = None
        for response, width in choices:
            try:
                flat = _finite_vector(self.ops.eleResponse(tag, "section", index, response), width)
                if len(flat) % width:
                    raise ValueError("invalid fiber row width")
                rows = [flat[j:j + width] for j in range(0, len(flat), width)]
                geometry, stresses, strains = [], [], []
                source_name = self.sections[key]["section_name"]
                builder = getattr(self.converter, "_nl_builder", None)
                built = self._built_for_element(tag, source_name)
                plan = built.get("plan")
                cap_cells = getattr(plan, "cap_cells", [])
                mesh = built.get("mesh") or {}
                strip_cells = []
                if (mesh.get("policy") or {}).get("mode") == "uniaxial" or getattr(plan, "shape", None) == "tee":
                    strip_cells = builder.fiber_cells_for_built(built)
                for fiber_index, row in enumerate(rows):
                    if row[2] <= 0:
                        raise ValueError("nonpositive fiber area")
                    geometry.append({"y": row[0], "z": row[1], "area": row[2],
                                     "material_tag": int(row[3]) if width == 6 else None})
                    if fiber_index < len(strip_cells):
                        cell = strip_cells[fiber_index]
                        if (math.isclose(row[0], cell["y"], rel_tol=1e-9, abs_tol=1e-11)
                                and math.isclose(row[1], cell["z"], rel_tol=1e-9, abs_tol=1e-11)
                                and math.isclose(row[2], cell["area"], rel_tol=1e-9)):
                            geometry[-1]["polygon"] = copy.deepcopy(cell["polygon"])
                            geometry[-1]["role"] = cell["role"]
                        else:
                            self._warn(f"Section {key}: recorded fiber {fiber_index + 1} does not "
                                       "match the emitted strip cell; its boundaries are unavailable.")
                    for cell in cap_cells:
                        cy, cz = builder._to_os(cell["y"], cell["z"])
                        if (math.isclose(row[0], cy, abs_tol=1e-13)
                                and math.isclose(row[1], cz, abs_tol=1e-13)
                                and math.isclose(row[2], cell["area"], rel_tol=1e-12)):
                            geometry[-1]["polygon"] = [list(builder._to_os(y,z)) for y,z in cell["polygon"]]
                            geometry[-1]["role"] = "cover"
                            break
                    stresses.append(row[-2])
                    strains.append(row[-1])
                self._fiber_response[key] = (response, width)
                return geometry, stresses, strains
            except Exception as exc:
                error = exc
        raise ValueError(f"fiber stress/strain unavailable ({error})")

    def capture_light(self, step):
        """Per-step M-kappa history: section deformation [eps, kz, ky] and force [P, Mz, My] of every
        section, WITHOUT reading fibers (2 reads per section), so it is cheap enough for every accepted
        step. Call only at a committed solver state. A failed read skips that section for this step
        (reported once); each section keeps its own step list, so alignment is never guessed."""
        for key, tag, index in self._targets:
            try:
                d = _finite_vector(self.ops.eleResponse(tag, "section", index, "deformation"), 3)[:3]
                f = _finite_vector(self.ops.eleResponse(tag, "section", index, "force"), 3)[:3]
            except Exception as exc:
                self._warn(f"OpenSees section {key}: light history skipped at step {step} ({exc}).")
                self.validity.unavailable(key, "Accepted-step section response is missing.")
                continue
            self.validity.observe(key, step, d, f)
            h = self.history.get(key)
            if h is None:
                h = self.history[key] = {"steps": [], "d": [], "f": []}
            h["steps"].append(int(step))
            h["d"].append(_short(d))
            h["f"].append(_short(f))

    def capture(self, step=None):
        states = {}
        for key, tag, index in self._targets:
            try:
                deformation = _finite_vector(self.ops.eleResponse(tag, "section", index, "deformation"), 3)
                force = _finite_vector(self.ops.eleResponse(tag, "section", index, "force"), 3)
                geometry, stresses, strains = self._fibers(key, tag, index)
                previous = self.sections[key]["fibers"]
                if previous and geometry is not previous and previous != geometry:
                    raise ValueError("fiber geometry/order changed during this analysis")
                self.sections[key]["fibers"] = geometry
                self.validity.check_geometry(key, deformation, strains)
                if step == 0:
                    self.validity.observe(key, 0, deformation, force)
                states[key] = {"section_deformation": _short(deformation), "section_force": _short(force),
                               "fiber_stress": _short(stresses), "fiber_strain": _short(strains)}
            except Exception as exc:
                self._warn(f"OpenSees section {key}: response omitted ({exc}).")
        return states
