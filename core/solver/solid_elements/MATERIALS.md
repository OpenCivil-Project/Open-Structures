# Solid constitutive formulations

These laws are used only by the small-strain solid solver. Existing hinge/fiber
hysteresis and the OpenSees concrete/steel catalog are uniaxial formulations.
Their state-machine design informed the pure trial/commit interface, but their
uniaxial stress laws were not substituted for three-dimensional constitutive
models. Protected frame and OpenSees implementations are unchanged.

## Conventions and state ownership

Strain vectors are `[epsilon_xx, epsilon_yy, epsilon_zz, gamma_xy, gamma_yz,
gamma_xz]`, with `gamma_ij = 2 epsilon_ij`. Stress vectors are `[sigma_xx,
sigma_yy, sigma_zz, tau_xy, tau_yz, tau_xz]`, with true tensor shear stresses.
Tension is positive. `stress @ strain` therefore equals `sigma : epsilon`.
`MaterialResponse.tangent[i,j]` is the derivative of stress entry `i` with
respect to total engineering-strain entry `j` at fixed committed history.

`integrate(strain, committed_state, characteristic_length)` returns stress,
tangent, a separate trial history dictionary, and numerical output fields. It
does not mutate its input or an internal hidden state. Every integration point
owns its history. The nonlinear equilibrium driver commits only an accepted
step. A rejected iteration or step discards trial histories. States must not be
shared by different integration points.

All moduli and strengths use consistent stress units. Fracture energies have
units of force/length (J/m2 in SI); characteristic length uses the model's length
unit. No units are inferred or converted by the constitutive routines.

## Isotropic elasticity

`LinearElastic3D` uses the Lamé constants

`G = E/[2(1+nu)]`, `lambda = E nu/[(1+nu)(1-2nu)]`.

The normal constitutive block has diagonal `lambda + 2G` and off-diagonal
`lambda`; engineering-shear diagonal entries are `G`. Positive finite `E` and
`-1 < nu < 0.5` are required. Exactly incompressible elasticity is not supported
by this displacement-based constitutive representation.

## Continuum steel: associative J2 plasticity

`J2Steel3D` implements backward-Euler radial return with isotropic linear
hardening. Given committed plastic strain `epsilon_p` and accumulated equivalent
plastic strain `alpha`, trial effective stress is

`sigma_tr = C : (epsilon - epsilon_p)`,
`s_tr = dev(sigma_tr)`, `q_tr = sqrt(3/2 s_tr:s_tr)`.

Yield strength is `fy + H alpha`. Elastic trials return `C`. For yielding,

`delta_gamma = [q_tr - (fy + H alpha)] / (3G + H)`,
`beta = 1 - 3G delta_gamma/q_tr`,
`sigma = vol(sigma_tr) + beta s_tr`,
`epsilon_p_new = epsilon_p + 3 delta_gamma s_tr/(2q_tr)`,
`alpha_new = alpha + delta_gamma`.

Tensor shear components in the plastic-strain increment are doubled before
storage in engineering Voigt form. This preserves plastic incompressibility.
The exact algorithmic tangent differentiates this radial-return update:

`D_alg = D_vol + beta D_dev + s_tr (d beta/d epsilon)`,
`d beta/d epsilon = -3G[1/((3G+H)q_tr) - delta_gamma/q_tr²] d q_tr/d epsilon`.

The implementation accounts for the factor of two in tensor stress contraction
when calculating `d q_tr/d epsilon`. Verification compares all six tangent
columns against independent centered differences and checks rotational
covariance, pure-shear yield/flow, pressure independence, trial rollback and
elastic unloading.

`H` is the derivative of yield strength with respect to accumulated plastic
strain. It is not the uniaxial post-yield slope. A desired uniaxial tangent `Et`
corresponds to `H = E Et/(E-Et)`. No kinematic hardening, Bauschinger effect,
bar buckling, fatigue or fracture is included.

## Embedded steel: a separate axial material

