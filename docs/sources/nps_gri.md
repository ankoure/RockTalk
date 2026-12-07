# NPS Geologic Resources Inventory (irma.nps.gov): 9 records (#41)

Publisher: National Park Service Geologic Resources Inventory. Probed on 2026-11-17; database state and the Craters of the Moon replacement checked on 2026-12-05. Craters of the Moon was run on the live DB on 2026-12-07 (#290, closed). DINO's hand transcription is #318.

## Summary

**Archetype B.** NGMDB links each GRI digital map as an IRMA DataStore profile page. `NpsDataStoreResolver` goes through the public REST API, follows `mostRecentVersion`, and keeps one GIS package, the map document (`*_geology.pdf`) and the GIS readme. The gdb's `<park>unit` table names every unit and gives its age and lithology but has no description column; the text is in the map document, which bookmarks each unit.

Live DB, 2026-12-07:

| Outcome | Records |
|---|---|
| Downloaded and ingested (`nps_gri`) | **9 / 9**. CRMO (103828) through `curated_links/nps_gri.csv` |
| Feature codes with a `map_unit` row | 563 / 568 (99.1%) |
| Feature codes with a description | **535 / 568** (94.2%); 8 of 9 datasets at ≥90% |
| `map_unit` rows without `description_source` or `source_locator` | 0 of 1,505 (535 `pdf_text`, 970 `lookup_table`) |

## Coverage (`feature_unit_match`, 2026-12-07)

| Park (linked ref → newest) | Codes | Matched | Described |
|---|---|---|---|
| CRMO (1045906, deleted → curated 2313650) | 96 | 96 | 96 (100%) |
| FOBO (2164840) | 47 | 47 | 47 (100%) |
| COLM (1047631) | 33 | 32 | 32 (97.0%) |
| GSAM / GRSA (1043023) | 58 | 56 | 56 (96.5%) |
| BLCA-CURE (1038963) | 182 | 181 | 175 (96.2%) |
| LISP (1038970) | 19 | 19 | 18 (94.7%) |
| MCMO (1038971) | 27 | 27 | 25 (92.6%) |
| FLFO (1038954) | 11 | 11 | 10 (90.9%) |
| DINO (1038936 → 2302704) | 95 | 94 | **76 (80.0%)** |

The misses are water, unmapped area and fault zone; units whose only text is "No (additional) description provided" or "Shown only in cross section"; and BLCA-CURE's `Tfpg`, whose text GRI files under `Tfg`.

### DINO is under 90%

19 of DINO's 95 feature codes have no description, and the document has none to give as text. One is `water`. The other 18 come from the Mellen Hill Quadrangle source map (`Kc`, `Kmvu`, `Tw`, `Tgp`, ...). Under each, the document says only "No additional description provided. Unit present on source map: Mellen Hill Quadrangle." The extractor rightly writes no row for that placeholder.

The Mellen Hill descriptions do exist in the document, but only inside a scanned figure: the "Generalized Columnar Section" on PDF page 157. Its numbered paragraphs (1 to 14) cover terrace gravels, the Green River Formation members, the Wasatch Formation and its tongue, the Mesaverde Group units, the Buck Tongue and the Castlegate Sandstone. Each number sits beside a column of unit names, with no GRI code anywhere on the figure. Reading it means OCR plus a number → name → `GLG_SYM` join that no other source needs. Nothing reads it today. Transcribing them as `manual` rows would describe 13 or 14 of the 18 and take DINO to about 89 / 95 (94%). `Qaf`, `Kcb` and `Kcs` are not on the figure.

**Decision (2026-12-07):** the figure will be transcribed by hand, in #318. That issue also covers where the transcription is kept and the loader for `manual` rows, which nothing writes yet.

## Links and files

- **Profile pages:** `irma.nps.gov/DataStore/Reference/Profile/<id>`. The page is a JS app; the resolver uses `irmaservices.nps.gov/datastore/v7/rest` (`ReferenceCodeSearch?q=<id>`, then `Reference/<id>/DigitalFiles`). The v4 path is a 404.
- **Files kept per reference (3):** `*_gdb_pro.zip` (else `_gdb`, `_gpkg`, `_shp`), `*_geology.pdf`, `*_gis_readme.pdf`. 27 `filereference` rows for the 9 records, all downloaded (2026-12-07).
- **LISP's readme:** `lisp_geology_gis_readme.pdf` (`DownloadFile/686600`) first failed with a 504. It was retried on 2026-12-07 and downloaded. It is byte-identical to BLCA-CURE's readme, so the worker's checksum dedup stores one copy for both.
- **Deleted reference (103828, CRMO):** NGMDB links reference 1045906, "Digital geologic-GIS map of portions of Craters of the Moon National Monument and Preserve" (2015, 1:24,000). NPS has removed it: the profile page is a 404, `ReferenceCodeSearch` returns `[]` and `DigitalFiles` a 403, so nothing points at a successor. DataStore search lists two public CRMO compilations:
  - **2313650** (2025), "Craters of the Moon National Monument Area", the COTM map: **1:24,000**, from the four USGS quadrangle maps. This is the record's map. `curated_links/nps_gri.csv` links it.
  - 2306766 (2024), "… and Vicinity", the CRMO map: 1:100,000, from the USGS SIM maps. A different map; not linked.

  A local dry run on 2313650: `cotm_geology.gdb` is detected as `nps_gri` (`cotmglg`, 829 polygons; `cotmunit`, 108 units), and the outline pass of `extract_pdf_dmu.py` on `crmo_geology.pdf` describes 108 / 108 units, so all 96 polygon codes.

## Descriptions (#6)

`extract_pdf_dmu.py` reads the map document's outline before anything else: each `CODE - Name (Age)` bookmark gives the code, and the unit's text runs to the next bookmark. No layout inference and no OCR. Each entry is checked against the dataset's `<park>unit` name and age. A document that covers several GRI maps and reuses a code (GRSA's `Qaf`) is resolved by that check.

