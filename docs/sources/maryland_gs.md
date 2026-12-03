# Maryland Geological Survey (#40)

22 NGMDB records. 20 link the shared quadrangle catalog page `publications/data_pages/quadrangle_geo.html`; PR #49's catalog matcher gives each one its own PDF and GIS zip. The other 2 link their own `map_pages/*` page. All 22 records reach downloaded files.

This document covers what happened after download, using a dry run of the ingester on all 22 datasets (2026-11-19).

## Archive layouts

MGS has published its GIS data in five layouts. Each needed something different.

### 1. ArcInfo coverages, 2005–2009 (Middletown, Keedysville, Myersville, Funkstown)

`<QUAD>_<year>_<v>.zip` holds:

- `ArcGIS_files/<QUAD>83/...` binary coverages and `e00_files/e00GEO/<quad>_geo.e00`, read as the `PAL` layer.
- `MetadataTxt/` (or `Metadata/`): FGDC metadata in indented-text form.
- `Geologic_text/<quad>_gtext.pdf` (or `_gtxt.pdf`): the map's description of map units as a stand-alone PDF of about 45 KB.

The issue expected `Geologic_text/*_text.txt`, as in BENED. In these four zips the file is a PDF.

`PAL` items:

| item | holds |
|---|---|
| `UNIT_LABEL` | unit code in ASCII (`Ch`, `Ccm`, `Zcp1`). Keedysville also has overlay labels: `Q on Ce` (a Quaternary veneer on Ce) and `water CZl` (water over CZl) |
| `ANNO_LABEL` | the same code as typed in the GeoAge font (`_cm` is Ccm) |
| `UNIT_NAME`, `LITH_ABBREV`, `COA_ID`, `GEOMAP_ID` | unit name, lithology abbreviation, and MGS ids |

There is no schema family for this layout. The unit column is whichever column a sidecar describes best:

- `UNIT_LABEL` for Middletown, Myersville and Funkstown.
- `ANNO_LABEL` for Keedysville. Its `UNIT_LABEL` overlays cover only part of the codes, while `ANNO_LABEL` codes now normalise (see below).

Descriptions come from two places:

- **FGDC enumerated domains** of `UNIT_LABEL` (`*_crsa.txt`, `*_geo.txt`), stored as `fgdc_metadata`. These give the age and name only ("Cambrian, Conococheague Formation, middle member").
- **The geologic-text PDF**, stored as `lookup_table`, which ranks above `fgdc_metadata`. These are full descriptions with name and age.

The PDF layout is a `[code]` line, a bold name line, then the description. Age headings such as `(Cambrian)` apply to the units below them. A bold line with no code is a parent unit, and it ends the unit above it. One entry can carry several codes: `[Zcr] [Zcrf] [Zcrp]`.

Codes are set in MGS's `AAAGESLight` font. It uses the GeoAge keyboard map, plus `\` for Cambrian: Middletown writes `[\h]`, the others write `[_h]`.

### 2. ESRI Geologic Mapping Template gdbs, 2013–2014 (Mason-Dixon, Hagerstown, Clear Spring, Williamsport)

`ArcGIS_Files/database/<Quad>.gdb` follows the NCGMP09 layout and has `DescriptionOfMapUnits`. The NCGMP09 family is detected, or `gems_partial` when there is no `StandardLithology`.

**Watch out:** in these gdbs, `MapUnitPolys.MapUnit` holds the unit **name** ("Rockdale Run Formation"). The code is in `MapUnitAbbrev` (`Orr`), and `Label` holds the code as typed in GeoAge. The DMU's `MapUnit` holds the code.

The ingester now uses the polygon column the DMU codes actually match, which is `MapUnitAbbrev`. Before this change:

- Mason-Dixon matched 0 of 10 codes.
- Hagerstown joined only by name, through a shapefile copy of the DMU.

The gdbs also hold a bedrock `MapUnitPolys` and a surficial `SurfaceGeologyPolys`. The family picks `MapUnitPolys`.

