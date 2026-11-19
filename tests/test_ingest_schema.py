"""Schema detection, layer selection, DMU reading and CRS handling (#4).

Fixtures are built on the fly with pyogrio (OpenFileGDB / shapefile / CSV),
so no network or database is needed. Set GEMS_SAMPLES_DIR to also run the
acceptance checks against the real sample archives (see bottom of file).
"""

from __future__ import annotations

import json
import logging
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
    assert res.selection.unit_table is None and res.unit_column == "UnitSymbol"
    # The lookup table is found as a sidecar, and its rows beat the polygons'.
    (sc,) = res.sidecars
    assert (sc.description_source, sc.path) == ("lookup_table", "Antelope_GeoUnitsAttributes.csv")
    qal = next(u for u in ing.local_units(res) if u["unit_code_norm"] == "Qal")
    assert qal["geomaterial"] == "sand; fluvial"
    assert len(qal["description"]) == len("long " * 100) - 1  # stripped, not truncated
    assert ing.local_coverage(res)["description_rate"] == 1.0


def test_ugs_gdb_polygons_and_a_bannered_lookup_csv_outside_it(tmp_path):
    # M-127DR / OFR-698DR layout: the gdb holds <Map>_GeologicUnits with the
    # whole Description, next to an annotation layer with more features; the
    # shapefile copy cuts Description at 254; the lookup CSV sits outside the
    # gdb, under a title banner, with bare-CR line endings.
    d = tmp_path / "ofr"
    (d / "shapefiles").mkdir(parents=True)
    attrs = dict(UnitSymbol=["Qal", "Tb", "Qal"], UnitName=["Alluvium", "Basalt", "Alluvium"],
                 Age_Strat=["Holocene", "Miocene", "Holocene"],
                 Description=["Sand. " * 60, "Dark lava.", "Sand. " * 60])
    _gdb(d / "Map.gdb", {"Map_GeologicUnits": _polys(3, **attrs),
                         "Map_GeologicUnits_labels": _polys(9, TextString=list("abcdefghi"))})
    pyogrio.write_dataframe(_polys(3, **attrs), d / "shapefiles" / "Map_GeologicUnits.shp")
    (d / "Map_GIS Map attributes.csv").write_bytes(
        b"Geologic map of somewhere,,,\r,,,\rUnitSymbol,UnitName,AgeStrat,Description\r"
        b'Qal,Alluvium,Holocene,"Sand, gravel. The whole text."\rTb,Basalt,Miocene,Dark lava flows.\r')

    res = ing.ingest_local([d])
    sel = res.selection
    assert (sel.family.name, sel.group.kind, sel.polygon.name) == ("ugs", "gdb", "Map_GeologicUnits")
    attr = {u["unit_code_norm"]: u for u in res.units}
    assert attr["Qal"]["description_source"] == "attribute"
    assert len(attr["Qal"]["description"]) > 254        # the gdb's text, uncut
    (sc,) = [s for s in res.sidecars if s.description_source == "lookup_table"]
    assert (sc.path, sc.coverage) == ("Map_GIS Map attributes.csv", 1.0)
    best = {u["unit_code_norm"]: u for u in reversed(ing.local_units(res))}  # first wins
    assert best["Qal"]["description"] == "Sand, gravel. The whole text."
    assert best["Tb"]["age_text"] == "Miocene"


def test_ugs_legacy_geounits_without_descriptions(tmp_path):
    # 30'x60' maps digitized from older plates: geounits.shp with upper-case
    # UNITSYMBOL / UNITNAME / AGE and no description (that is in the booklet).
    d = tmp_path / "nephi"
    d.mkdir()
    pyogrio.write_dataframe(_polys(3, UNITSYMBOL=["Qd", "QTcf", "Qd"],
                                   UNITNAME=["Dune sand", "Coalesced fans", "Dune sand"],
                                   AGE=["Holocene", "Pliocene", "Holocene"]),
                            d / "geounits.shp")
    res = ing.ingest_local([d])
    assert res.selection.family.name == "ugs" and res.unit_column == "UNITSYMBOL"
    assert [(u["unit_code_norm"], u["name"], u["age_text"], u["description"])
            for u in res.units] == [("Qd", "Dune sand", "Holocene", None),
                                    ("QTcf", "Coalesced fans", "Pliocene", None)]
    cov = ing.local_coverage(res)
    assert (cov["match_rate"], cov["description_rate"]) == (1.0, 0.0)


