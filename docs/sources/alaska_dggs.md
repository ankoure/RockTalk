# Source: Alaska Division of Geological & Geophysical Surveys (issue #17)

138 NGMDB records. They link three URL shapes, which all reach one publication page:
- `dggs.alaska.gov/pubs/id/<id>`;
- the older `pubs/pubs?reqtype=citation&ID=<id>`;
- `doi.org/10.14509/<id>`, which redirects to the page.

Probed 2026-11-17 to 2026-11-20.

## Downloads

`DggsResolver` (`rocktalk/rocktalk/resolvers/dggs.py`) reads the page's data-download table and its report and plate PDFs.

**GeMS variants.** Mapped publications from about 2010 on ship the same GeMS database three or four times. The resolver keeps one, in this order:
1. federal GeMS gdb;
2. geopackage;
3. shapefile;
4. AK GeMS.

PIR 2025-5 (Rooftop Ridge) is the exception (`_AK_GEMS_ONLY`). Its federal gdb has empty `MapUnitPolys`, `ContactsAndFaults` and `DescriptionOfMapUnits`, and its geopackage has no map-unit layer. Only the AK GeMS gdb holds the map.

**Skipped files.** Rasters, LAS, hypack, tabular files and numbered supplements (`_E\d+_`, `Appendix`) are skipped.

**Nested zips.** Zips nested one level deep (`*_fed_gems.zip` → `*_gems_db_pkg.zip`) are expanded by the ingester.

**Dead ends.** A page that yields nothing raises `DggsNoFiles`, an `Unobtainable` with a #9 status.

| Records | Outcome |
|---|---|
| 136 | downloaded (98.6%) |
| 1 | `out_of_scope`: `118233`, DDS 21, a catalog of tsunami-model inputs (29 vector and ~60 raster zips, no report) |
| 1 | `no_files`: `119839`, MP 180 (2026). Its "Publication Products" section is empty, so nothing is posted yet |

## Vector data and descriptions

| Shape | Datasets | Descriptions |
|---|---|---|
| Federal GeMS gdb (`gems`, 1 `gems_partial`) | 38 | GeMS DMU; all ≥90% |
| AK GeMS gdb (`ak_gems`, new) | Rooftop Ridge | DMU `description_of_map_units` (snake_case, `age_label` is the age text); 9/9 |
| Pre-GeMS shapefiles with FGDC enumerated domains | 12 | `fgdc_metadata`, plus `pdf_text` from the report where the extractor ran |
| MP 29's federal GeMS gdb, which has no DMU table (no family matches) | 1 | None yet; see below |
| Engineering-geologic shapefiles, PIR 2008-3B / 2009-6B | 2 | **`metadata/<pub>_codeset.pdf`**, a ruled table with a column per property. The FGDC only names it (`Codeset_Domain`). Read by the new PDF-table sidecar; each property becomes a `Header: value` part of the description: 17/17 and 16/17 (`lake`) |
| RI 2000-1C, RI 2001-1B/1C | 3 | Prose codesets (`KJs: NAME (age) — text`), read by `extract_pdf_dmu.py` and, since 2026-11-21, by the ingester's sidecar search. `b`, `bc`, `lake` and `glacier` are only in the FGDC `UNIT` domain; `Qd1` is in neither. See [the unit-column fix](#ri-2000-1c-and-ri-2001-1b1c-the-unit-column-2026-11-21) |
| DDS 24, AK GeMS multi-map repository | 1 container, split into a dataset per map | Each map's own DMU rows (#157); see below |
| DDS 23 landslide inventory; RI 2024-2 / 2024-8 hazard maps | 3 | Landslide deposits and hazard classes, not map units. `unit_column = ''` |
| Raw Data Files (lidar, photogrammetry, bathymetry, field-station and sample data), tephra compilations, PDF-only records | 77 | Skipped: no polygon map-unit layer, or no GIS |

**DDS 24 (`119219`)** is one gdb holding 74 maps. Its DMU is keyed on `(product_id, map_unit)`. Codes repeat across maps with different units (314 codes have more than one description). A code-only join gave 54% of the 45,454 polygons another map's description, and 26% got a clearly different unit name.

