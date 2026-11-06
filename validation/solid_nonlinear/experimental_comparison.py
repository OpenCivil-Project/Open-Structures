"""Reproducible, explicitly limited initial-elastic Gill No.2 comparison.

The experiment is cyclic RC. This script evaluates an uncracked, perfectly
bonded continuum baseline only; it cannot validate the nonlinear RC model.
The actual force-displacement values are read from the preserved local source.
"""

import argparse
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import spsolve

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from solid_test_support import assemble_elastic, block_mesh, surface_load
from core.solver.solid_elements.embedded_reinforcement import build_embedded_bars
from core.solver.solid_elements.materials import LinearElastic3D
from core.solver.solid_elements.nonlinear_element import NonlinearTet10


def _verified_experimental_source():
    source = json.loads((ROOT / "validation/solid_nonlinear/gill_no2_source.json").read_text())
    data = (ROOT / source["experimental_data_path"]).read_bytes()
    canonical_hash = hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()
    if canonical_hash != source["experimental_data_sha256_lf"]:
        raise ValueError("Experimental source content hash has changed")
    return source, data


def compare(divisions=(4, 2, 2)):
    source, data = _verified_experimental_source()
    measured = source["measured_properties"]
    # Explicit empirical estimate, not a measured modulus or calibration.
    concrete_E = 4700. * np.sqrt(measured["fc_MPa"]) * 1e6
    steel_E = 200e9
    breadth = measured["section_width_mm"] / 1000.
    depth = measured["section_depth_mm"] / 1000.
    length = measured["length_to_inflection_mm"] / 1000.
    dm = block_mesh(divisions, (length, breadth, depth),
                    material={"E": concrete_E, "nu": .2})
    for n in dm.nodes:
        n["coords"][1:] -= np.array((breadth, depth)) / 2.
    for el in dm.elements:
        el["coords"] = np.array([dm.nodes[i]["coords"] for i in el["node_indices"]])
    hosts = [NonlinearTet10(el["coords"], LinearElastic3D(concrete_E, .2)) for el in dm.elements]
    cover_to_center = (measured["clear_cover_mm"] + measured["longitudinal_diameter_mm"] / 2.) / 1000.
    y = np.linspace(-breadth / 2. + cover_to_center, breadth / 2. - cover_to_center, 4)
    z = np.linspace(-depth / 2. + cover_to_center, depth / 2. - cover_to_center, 4)
    positions = [(yi, zi) for yi in y for zi in z
                 if yi in (y[0], y[-1]) or zi in (z[0], z[-1])]
    if len(positions) != measured["longitudinal_bar_count"]:
        raise ValueError("Longitudinal bar layout count mismatch")
    definitions = [dict(id=i + 1, start=[0., yi, zi], end=[length, yi, zi],
                        area=np.pi * (measured["longitudinal_diameter_mm"] / 1000.) ** 2 / 4.,
                        material={"E": steel_E, "fy": measured["longitudinal_fy_MPa"] * 1e6})
                   for i, (yi, zi) in enumerate(positions)]
    bars = build_embedded_bars(definitions, hosts, [el["id"] for el in dm.elements])
    stiffness = assemble_elastic(dm)
    rows, cols, data_values = [], [], []
    for host_index, segment in bars:
        local = segment.evaluate(np.zeros(30)).stiffness
        dofs = np.array([3 * n + i for n in dm.elements[host_index]["node_indices"] for i in range(3)])
        rows.extend(np.repeat(dofs, 30))
        cols.extend(np.tile(dofs, 30))
        data_values.extend(local.ravel())
    stiffness += coo_matrix((data_values, (rows, cols)), shape=stiffness.shape).tocsc()
    unit_shear = surface_load(dm, lambda p: np.isclose(p[0], length),
                              lambda p: np.array((0., 1. / (breadth * depth), 0.)))
    unit_axial = surface_load(dm, lambda p: np.isclose(p[0], length),
                              lambda p: np.array((-1. / (breadth * depth), 0., 0.)))
    free = np.ones(dm.total_dofs, dtype=bool)
    for n in dm.nodes:
        if np.isclose(n["coords"][0], 0.):
            free[3 * n["idx"]:3 * n["idx"] + 3] = False
    u_shear = np.zeros(dm.total_dofs)
    u_shear[free] = spsolve(stiffness[free][:, free], unit_shear[free])
    compliance = float(unit_shear @ u_shear)
    lateral_stiffness = 1. / compliance
    axial_u = np.zeros(dm.total_dofs)
    axial_load = measured["axial_load_kN"] * 1000.
    axial_u[free] = spsolve(stiffness[free][:, free], unit_axial[free] * axial_load)
    comparisons = []
    for displacement_mm, force_kN in source["comparison_points_first_positive_loading"]:
        predicted_force = lateral_stiffness * displacement_mm / 1e6
        predicted_displacement = compliance * force_kN * 1e6
        comparisons.append({"measured_displacement_mm": displacement_mm,
                            "measured_force_kN": force_kN,
                            "predicted_force_kN_at_measured_displacement": predicted_force,
                            "predicted_displacement_mm_at_measured_force": predicted_displacement,
                            "force_relative_error": (predicted_force - force_kN) / force_kN})
    return {
        "reference": source["reference"],
        "experimental_source_sha256": hashlib.sha256(data).hexdigest(),
        "experimental_source_sha256_lf": source["experimental_data_sha256_lf"],
        "comparison_status": "diagnostic_initial_elastic_baseline_only",
        "nonlinear_experimental_validation": "not_established",
        "mesh_divisions": list(divisions), "tet10_count": len(dm.elements),
        "node_count": len(dm.nodes), "bar_count": len(definitions),
        "embedded_segment_count": len(bars),
        "concrete_E_estimate_Pa": float(concrete_E), "steel_E_assumption_Pa": steel_E,
        "lateral_stiffness_N_per_m": lateral_stiffness,
        "axial_load_N": axial_load,
        "axial_load_transverse_displacement_m": float(unit_shear @ axial_u),
        "points": comparisons,
        "assumptions_and_limits": [
            "Half-specimen cantilever with length to inflection; exact double-ended boundary conditions not reconstructed.",
            "E_c=4700 sqrt(fc[MPa]) MPa is an estimate; measured modulus not available in metadata.",
            "Uniform end shear and axial traction; plane root fixed.",
            "Perfect-bond longitudinal reinforcement, additive steel volume; no transverse ties/confinement.",
            "Linear concrete and elastic initial steel tangent; no cracking, cyclic damage, plasticity or geometric effects in this comparison.",
            "Axial stress cannot change lateral stiffness in small-strain linear elasticity.",
            "No experimental accuracy acceptance criterion has been met by this diagnostic.",
            source["units_basis"]
        ]
    }


