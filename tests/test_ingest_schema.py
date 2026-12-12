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

from ingest import detect_schema as ds
from ingest import ingest_features as ing
from ingest import read_dmu


UTM = 26910  # NAD83 / UTM 10N
X0, Y0 = 500_000, 4_500_000


def _polys(n, crs=UTM, x0=X0, y0=Y0, **cols):
    geoms = [box(x0 + i * 10, y0, x0 + i * 10 + 9, y0 + 9) for i in range(n)]
    return gpd.GeoDataFrame(
        cols or {"MapUnit": [f"Q{i}" for i in range(n)]}, geometry=geoms, crs=crs
    )


def _lines(n, crs=UTM):
    return gpd.GeoDataFrame(
        {"Type": ["contact"] * n},
        geometry=[LineString([(X0, Y0 + i), (X0 + 5, Y0 + i)]) for i in range(n)],
        crs=crs,
    )


def _gdb(path: Path, layers: dict) -> Path:
    for name, df in layers.items():
        pyogrio.write_dataframe(df, path, layer=name, driver="OpenFileGDB")
    return path


def _dmu(rows=None):
    rows = rows or [
        {
            "MapUnit": None,
            "Name": "SURFICIAL DEPOSITS",
            "ParagraphStyle": "DMUHeading1",
        },
        {
            "MapUnit": "Qal",
            "Name": "Alluvium",
            "Age": "Holocene",
            "Description": "Sand and gravel. " * 40,
            "GeoMaterial": "Alluvial sediment",
            "ParagraphStyle": "DMUUnit1",
        },
        {
            "MapUnit": "Qc",
            "Name": "Colluvium",
            "Age": "Pleistocene",
            "Description": "Diamicton",
            "ParagraphStyle": "DMUUnit1",
        },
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
    _gdb(
        pkg / "quad_gems.gdb",
        {
            "MapUnitPolys": _polys(3),
            "ContactsAndFaults": _lines(4),
            "T_1_DirtyAreas": _polys(50),  # bigger, must never win
            "CSAMapUnitPolys": _polys(20),  # cross section
            "DescriptionOfMapUnits": _dmu(),
            "GeoMaterialDict": pd.DataFrame({"GeoMaterial": ["Alluvial sediment"]}),
            "DataSources": pd.DataFrame({"Source": ["x"]}),
        },
    )
    inner = _zip_dir(pkg / "quad_gems.gdb", build / "quad_gems_db_pkg.zip")

    outer_src = build / "outer"
    outer_src.mkdir()
    (outer_src / "quad_gems_db_pkg.zip").write_bytes(inner.read_bytes())
    _gdb(
        outer_src / "VECTOR_Quad_7_5_Min_GDB.gdb",
        {
            "MapUnitPolys": _polys(500),  # basemap gdb, must be skipped
            "Roads": _lines(10),
        },
    )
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


@pytest.mark.parametrize(
    "name,sig,expected",
    [
        ("MapUnitPolys", "mapunitpolys", True),
        ("GM_MapUnitPolys", "mapunitpolys", True),
        ("Allentown_surficial_MapUnitPolys", "mapunitpolys", True),
        ("CS_CSAMapUnitPolys", "mapunitpolys", False),
        ("CMUMapUnitPolys", "mapunitpolys", False),
        ("Allentown_surficial_Description of Map Units", "descriptionofmapunits", True),
        ("AntelopeIsland_GeoUnitsAttributes", "geounitsattributes", True),
    ],
)
def test_named_patterns(name, sig, expected):
    assert bool(ds.named(sig).match(ds.normalize_name(name))) is expected


@pytest.mark.parametrize(
    "name,expected",
    [
        ("VECTOR_Windsor_CO_7_5_Min_GDB", True),
        ("Basemap", True),
        ("quad_basemap_layers", True),
        ("topo", True),
        ("Hillshade_10m", True),
        ("Allentown_Surficial_Map_Geodatabase", False),  # 'base' inside 'Geodatabase'
        ("OF-22-08_Windsor", False),
    ],
)
def test_basemap_names(name, expected):
    assert ds.is_basemap_name(name) is expected


@pytest.mark.parametrize(
    "name,expected",
    [
        ("T_1_DirtyAreas", True),
        ("T_1_PolyErrors", True),
        ("Orientation_PointsAnno2", True),
        ("CSAMapUnitPolys", True),
        ("CS_CSAContactsAndFaults", True),
        ("COMU_CMUMapUnitPolys", True),
        ("MapUnitPolys", False),
        ("GM_MapUnitPolys", False),
        ("ContactsAndFaults", False),
    ],
)
def test_auxiliary_layers(name, expected):
    assert ds.is_auxiliary_layer(name) is expected


# ---------------------------------------------------------------------------
# End to end on synthetic archives
# ---------------------------------------------------------------------------


def test_gems_nested_zip_selects_one_polygon_layer(gems_archive):
    outer, sentinel = gems_archive
    res = ing.ingest_local([outer])

    assert res.selection.family.name == "gems"
    assert res.selection.group.path.name == "quad_gems.gdb"  # not the VECTOR_ basemap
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
    _gdb(
        tmp_path / "x_ncgmp09.gdb",
        {
            "MapUnitPolys": _polys(2),
            "DescriptionOfMapUnits": dmu,
            "StandardLithology": pd.DataFrame(
                {"MapUnit": ["Qal"], "Lithology": ["sand"]}
            ),
            "ExtendedAttributes": pd.DataFrame({"OwnerTable": ["x"]}),
        },
    )
    res = ing.ingest_local([tmp_path / "x_ncgmp09.gdb"])
    assert res.selection.family.name == "ncgmp09"
    assert len(res.units) == 3
    assert (
        next(u for u in res.units if u["unit_code_norm"] == "Qal")["geomaterial"]
        == "Unconsolidated"
    )


def test_ak_gems_snake_case_gdb(tmp_path):
    # Alaska DGGS AK GeMS (#17): snake_case tables and columns.
    dmu = _dmu().rename(
        columns={
            "MapUnit": "map_unit",
            "Name": "name",
            "Age": "age_label",
            "Description": "description",
            "GeoMaterial": "geo_material",
            "ParagraphStyle": "paragraph_style",
        }
    )
    dmu["product_id"] = "{A}"
    polys = _polys(2, map_unit=["Qal", "Qc"], product_id=["{A}", "{A}"])
    _gdb(
        tmp_path / "rooftop_ridge_ak_gems.gdb",
        {
            "map_unit_polys": polys,
            "description_of_map_units": dmu,
            "geo_material_dict": pd.DataFrame({"geo_material": ["Alluvial sediment"]}),
            "glossary": pd.DataFrame({"term": ["contact"], "definition": ["x"]}),
        },
    )
    res = ing.ingest_local([tmp_path / "rooftop_ridge_ak_gems.gdb"])
    assert res.selection.family.name == "ak_gems"
    assert res.maps is None  # one map: nothing to split (#157)
    assert res.unit_column == "map_unit"
    assert len(res.units) == 3
    qal = next(u for u in res.units if u["unit_code_norm"] == "Qal")
    assert (qal["age_text"], qal["geomaterial"]) == ("Holocene", "Alluvial sediment")
    assert len(qal["description"]) > 254
    assert qal["source_locator"]["table"] == "description_of_map_units"
    assert ing.local_coverage(res)["description_rate"] == 1.0


def _multi_map_gdb(path: Path, poly_product_ids=("{A}", "{B}", "{B}", None)) -> Path:
    """DDS 24 in small (#157): one DMU for two maps, keyed on (product_id,
    map_unit). Qal means a different unit in A than in B."""
    dmu = pd.DataFrame(
        [
            {
                "map_unit": None,
                "name": "SURFICIAL DEPOSITS",
                "description": None,
                "product_id": "{a}",
            },  # case differs from product_info's: still map A
            {
                "map_unit": "Qal",
                "name": "Floodplain alluvium",
                "description": "Gravel.",
                "product_id": "{A}",
            },
            {
                "map_unit": "Qal",
                "name": "Swale and slough deposits",
                "description": "Silt.",
                "product_id": "{B}",
            },
            {
                "map_unit": "Qc",
                "name": "Colluvium",
                "description": "Diamicton.",
                "product_id": "{B}",
            },
        ]
    )
    polys = {"map_unit": ["Qal", "Qal", "Qc", "Qal"]}
    if poly_product_ids is not None:
        polys["product_id"] = list(poly_product_ids)
    _gdb(
        path,
        {
            "map_unit_polys": _polys(4, **polys),
            "description_of_map_units": dmu,
            # product_info has the maps' footprints: a polygon layer.
            "product_info": _polys(
                2,
                product_id=["{A}", "{B}"],
                name=["Geologic map of A", "Surficial geology of B"],
                label=["A Quad", "B Surficial"],
                pub_date=["1972-01-01", None],
                map_scale_denominator=[63360, 25000],
                citation_link=[
                    "https://dggs.alaska.gov/pubs/id/10960",
                    "https://doi.org/10.14509/30676",
                ],
            ),
            # Not keyed by map: never read as a sidecar of one.
            "symbol_info": pd.DataFrame(
                {"symbol": ["Qal"], "symbol_description": ["x" * 50]}
            ),
        },
    )
    return path


def test_ak_gems_multi_map_container_is_split_per_map(tmp_path):
    res = ing.ingest_local([_multi_map_gdb(tmp_path / "ak_gems_mm_db.gdb")])
    assert res.selection.family.name == "ak_gems"
    assert res.selection.map_table.name == "product_info"
    assert len(res.features) == 4
    assert (res.units, res.sidecars, res.unit_column) == ([], [], "")
    assert res.note == (
        "split into 2 maps by map_unit_polys.product_id (#157); "
        "1 features with no product_id not ingested"
    )
    assert ing.local_coverage(res) is None

    a, b = res.maps
    assert (a.map_info.map_id, b.map_info.map_id) == ("{A}", "{B}")
    assert (
        a.map_info.title,
        a.map_info.label,
        a.map_info.publication_date,
        a.map_info.map_scale,
        a.map_info.citation,
    ) == (
        "Geologic map of A",
        "A Quad",
        "1972",
        "1:63,360",
        "https://dggs.alaska.gov/pubs/id/10960",
    )
    assert (b.map_info.publication_date, b.map_info.map_scale) == (None, "1:25,000")
    assert a.map_info.source_layer == "product_id={A}"

    # Each map has its own features and only its own DMU rows.
    assert (len(a.features), len(b.features)) == (1, 2)
    assert {json.loads(x)["product_id"] for x in b.features["attrs"]} == {"{B}"}
    assert [(u["unit_code_norm"], u["name"]) for u in a.units] == [
        (None, "SURFICIAL DEPOSITS"),
        ("Qal", "Floodplain alluvium"),
    ]
    assert [(u["unit_code_norm"], u["name"]) for u in b.units] == [
        ("Qal", "Swale and slough deposits"),
        ("Qc", "Colluvium"),
    ]
    loc = b.units[0]["source_locator"]
    assert (loc["table"], loc["row"], loc["product_id"]) == (
        "description_of_map_units",
        2,
        "{B}",
    )
    for m in res.maps:
        assert (m.unit_column, m.sidecars, m.maps, m.note) == (
            "map_unit",
            [],
            None,
            None,
        )
        assert ing.local_coverage(m)["description_rate"] == 1.0


def _wa_surface_gdb(path: Path) -> Path:
    """Washington GS's statewide 1:24,000 database in small: one polygon
    layer and one unit table for every map, each row naming its publication
    and quad. GM 61 and MS 2017-03 both have a Qa; MS 2017-03 covers two
    quads and is spelled 'MS-2017-03' on the polygons."""
    dmu = pd.DataFrame(
        {
            "DMU_24K_MAP_UNIT": ["Qa", "Qp", "Qa", "Qa"],
            "DMU_24K_NAME": [
                "Alluvium of Pilchuck Creek",
                "Peat",
                "Alluvium",
                "Alluvium",
            ],
            "DMU_24K_FULL_NAME": [None, None, None, None],
            "DMU_24K_AGE": ["Quaternary"] * 4,
            "DMU_24K_DESCRIPTION": [
                "Sand, silt and gravel.",
                "Peat and muck.",
                "Gravel of the Tieton River.",
                "Gravel along Wildcat Creek.",
            ],
            "DMU_24K_GEOMATERIAL": ["Alluvial sediment", None, None, None],
            "DMU_24K_GEOMATERIAL_CONF": ["High", None, None, None],
            "DMU_24K_PUB_NUMBER": ["GM 61", "GM 61", "MS 2017-03", "MS 2017-03"],
            "DMU_24K_QUAD_NAME": [
                "McMurray",
                "McMurray",
                "Tieton Basin",
                "Rimrock Lake",
            ],
            "DMU_24K_QUAD_UNIT": ["GM 61 | Qa", "GM 61 | Qp", "x", "x"],
        }
    )
    _gdb(
        path,
        {
            "SURFACE_24K_MAP_UNIT": _polys(
                5,
                MAP_UNIT_24K=["Qa", "Qp", "Qa", "Qa", "wtr"],
                MAP_UNIT_24K_LABEL=["Qa", "Qp", "Qa", "Qa", "wtr"],
                MAP_UNIT_24K_PUB_NUMBER=[
                    "GM 61",
                    "GM 61",
                    "MS-2017-03",
                    "MS-2017-03",
                    "MS-2017-03",
                ],
                MAP_UNIT_24K_QUAD_NAME=[
                    "McMurray",
                    "McMurray",
                    "Tieton Basin",
                    "Rimrock Lake",
                    "Rimrock Lake",
                ],
            ),
            "SURFACE_24K_DMU": dmu,
            "SURFACE_24K_DATA_SOURCES": _polys(
                2,
                DATA_SOURCES_24K_PUB_NUMBER=["GM 61", "MS 2017-03"],
                DATA_SOURCE_24K_QUAD=["McMurray", "Rimrock Lake"],
                DATA_SOURCES_24K_CITATION=[
                    "Dragovich, J. D.; DeOme, A. J., 2006, Geologic map of the McMurray "
                    "7.5-minute quadrangle, Skagit and Snohomish Counties, Washington, "
                    "with a discussion of the evidence for Holocene activity: Washington "
                    "Division of Geology and Earth Resources Geologic Map GM-61, 1 sheet, "
                    "scale 1:24,000, with 18 p. text.",
                    None,
                ],
                DATA_SOURCE_24K_LINK=["https://www.dnr.wa.gov/x.zip", None],
            ),
            # A line layer, so the group is not read as one layer per unit.
            "SURFACE_24K_CONTACTS": pd.DataFrame({"CONTACT_24K_TYPE": ["contact"]}),
        },
    )
    return path


def test_wa_surface_database_is_split_per_publication_and_quad(tmp_path):
    res = ing.ingest_local([_wa_surface_gdb(tmp_path / "WGS_Surface_Geology_24k.gdb")])
    sel = res.selection
    assert sel.family.name == "wa_surface"
    assert (sel.polygon.name, sel.unit_table.name, sel.map_table.name) == (
        "SURFACE_24K_MAP_UNIT",
        "SURFACE_24K_DMU",
        "SURFACE_24K_DATA_SOURCES",
    )
    assert res.note == "split into 3 maps by SURFACE_24K_MAP_UNIT.map (#157)"

    mcmurray, rimrock, tieton = res.maps
    assert [m.map_info.map_id for m in res.maps] == [
        "GM 61 | MCMURRAY",
        "MS 2017 03 | RIMROCK LAKE",
        "MS 2017 03 | TIETON BASIN",
    ]
    info = mcmurray.map_info
    assert info.source_layer == "map=GM 61 | MCMURRAY"
    assert info.title == (
        "Geologic map of the McMurray 7.5-minute quadrangle, Skagit and Snohomish "
        "Counties, Washington, with a discussion of the evidence for Holocene activity"
    )
    assert (info.publication_date, info.map_scale, info.citation) == (
        "2006",
        "1:24,000",
        None,  # never left to the map's own NGMDB record
    )
    assert rimrock.map_info.title is None  # its data source has no reference
    assert tieton.map_info.title is None  # no data source row at all

    # Qa is a different unit on each map, and on each quad of MS 2017-03.
    assert [len(m.features) for m in res.maps] == [2, 2, 1]
    assert [
        [(u["unit_code_norm"], u["description"]) for u in m.units] for m in res.maps
    ] == [
        [("Qa", "Sand, silt and gravel."), ("Qp", "Peat and muck.")],
        [("Qa", "Gravel along Wildcat Creek.")],
        [("Qa", "Gravel of the Tieton River.")],
    ]
    qa = mcmurray.units[0]
    assert (
        qa["name"],
        qa["age_text"],
        qa["geomaterial"],
        qa["geomaterial_confidence"],
    ) == (
        "Alluvium of Pilchuck Creek",
        "Quaternary",
        "Alluvial sediment",
        "High",
    )
    assert qa["source_locator"]["map"] == "GM 61 | MCMURRAY"
    assert {m.unit_column for m in res.maps} == {"MAP_UNIT_24K"}
    assert ing.local_coverage(mcmurray)["description_rate"] == 1.0
    assert ing.local_coverage(rimrock)["unmatched_codes"] == ["wtr"]


@pytest.mark.parametrize(
    "reference, expected",
    [
        (
            "Pease, M. H.; Hoover, Linn, 1957, Geology of the Doty-Minot Peak area, "
            "Washington: U.S. Geological Survey Oil and Gas Investigations Map OM-188, "
            "scale 1:62,500.",
            {
                "title": "Geology of the Doty-Minot Peak area, Washington",
                "publication_date": "1957",
                "map_scale": "1:62,500",
            },
        ),
        (  # a colon inside the title: cut at the last one, before the series
            "Smith, A. B., 1999a, Glacial geology: the Puget lobe: Washington "
            "Division of Geology and Earth Resources Open File Report 99-1, 12 p.",
            {"title": "Glacial geology: the Puget lobe", "publication_date": "1999"},
        ),
        ("Unpublished mapping by the survey", {}),
        (None, {}),
    ],
)
def test_reference_parts(reference, expected):
    assert ing.reference_parts(reference) == expected


def test_map_id_reads_one_publication_number_spelled_three_ways():
    fam = ds.FAMILY_BY_NAME["wa_surface"]
    ids = {
        ds.map_id(fam, [pub, "Raymond"]) for pub in ("OF67_265", "OF67-265", "of67 265")
    }
    assert ids == {"OF67 265 | RAYMOND"}
    assert ds.map_id(fam, [None, " "]) is None
    assert ds.scope_columns(
        fam, ["DATA_SOURCES_INT_PUB_NUMBER", "DATA_SOURCE_INT_MAP"]
    ) == ("DATA_SOURCES_INT_PUB_NUMBER",)
    # One column, as before: the value itself, upper-cased.
    ak = ds.FAMILY_BY_NAME["ak_gems"]
    assert ds.scope_columns(ak, ["Map_Unit", "Product_ID"]) == ("Product_ID",)
    assert ds.map_id(ak, [" {5830e828-aa} "]) == "{5830E828-AA}"


def test_budgeted_split_maps_get_their_file_reference_back(tmp_path):
    # The child process sees list indices, not FileReference rows; each
    # map's result must get its row back like the container's does.
    root = tmp_path / "pkg"
    root.mkdir()
    _multi_map_gdb(root / "ak_gems_mm_db.gdb")
    ref = {"id": "fr-1", "storage_key": "raw/x/dds24.zip"}
    (tmp_path / "work").mkdir()
    res = ing.ingest_sources_budgeted([(ref, root)], tmp_path / "work", timeout=120)
    assert res.origin is ref or res.origin == ref
    assert [m.origin for m in res.maps] == [ref, ref]
    assert res.maps[0].selection.group.origin == ref


def test_multi_map_container_without_map_column_on_polygons_is_not_joined(tmp_path):
    # The DMU spans two maps, but the polygons don't say which map they
    # belong to: no split, and no code join across maps.
    res = ing.ingest_local(
        [_multi_map_gdb(tmp_path / "ak_gems_mm_db.gdb", poly_product_ids=None)]
    )
    assert res.maps is None and len(res.features) == 4
    assert (res.units, res.sidecars, res.unit_column) == ([], [], "")
    assert "compilation of 2 maps" in res.note and "names no product_id" in res.note
    assert "#157" in res.note


def test_gdb_preferred_over_shapefile_export(tmp_path):
    root = tmp_path / "pub"
    root.mkdir()
    _gdb(
        root / "q.gdb",
        {
            "MapUnitPolys": _polys(3),
            "DescriptionOfMapUnits": _dmu(),
            "GeoMaterialDict": pd.DataFrame({"GeoMaterial": ["x"]}),
        },
    )
    shp = root / "q-open"
    shp.mkdir()
    pyogrio.write_dataframe(_polys(3), shp / "GM_MapUnitPolys.shp")
    _dmu().to_csv(shp / "DescriptionOfMapUnits.csv", index=False)
    pd.DataFrame({"GeoMaterial": ["x"]}).to_csv(
        shp / "GeoMaterialDict.csv", index=False
    )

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
    pd.DataFrame({"GeoMaterial": ["x"]}).to_csv(
        shp / "GeoMaterialDict.csv", index=False
    )

    res = ing.ingest_local([shp])
    assert res.selection.family.name == "gems"
    assert res.selection.polygon.name == "GM_MapUnitPolys"
    assert res.selection.unit_table.path.name == "DescriptionOfMapUnits.csv"
    assert len(res.units) == 3


def test_ugs_lookup_csv_and_geologic_units_layer(tmp_path):
    d = tmp_path / "ugs"
    d.mkdir()
    pyogrio.write_dataframe(
        _polys(2, UnitSymbol=["Qal", "Tb"]), d / "Antelope_GeologicUnits.shp"
    )
    pyogrio.write_dataframe(_lines(30), d / "Antelope_CrossSectionLines.shp")
    pd.DataFrame(
        {
            "UnitSymbol": ["Qal", "Tb"],
            "UnitName": ["Alluvium", "Basalt"],
            "Age_Strat": ["Holocene", "Miocene"],
            "Description": ["long " * 100, "dark"],
            "Composition": ["sand", "basalt"],
            "Genesis": ["fluvial", ""],
        }
    ).to_csv(d / "Antelope_GeoUnitsAttributes.csv", index=False)

    res = ing.ingest_local([d])
    assert res.selection.family.name == "ugs"
    assert res.selection.polygon.name == "Antelope_GeologicUnits"
    assert res.selection.unit_table is None and res.unit_column == "UnitSymbol"
    # The lookup table is found as a sidecar, and its rows beat the polygons'.
    (sc,) = res.sidecars
    assert (sc.description_source, sc.path) == (
        "lookup_table",
        "Antelope_GeoUnitsAttributes.csv",
    )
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
    attrs = dict(
        UnitSymbol=["Qal", "Tb", "Qal"],
        UnitName=["Alluvium", "Basalt", "Alluvium"],
        Age_Strat=["Holocene", "Miocene", "Holocene"],
        Description=["Sand. " * 60, "Dark lava.", "Sand. " * 60],
    )
    _gdb(
        d / "Map.gdb",
        {
            "Map_GeologicUnits": _polys(3, **attrs),
            "Map_GeologicUnits_labels": _polys(9, TextString=list("abcdefghi")),
        },
    )
    pyogrio.write_dataframe(
        _polys(3, **attrs), d / "shapefiles" / "Map_GeologicUnits.shp"
    )
    (d / "Map_GIS Map attributes.csv").write_bytes(
        b"Geologic map of somewhere,,,\r,,,\rUnitSymbol,UnitName,AgeStrat,Description\r"
        b'Qal,Alluvium,Holocene,"Sand, gravel. The whole text."\rTb,Basalt,Miocene,Dark lava flows.\r'
    )

    res = ing.ingest_local([d])
    sel = res.selection
    assert (sel.family.name, sel.group.kind, sel.polygon.name) == (
        "ugs",
        "gdb",
        "Map_GeologicUnits",
    )
    attr = {u["unit_code_norm"]: u for u in res.units}
    assert attr["Qal"]["description_source"] == "attribute"
    assert len(attr["Qal"]["description"]) > 254  # the gdb's text, uncut
    (sc,) = [s for s in res.sidecars if s.description_source == "lookup_table"]
    assert (sc.path, sc.coverage) == ("Map_GIS Map attributes.csv", 1.0)
    best = {
        u["unit_code_norm"]: u for u in reversed(ing.local_units(res))
    }  # first wins
    assert best["Qal"]["description"] == "Sand, gravel. The whole text."
    assert best["Tb"]["age_text"] == "Miocene"


def test_ugs_legacy_geounits_without_descriptions(tmp_path):
    # 30'x60' maps digitized from older plates: geounits.shp with upper-case
    # UNITSYMBOL / UNITNAME / AGE and no description (that is in the booklet).
    d = tmp_path / "nephi"
    d.mkdir()
    pyogrio.write_dataframe(
        _polys(
            3,
            UNITSYMBOL=["Qd", "QTcf", "Qd"],
            UNITNAME=["Dune sand", "Coalesced fans", "Dune sand"],
            AGE=["Holocene", "Pliocene", "Holocene"],
        ),
        d / "geounits.shp",
    )
    res = ing.ingest_local([d])
    assert res.selection.family.name == "ugs" and res.unit_column == "UNITSYMBOL"
    assert [
        (u["unit_code_norm"], u["name"], u["age_text"], u["description"])
        for u in res.units
    ] == [
        ("Qd", "Dune sand", "Holocene", None),
        ("QTcf", "Coalesced fans", "Pliocene", None),
    ]
    cov = ing.local_coverage(res)
    assert (cov["match_rate"], cov["description_rate"]) == (1.0, 0.0)


def test_ugs_needs_unit_symbol_on_the_polygons(tmp_path):
    d = tmp_path / "other"
    d.mkdir()
    pyogrio.write_dataframe(_polys(2, MapUnit=["Qal", "Tb"]), d / "GeologicUnits.shp")
    assert ing.ingest_local([d]).selection.family is None


@pytest.mark.parametrize(
    "name,expected",
    [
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
        (
            "VernonNE_GeologicUnits_labels",
            False,
        ),  # annotation, more features than the units
        ("SugarHouse_GeologicUnits_overlays1", False),
        ("AllensRanch_GeologicUnits_leaders", False),
        ("M216DM_Magna_GeologicFeatures_mask", False),
        ("geounit_lbl", False),
    ],
)
def test_ugs_polygon_names(name, expected):
    assert bool(ds._UGS_UNITS.match(ds.normalize_name(name))) is expected


@pytest.mark.parametrize(
    "text,delimiter",
    [
        ("a,b,c\n1,2,3\n", ","),
        # UGS M-298DM: '|'-delimited, commas inside the text.
        (
            "OBJECTID|UnitSymbol|Description\n1|Qh|Fill, disturbed land, and debris, mostly.\n"
            "2|Qa|Sand, silt, clay.\n",
            "|",
        ),
        ("a\tb\n1\t2\n", "\t"),
        ("Title only\n\nname\n", ","),
        ("", ","),
    ],
)
def test_csv_delimiter(text, delimiter):
    assert ds.csv_delimiter(text) == delimiter


def test_csv_header_below_a_banner_with_bare_cr(tmp_path):
    # UGS OFR-698DR: this used to raise "new-line character seen in unquoted field".
    p = tmp_path / "t.csv"
    p.write_bytes(
        b"Title of the map,,\r,,\rUnitSymbol,UnitName,Description\rQal,Alluvium,Sand\r"
    )
    assert ds._csv_header(p) == ("UnitSymbol", "UnitName", "Description")


def test_decode_utf8_cp1252_and_a_cut_start():
    assert ds._decode("﻿Unité,Âge".encode()) == "Unité,Âge"
    assert ds._decode("Unité,Âge".encode("cp1252")) == "Unité,Âge"
    # The first bytes of a file can end inside a character: drop it, stay UTF-8.
    cut = "Unité,Âge".encode()[:-3]  # ends with half of 'Â'
    assert ds._decode(cut, final=False) == "Unité,"


def test_fallback_picks_one_hinted_polygon_layer(tmp_path):
    d = tmp_path / "in"
    d.mkdir()
    pyogrio.write_dataframe(_polys(1, NAME=["Adams"]), d / "adams_boundary.shp")
    pyogrio.write_dataframe(
        _polys(4, LABEL=list("abcd")), d / "adams_geology_polys.shp"
    )
    res = ing.ingest_local([d])
    assert res.selection.family is None
    assert set(res.features["source_layer"]) == {"adams_geology_polys"}


# ---------------------------------------------------------------------------
# Reference layers and cross-group ranking without a family (#87)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name,expected",
    [
        # PLS grids, well data, cross sections, links, annotation, labels
        ("pls_sectpy3", True),
        ("chis_pls_sectpy3", True),
        ("pls_polygon", True),
        ("plss_benton", True),
        ("chis_pls_twpshpy3", True),
        ("town_range", True),
        ("cwi_strat_tmp", True),
        ("Winona_qdi_strat", True),
        ("lixpy_cwi", True),
        ("xs_lixpy", True),
        ("50x_01_lixpy", True),
        ("X_sec_Clip", True),
        ("xs05_pg", True),
        ("bg_links", True),
        ("bsan_annotation", True),
        ("tic_labels", True),
        ("VernonNE_GeologicUnits_labels", True),
        ("Deadwood_South_Cross_Section_AA_Geology", True),
        ("Deadwood_South_Geology_1", False),
        # DGGS Kavik River: hydrography and a PLS section grid beside kavik_Q_units
        ("hydro_polygons", True),
        ("sec_grid_clip", True),
        ("kavik_Q_units", False),
        ("Hydrostratigraphic_Units", False),
        ("hydrogeology_poly", False),
        ("rdf2024-19-border-webmercator", True),
        ("Pringle_Map_Border_1", True),
        # Michigan GS Colon quad map package: a world MGRS grid, 40,935 cells
        ("Colon_MGRSREgion", True),
        ("Colon_Litho", False),
        # cultural / hydrographic / boundary layers with no geology hint
        ("lake_openwpy3", True),
        ("counties", True),
        ("cnty_outln", True),
        ("Local_Roads", True),
        ("State_lines", True),
        ("chis_bdry_counpy2", True),
        # place names inside real map-unit layer names
        ("Fullerton_Lake_Surface_Geology", False),
        ("Lake_County_Geology", False),
        ("WindowsSection_GeologicUnits", False),
        ("surficial_geology", False),
        ("Bedrock Geology", False),
        ("MapUnitPolys", False),
        ("sgpg", False),
        ("StGeorge_quads", True),
        # unit symbols used as shapefile names (one file per unit)
        ("Xs", False),
        ("Tic", False),
        ("Qds", False),
        # correlation charts and legends drawn in map coordinates (OF 97-97
        # alq_corr.e00: "Correlation table for the units", with PTYPE codes)
        ("alq_corr_PAL", True),
        ("ccq_corr", True),
        ("Correlation_Polys", True),
        # the sheet's scale bar as a polygon coverage (GSA scalebar.e00)
        ("scalebar_PAL", True),
        ("Scale_Bar", True),
        ("map_legend", True),
        ("Explanation_poly", True),
        ("Corridor_Geology", False),
        ("Corralitos_MapUnitPolys", False),
    ],
)
def test_reference_names(name, expected):
    assert ds.is_reference_name(name) is expected