The Clear Spring and Williamsport zips also ship ESRI's template under `ArcGIS_Files/documentation/ESRI_Geology_Template/`. That includes `MountBakerExample/MountBaker.gdb`, a Washington State example with 2,765 polygons. Because it had more polygons than the quadrangle's own gdb, it won the selection, and **both datasets were serving Mount Baker polygons**.

The inventory now skips containers under any `*Template*` or `*Example*` folder. A container that is itself named like `*_template.gdb` is still read.

### 3. Western Maryland regional map, 2013 (`103627`)

`WesternMDGeologicMapGISV1_2.zip` holds `database/WesternMDGeology.gdb`. It uses the NCGMP09 layout, but `DescriptionOfMapUnits` is **empty**.

The descriptions are in two other places, both keyed by `Label` (`IPa`):

- the gdb table `MapUnitImportXLS`;
- `Documents/GeologicUnitDescriptionsfoArcGIS.xls`.

The polygons carry:

- `MapUnitAbbrev`: the code, with Pennsylvanian units typed in GeoAge (`*a`, which is IPa);
- `MapUnit`: the name.

Joining on the name misses 3 of 27 units on spelling: "Keefer Formation" vs "Keefer Sandstone", "Marcellis" vs "Marcellus", and "Tuscarora Formation" vs "Tuscarora Sandstone".

Now, when a family's DMU has no codes, a sidecar that describes another column better picks the unit column. A leading GeoAge glyph is also mapped (`*a` → `IPa`). Together these give a 27/27 join on `MapUnitAbbrev`.

`WMDGeoMapShapeFilesV1_2.zip` and the KML zip are exports of the same map.

### 4. Accident–McHenry, 2019 (`111979`)

`Accident-McHenry.gdb` uses a custom layout:

- `QuaternaryPoly` (`formation`, `DSCRPTN`)
- `FormationPoly` (`formation`, `age`)
- the table `AccidentMcHenryDMU` (`MapUnit`, `Name`, `description`, `age`)

