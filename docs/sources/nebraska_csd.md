# Nebraska CSD (snr.unl.edu): 57 records (#29)

Publishers: University of Nebraska Conservation and Survey Division (54) and Nebraska Geological Survey (3).
Probed on 2026-11-17.

## Summary

**Archetype B, not C.** The triage brief assumed scan-only. In fact CSD publishes a **zipped shapefile for 49 of the 56 STATEMAP quads**. Most quads also have a separate **map-units document** (PDF/DOC/DOCX) with a text layer. NGMDB links only the map sheet, or nothing. The remaining record, O'Neill 1×2°, has a GeMS geodatabase on ScienceBase.

| Outcome (live run through `RESOLVERS`) | Records |
|---|---|
| ≥1 file resolved | **57 / 57** |
| with GIS (shapefile, or GeMS gdb for 108044) | 50 |
| PDF-only (2022–2024 quads: Hire SW, Leshara, Central City West, Belgrade SE, Meadville, Richland, Mead) | 7 |

There are 156 unique file URLs. The resolver HEAD-checks each of the 151 CSD URLs (200, non-HTML); the other 5 come from the ScienceBase item API.

## Where the files are

CSD's STATEMAP app (`csd.unl.edu/geology/statemap/`) is an Experience Builder app over the map service `csdgis2.unl.edu/csdgis2/rest/services/STATEMAP/StatemapQuads/MapServer/1`. Its attribute table is the catalog: 1,482 quads, 168 with products. Each row lists site-relative paths under `snr.unl.edu/csd-esic/download/geologysoils/digitalgeologicmapscleaned/<Quad>/`:

| Field | Content |
|---|---|
| `Geo_Map` | map sheet: PDF, or a JPG scan for 2000–2007 quads (up to 72 MB) |
| `Shapefile` | `<Quad>_Shapefile.zip`; unit code column `Geology` (e.g. Columbus SW: 129 polygons, 14 codes, EPSG:26914) |
| `MapUnits` | `<Quad>_Geologic_Units.{pdf,doc,docx}`: description of map units, keyed by the same codes |
| `Supp_PDF` | supplement (up to 114 MB, Springview) |
| `Stack_Quad` / `Stack_Sha` / `Stack_Unit` | the same products for stack maps, in `<Quad>_Stk/` |
| `Image_File`, `World_File`, `Metadata` | USGS topo DRG, **not geology**, ignored |

## What NGMDB links, and what happens now

| NGMDB link | Records | Handling |
|---|---|---|
| `…/digitalgeologicmaps/<Quad>_Files/<file>.pdf` | 21 | **404**: the tree moved to `digitalgeologicmapscleaned/<Quad>/`. `nebraska_csd` rewrites the URL and expands the whole folder. |
| `…/digitalgeologicmapscleaned/<Quad>/<Quad>_Quad.jpg` | 15 | JPG scan. `nebraska_csd` adds the folder's shapefile and units doc. |
| `…/digitalgeologicmapscleaned/Ogallala/Ogallala_Quad.pdf` | 1 | as above |
| `snr.unl.edu/data/geologysoils/STATEMAP/quadsearch.aspx` (6), `…/index.aspx` (1) | 7 | **404**, shared search pages. `link_nebraska_csd.py` links the matched quad folder. |
| none | 12 | `link_nebraska_csd.py` links the matched quad folder. |
| `digitalcommons.unl.edu/cgi/viewcontent.cgi?article=1306…` + `doi.org/10.5066/P9B9F0GL` | 1 | digitalcommons returns **403** (also to a browser UA), so it's blocked. The DOI is followed to ScienceBase: `ONeill_GeMS.gdb.zip`, shapefiles, data dictionary, metadata. |

Marty (98754) is in both groups. Its old-tree link is dead, and its folder is now `Marty_SD`, so the linker adds that folder.

