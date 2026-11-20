# Source: Vermont Geological Survey (issue #30)

48 NGMDB records, 81 links. Probed 2026-11-17. Link lists come from `rocktalk/output.json`; titles come from the NGMDB fact pages.

## Status on the live DB (2026-11-20)

| Acceptance check | Result |
|---|---|
| Every record reaches a downloaded file or an explicit status | **48 / 48 downloaded** (145 files) |
| Vector datasets ingested | 47; 118556 (VG2025-2B, a combined report whose GIS is VG2025-1 and -2) has no vector data |
| Unit codes with a description (`unit_join_coverage`) | **586 / 686 (85.4%)**; 675 / 686 match a `map_unit` row. 29 of 47 datasets reach 90%. **Below the 90% target** (was 361 / 687, 52.5%, on 2026-11-19) |
| Every `map_unit` row has `description_source` and `source_locator` | 1,143 / 1,143 |

Described codes by the source of the row `map_unit_best` picks:

| Source | Datasets | Codes |
|---|---|---|
| `pdf_ocr` from the sheet's legend, `vgs_legend.py` (below) | 23 | 216 |
| GeMS `DescriptionOfMapUnits` (Huntington, VG2023-1..5, VG2024-1, VG2025-1..3) | 10 | 152 |
| `pdf_text`, `extract_pdf_dmu.py` (Cabot, Joes Pond ×2, Dover ×2, Roxbury, Barnet, Craftsbury, Calais, Londonderry, Manchester, Wallingford, …) | 16 | 121 |
| Inline `attribute` (Bolton Mountain, Brandon, Dorset, Pico Peak, Randolph, Weathersfield, Woodstock) | 7 | 85 |
| `pdf_ocr`, `extract_pdf_dmu.py --all` full-page OCR | 5 | 12 |

Under 90%, and why:

| Dataset | Described | What's missing |
|---|---|---|
| Monkton | 0 / 13 | The map legend names units without codes; the DMU is prose in the VG2016-2 report |
| Jeffersonville | 0 / 12 | Plate 1's legend has names only; the OFR page's "Report" is the older VG01-2, not linked by the record |
| Wallingford | 10 / 28 | Report prose DMU; 15 of the codes are bedrock lithologies (`Rgn-sc-qz`, `Ram-gn`, …) |
| Woodstock | 6 / 12 | The zip's `VG06-5…Woodstock.pdf` holds the VG06-4 bedrock plates; no surficial legend in the files |
| Rutland, Richmond, Stowe, Burlington ×2, Manchester, Craftsbury, Woodsville, Williston, Charlotte, Plainfield, Colchester, Dover ×2 | 74–92% each | Units the legend lists by name only (`f` Artificial fill, `rk`, `w`), and legend codes that differ from the GIS (Stowe's legend `Pldm1`/`Pldw` vs GIS `Pld`/`Pls`; Richmond `Hal`, `Pic`) |

The 2026-11-20 changes:
- `vgs_legend.py` reads the legends of the scanned and kerning-split sheets (below): 216 rows on 23 datasets.
- Calais was ingested with the Proctor quad's polygons (a release packed inside its zip); re-ingested with its own (see the family notes).
- Short `Descriptio` values that are unit names ("alluvium", "lake deposits, fine-grained") had been counted as descriptions on Calais (13), Woodstock (6), Brandon (10), Dorset (4) and Randolph (2); they're names now. The legend reader then filled most of those from the sheets.

Four `pdf_text` rows were deleted by hand as wrong: Groton `Hw` ("Glacial Striation", a map symbol), Wallingford `K` (several entries run together) and `R` (contour text), and Londonderry `De` (a citation, written when the extractor missed the code list; fixed in `codes_from_attrs`).

## How each record resolves

| Records | What the record links | Resolution |
|---|---|---|
| 17 | zip + PDF(s) | `direct_file` |
| 8 | zip only | `direct_file`. The zip contains the report PDF (see below) |
| 2 | zip + `…/groundwater/town-gw/<town>` page (Brandon `90289`, Dover `97286`) | `direct_file` for the zip. `VermontResolver` harvests the PDFs in the page body (the plates) |
| 1 | zip + ArcGIS Hub document (Pico Peak `97282`) | `direct_file` for the zip. The Hub item `36f69dfe…` is a `Document Link` to **the same** `PicoPeak_Quad_Surficial.zip`, so following it (#10) adds nothing |
| 1 | PDF only (Huntington `109157`) | `direct_file`. NGMDB doesn't link the GIS data. `curated_links/vermont_gs.csv` adds the VG2019-3 entry's zip (`OpenFile/HuntingtonQuadSurficial.zip`, a GeMS gdb) and report |
| 2 | PDFs + the `anrmaps…/websites/geology/` index (Calais `104842`, Cabot `104844`) | PDFs via `direct_file`. The index is shared: `VermontCatalogResolver` matches each record to `CalaisTownHydroGeo.zip` / `CabotQuadrangleSurficial.zip` by place name (`catalog_key` `index:<zip>`) |
| 17 | only the Open File Report list (`publications-gis/open-file-reports` ×10, `publication-gis/ofr` ×7, same page) | `VermontCatalogResolver` matches all 17 by title (see below); `catalog_key` is the series |

All 61 distinct VGS file URLs returned HTTP 200 (HEAD). All files from the 19 catalog matches also returned 200. **Nothing here is dead or blocked.** Two records (`106030`, `107592`) link the same `JoesPond_Quad_Surficial.zip`.

`VermontCatalogResolver` (`rocktalk/rocktalk/resolvers/vermont.py`) is a #9 catalog resolver: `resolve_links.py` writes one `catalog_match` row per linking record and tags each file with its entry's `catalog_key`, so the `dataset_file` view gives every record only its own files. Series labels repeat on the page (`VG98-335A` twice), so a repeated label is keyed `VG98-335A#1`, `#2`.

### OFR catalog matches (17 records)

| NGMDB | Series | GIS zip |
|---|---|---|
| 111822 Roxbury | VG2021-3 | `anrmaps…/Roxbury_Quad_Surficial.zip` |
| 111823 East Corinth | VG2021-4 | `anrmaps…/EastCorinth_Quad_Surficial.zip` |
| 113298 Brookfield | VG2022-1 | `anrmaps…/BrookfieldQuad_Surficial.zip`: from the index; the OFR page links a Hub document |
| 113299 Mount Ellen | VG2022-2 | `anrmaps…/MountEllenQuad_Surficial.zip`: from the index (Hub on the page) |
| 113300 Lincoln | VG2022-3 | `anrmaps…/LincolnQuad_Surficial.zip`: from the index (Hub on the page) |
| 113301 Barnet | VG2022-4 | `anrmaps…/BarnetQuadSurficial.zip`: from the index (Hub on the page) |
| 113302 Woodsville | VG2022-5 | `anrmaps…/WoodsvilleQuadSurficial.zip`: from the index (Hub on the page) |
| 116196 Warren | VG2023-3 | `OpenFile/VT_2022_WarrenQuadSurficial_1-1.zip` (GeMS) |
| 116197 Waterbury | VG2023-1 | `OpenFile/VT_2022_WaterburyQuadSurficial_1-1.zip` (GeMS) |
| 116198 Middlesex | VG2023-2 | `OpenFile/VT_2022_MiddlesexQuadSurficial_1-1.zip` (GeMS) |
| 116199 Mount Worcester | VG2023-4 | `OpenFile/VT_2022_MountWorcesterQuadSurficial_1-1.zip` (GeMS) |
| 116200 Peacham | VG2023-5 | `OpenFile/VT_2022_PeachamQuadSurficial_1-1.zip` (GeMS) |
| 117026 Montpelier 1:100k | VG2024-1 | `OpenFile/VT_2022_Montpelier100kSurficial_1-1.zip` (GeMS), plus plates 1–4 |
| 118552 Newport | VG2025-1 | `OpenFile/VT_NewportQuad_Surficial_1-1.zip` (GeMS) |
| 118553 Newport Center | VG2025-2 | `OpenFile/VT_NewportCenterQuad_Surficial_1-1.zip` (GeMS) |
| 118554 Sutton | VG2025-3 | `OpenFile/VT_SuttonQuad_Surficial_1-1.zip` (GeMS) |
| 118556 Newport + Newport Center | VG2025-2B | none: a combined report and map. Its GIS data belongs to VG2025-1 and VG2025-2 |

Every match also returns the entry's report and plate PDFs. Notes on the page:
- **Series labels aren't unique.** `VG98-335A` labels two different USGS maps, so matching goes by title.
- **One entry spans several `<p>` blocks.** VG2024-1's plates sit in the paragraphs after its label.

## Archetype: A for GeMS sets, A/B for the anrmaps zips, and every zip has unit polygons

The issue guessed "B, no map-unit polygon layer", based on Wallingford. The polygon part is wrong: **`Wallingford_Town_Surficial/contacts.shp` is a polygon layer** (shape type 5; `AREA`, `PERIMETER`, `UNIT`, `MAJOR_UNIT`), despite its name. Every zip sampled (remote listing via HTTP range requests, no download) has a polygon unit layer.

- **A:** the 2022+ GeMS sets.
- **A with truncated text, B for the full text:** most anrmaps zips. They have inline `Descriptio` fields cut at 200–254 characters, and the full text is in the report PDF.
- **B:** Wallingford, Monkton and Burlington. They have no usable inline description.

| Zip | Unit polygon layer | Unit code | Inline description |
|---|---|---|---|
| Wallingford (town, 2006) | `contacts.shp` | `UNIT`, `MAJOR_UNIT` | no |
| Brandon (town, 2008) | `contacts.shp` | `LITHCODE` | `DESCRIPTIO` (254) |
| Burlington (quad, 2009) | `contacts.shp` | `LithCode` | `Descrip` (50, a short name) |
| Randolph (town, 2010) | `Contacts.shp` | `LithCode` | `Descriptio` (250), `Age` |
| Pico Peak (quad, 2012) | `contact.shp` | `Lithcode` | `Descriptio` (254), `Age` |
| Monkton (2016) | `MonktonContacts.shp` | `Lithcode` | `Age` only |
| Calais (town, 2016) | `CalaisContactPolygons.shp` | `Lithcode` | `Descriptio` (200), `Age` |
| Cabot (quad, 2016) | `CabotContactPolys.shp` | `Lithcode` | `Descriptio` (200), `Age` |
| Joes Pond (quad, 2017) | `SurficialGeologicMap/Contacts_Polygons.shp` | `Lithcode` | `Descriptio` (200), `Age` |
| Stowe (quad, 2020) | `SurficialGeologicMap/Stowe_MapUnitPolys.shp` | not checked | not checked |
| Newport (2025, `VT_*_1-1.zip`) | `NewportQuad_GeMS.gdb` | `MapUnit` (GeMS) | GeMS `DescriptionOfMapUnits` |

### Schema family `vt_surficial` (2006–2020 anrmaps zips)
`detect_schema.py` has it as `vt_surficial`.
- One polygon layer named for the contacts (`contacts`, `Contacts`, `contact`, `MonktonContacts`, `CabotContactPolys`, `CalaisContactPolygons`, `Contacts_Polygon(s)`), or `SurficialUnits` / `SurficialGeologicMapUnits`. Never a bedrock layer: Cabot also ships `Cabot100kBedrockContactPolys`.
- The unit column changes from release to release. It's the first of `Lithcode`, `Lith`, `SurfUnit`, `UnitCode`, `Unit_Code`, `MapUnit`, `UNIT`, `Label`, `VALUE_` that the layer has (`Family.unit_column` takes a tuple of alternatives):

  | Unit column | Zips |
  |---|---|
  | `Lithcode` / `LITHCODE` / `LithCode` | Brandon, Burlington, Craftsbury, Dorset, Joes Pond, Londonderry, Monkton, Pico Peak, Randolph, Woodstock |
  | `LITH` / `Lith` | Manchester, Jeffersonville |
  | `SurfUnit` | Charlotte, Plainfield, Williston |
  | `UnitCode` / `Unit_Code` | Weathersfield, Bolton Mountain |
  | `MapUnit` | Richmond (`SurficialGeologicMapUnits`) |
  | `UNIT` | Wallingford (`MAJOR_UNIT` is coarser) |
  | `Label` | Rutland, Dover |
  | `VALUE_` | Colchester |
- Text columns: `UnitName`, `Material` or `Type` give the name, `Age` the age, and `Descriptio`, `Descrip`, `UnitDesc` or `Unit_Desc` the description. Descriptions are cut at the DBF limit (200–254 characters). Several releases put only a unit name in `Descriptio` (Craftsbury `thin till`, Joes Pond `alluvium`, Londonderry, Plainfield, Burlington, Calais `lake deposits, delta of glacial Lake Winooski`), and some mix names and short descriptions in the one column (Woodstock `alluvium` next to `kame: gravel, sand & boulders`; Brandon `HOLOCENE ALLUVIAL FAN` next to full text). Each value of up to 60 characters is read as a name unless it reads `name: text`, `Name. Text` or `NAME - TEXT` (`label_max_len`, applied value by value since 2026-11-20). `map_unit_best` ranks `attribute` above `pdf_text`, so a label stored as a description would hide the report's or legend's text.
- Inline descriptions: Bolton Mountain, Brandon, Dorset, Pico Peak, Randolph, Weathersfield and Woodstock (Brandon, Dorset, Randolph and Woodstock only for some units). The rest carry codes, or codes and names, only.
- **Calais packs another release.** `CalaisTownHydroGeo.zip` contains `Proctor_Quad_Surficial.zip` (VG2019-4), which the ingester expands to `Proctor_Quad_Surficial_unz/`. Its plain-named `SurficialGeologicMapUnits` beat `CalaisContactPolygons` in the family's layer ranking, so Calais was ingested with Proctor's polygons and codes until 2026-11-20. The ranking now prefers the archive's own layer over one from a nested archive (`detect_schema._rank_match`), and Calais was re-ingested: 13 codes of its own (`Hal`, `Hst`, `Plwd`, `ar`, …).
- BarreEast (`SurficialGeologicMap.shp`), Groton and Stowe (`<Place>_MapUnitPolys.shp`) have `MapUnit` only and no family; the existing fallback picks their layer and `tag_unit_columns` their `MapUnit`.
- Other layers: isopach and potentiometric contours, recharge-potential and aquifer polygons, field stations, striae, cross-section lines, and **water-well layers** (`*WellsGSEdit*`, `Wells_*`). The well layers carry driller and owner names, and some carry a `mapunit`/`LITHCODE` per well.
- **Each zip includes the report PDF** (e.g. `VG2006-1DeSimoneWallingfordSurficialGeology.pdf`, `VG12-1WrightSurficialGeologyPicoPeakQuad.pdf`). It's the same file NGMDB links separately, when it does.

### 2022+ GeMS family
- The `VT_2022_*_1-1.zip` and `VT_*Quad_Surficial_1-1.zip` files on `dec.vermont.gov/…/OpenFile/` are GeMS submittals. The Newport zip contains **three** `.gdb` folders: `NewportQuad_GeMS.gdb`, plus `…_Topology/…TopologyCheck.gdb` and `validate/Topology.gdb`.
- The OFR page marks these entries "(USGS-GeMS Compliant)".

## Notes for the shared pipeline issues

- **#4 ingest: layer choice.** The pre-#87 ingester took the alphabetically first `.shp`, and picked wells, bedrock or aquifer layers for Monkton, Stowe, Londonderry, Dorset, Manchester and Dover. Since #87 the fallback picks the right layer in every zip, and `vt_surficial` names it explicitly. In the GeMS zips the `gems` family ignores the `Topology` / `ValidateDatabase` gdbs (they have no DMU).
- **#7 unit columns.** `vt_surficial` sets `unit_column` at ingest. The `MapUnit`-only layers outside the family (BarreEast, Groton, Stowe, and the 2021–2022 `*MapUnitPolys*.shp` sets) are left to `tag_unit_columns` (`MapUnit`).
- **#6 descriptions.** Five sources, best first in `map_unit_best`:
  - GeMS `DescriptionOfMapUnits` in the 2019+ GeMS zips (Huntington, VG2023-1..5, VG2024-1, VG2025-1..3).
  - Inline `attribute` descriptions in 7 anrmaps zips (see the family above).
  - `pdf_text` from the map sheet or report. `extract_pdf_dmu.py` reads the VGS legend layout: a bold box label, larger than the text and a few points below the first line, beside `Name. Description` (VG10-3 Craftsbury, VG2017-6 Joes Pond, VG2021-3 Roxbury, VG2022-4 Barnet). `--dataset-id` also opens the PDFs inside the dataset's zips, which is the only copy for zip-only records.
  - `pdf_ocr` from the map sheet's legend, read from the rendered page by `vgs_legend.py` (below): the scans and the kerning-split sheets that the text-layer extractor can't read.

- **Download sizes.** The issue's "~30 MB" is low. Zips range from 1.2 MB (Randolph) to 233 MB (Lincoln). Richmond (184 MB), Brookfield (160 MB), Mount Ellen (165 MB), Jeffersonville (145 MB) and Bolton Mountain (143 MB) are all over 100 MB.
- **#10.** The only Hub link NGMDB has (Pico Peak) duplicates a zip the record already links. The five Hub "GIS Data" links on the OFR page (`geodata.vermont.gov/documents/VTANR::…`, VG2022-1..5) weren't probed. `files_for_record` takes those quads' zips from the anrmaps index instead, so VGS doesn't wait on #10.

### Legends read from the rendered sheet (`vgs_legend.py`)

Two kinds of VGS sheet defeat `extract_pdf_dmu.py`:
- **Scans** with no text layer (Burlington, Colchester, Charlotte, Williston, Plainfield, Rutland, Richmond, Stowe, the VG2022-1..3 map sheets). Full-page OCR reads the text but not the small codes on coloured boxes: on Burlington it matched 1 of 11 codes.
- **Kerning-split vector sheets** whose text layer reads `Alluvia l T erra c e Deposits` and whose box labels are outlines: Groton, Woodsville, East Corinth, Barre East.

`vgs_legend.py` reads both from the rendered page (any page 1000 pt or larger):
1. **Boxes.** Runs of coloured or grey fill of legend-box size, stacked into rectangles, in a 50-dpi render; each checked at 100 dpi (a box's rows are solid, a blurred word's break between letters), with white space around it. Outlined boxes (hatched `rk`, white `t`) are added at the filled boxes' left edge and width. Boxes of one size sharing a left edge are a column.
2. **Labels.** Each box is binarised so only dark, unsaturated pixels stay black (a code on purple reads like one on white; on a dark grey box only the text is darker still) and read four ways (24 and 28 px text, with and without thickened strokes). No one setting reads every scanned label.
3. **Text.** The column beside the boxes is OCR'd at 300 dpi, up to the first blank strip over the column's height (Barre East and the VG2022 sheets set a map-symbol list to the right). Lines level with a box, down to the next box, are its entry; lines starting in the box column are group paragraphs (Colchester "Fine sand (fs) and very fine sand (vfs): …"); short age lines are headings.
4. **Codes.** Labels are matched one to one to the feature codes by an OCR-aware edit distance (case slips, `i`/`f`, `e`/`c`, `o`/`c`, a lost hyphen are cheap; a one-letter code needs the letter). The unit name's initials are a second signal (Wright's `vfs-s-c` = "Very fine sand, silt and clay"; `Haf` = Holocene "Alluvial Fan Deposits"). The 2018–2022 sheets repeat the code before the name ("Pld Glacial Lake Delta"); read at 300 dpi it outranks the box label (Mount Ellen's `Pld` and `Pid` boxes both OCR as `Pid`).
5. **Code-led legends.** Wright's 2019–2020 sheets (Stowe, Richmond) have unlabelled patches on a grey panel. When a page has no box column, the panel under "Explanation of Map Units" is OCR'd and an entry starts at each line that opens with a feature code and a capitalised name.

Units listed by name only under a group paragraph, or under a described unit that heads a group (Colchester `s` and `s-vfs` under `s-c` "Champlain Sea Clay"), take that text as their description when the two share a word; `source_locator.group` marks them. Rows are `pdf_ocr`, with `source_locator` = `{"extractor": "vgs_legend", "filereference_id", "member", "page", "bbox", "match_method", "labels"}`. A run replaces only its own rows, and only for codes nothing else describes; a `pdf_text` row whose text is kerning-split is replaced. `extract_pdf_dmu.py` leaves rows another extractor tagged alone, so a generic `--redo` doesn't wipe these.

**Validation.** On the 14 datasets whose codes another source describes (the 10 GeMS sets, and Bolton Mountain, Pico Peak, Weathersfield and Cabot with inline descriptions), `--dry-run` read 186 described legend units. All 186 name the same unit as the GeMS or attribute row for their code. The text of 7 differs: the GeMS `DescriptionOfMapUnits` of 7 of the 2022+ releases (Newport Center, Sutton, Middlesex, Mount Worcester, Warren, Waterbury, Montpelier 1:100k) gives `Haf` "Alluvial Fan Deposits" the alluvial-terrace text ("Silt, sand, and gravel deposited on terraces above the modern floodplains …"); the map sheets have the fan text ("Boulder, cobble, and pebble gravel, pebbly sand, and diamict …"). A review of the first live pass found two wrong rows (Brookfield `Pt` given the `Pl` entry, Brandon `w` given the marble outcrop text), both fixed before the second.

Not read: legends that name units without codes or descriptions (Jeffersonville plate 1, Monkton's map), and prose DMUs in reports (Wallingford, Monkton, Manchester, Jeffersonville's VG01-2). Woodstock's zip holds the VG06-4 bedrock plates under the surficial report's name.
