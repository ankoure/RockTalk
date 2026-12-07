# Nebraska CSD (snr.unl.edu): 57 records (#29)

Publishers: University of Nebraska Conservation and Survey Division (54) and Nebraska Geological Survey (3).
Probed on 2026-11-17. Live DB checked on 2026-12-05.

## Status

Done in the live DB (read-only check, 2026-12-05):

| Acceptance (#29) | Result |
|---|---|
| Records with a downloaded file | **57 / 57**. 151 CSD files (1.3 GB; 17 JPG scans up to 68 MB, 70 PDFs up to 165 MB, 49 shapefile zips, 15 Word files) plus O'Neill's 5 from ScienceBase. None pending or failed. |
| Records with a unit list with descriptions | **57 / 57** (target 80%). 872 `map_unit` rows: 572 `pdf_text`, 207 `doc_text`, 71 `pdf_ocr`, 22 `gems_dmu`. |
| Feature codes with a description (the 50 datasets with GIS) | **755 / 835 (90%)** in `feature_unit_match`; 44 of the 50 are at 80% or more. |
| Page + bbox | every `pdf_text` and `pdf_ocr` row (643). Word rows carry `paragraphs` instead. |
| `description_source` and `source_locator` | set on every row. |
| Dead or blocked NGMDB links | recorded on the page (see below); the records get their files another way. |
| Hand check of 3 sheets | Columbus SW, Denton, Mead: see [Results](#results). |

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
- **#6 descriptions:** done by `csd_units.py`; see [Unit descriptions](#unit-descriptions-csd_unitspy) below.
- Arlington, Arlington_Stk, Valley, Valley_Stk and Fremont_East `*_Geologic_Units.pdf` are one file: Open-File Report 68, which describes all five Platte valley quads. Wann's folder holds OFR 56 (Fort Calhoun and Kennard quads) instead, and Ashland East's a one-page list. Leshara/Meadville/Richland/Mead `*_Units.pdf` are byte-for-byte their `*_Quad.pdf`. The download worker dedups by checksum.
- **Unit columns:** the shapefiles name the code column ten different ways (`Geology`, `GEO`, `Surfgeol`, `surf_geol`, `SURFUNIT`, `Symbol`, `Map_Unit`, `GeolUnit`, `Feature`, ...). All 50 are tagged in the live DB. Three needed care, and a fresh DB needs the same: Wynot's `Geology` holds names and its codes are in `Geology2`; Obert's column is `SurfGeo`; the stack maps' is `STACKUNIT`. Stack units are composites such as `Qa/Qafb/Qasg (< 25 feet)`; they join to `map_unit` through their components.
- **#9:** the dead and blocked NGMDB destinations now carry a `page.resolve_status`: `quadsearch.aspx` and `index.aspx` are `dead_link` (HTTP 404), and the digitalcommons link is `blocked` (Cloudflare, HTTP 403). No record needs a `record_status` row, because each gets its files through the linker or the DOI.

## Unit descriptions (`csd_units.py`)

The generic #6 extractor (`extract_pdf_dmu.py`) described 0–50% of feature codes on these documents. CSD writes every legend in the same shape, so `csd_units.py` reads it directly:

```
Qa     Alluvium (Holocene)
Silt and clay with local sandy deposits.
Predominantly late Holocene sedimentation from smaller streams ...
```

| Where the record's legend is | Records | Read as |
|---|---|---|
| `*_Geologic_Units.docx` / `.doc` | 15 | `doc_text`; Word 97 `.doc` via `olefile` and the piece table |
| `*_Geologic_Units.pdf` / `*_Units.pdf` with a text layer | 22 | `pdf_text`, page + bbox |
| map sheet legend column, text layer (no units document; Fremont West's `units.pdf` is a full sheet) | 12 | `pdf_text`, page + bbox |
| image-only sheet (2022–2024 quads) | 7 | `pdf_ocr` (`--ocr`, ocrmypdf), page + bbox |
| GeMS DMU (O'Neill, ScienceBase) | 1 | `gems_dmu`, already loaded by the ingester |

The runner tries a dataset's units document and its map sheet, and keeps whichever describes more feature codes. Emerald's sheet beats its `.docx` this way. OCR runs only when nothing has a usable text layer.

What the reader handles:

- **Heads:** a code, then a capitalised name, separated by a tab, a run of spaces, a dash, or a gap in the PDF. Name and age come from `Name (Age)`, `Name, late Pleistocene`, or `(Age)` alone. A description on the head line (`Qe  Eolian sand (Holocene)- Very fine ...`) is kept. `Qap2Quaternary alluvium` (no space) splits at a known code.
- **Map sheets:** only the lines right of and below the "Description of Mapping Units" title, read column by column. The box label and the head line are merged into one row. Sheets with no title (Marty, Ogallala) are read whole; map-face labels never form a head.
- **Feature codes (archetype B):** a head counts when its code matches the dataset's codes exactly, case-folded, with `l`/`1` or `_` differences (`Qal_pl`, `Qap1FC`), or as a non-geologic alias (`P`/`Pit`/`Pits`, `F`/`Fill`, a bare `Water` paragraph). `Qap2 (flood channel)` gets `Qap2`'s description (`family`). `Qal_p1a` gets `Qal_p1`'s only when that text names it (`child`).
- **No feature codes (archetype C):** stack maps, Obert, Springview, the OCR quads. A head needs a code-shaped token set apart from the name, or followed by `Name (Age)`. These rows are `verified: false`.
- **OCR:** page-wide OCR drops or garbles many of the small stippled box labels. A head row with no readable label has its box re-read on its own: a median filter, then Tesseract `--psm 7`. Sub-unit boxes are re-read the same way. Common digit misreads are undone (`Qall`→`Qal1`, `Qapl`→`Qap1` when `Qap2` is on the sheet). OCR rows score 0.64, under the 0.7 review threshold, and go to `review/csd_units_queue.csv`.
- **OFR 68:** Wann and Ashland East (surficial and stack) are offered OFR 68 as well. Wann goes from 8/25 to 24/25 of its feature codes and Ashland East from 12/19 to 18/19.

`source_locator` is `{"extractor": "csd_units", "filereference_id", "format", "match_method", "verified", "page", "bbox"}` for PDFs, and `{"paragraphs": [first, last]}` instead of page/bbox for Word files. `parent` is added for `family`/`child` rows. A rerun replaces the dataset's `csd_units` rows.

Migration 019 adds `doc_text` to `map_unit.description_source`, ranked with `pdf_text`. The API's source filter and the map's source badges know it too.

### Results

Feature codes with a description, per dataset, from the `--dry-run` before the live run. The live DB's `feature_unit_match` gives the same counts for the units documents and map sheets (2026-12-05):

- Units documents: Columbus SW 13/14, Columbus 18/19, Bennet 10/11, Cortland 10/11, Firth 9/11, Walton 9/10, Roca 15/16, Valley 20/21, Wann 24/25, Arlington 14/15, Ashland East 18/19, Fremont East 17/18, Silver Creek SE 10/11, Doniphan 17/19, Grand Island 20/22, Hartington 13/13, Verdel 25/26, Gothenburg 16/20, Kearney 14/16, Scotia 12/13, Table Rock 13/14, Crete North 13/14, Wilber 9/10, Rushville 11/11, Rushville SE 11/11, Clinton SW 18/19, Hay Springs SE 11/12, Hay Springs NE 15/17, Whiteclay SE 9/11, Spoon Butte 4/9.
- Map sheets: Coleridge 11/11, Coleridge SE 8/8, Denton 9/11, Duncan 17/22, Hallam 9/12, Lynch 14/17, North Platte West 15/21, Ogallala 22/24, Schuyler 17/19, Emerald 12/14, Marty 14/15, Wynot 15/15 (once `Geology2` is its unit column).
- No feature codes: Obert 16 units described, Valley/Wann/Arlington/Ashland East stack maps 16–24 (counted through stack-unit components), Springview 9, Fremont West 9 (from its 173 MB `Fremont_West_units.pdf` sheet).
- OCR: Leshara 9, Mead 7, Meadville 11, Richland 13, Belgrade SE 10, Central City West 10, Hire SW 3.

Almost all of the misses are `W` (Water), which every legend lists with no description. Also missed: names-only units (Spoon Butte's five "Unknown Tertiary Unit"s), and non-geology polygons in the shapefiles (`Platte River`, `Town`, `Canal`, `Lincoln`).

The datasets listed as "no feature codes" have a tagged unit column now, so they are counted too: Obert 15/17, the stack maps 26/27 to 38/39 (through their components; the miss is `W`), Springview 9/12, and Fremont West 8/13 on its `Feature` column (`Qp_Till`, `Qp_Todd`, `Qp_alluvium`, `City` and `Water` match no extracted unit). The six datasets under 80% are Spoon Butte (4/9), Fremont West (8/13), North Platte West (15/21), Hallam and Springview (9/12) and Duncan (17/22). The OCR quads have no GIS, so no feature codes to count.

With O'Neill's GeMS DMU (108044, 21/21), all 57 records have a unit list with descriptions in the live DB. The acceptance target is 80%.

**Hand check** of three sheets, comparing every extracted unit with the rendered legend:

- Columbus SW (units PDF): 15 units, all correct. That includes `Qap1` as the parent of `Qap1a`, `Qap1b`, `Qap1_FC` and `Qap1_SR`, and `W` with a name but no description. The check found two bugs, both now fixed and covered by tests:
  - the authors' initials ("P. R. Hanson") were read as unit `P`, which is a real feature code;
  - a wrapped line ("Qap1 surface.") was dropped as figure noise.
- Denton (map sheet, text layer): 10 units, all correct. This check found that a lithology line right under the head was being read into the age; that is fixed, and tests cover it.
- Mead (image-only, OCR): `Qal`, `Qap2`, `Qap3`, `Qp`, `Qp_al`, `Qsw`, `F` and `W` are correct, with no false units. The `Qp_Todd` box label stays unreadable, so its paragraph is inside `Qp`'s description.

OCR limits: Hire SW reads only 3 of its units, because most of its box labels OCR as noise. Garbled codes such as `Qaul_7` (Richland) and `Sigg` (Central City West) are left as read, are unverified, and are in the review queue.

## Running it

```
uv run python rocktalk/links/seed_ngmdb_items.py   # if not already
cd rocktalk && uv run python run_spiders.py
uv run python links/link_nebraska_csd.py        # --dry-run to preview
uv run python links/resolve_links.py
uv run python ingest/download_worker.py
uv run python ingest/ingest_features.py          # the new shapefiles
uv run python ingest/tag_unit_columns.py         # then fix Wynot/Obert/stack maps by hand (see notes)
cd ..
psql "$CONNECTION_STRING" -f rocktalk/migrations/019_map_unit_doc_text.sql
uv run --group ocr python rocktalk/descriptions/csd_units.py --all --ocr --dry-run --report csd_units.json
uv run --group ocr python rocktalk/descriptions/csd_units.py --all --ocr
uv run python rocktalk/units/unit_coverage.py --refresh
uv run python rocktalk/links/triage_status.py
```

`--ocr` needs the `ocr` dependency group (ocrmypdf) and the `tesseract` binary. A sheet takes 30–60 s to OCR. `--cache DIR` keeps downloads and OCR output between runs.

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
