# Michigan Geological Survey (#39)

23 NGMDB records (22 Michigan GS, 1 Michigan Geological and Land Management Division). Probed 2026-11-17.

## Findings beyond the issue
- **All 6 ArcGIS links are PDF items**, the Hub document `596ede47…` (Kalamazoo) included. `ArcGISItemResolver` turns each into a canonical `www.arcgis.com/sharing/rest/content/items/<id>/data` URL.
- **The WMU ArcGIS org (`vFQXQuqACTPxa4Yc`) also hosts GeMS databases** that NGMDB doesn't link: STATEMAP submittal zips (file geodatabase or shapefile, matched by series number in the item description) for Allegan, Ottawa, Edwardsburg, Kalamazoo, Cass, St. Joseph and Muskegon. These 7 records move from PDF-only (archetype C) to GeMS (archetype A, #4). The Edwardsburg zip was checked: `Edwardsburg_SG_GeMS.gdb` has a `DescriptionOfMapUnits` table with descriptions.
- The same org also has PDFs for **Allegan, Cass and St. Joseph**, which have no NGMDB link or only a homepage link, plus technical reports.
- The largest file is 112 MB (`NashvilleQuad.pdf`), not ~55 MB.
- Both TouchNet store URLs returned **HTTP 500** to GET and HEAD.
- `wmich.edu/geologysurvey` redirects to the `mgs.wmich.edu` homepage. `generic_html` would have attached its outreach flyer PDF to St. Joseph County.

Curated links are in `rocktalk/curated_links/michigan_gs.csv`, with evidence for each row. Apply them with `add_curated_links.py` before running `resolve_links.py`.

## Per-record outcome
| NGMDB id | Record | Series | Files / status |
|---|---|---|---|
| 117317 | Colon quad | SGM-19-02 | PDF (esrs, direct) |
| 117227 | Leonidas quad | SGM-19-03 | PDF (esrs) |
| 117225 | Duck Lake quad | SGM-16-01 | PDF (esrs) |
| 117237 | Banfield quad | SGM-10-02 | PDF (esrs) |
| 117226 | Battle Creek quad | SGM-12-02 | PDF (esrs) |
| 117239 | Delton quad | SGM-10-01 | PDF (esrs) |
| 117238 | Orangeville quad | — | PDF (esrs) |
| 117210 | Adamsville quad | SGM-19-08 | PDF (esrs) |
| 117236 | Nashville quad | — | PDF (esrs, 112 MB) |
| 114024 | Edwardsburg quad | SGM-20-03 | PDF (esrs) + **GeMS FGDB** (curated) |
| 118898 | Muskegon County | SGM-25-01 | PDF (AGOL) + **GeMS FGDB** (curated) |
| 118899 | Kent County | SGM-25-02 | PDF (AGOL) |
| 118909 | Van Buren County | SGM-25-03 | PDF (AGOL) |
| 118912 | Barry County | SGM-25-04 | PDF (AGOL) |
| 115255 | Ottawa County | SGM-22-01 | PDF (AGOL) + **GeMS shapefile** + tech report (curated) |
| 116379 | Kalamazoo County | SGM-24-02 | PDF (Hub/AGOL) + **GeMS FGDB** + tech report (curated) |
| 115256 | Allegan County | SGM-23-01 | no NGMDB link → PDF + **GeMS shapefile** + tech report (curated) |
| 118093 | Cass County | SGM-24-03 | no NGMDB link → PDF + **GeMS FGDB** (curated) |
| 116276 | St. Joseph County | SGM-24-01 | homepage link `skipped` (`needs_catalog_match`) → PDF + **GeMS FGDB** + tech report (curated) |
| 109558 | Kent County (2000) | — | `skipped`: `paywalled` (TouchNet store) |
| 111488 | Charlotte/Chester/Hoytville/Needmore quads | SGM-21-01 | `skipped`: `paywalled` (TouchNet store) |
| 117211 | Niles East quad (Cass portion) | SGM-19-01 | **no link, no source found** → `no_link` (#9) |
| 117213 | Twin Lakes quad (Cass portion) | SGM-19-09 | **no link, no source found** → `no_link` (#9) |

**Totals:** 19 of 23 records reach downloadable files (7 with GeMS). 2 are `paywalled`. 2 have no link and no source found. Those 2 have no destination page, so `filereference` can't carry their status; that needs #9's `record_status`. Guessed `esrs` file names (`NilesEastQuad.pdf` and similar) return 404, and the WMU org has no item for either quad.

## Not done here
- PDF unit-description extraction for the 12 PDF-only records (#6).
- GeMS ingest of the 7 zips (#4). `ingest_features.py` already picks `zip` files and opens `.gdb` directories.
- If a curated URL and an NGMDB link resolve to the same item, the second destination page gets no `filereference`, because `filereference.url` is unique. The Michigan CSV avoids this by only adding items NGMDB doesn't link.