`UniaxialSteel` describes an actual bar's axial strain, not a continuum strain.
Perfect-bond compatibility belongs to the embedded element interpolation.
The bar's one-dimensional trial stress is `E(epsilon - epsilon_p)` and the
return increment is `[abs(sigma_tr)-(fy+H alpha)]/(E+H)`. Its plastic tangent is
`E H/(E+H)`, and it unloads elastically. State is independent at each bar
integration point. `UniaxialElastic` is available for elastic reinforcement
benchmarks. Neither law is implicitly converted into a three-dimensional solid
law.

## Concrete: energy-consistent spectral strain damage

`ConcreteDamage3D` is a local three-dimensional damage formulation based on a
spectral split of **strain energy**. The split follows Miehe, Welschinger and
Hofacker, *International Journal for Numerical Methods in Engineering* 83,
1273-1311 (2010), DOI `10.1002/nme.2861`. Only the constitutive energy split is
used; no phase-field, gradient, or spatial crack-propagation model is implemented.

Let `epsilon_plus`/`epsilon_minus` be the positive/negative eigenvalue parts of
the symmetric strain tensor, and `<x>+ = max(x,0)`, `<x>- = min(x,0)`. With
`mu = E/[2(1+nu)]`, the undegraded split energies are

`W+ = lambda/2 <tr epsilon>+² + mu epsilon_plus:epsilon_plus`,
`W- = lambda/2 <tr epsilon>-² + mu epsilon_minus:epsilon_minus`.

The free energy is `Psi = (1-d_t)W+ + (1-d_c)W-`. Stress is its derivative with
respect to strain at fixed damage:

`sigma_plus = lambda <tr epsilon>+ I + 2mu epsilon_plus`,
`sigma_minus = lambda <tr epsilon>- I + 2mu epsilon_minus`,
`sigma = (1-d_t)sigma_plus + (1-d_c)sigma_minus`.

Undamaged stress and tangent recover the original isotropic `E,nu` elasticity.
For `0 <= nu < 0.5`, both split energies are nonnegative. Concrete damage rejects
negative Poisson ratios. Each damage variable evolves irreversibly, so the local
Clausius-Duhem dissipation is

`Ddot = W+ d_t_dot + W- d_c_dot >= 0`.

Unequal fixed damage derives from a potential and cannot create net work in a
closed strain cycle. Independent tests verify zero closed-cycle work with
nonzero Poisson coupling, the energy derivative stress, tangent symmetry, and
nonnegative accumulated dissipation in a multiaxial loading/reversal path.

The unreleased effective-stress split used during development was replaced:
at fixed unequal damage it gave `Dxy=(1-d_t)lambda` and
`Dyx=(1-d_c)lambda` in mixed-sign stress. A closed rectangular strain cycle then
had work `lambda(d_t-d_c)Delta epsilon_x Delta epsilon_y`, which could be negative
under reversal. That nonconservative formulation is not retained.

### Energy histories and consistent tangent

Define `a² = 1 - 2nu²/(1+nu)`. Equivalent energy strains are

`kappa_t_trial = sqrt(2W+/(E a²))`,
`kappa_c_trial = sqrt(2W-/(E a²))`.

Stored histories are the maximum of their committed and trial values. For a
branch with reference strength `f`, history `kappa`, and positive length `l`,
damage is zero up to `kappa=f/E`; thereafter

`1-d = f/(E kappa) exp[-(kappa-f/E)/l]`.

The scale `a²` preserves virgin uniaxial tensile onset at `sigma=ft` for the
elastic free-lateral contraction state. At `nu=0`, tensile and compressive
uniaxial strength and exponential post-onset envelopes are exact. At nonzero
Poisson ratio, split-energy and lateral-equilibrium interactions alter the
post-onset uniaxial curve. In compression, positive transverse strains can drive
tensile energy damage; `fc` is consequently not guaranteed to equal the observed
uniaxial compression peak. General multiaxial and compression calibration is a
known limitation, not a validated concrete strength-surface model.

