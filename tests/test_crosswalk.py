"""Schema-family crosswalk onto canonical map_unit columns (issue #3).

One fixture per family in tests/fixtures/crosswalk/ (see its README for
provenance). Unit-table families go through ``read_dmu.map_rows``;
polygon-attribute families through ``read_dmu.units_from_attributes``.
"""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
import pytest
from shapely.geometry import box

import detect_schema as ds
import ingest_features as ing
import read_dmu


FIX = Path(__file__).parent / "fixtures" / "crosswalk"


def _csv(name: str) -> pd.DataFrame:
    return pd.read_csv(FIX / name, dtype=str, keep_default_na=False)


def test_every_family_has_a_crosswalk_and_fixture():
    assert {f.name for f in ds.FAMILIES} >= {
        "gems", "ncgmp09", "usgs_arcinfo", "nps_gri", "ugs", "mbmg", "sdgs", "dogami_legacy",
    }
    for fam in ds.FAMILIES:
        cols = fam.columns or fam.attribute_columns
        assert "unit_code" in cols, fam.name
        assert set(cols) <= set(ds.CANONICAL_COLUMNS), fam.name
        if fam.name != "gems_partial":   # shares the gems DMU crosswalk
            assert list(FIX.glob(f"{fam.name}_*.csv")), f"no fixture for {fam.name}"


def test_crosswalk_rows_registry_shape():
    rows = ds.crosswalk_rows()
    by = {(r["schema_family"], r["source_column"]): r for r in rows}
    assert by[("gems", "Description")]["canonical_column"] == "description"
    assert by[("gems", "Description")]["description_source"] == "gems_dmu"
    assert by[("ugs", "Genesis")]["canonical_column"] == "geomaterial"
    assert by[("dogami_legacy", "UNIT_DESCR")]["description_source"] == "attribute"
    assert by[("dogami_legacy", "UNIT_DESCR")]["source_kind"] == "polygon"
    assert {r["schema_family"] for r in rows} == {f.name for f in ds.FAMILIES}


# ---------------------------------------------------------------------------
# Unit-table families
# ---------------------------------------------------------------------------

def test_gems_akdggs_dmu_fixture():
    rows = read_dmu.map_rows(_csv("gems_DescriptionOfMapUnits.csv"), ds.FAMILY_BY_NAME["gems"])
    assert len(rows) == 5
    assert [r["unit_code_norm"] for r in rows] == [None, None, "Qa", "Qaf", "Qat3"]
    assert rows[0]["name"] == "UNCONSOLIDATED DEPOSITS"
    assert rows[0]["paragraph_style"] == "dmu, heading"
    qa = rows[2]
    assert qa["name"] == "ALLUVIUM OF MODERN STREAM CHANNELS"
    assert qa["hierarchy_key"] == "01-01-01"
    assert qa["description"] and qa["age_text"] and qa["geomaterial"]


def test_ncgmp09_azgs_dgm21_fixture():
    rows = read_dmu.map_rows(_csv("ncgmp09_DescriptionOfMapUnits.csv"), ds.FAMILY_BY_NAME["ncgmp09"])
    assert [r["unit_code_norm"] for r in rows] == [None, "Qy", "Qyd", "Qiy", "Qi3"]
    assert rows[0]["name"] == "Piedmont Alluvium"
    assert rows[0]["paragraph_style"] == "Heading"
    qyd = rows[2]
    assert qyd["age_text"] == "Holocene to latest Pleistocene"
    assert qyd["hierarchy_key"] == "0001.0002"
    assert qyd["description"]
    # DGM-21 leaves GeneralLithology blank; the GeneralLithology -> geomaterial
    # mapping is covered in test_ingest_schema.test_ncgmp09_detected_and_lithology_mapped.
    assert qyd["geomaterial"] is None


