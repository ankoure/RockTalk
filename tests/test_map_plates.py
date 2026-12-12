"""A map shipped as one package per plate is read as one map (#133).

NMBGMR GM-36 ships RoughandReadyHills_GM-36.mpk and SleepingLadyHills_GM-36.mpk,
two 7.5' quadrangles stacked north and south, each a complete NCGMP09 gdb
with its own DMU. Copies of one plate (.mpk + -gdb.zip, an .mpk's v10/ and
v105/) cover the same ground and are still read once.

Fixtures are built with pyogrio, as in test_ingest_schema.py.
"""

from __future__ import annotations

import json
import logging
import zipfile
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
import pytest
from shapely.geometry import box

from ingest import detect_schema as ds
from ingest import ingest_features as ing

UTM = 26913  # NAD83 / UTM 13N
X0, Y0 = 300_000, 3_583_800
QUAD = 13_900  # a 7.5' quadrangle is about this many metres tall


def _polys(codes, y0=Y0, x0=X0, size=1_000):
    geoms = [
        box(x0 + i * size, y0, x0 + (i + 1) * size, y0 + QUAD)
        for i in range(len(codes))
    ]
    return gpd.GeoDataFrame({"MapUnit": codes}, geometry=geoms, crs=UTM)


def _dmu(*rows):
    heading = {
        "MapUnit": None,
        "Name": "SURFICIAL DEPOSITS",
        "Description": None,
        "ParagraphStyle": "DMUHeading1",
    }
    return pd.DataFrame(
        [heading]
        + [
            {
                "MapUnit": code,
                "Name": name,
                "Description": desc,
                "ParagraphStyle": "DMUUnit1",
            }
            for code, name, desc in rows
        ]
    )


def _gems_gdb(path: Path, polys, dmu) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    for name, df in {
        "MapUnitPolys": polys,
        "DescriptionOfMapUnits": dmu,
        "GeoMaterialDict": pd.DataFrame({"GeoMaterial": ["x"]}),
    }.items():
        pyogrio.write_dataframe(df, path, layer=name, driver="OpenFileGDB")
    return path


def _zip(src: Path, dest: Path) -> Path:
    with zipfile.ZipFile(dest, "w") as zf:
        for p in sorted(src.rglob("*")):
            zf.write(p, p.relative_to(src))
    return dest


NORTH_DMU = _dmu(
    ("Qal", "Alluvium", "Sand and gravel in modern channels."),
    ("Qc", "Colluvium", "Diamicton."),
)
SOUTH_DMU = _dmu(
    ("Qal", "Alluvium", "Sand."),
    ("Qc", "Colluvium", "Diamicton on hillslopes, with boulders."),
    ("Qt", "Terrace deposits", "Gravel."),
)


def _package(tmp_path, name, polys, dmu, copies=("v10", "v105")) -> Path:
    """An .mpk-like zip: the same gdb under v10/ and v105/."""
    src = tmp_path / "build" / name
    for v in copies:
        _gems_gdb(src / v / f"{name.lower()}.gdb", polys, dmu)
    return _zip(src, tmp_path / f"{name}.zip")


@pytest.fixture
def two_plates(tmp_path):
    north = _package(tmp_path, "North", _polys(["Qal", "Qc", "Qal"], y0=Y0), NORTH_DMU)
    south = _package(tmp_path, "South", _polys(["Qal", "Qt"], y0=Y0 - QUAD), SOUTH_DMU)
    return north, south