def test_ugs_needs_unit_symbol_on_the_polygons(tmp_path):
    d = tmp_path / "other"
    d.mkdir()
    pyogrio.write_dataframe(_polys(2, MapUnit=["Qal", "Tb"]), d / "GeologicUnits.shp")
    assert ing.ingest_local([d]).selection.family is None


@pytest.mark.parametrize("name,expected", [
    ("Provo30x60_GeologicUnits", True),
    ("GeologicUnits", True),
    ("Ogden30x60_OFR653DM_GeologicUnits_20160607", True),
    ("OFR-698DR_PromontoryMtns_NAD27_GeologicUnits", True),
    ("BeaverNW_GeologicUnits_NAD27", True),
    ("geounits", True),
    ("Geology_poly", True),
    ("geology_polys", True),
    ("GeologyPolys", True),
    ("GlacialUnits", True),
    ("VernonNE_GeologicUnits_labels", False),     # annotation, more features than the units
    ("SugarHouse_GeologicUnits_overlays1", False),
    ("AllensRanch_GeologicUnits_leaders", False),
    ("M216DM_Magna_GeologicFeatures_mask", False),
    ("geounit_lbl", False),
])
def test_ugs_polygon_names(name, expected):
    assert bool(ds._UGS_UNITS.match(ds.normalize_name(name))) is expected


@pytest.mark.parametrize("text,delimiter", [
    ("a,b,c\n1,2,3\n", ","),
    # UGS M-298DM: '|'-delimited, commas inside the text.
    ("OBJECTID|UnitSymbol|Description\n1|Qh|Fill, disturbed land, and debris, mostly.\n"
     "2|Qa|Sand, silt, clay.\n", "|"),
    ("a\tb\n1\t2\n", "\t"),
    ("Title only\n\nname\n", ","),
    ("", ","),
])
def test_csv_delimiter(text, delimiter):
    assert ds.csv_delimiter(text) == delimiter


def test_csv_header_below_a_banner_with_bare_cr(tmp_path):
    # UGS OFR-698DR: this used to raise "new-line character seen in unquoted field".
    p = tmp_path / "t.csv"
    p.write_bytes(b"Title of the map,,\r,,\rUnitSymbol,UnitName,Description\rQal,Alluvium,Sand\r")
    assert ds._csv_header(p) == ("UnitSymbol", "UnitName", "Description")


def test_decode_utf8_cp1252_and_a_cut_start():
    assert ds._decode("﻿Unité,Âge".encode()) == "Unité,Âge"
    assert ds._decode("Unité,Âge".encode("cp1252")) == "Unité,Âge"
    # The first bytes of a file can end inside a character: drop it, stay UTF-8.
    cut = "Unité,Âge".encode()[:-3]                 # ends with half of 'Â'
    assert ds._decode(cut, final=False) == "Unité,"


def test_fallback_picks_one_hinted_polygon_layer(tmp_path):
    d = tmp_path / "in"
    d.mkdir()
    pyogrio.write_dataframe(_polys(1, NAME=["Adams"]), d / "adams_boundary.shp")
    pyogrio.write_dataframe(_polys(4, LABEL=list("abcd")), d / "adams_geology_polys.shp")
    res = ing.ingest_local([d])
    assert res.selection.family is None
    assert set(res.features["source_layer"]) == {"adams_geology_polys"}