No family matches. The surficial-first rule (#87) picks `QuaternaryPoly`. The DMU table is now found because non-spatial tables in the selected gdb are sidecar candidates.

### 5. GeMS, 2021–2025 (Cecilton, New Windsor, Union Bridge, and the 2025 quads)

These are standard GeMS. They are ingested as `gems` with `DescriptionOfMapUnits`, plus a names-check workbook and FGDC metadata as sidecars.

## Per-record outcome

Coverage here means codes on the selected polygons with a description, as defined by the #7 coverage view. "Before" is the live DB before the re-ingest; "After" is the live DB after it (2026-11-19).

| NGMDB id | Record | Layout | Layer · unit column | Before | After |
|---|---|---|---|---|---|
| 78123 | Middletown | 1 | `middl_geo.e00` PAL · `UNIT_LABEL` | 4/4, on `middl_quat` (Quaternary overlay, 108 polygons; an older ingest) | **24/24** (PDF text) |
| 87560 | Keedysville + part Shepherdstown, Harpers Ferry, Charles Town | 1 | `kshc_geo.e00` PAL · `ANNO_LABEL` | no unit column | **28/28** (PDF text) |
| 87564 | Myersville + part Smithsburg | 1 | `mysm_geo.e00` PAL · `UNIT_LABEL` | no unit column | **26/26** (PDF text) |
| 100879 | Funkstown (geology) | 1 | `funks_geo.e00` PAL · `UNIT_LABEL` | no unit column | **21/21** (PDF text) |
| 100880 | Funkstown (karst) | 1 | same zip as 100879 | no unit column | **21/21** |
| 100873 | Clear Spring + part Hedgesville | 2 | `ClearSpringGeo.gdb` · `MapUnitAbbrev` | **Mount Baker, WA** polygons | **25/26** (`Dmn` on the polygons; the DMU has `Dnm`) |
| 100874 | Williamsport | 2 | `WilliamsportGeology.gdb` · `MapUnitAbbrev` | **Mount Baker, WA** polygons | **13/13** |
| 100877 | Mason-Dixon | 2 | `MasonDixonGeology.gdb` · `MapUnitAbbrev` | 0/10 | **10/10** |
| 100878 | Hagerstown | 2 | `HagerstownQuad.gdb` · `MapUnitAbbrev` | 8/8, joined by name | **8/8**, by code |
| 103627 | Garrett, Allegany, western Washington | 3 | `WesternMDGeology.gdb` · `MapUnitAbbrev` | 0/27 | **27/27** (XLS) |
| 111979 | Accident and McHenry | 4 | `QuaternaryPoly` · `formation` | no unit column | **3/4** (see below) |
| 115717 | Cecilton (open file) | 5 | GeMS | 13/14 | 14/14 |
| 117214 | New Windsor | 5 | GeMS | 17/17 | 17/17 |
| 117215 | Union Bridge | 5 | GeMS | 21/21 | 21/21 |
| 119119 | Sang Run | 5 | GeMS | 8/8 | 8/8 |
| 119120 | Friendsville | 5 | GeMS | 9/9 | 9/9 |
| 119121 | Oakland | 5 | GeMS | 12/12 | 12/12 |
| 119122 | Garrett and Allegany counties | 5 | GeMS | 22/22 | 22/22 |
| 119123 | Germantown | 5 | GeMS | 17/18 | 18/18 |
| 119124 | Damascus | 5 | GeMS | 13/13 | 13/13 |
| 119125 | Sykesville | 5 | GeMS | 16/16 | 16/16 |
| 119126 | Littlestown | 5 | GeMS | 14/14 | 14/14 |

**Totals:**

- All 22 records are downloaded and ingested.
- 21 of 22 reach 90% or more of codes with descriptions.
- Across all MGS datasets, 370 of 372 codes (99.5%) have descriptions.
- Every `map_unit` row has `description_source` and `source_locator`.

## Known gaps

- **Accident–McHenry, 75%.** The polygons separate `Qcl` (landslide) from `Qc` (colluvium). The publisher's DMU has a single `Qc` "Colluvium/Landslide" and no `Qcl`.
- **Bedrock or Quaternary layer.** A dataset holds one layer, and #87 ranks surficial geology first.
  - Accident–McHenry's layer is named `QuaternaryPoly`, which gets the surficial hint, so the dataset holds the Quaternary deposits (60 polygons) rather than `FormationPoly` (bedrock).
  - The legacy quads' Quaternary coverage is named `<quad>_quat`, which gets no hint, so those datasets hold the full bedrock map (`<quad>_geo`). The Quaternary overlay covers only stream valleys and foot slopes.
  - Both follow the current rules. Which one MGS datasets should hold is the open per-layer question in `docs/next_steps.md` §8.
- **Funkstown karst (100880).** It shares the geology zip with 100879, so it gets the geology polygons. The karst features (`funks_kst`) are points and polygons that are not map units.
- **Clear Spring `Dmn`.** It looks like a typo for `Dnm` (Needmore–Marcellus) on 2 polygons. It is left unmatched rather than guessed.

## Re-ingest

```
-- the 22 MGS dataset ids; NULL, not '' ('' means "reviewed, no unit column")
UPDATE dataset SET status = 'pending', attempts = 0, unit_column = NULL WHERE id IN (...);
uv run python rocktalk/ingest/ingest_features.py --dataset-id <id> ...
uv run python rocktalk/units/harmonize_units.py run --dataset-id <id>   # once per dataset
```

- **Clear `unit_column` first.** A re-ingest keeps a `unit_column` set earlier whenever the new layer still has that column, so that a tagged or hand-set choice survives. Before #40, these datasets held `MapUnit` (Mount Baker's column, and the family default) and `ANNO_LABEL` (Middletown's old `middl_quat` layer). Kept, those columns gave 0% and 75% coverage.
- **2026-11-19 live run.** The first pass kept them, and six datasets were fixed afterwards: their `unit_column` was set to the ingester's choice, then `unit_coverage.py --refresh --dataset <id>` was run.
- **`--dataset-id`.** It claims only the listed rows, so pending rows that other work has queued are left alone. It does not stop *other* sessions' unscoped workers from taking these rows while they are pending. Check `ps` for `ingest_features.py` first.