def nonlinear_compare(divisions=(6, 2, 2), control="force"):
    """Axial-preload then lateral-loading diagnostic, with failures preserved.

    Gf/Gc are declared assumptions. They are not fitted to the observed curve.
    Comparison points are forces; predicted displacements are reported without
    imposing an artificial experimental-accuracy pass threshold.
    """
    from core.solver.solid_elements.nonlinear_solver import (
        NewtonOptions, NonlinearConvergenceError, NonlinearSolidSolver)
    if control not in ("force", "displacement"):
        raise ValueError("Experimental diagnostic control must be force or displacement")
    source, data = _verified_experimental_source()
    measured = source["measured_properties"]
    concrete_E = 4700. * np.sqrt(measured["fc_MPa"]) * 1e6
    ft = .3 * measured["fc_MPa"] ** (2. / 3.) * 1e6
    breadth = measured["section_width_mm"] / 1000.
    depth = measured["section_depth_mm"] / 1000.
    length = measured["length_to_inflection_mm"] / 1000.
    material = {"E": concrete_E, "nu": .2,
                "solid_material": {"model": "concrete_damage", "ft": ft,
                                   "fc": measured["fc_MPa"] * 1e6,
                                   "Gf": 100., "Gc": 15000.}}
    dm = block_mesh(divisions, (length, breadth, depth), material=material)
    for n in dm.nodes:
        n["coords"][1:] -= np.array((breadth, depth)) / 2.
        if np.isclose(n["coords"][0], 0.):
            n["restraints"][:3] = [True] * 3
    for el in dm.elements:
        el["coords"] = np.array([dm.nodes[i]["coords"] for i in el["node_indices"]])
    cover = (measured["clear_cover_mm"] + measured["longitudinal_diameter_mm"] / 2.) / 1000.
    y = np.linspace(-breadth / 2. + cover, breadth / 2. - cover, 4)
    z = np.linspace(-depth / 2. + cover, depth / 2. - cover, 4)
    positions = [(yi, zi) for yi in y for zi in z
                 if yi in (y[0], y[-1]) or zi in (z[0], z[-1])]
    reinforcement = [dict(id=i + 1, start=[0., yi, zi], end=[length, yi, zi],
                          area=np.pi * (measured["longitudinal_diameter_mm"] / 1000.) ** 2 / 4.,
                          material={"E": 200e9, "fy": measured["longitudinal_fy_MPa"] * 1e6,
                                    "H": 0.}) for i, (yi, zi) in enumerate(positions)]
    unit_shear = surface_load(dm, lambda p: np.isclose(p[0], length),
                              lambda p: np.array((0., 1. / (breadth * depth), 0.)))
    unit_axial = surface_load(dm, lambda p: np.isclose(p[0], length),
                              lambda p: np.array((-1. / (breadth * depth), 0., 0.)))
    axial_load = measured["axial_load_kN"] * 1000.
    maximum_force = source["comparison_points_first_positive_loading"][-1][1] * 1000.
    maximum_displacement = source["comparison_points_first_positive_loading"][-1][0] / 1000.
    controlled_dofs = [3 * n["idx"] + 1 for n in dm.nodes
                       if np.isclose(n["coords"][0], length)]

    def path(t):
        axial_factor = min(t / .25, 1.)
        shear_factor = max((t - .25) / .75, 0.)
        load = unit_axial * axial_load * axial_factor
        if control == "force":
            load += unit_shear * maximum_force * shear_factor
        return load

    targets = [.05, .10, .15, .20, .25]
    if control == "force":
        targets += [.25 + .75 * force * 1000. / maximum_force
                    for _, force in source["comparison_points_first_positive_loading"]]
        prescribed = None
    else:
        targets += [.25 + .75 * displacement / 1000. / maximum_displacement
                    for displacement, _ in source["comparison_points_first_positive_loading"]]
        # Compatible uniform lateral translation of the loaded end face;
        # longitudinal and out-of-plane displacement remain free there.
        def displacement_path(t):
            return maximum_displacement * max((t - .25) / .75, 0.)
        prescribed = {dof: displacement_path for dof in controlled_dofs}
    options = NewtonOptions(max_iterations=30, max_cutbacks=6,
                            minimum_step=1e-5, store_history=True)
    solver = NonlinearSolidSolver(dm, options=options, reinforcement=reinforcement)
    failure_message = None
    try:
        result = solver.solve(load_vector=path, prescribed_displacements=prescribed,
                              load_factors=targets)
    except NonlinearConvergenceError as failure:
        failure_message = str(failure)
        result = failure.partial_result
    if result is None:
        raise RuntimeError("No axial preload equilibrium state was obtained")
    preload_step = next((s for s in result.steps if np.isclose(s["load_factor"], .25)), None)
    transverse_reference = (float(unit_shear @ np.array(preload_step["displacements"]))
                            if preload_step is not None else 0.)
    points = []
    for measured_displacement, measured_force in source["comparison_points_first_positive_loading"]:
        factor = (.25 + .75 * measured_force * 1000. / maximum_force
                  if control == "force" else
                  .25 + .75 * measured_displacement / 1000. / maximum_displacement)
        step = next((s for s in result.steps if np.isclose(s["load_factor"], factor, atol=1e-12, rtol=0)), None)
        point = {"measured_displacement_mm": measured_displacement,
                 "measured_force_kN": measured_force, "target_reached": step is not None}
        if step is not None:
            if control == "force":
                predicted = (float(unit_shear @ np.array(step["displacements"])) - transverse_reference) * 1000.
                point.update({"predicted_displacement_mm_at_measured_force": predicted,
                              "displacement_relative_error": (predicted - measured_displacement) / measured_displacement})
            else:
                predicted = float(np.sum(np.array(step["reactions"])[controlled_dofs])) / 1000.
                point.update({"predicted_force_kN_at_measured_displacement": predicted,
                              "force_relative_error": (predicted - measured_force) / measured_force,
                              "imposed_displacement_mm": float(np.mean(np.array(step["displacements"])[controlled_dofs])) * 1000.})
            point.update({"equilibrium_residual_norm_N": step["residual_norm"],
                          "equilibrium_force_tolerance_N": step["force_tolerance"],
                          "max_tensile_damage": max(p["tensile_damage"] for e in step["element_results"] for p in e["integration_points"]),
                          "max_compression_damage": max(p["compression_damage"] for e in step["element_results"] for p in e["integration_points"])})
        points.append(point)
    return {
        "reference": source["reference"],
        "experimental_source_sha256": hashlib.sha256(data).hexdigest(),
        "experimental_source_sha256_lf": source["experimental_data_sha256_lf"],
        "comparison_status": "diagnostic_nonlinear_half_specimen_only",
        "constitutive_model_revision": "energy_consistent_strain_spectral_damage",
        "control": control,
        "nonlinear_experimental_validation": "not_established",
        "all_targets_converged": bool(result.converged),
        "failure_message": failure_message,
        "last_converged_path_factor": result.load_factor,
        "last_converged_lateral_force_kN": (float(np.sum(result.reactions[controlled_dofs])) / 1000.
                                            if control == "displacement" else
                                            maximum_force * max((result.load_factor - .25) / .75, 0.) / 1000.),
        "last_converged_lateral_displacement_mm": (float(unit_shear @ result.displacements) - transverse_reference) * 1000.,
        "mesh_divisions": list(divisions), "tet10_count": len(dm.elements),
        "node_count": len(dm.nodes), "bar_count": len(reinforcement),
        "accepted_step_count": len(result.steps), "failed_attempt_count": len(solver.failed_attempts),
        "concrete_parameters": material,
        "parameter_assumptions": "E=4700sqrt(fc) MPa, ft=.3fc^(2/3) MPa, Gf=100N/m and Gc=15000N/m; no curve fitting. At nu=.2 Gf/Gc are uncalibrated coupled multiaxial energy parameters.",
        "axial_load_N": axial_load,
        "points": points,
        "assumptions_and_limits": [
            "Cantilever half-specimen boundary approximation; exact double-ended test fixture not reconstructed.",
            "Perfect bond, additive longitudinal steel volume; transverse ties and confinement omitted.",
            "Energy-consistent Miehe strain spectral damage without concrete plastic strain or validated cyclic hysteresis.",
            "At nu=.2 compression can activate transverse tensile-energy damage; fc is not guaranteed to equal measured uniaxial compression strength.",
            "First monotonic positive branch only; no experimental unloading/reversal comparison.",
            "Small strain excludes axial geometric stiffness/P-delta effects.",
            "One mesh and one quadrature order: experimental and mesh-objective nonlinear accuracy not established.",
            "Displacement control imposes uniform end-face lateral translation and holds that translation zero during axial preload; longitudinal/out-of-plane end-face DOFs remain free." if control == "displacement" else "Force control uses uniform lateral end-face traction.",
            "No experimental accuracy acceptance criterion is claimed.", source["units_basis"]
        ]
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--divisions", nargs=3, type=int, default=(4, 2, 2))
    parser.add_argument("--control", choices=("elastic", "force", "displacement"), default="elastic")
    args = parser.parse_args()
    report = (compare(tuple(args.divisions)) if args.control == "elastic" else
              nonlinear_compare(tuple(args.divisions), control=args.control))
    payload = json.dumps(report, indent=2, allow_nan=False)
    if args.output:
        args.output.write_text(payload + "\n", encoding="utf-8")
    print(payload)


if __name__ == "__main__":
    main()