# ---------------------------------------------------------------------------
# Reference layers and cross-group ranking without a family (#87)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name,expected", [
    # PLS grids, well data, cross sections, links, annotation, labels
    ("pls_sectpy3", True), ("chis_pls_sectpy3", True), ("pls_polygon", True),
    ("plss_benton", True), ("chis_pls_twpshpy3", True), ("town_range", True),
    ("cwi_strat_tmp", True), ("Winona_qdi_strat", True), ("lixpy_cwi", True),
    ("xs_lixpy", True), ("50x_01_lixpy", True), ("X_sec_Clip", True), ("xs05_pg", True),
    ("bg_links", True), ("bsan_annotation", True), ("tic_labels", True),
    ("VernonNE_GeologicUnits_labels", True),
    # cultural / hydrographic / boundary layers with no geology hint
    ("lake_openwpy3", True), ("counties", True), ("cnty_outln", True),
    ("Local_Roads", True), ("State_lines", True), ("chis_bdry_counpy2", True),
    # place names inside real map-unit layer names
    ("Fullerton_Lake_Surface_Geology", False), ("Lake_County_Geology", False),
    ("WindowsSection_GeologicUnits", False), ("surficial_geology", False),
    ("Bedrock Geology", False), ("MapUnitPolys", False), ("sgpg", False),
    ("StGeorge_quads", True),
    # unit symbols used as shapefile names (one file per unit)
    ("Xs", False), ("Tic", False), ("Qds", False),
])
def test_reference_names(name, expected):
    assert ds.is_reference_name(name) is expected


@pytest.mark.parametrize("name,hint", [
    ("surficial_geology", 3), ("Cook_SurficialGeology_PeatLks", 3), ("sgpg", 3),
    ("sgnt_pg", 3), ("Luna Surface Geology", 3), ("sgknrpg_PAL", 3), ("sgpgcd_PAL", 3),
    ("ocknpg_PAL", 0),
    ("Bedrock Geology", 2), ("bedrock_polygons_chis", 2), ("bgpg_PAL", 2),
    ("GeologicUnits", 2), ("MapUnitArea", 2), ("ftmogeo", 2),
    ("Pgr_polygon", 1), ("Qal_PAL", 1),
    # Vermont GS: the unit polygons are a layer named 'contacts'
    ("contacts", 2), ("contacts_PAL", 2), ("aquifer_shallow_unconfine", 2),
    # derived maps get no hint even with geology words in the name
    ("Depth_to_Bedrock_polygons", 0), ("bedrock_topography", 0), ("dtpg", 0),
    ("stackedsands", 0), ("bedrock_outcrop", 0), ("thck_qs2", 0), ("Qds", 0),
    ("bedrock_topo_ply", 0), ("Surficial_Masks_old", 0),
    # place names that look like derived-map words
    ("Toponas_geology", 2), ("Sand_Hills_geology", 2), ("ql_silt_clay_sand", 0),
    ("geophys_poly", 1),
])
def test_name_hint(name, hint):
    assert ds.name_hint(name) == hint


def _layer(name, geom="MultiPolygon", n=10, path=Path("x")):
    return ds.Layer(path=path, layer=name, name=name, geom_type=geom, feature_count=n)


def _group(kind, path, *layers):
    return ds.Group(kind=kind, path=Path(path), layers=list(layers))


def test_hinted_loose_shapefile_beats_gdb_of_reference_layers():
    # Renville County Atlas Part A (c28_cd.zip): previously Renville.gdb/pls_sectpy3.
    groups = [
        _group("gdb", "spatial/Renville.gdb",
               _layer("pls_sectpy3", n=1004), _layer("lake_openwpy3", n=300)),
        _group("gdb", "spatial/outcrop.gdb", _layer("outcrop", n=40)),
        _group("loose", "c28_cd",
               _layer("surficial_geology", "Polygon", 700),
               _layer("Bedrock Geology", "Polygon", 900),
               _layer("thck_qs2", "LineString", 5000)),
    ]
    sel = ds.select(groups)
    assert sel.group.kind == "loose" and sel.polygon.name == "surficial_geology"


def test_hint_beats_container_rank_but_gdb_still_wins_a_tie():
    gdb = _group("gdb", "q.gdb", _layer("geology_polys", n=10))
    loose = _group("loose", "q-open", _layer("geology_polys", "Polygon", 10))
    assert ds.select([loose, gdb]).group is gdb
    unhinted = _group("gdb", "r.gdb", _layer("mncomdt", n=500))
    assert ds.select([unhinted, loose]).group is loose


def test_point_and_line_layers_are_never_the_map_unit_layer():
    # Houston County Atlas: qdi_points.gdb/cwi_strat_tmp (points) won on count.
    qdi = _group("gdb", "qdi_points.gdb", _layer("cwi_strat_tmp", "Point", 5376))
    contacts = _group("e00", "contacts.e00", _layer("ARC", "LineString", 900))
    polys = _group("e00", "units.e00", _layer("PAL", "Polygon", 12))
    sel = ds.select([qdi, contacts, polys])
    assert sel.group is polys and sel.polygon.name == "PAL"
    assert ds.select([qdi, contacts]) is None


