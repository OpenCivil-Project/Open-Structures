# PEER P-D, fractional legs, section geometry and eligibility review - 2026-11-14

All416 metadata records rechecked; no code/model/parameter changes or analyses. [Recount matrix](PEER_ELIGIBILITY_RECOUNT.csv), [gap counts](PEER_ELIGIBILITY_RECOUNT_GAP_COUNTS.csv), [summary](PEER_ELIGIBILITY_RECOUNT_SUMMARY.json). Original reports remain an initial-scope snapshot.

**All distinct P-D labels and arm values**

Every distinct `(L-Top,L-Bottom)` pair appears below, with count and specimen IDs. Values preserve metadata spelling; arm lines have no declared units. N/A means the field is absent from the Spiral schema. [All416 per-specimen values](PEER_PD_LABEL_VALUES.csv), [paired-value counts](PEER_PD_LABEL_VALUE_COUNTS.csv).

| P-D label | Label count | L-Top | L-Bottom | Pair count | Specimen IDs |
|---|---:|---|---|---:|---|
|Shear provided|214|0|0|139|1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 28, 29, 48, 49, 50, 51, 52, 53, 56, 57, 58, 59, 60, 61, 62, 63, 64, 65, 73, 88, 89, 90, 91, 92, 93, 94, 95, 96, 97, 104, 105, 106, 107, 108, 109, 110, 111, 112, 113, 114, 115, 116, 117, 118, 119, 120, 121, 122, 123, 124, 125, 126, 127, 128, 129, 130, 131, 132, 137, 138, 139, 140, 141, 142, 143, 144, 145, 146, 147, 148, 149, 150, 151, 152, 153, 154, 155, 175, 176, 177, 178, 179, 180, 181, 182, 183, 184, 185, 186, 212, 213, 214, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242, 243, 244, 245, 246, 247|
|Shear provided|214|N/A (absent spiral field)|0|64|260, 261, 262, 263, 264, 265, 266, 267, 268, 269, 270, 271, 272, 273, 274, 275, 276, 277, 278, 279, 280, 281, 282, 283, 284, 285, 286, 287, 288, 289, 290, 291, 292, 293, 294, 295, 296, 297, 298, 306, 307, 308, 309, 310, 311, 312, 313, 314, 315, 316, 317, 318, 319, 346, 347, 348, 349, 350, 351, 352, 353, 354, 355, 356|
|Shear provided|214|N/A (absent spiral field)|180|8|395, 396, 397, 398, 399, 400, 401, 402|
|Shear provided|214|N/A (absent spiral field)|457.2|3|414, 415, 416|
|Feff provided|113|0|0|53|27, 33, 34, 35, 36, 37, 39, 40, 41, 42, 43, 44, 45, 46, 47, 54, 55, 66, 67, 68, 69, 70, 71, 72, 133, 134, 135, 136, 199, 200, 201, 202, 203, 204, 205, 206, 207, 208, 209, 210, 211, 221, 222, 223, 224, 225, 226, 248, 249, 250, 251, 252, 253|
|Feff provided|113|N/A (absent spiral field)|0|54|254, 255, 256, 257, 258, 259, 303, 304, 305, 320, 321, 322, 323, 324, 325, 326, 327, 328, 329, 330, 331, 332, 333, 334, 335, 336, 337, 338, 339, 340, 341, 342, 343, 344, 345, 357, 358, 359, 360, 361, 362, 363, 364, 365, 366, 367, 368, 377, 378, 379, 403, 404, 405, 406|
|Feff provided|113|N/A (absent spiral field)|419.1|3|408, 409, 413|
|Feff provided|113|N/A (absent spiral field)|482.6|3|410, 411, 412|
|P Ram rotation increases V|7|3,000|0|3|30, 31, 32|
|P Ram rotation increases V|7|1,683|0|4|98, 99, 100, 101|
|P Ram rotation decreases V|74|152|267|14|74, 75, 76, 77, 78, 79, 80, 81, 82, 83, 84, 85, 86, 87|
|P Ram rotation decreases V|74|254|305|2|102, 103|
|P Ram rotation decreases V|74|229|381|1|156|
|P Ram rotation decreases V|74|0|1,208|8|157, 158, 159, 160, 161, 162, 163, 164|
|P Ram rotation decreases V|74|0|0|10|165, 166, 167, 168, 169, 170, 171, 172, 173, 174|
|P Ram rotation decreases V|74|0|800|9|187, 188, 189, 190, 191, 192, 193, 194, 195|
|P Ram rotation decreases V|74|0|500|6|215, 216, 217, 218, 219, 220|
|P Ram rotation decreases V|74|N/A (absent spiral field)|450|10|369, 370, 371, 372, 373, 374, 375, 376, 392, 393|
|P Ram rotation decreases V|74|N/A (absent spiral field)|600|8|380, 381, 382, 383, 384, 385, 386, 387|
|P Ram rotation decreases V|74|N/A (absent spiral field)|609.6|4|388, 389, 390, 391|
|P Ram rotation decreases V|74|N/A (absent spiral field)|480|1|394|
|P Ram rotation decreases V|74|N/A (absent spiral field)|127|1|407|
|Not defined in report|5|0|0|1|38|
|Not defined in report|5|N/A (absent spiral field)|0|4|299, 300, 301, 302|
|(blank)|3|0|0|3|196, 197, 198|