Rows are `pdf_text` with `source_locator` `{"filereference_id": …, "page": 31, "bbox": […], "match_method": "outline/exact", "verified": true}`. The `<park>unit` rows stay as `lookup_table` (`{"container": "dino_geology.gdb", "table": "dinounit", "row": 31}`); `map_unit_best` (migration 018) takes the described row over them.

## Craters of the Moon on the live DB (2026-12-07)

The commands, as run:

```sh
uv run python rocktalk/links/add_curated_links.py
uv run python rocktalk/links/resolve_links.py --url-regex 'DataStore/Reference/Profile/2313650$'
uv run python rocktalk/ingest/download_worker.py --ngmdb-id 103828
# the dataset was 'skipped' (no files); --reingest claims it without setting it to 'pending'
uv run python rocktalk/ingest/ingest_features.py --reingest --dataset-id e3233db6-faf4-428f-8c6c-c374015ff400
uv run python rocktalk/descriptions/extract_pdf_dmu.py --dataset-id e3233db6-faf4-428f-8c6c-c374015ff400 --llm off --no-ocr
uv run python rocktalk/units/harmonize_units.py run --dataset-id e3233db6-faf4-428f-8c6c-c374015ff400
uv run python rocktalk/units/harmonize_units.py run --dataset-id e3233db6-faf4-428f-8c6c-c374015ff400 --llm --needs-llm --llm-backend claude-code
```

Results:

- **Files.** `resolve_links.py` gave three files through `nps_datastore`: `cotm_geology_gdb_pro.zip`, `crmo_geology.pdf` (56 MB) and `crmo_geology_gis_readme.pdf`. All three downloaded.
- **Ingest.** Family `nps_gri`, `unit_column = 'GLG_SYM'`: `cotmglg` (829 polygons) and `cotmunit` (108 `lookup_table` rows).
- **Descriptions.** The outline pass wrote 96 `pdf_text` rows: 96 / 96 feature codes matched and described.
- **Harmonize.** 33 units went to the LLM pass (claude-code backend). Every described row has a GeoMaterial and an age.
- **Upkeep.** The group upkeep and `borrow_descriptions.py` changed nothing. The triage rollup cleared the record's old `no_files` status.
- **Tiles.** Rebuilt and uploaded at 02:43 UTC.
