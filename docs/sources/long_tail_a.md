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

## Not done here

- Clipping the WA statewide 24k database per quad by footprint (#4)
- Geometry ingest of the new archives: PA geodatabases, IN-GWS geodatabases and shapefiles, GSA `.e00` (#4)
- Descriptions from the GSA `GISDescription.txt`, WA pamphlets, and ND/Iowa map PDFs (#5/#6)
