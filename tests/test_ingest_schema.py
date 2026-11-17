"""Schema detection, layer selection, DMU reading and CRS handling (#4).

Fixtures are built on the fly with pyogrio (OpenFileGDB / shapefile / CSV),
so no network or database is needed. Set GEMS_SAMPLES_DIR to also run the
acceptance checks against the real sample archives (see bottom of file).
"""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
import pytest
from shapely.geometry import LineString, box

import detect_schema as ds
import ingest_features as ing
import read_dmu


UTM = 26910  # NAD83 / UTM 10N
X0, Y0 = 500_000, 4_500_000


def _polys(n, crs=UTM, x0=X0, y0=Y0, **cols):
    geoms = [box(x0 + i * 10, y0, x0 + i * 10 + 9, y0 + 9) for i in range(n)]
    return gpd.GeoDataFrame(cols or {"MapUnit": [f"Q{i}" for i in range(n)]},
                            geometry=geoms, crs=crs)


def _lines(n, crs=UTM):
    return gpd.GeoDataFrame({"Type": ["contact"] * n},
                            geometry=[LineString([(X0, Y0 + i), (X0 + 5, Y0 + i)]) for i in range(n)],
                            crs=crs)


def _gdb(path: Path, layers: dict) -> Path:
    for name, df in layers.items():
        pyogrio.write_dataframe(df, path, layer=name, driver="OpenFileGDB")
    return path


def _dmu(rows=None):
    rows = rows or [
        {"MapUnit": None, "Name": "SURFICIAL DEPOSITS", "ParagraphStyle": "DMUHeading1"},
        {"MapUnit": "Qal", "Name": "Alluvium", "Age": "Holocene",
         "Description": "Sand and gravel. " * 40, "GeoMaterial": "Alluvial sediment",
         "ParagraphStyle": "DMUUnit1"},
        {"MapUnit": "Qc", "Name": "Colluvium", "Age": "Pleistocene",
         "Description": "Diamicton", "ParagraphStyle": "DMUUnit1"},
    ]
    return pd.DataFrame(rows)


def _zip_dir(src: Path, dest: Path) -> Path:
    with zipfile.ZipFile(dest, "w") as zf:
        for p in sorted(src.rglob("*")):
            zf.write(p, p.relative_to(src.parent))
    return dest


@pytest.fixture
def gems_archive(tmp_path):
    """Outer zip -> nested GeMS db zip + basemap gdb + stray convert.py."""
    build = tmp_path / "build"
    pkg = build / "pkg"
    pkg.mkdir(parents=True)
    _gdb(pkg / "quad_gems.gdb", {
        "MapUnitPolys": _polys(3),
        "ContactsAndFaults": _lines(4),
        "T_1_DirtyAreas": _polys(50),               # bigger, must never win
        "CSAMapUnitPolys": _polys(20),              # cross section
        "DescriptionOfMapUnits": _dmu(),
        "GeoMaterialDict": pd.DataFrame({"GeoMaterial": ["Alluvial sediment"]}),
        "DataSources": pd.DataFrame({"Source": ["x"]}),
    })
    inner = _zip_dir(pkg / "quad_gems.gdb", build / "quad_gems_db_pkg.zip")

    outer_src = build / "outer"
    outer_src.mkdir()
    (outer_src / "quad_gems_db_pkg.zip").write_bytes(inner.read_bytes())
    _gdb(outer_src / "VECTOR_Quad_7_5_Min_GDB.gdb", {
        "MapUnitPolys": _polys(500),                 # basemap gdb, must be skipped
        "Roads": _lines(10),
    })
    sentinel = tmp_path / "EXECUTED"
    (outer_src / "convert.py").write_text(f"open({str(sentinel)!r}, 'w').write('x')\n")
    outer = tmp_path / "pub.zip"
    with zipfile.ZipFile(outer, "w") as zf:
        for p in sorted(outer_src.rglob("*")):
            zf.write(p, p.relative_to(outer_src))
    return outer, sentinel


# ---------------------------------------------------------------------------
# Name matching
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name,sig,expected", [
    ("MapUnitPolys", "mapunitpolys", True),
    ("GM_MapUnitPolys", "mapunitpolys", True),
    ("Allentown_surficial_MapUnitPolys", "mapunitpolys", True),
    ("CS_CSAMapUnitPolys", "mapunitpolys", False),
    ("CMUMapUnitPolys", "mapunitpolys", False),
    ("Allentown_surficial_Description of Map Units", "descriptionofmapunits", True),
    ("AntelopeIsland_GeoUnitsAttributes", "geounitsattributes", True),
])
def test_named_patterns(name, sig, expected):
    assert bool(ds.named(sig).match(ds.normalize_name(name))) is expected


