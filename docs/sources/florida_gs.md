# Source: Florida Geological Survey (issues #25, #289)

69 NGMDB records. Every one has downloaded files through `match_fgs_catalog.py` (#25): the NGMDB links go to a floridadep.gov login wall, so the records are matched by series number to `publicfiles.dep.state.fl.us`.

- **Map Series 146** (NGMDB 54101, the 2001 state geologic map) has GIS: the ArcGIS layer `FGS_PUBLIC/MapServer/6`, 37 polygons. Its descriptions are the 37 `pdf_text` rows that `extract_fgs_ofr80.py` takes from Open-File Report 80. See `docs/next_steps.md`.
- The other **68 records** have no GIS: 67 county geologic maps (Open-File Map Series 3–68; OFMS 66 is two records, 66/01 and 66/02) and Report of Investigations 123. Their unit descriptions come from the sheets themselves (#289). The rest of this page is about them.

## Status on the live DB (2026-12-07)

| Acceptance check | Result |
|---|---|
| Each of the 68 records has `map_unit` rows with `description_source` and `source_locator`, or a status saying why not | **68 / 68 have rows**: 451 units, all 451 described, none without a source or locator |
| Rows by source | 437 `pdf_ocr` from the county sheets (65 records); 7 `pdf_text` from OFMS 66's text layer (2 records); 7 `pdf_text` from RI 123 plate 1 |
| `harmonize_units.py run` | 451 / 451 harmonised, an age range on every row |
| Before (the 2026-11-19 gap run) | 18 records had rows: 112 units, some of them junk codes (`IN O`, `LL`, `KE`, `O`, RI 123's `Use`) |

Every county row is `verified: false`: the text is OCR'd, so expect misspellings ("logoonal"). None went to the review queue, whose threshold (0.7) is under the rows' confidence (0.85 legend, 0.75 text column).

## The county maps, OFMS 3–68

The 66 PDFs (early 1990s, `OFMS/lr/OFMSnn.pdf`) are plotter output. The text is drawn with pen strokes and there is no text layer, so a text extractor gets 0 words and the generic `extract_pdf_dmu.py` OCR (whole page at 300 dpi) does badly. In the 2026-11-19 gap run it gave rows on 17 sheets, some with junk codes (`IN O`, `LL`, `KE`, `O`), and nothing on the 13 sheets stored with `/Rotate 90`. Many sheets also draw their text sideways.

Two layouts:

| Sheets | Layout | Unit text |
|---|---|---|
| OFMS 3–12 | Radon-potential maps: a text column, one paragraph per unit | `Name (Code)` in running prose: "The Upper Eocene Ocala Limestone (To) is found ..." |
| OFMS 13–68 | An EXPLANATION legend under age headings | `Qd— Dune sands. Often extensively modified by karst. ...` |

OFMS 66 is the one scan with a text layer (two pages; page 1 is record 66/01, page 2 is 66/02).

`rocktalk/descriptions/fgs_county.py` reads them in four steps:

1. **Text blocks.** The small pen strokes (≤ 12 pt, in the sheet's commonest pen width) are binned on a 6 pt grid, and connected regions of ≥ 300 strokes are the text blocks: the legend or text column, the title and credits, and the "interim map" note. Map labels are too sparse to form a block.
2. **Orientation.** Each block is OCR'd at 150 dpi in all four rotations, and the one with the most confident words wins. Tesseract's own orientation detection (`--psm 0`) was not reliable on this font. The winning rotation is read at 300 dpi.
3. **Code labels.** The thin pen strokes make Tesseract misread short codes (`Tc` as `To`, `Thw` as `Taw`, a dropped leading `T`), or miss them, or read them as lines of their own. A garbled or missing label is re-read on its own at 300, 450 and 600 dpi, with and without thickened strokes, and the readings vote (a code on the statewide MS 146 list counts double). A label read apart from its text is joined to the line beside it, and a label Tesseract missed is read from the empty strip left of an entry's first line. `correct_code` maps a reading one known misread away from a statewide code onto it (`Tme` → `Tmc`, `Thy` → `Tht`, `Qboa` → `Qbd`).
4. **Units.** A legend entry runs from its `Code—` head to the next head, age heading, or a gap; its first sentence is the name when it is short or a formal name ("Tampa Member of the Arcadia Formation, Hawthorn Group."). In a text column, a paragraph is split at each sentence that opens with a unit (`[The] [age] Name (Code)`); other paragraphs go to the unit they mention most, by code or proper name. The age comes from the legend's heading, or from the words before the name in prose. A heading age that contradicts the code's letter (a missed TERTIARY heading in OFMS 29) is dropped. Map marks beside the legend (township ticks `T 3`, `N`, `|`, `30°30’`) are skipped.

Rows are `pdf_ocr` (`pdf_text` for OFMS 66) with `extraction_confidence` 0.85 (legend) or 0.75 (text column) and `verified: false`. Their `source_locator` has `extractor: fgs_county`, the file reference, page, bbox in unrotated page points, the block's `rotation`, and `match_method` (`fgs_legend` or `fgs_prose`). A run replaces the dataset's `fgs_county` rows and any untagged PDF rows (the generic extractor's; 110 rows on 17 sheets were replaced on 2026-12-07).

### Codes

The county sheets use 50 codes. 31 are on the statewide MS 146 list. The other 19 are their own, checked against the printed labels where OCR could be wrong: `Qsu` (shell beds), `Qr` (Holocene fluvial), `Qph`, `Qd`, `QTci`, `QTrs`, `QTu`, `Tchat`, `Thpr`, `Quc`, `Thw`, `Qul`, `Twh`, `QTuk`, `Tko` (karstified Ocala), `Tks` (karstified Suwannee, OFMS 29), `QTd` (OFMS 46, printed so; OFMS 52 prints `TQd` for the same text), `Qbda`, `Qtma` (OFMS 65, "transitional between Miami Ls. and Anastasia Fm."). `Qh/Qph` share one legend entry and get one row each.

### Borrowed descriptions (OFR 80)

Not used. The issue asked whether county legends carry only symbols and names, in which case OFR 80's statewide descriptions could be borrowed. They don't: every county sheet describes its units in its own words, and its codes (`Qsu`, `Qph`, `Tchat`, `Thpr`, ...) often aren't OFR 80's.

### Known limits

- OCR errors remain in the text: "logoonal" for "lagoonal" and similar, and occasional run-together words. Each row is `verified: false`.
- Names: 152 of the 444 county rows have none. An entry whose first sentence is a description, not a name, gets none (`Qbd— Quartz sands with surface expression of beach ridges and dunes. ...`).
- Ages: 36 of the 444 have no `age_text`, from legends without age headings (OFMS 13) or prose that gives none. Harmonising gave every row an age range from its code.

## RI 123

Report of Investigations 123 (NGMDB 119383, dataset `f468f3ae-6dc5-4ccf-8fad-0d0ba53c026b`) has a report PDF and three plates. Plate 1 has a text layer and a DMU of 7 units (`Qh`, `Qu`, `Qbd`, `TQc`, `TQsu`, `Thc`, `Thcc`), which the generic `extract_pdf_dmu.py --dataset-id` reads. Two fixes to the generic extractor (`_code_is_word`, `_drop_code_echo`):

- The plate's note `Use: As a professional courtesy ...` is no longer taken for a unit `Use`. Short capitalised words that head notes (`Use`, `Note`, `Data`, `Date`, `Key`, `Map`, `Base`) aren't codes.
- The DMU repeats each code: "Holocene sediments (Qh) - Holocene sediments ...". The `(Qh)` is now dropped from the name, and `(Qh) -` from the start of the description.

## Per record

"Read as": a legend (OFMS 13–68), the text column (OFMS 3–12), or the plate DMU (RI 123). All 68 records have rows, so none needs a status for having none.

| Series | NGMDB | Title | Units | Described | Source | Read as | Codes |
|---|---|---|---|---|---|---|---|
| OFMS 3 | 27272 | Geologic map of Nassau County, Florida | 5 | 5 | pdf_ocr | text column | Qd Qph Qu Tc Thcc |
| OFMS 4 | 27273 | Geologic map of Duval County, Florida | 6 | 6 | pdf_ocr | text column | Qbd Qd Qph Qtr Qu Tc |
| OFMS 5 | 27287 | Geologic map of Clay County, Florida | 4 | 4 | pdf_ocr | text column | Qr Qtr Qu Tc |
| OFMS 6 | 27274 | Geologic map of Putnam County, Florida | 4 | 4 | pdf_ocr | text column | Qr Qtr Qu Tc |
| OFMS 7 | 27275 | Geologic map of Flagler County, Florida | 4 | 4 | pdf_ocr | text column | Qbd Qph Qr Qu |
| OFMS 8 | 27276 | Geologic map of Volusia County, Florida | 7 | 7 | pdf_ocr | text column | Qa Qbd Qph Qr Qu Qul Tc |
| OFMS 9 | 27277 | Geologic map of Lake County, Florida | 5 | 5 | pdf_ocr | text column | Qd Qr Qu Tc Ths |
| OFMS 10 | 27278 | Geologic map of Citrus County, Florida | 7 | 7 | pdf_ocr | text column | Qd Qu Tap Th Thw To Ts |
| OFMS 11 | 27279 | Geologic map of Levy County, Florida | 4 | 4 | pdf_ocr | text column | Qu Tap Th Twh |
| OFMS 12 | 26891 | Geologic map of Alachua County, Florida | 5 | 5 | pdf_ocr | text column | QTu Tc Th Thw To |
| OFMS 13 | 27280 | Geologic map of Marion County, Florida | 10 | 10 | pdf_ocr | legend | QTu QTuk Qd Qr Tc Th Ths Thw Tko To |
| OFMS 14 | 27281 | Geologic map of Escambia County, Florida | 8 | 8 | pdf_ocr | legend | QTci QTrs Qal Qbd Qh Qu Tab Ts |
| OFMS 15 | 27282 | Geologic map of Santa Rosa County, Florida | 8 | 8 | pdf_ocr | legend | QTci QTrs Qal Qbd Qh Qu Tab Ts |
| OFMS 16 | 27288 | Geologic map of Okaloosa County, Florida | 8 | 8 | pdf_ocr | legend | QTci QTrs Qal Qbd Qh Qu Tab Ts |
| OFMS 17 | 27283 | Geologic map of Walton County, Florida | 8 | 8 | pdf_ocr | legend | QTci QTrs Qal Qbd Qh Qu Tab Ts |
| OFMS 18 | 27284 | Geologic map of Washington County, Florida | 8 | 8 | pdf_ocr | legend | QTci QTrs Qal Qbd Qh Qu Tab Ts |
| OFMS 19 | 27285 | Geologic map of Bay County, Florida | 8 | 8 | pdf_ocr | legend | QTci QTrs Qal Qbd Qh Qu Tab Ts |
| OFMS 20 | 27286 | Geologic map of Calhoun County, Florida | 17 | 17 | pdf_ocr | legend | QTci QTrs Qal Qbd Qh Qu Tab Tchat Tci Tic Tjb To Tre Trm Tro Ts Tsm |
| OFMS 21 | 27345 | Geologic map of Franklin County, Florida | 18 | 18 | pdf_ocr | legend | QTci QTrs Qal Qbd Qh Qu Tab Tchat Tci Th Tic Tjb To Tre Trm Tro Ts Tsm |
| OFMS 22 | 27346 | Geologic map of Gadsden County, Florida | 5 | 5 | pdf_ocr | legend | Qu Tchat Th Tjb Tmc |
| OFMS 23 | 27347 | Geologic map of Gulf County, Florida | 17 | 17 | pdf_ocr | legend | QTci QTrs Qal Qbd Qh Qu Tab Tchat Tci Tic Tjb To Tre Trm Tro Ts Tsm |
| OFMS 24 | 27348 | Geologic map of Holmes County, Florida | 18 | 18 | pdf_ocr | legend | QTci QTrs Qal Qbd Qh Qu Tab Tchat Tci Th Tic Tjb To Tre Trm Tro Ts Tsm |
| OFMS 25 | 27349 | Geologic map of Jackson County, Florida | 18 | 18 | pdf_ocr | legend | QTci QTrs Qal Qbd Qh Qu Tab Tchat Tci Th Tic Tjb To Tre Trm Tro Ts Tsm |
| OFMS 26 | 27350 | Geologic map of Liberty County, Florida | 18 | 18 | pdf_ocr | legend | QTci QTrs Qal Qbd Qh Qu Tab Tchat Th Tic Tjb Tmc To Tre Trm Tro Ts Tsm |
| OFMS 27 | 27351 | Geologic map of Madison County, Florida | 4 | 4 | pdf_ocr | legend | Qu Tmc To Ts |
| OFMS 28 | 27358 | Geologic map of Leon County, Florida | 5 | 5 | pdf_ocr | legend | Qd Qu Tmc Ts Tsmk |
| OFMS 29 | 27359 | Geologic map of Taylor County, Florida | 5 | 5 | pdf_ocr | legend | Qd Qu Tks To Ts |
| OFMS 30 | 27352 | Geologic map of Wakulla County, Florida | 8 | 8 | pdf_ocr | legend | Qal Qh Qu Th Tic Tjb Ts Tsmk |
| OFMS 31 | 27353 | Geologic map of Jefferson County, Florida | 5 | 5 | pdf_ocr | legend | Qu Th Tmc Ts Tsmk |
| OFMS 32 | 27354 | Geologic map of Hamilton County, Florida | 3 | 3 | pdf_ocr | legend | Qu Th Ts |
| OFMS 33 | 27355 | Geologic map of Suwannee County, Florida | 5 | 5 | pdf_ocr | legend | Qd Qu Th To Ts |
| OFMS 34 | 27356 | Geologic map of Lafayette County, Florida | 2 | 2 | pdf_ocr | legend | Qu To |
| OFMS 35 | 27357 | Geologic map of Dixie County, Florida | 3 | 3 | pdf_ocr | legend | Qph Qu To |
| OFMS 36 | 27360 | Geologic map of Gilchrist County, Florida | 3 | 3 | pdf_ocr | legend | Qu To Twh |
| OFMS 37 | 27361 | Geologic map of Columbia County, Florida | 5 | 5 | pdf_ocr | legend | QTu Qd Qu Th To |
| OFMS 38 | 27362 | Geologic map of Baker County, Florida | 3 | 3 | pdf_ocr | legend | QTu Qtr Th |
| OFMS 39 | 27363 | Geologic map of Union and Bradford counties, Florida | 6 | 6 | pdf_ocr | legend | QTu Qtr Qu Tc Th To |
| OFMS 40 | 27364 | Geologic map of Sumter County, Florida | 7 | 7 | pdf_ocr | legend | QTu QTuk Qd Qr Quc Tc To |
| OFMS 41 | 27365 | Geologic map of Hernando County, Florida | 6 | 6 | pdf_ocr | legend | QTu Qd Qu Th To Ts |
| OFMS 42 | 27366 | Geologic map of Pasco County, Florida | 7 | 7 | pdf_ocr | legend | QTu Qd Qu Th Tht To Ts |
| OFMS 43 | 27367 | Geologic map of Seminole County, Florida | 5 | 5 | pdf_ocr | legend | Qr Qu Qul Tc Ths |
| OFMS 44 | 27368 | Geologic map of Pinellas County, Florida | 7 | 7 | pdf_ocr | legend | Qd Qh Qph Qsu Qu Th That |
| OFMS 45 | 27369 | Geologic map of Hillsborough County, Florida | 6 | 6 | pdf_ocr | legend | Qsu Qu That Thpb Thpr Ts |
| OFMS 46 | 27370 | Geologic map of Polk County, Florida | 8 | 8 | pdf_ocr | legend | QTd Qr Qu Quc Tc Thpb To Ts |
| OFMS 47 | 27371 | Geologic map of Orange County, Florida | 7 | 7 | pdf_ocr | legend | Qbd Qd Qr Qsu Qu Tc Ths |
| OFMS 48 | 27372 | Geologic map of Osceola County, Florida | 5 | 5 | pdf_ocr | legend | Qbd Qr Qsu Qu Tc |
| OFMS 49 | 27373 | Geologic map of Brevard County, Florida | 8 | 8 | pdf_ocr | legend | Qa Qbd Qbda Qd Qh Qph Qr Qsu |
| OFMS 50 | 27374 | Geologic map of Manatee County, Florida | 8 | 8 | pdf_ocr | legend | Qh Qph Qr Qsu Qu Tha Thpb Thpr |
| OFMS 51 | 27375 | Geologic map of Hardee County, Florida | 4 | 4 | pdf_ocr | legend | Qu Quc Thpb Thpr |
| OFMS 52 | 27376 | Geologic map of Highlands County, Florida | 7 | 7 | pdf_ocr | legend | Qr Qsu Qu Quc TQd Tc Thpr |
| OFMS 53 | 27377 | Geologic map of St. Lucie County, Florida | 7 | 7 | pdf_ocr | legend | Qa Qbd Qh Qph Qr Qsu Qu |
| OFMS 54 | 27378 | Geologic map of Okeechobee County, Florida | 4 | 4 | pdf_ocr | legend | Qbd Qr Qsu Qu |
| OFMS 55 | 27379 | Geologic map of Indian River County, Florida | 7 | 7 | pdf_ocr | legend | Qa Qbd Qh Qph Qr Qsu Qu |
| OFMS 56 | 27380 | Geologic map of Martin County, Florida | 7 | 7 | pdf_ocr | legend | Qa Qbd Qd Qh Qph Qsu Qu |
| OFMS 57 | 27381 | Geologic map of Sarasota County, Florida | 6 | 6 | pdf_ocr | legend | Qh Qph Qsu Qu Tha Thpr |
| OFMS 58 | 27393 | Geologic map of DeSoto County, Florida | 4 | 4 | pdf_ocr | legend | Qsu Qu Quc Thpr |
| OFMS 59 | 27383 | Geologic map of Charlotte County, Florida | 6 | 6 | pdf_ocr | legend | Qh Qph Qsu Qu Thpr Tt |
| OFMS 60 | 27382 | Geologic map of Glades County, Florida | 3 | 3 | pdf_ocr | legend | Qr Qsu Qu |
| OFMS 61 | 27384 | Geologic map of Lee County, Florida | 4 | 4 | pdf_ocr | legend | Qh Qph Qsu Tt |
| OFMS 62 | 27385 | Geologic map of Hendry County, Florida | 3 | 3 | pdf_ocr | legend | Qsu Qu Tt |
| OFMS 63 | 27386 | Geologic map of Collier County, Florida | 5 | 5 | pdf_ocr | legend | Qh Qm Qph Qsu Tt |
| OFMS 64 | 27387 | Geologic map of Broward County, Florida | 3 | 3 | pdf_ocr | legend | Qa Qm Qsu |
| OFMS 65 | 27388 | Geologic map of Palm Beach County, Florida | 5 | 5 | pdf_ocr | legend | Qa Qd Qm Qsu Qtma |
| OFMS 66/01 | 27389 | Geologic map of Monroe County, Florida [northern part] | 5 | 5 | pdf_text | legend | Qh Qk Qm Qph Tt |
| OFMS 66/02 | 27390 | Geologic map of Monroe County, Florida [southern part] | 2 | 2 | pdf_text | legend | Qk Qm |
| OFMS 67 | 27391 | Geologic map of Dade County, Florida | 5 | 5 | pdf_ocr | legend | Qh Qk Qm Qph Qsu |
| OFMS 68 | 27392 | Geologic map of St. Johns County, Florida | 6 | 6 | pdf_ocr | legend | Qa Qbd Qh Qph Qr Qu |
| RI 123 | 119383 | Geologic Mapping in the Trail Ridge Placers, Florida Focus Area | 7 | 7 | pdf_text | DMU, `extract_pdf_dmu.py` | Qbd Qh Qu TQc TQsu Thc Thcc |

## Re-running

```bash
# One sheet, no database: the rows and report as JSON (--dump: the OCR lines)
uv run python rocktalk/descriptions/fgs_county.py OFMS28.pdf
uv run python rocktalk/descriptions/fgs_county.py OFMS66.pdf --page 2

# The 67 county records. --pdf-dir reads the public PDFs from a folder
# (by the URL's file name) instead of S3; they match the stored copies.
uv run python rocktalk/descriptions/fgs_county.py --all --dry-run --out /tmp/fgs.json
uv run python rocktalk/descriptions/fgs_county.py --all [--pdf-dir DIR] --run-log review/fgs_county_runs.jsonl

# RI 123
uv run --group ocr python rocktalk/descriptions/extract_pdf_dmu.py --dataset-id f468f3ae-6dc5-4ccf-8fad-0d0ba53c026b

# then, per dataset
uv run python rocktalk/units/harmonize_units.py run --dataset-id <uuid>
```

The sheets need the `tesseract` binary. A run takes about 15 s per sheet (17 minutes for all 67).
