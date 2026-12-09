""".e00 coverages in the ingester (#88).

* e00_polygons rebuilds PAL from ARC + LAB instead of AVCE00's slow PAL reader;
* select() reads a shapefile/geodatabase copy of an .e00 polygon layer;
* ingest_sources runs in a child process with a time budget.
"""

from __future__ import annotations

import time
from pathlib import Path

import geopandas as gpd
import pyogrio
import pytest
import shapely
from shapely.geometry import LineString, Point

from ingest import detect_schema as ds
from ingest import e00_polygons
from ingest import ingest_features as ing
from ingest.detect_schema import Group, Layer


E00 = Path(__file__).parent / "fixtures" / "e00" / "of00-444_5a2.e00"


# ---------------------------------------------------------------------------
# PAL from ARC + LAB
# ---------------------------------------------------------------------------


def test_rebuilt_pal_matches_avce00_row_for_row():
    ours = e00_polygons.read_pal(E00)
    pal = pyogrio.read_dataframe(E00, layer="PAL")  # instant on a 7-polygon file
    assert len(ours) == len(pal) == 7
    assert ours.crs == pal.crs and ours.crs.to_epsg() == 26710
    assert shapely.equals(
        shapely.normalize(ours.geometry.values), shapely.normalize(pal.geometry.values)
    ).all()
    assert ours.area.sum() == pytest.approx(pal.area.sum(), rel=1e-12)
    expected = pal.drop(columns=["ArcIds", "geometry"])
    assert list(ours.drop(columns="geometry").columns) == list(expected.columns)
    assert ours.drop(columns="geometry").equals(expected)


def test_read_layer_never_reads_pal_through_avce00(monkeypatch):
    real = pyogrio.read_dataframe

    def guarded(path, layer=None, **kw):
        assert layer != "PAL", "AVCE00 PAL read"
        return real(path, layer=layer, **kw)

    monkeypatch.setattr(e00_polygons.pyogrio, "read_dataframe", guarded)
    monkeypatch.setattr(
        ing.gpd, "read_file", lambda *a, **k: pytest.fail("gpd.read_file")
    )
    layer = Layer(path=E00, layer="PAL", name="PAL", geom_type="Polygon")
    gdf, crs = ing.read_layer(layer, E00.parent)
    assert len(gdf) == 7 and crs.to_epsg() == 26710


def test_inventory_counts_e00_polygons_from_cnt():
    [g] = ds.inventory(E00)
    pal = next(lyr for lyr in g.layers if lyr.layer == "PAL")
    assert g.kind == "e00" and pal.feature_count == 7  # CNT has 8: universe included


def _section_end(lines, start):
    return next(
        i for i in range(start, len(lines)) if lines[i].split()[:2] == ["-1", "0"]
    )


def _without_pal(tmp_path, name="rocks.e00", universe_row=False):
    """The fixture with its PAL section cut out, as GSA's fhrocks.e00 ships:
    arcs, one label per polygon, and a .PAT with one row per label."""
    lines = E00.read_text().splitlines(keepends=True)
    start = next(i for i, ln in enumerate(lines) if ln.startswith("PAL  "))
    lines = lines[:start] + lines[_section_end(lines, start) + 1 :]
    if not universe_row:
        head = next(i for i, ln in enumerate(lines) if ".PAT " in ln)
        items = int(lines[head].split()[2])
        assert lines[head].rstrip().endswith(" 8")
        lines[head] = lines[head].rstrip()[:-1] + "7\n"
        first = head + 1 + items  # the universe polygon's record: 4 lines
        assert lines[first].lstrip().startswith("-4.005")
        del lines[first : first + 4]
    out = tmp_path / name
    out.write_text("".join(lines))
    return out


