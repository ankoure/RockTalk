# Source: California Geological Survey (issue #18)

121 NGMDB records. Probed 2026-11-17 (catalog pages, fixtures in `tests/fixtures/cgs/`) and 2026-11-19 (file-request service, GIS data, live DB).

## How each record resolves

| Records | What the record links | Resolution | Status |
|---|---|---|---|
| 21 | a generic CGS page (`cgs/publications`, `rgm/preliminary`, `rgm/maps`, …) | `cgs_catalog` matches the record to its catalog entry and downloads the entry's files | downloaded |
| 91 | a generic CGS page | `cgs_catalog` matches it, but CGS serves the entry's files only as email requests (below) | `login_required` |
| 4 | a PGM PDF (Castle Peaks; Hedges, Ogilby and Picacho Peak are dead links) | `cgs_document`; the dead ones are relocated through the catalog | downloaded |
| 1 | the MS-68 PDF | `direct_file` | downloaded |
| 3 | their own publication page (SR 217, GDM-9 Sierra Nevada, PSGM 25-01 SSJB) | `generic_html`, plus a curated link for SR 217's geodatabase | downloaded |
| 1 | `maps.conservation.ca.gov/cgs/informationwarehouse/mlc/` (MLC OFR 85-15) | Azure WAF JS challenge, HTTP 403 | `blocked` |

The 112 catalog-linked records are all matched (`catalog_match.status = 'matched'`). Matching is by series number, then by quad name and scale (see `rocktalk/rocktalk/resolvers/cgs.py`).

### The file-request gate

Most preliminary geologic maps link `https://filerequest.conservation.ca.gov/?q=<file>`. That is a search form over CGS's file store. Its "Request Files" step (`/RequestFiles?files=<id>`) asks for a name and an email address, then mails the file ("must be emailed until it is updated to ADA standards"). This applies to zips as well as PDFs: `dana_point.zip` and `rgm_001_monterey_2002_100k_gis_v1.zip` show the same form.

The resolver records each such file as a `skipped` filereference whose reason starts with `login_required:`, and the rollup turns that into the record's status. Two records are on no catalog page, only in the file-request index, so `FILE_REQUEST_ONLY` lists them by hand:

- **MS-70** Daggett and Minneola (`119868`, which links the CGS home page).
- **PGM-21-04**, the east half of the Oakdale 30' x 60' sheet (`111838`). NGMDB's own title says it is superseded by PGM-22-09, which is a direct download.

**Possible follow-up (manual):** one request can name several files (`/RequestFiles?files=60762,75767,...`). The index also holds zips named after quads, for example `dana_point.zip` (under 1 MB) and `yountville_v1.zip`, `yountville_iv2.zip`. These may be the 24k "digital database" GIS behind the PGM records. Requesting them means sending a real email address to CGS, so it is the user's call.

### What is not online

- **No GIS for any 24k PGM** outside the email gate. The DOC ArcGIS server (`gis.conservation.ca.gov/server/rest/services/CGS`) and the DOC ArcGIS Online org have no per-quad geology.
- **The CGS data list** (`maps.conservation.ca.gov/cgs/#datalist`, data in `/js/datasets.js`) sits behind an Azure WAF JS challenge that refuses non-browser clients. It is not used as a catalog. Its only GIS link that the catalog pages lack is the GMC zip, which is added as a curated link (below). The zip itself is on `www.conservation.ca.gov`, which has no WAF.

## Curated links (`rocktalk/links/curated_links/california_cgs.csv`)

| NGMDB | File | Why |
|---|---|---|
| 96750 GDM-2 Geologic Map of California | `Geologic-Data-Maps/GDM_002_GMC_750k_v2_GIS.zip` (42 MB) | `cgs/publications/gmc` links only the map and pamphlet PDFs |
| 115626 SR 217 Quaternary surficial deposits | DOC portal item `620cf23f53ac450799faee98b1162df8` `/data` → `socal_Q_surficial_deposits_compressed.zip` (982 MB) | the SR 217 page links the item page, which `generic_html` skips. The record only got the alluvial-fan side plates (4 codes) |

Both resolve through the existing chain (`direct_file`, and the content-type sniffer for the portal `/data` URL). The portal answers `Range: bytes=0-0` with HTTP 416 but serves other ranges. This only matters to `remote_zip`, and the file is under `MAX_DOWNLOAD_BYTES`.

## Geometry: schema family `cgs_geo_poly`