**Decreases V is manual Type IV**

[PEER manual](../Documentation/performance_database_manual_1-0.pdf), Chapter3.3, printedp13/PDFp18, says Type IV subtracts the horizontal component of the axial-load actuator from reported lateral-actuator force. Equations3.5-3.6 give `PH=P sin(alpha)` and `FH=FRep-PH`; Equation3.4 obtains alpha from displacement and actuator arms. Figure3.2(d), printedp12/PDFp17, shows the ram opposing the lateral actuator. This subtraction reduces net column shear V, matching ?P Ram rotation decreases V?. Type III instead adds the component, matching ?increases V?. Figure3.3 is a damage-state diagram, not the force classification.

Feff provided -> Type I (Eq3.1); Shear provided -> Type II (Eq3.2); increases V -> Type III; decreases V -> Type IV. Blank/Not defined labels remain unresolved. Classification by sign does not supply missing specimen-specific actuator geometry.

**I04: all37 fractional values**

The manual Table2.2, printedp5/PDFp10, defines Nv as ?Number of transverse shear bars in cross section?. Table2.4, printedp6/PDFp11, defines RD as ?Rectangular and Diagonal ties?; Figure2.1, printedp7/PDFp12, depicts an outer square and a diamond joining midface bars. Every affected record has RD, square gross dimensions, eight longitudinal bars and one intermediate bar per face.

A geometric explanation consistent with the square-plus-diamond layout is `Neff=2+2 cos(45deg)=2+sqrt(2)=3.41421356`, rounded to one decimal as3.4. Two perimeter contributions give2; two equivalent diagonal projections give sqrt(2). This is an equivalent directional steel quantity, not3.4physical bars. The directional confinement-length equivalent is outer2a plus diamond sqrt(2)a, divided by a.

Neither the manual nor individual metadata supplies the per-specimen derivation or rounding rule. This is a geometric reconstruction consistent with reported values. IDs41/44/47 also say ?spiraled ties,? without paths. The other RD record, ID101 Bett1985 No.1-1, reports2legs despite the same square/eight-bar counts: RD alone does not mandate3.4. No source/model values were changed. [Full37-row source table](PEER_I04_FRACTIONAL_LEGS.csv).

| ID | Specimen | Fractional legs | Confinement |
|---:|---|---:|---|
|41|Zhou et al. 1987, No. 124-08|3.4|RD|
|44|Zhou et al. 1987, No. 223-09|3.4|RD|
|47|Zhou et al. 1987, No. 322-07|3.4|RD|
|102|Azizinamini et al. 1988, NC-2|3.4|RD|
|103|Azizinamini et al. 1988, NC-4|3.4|RD|
|141|Lynn et al. 1998, 3CMD12|3.4|RD|
|144|Lynn et al. 1996, 3SMD12|3.4|RD|
|158|Bayrak and Sheikh 1996, AS-2HT|3.4|RD|
|159|Bayrak and Sheikh 1996, AS-3HT|3.4|RD|
|160|Bayrak and Sheikh 1996, AS-4HT|3.4|RD|
|161|Bayrak and Sheikh 1996, AS-5HT|3.4|RD|
|162|Bayrak and Sheikh 1996, AS-6HT|3.4|RD|
|163|Bayrak and Sheikh 1996, AS-7HT|3.4|RD|
|203|Thomsen and Wallace 1994, B1|3.4|RD|
|204|Thomsen and Wallace 1994, B2|3.4|RD|
|205|Thomsen and Wallace 1994, B3|3.4|RD|
|206|Thomsen and Wallace 1994, C1|3.4|RD|
|207|Thomsen and Wallace 1994, C2|3.4|RD|
|208|Thomsen and Wallace 1994, C3|3.4|RD|
|209|Thomsen and Wallace 1994, D1|3.4|RD|
|210|Thomsen and Wallace 1994, D2|3.4|RD|
|211|Thomsen and Wallace 1994, D3|3.4|RD|
|212|Sezen and Moehle No. 1|3.4|RD|
|213|Sezen and Moehle No. 2|3.4|RD|
|214|Sezen and Moehle No. 4|3.4|RD|
|215|Paultre and Legeron, 2000, No. 1006015|3.4|RD|
|216|Paultre and Legeron, 2000, No. 1006025|3.4|RD|
|217|Paultre and Legeron, 2000, No. 1006040|3.4|RD|
|218|Paultre and Legeron, 2000, No. 10013015|3.4|RD|
|219|Paultre and Legeron, 2000, No. 10013025|3.4|RD|
|220|Paultre and Legeron, 2000, No. 10013040|3.4|RD|
|221|Paultre et al., 2001, No. 806040|3.4|RD|
|222|Paultre et al., 2001, No. 1206040|3.4|RD|
|223|Paultre et al., 2001, No. 1005540|3.4|RD|
|224|Paultre et al., 2001, No. 1008040|3.4|RD|
|225|Paultre et al., 2001, No. 1005552|3.4|RD|
|226|Paultre et al., 2001, No. 1006052|3.4|RD|