def test_e00_without_a_pal_section_still_offers_its_polygons(tmp_path):
    e00 = _without_pal(tmp_path)
    assert "PAL" not in {str(n) for n, _ in pyogrio.list_layers(e00)}
    [g] = ds.inventory(e00)
    pal = next(lyr for lyr in g.layers if lyr.layer == "PAL")
    full = next(lyr for lyr in ds.inventory(E00)[0].layers if lyr.layer == "PAL")
    assert pal.is_polygon and pal.feature_count == 7
    assert set(pal.fields) == set(full.fields) - {"ArcIds"}
    assert ds.select([g]).polygon is pal

    gdf, crs = ing.read_layer(pal, tmp_path)
    ours = e00_polygons.read_pal(E00)
    assert crs.to_epsg() == 26710 and len(gdf) == 7
    assert gdf.drop(columns="geometry").equals(ours.drop(columns="geometry"))
    assert gdf.area.to_numpy() == pytest.approx(gdf["AREA"].to_numpy(), rel=1e-6)


def test_pal_less_e00_with_a_universe_row_is_left_alone(tmp_path, caplog):
    """AVCE00 would give each label the row before its own."""
    e00 = _without_pal(tmp_path, universe_row=True)
    [g] = ds.inventory(e00)
    assert not any(lyr.is_polygon for lyr in g.layers)
    assert "universe polygon" in caplog.text


def test_point_coverage_gets_no_pal(tmp_path):
    """Labels with a .PAT row each, but no arc between two polygons."""
    lines = _without_pal(tmp_path).read_text().splitlines(keepends=True)
    start = next(i for i, ln in enumerate(lines) if ln.startswith("ARC  "))
    e00 = tmp_path / "points.e00"
    e00.write_text("".join(lines[: start + 1] + lines[_section_end(lines, start) :]))
    [g] = ds.inventory(e00)
    assert not any(lyr.is_polygon for lyr in g.layers)


def _arcs(*rows):
    """rows of (coords, LPOLY_, RPOLY_)."""
    return gpd.GeoDataFrame(
        {"LPOLY_": [r[1] for r in rows], "RPOLY_": [r[2] for r in rows]},
        geometry=[LineString(r[0]) for r in rows],
        crs=26911,
    )


def _labs(*rows):
    """rows of (x, y, PolyId, PTYPE)."""
    return gpd.GeoDataFrame(
        {
            "ValueId": list(range(1, len(rows) + 1)),
            "PolyId": [r[2] for r in rows],
            "PTYPE": [r[3] for r in rows],
        },
        geometry=[Point(r[0], r[1]) for r in rows],
        crs=26911,
    )


# Two squares A (#2, x 0..10) and B (#3, x 10..20); island C (#4) inside A;
# a dangle inside B (same polygon on both sides). Polygon #1 is the universe.
SHARED = ([(10, 0), (10, 10)], 2, 3)
A_OUTER = ([(10, 10), (0, 10), (0, 0), (10, 0)], 2, 1)
B_OUTER = ([(10, 0), (20, 0), (20, 10), (10, 10)], 3, 1)
ISLAND = ([(2, 2), (4, 2), (4, 4), (2, 4), (2, 2)], 4, 2)
DANGLE = ([(12, 2), (13, 3)], 3, 3)


def test_island_dangle_and_label_order():
    gdf = e00_polygons.polygons_from_arcs(
        _arcs(SHARED, A_OUTER, B_OUTER, ISLAND, DANGLE),
        _labs((3, 3, 4, "Qc"), (15, 5, 3, "Qb"), (6, 6, 2, "Qa")),
    )
    assert list(gdf["PTYPE"]) == ["Qa", "Qb", "Qc"]  # polygon-ID order
    assert list(gdf.columns) == ["PTYPE", "geometry"]  # ValueId/PolyId dropped
    assert list(gdf.area) == [96, 100, 4]  # A has C as a hole
    assert shapely.get_num_interior_rings(gdf.geometry.values).tolist() == [1, 0, 0]


def test_label_on_boundary_takes_polygon_id_from_arcs():
    # B's label sits on the shared arc: inside no face.
    gdf = e00_polygons.polygons_from_arcs(
        _arcs(SHARED, A_OUTER, B_OUTER, ISLAND),
        _labs((6, 6, 2, "Qa"), (10, 5, 3, "Qb"), (3, 3, 4, "Qc")),
    )
    assert list(gdf["PTYPE"]) == ["Qa", "Qb", "Qc"]


