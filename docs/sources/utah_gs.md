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
| LLM pass over a PDF | `llm_extracted` | Not run on Utah yet; see below |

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

## What's left

- **Scanned 30'×60' maps.** M-189 Nephi, M-190 Salt Lake City, MP-06-8 Logan, Manti, Price, Westwater, Huntington, the 1:500k state map and the M-243 SLC segment have image-only DMU sheets. OCR plus the rules read 15–55% of their codes. The rest needs the LLM pass. These datasets already have `pdf_ocr` rows, so `--needs-descriptions` skips them. Name them instead:
  `uv run --group ocr python rocktalk/descriptions/extract_pdf_dmu.py --dataset-id <uuid> --llm auto`
- **Kanab 30'×60' (MP-08-2DM).** Its `UnitDescriptions.pdf` has no codes, and the GIS names a member with its formation ("Carmel Formation, Winsor Member"). The extractor now pairs a member under its formation's head, so the rules read 37 of its 42 codes (18 before). Re-extracted live on 2026-12-05: 37 `pdf_text` rows, and `TRcl` no longer carries the Straight Cliffs "Lower unit" text.
  The five left: `Kwk` has a head and no text; `Qes`, `Qea` and `Qmsc` are named differently in the PDF ("Windblown sand", "Mass-movement deposits"); `Jnl` is misspelled in the GIS ("Tounge").
- **No descriptions in the source:**
  - MP-06-7 Abajo's sheet lists names only;
  - SS-133 Zion is a geologic-hazards map, not a unit map (7/25);
  - MP-16-1 Kelton Pass is a personal gdb with its units in `wcglg_polys_Oct21_44` and no description column.
