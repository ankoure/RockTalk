# Source: Arizona Geological Survey (issue #15)

219 NGMDB records. 181 link a UA Campus Repository handle (`hdl.handle.net/10150/<n>`, a DSpace 7 server at `repository.arizona.edu`). 38 link an AZLibrary collection (`data.azgs.arizona.edu/api/v1/metadata/<collection>`). After the run on 2026-11-19 every record has downloaded files, and 214 of them have an ingested vector dataset.

## Resolvers

- `DSpace7Resolver` (`rocktalk/rocktalk/resolvers/dspace7.py`) goes through the DSpace REST API: `pid/find` → item → bundles. It emits the `ORIGINAL` bitstreams and the `TEXT` bundle (DSpace's `<name>.pdf.txt` extraction of each PDF).
- `AZLibraryResolver` (`azlibrary.py`) reads `api/v1/metadata/<collection>` and emits each file under `collections/<collection>/<file>`.

### The User-Agent (#113)

`repository.arizona.edu` answers `python-requests/x.y` with a plain Apache "403 Forbidden". It does the same for a bare browser UA string. It accepts the crawler's own `USER_AGENT` (`rocktalk-research-crawler/0.1 (+mailto:…)`). Until #113, both resolvers called `requests.get` directly, so 179 records were triaged `no_files` with "item lookup HTTP 403".

Both resolvers now use `resolvers.http.session()`. A 401 or 403 from the DSpace API raises `triage.Unresolvable`, recorded as `login_required` or `blocked` with the URL and status. A 404, or an item with no open bitstreams, is still `no_files`. Don't send a browser User-Agent to this host. If it ever refuses the crawler UA, record `blocked` and ask UA Libraries for API access.

The host also drops connections now and then (`RemoteDisconnected`, connect timeouts). A second pass of `resolve_links.py` or `download_worker.py` picks them up.

## What gets downloaded

| Resolver | Records | Files | Size |
|---|---:|---:|---:|
| `dspace7` | 181 | 1,244 | 16.3 GB |
| `azlibrary` | 38 | 256 | 8.0 GB |

A GIS release usually ships the same map several ways: a GeMS or NCGMP09 file geodatabase (`<Quad>.gdb.zip` or a `.zip` holding it), a GeoPackage, a KMZ, the map-sheet PDF, a pamphlet PDF and FGDC XML. The ingester picks the gdb, because the family-detected container outranks the GeoPackage export. The `TEXT` bitstreams are kept, but no step reads them yet: `extract_pdf_dmu.py` reads the PDF's own text layer, which keeps the layout the `.txt` loses.

### Dead links, relocated (`curated_links/arizona_gs.csv`)

| Record | NGMDB link | Replacement |
|---|---|---|
| `34746` Map-35, Geologic Map of Arizona | `azgs.arizona.edu/publications/map-database-services` (404) | `hdl.handle.net/10150/677692`, the 2025 GIS release (`AZStatewide.gdb.zip`, `.gpkg`, `.kmz`). Item `10150/630741` holds only a JPEG of the 2000 sheet. |
| `106933` DGM-65, SR 95 realignment corridor | `azgs.arizona.edu/publications/geologic-map-index` (404) | `hdl.handle.net/10150/630909`: map sheets, plates and report, all PDF. AZLibrary `ADGM-1552430484275-447` has no GIS either. |

## Ingest

| Schema family | Datasets |
|---|---:|
| `gems` | 120 |
| `ncgmp09` | 90 |
| `gems_partial` | 4 |
| skipped: PDFs only | 5 |

Every ingested dataset has `MapUnit` as its unit column, and its descriptions come from the gdb's `DescriptionOfMapUnits` (`gems_dmu`). Two archives needed ingester fixes:

- **Vulture Mountains, Plate 2.** Some polygon rings don't close. GDAL reads them with a warning, but GEOS refuses to build them, and the dataset failed with "Points of LinearRing do not form a closed linestring". `read_layer` now reads with `on_invalid="fix"`, which closes them. All 2,961 polygons are read.
- **Casa Grande 30'×60'.** `CasaGrande.gpkg` in the repository is a complete 100 KB GeoPackage holding only an empty schema, and GDAL reports it "not recognized". `ingest_sources` used to fail the dataset on it. Now it skips a file ref GDAL can't open when another ref has a map-unit layer, and the gdb gives 2,784 features and 128 described units.

The five PDF-only records:

- `106933`: DGM-65, PDFs only.
- `112038`–`112041`: Copperplate Gulch, Clifton, Mitchell Peak and Coronado Mountain quads.

The GIS for those four quads is a separate AZGS release, **DI-18** "Geologic spatial data for the Clifton-Morenci area" (AZLibrary `AGDI-1552426639520-367`: `di-18_legacy_database.zip` and `unitdescriptions.pdf`). It isn't linked from the NGMDB records. Linking it from all four would ingest the same four-quad database four times, so it's left for a decision.

## Descriptions

Most AZGS gdbs carry a full `DescriptionOfMapUnits`. For 26 of the 214 datasets it names the units but describes fewer than 90% of them. Two places this happens:

- **Mohave County quads** (Tin Mountain NW, Gunsight Canyon, Pilgrim Wash, Bottleneck Wash, …): the DMU is names only, and the descriptions are in `<Quad>-pamphlet.pdf`.
- **Older NCGMP09 conversions**: the DMU is partly filled in.

`extract_pdf_dmu.py --needs-descriptions --publisher 'Arizona Geological Survey' --no-ocr` read the pamphlets and map sheets. It wrote `pdf_text` rows for 25 of the 26. For example, Tin Mountain NW went from 4/45 described to 45/45, and Gunsight Canyon from 0/30 to 21/30. Migration 018 makes `map_unit_best` prefer a described row, so these rows fill in only where the DMU is empty.

To check them, I compared the extracted name with the GeMS DMU name for each code. 640 of 648 pairs share a word of five or more letters, and most of the other 8 differ only in form (`Tuff`, `Metarhyolite` vs `Rhyolite`). One row was wrong: Planet-Mineral Hill `Dump` had picked up a "Samples" paragraph, and I deleted it.

### Results (live DB, 2026-11-19)

| Check | Result |
|---|---|
| Records downloaded | 219 / 219 |
| Records with an `item lookup HTTP 403` reason | 0 |
| Vector datasets ingested | 214 (5 records are PDF-only) |
| Datasets with ≥ 90% of codes matched | 214 / 214 |
| Datasets with ≥ 90% of codes described | 200 / 214 |
| Codes described, pooled | 7,301 / 7,546 (96.8%) |
| `map_unit` rows with `description_source` and `source_locator` | 9,466 / 9,466 |

The 14 datasets still under 90% are mostly missing three kinds of code:

- **Overlay codes:** `QcQa`, `TbxXm`, `TubTutTc`.
- **Placeholders:** `Water`, `Unmapped`, `Lake`, `b` (bedrock), `a` (fields), and DMU rows named "Undefined".
- **River-terrace sub-members:** `Qi2ra` / `Qi2rb` and similar, which the DMU names but describes only at the parent unit.

A few real units are also missing: the Proterozoic units of Gunsight Canyon, the Jurassic units of Cunningham Mountain, and the dikes and facies of Picketpost Mountain. Their pamphlet entries didn't anchor to a code.
