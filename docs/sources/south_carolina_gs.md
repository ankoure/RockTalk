# Source: South Carolina Geological Survey (issue #31)

47 NGMDB records, 35 links. Probed 2026-11-17 and 2026-11-19 (PRs #57, #122); re-probed 2026-12-05. GGMS-1's feature layer was run on the live DB on 2026-12-07, which met #31's acceptance; the issue is closed.

## Status on the live DB (2026-12-07)

| Acceptance check | Result |
|---|---|
| Every record reaches a downloaded file or an explicit status | **47 / 47**: 1 downloaded, 30 `paywalled`, 14 `blocked`, 2 `no_link` |
| Vector datasets ingested | 1: GGMS-1, `scgs_general` (dataset `01ef086d-944e-439e-907a-7feeff3e9dbd`) |
| Unit codes with a description | **22 / 22**, all `attribute` rows with a `source_locator` |

| Status | Records | Why |
|---|---|---|
| downloaded | 1 | GGMS-1 (`42956`), the 1:1,000,000 state map: `GGMS1.pdf` |
| `paywalled` | 30 | The record's row in `publications.html` is sold in print only (29), or is out of print and points to a print replacement (OFP-02-04 → OFR-150). 5 of them (GQM-1/2/4/5/23) also have an NGMDB GeMS button |
| `blocked` | 14 | OFR-257..270: the only source is NGMDB's GeMS download, behind a Cloudflare Turnstile form and disallowed by robots.txt |
| `no_link` | 2 | Map Compilations 01 and 02 (`115932`, `115933`): `triage_manual.csv` |

`SCGSPublicationsCatalogResolver` (`rocktalk/rocktalk/resolvers/scgs.py`) matches the 34 records that link `publications.html` to their row by series number; its docstring has the status rules.

## GGMS-1 has vector data (2026-12-05)

NGMDB links only the PDF. SCGS publishes the same map as a public feature layer, which `curated_links/south_carolina_gs.csv` attaches to `42956`:

`https://services.arcgis.com/acgZYxoN5Oj8pDLa/arcgis/rest/services/GeologicRegionsAGOL/FeatureServer/0` ("SC Geologic Map"; ArcGIS item `a89e3a066d134163aa98ebbeedb895b7` "General Geology SC", owner `Geology_scdnr`)

- 22 polygons, compiled "to be used at a scale of 1:1,000,000". Their names are the 18 units of the PDF's Description of Map Units plus four of its shear zones (Brevard, Gold Hill/Silver Hill, Lowndesville, Modoc), drawn as polygons.
- Columns: `Name` is the unit's abbreviation (`ho`, `ghsh`), `Map_Unit` is its name (`Holocene`), and `units_desc` is a description of 121–864 characters. SCGS named the first two the other way round.
- The PDF has unit names only, with no symbols and no descriptions, so `units_desc` is the only description SCGS publishes for these units.
- Schema family `scgs_general` (`detect_schema.py`) reads it: a layer with a `units_desc` column, unit code from `Name`. An offline `ingest_local` run on the exported layer gave 22 features, 22 `attribute` units, 22 / 22 matched and described.

### Runbook (run on the live DB 2026-12-07)

Results of the run:

- **Steps 1–2:** the curated link resolved through `arcgis_rest`. The download worker exported the layer to `arcgis_layer.geojson`: 22 features, 0.3 MB.
- **Step 3:**
  - The four `pdf_text` rows were deleted. A JSON backup, `review/backups/scgs_42956_pdf_text_2026-12-07.json`, is in the running worktree and is not committed: `review/` is gitignored.
  - The dataset was not set to `pending`. Step 4 used `ingest_features.py --reingest --dataset-id 01ef086d-944e-439e-907a-7feeff3e9dbd` instead, which claims a `skipped` row directly, so no other worker can take it.
- **Step 4:** family `scgs_general`, `unit_column = 'Name'`, 22 features, 22 `attribute` units, 22 / 22 codes matched and described.
- **Step 5:**
  - `harmonize_units.py run` used rules, then `--llm --needs-llm --llm-backend claude-code` on the 20 low-confidence units. All 22 units have a GeoMaterial; 15 have no age. 17 are in the review queue.
  - The group upkeep (`group_units.py`, `canonical_units.py`, `borrow_descriptions.py`) changed nothing.
  - The triage rollup was run.
  - The tiles were rebuilt and uploaded 02:43 UTC.

The steps as written:

1. `uv run python rocktalk/links/add_curated_links.py`
2. `uv run python rocktalk/links/resolve_links.py`, then `uv run python rocktalk/ingest/download_worker.py --ngmdb-id 42956`
3. The dataset is `skipped` ("no downloaded non-document filereference"). Re-queue it, and delete its four `pdf_text` rows. They are the PDF's structural-feature labels (`LSZ`, `MZ`, `GH/SH`, `BZ`) read as units, with the legend's names run together as descriptions:
   ```sql
   UPDATE dataset SET status = 'pending', attempts = 0, last_error = NULL
    WHERE source_url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_42956.htm';
   DELETE FROM map_unit mu USING dataset d
    WHERE d.id = mu.dataset_id AND mu.description_source = 'pdf_text'
      AND d.source_url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_42956.htm';
   ```
4. `uv run python rocktalk/ingest/ingest_features.py --ngmdb-id 42956`. Expect family `scgs_general`, `unit_column = 'Name'`, 22 features and 22 described `attribute` units.
5. `harmonize_units.py run --dataset-id <id>`, then rebuild the tiles.

Don't run `extract_pdf_dmu.py` on this dataset afterwards: the legend would be misread the same way.

## What else was checked for vector data (2026-12-05)

Nothing below gives a file for any of the other 46 records.

| Lead | Finding |
|---|---|
| `publications.html` | Byte-identical to the 2026-11-17 fixture. Still ends at OFR-266 |
| `digital-data.html` quad zips (`ftp://ftpdata.dnr.sc.gov/gisdata/glc/<quad>NNglc_{poly,line}.zip`) | These are the quads of many `paywalled` records (Oakwood, Graniteville, Jackson, Fripps Inlet, Dale, Hilton Head, …). The FTP host still refuses connections, and it has no HTTP twin. The page now says the section "is currently obsolete" and to email SCGS for GIS data |
| `digital-data.html` statewide rows (`dnr.sc.gov/GIS/descggmsl.html`, `descgeolrl.html`) | 404. The GIS Clearinghouse (`scdata.dnr.sc.gov:8080`) does not answer |
| `kml.html` (`kml/ACE_Basin.kml`, `CedarCreek.kml`, `I-73_Corridor.kml`) | All three 404 |
| SCGS Open Data Portal (`scgs-scdnr.hub.arcgis.com`) | Three quads as feature services: Fork (OFR-244), Fort Jackson South (GQM-52) and North (OFR-255, with GeMS layers). Their NGMDB records (`113325`, `95421`, `115250`) are not among this project's 2,386. No quad of the 47 is there. Worth a re-check: the page calls it SCGS's new data release site |
| `QuadStatus_24k_2024` / `QuadStatus_RelatedPubs2` (SCGS's publication index) | Lists each quad's publication and NGMDB page. `Hyperlink` is empty or `publications.html`; no file links |
| NGMDB GeMS downloads (19 records) | Unchanged: Turnstile form, `/ngm-bin/` disallowed. A person can download them from the fact pages; the pipeline has no path for hand-downloaded files |

## Open

These are outside #31's acceptance; every record already has a status with its reason.

- The 19 NGMDB-hosted GeMS databases (GQM-1/2/4/5/23, OFR-257..270) are the only quad-scale vector data for this source. Getting them needs either a hand-download path or SCGS's permission and a copy from them (`digital-data.html` names a contact for GIS requests).
- The 2006–2008 quad zips need the same request: SCGS no longer serves them.
