"""Specimen-specific PEER assumptions authorized for V14 preparation."""

from core.reference_curve import ram_correction_unavailable


def ids(first, last):
    return set(range(first, last + 1))


RAM_DIRECT = {30, 31, 32, 166, 167, 168, 172, 173, 174} | ids(187, 195) | ids(215, 220)
RAM_SPIRAL_VERIFIED = {369, 370, 371, 374, 392, 393}
RAM_OFFSET = {102, 103, 156} | RAM_SPIRAL_VERIFIED
RAM_TWO_NODE = ids(157, 164)
RAM_SPIRAL_ZERO = {372} | ids(380, 386) | ids(389, 391)
OPEN_TIES = ({20, 21, 23, 25, 26, 43, 107, 108, 201, 202} | ids(133, 136) |
             ids(145, 148) | ids(187, 189) | ids(193, 195) | ids(243, 247))
MIXED = ids(215, 226)
UNLOCK = RAM_DIRECT | RAM_OFFSET | RAM_TWO_NODE | RAM_SPIRAL_ZERO | OPEN_TIES | MIXED
MO_WANG_C3 = ids(193, 195)

HARD_EXCLUDED = {
    **dict.fromkeys({235, 236, 410}, "Missing source force_displacement.txt"),
    **dict.fromkeys({165, 169, 170, 171, 241, 242, 379}, "count_mismatch"),
    **dict.fromkeys(ids(196, 198) | {292, 293} | ids(394, 402), "Missing measured strengths or cover"),
    **dict.fromkeys(ids(227, 240) - {235, 236}, "Unresolved verify P-d, L, Lmeas, Ltop note"),
    407: "Lap splice or pullout", **dict.fromkeys({27, 275} | ids(254, 259), "Flexible support/base or pier-cap loading"),
    266: "Re-tested damaged specimen", 296: "Variable axial load", 388: "Variable axial load",
    373: "Bundled two-layer bars", 375: "Partial-height regional hoops", 376: "Partial-height regional hoops",
    299: "P-D not defined in report", 300: "P-D not defined in report",
    387: ("Source says zero cover to longitudinal reinforcement, yet reports 13.8 mm to the hoop centre and a "
          "11.3 mm hoop. Even zero outside-hoop cover leaves the longitudinal bars inside the hoop. "
          "The standard concentric section cannot reproduce both records without inventing bar or hoop geometry."),
}


def options(sid, record):
    """Return explicit conversion inputs and provenance for one audited source."""
    if sid in HARD_EXCLUDED:
        raise ValueError(HARD_EXCLUDED[sid])
    out = dict(open_tie_volumetric=sid in OPEN_TIES, mixed_longitudinal_bars=sid in MIXED,
               circular_hoops=sid == 386, assumed_spiral_ltop_zero=sid in RAM_SPIRAL_ZERO)
    if sid in MO_WANG_C3:
        out["monolithic_trial_splice_mm"] = 40.
        out["splice_scope"] = ("PEER's 40 mm splice entry is retained. The requested C3 cage trial uses continuous fibers; "
                               "neither splice behavior nor an assumed bond interface is modeled.")
    if sid not in RAM_DIRECT | RAM_OFFSET | RAM_TWO_NODE | RAM_SPIRAL_ZERO:
        out["unlock_tier"] = "rect_volumetric_open" if out["open_tie_volumetric"] else "mixed_longitudinal_bars"
        return out
    fields = {key: record.get(key) for key in ("p_delta_label", "axial_load_N", "Lmeas_m", "L_inflection_m", "L_top", "L_bottom")}
    fields["arm_unit"] = "mm"
    mode = "strict_fh"
    if sid in RAM_OFFSET:
        tier, mode = "ram_eq37_offset", "peer_eq37_equivalent"
        if sid in RAM_SPIRAL_VERIFIED:
            fields.update(L_top=177.8, L_bottom=450.85)
            out["ram_evidence"] = "PEER 1998/01 Fig. B.2/B.4; docs/PEER_RAM_GEOMETRY_VERIFICATION.md"
    elif sid in RAM_TWO_NODE:
        tier, mode = "ram_lmeas_two_node", "lmeas_chord_fh"
    elif sid in RAM_SPIRAL_ZERO:
        tier = "ram_spiral_ltop_zero"
        if fields["L_top"] is not None or not (fields["L_bottom"] or 0) > 0:
            raise ValueError("Spiral zero-upper-arm assumption requires omitted L-Top and positive reported L-Bottom")
        fields["L_top"] = 0.
        out["ram_evidence"] = "L-Top is absent; assumed 0 mm. L-Bottom is retained in mm."
    else:
        tier = "ram_fh_direct"
    fields["ram_moment_mode"] = mode
    if reason := ram_correction_unavailable(**fields):
        raise ValueError(reason)
    out.update(unlock_tier=tier, ram_fields=fields,
               ram_observable="PEER Eq. 3.7 base moment equivalent force" if mode == "peer_eq37_equivalent" else "FH")
    return out