def test_nps_gri_fixture():
    rows = read_dmu.map_rows(_csv("nps_gri_dinounit.csv"), ds.FAMILY_BY_NAME["nps_gri"])
    assert len(rows) == 5
    jm = next(r for r in rows if r["unit_code_norm"] == "Jm")
    assert (jm["name"], jm["age_text"], jm["geomaterial"]) == (
        "Morrison Formation", "Upper Jurassic", "Mudstone")
    assert jm["description"] is None    # GRI descriptions are in the PDF


def test_ugs_fixture_keeps_full_description():
    df = _csv("ugs_GeoUnitsAttributes.csv")
    rows = read_dmu.map_rows(df, ds.FAMILY_BY_NAME["ugs"])
    assert len(rows) == 5
    assert len(rows[0]["description"]) > 254
    assert rows[0]["description"] == df.loc[0, "Description"]
    assert rows[-1]["geomaterial"] == "sandstone; shale"   # empty Genesis dropped


# ---------------------------------------------------------------------------
# Polygon-attribute families
# ---------------------------------------------------------------------------

def test_mbmg_fixture_collapses_polygons_per_unit():
    units = read_dmu.units_from_attributes(
        _csv("mbmg_MapUnitPolys.csv"), ds.FAMILY_BY_NAME["mbmg"], "MapUnitPolys")
    assert [u["unit_code_norm"] for u in units] == ["Qal", "Qgt", "Tcs", "Kmr"]
    qal = units[0]
    assert qal["name"] == "Alluvium"
    assert qal["age_text"] == "Holocene"           # via the MapUnitA_* glob
    assert qal["description"].startswith("Gravel, sand and silt")
    assert qal["description_source"] == "attribute"
    assert qal["source_locator"] == {"layer": "MapUnitPolys", "column": "MapUnit", "polygons": 2}


def test_sdgs_jolly_fixture():
    units = read_dmu.units_from_attributes(
        _csv("sdgs_Jolly_Geology.csv"), ds.FAMILY_BY_NAME["sdgs"], "Jolly_Geology")
    assert len(units) == 5
    assert units[0]["unit_code_raw"] == "Jgs"
    assert units[0]["name"] == "Gypsum Spring"
    assert all(u["description"] is None for u in units)


def test_dogami_gms112_fixture():
    units = read_dmu.units_from_attributes(
        _csv("dogami_legacy_map_polygons.csv"), ds.FAMILY_BY_NAME["dogami_legacy"],
        "map_polygons")
    assert [u["unit_code_norm"] for u in units] == ["Tba", "Qs", "Tms", "Qap", "Tvc"]
    tba = units[0]
    assert tba["name"] == "Tertiary basaltic andesite"     # INFORMAL_N; formation blank
    assert tba["age_text"] == "Pliocene"
    assert tba["description"].startswith("Gray- or reddish-brown-weathering")


def test_usgs_arcinfo_fixture_codes_only():
    units = read_dmu.units_from_attributes(
        _csv("usgs_arcinfo_cudd_polygons.csv"), ds.FAMILY_BY_NAME["usgs_arcinfo"],
        "cudd_polygons")
    assert [u["unit_code_norm"] for u in units] == ["Qal", "Qls", "Tv", "Kg"]
    assert units[0]["source_locator"]["polygons"] == 2
    assert all(u["name"] is None for u in units)


def test_vt_surficial_lithcode_fixture():
    units = read_dmu.units_from_attributes(
        _csv("vt_surficial_PicoPeak_contact.csv"), ds.FAMILY_BY_NAME["vt_surficial"], "contact")
    assert [u["unit_code_norm"] for u in units] == ["Qt", "Haf", "Qk", "Hal"]
    qt = units[0]
    assert qt["age_text"] == "Quatqernary"           # as in the source
    assert qt["description"].startswith("Unsortqed, dense, heterogeneous mixture")
    assert qt["description"].endswith("in some areas. Includes")   # cut at the DBF limit
    assert qt["name"] is None
    assert qt["source_locator"] == {"layer": "contact", "column": "Lithcode", "polygons": 2}