def test_unlabeled_island_is_kept_without_attributes():
    gdf = e00_polygons.polygons_from_arcs(
        _arcs(SHARED, A_OUTER, B_OUTER, ISLAND),
        _labs((6, 6, 2, "Qa"), (15, 5, 3, "Qb")),
    )
    assert len(gdf) == 3 and gdf.area.sum() == 200
    assert gdf["PTYPE"].tolist()[:2] == ["Qa", "Qb"] and gdf["PTYPE"].isna().tolist()[2]


def test_void_bounded_by_universe_is_not_a_polygon():
    void = ([(14, 4), (14, 6), (16, 6), (16, 4), (14, 4)], 1, 3)
    gdf = e00_polygons.polygons_from_arcs(
        _arcs(SHARED, A_OUTER, B_OUTER, void), _labs((6, 6, 2, "Qa"), (12, 8, 3, "Qb"))
    )
    assert list(gdf["PTYPE"]) == ["Qa", "Qb"]
    assert list(gdf.area) == [100, 96]


def test_no_labels_still_gives_the_polygons():
    gdf = e00_polygons.polygons_from_arcs(_arcs(SHARED, A_OUTER, B_OUTER), None)
    assert len(gdf) == 2 and gdf.area.sum() == 200 and gdf.crs.to_epsg() == 26911


# ---------------------------------------------------------------------------
# select(): a shapefile/gdb copy beats the .e00
# ---------------------------------------------------------------------------

NEWB_PAL = (
    "ArcIds",
    "AREA",
    "PERIMETER",
    "NEWB100K#",
    "NEWB100K-ID",
    "PTYPE",
    "NOTES",
    "FST_PTYPE",
)
NEWB_SHP = (
    "AREA",
    "PERIMETER",
    "GEOLOGY_",
    "GEOLOGY_ID",
    "PTYPE",
    "NOTES",
    "FST_PTYPE",
)


UTM11 = "EPSG:26911"


def _e00_group(fields=NEWB_PAL, count=7713):
    p = Path("OFR2011-1044.e00")
    return Group(
        "e00",
        p,
        [
            Layer(p, "ARC", "ARC", "Line String", crs=UTM11),
            Layer(p, "LAB", "LAB", "Point", crs=UTM11),
            Layer(
                p,
                "PAL",
                "PAL",
                "Polygon",
                fields=fields,
                feature_count=count,
                crs=UTM11,
            ),
        ],
    )


def _loose(*layers, crs=UTM11):
    return Group(
        "loose",
        Path("shp"),
        [
            Layer(
                Path(f"shp/{name}.shp"),
                None,
                name,
                geom,
                fields=fields,
                feature_count=n,
                crs=crs,
            )
            for name, geom, fields, n in layers
        ],
    )


def test_shapefile_copy_of_e00_is_selected_with_its_family():
    shp = _loose(
        ("geology_poly", "Polygon", NEWB_SHP, 7713),
        ("geology_arc", "Line String", ("LTYPE",), 21288),
    )
    sel = ds.select([_e00_group(), shp])
    assert sel.group is shp and sel.polygon.name == "geology_poly"
    assert sel.family.name == "usgs_arcinfo"


def test_copy_matched_by_items_not_name():
    # OF 06-1035: of06_1035_2c.shp; OF 06-1037: LIQ-SOURCE exported as LIQ_SOURCE.
    pal = (
        "ArcIds",
        "AREA",
        "PERIMETER",
        "SF-QUAT2#",
        "SF-QUAT2-ID",
        "PTYPE",
        "LIQ",
        "LIQ-SOURCE",
    )
    shp = _loose(
        (
            "sfq2py",
            "Polygon",
            ("AREA", "PERIMETER", "SFQ2_", "SFQ2_ID", "PTYPE", "LIQ", "LIQ_SOURCE"),
            16141,
        )
    )
    assert ds.select([_e00_group(pal, 16141), shp]).polygon.name == "sfq2py"