`link_nebraska_csd.py` matches the quad name in the title, normalised (`Southwest`→`sw`, punctuation dropped), exactly against `QUADNAME`. Stack-map titles go to the `_Stk` folder. All 56 quad records match exactly one folder. Ashland East's stack map isn't in the catalog, but `Ashland_East_Stk/` follows the naming convention and its files are live (`stack_convention`).

## Catalog errors handled

- `Roca/Roc_Quad.jpg` (both NGMDB and the catalog) is 404; the real file is `Roca_Quad.jpg`. The resolver swaps the quad prefix for the folder name.
- `Valley_Stk/Valley_Stk_Shapfile.zip` is 404; the real file is `…_Shapefile.zip`. But in `Valley/` and `Fremont_East/` the misspelt `Shapfile` *is* the real name, so the resolver tries the catalog name first.
- The Whiteclay SW row's `MapUnits` points into `Whiteclay_SE/`. Folders are named after the row whose quad name matches the folder name.

## Notes for downstream issues

- **#4 ingest:** plain shapefiles, one polygon layer, unit column `Geology` (a `tag_unit_columns.py` candidate since #7). Stack maps have their own shapefile.
- **#6 descriptions:** the `*_Geologic_Units.pdf` checked (Columbus SW) has a text layer with `<code> <name> (<age>)` headings that match the shapefile codes, including `Qap1_FC` and `Qap1_SR`. So no OCR is needed there. The `.doc` files (2005 Pine Ridge quads) need a DOC reader such as antiword/LibreOffice. Some quads have no units doc, so their legend is on the map sheet. **OCR is needed for the 7 PDF-only quads.** `Mead_Quad.pdf` (2160×2520 pt) has no text layer; `Hire_SW_Quad.pdf` has a partial, garbled one.
- Arlington, Arlington_Stk, Valley, Valley_Stk and Fremont_East `*_Geologic_Units.pdf` all have the same size (1,764,968 B), so it's likely one shared legend. Leshara/Meadville/Richland/Mead `*_Units.pdf` are byte-for-byte the same size as their `*_Quad.pdf`. The download worker dedups by checksum.
- **#9:** the dead `quadsearch.aspx`/`index.aspx` destinations and the digitalcommons 403 still fall to `generic_html` and log a failure on every run. They need #9's status rows. Those records still get their files through the linker or the DOI.

## Running it

```
uv run python rocktalk/seed_ngmdb_items.py   # if not already
cd rocktalk && uv run python run_spiders.py
uv run python link_nebraska_csd.py        # --dry-run to preview
uv run python resolve_links.py
uv run python download_worker.py
```

## Per record