def test_vt_surficial_short_descriptions_are_names():
    # Craftsbury's Descriptio holds 'till', 'thin till': unit names, which
    # must not stand in for the descriptions in the report.
    units = read_dmu.units_from_attributes(
        _csv("vt_surficial_Craftsbury_Contacts.csv"), ds.FAMILY_BY_NAME["vt_surficial"],
        "Contacts")
    assert [(u["unit_code_norm"], u["name"], u["description"]) for u in units] == [
        ("Pt", "till", None), ("Ptt", "thin till", None),
        ("Pic", "ice-contact deposit", None), ("Hwp", "wetland", None),
    ]
    assert units[0]["source_locator"]["column"] == "LithCode"


def test_vt_surficial_unitcode_fixture():
    units = read_dmu.units_from_attributes(
        _csv("vt_surficial_Weathersfield_Contacts_Polygon.csv"),
        ds.FAMILY_BY_NAME["vt_surficial"], "Contacts_Polygon")
    qal = units[0]
    assert (qal["unit_code_norm"], qal["name"]) == ("Qal", "Alluvium")
    assert qal["description"].startswith("Modern stream sediments")
    assert qal["source_locator"]["column"] == "UnitCode"


@pytest.mark.parametrize("fields, expected", [
    (("OPEN_FILE_", "LITHCODE", "DESCRIPTIO"), "LITHCODE"),
    (("SURFICIAL_", "SURFICIAL1", "UNIT", "MAJOR_UNIT"), "UNIT"),   # Wallingford
    (("MapUnit", "Label", "Notes"), "MapUnit"),                      # Groton, Stowe
    (("Id", "Material", "Label"), "Label"),                          # Rutland
    (("SURFICIAL_", "SURFICIA_1", "VALUE_"), "VALUE_"),              # Colchester
    (("Id", "Thickness"), None),
])
def test_vt_surficial_unit_column_choice(fields, expected):
    assert ds.FAMILY_BY_NAME["vt_surficial"].unit_column_in(fields) == expected


@pytest.mark.parametrize("name, hit", [
    ("contacts", True), ("Contacts", True), ("contact", True), ("MonktonContacts", True),
    ("Contacts_Polygons", True), ("Contacts_Polygon", True), ("CalaisContactPolygons", True),
    ("CabotContactPolys", True), ("SurficialUnits", True), ("SurficialGeologicMapUnits", True),
    ("Cabot100kBedrockContactPolys", False), ("Bedrock_Contacts", False),
    ("ContactsAndFaults", False), ("hydrogeologic_unit", False),
])
def test_vt_surficial_polygon_names(name, hit):
    fam = ds.FAMILY_BY_NAME["vt_surficial"]
    assert bool(fam.polygon.match(ds.normalize_name(name))) is hit


def test_attribute_collapse_prefers_longest_description_and_common_name():
    fam = ds.FAMILY_BY_NAME["dogami_legacy"]
    df = pd.DataFrame({
        "UNIT": ["Qal", "Qal", "Qal", None],
        "INFORMAL_N": ["Alluvium", "Alluvium", "alluvium (typo)", "orphan"],
        "UNIT_DESCR": ["Sand", "Sand and gravel, cut at 250", None, "x"],
    })
    (u,) = read_dmu.units_from_attributes(df, fam, "map_polygons")
    assert u["name"] == "Alluvium"
    assert u["description"] == "Sand and gravel, cut at 250"
    assert u["source_locator"]["polygons"] == 3


def test_family_without_attribute_crosswalk_yields_nothing():
    assert read_dmu.units_from_attributes(
        pd.DataFrame({"MapUnit": ["Qal"]}), ds.FAMILY_BY_NAME["gems"], "MapUnitPolys") == []