The algorithmic tangent differentiates the energy-derived stress. The spectral
derivative uses `[max(e_i,0)-max(e_j,0)]/(e_i-e_j)` and its repeated-eigenvalue
limit. Engineering input shears are mapped to tensor shear by one half. For an
active energy history, `d kappa/d epsilon = sigma_branch/(E a² kappa)`, so the
additional tangent term is

`-d'(kappa)/(E a² kappa) sigma_branch tensor sigma_branch`.

Fixed-history and active tangents are symmetric away from switching surfaces.
They may become indefinite during softening. At zero principal strains, zero
trace, and damage onset the law is nonsmooth; a generalized derivative is used.
Quadratic Newton convergence is not guaranteed at those switches. Line search
and step subdivision belong to the equilibrium driver.

### Fracture-energy regularization

For characteristic length `h` and tensile/compressive branch energy `G`, use

`l = G/(h f a²) - f/(2E)`.

The complete branch damage dissipation is calibrated to `G/h`. On active
monotonic loading, `W=E a² kappa²/2`. Its exact accumulated dissipation is

`D(kappa) = E a² (f/E)/2 [(f/E+2l) - (kappa+2l)exp(-(kappa-f/E)/l)]`.

It is zero before onset, nondecreasing thereafter, and tends to `G/h`. A stable
`expm1` form avoids cancellation near onset. `damage_dissipation` is the sum of
the branch quantities. `damage_dissipation_increment` reports the nonnegative
increase relative to committed history; reversible unloading adds none.
`stored_energy`, `tensile_energy` and `compression_energy` are also preserved.

At `nu=0`, the complete homogeneous monotonic uniaxial work additionally obeys
`h integral sigma d epsilon = G`, including the elastic work. Independent
quadrature verifies this for three lengths in both tension and compression.
This is exponential softening in equivalent energy strain, not an exact
traction-versus-measured-crack-opening law.

`h < 2 E G/(a² f²)` is required. Nonpositive softening lengths are rejected
rather than clipped. `Gf` and `Gc` must both be explicit positive inputs and the
characteristic length cannot change after integration. The element uses one
declared geometry-based length. Band energy calibration is not proof of general
mesh objectivity: direction-sensitive lengths, nonlocal/gradient regularization,
mesh refinement and experimental RC validation remain separate requirements.

### Physical scope and indicators

This is not concrete damage plasticity (CDP). It has no concrete plastic or
residual strain, confinement-dependent yield surface, dilatancy, nonlinear
ascending compression envelope, aggregate interlock, bond slip, fatigue or
validated cyclic hysteresis. Elastic secant unloading and unilateral spectral
stiffness changes are energy-consistent numerical behavior, not evidence of
accurate crack closure or measured RC cyclic response.

`crack_indicator` and `crushing_indicator` are numerical damage-initiation flags.
Damage fields are not explicit crack surfaces, physical widths, observed
spalling, or experimental specimen failure events. Successful mathematical and
equilibrium tests do not establish general reinforced-concrete physical accuracy.

## Configuration and backward compatibility

Existing dictionaries with `E`, `nu`, generic `type`, or an OpenSees uniaxial
material name continue to create elastic solids. Nonlinear laws require a
solid-only selector. Examples in SI:

```python
steel = {
    "E": 200e9, "nu": 0.3,
    "solid_model": "j2", "fy": 400e6, "H": 2e9,
}
concrete = {
    "E": 30e9, "nu": 0.2,
    "solid_material": {
        "model": "concrete_damage", "ft": 3e6, "fc": 30e6,
        "Gf": 100.0, "Gc": 12000.0,
    },
}
reinforcement = {"model": "steel", "E": 200e9, "fy": 400e6, "H": 2e9}
```

Unknown solid models and incomplete nonlinear parameters raise errors. A name
such as `Concrete04` cannot select a three-dimensional continuum law.

Focused verification command:

```powershell
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_materials.py -v
```