@pytest.mark.parametrize(
    "name,hint",
    [
        ("surficial_geology", 3),
        ("Cook_SurficialGeology_PeatLks", 3),
        ("sgpg", 3),
        ("sgnt_pg", 3),
        ("Luna Surface Geology", 3),
        ("sgknrpg_PAL", 3),
        ("sgpgcd_PAL", 3),
        ("ocknpg_PAL", 0),
        ("Bedrock Geology", 2),
        ("bedrock_polygons_chis", 2),
        ("bgpg_PAL", 2),
        ("GeologicUnits", 2),
        ("MapUnitArea", 2),
        ("ftmogeo", 2),
        ("Colon_Litho", 2),
        ("Pgr_polygon", 1),
        ("Qal_PAL", 1),
        # Vermont GS: the unit polygons are a layer named 'contacts'
        ("contacts", 2),
        ("contacts_PAL", 2),
        ("aquifer_shallow_unconfine", 2),
        # derived maps get no hint even with geology words in the name
        ("Depth_to_Bedrock_polygons", 0),
        ("bedrock_topography", 0),
        ("dtpg", 0),
        ("stackedsands", 0),
        ("bedrock_outcrop", 0),
        ("thck_qs2", 0),
        ("Qds", 0),
        ("bedrock_topo_ply", 0),
        ("Surficial_Masks_old", 0),
        # place names that look like derived-map words
        ("Toponas_geology", 2),
        ("Sand_Hills_geology", 2),
        ("ql_silt_clay_sand", 0),
        ("geophys_poly", 1),
    ],
)
def test_name_hint(name, hint):
    assert ds.name_hint(name) == hint


