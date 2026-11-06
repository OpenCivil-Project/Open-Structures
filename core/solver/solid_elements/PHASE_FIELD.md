# Spatial AT1 fracture in the existing solid workflow

The existing editable frame model remains the input: beam sections, member
orientations/insertion offsets, supports and loads are converted by the solid
mesher. `PhaseFieldSolidSolver` consumes that meshed data manager. It introduces
no additional editable element type or `.mf` connectivity schema.

## Mechanical potential and closure

Engineering Voigt strain is `[Exx,Eyy,Ezz,2Exy,2Eyz,2Exz]`; stress has true tensor
shears. For small strains use the infinitesimal tensor; for the total-Lagrangian
option use Green-Lagrange strain and reference volume, with second-Piola
constitutive stress and Cauchy stress in displayed results.

The spectral strain-energy split is

```
W+ = lambda/2 * <tr(E)>+^2 + mu * E+:E+
W- = lambda/2 * <tr(E)>-^2 + mu * E-:E-
g(d) = (1-k)*(1-d)^2 + k
psi(E,d) = g(d)*W+(E) + W-(E).
```

`phase_field_material.py` derives stress, fixed-phase tangent, and mixed
strain/phase derivative from this one potential. `g(0)=1` exactly. The spectral
derivative uses divided differences for repeated nonzero eigenvalues and a
centered generalized derivative at zero. Normalized eigenvalues keep that
derivative accurate for very small opposite-sign strains during closure.

The phase does not heal when compression closes a damaged region. For negative
definite strain, `W+=0` and full elastic compressive stiffness returns even at
`d=1`. Positive transverse strain during free lateral compression can still be
degraded by this spectral split. There is no crack-face contact/friction,
aggregate interlock, concrete compressive plasticity/damage, confinement or
calibrated cyclic concrete hysteresis in this branch. No local tensile damage
law is applied in addition to the spatial fracture phase.

In pure shear the positive and negative principal-strain energies are equal.
At d=1, the remaining shear stiffness is `(1+k)*G/2`, as follows directly from
the verified potential. A fully developed phase region therefore is not a
traction-free displacement crack. Its remaining shear response must not be
described as calibrated crack-face friction or aggregate interlock, nor does
the phase value alone validate a cracked RC member's load capacity.

Phase-field integration-point outputs explicitly flag
`compression_model="elastic_spectral_branch"`,
`compression_damage_supported=False` and `concrete_plasticity_supported=False`.
The independent local `ConcreteDamage3D` model has its own compression damage;
it is not combined with AT1 or presented as a verified concrete
damage-plasticity/confinement formulation.

## Spatial discretization and irreversibility

Displacement uses Tet10 interpolation. Phase uses the four corner barycentric
shape functions, so admissible corner values in `[0,1]` guarantee admissible
phase throughout the tetrahedron. For curved geometry, gradients are obtained
from the actual reference isoparametric Jacobian. Mid-edge phase values in the
viewer are interpolation of this same corner field.

AT1 has `w(d)=d`, normalization `cw=8/3`, and fracture functional

```
Gamma(d) = 3*Gc/8 * integral[d/l + l*|grad(d)|^2] dV_reference.
```

Here `Gc` is tensile crack-surface energy in J/m2, not the compression-softening
energy of `ConcreteDamage3D`. `l` is the spatial fracture length in metres.
For fixed current displacement, the phase subproblem is the convex quadratic

```
minimize 0.5*d^T A d - b^T d,  d_previous_accepted <= d <= 1
A = integral[2*(1-k)*W+*N^T*N + 3*Gc*l/4*grad(N)^T*grad(N)] dV
b = integral[2*(1-k)*W+ - 3*Gc/(8*l)]*N^T dV.
```

`W+` is the actual current energy, including unloading, rather than a maximum
energy history. L-BFGS-B finds a feasible candidate and sparse active-set
polishing follows when needed. An independent projected-gradient KKT check
determines acceptance. The objective optimizer's success flag is insufficient.
Lower-bound nodes require gradient >=0, upper-bound nodes gradient <=0, and
interior nodes zero gradient, within recorded absolute/relative tolerances.

Alternate fixed-phase displacement equilibrium and this QP. Both mechanical
force/correction convergence and phase KKT/change convergence must hold at the
same current displacement and phase before an increment is accepted. The
displacement-control variant also solves the actual load multiplier and checks
its work-conjugate displacement constraint. Failed coupled trials restore the
accepted phase and discard trial steel histories; automatic cutbacks reuse the
previous accepted lower bound. Checkpoints retain phase and steel history,
with a mesh/material/quadrature/formulation signature guarding continuation.

Alternating minimization finds a stationary branch of the coupled nonconvex
problem. It does not certify the global energy minimum or a unique crack path.

## Resolution and quadrature

The default resolution guard rejects a mesh whose maximum corner edge exceeds
`l`; it never silently accepts an unresolved phase field. The explicit
`require_resolved_mesh=False` option exists for verification studies and its
resolution status/edge/length are recorded in accepted results. Passing this
guard is necessary here, but does not replace a mesh convergence study or
establish objective fracture paths for an arbitrary RC model.