@pytest.mark.parametrize("name,expected", [
    ("VECTOR_Windsor_CO_7_5_Min_GDB", True),
    ("Basemap", True),
    ("quad_basemap_layers", True),
    ("topo", True),
    ("Hillshade_10m", True),
    ("Allentown_Surficial_Map_Geodatabase", False),   # 'base' inside 'Geodatabase'
    ("OF-22-08_Windsor", False),
])
def test_basemap_names(name, expected):
    assert ds.is_basemap_name(name) is expected


@pytest.mark.parametrize("name,expected", [
    ("T_1_DirtyAreas", True), ("T_1_PolyErrors", True),
    ("Orientation_PointsAnno2", True), ("CSAMapUnitPolys", True),
    ("CS_CSAContactsAndFaults", True), ("COMU_CMUMapUnitPolys", True),
    ("MapUnitPolys", False), ("GM_MapUnitPolys", False), ("ContactsAndFaults", False),
])
def test_auxiliary_layers(name, expected):
    assert ds.is_auxiliary_layer(name) is expected


# ---------------------------------------------------------------------------
# End to end on synthetic archives
# ---------------------------------------------------------------------------

def test_gems_nested_zip_selects_one_polygon_layer(gems_archive):
    outer, sentinel = gems_archive
    res = ing.ingest_local([outer])

    assert res.selection.family.name == "gems"
    assert res.selection.group.path.name == "quad_gems.gdb"   # not the VECTOR_ basemap
    assert set(res.features["source_layer"]) == {"MapUnitPolys"}
    assert len(res.features) == 3
    assert res.source_crs == f"EPSG:{UTM}"
    assert res.unit_column == "MapUnit"
    minx, miny, maxx, maxy = res.features.total_bounds
    assert -180 <= minx <= maxx <= 180 and -90 <= miny <= maxy <= 90

    # DMU: every source row, heading included, description untruncated.
    assert len(res.units) == 3
    heading = [u for u in res.units if u["unit_code_raw"] is None]
    assert len(heading) == 1 and heading[0]["paragraph_style"] == "DMUHeading1"
    qal = next(u for u in res.units if u["unit_code_norm"] == "Qal")
    assert qal["age_text"] == "Holocene"
    assert len(qal["description"]) > 254
    assert qal["geomaterial"] == "Alluvial sediment"
    assert qal["source_locator"]["table"] == "DescriptionOfMapUnits"

    assert not sentinel.exists(), "archive contents must never be executed"


def test_with_contacts_adds_separate_source_layer(gems_archive):
    outer, _ = gems_archive
    res = ing.ingest_local([outer], with_contacts=True)
    counts = res.features["source_layer"].value_counts().to_dict()
    assert counts == {"MapUnitPolys": 3, "ContactsAndFaults": 4}


def test_ncgmp09_detected_and_lithology_mapped(tmp_path):
    dmu = _dmu().drop(columns=["GeoMaterial"])
    dmu["GeneralLithology"] = ["", "Unconsolidated", "Unconsolidated"]
    _gdb(tmp_path / "x_ncgmp09.gdb", {
        "MapUnitPolys": _polys(2),
        "DescriptionOfMapUnits": dmu,
        "StandardLithology": pd.DataFrame({"MapUnit": ["Qal"], "Lithology": ["sand"]}),
        "ExtendedAttributes": pd.DataFrame({"OwnerTable": ["x"]}),
    })
    res = ing.ingest_local([tmp_path / "x_ncgmp09.gdb"])
    assert res.selection.family.name == "ncgmp09"
    assert len(res.units) == 3
    assert next(u for u in res.units if u["unit_code_norm"] == "Qal")["geomaterial"] == "Unconsolidated"