def test_no_polygon_layer_raises_no_vector_source(tmp_path):
    d = tmp_path / "lines_only"
    d.mkdir()
    pyogrio.write_dataframe(_lines(30), d / "contacts.shp")
    with pytest.raises(ing.NoVectorSource):
        ing.ingest_local([d])


def _sdc_gdb(path: Path, layers: dict, sdc: str) -> Path:
    """A gdb whose layer ``sdc`` is stored with Esri Smart Data Compression,
    as far as GDAL can tell: an ``.sdc`` file next to the layer's table."""
    path.parent.mkdir(parents=True, exist_ok=True)
    for name, df in layers.items():
        before = set(path.glob("*.gdbtable"))
        _gdb(path, {name: df})
        if name == sdc:
            table = max(set(path.glob("*.gdbtable")) - before)  # after the system tables
            table.with_name(table.name + ".sdc").write_bytes(b"")
    return path


def test_sdc_gdb_is_logged_and_the_shapefile_copy_selected(tmp_path, caplog):
    # USGS DS 425 (#94): Surficial_materials.gdb lists only State_lines; the
    # polygons come from USGS_DS_425_SHAPES.zip.
    gdb = _sdc_gdb(tmp_path / "USGS_DS_425" / "Surficial_materials.gdb", {
        "Surficial_materials": _polys(4, UNIT_CODE=[11, 12, 11, 12]),
        "State_lines": _lines(3),
    }, sdc="Surficial_materials")
    shapes = tmp_path / "USGS_DS_425_SHAPES"
    shapes.mkdir()
    pyogrio.write_dataframe(_polys(4, UNIT_CODE=[11, 12, 11, 12]),
                            shapes / "Surficial_materials.shp")

    [g] = ds.inventory(gdb.parent)
    assert [l.name for l in g.layers] == ["State_lines"]
    assert g.unreadable == ("Surficial_materials",)

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="detect_schema"):
        res = ing.ingest_local([shapes, gdb.parent])
    assert res.selection.group.kind == "loose"
    assert res.selection.polygon.label() == "Surficial_materials.shp"
    [w] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert "Surficial_materials.gdb" in w and "Smart Data Compression" in w


def test_sdc_gdb_alone_is_unsupported(tmp_path):
    gdb = _sdc_gdb(tmp_path / "pub" / "Surficial_materials.gdb", {
        "Surficial_materials": _polys(2),
        "State_lines": _lines(3),
    }, sdc="Surficial_materials")
    with pytest.raises(ds.UnsupportedFormat,
                       match=r"Smart Data Compression.*Surficial_materials\.gdb \(Surficial_materials\)"):
        ing.ingest_local([gdb.parent])


def test_reference_containers_and_e00_names():
    # Redwood County Atlas: xsec_model.gdb/xs_lixpy (and failed on its CRS);
    # Rice County Atlas: pls.e00 next to bgpg.e00 / sgpge.e00.
    groups = [
        _group("gdb", "xsec_model.gdb", _layer("model_polys", n=9000)),
        _group("e00", "pls.e00", _layer("PAL", "Polygon", 516)),
        _group("e00", "bgpg.e00", _layer("PAL", "Polygon", 60)),
        _group("e00", "sgpge.e00", _layer("PAL", "Polygon", 40)),
    ]
    sel = ds.select(groups)
    assert sel.group.path.name == "sgpge.e00"


def test_surficial_beats_bedrock_and_derived_maps_get_no_hint():
    g = _group("gdb", "atlas.gdb",
               _layer("Depth_to_Bedrock_polygons", n=4000),
               _layer("bedrock_geology", n=900),
               _layer("sgpg_polygon", n=300))
    assert ds.select([g]).polygon.name == "sgpg_polygon"
    g.layers.pop()
    assert ds.select([g]).polygon.name == "bedrock_geology"


def test_family_selection_ignores_name_hints():
    gems = _group("gdb", "quad.gdb", _layer("MapUnitPolys", n=3),
                  _layer("DescriptionOfMapUnits", None, 3),
                  _layer("GeoMaterialDict", None, 1))
    loose = _group("loose", "pub", _layer("surficial_geology", "Polygon", 500))
    sel = ds.select([loose, gems])
    assert sel.family.name == "gems" and sel.polygon.name == "MapUnitPolys"


