# Longitudinal steel with unreported ultimate strength

The general OpenSees section adapter accepts longitudinal steel whose ultimate
strength is unreported (`fu=0`). It keeps that missing sentinel in the material
and emits **ElasticPP** with the supplied elastic modulus and measured yield
strength: elastic up to `eps_y=fy/E`, followed by the exact symmetric `+/-fy`
plateau. `Esh=0` and `b=0`; no positive hardening is needed for stability, no
ultimate strength is invented or back-calculated, and no hardening fit is run.
The saved catalog selection stays unchanged; the emitted ElasticPP convention
is disclosed in section descriptions, model notes and the material panel help.

This branch applies only to missing `fu=0`. A reported nonzero `fu` must exceed
`fy` and follows the existing catalog conversion and hardening calculation
unchanged, including its existing `b>=1e-4` convention.

The adapter rejects active catalog effects that the exact plateau cannot retain
(buckling, fatigue, isotropic or positive hardening, pinching/damage and explicit
nondefault transition parameters), with a one-line reason. Neutral/default
controls remain allowed. User-selected rupture still applies the supplied
`+/-eps_su` MinMax cutoff; that strain is a model choice, not a measured rupture
value. Without this cutoff ElasticPP retains its plateau beyond `eps_su`.

Bar slip is unavailable without measured `fu`; it is never silently dropped.
Automatic HingeRadau length uses the adapter's existing **0.08L** convention
when no measured-strength slip context exists, with no strain-penetration term.
A supplied hinge length remains available. Lobatto does not use this rule.

The PEER importer treats source zero/unreported ultimate strengths as missing,
permits equal missing corner/intermediate strengths, and retains separate
blocking checks for mixed materials, invalid reported strengths and other
features. Newly imported missing-fu model notes include
“longitudinal fu not reported in the PEER record” and the convention above.
Existing models, defaults, materials, trials and saved results are untouched.