def test_vt_family_prefers_map_unit_over_a_sparse_unit_column():
    # Michigan GS Duck Lake quad: SurficialUnits carries UNIT, UNIT_1, MAP_UNIT.
    fam = ds.FAMILY_BY_NAME["vt_surficial"]
    assert fam.unit_column_in(["UNIT", "UNIT_1", "MAP_UNIT", "muname"]) == "MAP_UNIT"
    assert fam.unit_column_in(["UNIT", "MAJOR_UNIT"]) == "UNIT"


def _layer(name, geom="MultiPolygon", n=10, path=Path("x")):
    return ds.Layer(path=path, layer=name, name=name, geom_type=geom, feature_count=n)


def _group(kind, path, *layers):
    return ds.Group(kind=kind, path=Path(path), layers=list(layers))


def test_hinted_loose_shapefile_beats_gdb_of_reference_layers():
    # Renville County Atlas Part A (c28_cd.zip): previously Renville.gdb/pls_sectpy3.
    groups = [
        _group(
            "gdb",
            "spatial/Renville.gdb",
            _layer("pls_sectpy3", n=1004),
            _layer("lake_openwpy3", n=300),
        ),
        _group("gdb", "spatial/outcrop.gdb", _layer("outcrop", n=40)),
        _group(
            "loose",
            "c28_cd",
            _layer("surficial_geology", "Polygon", 700),
            _layer("Bedrock Geology", "Polygon", 900),
            _layer("thck_qs2", "LineString", 5000),
        ),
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
            table = max(
                set(path.glob("*.gdbtable")) - before
            )  # after the system tables
            table.with_name(table.name + ".sdc").write_bytes(b"")
    return path


def test_sdc_gdb_is_logged_and_the_shapefile_copy_selected(tmp_path, caplog):
    # USGS DS 425 (#94): Surficial_materials.gdb lists only State_lines; the
    # polygons come from USGS_DS_425_SHAPES.zip.
    gdb = _sdc_gdb(
        tmp_path / "USGS_DS_425" / "Surficial_materials.gdb",
        {
            "Surficial_materials": _polys(4, UNIT_CODE=[11, 12, 11, 12]),
            "State_lines": _lines(3),
        },
        sdc="Surficial_materials",
    )
    shapes = tmp_path / "USGS_DS_425_SHAPES"
    shapes.mkdir()
    pyogrio.write_dataframe(
        _polys(4, UNIT_CODE=[11, 12, 11, 12]), shapes / "Surficial_materials.shp"
    )

    [g] = ds.inventory(gdb.parent)
    assert [lyr.name for lyr in g.layers] == ["State_lines"]
    assert g.unreadable == ("Surficial_materials",)

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="ingest.detect_schema"):
        res = ing.ingest_local([shapes, gdb.parent])
    assert res.selection.group.kind == "loose"
    assert res.selection.polygon.label() == "Surficial_materials.shp"
    [w] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert "Surficial_materials.gdb" in w and "Smart Data Compression" in w