| NGMDB id | Title | NGMDB link | Files | GIS | Units doc |
|---|---|---|---|---|---|
| 82724 | Surficial Geology of the Columbus SW 7.5 Minute Quadrangle | JPG scan | 3 | shapefile | Columbus_SW_Geologic_Units.pdf |
| 82725 | Surficial Geology of the Columbus 7.5 Minute Quadrangle | JPG scan | 3 | shapefile | Columbus_Geologic_Units.pdf |
| 82770 | Surficial Geology of the Bennet Quadrangle, Nebraska | JPG scan | 3 | shapefile | Bennet_Geologic_Units.pdf |
| 82771 | Surficial Geology of the Cortland 7.5 Minute Quadrangle, Nebraska | JPG scan | 3 | shapefile | Cortland_Geologic_Units.pdf |
| 82772 | Surficial Geology of the Firth 7.5 Minute Quadrangle, Nebraska | JPG scan | 3 | shapefile | Firth_Geologic_Units.pdf |
| 82775 | Surficial Geology of the Walton 7.5 Minute Quadrangle, Nebraska | JPG scan | 3 | shapefile | Walton_Geologic_Units.pdf |
| 82777 | Surficial Geology of the Roca Quadrangle, Nebraska | JPG scan | 3 | shapefile | Roca_Geologic_Units.pdf |
| 82779 | Surficial Geology of the Valley Quadrangle, Nebraska | JPG scan | 3 | shapefile | Valley_Geologic_Units.pdf |
| 82780 | Stack Map of the Valley Quadrangle, Nebraska | JPG scan | 3 | shapefile | Valley_Stk_Geologic_Units.pdf |
| 82781 | Stack Map of the Wann Quadrangle, Nebraska | JPG scan | 3 | shapefile | Wann_Stk_Geologic_Units.pdf |
| 82782 | Surficial Geology of the Wann Quadrangle, Nebraska | JPG scan | 3 | shapefile | Wann_Geologic_Units.pdf |
| 82783 | Surficial Geology of the Arlington Quadrangle, Nebraska | JPG scan | 3 | shapefile | Arlington_Geologic_Units.pdf |
| 82784 | Stack Map of the Arlington Quadrangle, Nebraska | JPG scan | 3 | shapefile | Arlington_Stk_Geologic_Units.pdf |
| 82785 | Stack Map of the Ashland East Quadrangle, Nebraska | none | 3 | shapefile | Ashland_East_Stk_Geologic_Units.pdf |
| 82786 | Surficial Geology of the Ashland East Quadrangle, Nebraska | JPG scan | 3 | shapefile | Ashland_East_Geologic_Units.pdf |
| 82787 | Surficial Geology of the Fremont East Quadrangle, Nebraska | JPG scan | 3 | shapefile | Fremont_East_Geologic_Units.pdf |
| 82788 | Surficial Geology of the Spoon Butte Quadrangle, Nebraska | none | 2 | shapefile | Spoon_Butte_Geologic_Units.doc |
| 82789 | Surficial Geology of the Rushville SE 7.5 Minute Quadrangle, Nebraska | none | 2 | shapefile | Rushville_SE_Geologic_Units.doc |
| 82790 | Surficial Geology of the Rushville 7.5 Minute Quadrangle, Nebraska | none | 2 | shapefile | Rushville_Geologic_Units.doc |
| 82791 | Surficial Geology of the Clinton SW 7.5 Minute Quadrangle, Nebraska | none | 2 | shapefile | Clinton_SW_Geologic_Units.doc |
| 82792 | Surficial Geology of the Whiteclay SE 7.5 Minute Quadrangle, Nebraska | none | 2 | shapefile | Whiteclay_SE_Geologic_Units.doc |
| 82793 | Surficial Geology of the Hay Springs SE 7.5 Minute Quadrangle, Nebr… | none | 2 | shapefile | Hay_Springs_SE_Geologic_Units.doc |
| 82794 | Surficial Geology of the Hay Springs NE 7.5 Minute Quadrangle, Nebr… | none | 2 | shapefile | Hay_Springs_NE_Geologic_Units.doc |
| 85267 | Surficial Geology of the Silver Creek SE Quadrangle | old tree (404) | 3 | shapefile | Silver_Creek_SE_Geologic_Units.pdf |
| 85268 | Surficial Geology of the Wynot 7.5-Minute Quadrangle | old tree (404) | 3 | shapefile | Wynot_Geologic_Units.pdf |
| 85269 | Surficial Geology of the Doniphan 7.5-Minute Quadrangle | old tree (404) | 3 | shapefile | Doniphan_Geologic_Units.pdf |
| 85270 | Surficial Geology of the Grand Island 7.5-Minute Quadrangle | old tree (404) | 3 | shapefile | Grand_Island_Geologic_Units.pdf |
| 87556 | Surficial Geology and Interpretive Cross Section of the Duncan 7.5 … | old tree (404) | 2 | shapefile | — |
| 87557 | Surficial Geology of the Hallam 7.5 Minute Quadrangle, Nebraska | old tree (404) | 2 | shapefile | — |
| 87558 | Surficial Geology of the Obert 7.5 Minute Quadrangle, Nebraska | old tree (404) | 2 | shapefile | — |
| 94532 | Surficial Geology of the Denton 7.5 Minute Quadrangle, Nebraska | old tree (404) | 2 | shapefile | — |
| 94533 | Surficial Geology of the Schuyler 7.5 Minute Quadrangle, Nebraska | old tree (404) | 2 | shapefile | — |
| 94534 | Surficial Geology of the Coleridge 7.5 Minute Quadrangle, Nebraska | old tree (404) | 2 | shapefile | — |
| 94535 | Surficial Geology of the Lynch 7.5 Minute Quadrangle, Nebraska | old tree (404) | 2 | shapefile | — |
| 95852 | Surficial Geology and Geological Cross-Section of the North Platte … | old tree (404) | 2 | shapefile | — |
| 95853 | Surficial Geology of the Coleridge SE 7.5 Minute Quadrangle | old tree (404) | 2 | shapefile | — |
| 95854 | Surficial Geology of the Ogallala Quadrangle | current PDF | 2 | shapefile | — |
| 98647 | Surficial Geologic Map of the Emerald, Nebraska 7.5-Minute Quadrangle | old tree (404) | 3 | shapefile | Emerald_Geologic_Units.docx |
| 98648 | Surficial Geologic Map of the Gothenburg, Nebraska 7.5-Minute Quadr… | old tree (404) | 3 | shapefile | Gothenburg_Geologic_Units.docx |
| 98649 | Surficial Geologic Map of the Hartington, Nebraska 7.5-Minute Quadr… | old tree (404) | 3 | shapefile | Hartington_Geologic_Units.doc |
| 98650 | Surficial Geologic Map of the Verdel Quadrangle, Nebraska Portion | old tree (404) | 3 | shapefile | Verdel_Geologic_Units.docx |
| 98754 | Surficial geology of the Marty 7.5 minute quadrangle, Nebraska portion | old tree (404) | 2 | shapefile | — |
| 100738 | Surficial Geology of the Crete North 7.5 Minute Quadrangle | none | 4 | shapefile | Crete_North_Geologic_Units.docx |
| 100739 | Surficial Geology of the Kearney 7.5 Minute Quadrangle, Nebraska | old tree (404) | 4 | shapefile | Kearney_Geologic_Units.docx |
| 100740 | Surficial Geology of the Scotia 7.5 Minute Quadrangle, Nebraska | old tree (404) | 4 | shapefile | Scotia_Geologic_Units.docx |
| 100741 | Surficial Geology of the Table Rock 7.5 Minute Quadrangle | old tree (404) | 4 | shapefile | Table_Rock_Geologic_Units.docx |
| 108044 | Geologic map of the O'Neill 1 x 2 quadrangle, Nebraska, with config… | digitalcommons (403) + DOI | 5 | GeMS gdb | in gdb |
| 112739 | Surficial Geology of the Fremont West 7.5 Minute Quadrangle, Nebraska | dead search page | 3 | shapefile | Fremont_West_units.pdf |
| 114209 | Surficial Geology of the Springview 7.5 Minute Quadrangle, Nebraska | dead search page | 3 | shapefile | Springview_Units.pdf |
| 114210 | Surficial Geology of the Wilber 7.5 Minute Quadrangle, Nebraska | dead search page | 3 | shapefile | Wilber_Units.pdf |
| 114599 | Surficial Geology of the Leshara 7.5 Minute Quadrangle, Nebraska | dead search page | 3 | — | Leshara_Units.pdf |
| 114600 | Surficial Geology of the Mead 7.5 Minute Quadrangle, Nebraska | dead search page | 3 | — | Mead_Units.pdf |
| 114601 | Surficial Geology of the Meadville 7.5 Minute Quadrangle, Nebraska | dead search page | 3 | — | Meadville_Units.pdf |
| 114602 | Surficial Geology of the Richland 7.5 Minute Quadrangle, Nebraska | dead search page | 3 | — | Richland_Units.pdf |
| 115954 | Surficial geology of the Belgrade SE 7.5’ Quadrangle, Nebraska | none | 2 | — | — |
| 115955 | Surficial geology of the Central City West 7.5’ Quadrangle, Nebraska | none | 2 | — | — |
| 115956 | Surficial geology of the Hire Southwest 7.5’ Quadrangle, Nebraska | none | 2 | — | — |