def test_county_atlas_archive_selects_geology_shapefile(tmp_path):
    """End to end on a Renville-shaped package (acceptance for #87)."""
    spatial = tmp_path / "c28_cd" / "spatial"
    spatial.mkdir(parents=True)
    pyogrio.write_dataframe(_polys(5, QUNIT=list("abcde")), spatial / "surficial_geology.shp")
    pyogrio.write_dataframe(_polys(8, BUNIT=list("abcdefgh")), spatial / "Bedrock Geology.shp")
    _gdb(spatial / "Renville.gdb", {
        "pls_sectpy3": _polys(40, TWP=["T1"] * 40),
        "lake_openwpy3": _polys(20, NAME=["lake"] * 20),
        "city": _polys(3, NAME=["Olivia"] * 3),
    })
    _gdb(spatial / "xsec_model.gdb", {"xs_lixpy": _polys(60, LITH=["s"] * 60)})
    grids = tmp_path / "c28_cd" / "grids" / "thck_cont"
    grids.mkdir(parents=True)
    pyogrio.write_dataframe(_lines(50), grids / "thck_qs2.shp")
    z = _zip_dir(tmp_path / "c28_cd", tmp_path / "c28_cd.zip")

    res = ing.ingest_local([z])
    assert res.selection.family is None
    assert set(res.features["source_layer"]) == {"surficial_geology"}
    assert len(res.features) == 5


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


class _ScalarConn(_RecordingConn):
    """Recording conn whose SELECT unit_column returns a fixed value."""

    def __init__(self, unit_column):
        super().__init__()
        self.unit_column = unit_column

    def execute(self, stmt, params=None):
        super().execute(stmt, params)
        return type("R", (), {"scalar": lambda _self: self.unit_column})()


def _result_for(layer_name, attrs, fields):
    poly = ds.Layer(path=Path(f"{layer_name}.shp"), layer=None, name=layer_name,
                    geom_type="Polygon", fields=fields, feature_count=len(attrs))
    feats = gpd.GeoDataFrame({"source_layer": [layer_name] * len(attrs),
                              "attrs": [json.dumps(a) for a in attrs],
                              "geom": [box(0, 0, 1, 1)] * len(attrs)},
                             geometry="geom", crs=4326)
    sel = ds.Selection(ds.Group("loose", Path("."), [poly]), None, poly, None, None)
    return ing.IngestResult(features=feats, selection=sel, units=[], source_crs="EPSG:4326",
                            unit_column=None, origin={"id": "fr-1"}, root=Path("."),
                            sidecars=[])


def test_reingest_clears_rows_from_the_previous_layer():
    # A re-ingest that now selects surficial_geology instead of pls_sectpy3
    # must not leave the old layer's sidecar units or unit codes behind.
    res = _result_for("surficial_geology", [{"QUNIT": "Qt"}], ("QUNIT",))
    conn = _ScalarConn(None)
    ing._write_unit_rows(conn, "ds-1", res)
    sql = [s for s, _ in conn.calls]
    assert "DELETE FROM map_unit" in sql[0]
    assert conn.calls[0][1]["src"] == list(ing.INGESTER_SOURCES)
    assert "pdf_text" not in ing.INGESTER_SOURCES
    upd = next(p for s, p in conn.calls if "UPDATE dataset" in s)
    assert upd["fields"] == ["qunit"] and upd["u"] is None
    assert any("DELETE FROM feature_unit_codes" in s for s in sql)
    assert not any("INSERT" in s for s in sql)


def test_reingest_writes_unit_codes_for_a_kept_unit_column():
    res = _result_for("surficial_geology", [{"QUNIT": "Qt"}, {"QUNIT": "Qal"}], ("QUNIT",))
    conn = _ScalarConn("QUNIT")
    ing._write_unit_rows(conn, "ds-1", res)
    inserts = [p for s, p in conn.calls if "INSERT INTO feature_unit_codes" in s]
    assert sorted(p["unit_code_raw"] for p in inserts) == ["Qal", "Qt"]
    assert {p["unit_column"] for p in inserts} == {"QUNIT"}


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
