# Source: long tail A, repositories and direct files (issue #42)

172 NGMDB records from 17 publishers. Probed 2026-11-17. The record list comes from the NGMDB catalog search (the `seed_ngmdb_items.py` query), filtered on the publishers in the issue. Links come from the fact pages. Each distinct link went through `resolve_links.resolve_page()` live (no DB, no downloads).

**Records with at least one file candidate: 112 before this change, 136 after.** The remaining 36 all end in an explicit status (see below).

## New and changed resolvers

| Resolver | Publisher | Records | How it works |
|---|---|---|---|
| `pa_dcnr` | Pennsylvania GS | 14 | `{gis,maps}.dcnr.pa.gov/publications/Default.aspx?id=N` → `a#dload_url` (Laserfiche `elibrary.dcnr.pa.gov/GetDocument?docId=…`) → that page's iframe `PDFProvider.ashx?action=PDFStream&…&nativeExt=zip`. The stream answers a plain GET with `application/zip` and `Content-Disposition`. Map-series items are zips holding a PDF plate and a file geodatabase (Map 23-02.0: 35 MB). Older atlases are zipped PDFs |
| `ojs` | Indiana GWS | 9 | OJS 3 article pages on `scholarworks.iu.edu` (the `10.14434/ijes.*` DOIs register them). Every `a.galley-link` becomes `…/article/download/<article>/<galley>`. The "Geodatabase" and "Open access" galleys 302 to IGS ArcGIS portal items (`…/sharing/rest/content/items/<id>/data`): a file geodatabase zip and a shapefile zip |
| `sniff` (regex fix) | Indiana GWS (DataCORE) | 1 | Hyrax links are `/downloads/<id>?locale=en`. The pattern required the path to end there, so generic_html dropped them |
| `esploro` | Iowa GS | 19 (blocked, see below) | Claims `10.25820` DOIs, looks up the asset id through the doi.org handle API, then reads `/esplorows/rest/research/fullAssetPage/assets/<mmsId>?institution=01IOWA_INST`. Emits `/view/delivery/01IOWA_INST/<repId>/<mid>` per file. That URL 302s to the original file on S3. The JSON's own `downloadURL` would add a cover page to each PDF |
| `GENERIC_URL_PATTERNS` | Pennsylvania GS | 1 | `www.dcnr.pa.gov/Geology/PublicationsAnddata/Pages/default.aspx` is the survey's landing page, so it's now recorded as `needs_catalog_match` |

## Per-publisher status

