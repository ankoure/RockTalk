# Source: USGS publications (issue #14)

258 NGMDB records (`ngmdb_item.publisher = 'U.S. Geological Survey'`), 288 links. Probed 2026-11-19 against the live DB and the live sites. The resolver is `UsgsPubsResolver` (`rocktalk/rocktalk/resolvers/usgs_pubs.py`). The first round (PR #67) covered the Pubs Warehouse API, index pages, the download size cap and `.tar.Z`. This round covers what that left.

## Where things stood

| Stage | Records |
|---|---|
| A downloaded file | 219 |
| No NGMDB link (`no_link`) | 23 |
| `unreachable` (really `UsgsPubsNoFiles`, misclassified) | 14 |
| `no_files` | 2 |

Of the 258 datasets, 101 were ingested, 28 failed and 129 were skipped:
- **Failed:** 25 of the 28 were legacy shapefiles without a `.prj` (`missing CRS`).
- **Skipped, 121 with no non-document file:** 82 of these had PDFs only.
- **Skipped, 8 with no readable vector layer.**

70 datasets had unit codes, and 31 of them were at least 90% described.

## Resolution

| Records | What NGMDB links | What happens |
|---|---|---|
| most | `pubs.usgs.gov/publication/<id>`, `doi.org/10.3133/<id>`, series index pages | The API's typed links are merged with the Index Page HTML (PR #67). |
| 68 that had PDFs only | Index pages that list only PDFs | A "Downloads Directory" (`downloads/`, `contents/`; Apache listings, opened two levels deep), `html/catalog.html` / `html/data.html`, or a DS 781 "Data Catalog" page holds the GIS. These sub-pages are followed only when the API and the index pages have no GIS data, and 12 pages at most. |
| 15 California State Waters SIMs/OFRs | Sheets and pamphlet PDFs | Each block's DS 781 data catalog (`ds/781/<Block>/data_catalog_<Block>.html`). Bathymetry, backscatter and the `.mxd.zip` are skipped; `Geology_<Block>.zip` is the map-unit layer. |
| Later State Waters blocks (OFR 2015-1232, 2016-1024/1025/1072, …) | PDFs; a Data Release DOI | The DOI lands on `cmgds.marine.usgs.gov/data/csmp/<Block>/data_catalog_<Block>.html`, which has the same layout and is parsed the same way. |
| 3 State Waters OFRs (2015-1135, -1140, -1211) | `of/2015/<n>/`, a bare listing of sheet PDFs | The record's "Dataset" link is the DS 781 data catalog; it is scraped like an index page. The record has no Pubs Index Page link, so the guessed indexId is confirmed by its sheets sitting in that directory. |
| 1 (`59090`, OF 03-367) | An index page of PDFs and `readme.txt` | The readme names `of367.tar.gz`, which nothing links. With no GIS listed, archive names in a readme are tried next to it (HEAD). |
| 1 (`80461`, OFR 2006-1199) | `of/2006/1199/index.html` | The API files the index page under "Document". A Document link to a series directory now counts as an Index Page. |
| 1 (`18910`, DDS-38) | `pubs.usgs.gov/dds/dds38/` | "This report has been superseded by Data Series 656" → `FollowUrl(…/ds/656/, 'superseded')`. |
| 15 of the 23 unlinked | none | `match_usgs_pubs.py` builds the indexId from `ngmdb_item.series` (`MF-2354` → `mf2354`, `I-1420(NG-14)` → `i1420(NG14)`, `OF-98-38` → `ofr9838`) and keeps it only if the titles name the same place. 12 of the 15 have GIS. |

Files skipped everywhere:
- base maps (`/basemaps/`, `*_bases.zip`, `Basemap.zip`, `*TopoBase.zip`)
- bathymetry, backscatter and sidescan rasters
- zipped TIFFs (`*.tif.zip`) and I-1420's `*IMG.zip` page images (up to 71 MB)
- photo appendices
- `.md5` files and ArcMap `.mxd.zip`

Two more rules:
- When a directory offers `X.zip` and `X.tar.gz`, only the zip is kept.
- A loose `.dbf` next to its `.shp` in a listing is dropped. A shapefile can't be downloaded as separate files anyway.

`.met` FGDC metadata is now downloaded. The ingester reads CRSs from it.

## Records that end without a file, and why

| Records | Status | Why |
|---|---|---|
| 9: OFR 96-370 to 96-381 (Oklahoma 1:250k digital geology, `40012`–`40023` except 3) | `dead_link` | The Pubs record's only Index Page is `ok.water.usgs.gov/gis/geology/`, which now redirects to the Oklahoma-Texas Water Science Center home page. The three that survive (`96-376`, `96-379`, `96-380`) have a zip on Pubs. |
| 8 data releases (`111596`, `116182`, `117109`, `118645`, `118876`, `118893`–`118895`), plus `64` (I-1125) and `4107` (MF-882) | `blocked` (hand-recorded in `triage_manual.csv`) | NGMDB hosts these GeMS databases itself. Their 10.5066 DOIs resolve to the NGMDB fact page. The only download is the fact page's "GIS data" button, which opens `gems_download_form.pl` behind a Cloudflare Turnstile challenge, so it isn't fetched automatically. `64` and `116182` are the same database (`aid=2425`). |
| `98784` DS 781 | `no_files` | DS 781 is the series-wide data catalog. Its index page lists 21 per-block catalogs, each the data of its own SIM/OFR (and NGMDB record). A page with more than 3 data catalogs isn't opened. |
| `34514` OFR 99-175, `8973` I-1113 | `no_files` | The Pubs record lists only the NGMDB fact page and a legacy ScienceBase mirror item (404). No copy found. |
| `62512` | `no_files` | It links the `usgs.gov` "Science Explorer: Geology" topic page. |

That leaves 23 records without a file: 9 + 10 + 4. Once the runbook below has run, 235 of 258 (91%) have one:
- the 219 that already had one;
- 12 of the 15 matched unlinked records;
- OFR 2006-1199, 2008-1366 and 2009-1150;
- DDS-38, which reaches DS 656.

`118545` (DR-1210, the national compilation) counts as downloaded through its metadata zip. Its 10.7 GB database is `deferred_large`, and its four FeatureServers are `out_of_scope`.

## Ingest

Most of the failures were CRS failures. The CRS is stated, just not where the ingester looked (`recover_crs`, in order):

1. the layer's `.shp.xml`;
2. the archive's XML metadata;
3. **new:** the archive's `.e00` exports and binary coverages, when they agree. ArcInfo wrote their PRJ (SIM 2836: `elgeolt.e00` next to `elgeoltp.shp`);
4. FGDC metadata in the archive, **and now** the metadata files the publication lists separately (`winmet.txt`, `geol_meta.txt`, `*.met`). `process_one` fetches the dataset's small `.txt`/`.met`/`.xml`/`.fgd` refs.

`fgdc_crs.crs_from_fgdc_params` builds the CRS from the projection parameters themselves, for the custom projections these maps use:
- Albers 29.5/45.5/−96/23 for the I-1420 sheets;
- Lambert Conformal Conic (I-1420 NM-14; Washington North in survey feet, Kitsap);
- Transverse Mercator off the UTM grid (SIM 2836 at −89.8125, SIM 2843 at −108).

It needs every parameter and a datum (or Clarke 1866 / GRS 80 ellipsoid), else it gives no answer. A projected CRS recovered for coordinates that look like degrees is refused.

Two more fallbacks:
- the `.prj` of another shapefile in the same directory (I-1420 NK-13);
- the publication's other archives: `chesGIS.zip`'s `.e00` exports next to `chesAV.zip`, or the original tarball next to NGMDB's shapefile repackaging.

Local check of every failed USGS dataset (2026-11-19), with each dataset's downloaded files passed to `ingest_features.py --local`:

| NGMDB | Map | CRS now recovered from | Bbox (lon/lat) |
|---|---|---|---|
| 9215–9229 (11 sheets) | I-1420 Quaternary Atlas, 4°×6° | FGDC Albers (`chicago.txt`, …); NK-13 from `geo_lin_arc.prj` | exactly the sheet, e.g. NK-16 −90…−84 × 40…44 |
| 26852 | I-1420 NM-14 (Winnipeg) | `.e00` / `winmet.txt` LCC, NAD27 | −102…−96 × 48…52 |
| 25863 | OF 99-548 | coverage PRJ, NAD27 / Idaho West | Coeur d'Alene area |
| 34086 | OF 00-224 | stand-alone `geol_meta.txt`, UTM 17 NAD83 | 7.5′ quad at −81.25, 40 |
| 34831, 36784 | MF-2359, MF-2331 | FGDC Polyconic, NAD27 | 7.5′ quads in western Colorado |
| 34849 | OF 99-130 | FGDC Lambert (California zone), NAD27 | 7.5′ quad at −119.1, 34.6 |
| 68342–68346 | SIM 2836, 2837, 2838, … (Shelby County, TN, 7.5′ quads) | `.e00` PRJ / `.met` Transverse Mercator at each quad's meridian | the 7.5′ quads near −89.9, 35.1 |
| 69977 | SIM 2843 | `sim2843.met` TM −108, NAD27 | −114…−102 × 46.9…50 |
| 86948 | Kitsap County | `kitsap_metadata.txt` LCC, survey feet | −123.1…−122.5 × 47.3…48.0 |
| 16670 | OF 94-231 Santa Clara County | sibling `pal_utm_arc.prj` | one 7.5′ quad: NGMDB's zip has one shapefile per quad, and a dataset takes one layer |
| 22975 | OF 97-93 | still refused: GRASS metadata says "UTM, Zone 11" with no datum | |
| 114769 | OF 91-356B (NGMDB repackaging) | still refused: the projection is only in prose, with no datum | |

Two failures aren't about CRS, and they remain:
- `86688`: a ring that isn't closed;
- `111593`: an unquoted newline in a CSV sidecar.

PGeo `.mdb` (OFR 2009-1149 `RoanokeRapidsNC.mdb`, OFR 2011-1121) is read via the system `ogr2ogr` (`detect_schema._open_pgeo`). This needs GDAL with PGeo and the mdbtools ODBC driver; both are on the pipeline machine. A `.mdb` downloaded on its own (not inside an archive) is now inventoried too.

### Schema family `usgs_qga` (Quaternary Geologic Atlas, I-1420)

23 datasets are I-1420 4°×6° sheets. Each has a `geopoly` / `geo_netpoly` / `geo_net_poly` layer (or the `geo_net` coverage's PAL) carrying:
- `GEOCODE`, the unit code;
- `MAPUNITS` or `MAP_UNITS`, the legend label ("Loamy till", "CAROLINA BAY--Shallow, oval …");
- `AGE`.

The family sets `unit_column = GEOCODE` and writes one `attribute` map_unit per code, with the label as its name. The label isn't counted as a description: the descriptions are in each sheet's text-only PDF, which the PDF step reads (it can anchor on the names). One sheet (Winnipeg, NM-14) has its codes in `NAME`, not `GEOCODE`.

### Schema family `usgs_gmna` (Geologic Map of North America, DS 424)

`86688` has a `Geologic_units` layer with `UNIT_ABBREV` (`UNIT_ABBRE` in the shapefile): 881 symbols such as `uKvm` (Upper Cretaceous mafic volcanics), with `*` for uncertain units. A symbol stands for its age and lithology, which are the polygon attributes:
- `LITHOLOGY` is the name;
- `MIN_AGE` and `MAX_AGE` are the age;
- `ROCKTYPE` and `LITHOLOGY` are the geomaterial.

The explanation sheet (`gmna_Explanation.pdf`) and `ds424_map_units.pdf` are raster legends with no DMU text, so the rows have no description.

Before the family existed, the sidecar search would have made `MIN_AGE` the unit column. The FGDC metadata enumerates `ROCKTYPE`, `LITHOLOGY`, `MIN_AGE`, `MIN_MAX_RELATE` and the uncertainty flags, but not `UNIT_ABBREV`, and the search picks the column a domain describes best. Now two rules apply (`sidecars.NON_UNIT_COLUMN_RE`, `CLASS_COLUMN_RE`):
- Age ranges and qualifiers (`MIN_AGE`, `PERIOD`, `*_RELATE`, `*_UNCERT`) are never candidate unit columns.
- An FGDC domain of a rock-type or lithology class never picks the unit column.

No live dataset had one of these as its unit column.

Known gaps:
- **Oklahoma OFR 96-376 / 96-379 / 96-380:** the polygons are in `GEOLOGY.GZ`, gzipped DLG-3 (Digital Line Graph). GDAL has no reader for it, and a parser for three 1:250k sheets wasn't written.
- **DS 656** (`96638`, and `18910` via "superseded"): `USGS_DS_656.gdb` stores every feature class compressed (`.gdbtable.sdc`, ESRI's own format; GDAL 3.8 says "format is unhandled"). DS 656 is the only copy: DDS-38 now points to it, and its ScienceBase item has no files. Reading it needs ArcGIS's "Uncompress File Geodatabase Data".
- **OF 2006-1260-G** (`94647`, Heath-Northfield): `GIS/shapes/` is a listing of loose shapefile parts (`.shp`, `.shx`, `.dbf`, `.prj`) with no zip. The pipeline downloads and expands each file on its own, so the parts never meet in one directory. This is the only dataset like it.
- **OF 98-38** (`34894`, Puerto Rico): 16 of its 37 `.e00` files are compressed (`EXP  1`), and AVCE00 skips them with a warning. The geology (`central`, `east`, `west`) is uncompressed, but the legend (`leggeol`) and the colour and terrane lookup tables are among the compressed ones. The dataset takes `central.e00` (4,263 polygons, 106 `FMATN` codes).
- **`114769`:** NGMDB's own conversion of OF-91-356B. The projection is only in prose ("Lambert Conformal Conic … standard parallels at 40°40' and 43°20'") with no datum, so it isn't guessed.

## Descriptions

Legacy USGS databases carry a unit code (`PTYPE`, `MAP_UNIT`, …), and the description of map units (DMU) is in a pamphlet or text-only PDF (archetype B). `extract_pdf_dmu.py --needs-descriptions --publisher "U.S. Geological Survey"` runs #6's extractor over every ingested dataset that has unit codes, has no PDF rows yet, and has under 90% of its codes described.

## Live run (2026-11-19)

Run against the live DB with the runbook below, scoped to USGS with `--publisher`.

| | Before | After |
|---|---|---|
| Records with a downloaded file | 219 / 258 (84.9%) | **235 / 258 (91.1%)** |
| Records with no file but an explicit status | 39 (14 of them misclassified `unreachable`) | 23 (`blocked` 10, `dead_link` 9, `no_files` 4) |
| Datasets ingested | 101 | **202** (failed 28 → 5) |
| Datasets with unit codes | 83 | 180 |
| Unit codes joined to a map_unit | 2,827 / 5,263 | 5,854 / 8,516 (69%) |
| Unit codes with a description | 1,618 | 4,667 (55%) |
| Datasets with ≥ 90% of codes joined | 45 | 115 (64%) |
| Datasets with ≥ 90% of codes described | 33 | **93 (52%)** |

Other things the run did:
- resolved 2,285 candidate files and downloaded about 880 new ones;
- skipped 112 base-map rasters;
- the PDF step wrote 2,215 `pdf_text` rows for 76 datasets; low-confidence rows went to the main checkout's `review/pdf_dmu_queue.csv`.

The record targets are met: every record has a file or a status, and 91% have a file. The description target (≥ 90%) is not met. 87 datasets are still under 90% described:
- **39 got nothing from the PDF step.** It ran with `--no-ocr`, and the older sheets are scans. Next: `uv run --group ocr python rocktalk/descriptions/extract_pdf_dmu.py --needs-descriptions --publisher "U.S. Geological Survey" --shard K/N`, one worker per K. Tesseract is installed; the `ocr` group puts the ocrmypdf CLI on PATH. Expect hours: up to 13 sheets per dataset, some over 200 MB.
- **48 are partly described.** Their codes join, but the extractor didn't anchor every entry. These go to review.
- **21 ingested datasets still have no unit column.** 3 are ambiguous (`UNIT` vs `SYMBOL`); the rest use column names no rule knows yet (`GEO`, `LABEL`, `PTYPE24K`, `UNIT_ABBREV`, `Map_Units`). That's for the #114 tagger, not this PR.

## Follow-up (2026-11-20)

Datasets that failed or were skipped in the live run, looked at again:

| NGMDB | What it was | Now |
|---|---|---|
| `86688` DS 424 | failed: a polygon ring that isn't closed | main closes such rings (7057ad6); `usgs_gmna` family, 881 codes, all joined, no descriptions |
| `34894` OF 98-38 | failed: "compressed E00" | ingests on main: the compressed side files are skipped. Unit column `FMATN`, which the tagger doesn't know |
| `111593` | failed: newline in a CSV field | ingests on main: `MapUnitPolys` / `MapUnit`, 49 of 50 codes described |
| `103401` SIM 3334 | ingested with `SOURCE` as its unit column (bibliography rows) | `CLASS`, 147 of 148 codes described by `taunits.csv` |
| `103400` SIM 3344, `110666` SIM 3443 | PDFs only | today's resolver opens `Database_files/` and `database/`. These pages were resolved before PR #118, so they need resolving again |
| `102261`, `102290`, `103728` (OFR 2015-1135, -1140, -1211) | PDFs only | **new:** the API's "Dataset" link is their DS 781 data catalog (see Resolution) |
| `59090` OF 03-367 | PDFs and metadata | **new:** `of367.tar.gz`, named only in `readme.txt` |
| `115708` OF 2023-1076, `118426` SIM 3533 | ScienceBase files `failed` | all 17 failures were HTTP 404 on 2026-11-17; the same URLs return 200 now. They need a retry |
| `98075` OF 2012-1170 | `README.txt` names `shelbyGIS.zip` | the file is gone (404) |
| `119326` SIM 3519, `114652` OF 2023-1014 | only metadata and CSVs | GeMS releases behind the NGMDB Turnstile form |
| `97173` OF 2012-1161 | no polygon layer | sediment-thickness points; correct |

Applied live on 2026-11-20, scoped to these 12 datasets. Steps:
1. `resolve_links.py --rerun-resolver usgs_pubs --url-regex` over the 6 pages.
2. The 17 ScienceBase files reset to `pending`.
3. `download_worker.py --ngmdb-id …`.
4. `ingest_features.py --reingest --dataset-id …`.
5. OF 98-38 tagged `FMATN` and SIM 3344 tagged `LABEL` (tagger auto pass, `--dataset`).
6. `extract_pdf_dmu.py --dataset-id` for OF 98-38.
7. `harmonize_units.py run --dataset-id` for each of the 12.

| NGMDB | Unit column | Codes | Joined | Described |
|---|---|---|---|---|
| `86688` DS 424 (GMNA) | `UNIT_ABBRE` (`usgs_gmna`) | 881 | 881 | 0 (870 with harmonised ages) |
| `34894` OF 98-38 | `FMATN` | 105 | 103 | 103 (`legends.pdf`) |
| `111593` | `MapUnit` | 50 | 50 | 49 |
| `103401` SIM 3334 | `CLASS` | 148 | 147 | 147 |
| `103400` SIM 3344 | `LABEL` | 14 | 12 | 12 |
| `110666` SIM 3443 | `MapUnit` (GeMS) | 118 | 118 | 111 |
| `102261` / `102290` / `103728` State Waters | `MapUnitAbb` / `Type` / `MapUnitAbb` | 10 / 9 / 9 | all | all |
| `59090` OF 03-367 | `CLASS` | 130 | 130 | 130 |
| `115708` OF 2023-1076, `118426` SIM 3533 | `MapUnit` (GeMS) | 22, 21 | all | all |

USGS as a whole:

| | Before | After |
|---|---|---|
| Datasets ingested / failed / skipped | 201 / 5 / 52 | 212 / 2 / 44 |
| Datasets with unit codes | 195 | 206 |
| ≥ 90% of codes joined | 128 | 138 |
| ≥ 90% of codes described | 104 (53%) | 113 (55%) |

The 2 left failed are `22975` and `114769`, whose CRS is refused on purpose.

Resolution changes:
- **Data catalog links in the API.** A record's "Dataset" link to a USGS data catalog page (`data_catalog_*.html`) is scraped like an index page. When a guessed indexId's record has no Pubs Index Page link, it still counts if the record's own files are in the guessed directory.
- **Archives named in a readme.** When nothing listed is GIS, bare archive names (`.zip`, `.tar.gz`, `.e00`, `.mdb`, ...) in up to 3 readmes are tried next to the readme with a HEAD, 6 probes at most.
- **Directory links of file types.** SIM 3443 has no Index Page link. Its GIS is under the API's "Database" link, `sim/3443/database`, a directory listing. A link of any kept type to a series directory is now scraped like an index page, as a "Document" link already was.

## Description round (2026-12-09)

State of the live DB before this round: 224 datasets ingested, 218 with unit codes, 150 at least 90% joined and **126 at least 90% described (58%)**. The round was applied live on 2026-12-09; the results are at the end of this section.

Why the other 92 are under 90%, from a dry run of the PDF step over 76 of them (`extract_pdf_dmu.py --dataset-id … --dry-run --no-ocr`):

- **The PDF step never ran on their unit column.** The #114 tagger gave many datasets a unit column after the 2026-11-19 run, and `--needs-descriptions` leaves out any dataset that already has PDF rows. Run again, the extractor reads them: MF-2359 Clifton 19 of 19, MF-2347 Denver 41 of 41, MF-2388 Pueblo 55 of 55, I-2789 184 of 186, OF 2013-1007 36 of 36. On the extractor's own count, 24 of the 76 reach 90% this way. The count leaves out composite labels (`Qay/Qam`) that the coverage metric joins through their parts, so the real number is somewhat higher.
- **Nine I-1420 sheets missed the `usgs_qga` family** (fixed, below).
- **Age symbols in Universal-PiVariant** (fixed, below).
- **Water and other non-units.** `w`, `wl`, `water`, `H2O`, `Lake`, `River`, `Open_water`, `gravelpit`, `Sinkhole`, `Unmapped` are codes on the polygons with no description anywhere. On a small map one of them is enough to miss 90% (8 of 9 codes). The metric (#7) counts them; that is left as it is here.
- **Scans.** 6 of the 76 have only scanned sheets (`needs_ocr`): OF 99-174 Yellowstone, I-856-H Denver, SIM 2817-B Ikpikpuk River, OF 98-480 Castle Mountain, I-1420 NJ-17 and OF 2014-1065. They need the OCR pass.

Changes:

- **`usgs_qga`.** The family now takes a layer named `geo_net_polygon`, and reads the legend label from `MAPUNIT`, `MAP_UNIT` or `UNIT` as well as `MAPUNITS` / `MAP_UNITS`. Louisville (NJ-16), Hatteras (NI-18), Blue Ridge (NJ-17), Dakotas (NL-14), Wichita (NJ-14), Lake of the Woods (NM-15), Lake Nipigon (NM-16) and Regina (NM-13) were ingested without it, five of them with the label as their unit column. `n/a` now reads as no value (Regina's water polygons). Local check of Louisville: 80 `GEOCODE` codes, all joined, and its `textonly.pdf` describes 69 of them (it was 1 of 57 labels).
- **Universal-PiVariant.** USGS sheets and pamphlets of the 1990s and 2000s set age symbols in this font, and each PDF's subset numbers its glyphs anew: the Cambrian symbol is `\x02` on the SIM 2957 sheet, `e` in its pamphlet and `\x01` on I-2755; `a` is the Proterozoic symbol on OF 99-130. With feature codes to check against, `learn_pi_glyphs` reads a glyph as the age prefix that makes GIS codes of the labels after it (two different labels, or the only one, and more than any other prefix). Dry run: SIM 2957 Oasis Valley 89 → 104 of 108, MF-2381-A Death Valley 83 → 97 of 111.
- **Margin codes at one tab stop.** A pamphlet sets its codes at 72 pt and its heads at 144 pt, so `DSd` ends 6 font sizes from its head and `Ou` a little more. Past 6 sizes the code was not taken as the head's, and the entry above (opened by its own code) took every unit below it on the page. A code alone on a head row's baseline, up to 10 sizes away, is now that head's. I-2755 Yucca Mountain: 51 → 58 of 63; the 5 left are composites. One unit is lost by it: `Qvra2` on SIM 3317, a head with no text of its own that used to share `Qvra1`'s.

Still open after this round:

- **Winnipeg (NM-14)** keeps `GEOCODE` as its unit column, where every polygon says "map unit"; its codes are in `NAME`.
- **Two-layer databases.** OF 02-437 Frederick and OF 01-227 Washington DC have a `BEDROCK` and a `SURFICIAL` coverage. The dataset takes `SURFICIAL`; the pamphlet read for it describes the bedrock.
- **No description source found:** DS 551 (no PDF), DS 424 (raster legend), OF 2015-1175 Joshua Tree (174 codes, a one-page data table), SIM 3036 Noatak (the unit column holds unit names).

Applied live on 2026-12-09, to the 92 USGS datasets under 90% described (the steps below, without the OCR one):

| | Before | After |
|---|---|---|
| Datasets with ≥ 90% of codes joined | 150 | 181 (83%) |
| Datasets with ≥ 90% of codes described | 126 (58%) | **154 (71%)** |
| Unit codes joined to a map_unit | 8,734 / 11,450 | 10,179 / 11,533 |
| Unit codes with a description | 6,943 (61%) | 8,826 (77%) |

- The 8 I-1420 sheets were re-ingested as `usgs_qga`, with `GEOCODE` as their unit column.
- The PDF step read 80 of the 92 datasets and wrote 2,845 rows (246 older PDF rows replaced); 142 low-confidence rows went to `review/pdf_dmu_queue_usgs_2026-12-09.csv` in the main checkout. 7 need OCR, 4 gave no units and DS 551 has no document.
- 28 datasets moved over 90%. Of the 64 still under, 32 are between 80% and 90%; most of those are short by water or other non-unit codes, or by composites.
- Three datasets lost one or two described codes (OF 2013-1007 27 → 26 of 36, I-1420 NK-16 42 → 41 of 47, NK-15 36 → 34 of 46). OF 2013-1007 had two `pdf_ocr` rows, which a `--no-ocr` re-run replaces; the other two were not looked into.
- `harmonize_units.py run` (rules only) ran on all 92; its review rows are in `review/harmonize_queue_usgs_2026-12-09.csv`.

The steps (USGS only):

```
# the 8 I-1420 sheets, by dataset id, then every USGS dataset under 90% described
uv run python rocktalk/ingest/ingest_features.py --reingest --dataset-id <ids>
uv run python rocktalk/descriptions/extract_pdf_dmu.py --dataset-id <under-90% ids> --no-ocr
uv run --group ocr python rocktalk/descriptions/extract_pdf_dmu.py --dataset-id <needs_ocr ids>
uv run python rocktalk/units/harmonize_units.py run --dataset-id <ids>
```

`--needs-descriptions` skips datasets that already have PDF rows, so the ids are passed with `--dataset-id`.

## Runbook (USGS only; other sources' queues are left alone)

Run from the repo root, with `.env` set:

```
uv run python rocktalk/links/match_usgs_pubs.py                     # 15 seed -> Pubs links
uv run python rocktalk/links/resolve_links.py                        # the new links
uv run python rocktalk/links/resolve_links.py --rerun-resolver usgs_pubs   # 229 pages again; adds files
uv run python rocktalk/ingest/download_worker.py --publisher "U.S. Geological Survey"
uv run python rocktalk/links/triage_status.py load-manual && uv run python rocktalk/links/triage_status.py rollup
# re-ingest USGS datasets that were skipped or failed (and any that gained files):
psql "$CONNECTION_STRING" -c "UPDATE dataset SET status='pending', attempts=0
  WHERE publisher='U.S. Geological Survey' AND status IN ('skipped','failed')"
uv run python rocktalk/ingest/ingest_features.py --publisher "U.S. Geological Survey"
# unit columns: the #114 tagger (its auto pass was applied to USGS datasets only)
uv run --group ocr python rocktalk/descriptions/extract_pdf_dmu.py --needs-descriptions \
    --publisher "U.S. Geological Survey" [--shard K/N] [--no-ocr]
```