def test_sdc_gdb_alone_is_unsupported(tmp_path):
    gdb = _sdc_gdb(
        tmp_path / "pub" / "Surficial_materials.gdb",
        {
            "Surficial_materials": _polys(2),
            "State_lines": _lines(3),
        },
        sdc="Surficial_materials",
    )
    with pytest.raises(
        ds.UnsupportedFormat,
        match=r"Smart Data Compression.*Surficial_materials\.gdb \(Surficial_materials\)",
    ):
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
    g = _group(
        "gdb",
        "atlas.gdb",
        _layer("Depth_to_Bedrock_polygons", n=4000),
        _layer("bedrock_geology", n=900),
        _layer("sgpg_polygon", n=300),
    )
    assert ds.select([g]).polygon.name == "sgpg_polygon"
    g.layers.pop()
    assert ds.select([g]).polygon.name == "bedrock_geology"


def test_family_selection_ignores_name_hints():
    gems = _group(
        "gdb",
        "quad.gdb",
        _layer("MapUnitPolys", n=3),
        _layer("DescriptionOfMapUnits", None, 3),
        _layer("GeoMaterialDict", None, 1),
    )
    loose = _group("loose", "pub", _layer("surficial_geology", "Polygon", 500))
    sel = ds.select([loose, gems])
    assert sel.family.name == "gems" and sel.polygon.name == "MapUnitPolys"


def _gems_group(path, n):
    return _group(
        "gdb",
        path,
        _layer("MapUnitPolys", n=n),
        _layer("DescriptionOfMapUnits", None, 3),
        _layer("GeoMaterialDict", None, 1),
    )


@pytest.mark.parametrize(
    "bedrock, surficial",
    [
        # CGS OF-22-16D Montrose: the bedrock map has more polygons (999)
        (
            "GIS_Data/OF_22_16D_Montrose_Bedrock_Database/OF_22_16D_Montrose_Bedrock.gdb",
            "GIS_Data/OF_22_16D_Montrose_Surficial_Database/OF_22_16D_Montrose_Surficial.gdb",
        ),
        # CGS OF-22-13D Delta: the folder is misspelt, the gdb is not
        (
            "GIS_Data/OF_22_13D_Delta_Bedrock_Database/OF_22_13D_Delta_Bedrock.gdb",
            "GIS_Data/OF_22_13D_Delta_Surfical_Database/OF_22_13D_Delta_Surficial.gdb",
        ),
        # only the folder says which map it is
        ("pub/Bedrock_Geology/quad.gdb", "pub/Surficial_Geology/quad.gdb"),
    ],
)
def test_surficial_gems_container_beats_bedrock_one(bedrock, surficial):
    b, s = _gems_group(bedrock, 999), _gems_group(surficial, 400)
    for order in ([b, s], [s, b]):
        sel = ds.select(order)
        assert sel.group is s and not sel.plates


def test_unnamed_gems_containers_still_go_by_polygon_count():
    small, big = _gems_group("pub/a.gdb", 10), _gems_group("pub/b.gdb", 20)
    assert ds.select([small, big]).group is big


def _sdgs_layer(name, n):
    layer = _layer(name, n=n)
    layer.fields = ("Formation_Name", "Formation_Symbol", "Shape_Length", "Shape_Area")
    return layer


def test_family_never_selects_a_cross_section():
    # SDGS Spearfish.gdb: only the cross sections match '<Quad>_Geology'; the
    # map itself is Spearfish_Geology_1. Previously ingested as sdgs /
    # Spearfish_Cross_Section_BB_Geology (44 polygons).
    g = _group(
        "gdb",
        "Spearfish.gdb",
        _sdgs_layer("Spearfish_Geology_1", 641),
        _sdgs_layer("Spearfish_Cross_Section_AA_Geology", 35),
        _sdgs_layer("Spearfish_Cross_Section_BB_Geology", 44),
        _layer("Spearfish_Geology_Labels_1", n=583),
    )
    sel = ds.select([g])
    assert sel.family.name == "sdgs" and sel.polygon.name == "Spearfish_Geology_1"

    # A cross section alone is neither a family's layer nor a fallback pick.
    xs = _group(
        "gdb", "Pringle.gdb", _sdgs_layer("Pringle_Cross_Section_A_Geology", 43)
    )
    assert ds.detect_family(xs) is None and ds.select([xs]) is None


def test_reference_container_gets_no_family():
    xsec = _group(
        "gdb",
        "xsec_model.gdb",
        _layer("MapUnitPolys", n=900),
        _layer("DescriptionOfMapUnits", None, 9),
    )
    assert ds.detect_family(xsec) is None and ds.select([xsec]) is None


def test_county_atlas_archive_selects_geology_shapefile(tmp_path):
    """End to end on a Renville-shaped package (acceptance for #87)."""
    spatial = tmp_path / "c28_cd" / "spatial"
    spatial.mkdir(parents=True)
    pyogrio.write_dataframe(
        _polys(5, QUNIT=list("abcde")), spatial / "surficial_geology.shp"
    )
    pyogrio.write_dataframe(
        _polys(8, BUNIT=list("abcdefgh")), spatial / "Bedrock Geology.shp"
    )
    _gdb(
        spatial / "Renville.gdb",
        {
            "pls_sectpy3": _polys(40, TWP=["T1"] * 40),
            "lake_openwpy3": _polys(20, NAME=["lake"] * 20),
            "city": _polys(3, NAME=["Olivia"] * 3),
        },
    )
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
# One polygon layer per map unit (Oklahoma GS OGQ, #24)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name,code",
    [
        ("Qal", "Qal"),
        ("Qtg1", "Qtg1"),
        ("COag", "COag"),
        ("Pcv1", "Pcv1"),
        ("Pgr_polygon", "Pgr"),
        ("Water", "Water"),
        ("af", "af"),
        ("Petroleum_Well", None),
        ("Map_Extent", None),
        ("Large_Collapse", None),
        ("Tailings", None),
        ("Sand_Bar", None),
        ("Quarry", None),
        ("PsnL", None),
    ],
)
def test_unit_layer_code(name, code):
    assert ds.unit_layer_code(name) == code


def _ogq_group(*extra):
    """OGQ-54 Edmond, as inventoried: per-unit polygons with only an ID,
    point and line layers beside them."""
    return _group(
        "loose",
        "OGQ-54_Edmond_24K",
        *(
            ds.Layer(
                path=Path(f"{n}.shp"),
                layer=None,
                name=n,
                geom_type="Polygon",
                fields=("ID",),
                feature_count=c,
            )
            for n, c in (
                ("Pgr", 22),
                ("Phy", 9),
                ("Qal", 9),
                ("Qtg1", 3),
                ("Qtg4", 3),
                ("Water", 3),
                ("af", 2),
            )
        ),
        _layer("Petroleum_Well", "Point", 400),
        _layer("Unit_Contact", "LineString", 50),
        _layer("Exotic_Cobble", "Point", 6),
        *extra,
    )


def test_per_unit_layers_are_selected_together():
    sel = ds.select([_ogq_group(_layer("Map_Extent", "Polygon", 1))])
    assert [c for c, _ in sel.unit_layers] == [
        "Pgr",
        "Phy",
        "Qal",
        "Qtg1",
        "Qtg4",
        "Water",
        "af",
    ]
    assert sel.family is None and sel.polygon.name == ds.UNIT_LAYERS_NAME
    assert sel.polygon.feature_count == 51
    assert sel.polygon_layer_names == {
        "Pgr",
        "Phy",
        "Qal",
        "Qtg1",
        "Qtg4",
        "Water",
        "af",
    }
    assert sel.polygon.has_column("MapUnit")


def test_per_unit_group_beats_an_unhinted_layer_but_not_a_geology_layer():
    # OGQ-83 Sapulpa North: the per-unit layers are in an .mdb, and the
    # loose shapefiles beside it are base-map water (597 polygons).
    pgeo = _group(
        "pgeo",
        "Sapulpa_North_Geologic_Map_pgeo.gpkg",
        *(_layer(n, n=5) for n in ("Pnb", "Phs", "Pcv1", "Psm", "Qal")),
    )
    loose = _group(
        "loose",
        "OGQ-83",
        _layer("Water", "Polygon", 597),
        _layer("Sand_Bar", "Polygon", 5),
    )
    assert ds.select([loose, pgeo]).group is pgeo
    geology = _group("gdb", "q.gdb", _layer("geology_polys", n=10))
    assert ds.select([pgeo, geology]).group is geology


@pytest.mark.parametrize(
    "change",
    [
        "geology layer",
        "two codes",
        "lowercase only",
        "attributes",
        "minority",
    ],
)
def test_groups_not_laid_out_per_unit(change):
    def poly(name, n=5, fields=("ID",)):
        return ds.Layer(
            path=Path(f"{name}.shp"),
            layer=None,
            name=name,
            geom_type="Polygon",
            fields=fields,
            feature_count=n,
        )

    layers = [poly("Qal"), poly("Pgr"), poly("Qtg")]
    if change == "geology layer":  # the unit layer is the geology one
        layers.append(poly("geology", 50, ("ID", "UNIT")))
    elif change == "two codes":
        layers.pop()
    elif change == "lowercase only":  # Minnesota GS abbreviations
        layers = [poly(n) for n in ("qspg", "papg", "ocpg", "copg")]
    elif change == "attributes":  # a unit layer carrying its own attributes
        layers[0] = poly("Qal", fields=("ID", "UNIT", "NAME", "AGE"))
    elif change == "minority":
        layers += [poly(n) for n in ("Map_Extent", "Sand_Bar", "Large_Collapse")]
    g = _group("loose", "pub", *layers)
    assert ds.unit_layers(g) == []
    assert not ds.select([g]).unit_layers


def _ogq_archive(tmp_path) -> Path:
    """An OGQ-shaped GIS zip: per-unit polygon shapefiles with only an ID,
    point/line layers, a polygon of mine tailings from the base map, and a
    line twin of a unit layer."""
    d = tmp_path / "OGQ-61_Sperry_24K"
    d.mkdir()
    nad27 = 26715
    for i, (name, n) in enumerate((("Qal", 3), ("Pog", 2), ("Psm", 4), ("af", 1))):
        pyogrio.write_dataframe(
            _polys(n, crs=nad27, y0=Y0 + 20 * i, ID=list(range(n))), d / f"{name}.shp"
        )
    pyogrio.write_dataframe(
        _polys(2, crs=nad27, test=["aaaa", "bbbbbb"], test2=["a", "b"]),
        d / "Pcb_polygon.shp",
    )
    pyogrio.write_dataframe(_polys(1, crs=26915, ID=[0]), d / "Water.shp")  # NAD83
    pyogrio.write_dataframe(
        _polys(40, crs=nad27, ID=list(range(40))), d / "Tailings.shp"
    )
    pyogrio.write_dataframe(_lines(3, crs=nad27), d / "Pcb_polyline.shp")
    pyogrio.write_dataframe(_lines(9, crs=nad27), d / "Unit_Contact.shp")
    wells = gpd.GeoDataFrame(
        {"ID": [1, 2]}, geometry=gpd.points_from_xy([X0, X0 + 1], [Y0, Y0]), crs=nad27
    )
    pyogrio.write_dataframe(wells, d / "Petroleum_Well.shp")
    return _zip_dir(d, tmp_path / "OGQ-61.zip")