def test_plates_in_separate_packages_are_read_as_one_map(two_plates):
    north, south = two_plates
    res = ing.ingest_local([north, south])
    sel = res.selection

    assert sel.group.path.name == "north.gdb"  # most polygons first
    assert [p.group.path.name for p in sel.plates] == ["south.gdb"]
    assert sel.plates[0].group.origin == str(south)
    assert sel.polygon_layer_names == {"MapUnitPolys"}
    assert len(res.features) == 5
    north_only = ing.ingest_local([north]).features.total_bounds
    minx, miny, maxx, maxy = res.features.total_bounds
    assert miny < north_only[1] - 0.1 and maxy == pytest.approx(north_only[3])
    assert res.unit_column == "MapUnit"

    # One row per code: the longer description wins, the first plate's on
    # a tie; the heading both plates carry is kept once.
    units = {u["unit_code_norm"]: u for u in res.units if u["unit_code_norm"]}
    assert sorted(units) == ["Qal", "Qc", "Qt"]
    assert (units["Qal"]["plate"], units["Qal"]["description"]) == (
        0,
        "Sand and gravel in modern channels.",
    )
    assert (units["Qc"]["plate"], units["Qc"]["description"]) == (
        1,
        "Diamicton on hillslopes, with boulders.",
    )
    assert units["Qt"]["plate"] == 1
    assert units["Qt"]["source_locator"]["container"].endswith("south.gdb")
    assert sum(1 for u in res.units if u["unit_code_norm"] is None) == 1
    cov = ing.local_coverage(res)
    assert cov["codes_in_features"] == 3 and cov["description_rate"] == 1.0


def test_plates_survive_the_time_budgeted_child(two_plates):
    # The child process sees origins as list indices; each plate's must
    # come back as its own file reference.
    north, south = two_plates
    res = ing.ingest_local([south, north], timeout=120)
    assert res.origin == str(north)
    assert [p.group.origin for p in res.selection.all_plates] == [
        str(north),
        str(south),
    ]


def test_copies_of_one_plate_are_read_once(tmp_path):
    # NMBGMR OFGM-275: PriestTank.mpk (v10/ + v105/) and PriestTank-gdb.zip.
    polys, dmu = _polys(["Qal", "Qc", "Qal"]), NORTH_DMU
    mpk = _package(tmp_path, "PriestTank", polys, dmu)
    gdb_zip = _package(tmp_path, "PriestTank-gdb", polys, dmu, copies=(".",))
    res = ing.ingest_local([mpk, gdb_zip])
    assert res.selection.plates == ()
    assert len(res.features) == 3
    assert len(res.units) == 3


@pytest.mark.parametrize(
    "y_shift,plate",
    [
        (0.1 * QUAD, False),  # 90% on top of the first: another version of it
        (0.85 * QUAD, True),  # overlapping by 15%: still a neighbour
        (2 * QUAD, True),  # not even touching
    ],
)
def test_overlap_decides_plate_or_copy(tmp_path, y_shift, plate):
    a = _gems_gdb(tmp_path / "a" / "a.gdb", _polys(["Qal", "Qc", "Qal"]), NORTH_DMU)
    b = _gems_gdb(tmp_path / "b" / "b.gdb", _polys(["Qt"], y0=Y0 + y_shift), SOUTH_DMU)
    sel = ds.select(ds.inventory(a.parent) + ds.inventory(b.parent))
    assert sel.group.path.name == "a.gdb"
    assert bool(sel.plates) is plate


def _layer(name, bounds, crs="EPSG:26913", fields=("MapUnit",), n=10):
    return ds.Layer(
        path=Path("x"),
        layer=name,
        name=name,
        geom_type="MultiPolygon",
        fields=fields,
        feature_count=n,
        crs=crs,
        bounds=bounds,
    )


def _gems(path, polygon, *extra):
    return ds.Group(
        kind="gdb",
        path=Path(path),
        layers=[
            polygon,
            ds.Layer(
                path=Path("x"),
                layer="DescriptionOfMapUnits",
                name="DescriptionOfMapUnits",
                geom_type=None,
            ),
            *extra,
        ],
    )


NORTH = (X0, Y0, X0 + 12_000, Y0 + QUAD)
SOUTH = (X0, Y0 - QUAD, X0 + 12_000, Y0)


