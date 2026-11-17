# Fiber ultimate-strain diagnostics

OpenSees nonlinear results now retain analysis-time material limits and a first
accepted-step crossing. The check uses the actual emitted material tags,
including wrappers, and each integration section's unrounded deformation.
It verifies the fiber-strain reconstruction against existing live fiber reads.
This reporting does not stop analysis or change material/solver arguments.

The concrete trigger is compression ultimate of the core, or of the section's
sole concrete law when there is no separate core. Cover spalling remains a damage
event and never defines validity. Concrete tension never triggers validity.
Concrete04 uses its compression cutoff. Concrete01/02 use the resolved epsU,
including overrides; this is residual-strength onset, not a zero-stress cutoff.
ConcreteCM/06/07/D and ConfinementEnvelope do not define a law ultimate strain,
so a full valid range is unavailable. Steel uses its declared ultimate strain
in both tension and compression, even when the selected law has no active
rupture wrapper. Equality stays valid; passage is strictly beyond the limit.

The curve marks the first crossing and metrics say “Valid up to step N”, where
N is the preceding accepted step. “Metrics on valid range only” defaults OFF.
When enabled it filters analysis metrics; each reference retains its full
history, with that distinction shown. Experimental/analysis sample correspondence
is not inferred. Markers remain visible independently of the toggle.

Old, native, final-only or incomplete results without the required frozen data
leave range filtering disabled with a reason. A known steel crossing can still
be marked when a concrete law has no defined ultimate strain; that does not
establish a complete valid range. Interpolated marker positions/stresses in
sparse plots are labelled. No current model material is substituted into an
old result.

Unchanged-model checks: Gill 3 and Sakai B7 replay mechanics are exact against
the pre-change replay. B7 first passes its core/steel ultimate limits at step 1244,
so its valid range ends at 1243. Gill 3 uses Concrete07, for which full validity
is unavailable. Original saved models/results remain untouched.
