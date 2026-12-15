# Source: West Virginia Geological and Economic Survey

184 NGMDB records name WVGES as publisher (136 came with the bedrock seed of 2026-12-12). NGMDB does not link a page per publication. 172 records link the Publications Catalog FAQ page (`www.wvgs.wvnet.edu/wvges2/publications/pubcat_faqs.aspx`, which redirects to `/publications/PubCat_FAQs`), 4 link only the site's home page, and 8 have no link. 154 also link an ArcGIS app whose item has been deleted (`experience.arcgis.com/experience/9cbdcc9d316d462cbc6c8c6714c8570d`, status `dead_link`).

## Status: GIS data is behind a request form (checked 2026-12-14)

`robots.txt` on `www.wvgs.wvnet.edu` allows the catalog pages. The obstacle is how the data is handed out:

- The Publications Catalog (`/publications/PubCat_Details?PubCatID=OF-1802`) has no file links. Its price table sells a scan (`Digital Format`, $10) and paper copies, and lists `GIS`, `FREE`, `Free download` with no link.
- The STATEMAP and geologic map pages send GIS requests to the "Geologic Data Explorer" app, `experience.arcgis.com/experience/ce3da1f96cfd4ea2993abca5e01ae8d0`. Its own text: "Please submit this form to gain access to the data download site", and "Completing the form ... will provide the user with access to the data download directories through a link as well as through a email send to the provided address."
- The same app states the terms: WVGES "expects that these data will be utilized only within your organization and will not be given or sold to others outside your firm or organization except as results in appropriate conventional research reports and maps", with acknowledgement expected.

The form is a gate, so `WvgsCatalogResolver` emits no files and the download directory has not been looked for. The form has not been submitted.

## What the resolver does

The app reads a public ArcGIS table, `ims.wvgs.wvnet.edu/server/rest/services/Statemap/Published_Geologic_Datasets/MapServer/2` ("Publication Information"): 88 rows on 2026-12-14, 84 published and 4 in progress. Each published row has a publication id (`OF-1802`), an area (`Edray`) and the dataset's file name (`OF_1802_Edray_GeMS_Lvl3.zip`). `tests/fixtures/wvgs/publication_information.json` is a saved response. `ims.wvgs.wvnet.edu` has no `robots.txt`.

The resolver claims the FAQ page and the home page, reads the table once per run, and matches each record by the publication id in NGMDB's series field. Every record gets an unmatched `catalog_match` row whose reason carries its status. Run offline against the 176 linking records (2026-12-14):

| Result | Records | Triage status |
|---|---|---|
| WVGES publishes a GIS dataset for the record | 89 | `login_required` (reason names the file) |
| The table has no row for the record's id | 68 | `no_files` |
| Left for a person | 19 | `needs_catalog_match` |

Of the 89, 81 match on the id itself, 7 are sheets A-G of the Wood County compilation (`OF_801A_G_WoodCoArea.gdb.zip`), and 1 is OF-9902, which the table lists as OF-9902A.

The 19 left for a person:

- 16 sheets OF-8504A..P. The table has OF-8504 (Mason County, `OF_8504_MasonCoArea.gdb.zip`), whose file name does not say which sheets it holds.
- OF-1503 (Alvon) and OF-1705 (White Sulphur Springs): the table has only the two-quadrangle revisions OF-1503A and OF-1705A.
- "Volumes V-25", which has no publication id of a map series.

The run on the catalog (2026-12-14) covered 177 records, one more than the offline check, and left 20 for a person: the extra one is "Digital Data Series updated annually", a series with no publication id.

Some of the 68 may be covered by a compilation the resolver does not match by area: DDS-7 covers the Berkeley and Morgan county quadrangles (OF-94xx, OF-95xx), and DDS-6, 9, 10, 11 and 12 are 1:100,000 compilations.

To apply it to the catalog:

```
uv run python rocktalk/links/resolve_links.py --recheck --url-regex '^https://www\.wvgs\.wvnet\.edu/(wvges2/publications/pubcat_faqs\.aspx)?$'
uv run python rocktalk/links/triage_status.py rollup --publisher '%West Virginia%'
```

That makes one request, to the ArcGIS table.

## Getting the data

Two things have to be settled with WVGES before any file is fetched, and neither is a code change:

1. Access: someone submits the request form and receives the download address. What the directories look like, and whether file names there match the table's `download_dataset`, is unknown.
2. Terms: the "not given ... to others outside your firm or organization" expectation conflicts with serving the polygons on a public map. That needs WVGES's written answer; `docs/permission_requests.md` has the questions put to every publisher.

With both settled, the resolver already knows which file belongs to which record: it would emit one zip per matched row. Most files are file geodatabases (`.gdb.zip`); the newer ones are GeMS Level 3 packages. None has been opened.
