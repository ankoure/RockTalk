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
| RI 2000-1C, RI 2001-1B/1C | 3 | Prose codesets (`KJs: NAME (age) — text`), read by `extract_pdf_dmu.py`. `b`, `bc` and `Qd1` are not in them |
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

Trade-off: MP 29 (`53077`, 0% described) is also in DDS 24, as `product_info` "Steese White Mountains" (citation 731). There, its 36 codes are all described. Under this rule the map stays with MP 29. Borrowing DDS 24's DMU rows for MP 29 would need a cross-record step, which is not built.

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

Below 90%:

| NGMDB | Map | Described | Why |
|---|---|---|---|
| `53077` | MP 29, Lime Peak–Mt. Prindle (36 codes) | 0% | Neither GeMS variant has a DMU table, and the FGDC has no domains. The 116 MB report and the 13 plates are scans, and OCR extraction found no units (#6) |
| — | RI 2001-1B, Geologic map of the Chulitna region | 17/21 | `Qd1` and `bc` are only on the scanned plate (#6); `glacier`/`lake` are not units |
| — | RI 2001-1C, Surficial-geologic map of the Chulitna region | 17/21 | same |