def test_per_unit_archive_ingests_every_unit_layer(tmp_path):
    res = ing.ingest_local([_ogq_archive(tmp_path)])
    sel = res.selection
    assert res.unit_column == "MapUnit" and res.source_crs == "EPSG:26715"
    assert set(res.features["source_layer"]) == {
        "Qal",
        "Pog",
        "Psm",
        "af",
        "Pcb_polygon",
        "Water",
    }
    assert len(res.features) == 13 and res.features.crs.to_epsg() == 4326
    attrs = {}
    for layer, a in zip(res.features["source_layer"], res.features["attrs"]):
        attrs.setdefault(layer, []).append(json.loads(a))
    # The layer's own fields are kept; the unit code comes from its name.
    assert attrs["Pcb_polygon"] == [
        {"MapUnit": "Pcb", "test": "aaaa", "test2": "a"},
        {"MapUnit": "Pcb", "test": "bbbbbb", "test2": "b"},
    ]
    assert attrs["Water"] == [{"MapUnit": "Water", "ID": 0}]
    polys = res.features[res.features["source_layer"].isin(sel.polygon_layer_names)]
    codes = ing.feature_unit_codes(polys["attrs"], res.unit_column)
    assert {c["unit_code_raw"]: c["n_features"] for c in codes} == {
        "Qal": 3,
        "Pog": 2,
        "Psm": 4,
        "af": 1,
        "Pcb": 2,
        "Water": 1,
    }
    cov = ing.local_coverage(res)
    assert cov["codes_in_features"] == 6 and cov["codes_matched"] == 0


def test_reingest_of_per_unit_layers_writes_codes_from_every_layer():
    members = [
        (
            c,
            ds.Layer(
                path=Path(f"{c}.shp"),
                layer=None,
                name=c,
                geom_type="Polygon",
                fields=("ID",),
                feature_count=1,
            ),
        )
        for c in ("Qal", "Pgr", "Qtg")
    ]
    group = ds.Group("loose", Path("."), [lyr for _, lyr in members])
    poly = ds._unit_layers_polygon(group, members)
    sel = ds.Selection(group, None, poly, None, None, unit_layers=tuple(members))
    feats = gpd.GeoDataFrame(
        {
            "source_layer": ["Qal", "Pgr", "Qtg", "Unit_Contact"],
            "attrs": [
                json.dumps({"ID": 1, "MapUnit": c}) for c in ("Qal", "Pgr", "Qtg", "x")
            ],
            "geom": [box(0, 0, 1, 1)] * 4,
        },
        geometry="geom",
        crs=4326,
    )
    res = ing.IngestResult(
        features=feats,
        selection=sel,
        units=[],
        source_crs="EPSG:4326",
        unit_column="MapUnit",
        origin={"id": "fr-1"},
        root=Path("."),
        sidecars=[],
    )
    conn = _ScalarConn("MapUnit")
    ing._write_unit_rows(conn, "ds-1", res)
    upd = next(p for s, p in conn.calls if "UPDATE dataset" in s)
    assert upd["u"] == "MapUnit" and "mapunit" in upd["fields"]
    inserts = [p for s, p in conn.calls if "INSERT INTO feature_unit_codes" in s]
    assert sorted(p["unit_code_raw"] for p in inserts) == ["Pgr", "Qal", "Qtg"]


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


@pytest.mark.parametrize(
    "xml,epsg",
    [
        (
            "<Esri><DataProperties><coordRef><peXml>&lt;ProjectedCoordinateSystem&gt;&lt;WKT&gt;"
            'PROJCS["NAD_1983_UTM_Zone_12N",GEOGCS["GCS_North_American_1983",DATUM["D_North_American_1983",'
            'SPHEROID["GRS_1980",6378137.0,298.257222101]],PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]],'
            'PROJECTION["Transverse_Mercator"],PARAMETER["False_Easting",500000.0],PARAMETER["False_Northing",0.0],'
            'PARAMETER["Central_Meridian",-111.0],PARAMETER["Scale_Factor",0.9996],PARAMETER["Latitude_Of_Origin",0.0],'
            'UNIT["Meter",1.0],AUTHORITY["EPSG",26912]]&lt;/WKT&gt;&lt;/ProjectedCoordinateSystem&gt;'
            "</peXml></coordRef></DataProperties></Esri>",
            26912,
        ),
        (
            '<refSysInfo><RefSystem><refSysID><identCode code="26915"/></refSysID></RefSystem></refSysInfo>',
            26915,
        ),
        (FGDC_UTM10_NAD83.replace("1983", "1927"), 26710),
        (
            "<metadata><spref><horizsys><geograph/><geodetic><horizdn>WGS 84</horizdn>"
            "</geodetic></horizsys></spref></metadata>",
            4326,
        ),
        ("<metadata><idinfo/></metadata>", None),
    ],
)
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
    assert (out / "l2_unz" / "l3.zip").exists()  # depth 2 expanded
    assert not (out / "l2_unz" / "l3_unz").exists()  # depth 3 not


def test_zip_detected_by_content_not_suffix(tmp_path):
    z = tmp_path / "ADGM-123"  # AZGS collection download: no extension
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("a/readme.txt", "x")
    assert ing.expand_archive(z, tmp_path / "out") == tmp_path / "out"


def test_pgeo_without_driver_or_ogr2ogr_is_unsupported(tmp_path, monkeypatch):
    (tmp_path / "Needles24.mdb").write_bytes(b"\x00" * 64)
    monkeypatch.setattr(pyogrio, "list_drivers", lambda: {})
    monkeypatch.setattr("shutil.which", lambda _: None)
    with pytest.raises(ds.UnsupportedFormat, match="PGeo"):
        ds.inventory(tmp_path)


def test_pgeo_copies_with_one_name_convert_to_separate_files(tmp_path, monkeypatch):
    """CGS ArcReader packages (OF-09-03 Elizabeth) ship data/cw00/Elizabeth.mdb
    (the geology) beside cw10/ and cw20/Elizabeth.mdb (a hillshade). Each must
    keep its own GeoPackage, or the last conversion overwrites the others."""
    import subprocess

    import geopandas as gpd
    from shapely.geometry import box

    root = tmp_path / "GIS_Data" / "ArcReader" / "data"
    for cw in ("cw00", "cw10", "cw20"):
        (root / cw).mkdir(parents=True)
        (root / cw / "Elizabeth.mdb").write_bytes(b"\x00" * 64)

    def fake_ogr2ogr(args, **kwargs):
        out, mdb = Path(args[3]), Path(args[4])
        name = "geology" if mdb.parent.name == "cw00" else "elizabeth_hillshade315"
        gpd.GeoDataFrame(
            {"FMT": ["Qa"]}, geometry=[box(0, 0, 1, 1)], crs="EPSG:26913"
        ).to_file(out, layer=name, driver="GPKG")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(pyogrio, "list_drivers", lambda: {})
    monkeypatch.setattr("shutil.which", lambda _: "/usr/bin/ogr2ogr")
    monkeypatch.setattr(subprocess, "run", fake_ogr2ogr)
    groups = ds.inventory(tmp_path, tmp_path / "work")

    assert len({g.path for g in groups}) == 3
    by_layer = {lyr.name: g for g in groups for lyr in g.layers}
    geology = by_layer["geology"]
    assert [lyr.name for lyr in geology.layers] == ["geology"]
    assert pyogrio.list_layers(geology.path)[:, 0].tolist() == ["geology"]


def test_pgeo_conversion_is_retried_without_feature_ids(tmp_path, monkeypatch, caplog):
    """GSA DMCH020_data.mdb: one layer's OBJECTID repeats, GeoPackage refuses
    it as the key, and ogr2ogr leaves a file with no layers at all."""
    import subprocess

    import geopandas as gpd
    from shapely.geometry import box

    (tmp_path / "DMCH020_data.mdb").write_bytes(b"\x00" * 64)
    calls = []

    def fake_ogr2ogr(args, **kwargs):
        calls.append(args)
        out = Path(args[-2])
        assert not out.exists()  # the failed try's file is not appended to
        if "-unsetFid" not in args:
            out.write_bytes(b"")
            err = (
                "Warning 1: Feature id 0 not preserved\n"
                "ERROR 1: failed to execute insert : UNIQUE constraint failed: LavaRoads.OBJECTID\n"
                "ERROR 1: Unable to write feature 0 from layer LavaRoads.\n"
            )
            return subprocess.CompletedProcess(args, 1, "", err)
        gpd.GeoDataFrame(
            {"unit_label": ["Qa"]}, geometry=[box(0, 0, 1, 1)], crs="EPSG:26911"
        ).to_file(out, layer="geologicunits", driver="GPKG")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(pyogrio, "list_drivers", lambda: {})
    monkeypatch.setattr("shutil.which", lambda _: "/usr/bin/ogr2ogr")
    monkeypatch.setattr(subprocess, "run", fake_ogr2ogr)
    [g] = ds.inventory(tmp_path, tmp_path / "work")

    assert len(calls) == 2 and [lyr.name for lyr in g.layers] == ["geologicunits"]
    assert "UNIQUE constraint failed: LavaRoads.OBJECTID" in caplog.text
    assert "Unable to write feature" not in caplog.text  # the cause, not its echoes


def test_pgeo_is_converted_layer_by_layer_when_ogr2ogr_crashes(
    tmp_path, monkeypatch, caplog
):
    """GSA DMCH019_data.mdb: ogr2ogr segfaults part-way through the file, but
    converts its GeologicUnits layer when asked for that layer alone."""
    import subprocess

    import geopandas as gpd
    from shapely.geometry import box

    (tmp_path / "DMCH019_data.mdb").write_bytes(b"\x00" * 64)

    def fake_run(args, **kwargs):
        if args[0].endswith("ogrinfo"):
            listing = "1: GeologicUnits (Multi Polygon)\n2: XunitsB (3D Multi Polygon)\n3: notes\n"
            return subprocess.CompletedProcess(args, 0, listing, "")
        if args[-1].endswith(".mdb") or args[-1] == "XunitsB":
            return subprocess.CompletedProcess(args, -11, "", "")  # SIGSEGV
        out, layer = Path(args[-3]), args[-1]
        assert ("-update" in args) == out.exists()
        gpd.GeoDataFrame(
            {"Label_1": ["Qa"]}, geometry=[box(0, 0, 1, 1)], crs="EPSG:26911"
        ).to_file(out, layer=layer, driver="GPKG")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(pyogrio, "list_drivers", lambda: {})
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(subprocess, "run", fake_run)
    [g] = ds.inventory(tmp_path, tmp_path / "work")

    assert [lyr.name for lyr in g.layers] == ["GeologicUnits", "notes"]
    assert "failed on 1 of 3 layers (XunitsB)" in caplog.text


def test_standalone_pgeo_file_is_inventoried(tmp_path, monkeypatch):
    """A .mdb downloaded on its own (OF 2009-1149 RoanokeRapidsNC.mdb) is the
    root itself, not a file inside an expanded archive."""
    mdb = tmp_path / "RoanokeRapidsNC.mdb"
    mdb.write_bytes(b"\x00" * 64)
    seen = []

    def fake_open(path, workdir):
        seen.append(path)
        return ds.Group("pgeo", path, [])

    monkeypatch.setattr(ds, "_open_pgeo", fake_open)
    groups = ds.inventory(mdb, tmp_path / "work")
    assert seen == [mdb] and [g.kind for g in groups] == ["pgeo"]

    monkeypatch.setattr(ds, "_open_pgeo", lambda p, w: None)
    with pytest.raises(ds.UnsupportedFormat, match="RoanokeRapidsNC.mdb"):
        ds.inventory(mdb)


# ---------------------------------------------------------------------------
# DB writes
# ---------------------------------------------------------------------------


class _RecordingConn:
    def __init__(self):
        self.calls = []

    def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params))


