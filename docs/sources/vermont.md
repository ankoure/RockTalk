# Source: Vermont Geological Survey (issue #30)

48 NGMDB records, 81 links. Probed 2026-11-17. Link lists come from `rocktalk/output.json`; titles come from the NGMDB fact pages.

## How each record resolves

| Records | What the record links | Resolution |
|---|---|---|
| 17 | zip + PDF(s) | `direct_file` |
| 8 | zip only | `direct_file`. The zip contains the report PDF (see below) |
| 2 | zip + `…/groundwater/town-gw/<town>` page (Brandon `90289`, Dover `97286`) | `direct_file` for the zip. `VermontResolver` harvests the PDFs in the page body (the plates) |
| 1 | zip + ArcGIS Hub document (Pico Peak `97282`) | `direct_file` for the zip. The Hub item `36f69dfe…` is a `Document Link` to **the same** `PicoPeak_Quad_Surficial.zip`, so following it (#10) adds nothing |
| 1 | PDF only (Huntington `109157`) | `direct_file`. The OFR page also lists GIS data for this map (`OpenFile/HuntingtonQuadSurficial.zip`, 47 MB, HTTP 200), which NGMDB doesn't link. Relocation candidate (#9) |
| 2 | PDFs + the `anrmaps…/websites/geology/` index (Calais `104842`, Cabot `104844`) | PDFs via `direct_file`. The index is shared, so `VermontResolver` raises `NeedsCatalogMatch`. `catalog_match.vermont` picks `CalaisTownHydroGeo.zip` / `CabotQuadrangleSurficial.zip` |
| 17 | only the Open File Report list (`publications-gis/open-file-reports` ×10, `publication-gis/ofr` ×7, same page) | `VermontResolver` raises `NeedsCatalogMatch`. `catalog_match.vermont.files_for_record` matches all 17 by title (see below) |

All 61 distinct VGS file URLs returned HTTP 200 (HEAD). All files from the 19 catalog matches also returned 200. **Nothing here is dead or blocked.** Two records (`106030`, `107592`) link the same `JoesPond_Quad_Surficial.zip`.

`catalog_match.vermont` only computes the matches. Writing them to the database (a `catalog_entry` table, or file references keyed per record) is the framework in #9. Until that exists, `python -m catalog_match.vermont` (run from `rocktalk/`) prints the per-record file list.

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

### Schema family "VT town/quad surficial" (2006–2020 anrmaps zips)
- One polygon layer whose name contains `contact` (`contacts`, `Contacts`, `contact`, `<Place>Contacts`, `<Place>ContactPolys`, `<Place>ContactPolygons`, `Contacts_Polygons`). Newer zips have a `MapUnitPolys` layer instead.
- Unit code in `Lithcode`/`LITHCODE`/`LithCode`. Wallingford, the oldest, uses `UNIT`.
- Usually `Age` and `Descriptio` (C200–C254). The description is truncated at the DBF limit, so treat it as a short description and take the full text from the report.
- Other layers: isopach and potentiometric contours, recharge-potential and aquifer polygons, field stations, striae, cross-section lines, and **water-well layers** (`*WellsGSEdit*`, `Wells_*`). The well layers carry driller and owner names, and some carry a `mapunit`/`LITHCODE` per well.
- **Each zip includes the report PDF** (e.g. `VG2006-1DeSimoneWallingfordSurficialGeology.pdf`, `VG12-1WrightSurficialGeologyPicoPeakQuad.pdf`). It's the same file NGMDB links separately, when it does.

### 2022+ GeMS family
- The `VT_2022_*_1-1.zip` and `VT_*Quad_Surficial_1-1.zip` files on `dec.vermont.gov/…/OpenFile/` are GeMS submittals. The Newport zip contains **three** `.gdb` folders: `NewportQuad_GeMS.gdb`, plus `…_Topology/…TopologyCheck.gdb` and `validate/Topology.gdb`.
- The OFR page marks these entries "(USGS-GeMS Compliant)".

## Notes for the shared pipeline issues

- **#4 ingest: layer choice is wrong for these zips.**
  - `_discover_vector_source` takes the alphabetically first `.shp` in the tree. That picks `Bedrock_Contacts.shp` (0 records) for Monkton, `CalaisBRWellsGSEdit.shp` (wells) for Calais, `Cabot100kBedrockContactPolys.shp` for Cabot, and `BedrockOutcrops.shp` for Joes Pond. It happens to be right for Wallingford, Brandon, Burlington and Randolph.
  - For GeMS zips, `gdbs[0]` from `rglob` can be a topology-check gdb.
  - Suggested rule: prefer `*MapUnitPolys*`; then a polygon `.shp` whose name contains `contact`; skip `Topology`/`validate` gdbs.
  - Unit-polygon layer names still need confirming for the anrmaps zips not sampled: Charlotte, Colchester, Craftsbury, Dorset, Dover, Londonderry, Manchester, Plainfield, Rutland, Williston, Woodstock, Weathersfield, Bolton Mountain, Barre East, Jeffersonville, Richmond, Groton.
- **#7 unit columns.** `tag_unit_columns` now includes `lithcode`. Wallingford's `UNIT` was already a candidate.
- **#6 descriptions.**
  - Most anrmaps layers carry a description truncated at 200–254 characters.
  - Full descriptions are in the report PDF inside each zip, and for the GeMS sets in `DescriptionOfMapUnits`.
  - Burlington's `Descrip` (50 characters) is only a name.
- **Download sizes.** The issue's "~30 MB" is low. Zips range from 1.2 MB (Randolph) to 233 MB (Lincoln). Richmond (184 MB), Brookfield (160 MB), Mount Ellen (165 MB), Jeffersonville (145 MB) and Bolton Mountain (143 MB) are all over 100 MB.
- **#10.** The only Hub link NGMDB has (Pico Peak) duplicates a zip the record already links. The five Hub "GIS Data" links on the OFR page (`geodata.vermont.gov/documents/VTANR::…`, VG2022-1..5) weren't probed. `files_for_record` takes those quads' zips from the anrmaps index instead, so VGS doesn't wait on #10.