def test_copy_with_unknown_e00_count_is_still_a_copy():
    shp = _loose(("geology_poly", "Polygon", NEWB_SHP, 7713))
    assert ds.select([_e00_group(count=-1), shp]).group is shp


@pytest.mark.parametrize(
    "layer",
    [
        ("geology_poly", "Polygon", NEWB_SHP, 7000),  # other polygons
        ("geology_poly", "Polygon", tuple(f for f in NEWB_SHP if f != "NOTES"), 7713),
        ("quad_boundary", "Polygon", ("NAME",), 7713),  # unrelated layer
    ],
)
def test_e00_kept_when_no_layer_is_a_copy(layer):
    e00 = _e00_group()
    sel = ds.select([e00, _loose(layer)])
    assert sel.group is e00 and sel.polygon.layer == "PAL"


def test_copy_without_crs_loses_to_e00_with_one():
    # OF 06-1037's sfq2py.shp has no .prj; the .e00's PRJ section has one.
    e00 = _e00_group()
    assert (
        ds.select(
            [e00, _loose(("geology_poly", "Polygon", NEWB_SHP, 7713), crs=None)]
        ).group
        is e00
    )


def test_copy_does_not_beat_a_better_family():
    gems = Group(
        "gdb",
        Path("map.gdb"),
        [
            Layer(
                Path("map.gdb"),
                "MapUnitPolys",
                "MapUnitPolys",
                "Polygon",
                fields=("MapUnit",),
                feature_count=10,
            ),
            Layer(
                Path("map.gdb"), "DescriptionOfMapUnits", "DescriptionOfMapUnits", None
            ),
            Layer(Path("map.gdb"), "GeoMaterialDict", "GeoMaterialDict", None),
        ],
    )
    shp = _loose(("geology_poly", "Polygon", NEWB_SHP, 7713))
    assert ds.select([_e00_group(), shp, gems]).family.name == "gems"


# ---------------------------------------------------------------------------
# Time budget
# ---------------------------------------------------------------------------


def test_run_with_timeout_kills_a_stuck_read(tmp_path):
    t = time.monotonic()
    with pytest.raises(ing.IngestTimeout, match="^timeout: no result after 1 s"):
        ing.run_with_timeout(time.sleep, (60,), 1, tmp_path)
    assert time.monotonic() - t < 30
    assert not list(tmp_path.iterdir())


def test_run_with_timeout_reraises_child_errors(tmp_path):
    with pytest.raises(ValueError):
        ing.run_with_timeout(int, ("x",), 60, tmp_path)


def test_budgeted_timeout_names_the_files(tmp_path):
    with pytest.raises(
        ing.IngestTimeout, match=r"^timeout: .* reading x\.zip, y\.e00$"
    ):
        ing.ingest_sources_budgeted(
            [
                ({"storage_key": "rocktalk/a/x.zip"}, tmp_path),
                ("/data/y.e00", tmp_path),
            ],
            tmp_path,
            timeout=0.001,
        )


def test_budgeted_ingest_returns_result_with_origin(tmp_path):
    res = ing.ingest_local([E00], timeout=120)
    assert res.origin == str(E00) and res.selection.group.origin == str(E00)
    assert len(res.features) == 7 and res.source_crs == "EPSG:26710"
    assert res.selection.polygon.layer == "PAL"


def test_budgeted_ingest_keeps_exception_types(tmp_path):
    d = tmp_path / "nocrs"
    d.mkdir()
    gdf = gpd.GeoDataFrame(
        {"UNIT": ["Qal"]}, geometry=[shapely.box(0, 0, 9, 9)], crs=None
    )
    pyogrio.write_dataframe(gdf, d / "map_polygons.shp")
    with pytest.raises(ing.MissingCRS, match="missing CRS"):
        ing.ingest_local([d], timeout=120)