Every CGS GIS archive has `<area>_geo_poly` (`PTYPE` = unit code) next to `geo_arc`, `str_point`, `lsl_arc` and so on. RGM 1–4 and GMC ship the Description of Map Units as `*_Description_of_Map_Units.xls` or `*_DMU_Table.xls` (`PTYPE`, `NAME`, `AGE`, `DESCRIPTION`), which the sidecar reader (#5) picks up. SR 217's `geo_poly` carries `ptype` and `name` itself, plus `source_ptype`, `source_name`, `source_age` and `source_quad` from each source map (kept in `attrs`).

The family names `PTYPE` as the unit column. Without it, RGM-2 Oceanside got no units: its `PTYPE` holds offshore labels such as `area of acoustic anomaly, offshore` (over 32 characters), so sidecar matching dropped the column.

Live DB on 2026-12-05 (`feature_unit_match`), by unit code:

| NGMDB | Dataset | Polygons | Codes | Matched | Described |
|---|---|---|---|---|---|
| 63084 | RGM-1 Monterey | 7,794 | 142 | 100% | 97% |
| 82679 | RGM-2 Oceanside | 4,903 | 152 | 100% | 84%, and 92% once the unit ranges are refreshed (below) |
| 84173 | RGM-3 San Diego | 2,769 | 75 | 100% | 92% |
| 71051 | RGM-4 Lake Tahoe basin | 4,634 | 160 | 100% | 100% |
| 96750 | GDM-2 Geologic Map of California, 1:750k | 13,923 | 68 | 100% | 97% |
| 115626 | SR 217 southern California Quaternary surficial deposits | 129,420 | 41 | 100% | 0% (names only; the legend is email-only) |
| 119451 | GDM-9 Sierra Nevada (GeMS) | 6,221 | 266 | 100% | 97% |
| 119452 | PSGM 25-01 SSJB (GeMS) | 1,956 | 75 | 100% | 100% |

**Unit ranges.** Oceanside labels 15 codes as a run of numbered units: `Qop2-4`, `Qvop10-13`. Its DMU describes `Qop2`, `Qop3` and `Qop4` one by one. `parse_unit_code` now lists every unit of such a range as a component, so the range takes the first described unit's text. 13 of the 15 gain a description this way (2 already borrowed one across a sheet seam). The rule also describes 3 codes outside CGS: `Qat2-3` and `Qat3-4` on UGS Ogden, and `Qa3-4?` on Colorado GS Fort Garland SW.

Oceanside's 12 other undescribed codes are not units: `water`, `QTso and fault zone`, and ten offshore features (`slump, offshore`). SR 217's metadata (`metadata_geo_poly.zip`) defines the `name` column as "geologic unit description" and has no longer text. Its descriptions are in the report and Plate 2, which CGS sends by email only.

The 21 PDF-only records (19 PGM maps, RGM-5 Stockton, MS-68) have no geometry to join to.

## Applying to the live DB

Steps 1 to 5 are done: on 2026-12-05 the live DB had 29 records downloaded, 91 `login_required` and 1 `blocked`, and none untriaged. The 21 PDF-only records have `pdf_text` or `pdf_ocr` units. Every CGS `map_unit` row has a `source_locator`.

Every step below writes to the live DB. Scope each one to CGS rows: other sources have pending work in the same tables.

1. `uv run python rocktalk/links/add_curated_links.py` (idempotent).
2. Re-resolve the seven CGS catalog pages. `catalog_match` rows exist for them, so `resolve_links.py` won't pick them up again. Also resolve the two new curated-link pages: for each page, `canonicalize` the URL, then use `_resolve_catalog` for catalog pages or `_outcome_for` + `insert_file_reference` + `record_outcome` for the others.
3. Download the two new pending files (the GMC zip and the SR 217 gdb).
4. Reset RGM 1–4, 96750 and 115626 to `status='pending', attempts=0`, then ingest them.
5. `harmonize_units.py run --dataset-id <id>` for each, then roll up `record_status` for the CGS records only. Expect 29 downloaded, 91 `login_required` and 1 `blocked`.
6. Unit ranges: `unit_coverage.py --refresh --dataset <id>` for Oceanside (`0ce02618-eab6-4313-9258-5d14f75223f4`), and for the five other datasets with range codes (ids start `a10c6183`, `db070f49`, `9a0cfb6a`, `219f2e3a`, `f1240f95`). It rewrites their `feature_unit_codes.components`. **Not run yet.**
7. Rebuild the unit groups (#220, `docs/unit_groups.md`): `group_units.py run --publisher 'California Geological Survey'`, then `canonical_units.py run --publisher 'California Geological Survey'` (#221).