| Publisher | Records | With files | Notes |
|---|---|---|---|
| North Dakota GS | 20 | 20 | `direct_file` PDFs (map sheets and county bulletins). No GIS offered |
| Delaware GS | 19 | 19 | `generic_html`: map PDF plus a preview image. No GIS on the pages |
| Geological Society of America | 17 | 14 | `generic_html` on `geosociety.org/maps/…` finds the PDF and the GIS zip(s) on `cdn.sanity.io` (ARC/INFO `.e00` or shapefiles). The 3 Geosphere DOIs (`10.1130/GES0234x.1`) end on GeoScienceWorld, which serves a Cloudflare challenge → `blocked` |
| Pennsylvania GS | 16 | 15 | `pa_dcnr` (14). `32417` also has the NGMDB GeMS zip. `97111` links only the landing page → `needs_catalog_match` |
| Maine GS | 13 | 13 | `generic_html` on bepress Digital Commons (`digitalmaine.com`) finds the PDF (`viewcontent.cgi`). The page's "GIS data" link is `ngmdb.usgs.gov/ngm-bin/gems_download.pl?id=…&pid=…`. That link answers 403 "Missing Turnstile token!" (Cloudflare Turnstile), and robots.txt disallows `/ngm-bin/` for every agent, so it isn't followed. A dedicated bepress resolver adds nothing over generic_html here |
| NYSGS + NYSM | 13 | 10 | `direct_file` PDFs. `nysm.nysed.gov` TLS verified fine this time (the issue saw a certificate failure). `19732` gets GeMS zips from ScienceBase via DOI `10.5066/P9KM842E`. 3 records have no link (`109530`, `117623`, `118880`) → `no_link` |
| Arkansas GS | 11 | 11 | `direct_file` PDFs |
| Kentucky GS | 10 | 5 | The 5 with files use `generic_html` on bepress `uknowledge.uky.edu` (`type=additional` files), directly or through `10.13023` DOIs. The other 5 link only `kgs.uky.edu/kygeode/services/pubs/moreinfo.asp`, which robots.txt disallows → `blocked`. Their `count_pub_refs` wrappers unwrap to the KGS map viewer → `webmap_only` |
| Indiana GWS | 10 | 10 | `ojs` (9) and DataCORE via `sniff` (1) |
| WA GS + WA DGER | 9 | 8 | `direct_file` zips. The statewide `ger_portal_surface_geology_{24k,25_99k,100k,250k,500k}.zip` files are shared databases: clipping them per quad is still open (#4). `115772` has no link → `no_link` |
| Ohio DGS | 5 | 4 | `direct_file`: PDFs plus `DDF-8v2.zip` (the statewide 1:24k database). The glacial-geology page is a 404 → `dead_link`. `118099` (superseded QG-2-MAD) has no link |
| New Jersey GS | 5 | 2 | `dep.nj.gov/njgws/digital-data/dgs*/` serves an Incapsula challenge → `blocked` (3). The 2 records reached through ArcGIS items resolve to `nj.gov/dep/gis/digidownload/zips/OpenData/njgws/dgs9x-x.zip`, but that host is behind Incapsula too, so their downloads will fail. Lead: `mapsdep.nj.gov/arcgis/rest/services/Features/Geology/MapServer/25` ("Surficial Geology", 18,004 polygons, fields `GEOABB`/`GEONAME`/`LITHOLOGY`) is reachable. Which DGS release it is isn't documented, so no curated link was added |
| Iowa GS + IGWS | 23 | 5 | `direct_file` for the 5 `igs.iihr.uiowa.edu` PDFs. The 19 `10.25820` DOIs go to `esploro`; 18 records have no other link. See "Iowa access" below |
| Journal of Maps | 1 | 0 | Taylor & Francis (`tandfonline.com`) serves a Cloudflare challenge → `blocked` |

## Iowa access

`iro.uiowa.edu` (Ex Libris Esploro) answers **HTTP 403, `text/plain`, on every path, API included**, to the project's User-Agent (`rocktalk-research-crawler/0.1 …`). A generic client UA gets 200 on the same URLs. robots.txt only names specific AI and SEO bots; for `*` it sets `crawl-delay: 5` and disallows nothing. The block looks like a User-Agent filter at the host, not a robots policy.

The resolver uses the shared session (our UA), so these 19 records are recorded as `blocked` (HTTP 403). Changing that means changing our User-Agent, or asking UIowa Libraries to allow it. That's a project decision, so it isn't made here. The API shape was checked once by hand (fixture `tests/fixtures/esploro/iro_asset_9984438814902771.json`). The asset has one 34 MB map PDF; whether other assets carry GIS files is unknown.

## Ingest fixes, 2026-12-09

Ten of this issue's datasets had `failed`. Nine now read, and were re-ingested on 2026-12-09 with the commands at the end of this section.

| Record | Was | Now |
|---|---|---|
| `99989` Kramer Hills (GSA) | missing CRS | 168 polygons, NAD27 UTM 11, unit column `MAPUNIT` |
| `99991` Fremont Peak (GSA) | missing CRS | 222 polygons, NAD83 UTM 11. Codes are in `NOTES` |
| `99992` Hinkley Hills (GSA) | missing CRS | 345 polygons, NAD83 UTM 11. Codes are in `NOTES` |
| `99994` Shadow Mountains (GSA) | missing CRS | 1,018 polygons, NAD83 UTM 11, `UNITLABELS` |
| `99996` Mitchel Range and Waterman Hills (GSA) | missing CRS | 166 polygons, NAD83 UTM 11, `ULABELS` |
| `99997` east Sierran thrust system (GSA) | missing CRS | **still fails**: datum not settled (below) |
| `100003` Wilson Cliffs (GSA) | missing CRS | 358 polygons, `UNITLABEL`. Already read on current code: `bdhyd.e00` in the same archive has a PRJ section (NAD83 UTM 11) |
| `100008` southern Slate Range (GSA) | personal geodatabase | 3,494 polygons, `unit_label` |
| `100011` northern Lava Mountains (GSA) | personal geodatabase | 3,962 polygons, `ShowLabel` (the column its PDF descriptions match; `Label_1` is the other candidate) |
| `94901` WA surface geology 1:500,000 | no `MapUnit` column | 16,807 polygons, 54 of 54 codes described |

### GSA ARC/INFO exports with no projection

The six Mojave maps were exported by one lab (`/GILBERT/MAP2/...` in every header) with no PRJ section. Their coordinates are UTM zone 11 metres. The datum is not the same for all of them, so each was checked on its own. The CRS and the evidence are rows of `rocktalk/ingest/manual_crs.csv`, keyed by the rock coverage's sha256.

- **Whole-quad topo coverages** (Hinkley Hills, Shadow Mountains, Mitchel Range and Waterman Hills). The archives carry the contours of whole 7.5-minute quads. Read as NAD83, their north and south edges fall on the 7.5-minute parallels and their east and west edges 3.0 arc-seconds west of the meridians. That is where the corners of a NAD27 quad sit in NAD83 there (the shift is -3.13", -0.02"). Read as NAD27 the parallels are 197 m off. Wilson Cliffs, whose archive does state NAD83, shows the same pattern.
- **Contours shared with a neighbour** (Kramer Hills, 1992). Its topo pieces are partial quads, but the Shadow Mountains archive has the same two quads whole. Kramer's contours fit them best when moved 80 m west and 200 m north, which is the NAD27 to NAD83 shift. So Kramer Hills is **NAD27**, the only one.
- **Overlay on a USGS map** (Fremont Peak, which has no topo). Its bedrock outline against the USGS Cuddeback Lake 30x60 surficial map (NAD83): the overlap peaks at zero offset (IoU 0.852) and is 0.736 at the NAD27 position.
- **Not settled: `99997`.** The east Sierran map is a regional compilation. The same overlay against the USGS Darwin Hills sheet and the GSA Coso Range map is flat (0.634 against 0.634, 0.797 against 0.799), so it does not tell the two datums apart, and the map stays `failed` with "missing CRS". The two choices are 197 m apart. The printed map's graticule would settle it.

Two more things kept these from reading:

- `fhrocks.e00` (Hinkley Hills) has arcs, one label per polygon and a polygon attribute table, but no PAL section, so GDAL lists no polygon layer and the scale bar was picked as the map. The inventory now offers such an export's polygons (`detect_schema._add_unbuilt_pal`); they are rebuilt from arcs and labels as every `.e00` is. An export whose table starts with the universe polygon is left alone, because GDAL would then give each label the row before its own.
- `scalebar.e00` ("Polygon coverage containing the scalebar") is now a reference layer, like a legend or a correlation chart.

`99991` and `99992` keep their unit codes in `NOTES`. `tag_unit_columns.py` doesn't treat `NOTES` as a candidate (elsewhere it is free text), so the column has to come from the documented-codes rule. Hinkley Hills got it that way (16 of its 17 codes have `map_unit` rows from its PDF). Fremont Peak did not, with only 4 PDF rows, and has no unit column until it goes through `--review`.

### GSA personal geodatabases

The machine that runs the ingest has system GDAL with the PGeo driver, so the old message ("needs GDAL with the PGeo driver") was not the cause.

- `DMCH020_data.mdb`: one layer (`LavaRoads`) repeats an OBJECTID, GeoPackage refuses it as the key, and `ogr2ogr` then writes no layer at all. The conversion is retried with `-unsetFid`.
- `DMCH019_data.mdb`: `ogr2ogr` segfaults part-way through its 118 layers. It is now converted one layer per run, and the layers that fail are named in a warning (5 here, all points and lines: `StructurePoints`, `NoteStations`, `PlaceNames`, `RoadsBoundaries`, `CrossSectionLines`).

### Washington statewide databases

The issue asked for the statewide 24k database to be clipped per quad by footprint. No clipping is needed: every polygon and every unit row already names its source map.

| Record | Database | Before | Now |
|---|---|---|---|
| `102466` | 1:24,000 | one dataset, 0 of 2,473 codes described | 375 maps, 6,581 of 7,075 (map, code) pairs described (93%); 300 maps at 90% or more |
| `113248` | 1:25,000 to 1:99,000 | as above | 37 maps, 898 of 941 (95%); 29 at 90% or more |
| `94899` | 1:100,000 | one dataset, 0 described | 2 maps (the statewide compilation and Port Townsend), 1,855 of 1,856 |
| `94901` | 1:500,000 | failed | one dataset, 54 of 54 |

- **`wa_surface` family** (24k, 25-99k, 100k): `SURFACE_<scale>_MAP_UNIT` polygons, `SURFACE_<scale>_DMU` unit table, `SURFACE_<scale>_DATA_SOURCES` for the maps. A code means something else on the next map (`Qa` has 176 rows in the 24k table, with 119 different descriptions), so the container is split into one dataset per map, the way DDS 24 is (#157). A map is a publication number and, at 1:24,000, a quad: one publication covers several quads and describes a unit quad by quad. The map's title, year and scale are read from the reference in the data-sources layer.
- The polygons and the unit table don't always spell a publication alike (`MS-2017-03` / `MS 2017-03`, `OF67_265` / `OF67-265`), so spaces, hyphens and underscores are read alike. A few still differ and stay undescribed (`OF-82-192` / `OFR 82-192`, `B-1679`).
- Most of the undescribed codes are `wtr` (water, 284 maps), `unlabeled` and `unmapped`, which have no unit row.
- **Bald Hill (`115770`) and Harts Lake (`115771`)**: their own zips hold PDFs only. Their polygons are maps `MS 2023 03 | BALD HILL` (718 polygons, 31 of 31 codes described) and `MS 2023 04 | HARTS LAKE` (333, 15 of 15) of the 24k database. They are ingested there, under record `102466`. The two records' own datasets stay `skipped`: a split map is only handed to another record when that record has the GIS data, and these don't.
- **1:500,000** (and 1:250,000) are plain GeMS with snake-case field names (`Map_Unit`, `Full_Name`, `Hierarchy_Key`). GeMS column names now match with or without underscores.

### Applied

From `rocktalk/`, on a machine with system GDAL (`ogr2ogr`, `ogrinfo`, the PGeo driver):

```
# GSA: 99989 99991 99992 99994 99996 100003 100008 100011
uv run python ingest/ingest_features.py --reingest --dataset-id \
    5bb117c3-01f1-4b5b-9d18-1a3c36d72046 e3ebd461-4008-405a-87f5-c27670a40cf5 \
    a58ca49f-c8e5-4900-a5ba-4f25de90e324 c8be2efe-8c03-4a7a-bcca-ab847e6c4bcd \
    8b98c3a0-133f-4106-8419-47a2edd8cf37 b040baf4-bc0d-4dde-8f7c-820947fe3925 \
    b7c223a4-df1b-4b59-a14b-042f4f50f786 ddd2a72d-1efd-487f-a1c1-9ffd6fb9df5e
# Washington: 94901 (500k), 94899 (100k), 113248 (25-99k), 102466 (24k)
uv run python ingest/ingest_features.py --reingest --dataset-id \
    20a6ebb0-25e0-49c8-9923-1ed22a223328 3543923b-8cb5-4c6e-a988-1993a1f51db6 \
    09ff0932-b917-45b9-825f-a92c1f012168 3fccc86e-204e-42bd-b365-91a7d413fc04
uv run python ingest/tag_unit_columns.py --dataset <each GSA id>
uv run python units/harmonize_units.py run
```

The Washington line replaces three ingested datasets with 414 map datasets and takes their `feature_unit_codes` with them. The tagger was limited to the eight GSA datasets; a corpus-wide run would also tag two Wisconsin datasets. Kramer Hills, Shadow Mountains and Wilson Cliffs have polygons and a unit column but no descriptions yet (no PDF rows).

## Not done here

- The datum of the GSA east Sierran map (`99997`)
- Descriptions for the GSA maps beyond what their PDFs already gave (#5/#6). `GISDescription.txt` only lists the files in the archive; it describes no units
- New Jersey descriptions (23 of 58 codes) and the Incapsula-blocked `dep.nj.gov` records
- The 7 `unreachable` New York records (a retry state) and the Pennsylvania `needs_catalog_match` record (`97111`)
- ND and Iowa map PDFs: downloaded, mostly not ingested, because they have no GIS data (#6)