def test_gems_and_partial_gems_plates_join():
    # OFGM-278's one gdb is gems in the -gdb.zip and gems_partial in the .mpk.
    geomat = ds.Layer(
        path=Path("x"), layer="GeoMaterialDict", name="GeoMaterialDict", geom_type=None
    )
    north = _gems("north.gdb", _layer("MapUnitPolys", NORTH, n=50), geomat)
    south = _gems("south.gdb", _layer("MapUnitPolys", SOUTH))
    sel = ds.select([north, south])
    assert sel.family.name == "gems"
    assert [(p.family.name, p.group.path.name) for p in sel.plates] == [
        ("gems_partial", "south.gdb")
    ]


def test_not_a_plate_without_a_known_extent_or_the_unit_column(caplog):
    north = _gems("north.gdb", _layer("MapUnitPolys", NORTH, n=50))
    no_crs = _gems("a.gdb", _layer("MapUnitPolys", SOUTH, crs=None))
    no_bounds = _gems(
        "b.gdb", _layer("MapUnitPolys", None)
    )  # Path('x') can't be scanned
    no_column = _gems("c.gdb", _layer("MapUnitPolys", SOUTH, fields=("Symbol",)))
    with caplog.at_level(logging.INFO, logger="ingest.detect_schema"):
        sel = ds.select([north, no_crs, no_bounds, no_column])
    assert sel.group is north and sel.plates == ()
    passed = [r.getMessage() for r in caplog.records if "passed over" in r.getMessage()]
    assert [m.split(": ")[-1] for m in passed] == [
        "extent unknown",
        "extent unknown",
        "no MapUnit column",
    ]


def test_other_family_beside_the_map_is_logged_not_joined(caplog):
    north = _gems("north.gdb", _layer("MapUnitPolys", NORTH, n=50))
    mbmg = ds.Group(
        kind="gdb",
        path=Path("mbmg.gdb"),
        layers=[_layer("MapUnitPolys", SOUTH, fields=("MapUnit", "MapUnitName"))],
    )
    assert ds.detect_family(mbmg).name == "mbmg"  # no DMU: units come off the polygons
    with caplog.at_level(logging.INFO, logger="ingest.detect_schema"):
        sel = ds.select([north, mbmg])
    assert sel.group is north and sel.plates == ()
    [msg] = [r.getMessage() for r in caplog.records if "passed over" in r.getMessage()]
    assert "mbmg mbmg.gdb:MapUnitPolys" in msg and msg.endswith(
        "not read like gems_partial"
    )


def test_no_plates_without_a_family():
    a = ds.Group(
        kind="gdb", path=Path("a.gdb"), layers=[_layer("geology", NORTH, n=50)]
    )
    b = ds.Group(kind="gdb", path=Path("b.gdb"), layers=[_layer("geology", SOUTH)])
    sel = ds.select([a, b])
    assert sel.family is None and sel.plates == ()


def test_bbox_overlap():
    assert ds.bbox_overlap((0, 0, 2, 2), (0, 0, 2, 2)) == 1.0
    assert ds.bbox_overlap((0, 0, 2, 2), (2, 0, 4, 2)) == 0.0  # touching
    assert ds.bbox_overlap((0, 0, 2, 2), (1, 0, 5, 2)) == 0.5  # of the smaller
    assert ds.bbox_overlap((0, 0, 4, 4), (1, 1, 2, 2)) == 1.0  # an inset


def test_merge_plate_units_keeps_one_row_per_code_and_source():
    rows = [
        {"plate": 0, "unit_code_norm": None, "name": "UNITS", "paragraph_style": "H1"},
        {"plate": 0, "unit_code_norm": "Qal", "description": "abc"},
        {"plate": 0, "unit_code_norm": "Qal", "description": "first-plate duplicate"},
        {"plate": 0, "unit_code_norm": "Qc", "description": "same"},
        {"plate": 1, "unit_code_norm": None, "name": "UNITS", "paragraph_style": "H1"},
        {"plate": 1, "unit_code_norm": "Qal", "description": "abcd"},
        {"plate": 1, "unit_code_norm": "Qc", "description": "diff"},  # tie: first stays
        {
            "plate": 1,
            "unit_code_norm": "Qc",
            "description": "x",
            "description_source": "attribute",
        },
    ]
    out = ing.merge_plate_units(rows)
    assert [(u["plate"], u["unit_code_norm"], u.get("description")) for u in out] == [
        (0, None, None),
        (1, "Qal", "abcd"),
        (0, "Qal", "first-plate duplicate"),  # _write_map_units keeps the first
        (0, "Qc", "same"),
        (1, "Qc", "x"),
    ]