def test_write_map_units_keeps_headings_and_dedupes_codes():
    units = read_dmu.map_rows(
        pd.DataFrame(
            [
                {"MapUnit": None, "Name": "HEADING A"},
                {"MapUnit": None, "Name": "HEADING B"},
                {"MapUnit": "Qal", "Name": "Alluvium"},
                {"MapUnit": " Qal ", "Name": "dup"},
            ]
        ),
        ds.FAMILY_BY_NAME["gems"],
    )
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
    poly = ds.Layer(
        path=Path(f"{layer_name}.shp"),
        layer=None,
        name=layer_name,
        geom_type="Polygon",
        fields=fields,
        feature_count=len(attrs),
    )
    feats = gpd.GeoDataFrame(
        {
            "source_layer": [layer_name] * len(attrs),
            "attrs": [json.dumps(a) for a in attrs],
            "geom": [box(0, 0, 1, 1)] * len(attrs),
        },
        geometry="geom",
        crs=4326,
    )
    sel = ds.Selection(ds.Group("loose", Path("."), [poly]), None, poly, None, None)
    return ing.IngestResult(
        features=feats,
        selection=sel,
        units=[],
        source_crs="EPSG:4326",
        unit_column=None,
        origin={"id": "fr-1"},
        root=Path("."),
        sidecars=[],
    )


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


def _assert_cleared(conn):
    sql = [s for s, _ in conn.calls]
    upd = next(s for s in sql if "s3_feature_key = NULL" in s)
    assert "bbox_minx = NULL" in upd and "unit_column" not in upd
    mu = next(p for s, p in conn.calls if "DELETE FROM map_unit" in s)
    assert mu["src"] == list(ing.INGESTER_SOURCES)
    assert any("DELETE FROM feature_unit_codes" in s for s in sql)
    # ... and the rows of the maps an earlier run split it into (#157).
    maps = next(p for s, p in conn.calls if "DELETE FROM dataset" in s)
    assert maps == {"id": "ds-1", "keep": []}


def test_reingest_ending_skipped_clears_the_old_layer():
    # Indiana PLSS-only package: was ingested as plss_benton, now has no
    # polygon map-unit layer. Its features and unit rows must go with it.
    conn = _RecordingConn()
    ing._mark_skipped(conn, "ds-1", "no polygon map-unit layer found")
    _assert_cleared(conn)
    assert conn.calls[-1][1]["status"] == "skipped"


def test_final_failure_clears_but_a_retry_keeps():
    conn = _RecordingConn()
    ing._mark_failed(
        conn, "ds-1", ing.MissingCRS("missing CRS"), attempts=1, final=True
    )
    _assert_cleared(conn)
    assert conn.calls[-1][1]["status"] == "failed"

    retry = _RecordingConn()
    ing._mark_failed(retry, "ds-1", RuntimeError("S3 timeout"), attempts=1)
    assert not any("DELETE" in s or "s3_feature_key" in s for s, _ in retry.calls)
    assert retry.calls[-1][1]["status"] == "pending"


class _ClaimConn(_RecordingConn):
    """Answers the claim SELECT with one row and the refs query with none."""

    def __init__(self, row):
        super().__init__()
        self.row = row

    def execute(self, stmt, params=None):
        super().execute(stmt, params)
        row = self.row if "FOR UPDATE SKIP LOCKED" in str(stmt) else None
        return type(
            "R",
            (),
            {
                "fetchone": lambda _s: row,
                "mappings": lambda _s: type("M", (), {"all": lambda _m: []})(),
            },
        )()


class _ClaimEngine:
    def __init__(self, row):
        self.conn = _ClaimConn(row)

    def begin(self):
        conn = self.conn

        class _Ctx:
            def __enter__(self):
                return conn

            def __exit__(self, *exc):
                return False

        return _Ctx()


def test_reingest_claims_from_any_status_and_drops_the_old_unit_column():
    engine = _ClaimEngine(("ds-1", "page-1", 3, "ingested"))
    assert ing.process_one(engine, None, "bucket", dataset_ids=["ds-1"], reingest=True)
    sql = [s for s, _ in engine.conn.calls]
    claim = next(s for s in sql if "FOR UPDATE SKIP LOCKED" in s)
    assert "status IN ('pending', 'ingested', 'failed', 'skipped', 'split')" in claim
    assert "source_layer IS NULL" in claim  # never one map of a split container
    assert engine.conn.calls[0][1]["ids"] == ["ds-1"]
    reset = next(s for s in sql if "attempts = 0" in s)
    assert "unit_column = CASE WHEN unit_column = '' THEN '' END" in reset
    # No refs: it ends skipped, and the old layer's rows are cleared.
    _assert_cleared(engine.conn)
    assert engine.conn.calls[-1][1]["status"] == "skipped"


def test_plain_claim_takes_only_pending_rows():
    engine = _ClaimEngine(None)
    assert not ing.process_one(engine, None, "bucket", dataset_ids=["ds-1"])
    assert "WHERE status = 'pending'" in engine.conn.calls[0][0]
    assert "source_layer IS NULL" in engine.conn.calls[0][0]
    with pytest.raises(ValueError):
        ing.process_one(engine, None, "bucket", reingest=True)


class _Rows(list):
    def one(self):
        assert len(self) == 1
        return self[0]


class _SplitConn(_RecordingConn):
    """Answers the container's row, the NGMDB records' links, the
    unit_column read-back of each map's dataset row, and the undescribed
    feature codes of each record's dataset (``needs``)."""

    def __init__(self, container, links, needs=None):
        super().__init__()
        self.container, self.links, self.needs = container, links, needs or {}

    def execute(self, stmt, params=None):
        super().execute(stmt, params)
        rows = _Rows(self.links if "JOIN link" in str(stmt) else [self.container])
        needs = self.needs.get((params or {}).get("id"), [])
        return type(
            "R",
            (),
            {
                "mappings": lambda _s: rows,
                "scalar": lambda _s: "map_unit",
                "scalars": lambda _s: needs,
                "rowcount": 1,
            },
        )()


class _SplitEngine(_ClaimEngine):
    def __init__(self, conn):
        self.conn = conn

    connect = _ClaimEngine.begin


class _FakeS3:
    def __init__(self):
        self.keys = []

    def put_object(self, Bucket, Key, Body):
        self.keys.append(Key)
        return {"ETag": '"etag"'}


def test_split_container_writes_a_dataset_per_map(tmp_path):
    res = ing.ingest_local([_multi_map_gdb(tmp_path / "ak_gems_mm_db.gdb")])
    for m in res.maps:
        m.origin = {"id": "fr-1"}  # the FileReference row, in process_one
    did = "6b0bd3c2-52bd-4a8a-9a4d-6a3c5d0f7e11"
    conn = _SplitConn(
        container={
            "source_page_id": "page-1",
            "source_url": "https://ngmdb.usgs.gov/Prodesc/proddesc_119219.htm",
            "title": "AK GeMS multi-map repository database",
            "authors": "Hendricks, M.D.",
            "publisher": "Alaska DGGS",
            "series": "Digital Data Series 24",
            "publication_date": "2025",
            "map_scale": None,
        },
        # Map B cites its DOI; NGMDB 12345 links the same publication's page.
        links=[
            {
                "dataset_id": "d-1",
                "url": "https://dggs.alaska.gov/pubs/id/30676",
                "source_url": "https://ngmdb.usgs.gov/Prodesc/proddesc_12345.htm",
            },
            {
                "dataset_id": "d-2",
                "url": "https://dggs.alaska.gov/pubs/id/99",
                "source_url": "https://ngmdb.usgs.gov/Prodesc/proddesc_99.htm",
            },
        ],
        # NGMDB 12345's own package describes Qal but not Qc.
        needs={"d-1": ["Qc"]},
    )
    s3 = _FakeS3()
    ing._write_split(_SplitEngine(conn), s3, "bucket", did, res, tmp_path)

    a = res.maps[0]
    mid = ing.map_dataset_id(did, a.map_info)
    key = f"features/dataset_id={mid}/part.parquet"
    assert s3.keys == [key]  # B is left to its own record
    (upsert,) = [p for s, p in conn.calls if "INSERT INTO dataset" in s]
    assert {
        k: upsert[k]
        for k in (
            "id",
            "source_page_id",
            "source_layer",
            "title",
            "publication_date",
            "map_scale",
            "classification",
            "publisher",
            "series",
            "s3_feature_key",
            "feature_count",
            "schema_family",
        )
    } == {
        "id": mid,
        "source_page_id": "page-1",
        "source_layer": "product_id={A}",
        "title": "Geologic map of A",
        "publication_date": "1972",
        "map_scale": "1:63,360",
        "classification": "bedrock",
        "publisher": "Alaska DGGS",
        "series": "Digital Data Series 24",
        "s3_feature_key": key,
        "feature_count": 1,
        "schema_family": "ak_gems",
    }
    inserts = [(s, p) for s, p in conn.calls if "INSERT INTO map_unit" in s]
    units = [p for _, p in inserts if p["dataset_id"] == mid]
    assert [p["name"] for p in units] == ["SURFICIAL DEPOSITS", "Floodplain alluvium"]
    # B's record is lent B's DMU row for the code it doesn't describe (#17).
    ((lend_sql, lent),) = [(s, p) for s, p in inserts if p["dataset_id"] != mid]
    assert "DO NOTHING" in lend_sql
    assert (lent["dataset_id"], lent["unit_code_norm"], lent["description"]) == (
        "d-1",
        "Qc",
        "Diamicton.",
    )
    assert (lent["description_source"], lent["source_filereference_id"]) == (
        "gems_dmu",
        "fr-1",
    )
    locator = json.loads(lent["source_locator"])
    assert (locator["lent_by"], locator["map"]) == (did, "product_id={B}")
    assert locator["table"] == "description_of_map_units"
    # Earlier loans go first, and before the records' needs are read.
    sql = [s for s, _ in conn.calls]
    unlend = next(i for i, s in enumerate(sql) if "'lent_by' = :id" in s)
    assert unlend < next(i for i, s in enumerate(sql) if "feature_unit_match" in s)
    codes = [p for s, p in conn.calls if "INSERT INTO feature_unit_codes" in s]
    assert [(p["dataset_id"], p["unit_code_raw"]) for p in codes] == [(mid, "Qal")]
    # The container: its own rows cleared, other maps' rows dropped, 'split'.
    drop = next(p for s, p in conn.calls if "DELETE FROM dataset" in s)
    assert drop == {"id": did, "keep": [mid]}
    mark = conn.calls[-1][1]
    assert mark["status"] == "split" and mark["id"] == did
    assert mark["last_error"] == (
        "split into 2 maps by map_unit_polys.product_id (#157); 1 features with no "
        "product_id not ingested; 1 of them left to their own NGMDB records: "
        "B Surficial (NGMDB 12345); DMU rows lent to records with undescribed "
        "codes: B Surficial (NGMDB 12345): 1"
    )


def test_a_reingest_keeps_lent_rows_unless_it_has_that_source():
    conn = _RecordingConn()
    res = type(
        "Res",
        (),
        {
            "selection": type(
                "Sel",
                (),
                {
                    "family": None,
                    "plates": None,
                    "polygon": type("P", (), {"fields": ["UNIT"]})(),
                    "polygon_layer_names": [],
                },
            )(),
            "origin": {"id": "fr-1"},
            "unit_column": "UNIT",
            "units": [],
            "sidecars": [],
            "features": pd.DataFrame({"source_layer": [], "attrs": []}),
        },
    )()
    conn.execute = lambda stmt, params=None: (
        conn.calls.append((str(stmt), params)),
        type("R", (), {"scalar": lambda _s: ""})(),
    )[1]
    ing._write_unit_rows(conn, "ds-1", res)
    clear = conn.calls[0][0]
    assert "DELETE FROM map_unit" in clear
    assert "source_locator->>'lent_by' IS NULL" in clear


