# PEER January 2004 manual versus scraped catalog - 2026-11-14

The manual lists 434 tests: 274 rectangular and 160 spiral. The scraped catalog has 416 entries: 253 rectangular and 163 spiral. This is a catalog difference, not 18 failed downloads. Matching the actual test lists gives 412 shared specimens, 22 manual-only rectangular specimens and 4 online-only specimens.

| Category | January 2004 manual | Shared | Manual only | Online only | Scraped catalog |
|---|---:|---:|---:|---:|---:|
| Rectangular |274|252|22|1|253|
| Spiral |160|160|0|3|163|
| Total |434|412|22|4|416|

The arithmetic is 274 - 22 + 1 = 253 and 160 + 3 = 163; total 434 - 22 + 4 = 416. No manual spiral test is absent after explicit aliases.

## Source and matching method

Source: [performance_database_manual_1-0.pdf](../Documentation/performance_database_manual_1-0.pdf), January 2004. The specimen lists are Appendix Table A.1 (PDF pages 28-31, printed pages 23-26) and Appendix Table B.1 (PDF pages 32-34, printed pages 27-29). Chapter Tables 2.1-2.5 and 3.1 describe fields/codes, not specimen rosters. The introduction and statistics explicitly state 274+160; a separate sentence says 404, inconsistent with the 434 numbered appendix rows.

Existing MiKTeX `pdftotext -layout -enc UTF-8` extracted text; no dependency install. Every number 1-274 in A.1 and 1-160 in B.1 occurs once. Six wrapped designations (BG-6, BG-7, BG-10, C3-1, C3-2, C3-3) were restored from their following text lines and marked in the extracted CSV.

The crosswalk matches category, specimen designation and explicit author/institution/year aliases. Punctuation and leading No/Model/Full Scale/Test are normalized only for comparison. All 412 matches are one-to-one; matching is not inferred merely from aligned row numbers. 120 matched rows need author/institution/year aliases beyond punctuation. The crosswalk retains both original labels, metadata citations, resource URLs, and alias notes.

Files: [manual test list](PEER_MANUAL_TEST_LIST.csv) (434 rows), [complete crosswalk](PEER_MANUAL_RECONCILIATION.csv) (438 union rows), [differences](PEER_MANUAL_DIFFERENCES.csv) (26 rows), [audit summary](PEER_MANUAL_RECONCILIATION_SUMMARY.json).

## Manual-only specimens

All 22 missing catalog entries are rectangular and the manual labels all 22 "F-D Envelope only". This describes the manual source; their absence from the manifest is not proof of why the online database omitted them. No scrape log attempted these absent entries.

| Manual A.1 no. | Reference | Specimen | Manual comment |
|---|---|---|---|
|253|Xiao and Yun (2002)|No. FHC1-0.2|F-D Envelope only|
|254|Xiao and Yun (2002)|No. FHC2-0.34|F-D Envelope only|
|255|Xiao and Yun (2002)|No. FHC3-0.22|F-D Envelope only|
|256|Xiao and Yun (2002)|No. FHC4-0.33|F-D Envelope only|
|257|Xiao and Yun (2002)|No. FHC5-0.2|F-D Envelope only|
|258|Xiao and Yun (2002)|No. FHC6-0.2|F-D Envelope only|
|259|Bayrak (1998)|RS-9HT|F-D Envelope only|
|260|Bayrak (1998)|RS-10HT|F-D Envelope only|
|261|Bayrak (1998)|RS-11HT|F-D Envelope only; 2 sizes of transverse reinforcement|
|262|Bayrak (1998)|RS-12HT|F-D Envelope only|
|263|Bayrak (1998)|RS-13HT|F-D Envelope only|
|264|Bayrak (1998)|RS-14HT|F-D Envelope only|
|265|Bayrak (1998)|RS-15HT|F-D Envelope only|
|266|Bayrak (1998)|RS-16HT|F-D Envelope only|
|267|Bayrak (1998)|RS-17HT|F-D Envelope only|
|268|Bayrak (1998)|RS-18HT|F-D Envelope only|
|269|Bayrak (1998)|RS-19HT|F-D Envelope only|
|270|Bayrak (1998)|RS-20HT|F-D Envelope only|
|271|Bayrak (1998)|WRS-21HT|F-D Envelope only|
|272|Bayrak (1998)|WRS-22HT|F-D Envelope only|
|273|Bayrak (1998)|WRS-23HT|F-D Envelope only|
|274|Bayrak (1998)|WRS-24HT|F-D Envelope only|