The default positive Keast14 rule is degree-five exact. All 126 barycentric
monomials through degree five are independently verified against factorial
simplex moments. Straight-sided small-strain Tet10 stiffness with quadratic
phase degradation needs degree four when all principal strains have one sign
and the split reduces to a linear elastic branch. Mixed-sign spectral
projection is generally nonpolynomial even away from a switch. It, spectral
switching and curved mappings still warrant quadrature studies.

Total-Lagrangian strain, displacement derivatives and phase degradation can
produce degree-six polynomial integrands even in an entirely tensile branch.
The independent test integrates such a potential by exact polynomial moments:
the reference energy is 2.20667168298 J, Keast14 relative error is
1.70788843453e-8, and Duffy5 relative error is 2.61622957895e-15. Duffy6 agrees
with the same exact answer. This checks the stated example; it is not a uniform
error bound for arbitrary TL fracture or a substitute for case-specific checks.
`quadrature="duffy5"` is available when higher integration order is needed.
Green-strain steel laws are not general finite-strain metal plasticity models.

## Independent verification actually executed

- Twelve local material tests passed in 0.564 s: independent elastic compliance,
  potential/stress/tangent finite differences, phase and mixed derivatives,
  exact closed-loop work across unilateral switches, compression closure,
  objectivity/repeated/zero/tiny principal strains, energy release and invalid
  inputs. This is constitutive verification, not propagation verification.
- The positive Keast14 moment test passed in 0.017 s.
- Seven initial spatial tests passed in 185.439 s. They cover an independent
  active-bound QP answer, homogeneous AT1 onset and displacement-controlled
  post-peak response, irreversible compression closure/checkpoint reload,
  failed coupled phase/steel rollback, the resolution guard, crack-surface
  energy convergence and an actual notch-driven spatial field growth test.
- Two TL phase tests passed in 3.101 s: force and geometric/material tangent
  finite differences against the potential and the exact degree-six integration
  comparison above. These tests remain mandatory, including the slower notch
  test; none is an opt-in skip.
- Complete constant-phase bounds and invalid shared-corner checkpoint rollback
  checks passed separately in 2.450 s and 3.533 s. Fresh/continued control paths
  were rechecked after completing initialization rollback (two tests, 5.931 s).
  The spatial test file now contains twelve distinct passing tests, executed in
  the focused groups above. Existing Tet10 regressions also passed: seventeen
  tests in 6.861 s.
- Seeded fresh displacement-control baseline relaxation was independently
  checked against the single-tetrahedron AT1 solution `[1,.92,.92,.94]`, before
  a deliberately failed first increment. It cannot accept an unrelaxed seed
  as its initial phase equilibrium. This check and the fresh/continued
  analytical controls passed together (three tests, 53.150 s under concurrent
  test/solver load).

For uniaxial tension at nu=0, the independently checked AT1 onset is
`epsilon_c=sqrt(3*Gc/(8*E*l*(1-k)))`. In the homogeneous post-onset stationary
solution, `d=1-epsilon_c^2/epsilon^2` and `sigma=g(d)*E*epsilon`. Thus `Gc/l`
determines strength; the local damage model's `ft` is not an independent
parameter of this AT1 model. At nonzero nu, the spectral split changes the
uniaxial energy driver and must be included in calibration.

The exact stationary isolated profile is
`d(x)=max(1-|x|/(2*l),0)^2`. Its normalized surface energy is `Gc`. For 8, 16
and 32 equal slices across its `4*l` support, the Tet4-interpolated profile
gives `Gc*(1+1/(2*n^2))`: with Gc=100 J/m2, 100.78125, 100.1953125 and
100.048828125 J/m2. The numerical integrals reproduce these independent
answers and converge with the exact factor four in successive errors.

The notched thin plate uses 96 straight-sided Tet10 elements, maximum corner
edge 0.108 m and l=0.11 m, with a pre-existing phase seed on half a central
plane. A zero-load accepted step relaxes the seed profile; subsequent opening
at 80% of the unnotched homogeneous onset strain increases phase ahead of the
accepted seed by more than 0.02 and fracture energy by more than 1%. Both phase
KKT and free mechanical equilibrium converge. This verifies numerical spatial
growth under stress redistribution. It does not validate experimental crack
trajectories, calibrated RC cyclic response, or mesh-converged notch paths; the
profile mesh and polynomial quadrature studies are separate controlled checks.

## Results and engineering limits

Each accepted element record preserves the four global corner indices/phase
values in `phase_field`, plus every integration point's phase, current energy,
stress and strain. Each accepted step stores global phase values, KKT and
mechanical convergence measures, reference fracture energy and bulk stored
energy. Displayed `tensile_damage=1-g(d)` is stiffness degradation, with truthful
phase/degradation labels. Iso-surfaces of the interpolated field identify a
diffuse variational fracture region; they are not explicit physical crack faces
or displacement discontinuities.

Existing section reinforcement supplies longitudinal embedded axial bars only.
Their steel volume is additive, with perfect bond. Ties, stirrup paths/hooks,
anchorage, bond slip, dowel action, confinement and fracture of reinforcement
are not inferred from incomplete section data. The current tests do not
establish agreement with a published reinforced-concrete experiment. Protected
frame, shell, general nonlinear and time-history formulations are not used by
this spatial solid module.