**I02: all61 records and actual geometry availability**

55Octagonal+6Square. Square314-319specify side/depth250mm, enough for an ideal square in chosen local axes; orientation to load is unspecified. The55octagons give D/depth without corner cuts, vertices, regularity or orientation. None supplies the full reinforced-core/cage contour.58give D and cover, so nominal transverse-centerline depth D-2c is calculable; three no-spiral322/328/335have confinedcore N/A. A circular core diameter additionally assumes a concentric circular cage.

Manual Chapter2.2/Table2.2, printedp5/PDFp10, calls D ?Column Depth (mm)? and defines spiral cover from outer surface to transverse-bar center. It does not state every octagon is regular or define D explicitly as inscribed-circle diameter. The previous blanket claim that all61lack polygon/core data was too broad: square gross dimensions and nominal core depths are available. Actual core contours remain unrecorded. [Detailed audit](PEER_I02_GEOMETRY_AUDIT.md), [61-row source CSV](PEER_I02_GEOMETRY_AUDIT.csv).

| ID | Specimen | Shape | Gross polygon available | D mm | Center cover mm | Nominal core D-2c mm | Actual core geometry |
|---:|---|---|---|---:|---:|---:|---|
|254|Davey 1975, No. 1|Octagonal|no: octagon shape and depth only|500.0|20.2|459.6|partial: transverse depth/cover available; actual contour not supplied|
|255|Davey 1975, No. 2|Octagonal|no: octagon shape and depth only|500.0|20.2|459.6|partial: transverse depth/cover available; actual contour not supplied|
|256|Davey 1975, No. 3|Octagonal|no: octagon shape and depth only|500.0|20.2|459.6|partial: transverse depth/cover available; actual contour not supplied|
|257|Munro et al. 1976, No. 1|Octagonal|no: octagon shape and depth only|500.0|20.2|459.6|partial: transverse depth/cover available; actual contour not supplied|
|258|Ng et al. 1978, No. 2|Octagonal|no: octagon shape and depth only|250.0|10.8|228.4|partial: transverse depth/cover available; actual contour not supplied|
|259|Ng et al. 1978, No. 3|Octagonal|no: octagon shape and depth only|250.0|10.2|229.6|partial: transverse depth/cover available; actual contour not supplied|
|260|Ang et al. 1981, No. 1|Octagonal|no: octagon shape and depth only|400.0|16.0|368.0|partial: transverse depth/cover available; actual contour not supplied|
|261|Ang et al 1981, No. 2|Octagonal|no: octagon shape and depth only|400.0|18.0|364.0|partial: transverse depth/cover available; actual contour not supplied|
|262|Potangaroa et al. 1979, No. 1|Octagonal|no: octagon shape and depth only|600.0|25.0|550.0|partial: transverse depth/cover available; actual contour not supplied|
|263|Potangaroa et al. 1979, No. 3|Octagonal|no: octagon shape and depth only|600.0|25.0|550.0|partial: transverse depth/cover available; actual contour not supplied|
|264|Potangaroa et al. 1979, No. 4|Octagonal|no: octagon shape and depth only|600.0|25.0|550.0|partial: transverse depth/cover available; actual contour not supplied|
|265|Potangaroa et al. 1979, No. 5A|Octagonal|no: octagon shape and depth only|600.0|28.0|544.0|partial: transverse depth/cover available; actual contour not supplied|
|266|Potangaroa et al. 1979, No. 5B|Octagonal|no: octagon shape and depth only|600.0|28.0|544.0|partial: transverse depth/cover available; actual contour not supplied|
|292|Zahn et al. 1986, No. 5|Octagonal|no: octagon shape and depth only|400.0|18.0|364.0|partial: transverse depth/cover available; actual contour not supplied|
|293|Zahn et al. 1986, No. 6|Octagonal|no: octagon shape and depth only|400.0|18.0|364.0|partial: transverse depth/cover available; actual contour not supplied|
|294|Watson and Park 1989, No 10|Octagonal|no: octagon shape and depth only|400.0|17.0|366.0|partial: transverse depth/cover available; actual contour not supplied|
|295|Watson and Park 1989, No 11|Octagonal|no: octagon shape and depth only|400.0|18.0|364.0|partial: transverse depth/cover available; actual contour not supplied|
|314|BRI No. 2 (Japan), spbaa1|Square|partial: square side specified; orientation not supplied|250.0|40.0|170.0|partial: transverse depth/cover available; actual contour not supplied|
|315|BRI No. 3 (Japan), ws21bs|Square|partial: square side specified; orientation not supplied|250.0|40.0|170.0|partial: transverse depth/cover available; actual contour not supplied|
|316|BRI No. 3 (Japan), ws22bs|Square|partial: square side specified; orientation not supplied|250.0|38.0|174.0|partial: transverse depth/cover available; actual contour not supplied|
|317|BRI No. 3 (Japan), ws25bs|Square|partial: square side specified; orientation not supplied|250.0|40.0|170.0|partial: transverse depth/cover available; actual contour not supplied|
|318|BRI No. 3 (Japan), ws26bs|Square|partial: square side specified; orientation not supplied|250.0|37.0|176.0|partial: transverse depth/cover available; actual contour not supplied|
|319|BRI No. 3 (Japan), ws27bs|Square|partial: square side specified; orientation not supplied|250.0|40.0|170.0|partial: transverse depth/cover available; actual contour not supplied|
|320|Arakawa et al. 1987, No. 1|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|321|Arakawa et al. 1987, No. 2|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|322|Arakawa et al. 1987, No. 3|Octagonal|no: octagon shape and depth only|275.0|23.0|N/A|N/A: no spiral reinforcement|
|323|Arakawa et al. 1987, No. 4|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|324|Arakawa et al. 1987, No. 6|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|325|Arakawa et al. 1987, No. 8|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|326|Arakawa et al. 1987, No. 9|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|327|Arakawa et al. 1987, No. 10|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|328|Arakawa et al. 1987, No. 11|Octagonal|no: octagon shape and depth only|275.0|23.0|N/A|N/A: no spiral reinforcement|
|329|Arakawa et al. 1987, No. 12|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|330|Arakawa et al. 1987, No. 13|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|331|Arakawa et al. 1987, No. 14|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|332|Arakawa et al. 1988, No. 15|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|333|Arakawa et al. 1988, No. 16|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|334|Arakawa et al. 1988, No. 17|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|335|Arakawa et al. 1988, No. 18|Octagonal|no: octagon shape and depth only|275.0|23.0|N/A|N/A: no spiral reinforcement|
|336|Arakawa et al. 1988, No. 19|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|337|Arakawa et al. 1988, No. 20|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|338|Arakawa et al. 1988, No. 21|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|339|Arakawa et al. 1988, No. 22|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|340|Arakawa et al. 1988, No. 23|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|341|Arakawa et al. 1988, No. 24|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|342|Arakawa et al. 1988, No. 25|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|343|Arakawa et al. 1988, No. 26|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|344|Arakawa et al. 1988, No. 27|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|345|Arakawa et al. 1988, No. 28|Octagonal|no: octagon shape and depth only|275.0|20.0|235.0|partial: transverse depth/cover available; actual contour not supplied|
|395|Soderstrom 2001,C1|Octagonal|no: octagon shape and depth only|419.0|55.6|307.8|partial: transverse depth/cover available; actual contour not supplied|
|396|Soderstrom 2001,C2|Octagonal|no: octagon shape and depth only|419.0|55.6|307.8|partial: transverse depth/cover available; actual contour not supplied|
|397|Soderstrom 2001,C3|Octagonal|no: octagon shape and depth only|419.0|55.8|307.4|partial: transverse depth/cover available; actual contour not supplied|
|398|Soderstrom 2001,C4|Octagonal|no: octagon shape and depth only|419.0|55.8|307.4|partial: transverse depth/cover available; actual contour not supplied|
|399|Graff, 2001,C5|Octagonal|no: octagon shape and depth only|419.0|55.8|307.4|partial: transverse depth/cover available; actual contour not supplied|
|400|Graff, 2001,C6|Octagonal|no: octagon shape and depth only|419.0|55.8|307.4|partial: transverse depth/cover available; actual contour not supplied|
|401|Graff, 2001,C7|Octagonal|no: octagon shape and depth only|419.0|55.8|307.4|partial: transverse depth/cover available; actual contour not supplied|
|402|Graff, 2001,C8|Octagonal|no: octagon shape and depth only|419.0|55.8|307.4|partial: transverse depth/cover available; actual contour not supplied|
|403|Kowalsky and Moyer, 2001, 1|Octagonal|no: octagon shape and depth only|457.2|12.7|431.8|partial: transverse depth/cover available; actual contour not supplied|
|404|Kowalsky and Moyer, 2001, 2|Octagonal|no: octagon shape and depth only|457.2|12.7|431.8|partial: transverse depth/cover available; actual contour not supplied|
|405|Kowalsky and Moyer, 2001, 3|Octagonal|no: octagon shape and depth only|457.2|12.7|431.8|partial: transverse depth/cover available; actual contour not supplied|
|406|Kowalsky and Moyer, 2001, 4|Octagonal|no: octagon shape and depth only|457.2|12.7|431.8|partial: transverse depth/cover available; actual contour not supplied|

