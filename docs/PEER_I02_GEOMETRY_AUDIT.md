# I02 record geometry audit - 2026-11-14

[Complete 61-row CSV](PEER_I02_GEOMETRY_AUDIT.csv) rechecks each affected metadata record. The set is55Octagonal and6Square records. No source model, parameter or analysis is changed.

The previous blanket statement that all61lack actual polygon/core data was too broad. The six Square records specify side/depth250mm, enough for an ideal square in chosen local axes; their orientation to the lateral load is not supplied. The55Octagonal records provide shape plus one depth/diameter, with no corner-cut dimensions, vertices, regularity or orientation, so an actual octagon cannot be uniquely reconstructed from the record.

For58reinforced records, a single hoop-center cover and D/depth provide the nominal transverse centerline depth D-2c. These dimensions are available and exported. Calling that value a circular core diameter additionally assumes a concentric circular cage; neither the broad Spiral category nor Diameter Spiral label proves the actual cage contour. All58lack explicit core contour/coordinates and bar-ring orientation. Three records322/328/335explicitly have no spiral reinforcement; a confined-core geometry is N/A, not missing.

The manual Chapter2.2, Table2.2, printedpp4-5(PDFpp9-10) calls H or D "Column Depth (mm)" and defines Spiral clear cover as distance from the outer column surface to the center of transverse reinforcement. Table2.3 assigns Octagonal/Circular/Square shape codes. It does not state that every octagon is regular, supply vertices, or explicitly define D as an inscribed circle diameter. [PEER manual](../Documentation/performance_database_manual_1-0.pdf), PDFpage10 contains both tables. No regular-octagon or circular-core assumption is silently made.

Core availability here distinguishes source scalar dimensions from actual contour. Square314also explicitly says "confined with welded wire hoops, square"; that is not evidence of a circular core. Original metadata resource sections contain no section drawing/diagram link in these61records; source report citations are references, not geometry embedded in the record.

