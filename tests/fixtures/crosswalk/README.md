# Schema crosswalk fixtures (issue #3)

One small sample per schema family in `ngmdb/detect_schema.py`, used by
`tests/test_crosswalk.py` to check that each family's crosswalk maps onto the
canonical `map_unit` columns.

| file | family | source | provenance |
|---|---|---|---|
| `gems_DescriptionOfMapUnits.csv` | gems | DMU table | **extracted**: AKDGGS PIR 2002-1C (`eagle_a1_surficial_geology_fed_gems.gdb`), first 5 rows by HierarchyKey, subset of columns |
| `ncgmp09_DescriptionOfMapUnits.csv` | ncgmp09 | DMU table | **extracted**: AZGS DGM-21 v3 `OroValley_ncgmp09.gdb`, first 5 rows by HierarchyKey (GeneralLithology is blank throughout the source) |
| `nps_gri_dinounit.csv` | nps_gri | `<park>unit` table | hand-written from the GRI column names seen in triage (NPS DINO 2302704) |
| `ugs_GeoUnitsAttributes.csv` | ugs | lookup CSV | hand-written from the UGS M-127DR column names; first description is >254 chars on purpose |
| `mbmg_MapUnitPolys.csv` | mbmg | polygon attributes | hand-written from MBMG OF-450 column names; `Qal` repeated to exercise per-unit collapsing |
| `sdgs_Jolly_Geology.csv` | sdgs | polygon attributes | **extracted**: SDGS GQ24K-38 `Jolly.gdb` / `Jolly_Geology`, first 5 distinct units |
| `dogami_legacy_map_polygons.csv` | dogami_legacy | polygon attributes | **extracted**: DOGAMI GMS-112 `Map/Shp/map_polygons.dbf`, first 5 distinct units |
| `usgs_arcinfo_cudd_polygons.csv` | usgs_arcinfo | polygon attributes | hand-written from the USGS OF 2006-1276 `cudd_polygons` layout (PAT columns + PTYPE) |
| `vt_surficial_PicoPeak_contact.csv` | vt_surficial | polygon attributes | **extracted**: VGS VG12-1 `PicoPeak_Quad_Surficial.zip` / `contact.shp`, 4 units (`Qt` twice). The stray `q`s (`Quatqernary`) are in the source |
| `vt_surficial_Craftsbury_Contacts.csv` | vt_surficial | polygon attributes | **extracted**: VGS VG10-3 `Craftsbury_Town_Surficial.zip` / `Contacts.shp`, 4 units; `Descriptio` holds unit names only |
| `vt_surficial_Weathersfield_Contacts_Polygon.csv` | vt_surficial | polygon attributes | **extracted**: VGS VG2017-5 `Weathersfield_Surficial.zip` / `Contacts_Polygon.shp`, 3 units |

Replace the hand-written files with real extracts when the sample archives are downloaded.
