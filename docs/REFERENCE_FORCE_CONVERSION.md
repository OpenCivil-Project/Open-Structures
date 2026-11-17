# Reference force conventions

Import/Modify retains the source columns. Units, signed flips and scale factors
are applied before an optional force conversion; analysis outputs are unaffected.
The existing Feff switch remains FH = Feff − P Δ / Lmeas.

Type III (`P Ram rotation increases V`) uses β = atan(Δ/a) and
FH = FRep + P sin β. Type IV (`P Ram rotation decreases V`) uses
α = atan[Δ(L+a)/(L(L+a+b))] and FH = FRep − P sin α.
P is compression-positive, Δ signed, a L-Top and b L-Bottom.
The III ratio follows manual Fig. 3.2(c); printed Eq. 3.3 is inverted.

Both arms must be present, including zero values. Their record numbers have no
declared unit, so the user must choose one. P and both height values must have
declared units. The feature never infers missing arms or heights.

The reference-only condition follows Eq. 3.7: Type IV's extra moment relative to
FH L + P Δ is P Δ[(L+a)/Lmeas − 1]. Requiring the axial load at the lateral-load
height and displacement measured there means a = 0 and Lmeas = L. For Type III,
a is the fixed upper ram-pin separation, not a load-height offset; it must be
positive and Lmeas = L. Geometry requiring extra terms remains unavailable.

The audited 57 records with both arms contain exactly 32 matching geometries:
7 Type III and 25 Type IV. The remaining 25 have 17 load offsets and 8 mismatched
measurement heights. This count does not supply arm units or establish raw-force
provenance; conversion remains an explicit user choice.

For t = tan(angle), exact PH = P t / sqrt(1+t²), whereas the small-angle form is
PH = P t. The preview shows max |FH_exact − FH_small| over the imported history,
and positive/negative peaks before and after, all in its selected force unit.
Across the audited available histories the maximum difference is 0.620913344 kN
(ID 216, about 0.323% of its exact peak correction).

Signed corrections are odd in displacement. A centrally symmetric loop remains
centrally symmetric; a stricter improvement is mathematically impossible for an
already symmetric curve. Tests verify exact recovery of a known physical loop,
no symmetry loss, and improved peak balance for unequally sampled peaks.

Source derivation and limits: [manual geometry verification](PEER_RAM_GEOMETRY_VERIFICATION.md).