def test_gdb_preferred_over_shapefile_export(tmp_path):
    root = tmp_path / "pub"
    root.mkdir()
    _gdb(root / "q.gdb", {
        "MapUnitPolys": _polys(3),
        "DescriptionOfMapUnits": _dmu(),
        "GeoMaterialDict": pd.DataFrame({"GeoMaterial": ["x"]}),
    })
    shp = root / "q-open"
    shp.mkdir()
    pyogrio.write_dataframe(_polys(3), shp / "GM_MapUnitPolys.shp")
    _dmu().to_csv(shp / "DescriptionOfMapUnits.csv", index=False)
    pd.DataFrame({"GeoMaterial": ["x"]}).to_csv(shp / "GeoMaterialDict.csv", index=False)

    groups = ds.inventory(root)
    sel = ds.select(groups)
    assert sel.group.kind == "gdb"


def test_shapefile_only_gems_reads_csv_dmu(tmp_path):
    shp = tmp_path / "q-open"
    shp.mkdir()
    pyogrio.write_dataframe(_polys(3), shp / "GM_MapUnitPolys.shp")
    pyogrio.write_dataframe(_polys(9), shp / "CS_CSAMapUnitPolys.shp")
    _dmu().to_csv(shp / "DescriptionOfMapUnits.csv", index=False)
    (shp / "DescriptionOfMapUnits.txt").write_text("not a table we read")
    pd.DataFrame({"GeoMaterial": ["x"]}).to_csv(shp / "GeoMaterialDict.csv", index=False)

    res = ing.ingest_local([shp])
    assert res.selection.family.name == "gems"
    assert res.selection.polygon.name == "GM_MapUnitPolys"
    assert res.selection.unit_table.path.name == "DescriptionOfMapUnits.csv"
    assert len(res.units) == 3


def test_ugs_lookup_csv_and_geologic_units_layer(tmp_path):
    d = tmp_path / "ugs"
    d.mkdir()
    pyogrio.write_dataframe(_polys(2, UnitSymbol=["Qal", "Tb"]), d / "Antelope_GeologicUnits.shp")
    pyogrio.write_dataframe(_lines(30), d / "Antelope_CrossSectionLines.shp")
    pd.DataFrame({
        "UnitSymbol": ["Qal", "Tb"], "UnitName": ["Alluvium", "Basalt"],
        "Age_Strat": ["Holocene", "Miocene"], "Description": ["long " * 100, "dark"],
        "Composition": ["sand", "basalt"], "Genesis": ["fluvial", ""],
    }).to_csv(d / "Antelope_GeoUnitsAttributes.csv", index=False)

    res = ing.ingest_local([d])
    assert res.selection.family.name == "ugs"
    assert res.selection.polygon.name == "Antelope_GeologicUnits"
    assert res.selection.family.description_source == "lookup_table"
    qal = next(u for u in res.units if u["unit_code_norm"] == "Qal")
    assert qal["geomaterial"] == "sand; fluvial"
    assert len(qal["description"]) == len("long " * 100) - 1  # stripped, not truncated


def test_fallback_picks_one_hinted_polygon_layer(tmp_path):
    d = tmp_path / "in"
    d.mkdir()
    pyogrio.write_dataframe(_polys(1, NAME=["Adams"]), d / "adams_boundary.shp")
    pyogrio.write_dataframe(_polys(4, LABEL=list("abcd")), d / "adams_geology_polys.shp")
    res = ing.ingest_local([d])
    assert res.selection.family is None
    assert set(res.features["source_layer"]) == {"adams_geology_polys"}


# ---------------------------------------------------------------------------
# CRS
# ---------------------------------------------------------------------------

def _no_prj_shapefile(d: Path) -> Path:
    d.mkdir(parents=True)
    gdf = _polys(2, crs=None, x0=613431, y0=4664356, UNIT=["Qal", "Tb"])
    pyogrio.write_dataframe(gdf, d / "map_polygons.shp")
    assert not (d / "map_polygons.prj").exists()
    return d / "map_polygons.shp"


def test_missing_crs_fails_loudly(tmp_path):
    shp = _no_prj_shapefile(tmp_path / "dogami")
    with pytest.raises(ing.MissingCRS, match="missing CRS"):
        ing.ingest_local([shp.parent])


FGDC_UTM10_NAD83 = """<metadata><spref><horizsys><planar><gridsys>
<gridsysn>Universal Transverse Mercator</gridsysn><utm><utmzone>10</utmzone></utm>
</gridsys></planar><geodetic><horizdn>North American Datum of 1983</horizdn>
</geodetic></horizsys></spref></metadata>"""