**Recount under the requested reporting-only rules**

Runnable **18**; blocked **398**; exactly one blocking gap **65**; two or more **333**. Original fixed order retained. I11/I16/I18 and nonspecial I12 are reporting-only; all other original gaps are unchanged. I02/I04 are audited above but not silently removed during this requested reclassification.

I12remains blocking for38records:25flexible-base configurations267-291; explicit flexible support27; six pier-cap254-259; six PSC397-402. It becomes reporting-only for205others. Possible joint rotation314is not classified as a flexible base without explicit evidence; its original D07source-detail gap remains. Reporting-only flags remain visible in the recount matrix.

| Gap | Blocks total | Blocks first | Blocks only | Reporting-only occurrences |
|---|---:|---:|---:|---:|
|I01|132|132|12|0|
|I02|61|29|0|0|
|I03|147|101|0|0|
|I04|37|0|0|0|
|I05|12|0|0|0|
|I06|12|0|0|0|
|I07|5|1|0|0|
|I08|39|39|13|0|
|I09|138|36|25|0|
|I10|2|2|0|0|
|I11|0|0|0|336|
|I12|38|25|0|205|
|I13|106|19|3|0|
|I14|11|0|0|0|
|I15|4|0|0|0|
|I16|0|0|0|160|
|I17|1|0|0|0|
|I18|0|0|0|416|
|D01|7|0|0|0|
|D02|3|0|0|0|
|D03|11|0|0|0|
|D04|61|0|0|0|
|D05|114|0|0|0|
|D06|2|0|0|0|
|D07|27|0|0|0|
|D08|89|0|0|0|
|D09|4|2|0|0|
|D10|6|0|0|0|
|D11|6|0|0|0|
|P01|37|0|0|0|
|P02|9|0|0|0|
|P03|48|9|9|0|
|P04|68|3|3|0|
|P05|32|0|0|0|
|P06|1|0|0|0|
|P07|22|0|0|0|

Runnable IDs: 28, 39, 48, 49, 50, 51, 52, 53, 186, 227, 228, 298, 347, 349, 359, 377, 378, 379.

The65sole blockers:25I09(hoopsets),13I08(unequal covers),12I01(ordinaryOS fu adapter),9P03(hoop loss),3I13(arms mapping),3P04(coupled shear-flexure). Full counted ID lists are in the gap-count CSV.

**Verification**

Freshmetadata/hash and all416P-D/arm fields rechecked;37fractionalleg values verified;61geometry records independently inspected. Labelcounts/paircounts sum416; firstcounts398plus18runnable=416; onlycounts sum65. No application imports/loaders/builders/solvers/refetch. Manual text and renderedFig2.1/Fig3.2reviewed with existing tools. Original campaign/any-route projections and source hashes unchanged.