class _ScalarConn:
    def __init__(self, unit_column):
        self.calls, self.unit_column = [], unit_column

    def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params))
        return type("R", (), {"scalar": lambda _s: self.unit_column})()


def test_map_unit_rows_name_their_plates_file_reference(two_plates):
    north, south = two_plates
    res = ing.ingest_local([north, south])
    for i, p in enumerate(res.selection.all_plates):
        p.group.origin = {"id": f"fr-{i}"}
    res.origin = res.selection.group.origin
    conn = _ScalarConn("MapUnit")
    ing._write_unit_rows(conn, "ds-1", res)
    rows = {
        p["unit_code_norm"]: p for s, p in conn.calls if "INSERT INTO map_unit" in s
    }
    assert rows["Qal"]["source_filereference_id"] == "fr-0"
    assert rows["Qt"]["source_filereference_id"] == "fr-1"
    assert json.loads(rows["Qt"]["source_locator"])["table"] == "DescriptionOfMapUnits"
    codes = [p for s, p in conn.calls if "INSERT INTO feature_unit_codes" in s]
    assert {c["unit_code_raw"]: c["n_features"] for c in codes} == {
        "Qal": 3,
        "Qc": 1,
        "Qt": 1,
    }


def test_arcinfo_extent_comes_from_its_arcs():
    # Bounding PAL through AVCE00 builds every polygon (#88); ARC bounds them too.
    pal = _layer("PAL", None)
    arc = ds.Layer(
        path=Path("x"),
        layer="ARC",
        name="ARC",
        geom_type="LineString",
        crs="EPSG:26913",
        bounds=NORTH,
    )
    e00 = ds.Group(kind="e00", path=Path("geo_n.e00"), layers=[arc, pal])
    sel = ds.Selection(e00, None, pal, None, None)
    west, south, east, north = ds._polygon_extent(sel)
    assert 32.37 < south < north < 32.51 and -107.13 < west < east < -106.99
    assert (
        ds._polygon_extent(ds.Selection(_gems("g.gdb", pal), None, pal, None, None))
        is None
    )


def test_a_far_away_map_is_not_a_plate(caplog):
    # ISGS rome-sg.zip also bundles IGQPrairietownSG.zip, a quadrangle 2 degrees south.
    rome = _gems("rome.gdb", _layer("MapUnitPolys", NORTH, n=50))
    far = (X0, Y0 - 16 * QUAD, X0 + 12_000, Y0 - 15 * QUAD)
    prairietown = _gems("prairietown.gdb", _layer("MapUnitPolys", far))
    with caplog.at_level(logging.INFO, logger="ingest.detect_schema"):
        sel = ds.select([rome, prairietown])
    assert sel.group is rome and sel.plates == ()
    assert any(
        "far from the map's other plates" in r.getMessage() for r in caplog.records
    )


def test_plates_link_up_through_neighbours_in_any_order():
    # Four quads in a row. q3 is two quads away from q0 and is considered
    # before the quads between them, but links up through them.
    def quad(i, n):
        b = (X0 + i * 12_000, Y0, X0 + (i + 1) * 12_000, Y0 + QUAD)
        return _gems(f"q{i}.gdb", _layer("MapUnitPolys", b, n=n))

    q0, q1, q2, q3 = quad(0, 50), quad(1, 10), quad(2, 30), quad(3, 40)
    assert not ds._near(
        ds._polygon_extent(ds.select([q3])), ds._polygon_extent(ds.select([q0]))
    )
    sel = ds.select([q0, q1, q2, q3])
    assert sel.group is q0
    assert [p.group.path.name for p in sel.plates] == [
        "q3.gdb",
        "q2.gdb",
        "q1.gdb",
    ]  # best first