def test_crs_recovered_from_shp_xml_fgdc_spref(tmp_path):
    shp = _no_prj_shapefile(tmp_path / "dogami")
    (shp.parent / "map_polygons.shp.xml").write_text(FGDC_UTM10_NAD83)
    res = ing.ingest_local([shp.parent])
    assert res.source_crs == "EPSG:26910"
    assert res.selection.family.name == "dogami_legacy"


def test_conflicting_archive_metadata_is_not_guessed(tmp_path):
    shp = _no_prj_shapefile(tmp_path / "dogami")
    (shp.parent / "a.xml").write_text(FGDC_UTM10_NAD83)
    (shp.parent / "b.xml").write_text(FGDC_UTM10_NAD83.replace(">10<", ">11<"))
    with pytest.raises(ing.MissingCRS):
        ing.ingest_local([shp.parent])


def test_geographic_crs_on_projected_coordinates_fails(tmp_path):
    d = tmp_path / "bad"
    d.mkdir()
    pyogrio.write_dataframe(_polys(2, crs=4326), d / "geology.shp")
    with pytest.raises(ing.MissingCRS, match="look projected"):
        ing.ingest_local([d])


@pytest.mark.parametrize("xml,epsg", [
    ('<Esri><DataProperties><coordRef><peXml>&lt;ProjectedCoordinateSystem&gt;&lt;WKT&gt;'
     'PROJCS["NAD_1983_UTM_Zone_12N",GEOGCS["GCS_North_American_1983",DATUM["D_North_American_1983",'
     'SPHEROID["GRS_1980",6378137.0,298.257222101]],PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]],'
     'PROJECTION["Transverse_Mercator"],PARAMETER["False_Easting",500000.0],PARAMETER["False_Northing",0.0],'
     'PARAMETER["Central_Meridian",-111.0],PARAMETER["Scale_Factor",0.9996],PARAMETER["Latitude_Of_Origin",0.0],'
     'UNIT["Meter",1.0],AUTHORITY["EPSG",26912]]&lt;/WKT&gt;&lt;/ProjectedCoordinateSystem&gt;'
     '</peXml></coordRef></DataProperties></Esri>', 26912),
    ('<refSysInfo><RefSystem><refSysID><identCode code="26915"/></refSysID></RefSystem></refSysInfo>', 26915),
    (FGDC_UTM10_NAD83.replace("1983", "1927"), 26710),
    ("<metadata><spref><horizsys><geograph/><geodetic><horizdn>WGS 84</horizdn>"
     "</geodetic></horizsys></spref></metadata>", 4326),
    ("<metadata><idinfo/></metadata>", None),
])
def test_crs_from_metadata(xml, epsg):
    crs = ing.crs_from_metadata(xml)
    assert (crs.to_epsg() if crs else None) == epsg


# ---------------------------------------------------------------------------
# Archives
# ---------------------------------------------------------------------------

def test_zip_slip_members_are_skipped(tmp_path):
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("../escaped.txt", "x")
        zf.writestr("/abs.txt", "x")
        zf.writestr("ok/fine.txt", "x")
    out = ing.expand_archive(z, tmp_path / "out")
    assert (out / "ok" / "fine.txt").exists()
    assert not (tmp_path / "escaped.txt").exists()
    assert not Path("/abs.txt").exists()


def test_nested_zip_depth_is_capped(tmp_path):
    def zip_with(name, inner_name, payload):
        p = tmp_path / name
        with zipfile.ZipFile(p, "w") as zf:
            zf.writestr(inner_name, payload)
        return p
    l3 = zip_with("l3.zip", "deep.txt", "x")
    l2 = zip_with("l2.zip", "l3.zip", l3.read_bytes())
    l1 = zip_with("l1.zip", "l2.zip", l2.read_bytes())
    out = ing.expand_archive(l1, tmp_path / "out")
    assert (out / "l2_unz" / "l3.zip").exists()       # depth 2 expanded
    assert not (out / "l2_unz" / "l3_unz").exists()   # depth 3 not


def test_zip_detected_by_content_not_suffix(tmp_path):
    z = tmp_path / "ADGM-123"            # AZGS collection download: no extension
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("a/readme.txt", "x")
    assert ing.expand_archive(z, tmp_path / "out") == tmp_path / "out"


def test_pgeo_without_driver_or_ogr2ogr_is_unsupported(tmp_path, monkeypatch):
    (tmp_path / "Needles24.mdb").write_bytes(b"\x00" * 64)
    monkeypatch.setattr(pyogrio, "list_drivers", lambda: {})
    monkeypatch.setattr("shutil.which", lambda _: None)
    with pytest.raises(ds.UnsupportedFormat, match="PGeo"):
        ds.inventory(tmp_path)


