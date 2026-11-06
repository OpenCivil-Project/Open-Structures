# Independent elastic reference for the editable beam

This comparison concerns `nonlinearstatic.mf` converted by the existing solid
mesher. It verifies geometry, section-derived longitudinal reinforcement and
joint load/control transfer. It is an analytical elastic check, not an
experimental RC fracture or cyclic validation.

## Actual geometry and source parameters

The source is a **propped cantilever**, not a free-end cantilever. Node 1 at
`(6,0,3)` fixes all translations and rotations. Node 3 at `(18,0,3)` fixes its
three translations and permits rotation. The point force acts at node 2,
`(12,0,3)`. Thus span `L=12 m`, force station `a=6 m` from the fixed support,
and the monitored U3 is the middle-section displacement. Both members have
beta zero, cardinal 10 and zero joint offsets. The GRAV reference force is
100 kN downward; continued cases reverse the reference sign as saved.

The section named `B30x50` actually stores `b=0.3 m`, `h=0.6 m`. Saved material
properties are `Ec=32 GPa`, `nu=0.2`, and `Es=199.9 GPa`. Its column-style
reinforcement assignment contains ten #9 longitudinal bars of area
`As=0.0006452 m²` each. The existing shared section layout uses clear cover
0.05 m, #4 tie diameter 0.0127 m, and #9 longitudinal diameter 0.028575 m.
Longitudinal centre cover is therefore 0.0769875 m. Six bars lie at
`z=±0.2230125 m` and four at `z=±0.0743375 m`, measured from the centroid.

For the implemented additive perfect-bond elastic idealization,

```
Ic = b*h^3/12 = 0.0054 m^4
Is = As*(6*0.2230125^2 + 4*0.0743375^2)
   = 0.000206794153074125 m^4
EI = Ec*Ic + Es*Is = 214138151.19951752 N m^2
kGA = (5/6)*[Ec/(2*(1+nu))]*b*h = 2.0e9 N.
```

The axial bars contribute bending stiffness, while concrete supplies the
rectangular Timoshenko shear stiffness. Concrete volume is not reduced by bar
volume, matching the present solver idealization. The saved tie data does not
generate embedded stirrups or confinement; nominal saved rebar yield is
413.6855 MPa and concrete compressive strength is 28 MPa, neither active in
this elastic reference.

## Independent propped-beam flexibility

Take downward displacement/force magnitudes. Cantilever flexibility terms are

```
Caa = a^3/(3*EI) + a/kGA
Cal = a^2*(3*L-a)/(6*EI) + a/kGA
Cll = L^3/(3*EI) + L/kGA.
```

Compatibility at the prop gives `Rprop/P=Cal/Cll`, and the middle displacement
is `q/P=Caa-Cal²/Cll`. These equations follow independently from beam bending
and shear energy. Removing shear terms gives the closed Euler-Bernoulli answer
`q=7*P*L³/(768*EI)` at `a=L/2`.

| Quantity | Independent value |
|---|---:|
| Propped Timoshenko compliance | 7.526111704568978e-8 m/N |
| Middle displacement at 100 kN | 0.007526111704568978 m |
| Euler-Bernoulli displacement at 100 kN | 0.00735506490168833 m |
| Required load at middle displacement 0.0075 m | 99653.05186005775 N |
| Corresponding multiplier of 100 kN reference | 0.9965305186005775 |
| Right prop reaction fraction | 0.31291730772754844 |

Actual Tet10 verification measurements and acceptance status should be added
after the independently run elastic check completes. The analytical values
above were calculated directly from the saved geometry/material/bar catalogue;
no solid element stiffness or production frame solver generated them.

## Limits of this comparison

Beam theory is an independent slender-member reference. Solid clamp/prop load
introduction, Poisson effects and local end stresses require a mesh study;
concentrated bearing/contact is not represented by the section resultant
transfer. The elastic formula does not predict post-cracking force, crack
growth, reinforcement yielding, concrete crushing, cyclic hysteresis or bond
slip. A target of ±0.03 m is well outside a modest elastic-reference test and
requires the actual nonlinear solution.

Spatial AT1 strength depends on both fracture energy and length scale. Changing
length scale to permit a coarser mesh changes that model; it cannot be presented
as verification of the same physical concrete. The separate `PHASE_FIELD.md`
records the verified variational/KKT, notch growth, profile and quadrature
checks, and their remaining experimental and mesh-objectivity limitations.