## Online-only specimens

| Online ID | Catalog specimen |
|---:|---|
|104|Saatcioglu and Ozcebe 1989, U1 (Rectangular)|
|414|McDaniel, 1997, S1 (Spiral)|
|415|McDaniel, 1997, S1-2 (Spiral)|
|416|McDaniel, 1997, S2 (Spiral)|

## Aliases that explain apparent differences

These are label changes, not extra/missing tests. The crosswalk has the exact mapping for each row.

| Manual label/group | Catalog label/group | Online IDs |
|---|---|---|
|Ghee 1981/1985|Ang Beng Ghee / Ang et al|5-6,260-261,267-291|
|Soesian.1986|Soesianawati 1986|7-10|
|Kanda 1987|Kanda 1988|48-53|
|Muguruma 1989 AH-2|Mugumura 1989 AH-2|59|
|Lynn 1998 splice tests|Lynn 1996 splice tests|142-144|
|Legeron & Paultre 2000|Paultre and Legeron 2000|215-220|
|Kono/Watanabe;Arai 2002|Bechtoula,Kono,Arai,Watanabe 2002|243-247|
|Watson 1989|Watson and Park 1989|294-295|
|Petrovski 1984|Petrovsky 1984 spelling|300-302|
|Stone/Cheok;Cheok/Stone|NIST Full Scale;NIST Model N1-N6|306-313|
|Siryo 1975|BRI No 2/No. 3 Japan|314-319|
|Arakawa 1987 No. 15-28|Arakawa 1988 No. 15-28|332-345|
|Priestley and Benzoni 1994|Benzoni and Priestley 1994|357-358|
|Kunnath 1997 SRPH1|Hose 1997 SRPH1|359|
|Kowalsky 1999|Kowalsky 1996|366-368|
|Lehman/Moehle 2000|Lehman et al 1998|369-373|
|Nelson 2000|Nelson and Price 2000|388-391|
|Henry/Mahin 1999|Henry 1998|392-393|
|Chai et al 1991 No. 3|Chai/Priestley/Seible 1991 Test 3|394|
|Roeder 2001 C1-C8|Soderstrom C1-C4;Graff C5-C8|395-402|
|Moyer/Kowalsky 2002|Kowalsky/Moyer 2001|403-406|

Some source bibliographies remain inconsistent: ID 59 AH-2 cites an unrelated Atalay/Penzien report; NIST full-scale and model entries appear to swap their report citations; some Arakawa 1988 entries cite 1998. The unique specimen designations, study groups and resource filenames support catalog matching, but this reconciliation does not certify those bibliographies. SRPH1 also differs in reference author: the manifest metadata cites Hose/Seible/Priestley report 97/05. These issues are retained visibly rather than counted as missing specimens.

## Scrape failures and recovery

| Log | Rows | Outcome counts |
|---|---:|---|
|scrape_ids_001_208.jsonl|208|scraped: 208|
|scrape_ids_209_416.jsonl|27|scraped: 26; failed: 1|
|scrape_ids_235_416.jsonl|154|unavailable: 2; scraped: 151; failed: 1|
|scrape_ids_388_416.jsonl|29|scraped: 29|
|scrape_sample_log.jsonl|2|scraped: 1; failed: 1|
|scrape_sample_spiral_log.jsonl|1|scraped: 1|

| ID | Initial/exception result | Final evidence |
|---:|---|---|
|254|Initial sample failed to find a unique resource link|Recovered; spiral sample log records scraped|
|235|Initial "Metadata incomplete" failure|Recorded unavailable: source page lacks FD resource|
|236|Recorded unavailable|Source page lacks FD resource|
|388|Initial resource contained no recognized numeric rows|Recovered; final 388-416 log records scraped|

The union of logged specimen IDs is exactly 1-416. Final source status is 414 scraped and 2 unavailable (235, 236), with no unresolved scraper failure. All 416 metadata paths and FD paths exist; 235/236 FD files are explicit `UNAVAILABLE` text placeholders containing no manufactured numerical curve. Thus 416 refers to metadata/specimen coverage; 414 have a successfully scraped numerical FD source. The two unavailable curves are already present in the manual roster and do not explain the 434-416 catalog difference.

Verification used the manual text, manifest, per-specimen identity/citation fields, scrape logs and placeholder headers only. No code, models or parameters changed; no structural analyses or campaigns ran.