# ---------------------------------------------------------------------------
# End to end through the ingester (no DB)
# ---------------------------------------------------------------------------

def _layer_from_fixture(csv_name: str, dest: Path, layer: str | None) -> Path:
    df = _csv(csv_name)
    geoms = [box(500_000 + i * 10, 4_500_000, 500_009 + i * 10, 4_500_009) for i in range(len(df))]
    gdf = gpd.GeoDataFrame(df, geometry=geoms, crs=26910)
    if layer:   # File GDB: no 10-character field-name limit
        pyogrio.write_dataframe(gdf, dest, layer=layer, driver="OpenFileGDB")
    else:
        pyogrio.write_dataframe(gdf, dest)
    return dest


@pytest.mark.parametrize("csv_name,container,layer,family,n_units", [
    ("dogami_legacy_map_polygons.csv", "map_polygons.shp", None, "dogami_legacy", 5),
    # SDGS ships File GDBs; a shapefile would cut Formation_Symbol to 10 chars.
    ("sdgs_Jolly_Geology.csv", "Jolly.gdb", "Jolly_Geology", "sdgs", 5),
    ("mbmg_MapUnitPolys.csv", "MapUnitPolys.shp", None, "mbmg", 4),
    ("usgs_arcinfo_cudd_polygons.csv", "cudd_polygons.shp", None, "usgs_arcinfo", 4),
    ("vt_surficial_PicoPeak_contact.csv", "contact.shp", None, "vt_surficial", 4),
])
def test_ingest_attribute_family_produces_attribute_units(
        tmp_path, csv_name, container, layer, family, n_units):
    d = tmp_path / "pub"
    d.mkdir()
    _layer_from_fixture(csv_name, d / container, layer)
    res = ing.ingest_local([d])
    assert res.selection.family.name == family
    assert len(res.units) == n_units
    assert {u["description_source"] for u in res.units} == {"attribute"}
    assert res.units[0]["source_locator"]["container"] == container


class _RecordingConn:
    def __init__(self):
        self.calls = []

    def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params))


def test_write_map_units_uses_attribute_source():
    fam = ds.FAMILY_BY_NAME["dogami_legacy"]
    units = read_dmu.units_from_attributes(
        _csv("dogami_legacy_map_polygons.csv"), fam, "map_polygons")
    conn = _RecordingConn()
    ing._write_map_units(conn, "ds-1", "fr-1", fam, units)
    deletes = [p for sql, p in conn.calls if "DELETE FROM map_unit" in sql]
    inserts = [p for sql, p in conn.calls if "INSERT INTO map_unit" in sql]
    assert deletes == [{"did": "ds-1", "src": "attribute"}]
    assert len(inserts) == 5
    assert {p["description_source"] for p in inserts} == {"attribute"}
    assert {p["schema_family"] for p in inserts} == {"dogami_legacy"}
    assert json.loads(inserts[0]["source_locator"])["layer"] == "map_polygons"


def test_vt_surficial_unit_polygons_beat_the_bedrock_and_aquifer_layers(tmp_path):
    # A Vermont town zip: the contacts polygons sit next to aquifer and
    # bedrock polygon layers that also carry a LithCode.
    d = tmp_path / "pub"
    d.mkdir()
    _layer_from_fixture("vt_surficial_Craftsbury_Contacts.csv", d / "Contacts.shp", None)
    _layer_from_fixture("vt_surficial_Craftsbury_Contacts.csv", d / "hydrogeologic_unit.shp", None)
    _layer_from_fixture("vt_surficial_Craftsbury_Contacts.csv",
                        d / "Cabot100kBedrockContactPolys.shp", None)
    res = ing.ingest_local([d])
    assert res.selection.family.name == "vt_surficial"
    assert res.selection.polygon.name == "Contacts"
    assert res.unit_column == "LithCode"
    assert [u["name"] for u in res.units] == ["till", "thin till", "ice-contact deposit", "wetland"]