| ID | Specimen | Gross polygon in record | D/depth mm | Center cover mm | Nominal D-2c mm | Actual confined core in record |
|---|---|---|---:|---:|---:|---|
|254|Davey 1975, No. 1|no: octagon shape and depth only|500|20.2|459.6|partial: transverse depth/cover available; actual contour not supplied|
|255|Davey 1975, No. 2|no: octagon shape and depth only|500|20.2|459.6|partial: transverse depth/cover available; actual contour not supplied|
|256|Davey 1975, No. 3|no: octagon shape and depth only|500|20.2|459.6|partial: transverse depth/cover available; actual contour not supplied|
|257|Munro et al. 1976, No. 1|no: octagon shape and depth only|500|20.2|459.6|partial: transverse depth/cover available; actual contour not supplied|
|258|Ng et al. 1978, No. 2|no: octagon shape and depth only|250|10.8|228.4|partial: transverse depth/cover available; actual contour not supplied|
|259|Ng et al. 1978, No. 3|no: octagon shape and depth only|250|10.2|229.6|partial: transverse depth/cover available; actual contour not supplied|
|260|Ang et al. 1981, No. 1|no: octagon shape and depth only|400|16|368.0|partial: transverse depth/cover available; actual contour not supplied|
|261|Ang et al 1981, No. 2|no: octagon shape and depth only|400|18|364.0|partial: transverse depth/cover available; actual contour not supplied|
|262|Potangaroa et al. 1979, No. 1|no: octagon shape and depth only|600|25|550.0|partial: transverse depth/cover available; actual contour not supplied|
|263|Potangaroa et al. 1979, No. 3|no: octagon shape and depth only|600|25|550.0|partial: transverse depth/cover available; actual contour not supplied|
|264|Potangaroa et al. 1979, No. 4|no: octagon shape and depth only|600|25|550.0|partial: transverse depth/cover available; actual contour not supplied|
|265|Potangaroa et al. 1979, No. 5A|no: octagon shape and depth only|600|28|544.0|partial: transverse depth/cover available; actual contour not supplied|
|266|Potangaroa et al. 1979, No. 5B|no: octagon shape and depth only|600|28|544.0|partial: transverse depth/cover available; actual contour not supplied|
|292|Zahn et al. 1986, No. 5|no: octagon shape and depth only|400|18|364.0|partial: transverse depth/cover available; actual contour not supplied|
|293|Zahn et al. 1986, No. 6|no: octagon shape and depth only|400|18|364.0|partial: transverse depth/cover available; actual contour not supplied|
|294|Watson and Park 1989, No 10|no: octagon shape and depth only|400|17|366.0|partial: transverse depth/cover available; actual contour not supplied|
|295|Watson and Park 1989, No 11|no: octagon shape and depth only|400|18|364.0|partial: transverse depth/cover available; actual contour not supplied|
|314|BRI No. 2 (Japan), spbaa1|partial: square side specified; orientation not supplied|250|40|170.0|partial: transverse depth/cover available; actual contour not supplied|
|315|BRI No. 3 (Japan), ws21bs|partial: square side specified; orientation not supplied|250|40|170.0|partial: transverse depth/cover available; actual contour not supplied|
|316|BRI No. 3 (Japan), ws22bs|partial: square side specified; orientation not supplied|250|38|174.0|partial: transverse depth/cover available; actual contour not supplied|
|317|BRI No. 3 (Japan), ws25bs|partial: square side specified; orientation not supplied|250|40|170.0|partial: transverse depth/cover available; actual contour not supplied|
|318|BRI No. 3 (Japan), ws26bs|partial: square side specified; orientation not supplied|250|37|176.0|partial: transverse depth/cover available; actual contour not supplied|
|319|BRI No. 3 (Japan), ws27bs|partial: square side specified; orientation not supplied|250|40|170.0|partial: transverse depth/cover available; actual contour not supplied|
|320|Arakawa et al. 1987, No. 1|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|321|Arakawa et al. 1987, No. 2|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|322|Arakawa et al. 1987, No. 3|no: octagon shape and depth only|275|23|N/A|N/A: no spiral reinforcement|
|323|Arakawa et al. 1987, No. 4|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|324|Arakawa et al. 1987, No. 6|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|325|Arakawa et al. 1987, No. 8|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|326|Arakawa et al. 1987, No. 9|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|327|Arakawa et al. 1987, No. 10|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|328|Arakawa et al. 1987, No. 11|no: octagon shape and depth only|275|23|N/A|N/A: no spiral reinforcement|
|329|Arakawa et al. 1987, No. 12|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|330|Arakawa et al. 1987, No. 13|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|331|Arakawa et al. 1987, No. 14|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|332|Arakawa et al. 1988, No. 15|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|333|Arakawa et al. 1988, No. 16|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|334|Arakawa et al. 1988, No. 17|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|335|Arakawa et al. 1988, No. 18|no: octagon shape and depth only|275|23|N/A|N/A: no spiral reinforcement|
|336|Arakawa et al. 1988, No. 19|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|337|Arakawa et al. 1988, No. 20|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|338|Arakawa et al. 1988, No. 21|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|339|Arakawa et al. 1988, No. 22|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|340|Arakawa et al. 1988, No. 23|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|341|Arakawa et al. 1988, No. 24|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|342|Arakawa et al. 1988, No. 25|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|343|Arakawa et al. 1988, No. 26|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|344|Arakawa et al. 1988, No. 27|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|345|Arakawa et al. 1988, No. 28|no: octagon shape and depth only|275|20|235.0|partial: transverse depth/cover available; actual contour not supplied|
|395|Soderstrom 2001,C1|no: octagon shape and depth only|419|55.6|307.8|partial: transverse depth/cover available; actual contour not supplied|
|396|Soderstrom 2001,C2|no: octagon shape and depth only|419|55.6|307.8|partial: transverse depth/cover available; actual contour not supplied|
|397|Soderstrom 2001,C3|no: octagon shape and depth only|419|55.8|307.4|partial: transverse depth/cover available; actual contour not supplied|
|398|Soderstrom 2001,C4|no: octagon shape and depth only|419|55.8|307.4|partial: transverse depth/cover available; actual contour not supplied|
|399|Graff, 2001,C5|no: octagon shape and depth only|419|55.8|307.4|partial: transverse depth/cover available; actual contour not supplied|
|400|Graff, 2001,C6|no: octagon shape and depth only|419|55.8|307.4|partial: transverse depth/cover available; actual contour not supplied|
|401|Graff, 2001,C7|no: octagon shape and depth only|419|55.8|307.4|partial: transverse depth/cover available; actual contour not supplied|
|402|Graff, 2001,C8|no: octagon shape and depth only|419|55.8|307.4|partial: transverse depth/cover available; actual contour not supplied|
|403|Kowalsky and Moyer, 2001, 1|no: octagon shape and depth only|457.2|12.7|431.8|partial: transverse depth/cover available; actual contour not supplied|
|404|Kowalsky and Moyer, 2001, 2|no: octagon shape and depth only|457.2|12.7|431.8|partial: transverse depth/cover available; actual contour not supplied|
|405|Kowalsky and Moyer, 2001, 3|no: octagon shape and depth only|457.2|12.7|431.8|partial: transverse depth/cover available; actual contour not supplied|
|406|Kowalsky and Moyer, 2001, 4|no: octagon shape and depth only|457.2|12.7|431.8|partial: transverse depth/cover available; actual contour not supplied|

Verification:61unique selected IDs matched I02evidence and per-specimen metadata; shape55/6,reinforced58/no-spiral3; all source SHA256 values match earlier table. Each row retains metadata file and geometry/cover line numbers. No external source reports fetched, no application code/models/parameters changed, no structural analyses.