**Split into one dataset per map (#157).** `Family.map_scope` (`product_id` for `ak_gems`) names each polygon's and each DMU row's map, and `Family.map_table` (`product_info`) lists the maps. The ingester writes one `dataset` row per map:
- **Key:** the container's `source_page_id`, and `source_layer` `product_id={GUID}`.
- **Id:** `uuid5(container id, source_layer)`, so a re-ingest updates the same rows. Other tools' `map_unit` rows and a hand-set `unit_column` are kept.
- **Contents:** its own parquet, the DMU rows of its `product_id` only, and its own `feature_unit_codes`. Sidecars are not read: `symbol_info` and the FGDC record are not keyed by map.
- **Metadata:** the title, year and scale come from `product_info` (`name`, `pub_date`, `map_scale_denominator`). Five maps have no `pub_date` and get the container's year. Authors, publisher and series come from the container.

The container row ends with status `split` (migration 020). It has no features, map units or unit codes, so it is not in coverage, the API or the tiles. Its `last_error` gives the split.

**Maps that are NGMDB records of their own** are not split out. A map is left to its own record when another record's seed page links the map's publication (`product_info.citation_link`). DGGS URLs are compared by publication id, because DDS 24 cites some maps by DOI and NGMDB may link the same publication as `/pubs/id/<id>` (`dggs.publication_id`). The container's `last_error` lists these maps and their records. #157 counted 29 of them, which would leave 45 map datasets.

**Lent DMU rows (#17).** A map left to its own record still has DMU rows in the container, written for that same publication. The split lends them to the record's dataset (`_lend_units`):
- **Which rows:** only those for feature codes the dataset has no description of (`feature_unit_match.has_description`), matched by code or by folded code. A dataset whose own package describes everything is lent nothing.
- **How they are stored:** as `gems_dmu` rows of the record's dataset. `source_filereference_id` is the container's file, and `source_locator` is the DMU row's own plus `lent_by` (the container's dataset id) and `map` (`product_id={GUID}`).
- **Upkeep:** each split first deletes the rows it lent before. A re-ingest of the record's dataset keeps them, unless it now has `gems_dmu` rows of its own.
- The container's `last_error` lists the loans (`DMU rows lent to records with undescribed codes: …`).

This is for MP 29 (`53077`, 0% described until the loan, 36/36 since 2026-12-07). It is in DDS 24 as `product_info` "Steese White Mountains" (citation 731), where its 36 codes are all described; see [MP 29](#mp-29-the-plate-2-1b-box-legend-2026-11-21).

**Dry run** (`ingest_features.py --local` on `dds024_ak-gems-multi-map-repository-db_06may2025.zip`, 2026-11-21):
- Every one of the 45,454 polygons lands in its own map.
- No map has a DMU row or a code match from another map.
- All 74 maps: 1,943 of 1,953 codes described (99.5%).
- 73 of 74 maps are ≥90% described. The exception is Whittier (`31426`) at 23/26: `glacier` and `water` are not units, and `Qmd` (3 polygons) is in no DMU row of the gdb.

Without `product_id` on the polygons, the container can't be split. It is then ingested as the #17 interim did: geometry only, `unit_column = ''`, and the reason in `last_error`.

### To do on the live DB (#157)

1. `psql "$CONNECTION_STRING" -f rocktalk/migrations/020_dataset_split.sql`.
2. `ingest_features.py --reingest --dataset-id <DDS 24's dataset id>`. Its `last_error` then lists the maps left to their own records.
3. `harmonize_units.py run`. Without `--redo` it only takes rows not yet harmonised, which here are the new maps' rows.
4. Rebuild the tiles (`build_tiles.py --upload`). The container's polygons go and its maps' come in.
5. Check `unit_coverage.py` for DDS 24's maps:
   ```sql
   SELECT id FROM dataset
    WHERE source_page_id = (SELECT source_page_id FROM dataset WHERE id = '<DDS 24>')
      AND source_layer IS NOT NULL;
   ```

## Live DB (2026-11-20)

1. Re-resolved three pages (`resolve_links.py --rerun-resolver dggs --url-regex …`):
   - DDS 21 → `out_of_scope`;
   - MP 180 → `no_files`;
   - PIR 2025-5 → the AK GeMS zip.
2. Downloaded the AK GeMS zip. Unlinked the empty federal zip from the PIR 2025-5 page; that `filereference` keeps a `last_error` saying why.
3. Pinned re-ingest (`ingest_features.py --reingest --dataset-id …`) of five datasets:
   - PIR 2025-5;
   - PIR 2008-3B and PIR 2009-6B;
   - DDS 23 (its stale `symbol` column, 0% matched, is now `''`);
   - DDS 24 (compilation).
4. `extract_pdf_dmu.py --no-ocr --dataset-id` on the three RI 2000-1 / 2001-1 maps. The #114 tagger had just moved them from `SURFBED` (a surficial/bedrock flag) to the real `UNIT` column, which left them about 4% described.
5. `harmonize_units.py run` on the six datasets with new rows, then `triage_status.py rollup --publisher '%Alaska Division%'`.

Kavik River (RI 2009-3) was re-ingested by the #87 run, with `unit` as its unit column. Its `pdf_text` rows include `B` (undifferentiated bedrock) and `b` (shallowly buried bedrock), which the FGDC domain lacks: 19/19.

### Acceptance

- **Records:** 136/138 downloaded (target ≥97%). The other two have an explicit status.
- **Vector datasets with unit codes:** 54 of 57 at ≥90% described, and 1,459 of 1,523 codes described pooled (95.8%).
- **Provenance:** every Alaska `map_unit` row (2,021) has `description_source` and `source_locator`.

Below 90% on 2026-11-20, and since:

| NGMDB | Map | 2026-11-20 | 2026-12-07 | What closed it |
|---|---|---|---|---|
| `53077` | MP 29, Lime Peak–Mt. Prindle (36 codes) | 0% | 36/36 | Neither GeMS variant has a DMU table, the FGDC has no domains, and the plate 2-1B legend is a scan. DDS 24's split lends it the DMU rows of its "Steese White Mountains" map (#295); see [MP 29](#mp-29-the-plate-2-1b-box-legend-2026-11-21) |
| — | RI 2001-1B, Geologic map of the Chulitna region | 17/21 | 20/21 | [The unit-column fix](#ri-2000-1c-and-ri-2001-1b1c-the-unit-column-2026-11-21), re-ingested 2026-12-03. `Qd1` is described on no source but the scanned sheet |
| — | RI 2001-1C, Surficial-geologic map of the Chulitna region | 17/21 | 20/21 | same |

**None is below 90% since 2026-12-07.** All 103 datasets with unit codes are ≥90% described: the 57 records and DDS 24's 46 maps. Between them, 2,664 of 2,686 codes are described (99.2%). The 57 records alone have 1,503 of 1,523 (98.7%). Of the 22 codes left, 12 are lake, water, glacier, marsh and river polygons, 2 are `g`, and 8 are units: `Qal`, `Qd1` (twice), `Qgfy`, `Qwd`, `sp*`, `Tvs` and `uDl`.

## RI 2000-1C and RI 2001-1B/1C: the unit column (2026-11-21)

The three maps' polygons (`chu_allsrfgeo_polygon`, `newsurfgeo2_polygon`) carry the unit four ways:
- `UNIT`, the map unit;
- `SUNIT`, the same values;
- `JUSTBED`, `UNIT` with `b` and `bc` merged into `BX`;
- `SURFBED`, a surficial/bedrock flag (`S`/`B`).

The FGDC metadata documents them unevenly:
- `UNIT` lists only `b`, `bc`, `lake` and `glacier` as enumerated values. Its `Codeset_Domain` points to `metadata/RI2001-1_codeset.pdf` (or `RI2000-1_codeset.pdf`) for the rest.
- `SURFBED` lists both of its values.

**The bug.** The sidecar PDF reader only knew bracketed codes (`[Qal]`), so the codeset was never a sidecar. `UNIT`'s domain covered 15% of its codes, below `MIN_COVERAGE`. The only qualifying sidecar was `SURFBED`'s domain, so every ingest made `SURFBED` the unit column, at a meaningless 2/2. PR #155 switched the three to `UNIT` by hand. The stored `fgdc_metadata` rows are still `SURFBED`'s `S` and `B`, and `b` only counts as described because it folds onto `B`. A `--reingest` clears the tag and would bring `SURFBED` back.

**The fix** (`rocktalk/ingest/sidecars.py`):
- `parse_codeset_units` reads the `CODE: Name (age) — description` paragraphs of DGGS codesets.
- The unit column's own FGDC domain is kept however few codes it lists.
- The column is the one its sidecars describe best between them. `JUSTBED` ties `UNIT` on the codeset alone (16 codes); `UNIT`'s domain adds `b`, `bc` and `glacier`.

Local `ingest_features.py --local` on the DGGS archives:

| Map | Before | After |
|---|---|---|
| RI 2000-1C (`ri2000_001c_sagb1-surficial.zip`) | `SURFBED`, 2/2 | `UNIT`, 27/27 |
| RI 2001-1B (`ri2001_001b_chulitna_geology.zip`) | `SURFBED`, 2/2 | `UNIT`, 20/21 |
| RI 2001-1C (`ri2001_001c_chulitna_surficial.zip`) | `SURFBED`, 2/2 | `UNIT`, 20/21 |

`Qd1` (3 polygons, all `Qd1?`) is the one code left. Neither the codeset, the FGDC nor the 1B/1C reports describe it. It may be on the scanned sheet.

**To apply on the live DB** (not run yet):
1. Find the three dataset ids, e.g. `SELECT id, title FROM dataset WHERE publisher ILIKE '%Alaska Division%' AND (title ILIKE '%Chulitna%' OR title ILIKE '%Sagavanirktok B-1%')`. Check that each row is the surficial map.
2. `ingest_features.py --reingest --dataset-id <ids>`. This replaces the `SURFBED` rows with the codeset's `lookup_table` rows and `UNIT`'s `fgdc_metadata` rows. It sets `unit_column = 'UNIT'` again, and keeps the `pdf_text` rows.
3. `harmonize_units.py run --dataset-id <ids>`.
4. `unit_coverage.py --dataset <id> --unmatched`. Expect 20/21 (only `Qd1`) for RI 2001-1B and 1C.
5. `triage_status.py rollup --publisher '%Alaska Division%'`.

## MP 29: the plate 2-1B box legend (2026-11-21)

MP 29's units are described only on **plate 2-1B** (`webpubs/dggs/mp/oversized/mp029_sh002.pdf`, "Structural sections and rock unit descriptions"). It is a 150-dpi JPEG scan (5153×3414 px, no text layer). Five columns of coloured boxes each sit beside a `NAME- description` paragraph:
- `Qu`, SLOPE COLLUVIUM, UNDIFFERENTIATED;
- `€p€gr`, GREEN SHALE;
- `p€fg`, GRAPHITIC SCHIST;
- …

Other sources don't help:
- Plate 2-1A has only a correlation chart, and refers to 2-1B for descriptions.
- The report chapters (`mp029.pdf`, 737 pages, Acrobat Paper Capture text) describe units in prose, mostly without codes.
- Neither GeMS package has a DMU, and their layer files and `.mxd` carry no unit names.

The legend has about 35 entries for the 36 GIS codes:
- `pCsg1` and `pCsg2` share one `p€sg` box.
- The `Ovc` box (CHERT) is hatched.
- `CpCc` (CHLORITIC GRAYWACKE) and `CpCssg` sit packed between other boxes.

Why the existing readers get nothing:
- **`extract_pdf_dmu.py`:** full-page OCR reads the paragraphs well. The box labels come out garbled or missing, so no entry gets a code.
- **`vgs_legend.py` (raster box legends):** it finds 15 of the boxes. Two changes raise that to 31 of 35:
  - on a navy fill, let an open box run continue through rows that are mostly label;
  - on a scanned page, use a wider paper margin, because the paper between stacked boxes reads 233–243 against a page level of 255.
- **The labels are the blocker.** They are about 10 px tall, printed dark on dark navy, brown or orange fills. Tesseract reads 7–13 of the 31 found boxes' labels within the code matcher's allowance, depending on the binarisation. Assigning codes from that would give some units another unit's text, so the changes were not kept.

**What closed it: DDS 24's DMU rows.** DDS 24 holds this map as "Steese White Mountains" and describes its 36 codes. Since the split leaves that map to MP 29's record, it now lends MP 29's dataset the rows; see "Lent DMU rows" above. The rows' names agree with the plate's legend (`CpCgr` Green shale, `CpCc` Chloritic graywacke).

Applied on the live DB on 2026-12-07 (#295):
1. `ingest_features.py --reingest --dataset-id cb149e84-6a4c-4517-9f58-02e7fcb0ea65` (DDS 24). Its `last_error` ends with `DMU rows lent to records with undescribed codes: Steese White Mountains (NGMDB 53077): 36`. No other record was lent any rows. Each of the 36 rows has `lent_by` and `map` (`product_id={3CA9B515-AEE3-497F-B7F4-1AF7F39361E6}`) in its `source_locator`.
2. `harmonize_units.py run --dataset-id` for MP 29 (`c713bb88-29cb-4379-8b58-460d9f00f314`) and each of DDS 24's 46 maps, whose rows the re-ingest rewrote.
3. `unit_coverage.py --dataset c713bb88-29cb-4379-8b58-460d9f00f314 --unmatched`: 36/36 matched and described.
4. A re-ingest gives the rewritten rows new ids. That clears the canonical picks that pointed at them (125 groups) and drops borrows of them, so `group_units.py`, `canonical_units.py` and `borrow_descriptions.py` were rerun with `run --publisher 'Alaska Division of Geological & Geophysical Surveys'`. MP 29 joined one group. Seam matching reads only geometry, so it was not rerun.
5. `triage_status.py rollup --publisher '%Alaska Division%'`, then the tiles were rebuilt.

What would read the plate itself (no longer needed for coverage):
- **A reader that can see the labels.** For example, the `--llm` path with the box crops as images and the 36 codes, keeping the OCR paragraphs as the stored text. The text-only `--llm` path may match some entries by name and order; its inferred codes would land in the review queue.
- **Or a checked code → entry key for this one sheet.** `description_source` allows `manual`, but nothing loads `map_unit` rows from a curated file yet.