def test_map_dataset_id_is_stable():
    info = ing.MapInfo(scope="product_id", map_id="{A}")
    did = "6b0bd3c2-52bd-4a8a-9a4d-6a3c5d0f7e11"
    assert ing.map_dataset_id(did, info) == ing.map_dataset_id(did, info)
    assert ing.map_dataset_id(did, info) != ing.map_dataset_id(
        did, ing.MapInfo(scope="product_id", map_id="{B}")
    )


@pytest.mark.parametrize(
    "url, key",
    [
        ("https://doi.org/10.14509/30676", "dggs:30676"),
        ("http://dggs.alaska.gov/pubs/id/30676/", "dggs:30676"),
        ("https://www.example.org/maps/12/", "example.org/maps/12"),
        ("http://example.org/pub?id=3", "example.org/pub?id=3"),
        ("", None),
        (None, None),
    ],
)
def test_publication_key(url, key):
    assert ing.publication_key(url) == key


def test_reingest_writes_unit_codes_for_a_kept_unit_column():
    res = _result_for(
        "surficial_geology", [{"QUNIT": "Qt"}, {"QUNIT": "Qal"}], ("QUNIT",)
    )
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


def test_gems_columns_in_snake_case():
    """Washington GS statewide geodatabases (WGS_Surface_Geology_500k.gdb):
    GeMS tables whose fields are Map_Unit, Full_Name, Hierarchy_Key, ..."""
    df = pd.DataFrame(
        {
            "Map_Unit": ["pCmv", "Qa"],
            "Name": ["Precambrian metavolcanic rocks", "Alluvium"],
            "Full_Name": ["Precambrian metavolcanic rocks", "Quaternary alluvium"],
            "Age": ["Precambrian", "Quaternary"],
            "Description": ["Greenstone and amphibolite.", "Sand and gravel."],
            "Hierarchy_Key": ["45", "01"],
            "Paragraph_Style": ["DMUUnit1", "DMUUnit1"],
            "GeoMaterial": ["Metamorphic rock", "Alluvial sediment"],
            "GeoMaterial_Confidence": ["Medium", "High"],
        }
    )
    fam = ds.FAMILY_BY_NAME["gems_partial"]
    rows = read_dmu.map_rows(df, fam)
    assert [r["unit_code_norm"] for r in rows] == ["pCmv", "Qa"]
    assert rows[1]["full_name"] == "Quaternary alluvium"
    assert rows[0]["hierarchy_key"] == "45" and rows[0]["paragraph_style"] == "DMUUnit1"
    assert rows[0]["geomaterial_confidence"] == "Medium"
    assert fam.unit_column_in(["Shape_Area", "Map_Unit", "Label"]) == "Map_Unit"


def test_exact_column_name_beats_its_snake_case_twin():
    fam = ds.FAMILY_BY_NAME["gems"]
    assert fam.unit_column_in(["Map_Unit", "MapUnit"]) == "MapUnit"
    df = pd.DataFrame({"MapUnit": ["Qa"], "Map_Unit": ["x"], "Name": ["Alluvium"]})
    assert read_dmu.map_rows(df, fam)[0]["unit_code_raw"] == "Qa"
    # Two fields with one snake-case key name no column: neither is guessed.
    assert fam.unit_column_in(["Map_Unit", "MAP__UNIT"]) is None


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
    assert len(layers) == 1 and ds.named("mapunitpolys").match(
        ds.normalize_name(layers.pop())
    )
    if dmu_rows is not None:
        assert len(res.units) == dmu_rows
    # Every DMU row is a gems_dmu map_unit row that says where it came from.
    assert res.selection.family.description_source == "gems_dmu"
    assert all(
        ds.normalize_name(u["source_locator"]["table"]).endswith(
            "descriptionofmapunits"
        )
        for u in res.units
    )
    assert [u["source_locator"]["row"] for u in res.units] == list(
        range(len(res.units))
    )


# ---------------------------------------------------------------------------
# Maryland GS (#40): template folders, unit column, gdb lookup tables
# ---------------------------------------------------------------------------


def _mgs_polys(abbrevs, names, x0=X0):
    """MapUnitPolys as Maryland GS's 2013-2014 gdbs (ESRI Geologic Mapping
    Template) hold them: the code in MapUnitAbbrev, the name in MapUnit."""
    return _polys(
        len(abbrevs),
        x0=x0,
        MapUnitAbbrev=abbrevs,
        MapUnit=names,
        Label=[a.replace("C", "_", 1) if a.startswith("C") else a for a in abbrevs],
    )


MASON = [
    ("Orr", "Rockdale Run Formation"),
    ("Oc", "Chambersburg Formation"),
    ("Ccu", "Conococheague Formation, upper member"),
]


def _mason_gdb(path, dmu_rows=None):
    abbrevs, names = zip(*MASON)
    dmu = pd.DataFrame(
        dmu_rows
        if dmu_rows is not None
        else [
            {"MapUnit": a, "Name": n, "Description": f"{n}: limestone and dolomite."}
            for a, n in MASON
        ]
    )
    return _gdb(
        path,
        {
            "MapUnitPolys": _mgs_polys(list(abbrevs), list(names)),
            "DescriptionOfMapUnits": dmu,
            "StandardLithology": pd.DataFrame(
                {"MapUnit": ["Orr"], "Lithology": ["limestone"]}
            ),
        },
    )


def test_template_and_example_folders_are_skipped(tmp_path):
    # CL_HE_2014_1.zip ships ESRI's Geologic Mapping Template; its Mount Baker
    # example (Washington State, more polygons) won over the quad's own gdb.
    root = tmp_path / "CL_HE_2014_1" / "ArcGIS_Files"
    (root / "database").mkdir(parents=True)
    _mason_gdb(root / "database" / "ClearSpringGeo.gdb")
    ex = (
        root
        / "documentation"
        / "ESRI_Geology_Template"
        / "ESRI_Geologic_Mapping_Template_1.2"
    )
    (ex / "MountBakerExample").mkdir(parents=True)
    _gdb(
        ex / "MountBakerExample" / "MountBaker.gdb",
        {
            "MapUnitPolys": _polys(50),
            "DescriptionOfMapUnits": _dmu(),
            "StandardLithology": pd.DataFrame(
                {"MapUnit": ["Qal"], "Lithology": ["sand"]}
            ),
        },
    )
    pyogrio.write_dataframe(_polys(60), ex / "MountBakerExample" / "mb_geology.shp")
    groups = ds.inventory(tmp_path)
    assert [g.path.name for g in groups] == ["ClearSpringGeo.gdb"]
    # A data container that is itself named '..._template.gdb' is kept.
    _gdb(tmp_path / "mgs_esri_gmln_template.gdb", {"Geology_poly": _polys(2)})
    assert "mgs_esri_gmln_template.gdb" in {g.path.name for g in ds.inventory(tmp_path)}


def test_unit_column_follows_the_dmu_codes(tmp_path):
    res = ing.ingest_local([_mason_gdb(tmp_path / "MasonDixonGeology.gdb")])
    assert res.selection.family.name == "ncgmp09"
    assert res.unit_column == "MapUnitAbbrev"  # MapUnit holds the names
    cov = ing.local_coverage(res)
    assert cov["codes_in_features"] == 3 and cov["codes_with_description"] == 3


def test_family_unit_column_kept_when_it_matches(tmp_path):
    _gdb(
        tmp_path / "q.gdb",
        {
            "MapUnitPolys": _polys(2, MapUnit=["Qal", "Qc"], MapUnitAbbrev=["x", "y"]),
            "DescriptionOfMapUnits": _dmu(),
            "StandardLithology": pd.DataFrame(
                {"MapUnit": ["Qal"], "Lithology": ["sand"]}
            ),
        },
    )
    assert ing.ingest_local([tmp_path / "q.gdb"]).unit_column == "MapUnit"


def test_empty_dmu_lets_a_sidecar_pick_the_unit_column(tmp_path):
    # Western Maryland (2013): an empty DescriptionOfMapUnits, names in
    # MapUnit, GeoAge codes in MapUnitAbbrev ('*a' = IPa), and a lookup sheet
    # keyed by code. The name-keyed join missed 3 of 27 units on spelling
    # ('Keefer Formation' vs 'Keefer Sandstone').
    root = tmp_path / "WesternMD"
    (root / "Documents").mkdir(parents=True)
    _gdb(
        root / "WesternMDGeology.gdb",
        {
            "MapUnitPolys": _polys(
                3,
                MapUnitAbbrev=["*a", "Sk", "Dh"],
                MapUnit=[
                    "Allegheny Formation",
                    "Keefer Formation",
                    "Hampshire Formation",
                ],
            ),
            "DescriptionOfMapUnits": pd.DataFrame(
                [{"MapUnit": None, "Name": "BEDROCK", "ParagraphStyle": "DMUHeading1"}]
            ),
            "StandardLithology": pd.DataFrame(
                {"MapUnit": ["Sk"], "Lithology": ["sandstone"]}
            ),
        },
    )
    (root / "Documents" / "units.csv").write_text(
        "Label,Map_Unit,Description\n"
        "IPa,Allegheny Formation,Cyclic sandstone shale and coal.\n"
        "Sk,Keefer Sandstone,Fine to medium grained quartz sandstone.\n"
        "Dh,Hampshire Formation,Red sandstone siltstone and shale.\n"
        "Swc,Wills Creek Formation,Shale and dolomite.\n"
    )
    res = ing.ingest_local([root])
    assert res.unit_column == "MapUnitAbbrev"
    [sc] = res.sidecars
    assert sc.unit_column == "MapUnitAbbrev" and sc.coverage == 1.0
    cov = ing.local_coverage(res)
    assert cov["codes_in_features"] == 3 and cov["codes_with_description"] == 3


def test_gdb_table_is_a_lookup_sidecar(tmp_path):
    # Accident-McHenry: no family; the DMU is a gdb table with its own name.
    _gdb(
        tmp_path / "Accident-McHenry.gdb",
        {
            "QuaternaryPoly": _polys(4, formation=["Qal", "Qc", "Qs", "Qcl"]),
            "AccidentMcHenryDMU": pd.DataFrame(
                {
                    "MapUnit": ["Qal", "Qs", "Qc", "Pa"],
                    "Name": [
                        "Alluvium",
                        "Swamp",
                        "Colluvium/Landslide",
                        "Allegheny Formation",
                    ],
                    "description": [
                        "Pebbles, cobbles and boulders.",
                        "Organic-rich muck.",
                        "Unsorted diamicton.",
                        "Shale, sandstone and coal.",
                    ],
                    "age": ["Quaternary"] * 3 + ["Pennsylvanian"],
                }
            ),
            # GeMS tables that never describe units are not candidates, even
            # when their keys happen to cover the codes better.
            "Glossary": pd.DataFrame(
                {
                    "Term": ["Qal", "Qc", "Qs", "Qcl"],
                    "Definition": [
                        "A term defined at length for the glossary of this map."
                    ]
                    * 4,
                }
            ),
        },
    )
    res = ing.ingest_local([tmp_path / "Accident-McHenry.gdb"])
    assert res.selection.family is None and res.unit_column == "formation"
    [sc] = res.sidecars
    assert sc.kind == "table" and sc.coverage == 0.75  # Qcl isn't in the DMU
    qal = next(u for u in sc.units if u["unit_code_norm"] == "Qal")
    assert qal["name"] == "Alluvium" and qal["age_text"] == "Quaternary"
    assert qal["source_locator"]["table"] == "AccidentMcHenryDMU"


