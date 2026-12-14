# Source: Utah Geological Survey (issue #16)

147 NGMDB records: Utah Geological Survey (145) and Utah Geological and Mineral Survey (2). They link two URL shapes, which both reach one publication:
- `geology.utah.gov/publication-details/?pub=<id>` (90);
- `doi.org/10.34191/<id>` (56), which redirects to that page.

Probed 2026-11-17; live results 2026-11-19 and 2026-11-20 (issue #16 comments).

## Downloads

The publication-details page is a WordPress shell around an iframe app and has no file links. The app reads `geology.utah.gov/apps/pubs_landing/data.php?pub=<id>`, which returns JSON whose `downloads` map labels to files on `ugspub.nr.utah.gov`.

`UgsPubsResolver` (`rocktalk/rocktalk/resolvers/ugs.py`) works as follows:
- **DOIs:** it takes the pub id from the DOI suffix, so no redirect is followed.
- **Rasters:** GeoTIFF zips and image files (cross sections, lithologic columns) are recorded as `skipped` with a `raster_only: <label>` reason.
- **URLs:** trailing spaces and spaces inside filenames are cleaned up.
- **Dead ends:** an unknown id (`null`) or an empty `downloads` map raises `UgsPubUnavailable`.

| Records | Outcome |
|---|---|
| 146 | downloaded |
| 1 | no link: `100909`, Panguitch Lake |

The GIS zips run from 162 MB to 1.26 GB, mostly basemap GeoTIFFs. `remote_zip.py` can list one and fetch single members by HTTP Range (#5) when only a sidecar is wanted.

## Vector data and descriptions

**Schema family `ugs`** (`detect_schema.py`):
- **Layers:** the polygons are `<Map>_GeologicUnits` on newer maps. Older 30'×60' releases call them `geounits`, `geology_poly(s)`, `GeologyPolys` or `GlacialUnits`.
- **Copies:** the gdb copy is preferred over the shapefiles.
- **Columns:** `UnitSymbol`, `UnitName`, usually `Age_Strat` (or `Age`), `Composition` and `Genesis`. Newer maps add `Description`, which the shapefile cuts at 254 characters.

Descriptions come from four places, best first:

| Source | `description_source` | Notes |
|---|---|---|
| Lookup table shipped beside the gdb | `lookup_table` | About 15 names (`*_GeoUnitsAttributes.csv`, `GIS_attributes`, `GeologicUnit_AttributeTable`, …) in CSV, XLS or XLSX. Includes title-banner CSVs, a bare-CR file (OFR-698DR) and a `|`-delimited one (M-298DM). `sidecars.py` finds them by their codes, not their names |
| Polygon `Description` | `attribute` | The fallback; truncated in shapefiles |
| Booklet or plate PDF | `pdf_text` / `pdf_ocr` | `extract_pdf_dmu.py` reads UGS booklet and map-sheet labels and box legends (#6, PRs #154, #163) |
| LLM pass over a PDF | `llm_extracted` | Run on the scanned 30'×60' maps and other near misses on 2026-12-11; see below |

About half the maps describe their units in the GIS. The other half are names only: the polygons carry `UnitSymbol`, `UnitName` and an age, and the text is only in the PDF.

**Unit columns:** all 130 ingested datasets have one. They are `UnitSymbol` (120, three spellings), `MapUnit` (11) and `UGS_SYM` (1, the Zion hazards map).

## Live DB (2026-11-20, main with #154 and #163)

- **Records:** 146/147 downloaded. `100909` has no link.
- **Vector datasets with unit codes:** 104 of 132 at ≥90% described. Pooled, 6,643 of 7,401 codes are described (89.8%).
- **Provenance:** all 13,573 Utah `map_unit` rows have `description_source`, `source_locator` and a file reference.

## Composite codes (migration 021)

206 Utah codes are composites like `Qlgb/Qafo`. The GIS's own unit table lists each one as a unit with a name and an age, and the booklet describes the parts (`Qlgb`, `Qafo`). Before 021, `feature_unit_match` took the exact, name-only composite row and never tried the described parts. SDGS Mt Coolidge (`Xqss - Inferred`, #34) is the same case.

Migration 021 orders a described match before an undescribed one, then by method. The API labels polygons by the same rule (`api/search.py`, `_unit_resolver`). For such a polygon, `GET /features/at` now gives the described part's row, not the composite's name-only row. The composite row keeps its polygons for `GET /units`.

021 is applied on the live DB. Measured there on 2026-12-05 (the gain is 021's and the extractor changes merged since 2026-11-20 together):

| | 2026-11-20, before 021 | 2026-12-05 |
|---|---:|---:|
| Datasets with codes at ≥90% described | 104 / 132 | **111 / 132** |
| Codes described (pooled) | 6,643 / 7,401 (89.8%) | **6,834 / 7,401 (92.3%)** |
| …counting descriptions borrowed from a neighboring sheet (#224) | | 116 / 132, 6,979 (94.3%) |

Only composite labels can change. A plain code with an exact match keeps it, and a composite whose own row is described keeps that row.

## LLM pass and fixes (2026-12-11)

The 21 datasets under 90% were re-extracted with the LLM pass (`--llm auto --llm-backend claude-code`). Each was then re-run rules-only (`--llm off`) with the final code. `llm_extracted` rows survive a rules-only run, since it replaces only `pdf_text`/`pdf_ocr` rows. M-190 Salt Lake City had the LLM pass twice more after the last fixes, so the LLM could fill `Tw` and its blocks could inherit. The LLM cost about $8 in API-equivalent terms, $0.02–$0.62 per dataset.

Nine extractor fixes came out of it:

- **A citation is not a formation.** Under a references head, "Doelling, H.H., 1972, Central Utah coal fields, Wasatch Plateau" had paired with `Tw` Wasatch Formation (Price). A name matched under a parent head now needs at least half of its own words to be in the GIS name or the parent's.
- **The LLM reads from the DMU heading, not the contents page.** Ephraim (M-275DM) lists "DESCRIPTION OF MAP UNITS ....." on its contents page. The LLM was given that page and nothing after it, and found 0 units.
- **The LLM reads the document with the DMU heading.** When the rules come up short, the LLM now reads the sibling document headed "DESCRIPTION OF MAP UNITS" (or else another explanation or correlation heading), not the best-scoring one. M-243 had sent it to the map face and then to `AttribExpl.pdf`.
- **Dense plates get time to OCR.** ocrmypdf's default `--tesseract-timeout` is 180 s, and it silently skips a page that takes longer. M-243's DMU plate takes about 5 minutes and had come back empty. The timeout is now 1,200 s (capped by the run's own timeout), and skipped pages are logged.
- **Run-on entries beside a shared box are split.** Copperton (M-219DM) had read two pairs of entries as one paragraph each, so `Qlgbp` and `Qlmb` shared their neighbours' text. A shared box whose unit's GIS name opens a sentence of the entry now takes the text from there.
- **A names-only list is no description.** Copperton's `Qal` and Goshen's `Qla` carried a run of other units' names ("Undifferentiated sills and dikes Latite breccia … Curry Peak Formation"). An entry with three or more of the sheet's unit names, few other words and no sentence is now dropped. Goshen's `Qla` then pairs with its own entry. Copperton's `Qal` is in the names-only list only, so it now has no description.
- **A reference is no unit.** On M-190 Salt Lake City, the OCR lost the references' heading, and `Tw` (Wasatch Formation) paired by name with "Park City East quadrangle, Summit and Wasatch Counties, Utah". A head that reads as a reference title (a quadrangle, a county, a thesis, "geologic map", or ending in a state) no longer names a unit. Text opening with a survey's series ("U.S. Geological Survey Geologic Quadrangle Map …") is not a description.
- **Children named in their parent's text take it.** M-190 maps `Qtg1`–`Qtg4` and `Ybq`/`Ybs` beside `Qtg` and `Yb`. The DMU describes them only in the parent's entry: "terraces are numbered Qtg1, Qtg2, Qtg3", and "quartzite (q) interbedded with shale and siltstone (s)". A child code that is the parent plus digits named in the text, or plus a letter given as " (q)", gets the parent's text at 0.8× its confidence. This runs after the LLM pass, and a child's own entry in another document still wins.
- **Members inherit a parent the LLM described.** A parenthesised member (`Tkb(n)`) inherits its parent's text in the rules pass. On M-190, only the LLM reads `Tkb` ("Large exotic blocks mapped separately: (n) - Nugget Sandstone, …"), so member inheritance now runs again after the LLM pass. Its four blocks gained text from this.

**Stale glyph codes.** 12 datasets across 5 publishers held `map_unit` and feature codes normalized before the GeoAge glyph mapping (`*h` → `IPh`, `^c` → `TRc`, 2026-11-19), so their polygons didn't meet their descriptions. `unit_coverage.py --refresh --dataset <id>` re-normalized them:
- Death Valley gained 14 described codes, The Windows Section 6, Klondike Bluffs 3 and Mollie Hogans 4. Hawley Gulch and Espanola gained 1 each.
- The Utah unit-group fills were then re-run (group, canonical, seam `--redo` for the three Grand County sheets, borrow). No glyph-keyed group, variant or seam rows remain.

| Dataset | Before | After |
|---|---:|---:|
| M-243 SLC segment (surficial) | 0 / 39 | **39 / 39** |
| M-190 Salt Lake City 30'×60' | 44 / 109 | **104 / 109** |
| MP-06-8 Logan 30'×60' | 47 / 84 | **82 / 84** |
| M-189 Nephi 30'×60' | 43 / 80 | **78 / 80** |
| M-212 Manti 30'×60' | 26 / 50 | **49 / 50** |
| OFR-440 Huntington 30'×60' | 23 / 44 | **42 / 44** |
| OFR-441 Westwater 30'×60' | 16 / 35 | **34 / 35** |
| M-198 Price 30'×60' | 15 / 26 | **25 / 26** |
| M-260 The Windows Section | 30 / 37 | **36 / 37** |
| OFR-476 Cedar City 30'×60' | 62 / 69 | **66 / 69** |
| MP-08-2 Kanab 30'×60' | 37 / 42 | **41 / 42** |
| M-259 Mollie Hogans | 25 / 29 | **29 / 29** |
| M-258 Klondike Bluffs | 28 / 31 | **31 / 31** |
| M-264 Saint John | 18 / 21 | **20 / 21** |
| Elk Ridge | 25 / 28 | **26 / 28** |
| M-248 Kanab 7.5' | 20 / 23 | **21 / 23** |
| M-275 Ephraim | 18 / 21 | **19 / 21** |
| M-219 Copperton | 52 / 63 | 51 / 63 |

Only Copperton lost a code: `Qal`, whose "description" was the names list. Goshen's `Qla` swapped the names list for its own text. Copperton's `Qlgbp`, `Qlmb` and `Qafb` now have their own text instead of a neighbour's. Spot checks on the 219 LLM rows found names matching the GIS unit, or the bare member name under its formation ("Tununk Member" for "Tununk Member of the Mancos Shale"), and verbatim text. The OCR keeps its slips ("Fitchvitte Formation"). Nephi's GIS names both `Qf` and `Qt` "Terrace deposits"; the PDF's `Qf` is alluvial-fan deposits, and that is the text it gets.

## Live DB (2026-12-11)

| | Before the LLM pass | After |
|---|---:|---:|
| Datasets with codes at ≥90% described | 113 / 134 | **129 / 134** |
| Codes described (pooled) | 6,933 / 7,481 (92.7%) | **7,197 / 7,481 (96.2%)** |
| …counting borrowed descriptions (#224) | 119 / 134, 94.5% | 130 / 134, 97.1% |

The "before" column was measured on 2026-12-11. It counts two more datasets than the 2026-12-05 table above.

## What's left

The five datasets under 90%:

- **No descriptions in the source:**
  - MP-06-7 Abajo's sheet lists names only (0/29);
  - M-179DM, the 1:500k state map, has stratigraphic columns and no DMU (1/53);
  - SS-133 Zion is a geologic-hazards map, not a unit map (7/25).
- **M-219DM Copperton (51/63).** Eleven of the twelve left are in a names-only list of mine-area units ("The sequence of volcanic and intrusive rocks listed below is uncertain"): `Qal`, `Tvb`, `Tvlb`, `Tvlp`, `Tvhl`, `Tilp`, `Tva`, `Tc`, `IPbmc`, `IPbp` and the `lst` marker bed. The twelfth is `Water` ("Oquhirrh Lake"). `IPbp` is the Butterfield Peaks Formation that `IPobp` describes, under the mine area's code.
- **M-282DM Saltair NE (5/6).** The one left is `water`.
- M-190DM Salt Lake City is at 104/109. Of its last five, three are names with no text of their own (`Mdg`, `Twc`, `Tkf`); `Qtg4` is read by the OCR as "Otg4"; and `water`.
- MP-16-1 Kelton Pass is a personal gdb with its units in `wcglg_polys_Oct21_44` and no description column.

Elsewhere in the corpus:
- Other scanned sheets may also have lost pages to the old 180 s Tesseract timeout.
- The new rules have only been applied live to Utah. Other publishers' junk rows stay until their sheets are re-extracted: USGS `river` rows that are citations, and Lake Nipigon's `tdr`/`tsr` name lists. So do the children they would add (CGS `Qay2`, `Qfo1`, `Qfo2`; USGS `Qt1`, `Qt2`; GSA `Tvr3`, `Tvr4`).
