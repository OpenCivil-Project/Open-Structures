# Original-report check: decreases-V actuator arm units

Verification dated 2026-11-14. No implementation, model, parameter or analysis was changed or run.

## Primary evidence obtained

Lehman, D. E. and Moehle, J. P., *Seismic Performance of Well-Confined Concrete Bridge Columns*, PEER Report 1998/01, December 2000, is the original report cited by scraped specimen **369, Lehman et al. 1998, 415**. The [official report page](https://peer.berkeley.edu/publications/1998-01) links its [full PDF](https://apps.peer.berkeley.edu/publications/peer_reports/reports_1998/9801.pdf).

Downloaded reference: `.agent/peer_source_units/Lehman_Moehle_1998_01.pdf`, SHA256 `219fdd8a7fc171996fca4e19906400607cfba4eb5a26160c6fc1c6143d7f82a9`. Relevant render: `.agent/peer_source_units/Lehman_Moehle_B2_high_detail.png`.

**Figure B.2, printed p. 198 / PDF page 218**, explicitly dimensions the apparatus in feet and inches. A 230 dpi crop was inspected to verify the dimension endpoints:

- Laboratory floor to footing top / column base: **2 ft = 24 in**.
- Laboratory floor to lower axial-load hinge pivot: **6 1/4 in**.
- Upper axial-load hinge pivot to horizontal-actuator centerline: **7 in**.
- Between upper and lower axial-load hinge pivots: **10 ft 0 3/4 in = 120 3/4 in**.

Figure B.4, printed p. 199 / PDF page 219, gives the column length as 8 ft. The dimensions close exactly: `96 + 7 + (24 - 6.25) = 120.75 in`.

Using the PEER manual Figure 3.2(d) arm definitions, the drawing therefore gives:

\[
L_{\rm Bottom}=(24-6.25)\times25.4=450.85\;\mathrm{mm},\qquad
L_{\rm Top}=7\times25.4=177.8\;\mathrm{mm}.
\]

The scraped record says `L-Bottom: 450` and has **no L-Top field**. Its `L-Measured: 2438.4 (mm)` exactly equals the report's 8 ft column length. The source establishes that the bottom-arm number is on a millimetre scale and is consistent with a nominal/rounded 450 mm offset. It does **not** establish an exact 450 mm dimension: the drawing yields 450.85 mm, a difference of 0.85 mm (0.19%). The report does not document that database rounding rule.

The upper arm is physically present in this original apparatus, but its absence from the spiral metadata must remain **not available / not represented in that record**. It must not be interpreted as zero. This source is a partial confirmation for one decreases-V specimen, not a confirmation of both scraped arm fields for a rectangular specimen having both fields.

## Rectangular primary-source attempts

**Nosho, Stanton and MacRae (1996), SGEM 96-2**, scraped specimen 156, arms `(229, 381)`: no original report was obtained. Direct searches of the University of Washington ResearchWorks DSpace API for `Nosho`, `SGEM 96-2`, and `Tonen` returned no matching structural report. The public TRAC report table contained no Nosho/Tonen report. The Washington State Library catalog returned no matching SGEM/Kirk Nosho/Tonen title. Searches by the longer retrofit title returned unrelated reports from 1992 and 2008. This does not prove that the original report is unavailable elsewhere; **its arm units remain unverified from primary evidence**.

**Bayrak and Sheikh (1996), WCEE Paper 463**, scraped specimen 157, arms `(0, 1208)`: the [original paper](https://www.iitk.ac.in/nicee/wcee/article/11_463.PDF) was inspected visually. Page 2 uses millimetres for column/stub dimensions; Figure 1 on page 3 labels overall apparatus dimensions in metres; Figure 2 retains symbolic distances `a, b, c`. No exact 1208 mm arm dimension was found in this paper. Oguzhan Bayrak's own 1999 Toronto PhD thesis was also downloaded from [Toronto's primary repository](https://utoronto.scholaris.ca/items/2765ffba-6d3e-4310-bd41-c1ee4c1fbb54), `.agent/peer_source_units/Bayrak_1999_thesis.pdf`, SHA256 `0acbc6e9f5802c4ce32e80e2c686ed0fe3f7e8dc0b18a9c6f08564760b049c65`; its relevant setup/hinge details were passed to the independent units reviewer. No claim of exact arm verification is made here.

Mo and Wang (2000), DOI `10.1061/(ASCE)0733-9445(2000)126:10(1122)`, and Paultre/Legeron (2000), ACI article 7425: bibliographic records were found, but the primary PDF endpoints were restricted or required sign-in. Numerical consistency alone was not used to confirm their arm units.