def test_bbox_gap():
    assert ds.bbox_gap((0, 0, 1, 1), (1, 0, 2, 1)) == 0.0
    assert ds.bbox_gap((0, 0, 1, 1), (0.5, 0.5, 2, 2)) == 0.0
    assert ds.bbox_gap((0, 0, 1, 1), (3, 0, 4, 1)) == 2.0
    assert ds.bbox_gap((0, 0, 1, 1), (2, 5, 3, 6)) == 4.0


# ---------------------------------------------------------------------------
# A package's surficial and bedrock maps (detect_schema._companion)
# ---------------------------------------------------------------------------

EAST = (X0 + 12_000, Y0, X0 + 24_000, Y0 + QUAD)


def test_the_bedrock_maps_of_a_compilation_are_its_companion():
    # CGS OF-22-13D / OF-22-16D: one GeMS gdb per map, two maps per area.
    def gdb(name, bounds, n):
        return _gems(
            f"GIS_Data/{name}_Database/{name}.gdb", _layer("MapUnitPolys", bounds, n=n)
        )

    delta_s, delta_b = (
        gdb("Delta_Surficial", NORTH, 400),
        gdb("Delta_Bedrock", NORTH, 700),
    )
    mont_s, mont_b = (
        gdb("Montrose_Surficial", EAST, 300),
        gdb("Montrose_Bedrock", EAST, 999),
    )
    sel = ds.select([mont_b, delta_b, mont_s, delta_s])
    assert sel.theme == "surficial"
    assert [p.group for p in sel.all_plates] == [delta_s, mont_s]
    (other,) = sel.companions
    assert other.theme == "bedrock" and other.family is not None
    assert [p.group for p in other.all_plates] == [mont_b, delta_b]
    assert other.companions == ()


def test_a_map_of_the_other_theme_somewhere_else_is_no_companion(caplog):
    far = (X0, Y0 - 16 * QUAD, X0 + 12_000, Y0 - 15 * QUAD)
    s = _gems("pub/A_Surficial.gdb", _layer("MapUnitPolys", NORTH, n=50))
    b = _gems("pub/B_Bedrock.gdb", _layer("MapUnitPolys", far, n=90))
    with caplog.at_level(logging.INFO, logger="ingest.detect_schema"):
        sel = ds.select([b, s])
    assert sel.group is s and sel.companions == ()
    assert any("not the area of" in r.getMessage() for r in caplog.records)


def test_no_companion_unless_both_maps_are_named():
    # Two copies or revisions of a map are not a surficial and a bedrock one.
    s = _gems("pub/quad_Surficial.gdb", _layer("MapUnitPolys", NORTH, n=50))
    other = _gems("pub/quad_v2.gdb", _layer("MapUnitPolys", NORTH, n=40))
    sel = ds.select([s, other])
    assert sel.group is s and sel.theme == "surficial" and sel.companions == ()
    a, b = (_gems(f"pub/{n}.gdb", _layer("MapUnitPolys", NORTH, n=50)) for n in "ab")
    sel = ds.select([a, b])
    assert sel.theme is None and sel.companions == ()


def test_a_record_tagged_with_one_theme_keeps_that_map_as_its_own():
    s = _gems("pub/quad_Surficial.gdb", _layer("MapUnitPolys", NORTH, n=50))
    b = _gems("pub/quad_Bedrock.gdb", _layer("MapUnitPolys", NORTH, n=90))
    sel = ds.select([s, b])
    assert sel.group is s and [c.group for c in sel.companions] == [b]
    for theme in (None, "surficial"):
        assert ds.with_theme_first(sel, theme) is sel
    swapped = ds.with_theme_first(sel, "bedrock")
    assert swapped.group is b and swapped.theme == "bedrock"
    (other,) = swapped.companions
    assert other.group is s and other.theme == "surficial" and other.companions == ()
    # A package with no map of that theme is read as it is.
    alone = ds.select([s])
    assert ds.with_theme_first(alone, "bedrock") is alone