def test_read_layer_closes_unclosed_rings(tmp_path):
    # GDAL accepts a ring that doesn't close, GEOS refuses to build it; it
    # used to fail the whole dataset (AZGS Vulture Mountains Plate 2, #15).
    path = tmp_path / "units.geojson"
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {
                    "type": "name",
                    "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"},
                },
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"MapUnit": "Qa"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1]]],
                        },
                    },
                    {
                        "type": "Feature",
                        "properties": {"MapUnit": "Tb"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[2, 0], [3, 0], [3, 1], [2, 1], [2, 0]]],
                        },
                    },
                ],
            }
        )
    )
    layer = ds.Layer(path=path, layer=None, name="units", geom_type="Polygon")
    gdf, _ = ing.read_layer(layer, tmp_path)
    assert list(gdf["MapUnit"]) == ["Qa", "Tb"]
    assert gdf.geometry.notna().all() and gdf.geometry.is_valid.all()
    assert gdf.geometry.iloc[0].equals(box(0, 0, 1, 1))


def _unopenable_gpkg(path):
    # AZGS CasaGrande.gpkg: a SQLite file GDAL reports as "not recognized".
    path.write_bytes(b"SQLite format 3\x00" + bytes(4080))
    with pytest.raises(pyogrio.errors.DataSourceError):
        pyogrio.list_layers(path)
    return path


def test_unopenable_file_ref_does_not_sink_the_others(tmp_path):
    # Casa Grande (#15) ships an empty gpkg next to the real gdb; the gpkg
    # used to fail the whole dataset.
    bad = _unopenable_gpkg(tmp_path / "CasaGrande.gpkg")
    good = tmp_path / "pub"
    good.mkdir()
    gpd.GeoDataFrame(
        {"MapUnit": ["Qa", "Tb"]},
        geometry=[box(0, 0, 1, 1), box(1, 0, 2, 1)],
        crs="EPSG:4326",
    ).to_file(good / "geology.shp")
    res = ing.ingest_local([bad, good])
    assert res.selection.polygon.name == "geology"
    assert len(res.features) == 2


def test_lone_unopenable_file_ref_still_fails(tmp_path):
    bad = _unopenable_gpkg(tmp_path / "CasaGrande.gpkg")
    with pytest.raises(pyogrio.errors.DataSourceError):
        ing.ingest_local([bad])


# ---------------------------------------------------------------------------
# A package's surficial and bedrock maps: the companion dataset
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name, expected",
    [
        ("surficial_geology", "surficial"),
        ("sgpg_cat_polygon", "surficial"),
        ("Linnton_Surficial_Polygons_region", "surficial"),
        ("Bedrock Geology", "bedrock"),
        ("bgpg", "bedrock"),
        ("Linnton_Bedrock_Polygons_region", "bedrock"),
        ("OF_22_13D_Delta_Bedrock", "bedrock"),
        ("Depth_to_Bedrock_polygons", None),  # a derived map
        ("bedrock_topography", None),
        ("bdrk_10ft_srf", None),  # the bedrock surface, not its geology
        ("terrace_bdrk", None),
        ("BED_AQSYS", None),  # a record of its own
        ("surficial_and_bedrock_geology", None),  # both
        ("geology_polys", None),
        ("MapUnitPolys", None),
    ],
)
def test_name_theme(name, expected):
    assert ds.name_theme(name) == expected


def test_bedrock_layer_beside_the_surficial_one_is_its_companion():
    g = _group(
        "loose",
        "c28_cd",
        _layer("surficial_geology", "Polygon", 700),
        _layer("Bedrock Geology", "Polygon", 900),
        _layer("Depth_to_Bedrock_polygons", "Polygon", 4000),
        _layer("bedrock_wells", "Point", 5000),
        _layer("thck_qs2", "LineString", 5000),
    )
    sel = ds.select([g])
    assert (sel.polygon.name, sel.theme) == ("surficial_geology", "surficial")
    (other,) = sel.companions
    assert (other.polygon.name, other.theme) == ("Bedrock Geology", "bedrock")
    assert other.group is g and other.family is None and other.companions == ()


def test_e00_and_gdb_companions():
    # Rice County Atlas: bgpg.e00 next to sgpge.e00, neither with a CRS.
    pls = _group("e00", "pls.e00", _layer("PAL", "Polygon", 516))
    bg = _group("e00", "bgpg.e00", _layer("PAL", "Polygon", 60))
    sg = _group("e00", "sgpge.e00", _layer("PAL", "Polygon", 40))
    sel = ds.select([pls, bg, sg])
    assert sel.group is sg and [c.group for c in sel.companions] == [bg]
    # Cass County Atlas: the gdb says which map its layers are. The bedrock
    # one has more polygons, so it is the record's dataset.
    s = _group("gdb", "spatial/Surficial_geology.gdb", _layer("geo_poly", n=300))
    b = _group("gdb", "spatial/Bedrock_geology.gdb", _layer("geo_poly", n=900))
    topo = _group("gdb", "spatial/Bedrock_topography.gdb", _layer("geo_poly", n=50))
    sel = ds.select([topo, s, b])
    assert sel.group is b and sel.theme == "bedrock"
    assert [(c.group, c.theme) for c in sel.companions] == [(s, "surficial")]


def test_no_companion_without_a_named_map_of_the_other_theme():
    g = _group(
        "gdb",
        "atlas.gdb",
        _layer("Depth_to_Bedrock_polygons", n=4000),
        _layer("geology_polys", n=900),
        _layer("sgpg_polygon", n=300),
    )
    sel = ds.select([g])
    assert sel.polygon.name == "sgpg_polygon" and sel.companions == ()
    # A second surficial layer is not one either.
    g.layers.append(_layer("quaternary_units", n=20))
    assert ds.select([g]).companions == ()
    # Nor is a bedrock layer for a map that is not named surficial.
    g.layers[2:] = [_layer("bedrock_geology", n=10)]
    sel = ds.select([g])
    assert sel.polygon.name == "geology_polys" and sel.companions == ()


def _atlas_zip(tmp_path):
    spatial = tmp_path / "c28_cd" / "spatial"
    spatial.mkdir(parents=True)
    pyogrio.write_dataframe(
        _polys(5, QUNIT=list("abcde")), spatial / "surficial_geology.shp"
    )
    pyogrio.write_dataframe(
        _polys(8, BUNIT=list("abcdefgh")), spatial / "Bedrock Geology.shp"
    )
    return _zip_dir(tmp_path / "c28_cd", tmp_path / "c28_cd.zip")


@pytest.mark.parametrize("timeout", [None, 120])
def test_county_atlas_bedrock_map_is_read_as_a_companion(tmp_path, timeout):
    # In process, and back from the time-budgeted child: the two maps share
    # a group, whose origin is restored once.
    res = ing.ingest_local([_atlas_zip(tmp_path)], timeout=timeout)
    assert res.theme == "surficial" and len(res.features) == 5
    assert set(res.features["source_layer"]) == {"surficial_geology"}
    (other,) = res.companions
    assert (other.theme, other.source_layer) == ("bedrock", "theme=bedrock")
    assert set(other.features["source_layer"]) == {"Bedrock Geology"}
    assert len(other.features) == 8 and other.companions is None
    assert other.origin == res.origin and isinstance(res.origin, str)
    assert other.selection.group.origin == res.origin
    assert ing.local_companion(other)["polygon_layer"] == "Bedrock Geology.shp"


def test_an_unreadable_companion_does_not_sink_the_map(tmp_path, caplog, monkeypatch):
    read_layer = ing.read_layer

    def read(layer, *args, **kwargs):
        if layer.name == "Bedrock Geology":
            raise ing.MissingCRS("Bedrock Geology.shp has no CRS")
        return read_layer(layer, *args, **kwargs)

    monkeypatch.setattr(ing, "read_layer", read)
    with caplog.at_level(logging.WARNING, logger="ingest.ingest_features"):
        res = ing.ingest_local([_atlas_zip(tmp_path)])
    assert len(res.features) == 5 and res.companions == []
    assert any("bedrock map" in r.getMessage() for r in caplog.records)


def test_companion_gets_a_dataset_row_of_its_own(tmp_path):
    other = _result_for("Bedrock Geology", [{"BUNIT": "Op"}] * 2, ("BUNIT",))
    other.theme = "bedrock"
    did = "6b0bd3c2-52bd-4a8a-9a4d-6a3c5d0f7e11"
    cid = ing.companion_dataset_id(did, other)
    assert cid == ing.companion_dataset_id(did, other) != did
    conn = _SplitConn(
        container={
            "source_page_id": "page-1",
            "source_url": "https://ngmdb.usgs.gov/Prodesc/proddesc_1.htm",
            "title": "Geologic atlas of Renville County, Minnesota [Part A]",
            "authors": "Setterholm, D.R.",
            "publisher": "Minnesota Geological Survey",
            "series": "County Atlas C-28",
            "publication_date": "2013",
            "map_scale": "1:100,000",
        },
        links=[],
    )
    ing._write_companions(conn, did, [(cid, other, "features/k.parquet")])
    (upsert,) = [p for s, p in conn.calls if "INSERT INTO dataset" in s]
    assert {
        k: upsert[k]
        for k in (
            "id",
            "source_page_id",
            "source_layer",
            "title",
            "classification",
            "publisher",
            "map_scale",
            "s3_feature_key",
            "feature_count",
            "schema_family",
        )
    } == {
        "id": cid,
        "source_page_id": "page-1",
        "source_layer": "theme=bedrock",
        "title": "Geologic atlas of Renville County, Minnesota [Part A] (bedrock geology)",
        "classification": "bedrock",
        "publisher": "Minnesota Geological Survey",
        "map_scale": "1:100,000",
        "s3_feature_key": "features/k.parquet",
        "feature_count": 2,
        "schema_family": None,
    }
    # Its unit rows are its own, not the record's.
    deletes = [p for s, p in conn.calls if "DELETE FROM map_unit" in s]
    assert [p["did"] for p in deletes] == [cid]

    nothing = _RecordingConn()
    ing._write_companions(nothing, did, [])
    assert nothing.calls == []


def test_a_bedrock_record_keeps_the_bedrock_map_as_its_own(tmp_path):
    res = ing.ingest_local([_atlas_zip(tmp_path)], timeout=120, record_theme="bedrock")
    assert res.theme == "bedrock"
    assert set(res.features["source_layer"]) == {"Bedrock Geology"}
    (other,) = res.companions
    assert (other.theme, other.source_layer) == ("surficial", "theme=surficial")
    assert set(other.features["source_layer"]) == {"surficial_geology"}


@pytest.mark.parametrize(
    "themes, expected",
    [
        (["bedrock"], "bedrock"),
        (["surficial"], "surficial"),
        (["bedrock", "surficial"], None),
        (["bedrock", "structure"], "bedrock"),  # only the map themes count
        (["bedrock", "other", "surficial"], None),
        (["engineering"], None),
        ([], None),  # seeded before the themes were recorded
        (None, None),  # not an NGMDB record
    ],
)
def test_record_theme(themes, expected):
    conn = _ScalarConn(themes)
    assert ing.record_theme(conn, "ds-1") == expected
    assert "ngmdb_item" in conn.calls[0][0] and conn.calls[0][1] == {"id": "ds-1"}


@pytest.mark.parametrize(
    "title, themes, expected",
    [
        # One NGMDB theme decides, whatever the title says.
        ("Geologic map of the Alpha quadrangle", ["bedrock"], "bedrock"),
        ("Geologic map of the Alpha quadrangle", ["surficial"], "surficial"),
        ("Surficial geology of Beta County", ["bedrock"], "bedrock"),
        ("Geologic map of the Alpha quadrangle", ["other", "surficial"], "surficial"),
        ("Bedrock topography of Erie County", ["structure"], "bedrock"),  # by title
        # Both, or none known: the words of the title, as before.
        ("Geologic map of the Alpha quadrangle", ["bedrock", "surficial"], "bedrock"),
        ("Surficial geology of Beta County", [], "surficial"),
        ("Surficial and bedrock geology of Gamma", None, "mixed"),
        ("Atlas of Delta County", ["bedrock", "surficial"], "other"),
    ],
)
def test_classify_goes_by_a_single_ngmdb_theme(title, themes, expected):
    from ingest.backfill_datasets import classify

    assert classify(title, None, themes) == expected
    assert classify(title, None) == classify(title, None, [])
