"""Reviewed longitudinal and transverse geometry for PEER Ang IDs 5 and 6."""
import math

from validation.peerV3.artifacts import _sha


SOURCE = "validation/V6/v6_review/evidence/NISTIR_5984.pdf"
SOURCE_SHA = "6ac70a7dfa14c35f463c683b8202ef529d14d6ab7dff39e375e8bd74d5d44c30"
METADATA = {5: "2aac726c8ba632c7ce61e44f947c85a05b72120d61f716c4ce3a86146cebaa1a",
            6: "171505f268db025a01290a03c6af4d176861916c61371ef5b3db351facc6f47f"}
COMMENT = "bar spacing 120mm-75mm-120mm"


def reviewed_geometry(spec, sid, hashes, root):
    if (sid not in METADATA or hashes["metadata.txt"] != METADATA[sid] or spec["comments"] != COMMENT
            or spec["shape"] != "rectangular" or spec["tie_layout"] != "rect_interlocking"
            or (spec["n2"], spec["n3"], spec["num_bars"], spec["tie_legs"]) != (4, 4, 12, 4)
            or not all(math.isclose(spec[k], v) for k, v in (("b", .4), ("h", .4), ("long_d", .016),
                       ("tie_d", .012 if sid == 5 else .010)))):
        raise ValueError("Ang layout review does not match the specimen record")
    if _sha(root / SOURCE) != SOURCE_SHA:
        raise ValueError("The reviewed NIST Ang drawing has changed")

    # NIST's longitudinal clear cover, measured to bar surface, and the
    # 315 mm corner-centre span are two ways to obtain the same inset.
    previous = [spec["cover"], spec["cover_local3"]]
    long_cover, ld, td = .0345, spec["long_d"], spec["tie_d"]
    cover = long_cover - td
    spec.update(cover=cover, cover_local3=cover)
    # The drawing dimensions one direction only. Map that direction to the
    # section depth in the load plane and use equal spacing across the width.
    # The solver study keeps this declared mapping rather than fitting it.
    gaps3 = [.120, .075, .120]
    clear_span = spec["h"] - 2 * (long_cover + ld / 2)
    if not math.isclose(clear_span, sum(gaps3), abs_tol=1e-12):
        raise ValueError("NIST cover does not agree with the measured longitudinal bar gaps")
    bc, hc = spec["b"] - 2 * cover - td, spec["h"] - 2 * cover - td
    hook_offset = (ld + td) / 2
    dx, dz = clear_span / 6 + hook_offset, gaps3[1] / 2 + hook_offset

    def rectangle(x0, z0, x1, z1):
        return [[x0, z0], [x1, z0], [x1, z1], [x0, z1]]

    fields = dict(long_bar_gaps_local3=gaps3, tie_supported_x=[0, 1, 2, 3], tie_supported_y=[0, 1, 2, 3],
                  tie_paths=[rectangle(0., 0., bc, hc), rectangle(bc / 2 - dx, 0., bc / 2 + dx, hc),
                             rectangle(0., hc / 2 - dz, bc, hc / 2 + dz)])
    report = dict(source=SOURCE, source_sha256=SOURCE_SHA, page=14, printed_page=6,
                  reported_PEER_outside_tie_cover_m=previous, NIST_clear_cover_to_longitudinal_bar_m=long_cover,
                  modeled_outside_tie_cover_m=cover, local2_gaps_m=[clear_span / 3] * 3, local3_gaps_m=gaps3,
                  layout_assumption="The drawing dimensions only one direction. Model it in local 3; use equal gaps in local 2.",
                  tie_assumption="Three closed centreline rectangles idealize the drawing: perimeter and two orthogonal inner hoops. "
                                 "Bars are tangent to the inner legs; bends, hook lengths and remote spacing are omitted.")
    return fields, report
