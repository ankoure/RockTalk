# Schema crosswalk fixtures (issue #3)

One small sample per schema family in `ngmdb/detect_schema.py`, used by
`tests/test_crosswalk.py` to check that each family's crosswalk maps onto the
canonical `map_unit` columns.

| file | family | source | provenance |
|---|---|---|---|
| `gems_DescriptionOfMapUnits.csv` | gems | DMU table | **extracted**: AKDGGS PIR 2002-1C (`eagle_a1_surficial_geology_fed_gems.gdb`), first 5 rows by HierarchyKey, subset of columns |
| `ak_gems_description_of_map_units.csv` | ak_gems | DMU table | **extracted**: AKDGGS PIR 2025-5 Rooftop Ridge (`pir2025_005_rooftop_ridge_ak_gems_db.zip` / `rooftop_ridge_ak_gems.gdb`), first 5 rows by hierarchy_key, subset of columns |
| `ncgmp09_DescriptionOfMapUnits.csv` | ncgmp09 | DMU table | **extracted**: AZGS DGM-21 v3 `OroValley_ncgmp09.gdb`, first 5 rows by HierarchyKey (GeneralLithology is blank throughout the source) |
| `nps_gri_dinounit.csv` | nps_gri | `<park>unit` table | hand-written from the GRI column names seen in triage (NPS DINO 2302704) |
| `ugs_GeoUnitsAttributes.csv` | ugs | lookup CSV | hand-written from the UGS M-127DR column names; first description is >254 chars on purpose |
| `ugs_Magna_GeologicUnits.csv` | ugs | polygon attributes | **extracted**: UGS M-216DM `M216DM_Magna_GeologicUnits.shp`, first 4 units plus a second `Qf` polygon; DBF-truncated `Compositio` / `Descriptio` (cut at 254) |
| `mbmg_MapUnitPolys.csv` | mbmg | polygon attributes | hand-written from MBMG OF-450 shapefile column names; `Qal` repeated to exercise per-unit collapsing |
| `mbmg_belt_legacy_MapUnitPolys.csv` | mbmg | polygon attributes | **extracted**: MBMG OF-450 `belt_legacy.gdb` / `MapUnitPolys` (gdb column names), `Qal` twice plus GeoAge-typed `*Mab` and `p_gg`; `MapUnitDesc` is empty in the source |
| `mbmg_arcinfo_paradise_valley_PAL.csv` | mbmg_arcinfo | polygon attributes | **extracted**: MBMG OF-480 `paradise_valley_50k/contacts.e00` polygon attributes (read from LAB), including MBMG's `&`/`@`/`^` age stand-ins and a `POLYCODE` that differs from `MBMG_CODE` |
| `lgs_Ball_Surface_Geology.csv` | lgs | polygon attributes | **extracted**: LGS Ball 7.5' quad (`3109237_Ball_Surface_Geology/Ball_Surface_Geology.shp`, NGMDB 84351), first polygon of 5 units plus a second `Ha` and the undescribed `Open Water` |
| `sdgs_Jolly_Geology.csv` | sdgs | polygon attributes | **extracted**: SDGS GQ24K-38 `Jolly.gdb` / `Jolly_Geology`, first 5 distinct units |
| `dogami_legacy_map_polygons.csv` | dogami_legacy | polygon attributes | **extracted**: DOGAMI GMS-112 `Map/Shp/map_polygons.dbf`, first 5 distinct units |
| `isgs_gmdm_Geo_Unit_Legend_Tb.csv` | isgs_gmdm | legend table | **extracted**: ISGS IGQ Elgin-SG (`elgin-sg.zip` / `IGQElginSG.mdb`, via `ogr2ogr -f CSV`), units `c`, `h`, `h(w)`, `water`, `dg/h`; GUUID/LastUpdate/UpdatedBy columns dropped |
| `usgs_arcinfo_cudd_polygons.csv` | usgs_arcinfo | polygon attributes | hand-written from the USGS OF 2006-1276 `cudd_polygons` layout (PAT columns + PTYPE) |
| `cgs_geo_poly_sr217_geo_poly.csv` | cgs_geo_poly | polygon attributes | **extracted**: CGS SR 217 `socal_Q_surficial_deposits.gdb` / `geo_poly` (portal item 620cf23f53ac450799faee98b1162df8), first 4 distinct units plus a repeat of `Tsh`; `Tss`'s name keeps its trailing space |
| `vt_surficial_PicoPeak_contact.csv` | vt_surficial | polygon attributes | **extracted**: VGS VG12-1 `PicoPeak_Quad_Surficial.zip` / `contact.shp`, 4 units (`Qt` twice). The stray `q`s (`Quatqernary`) are in the source |
| `vt_surficial_Craftsbury_Contacts.csv` | vt_surficial | polygon attributes | **extracted**: VGS VG10-3 `Craftsbury_Town_Surficial.zip` / `Contacts.shp`, 4 units; `Descriptio` holds unit names only |
| `vt_surficial_Weathersfield_Contacts_Polygon.csv` | vt_surficial | polygon attributes | **extracted**: VGS VG2017-5 `Weathersfield_Surficial.zip` / `Contacts_Polygon.shp`, 3 units |
| `usgs_qga_geopoly.csv` | usgs_qga | polygon attributes | **extracted**: USGS I-1420 (NK-16) Chicago sheet, `chicagoAV.zip` / `geopoly.dbf`, the first 5 distinct non-water units plus a repeat of `tl` (`f` has no label) |
| `fgs_Stratigraphic_Geology.csv` | fgs | polygon attributes | **extracted**: FGS_PUBLIC/MapServer/6 (Map Series 146 statewide geology, #25), 5 of its 37 units, geometry dropped |
| `wa_surface_24k_dmu.csv` | wa_surface | unit table | **extracted**: Washington GS `ger_portal_surface_geology_24k.zip` / `WGS_Surface_Geology_24k.gdb` / `SURFACE_24K_DMU`: `Qa` and `Qp` of GM 61 (McMurray) and `Qa` of MS 2017-03 on its three quads; GLOBALID dropped |

Replace the hand-written files with real extracts when the sample archives are downloaded.