# ---------------------------------------------------------------------------
# DB writes
# ---------------------------------------------------------------------------

class _RecordingConn:
    def __init__(self):
        self.calls = []

    def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params))


def test_write_map_units_keeps_headings_and_dedupes_codes():
    units = read_dmu.map_rows(pd.DataFrame([
        {"MapUnit": None, "Name": "HEADING A"},
        {"MapUnit": None, "Name": "HEADING B"},
        {"MapUnit": "Qal", "Name": "Alluvium"},
        {"MapUnit": " Qal ", "Name": "dup"},
    ]), ds.FAMILY_BY_NAME["gems"])
    for i, u in enumerate(units):
        u["source_locator"] = {"table": "DescriptionOfMapUnits", "row": i}
    conn = _RecordingConn()
    ing._write_map_units(conn, "ds-1", "fr-1", ds.FAMILY_BY_NAME["gems"], units)

    assert "DELETE FROM map_unit" in conn.calls[0][0]
    inserts = [p for sql, p in conn.calls if "INSERT INTO map_unit" in sql]
    assert [p["unit_code_norm"] for p in inserts] == [None, None, "Qal"]
    assert all(p["description_source"] == "gems_dmu" for p in inserts)
    assert all(p["schema_family"] == "gems" for p in inserts)
    assert json.loads(inserts[2]["source_locator"])["table"] == "DescriptionOfMapUnits"


def test_csv_banner_line_above_header(tmp_path):
    csv_path = tmp_path / "Allentown_surficial_Description of Map Units.csv"
    body = _dmu().to_csv(index=False)
    csv_path.write_text("NON-SPATIAL TABLE: DescriptionOfMapUnits,,,,\n" + body)
    layer = ds.Layer(path=csv_path, layer=None, name=csv_path.stem, geom_type=None)
    rows = read_dmu.read_units(layer, ds.FAMILY_BY_NAME["gems"], tmp_path)
    assert [r["unit_code_norm"] for r in rows] == [None, "Qal", "Qc"]
    assert rows[0]["source_locator"]["table"] == csv_path.stem


def test_map_rows_requires_unit_code_column():
    with pytest.raises(ValueError, match="MapUnit"):
        read_dmu.map_rows(pd.DataFrame({"Name": ["x"]}), ds.FAMILY_BY_NAME["gems"])


# ---------------------------------------------------------------------------
# Acceptance on real sample archives (opt-in)
# ---------------------------------------------------------------------------
#
# GEMS_SAMPLES_DIR should contain (any subset):
#   pir2002_001c_eagle_a1_surficial_geo_fed_gems.zip   (AKDGGS PIR 2002-1C)
#   ADGM-1567549214895-820                             (AZGS DGM-21 v3 collection zip)
#   USGS_DataRel_Allentown_32417.zip                   (PA Allentown)
#   MS_2019_Madison_109553.zip                         (MDEQ OF-148)

SAMPLES = Path(os.environ.get("GEMS_SAMPLES_DIR", "/nonexistent"))

ACCEPTANCE = [
    ("pir2002_001c_eagle_a1_surficial_geo_fed_gems.zip", "gems", 23),
    ("ADGM-1567549214895-820", "ncgmp09", 37),
    ("USGS_DataRel_Allentown_32417.zip", "gems", None),
    ("MS_2019_Madison_109553.zip", "gems", 13),
]


@pytest.mark.parametrize("fname,family,dmu_rows", ACCEPTANCE)
def test_sample_archives(fname, family, dmu_rows):
    path = SAMPLES / fname
    if not path.exists():
        pytest.skip(f"{fname} not in GEMS_SAMPLES_DIR")
    res = ing.ingest_local([path])
    assert res.selection.family.name == family
    layers = set(res.features["source_layer"])
    assert len(layers) == 1 and ds.named("mapunitpolys").match(ds.normalize_name(layers.pop()))
    if dmu_rows is not None:
        assert len(res.units) == dmu_rows
    # Every DMU row is a gems_dmu map_unit row that says where it came from.
    assert res.selection.family.description_source == "gems_dmu"
    assert all(ds.normalize_name(u["source_locator"]["table"]).endswith("descriptionofmapunits")
               for u in res.units)
    assert [u["source_locator"]["row"] for u in res.units] == list(range(len(res.units)))
