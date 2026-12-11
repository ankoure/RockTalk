"""Report outputs (rocktalk/api/outputs.py, #187): polygon exports and the
formatted summary.

DuckDB runs against small parquets written here, one in the sorted layout
(with the ``bbox`` covering column) and one without it. Postgres is faked:
``catalog``, ``code_units`` and ``unit_info`` are replaced with what they'd
return for these two maps.
"""

import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
import pytest
from shapely import wkt as shapely_wkt

from ingest import feature_parquet
from api import outputs
from api.catalog import NO_BORROWED, Borrowed
from api.features import CoveringCache, FeatureFile
from api.unit_groups import NO_GROUPS, Group, GroupTables, Member, UnitGroups

BOX = (0.0, 0.0, 2.0, 2.0)
LONG = "Granite, pink, coarse. " * 20  # 460 characters: past a shapefile's 254


def _duck():
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial; SET geometry_always_xy = true;")
    except Exception as e:  # offline
        pytest.skip(f"duckdb spatial unavailable: {e}")
    return con


def _rect(x0, y0, x1, y1):
    return f"POLYGON(({x0} {y0},{x1} {y0},{x1} {y1},{x0} {y1},{x0} {y0}))"


# Map 1, sorted layout. Areas in the box, in square degrees: 0.25 + 1 + 0.3 + 0.25.
MAP1 = [
    ("poly", {"MapUnit": "Qal"}, _rect(0.5, 0.5, 1, 1)),  # inside: kept as is
    ("poly", {"MapUnit": "Qal?"}, _rect(1, 1, 3, 3)),  # crosses: cut to 1 x 1
    ("poly", {"MapUnit": "Tb"}, _rect(2, 0, 3, 1)),  # touches the east edge
    ("poly", {"MapUnit": "Xx"}, _rect(0, 1, 0.5, 1.6)),  # no unit has this code
    ("poly", {"MapUnit": ""}, _rect(0, 0, 0.5, 0.5)),  # no code
    ("contacts", {"Type": "contact"}, "LINESTRING(0 0, 2 2)"),  # a line: dropped
]
# Map 2, old layout. Kg is cut to 0..1 x 0..2; the bowtie crosses itself at
# (2, 1.3), on the box's edge, and keeps its west triangle (0.12).
MAP2 = [
    ("poly", {"UNIT": "Kg"}, _rect(-1, -1, 1, 3)),
    ("poly", {"UNIT": "Tb"}, "POLYGON((1.6 1.0, 2.4 1.6, 2.4 1.0, 1.6 1.6, 1.6 1.0))"),
]


def _frame(rows):
    return gpd.GeoDataFrame(
        {
            "source_layer": [r[0] for r in rows],
            "attrs": [json.dumps(r[1]) for r in rows],
            "geom": [shapely_wkt.loads(r[2]) for r in rows],
        },
        geometry="geom",
        crs="EPSG:4326",
    )


@pytest.fixture
def parquets(tmp_path):
    p1, p2 = tmp_path / "d1.parquet", tmp_path / "d2.parquet"
    feature_parquet.write_feature_parquet(_frame(MAP1), p1)
    _frame(MAP2).to_parquet(p2, index=False)
    return str(p1), str(p2)


CATALOG = [
    {
        "id": "d1",
        "s3_feature_key": "d1.parquet",
        "unit_column": "MapUnit",
        "title": "Surficial geology of the Test quadrangle",
        "authors": "Doe, J.",
        "publisher": "Test Geological Survey",
        "series": "Map 12",
        "publication_date": "2004-05-01",
        "map_scale": "24000",
        "classification": "surficial",
        "source_url": "https://example.org/map12",
    },
    {
        "id": "d2",
        "s3_feature_key": "d2.parquet",
        "unit_column": "UNIT",
        "title": "Bedrock <b>map</b>",
        "authors": None,
        "publisher": None,
        "series": None,
        "publication_date": None,
        "map_scale": "1:250,000",
        "classification": "bedrock",
        "source_url": "javascript:alert(1)",
    },
]
CODE_MAP = {
    "d1": {"Qal": ["Qal"], "Qal?": ["Qal"], "Tb": ["Tb"], "Xx": []},
    "d2": {"Kg": ["Kg"], "Tb": ["Tb"]},
}


def _unit(ds, norm, **kw):
    row = {
        "id": f"{ds}-{norm}",
        "dataset_id": ds,
        "unit_code_norm": norm,
        "name": None,
        "full_name": None,
        "age_text": None,
        "age_min_ma": None,
        "age_max_ma": None,
        "geomaterial": None,
        "geomaterial_std": None,
        "geomaterial_std_hkey": None,
        "description": None,
        "description_source": "gems_dmu",
    }
    return row | kw


UNITS = {
    ("d1", "Qal"): _unit(
        "d1",
        "Qal",
        name="Alluvium",
        age_text="Holocene",
        geomaterial="sand, gravel",
        geomaterial_std="Alluvium",
        geomaterial_std_hkey="01.01.01.03",
        description="Sand and gravel. <script>alert(1)</script>",
    ),
    ("d1", "Tb"): _unit("d1", "Tb", name="Basalt"),
    ("d2", "Kg"): _unit(
        "d2",
        "Kg",
        name="Granite",
        age_min_ma=66.0,
        age_max_ma=100.5,
        geomaterial_std="Granitic rock",
        geomaterial_std_hkey="03.02.01",
        description=LONG,
        description_source="llm_extracted",
    ),
    ("d2", "Tb"): _unit("d2", "Tb", name="Basalt dike"),
}


class _Engine:
    """Stands in for a SQLAlchemy engine; the faked lookups ignore the conn."""

    def connect(self):
        return self

    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


@pytest.fixture
def fake_db(monkeypatch):
    monkeypatch.setattr(
        outputs,
        "catalog",
        lambda conn, box, classification=None: [
            r for r in CATALOG if classification in (None, r["classification"])
        ],
    )
    monkeypatch.setattr(
        outputs,
        "code_units",
        lambda conn, ids: (
            {d: CODE_MAP[d] for d in ids},
            {d: {n for (ds, n) in UNITS if ds == d} for d in ids},
        ),
    )
    monkeypatch.setattr(
        outputs,
        "unit_info",
        lambda conn, ids, norms=None, extra="": {
            k: v for k, v in UNITS.items() if k[0] in ids
        },
    )
    # Both maps' terms allow exports (#182) unless a test says otherwise.
    monkeypatch.setattr(outputs, "exportable_ids", lambda conn, ids: set(ids))
    # No borrowed descriptions (#224) unless a test says otherwise.
    monkeypatch.setattr(outputs, "borrowed_descriptions", lambda conn, ids: NO_BORROWED)
    # No unit groups (#222) unless a test adds them.
    monkeypatch.setattr(outputs, "group_tables", lambda conn: NO_GROUPS)


@pytest.fixture
def grouped(monkeypatch, fake_db):
    """Map 1's Qal and map 2's Kg are one unit (a unit group, #222), labelled
    by map 1's row, with a canonical text."""
    group = Group(
        5,
        "same_text",
        (Member("d1", "Qal", {"id": "d1"}), Member("d2", "Kg", {"id": "d2"})),
        label_unit_id="d1-Qal",
        label_code_norm="Qal",
        label_name="Alluvium",
    )
    asked = []

    def lookup(conn, keys, tables=None):
        asked.append(set(keys))
        return UnitGroups({k: 5 for k in group.keys}, {5: group})

    monkeypatch.setattr(outputs, "group_tables", lambda conn: GroupTables(True, True))
    monkeypatch.setattr(outputs, "lookup_groups", lookup)
    monkeypatch.setattr(
        outputs,
        "canonical_descriptions",
        lambda conn, keys, numbers_differ=False: {k: "Canonical text." for k in keys},
    )
    return asked


WHEN = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)


def _build(con, tmp_path, parquets, formats=outputs.FORMATS, **kw):
    return outputs.build_outputs(
        _Engine(),
        con,
        BOX,
        tmp_path / "out",
        feature_url=lambda key: str(tmp_path / key),
        formats=formats,
        generated_at=WHEN,
        **kw,
    )


# ------------------------------------------------------- the features


def test_polygons_are_cut_to_the_box(parquets):
    con = _duck()
    p1, p2 = parquets
    outputs.load_features(
        con, [FeatureFile(p1, "MapUnit"), FeatureFile(p2, "UNIT")], BOX
    )
    rows = con.execute("""
        SELECT url, unit_code, ST_AsText(ST_Envelope(geom)), ST_GeometryType(geom), area_km2
          FROM report_feature ORDER BY url, unit_code NULLS FIRST""").fetchall()
    got = {(Path(u).stem, c): (env, t) for u, c, env, t, _ in rows}
    # Tb only touches the box and the contact line has no area: both dropped.
    assert set(got) == {
        ("d1", None),
        ("d1", "Qal"),
        ("d1", "Qal?"),
        ("d1", "Xx"),
        ("d2", "Kg"),
        ("d2", "Tb"),
    }
    assert all(t == "MULTIPOLYGON" for _, t in got.values())
    assert got[("d1", "Qal?")][0] == "POLYGON ((1 1, 2 1, 2 2, 1 2, 1 1))"
    assert got[("d2", "Kg")][0] == "POLYGON ((0 0, 1 0, 1 2, 0 2, 0 0))"
    # the bowtie's west triangle: x 1.6..2, y 1..1.6
    assert got[("d2", "Tb")][0] == "POLYGON ((1.6 1, 2 1, 2 1.6, 1.6 1.6, 1.6 1))"


def test_old_layout_is_probed_and_retried(parquets):
    con = _duck()
    _, p2 = parquets  # no covering column
    cache = CoveringCache()
    outputs.load_features(con, [FeatureFile(p2, "UNIT")], BOX, cache)
    assert cache.get(p2) is False
    assert con.execute("SELECT count(*) FROM report_feature").fetchone()[0] == 2


def test_areas_are_geodesic():
    con = _duck()
    # 1 degree by 1 degree at 60-61 N: about 6,123 km² on WGS84 (12,309 at the equator)
    box = (0.0, 60.0, 1.0, 61.0)
    assert outputs.box_area_km2(con, box) == pytest.approx(6122.9, rel=1e-3)
    assert outputs.box_area_km2(con, (0.0, 0.0, 1.0, 1.0)) == pytest.approx(
        12308.8, rel=1e-3
    )


def test_no_maps_still_writes_every_format(tmp_path, monkeypatch, fake_db):
    monkeypatch.setattr(outputs, "catalog", lambda *a, **k: [])
    con = _duck()
    result = _build(con, tmp_path, None)
    assert result.features == 0 and result.datasets_read == 0
    assert [f.name for f in result.files] == [
        "geology.gpkg",
        "geology.geojson",
        "geology_shp.zip",
        "summary.html",
        "summary.json",
    ]
    assert (
        "No ingested geologic map has polygons"
        in (tmp_path / "out/summary.html").read_text()
    )
    gpkg = tmp_path / "out" / "geology.gpkg"
    assert con.execute(f"SELECT count(*) FROM ST_Read('{gpkg}')").fetchone() == (0,)


# ---------------------------------------------------------- end to end


@pytest.fixture
def built(tmp_path, parquets, fake_db):
    con = _duck()
    result = _build(con, tmp_path, parquets)
    return con, result, tmp_path / "out"


def test_build_outputs_lists_its_files(built):
    _, result, out = built
    assert result.datasets_read == 2
    assert result.features == 6
    types = {f.name: f.content_type for f in result.files}
    assert types == {
        "geology.gpkg": "application/geopackage+sqlite3",
        "geology.geojson": "application/geo+json",
        "geology_shp.zip": "application/zip",
        "summary.html": "text/html; charset=utf-8",
        "summary.json": "application/json",
    }
    for f in result.files:
        assert (out / f.name).stat().st_size == f.bytes > 0


def test_each_file_is_handed_on_as_it_is_written(tmp_path, parquets, fake_db):
    """The report worker uploads each file and deletes it before the next is
    written (report_job.make_files), so Lambda's /tmp holds one at a time."""
    con = _duck()
    seen = []

    def on_file(f, path):
        assert path.stat().st_size == f.bytes > 0
        assert [p.name for p in path.parent.iterdir()] == [f.name]  # alone
        seen.append(f.name)
        path.unlink()

    result = _build(con, tmp_path, parquets, on_file=on_file)
    assert (
        seen
        == [f.name for f in result.files]
        == [
            "geology.gpkg",
            "geology.geojson",
            "geology_shp.zip",
            "summary.html",
            "summary.json",
        ]
    )


def test_temp_tables_are_dropped(tmp_path, parquets, fake_db):
    """A warm worker runs its next job on the same connection: the polygons
    of this one shouldn't stay in its memory."""
    con = _duck()
    _build(con, tmp_path, parquets, formats=["gpkg"])
    left = con.execute(
        "SELECT table_name FROM duckdb_tables() WHERE temporary"
    ).fetchall()
    assert left == []


def test_imports_only_what_the_worker_image_has():
    """The report worker's image installs pyproject's `worker` group only:
    no pyarrow, pandas or geopandas."""
    import ast

    tree = ast.parse(Path(outputs.__file__).read_text())
    imported = {
        (n.module if isinstance(n, ast.ImportFrom) else a.name).split(".")[0]
        for n in ast.walk(tree)
        if isinstance(n, (ast.Import, ast.ImportFrom)) and not getattr(n, "level", 0)
        for a in n.names
    }
    assert imported <= {
        "__future__",
        "html",
        "json",
        "math",
        "re",
        "tempfile",
        "zipfile",
        "collections",
        "dataclasses",
        "datetime",
        "pathlib",
        "typing",
        "sqlalchemy",
    }, imported
    assert outputs.FORMATS == ("gpkg", "geojson", "shp", "summary")


def test_geopackage_has_unit_and_map_attributes(built):
    con, _, out = built
    rows = con.execute(f"""
        SELECT dataset_id, unit_code, unit_id, unit_name, age, lithology, geomaterial,
               description, description_source, map_title, map_scale, source_layer,
               source_attrs, area_km2
          FROM ST_Read('{out}/geology.gpkg', layer='geology')
         ORDER BY dataset_id, unit_code NULLS FIRST""").fetchall()
    by = {(r[0], r[1]): r for r in rows}
    qal = by[("d1", "Qal?")]
    assert qal[2:9] == (
        "d1-Qal",
        "Alluvium",
        "Holocene",
        "sand, gravel",
        "Alluvium",
        "Sand and gravel. <script>alert(1)</script>",
        "gems_dmu",
    )
    assert qal[9:12] == ("Surficial geology of the Test quadrangle", "24000", "poly")
    assert json.loads(qal[12]) == {"MapUnit": "Qal?"}
    assert qal[13] == pytest.approx(12308.8 * 1.0, rel=0.01)
    assert by[("d1", "Xx")][2] is None  # no unit: unit fields empty
    assert by[("d1", None)][2] is None
    assert by[("d2", "Kg")][7] == LONG  # the full text, past 254 characters


def test_geojson_is_rfc7946(built):
    _, _, out = built
    fc = json.loads((out / "geology.geojson").read_text())
    assert "crs" not in fc
    assert len(fc["features"]) == 6
    props = {
        (f["properties"]["dataset_id"], f["properties"]["unit_code"]): f
        for f in fc["features"]
    }
    kg = props[("d2", "Kg")]
    assert kg["geometry"]["type"] == "MultiPolygon"
    assert kg["properties"]["unit_name"] == "Granite"
    assert kg["properties"]["age_max_ma"] == 100.5


def test_shapefile_zip_has_short_names_and_a_readme(built, tmp_path):
    con, _, out = built
    with zipfile.ZipFile(out / "geology_shp.zip") as z:
        names = set(z.namelist())
        assert {
            "geology.shp",
            "geology.shx",
            "geology.dbf",
            "geology.prj",
            "geology.cpg",
            "README.txt",
        } <= names
        readme = z.read("README.txt").decode()
        z.extractall(tmp_path / "shp")
    assert "254 characters" in readme and "geology.gpkg" in readme
    assert re.search(r"^descr\s+description\s", readme, re.M)
    rows = con.execute(f"SELECT * FROM ST_Read('{tmp_path}/shp/geology.shp') LIMIT 0")
    cols = [d[0] for d in rows.description if d[0] not in ("OGC_FID", "geom")]
    assert cols == [s for _, s, _ in outputs.EXPORT_COLUMNS]
    assert all(len(c) <= 10 for c in cols)
    descr = con.execute(f"""SELECT descr FROM ST_Read('{tmp_path}/shp/geology.shp')
                            WHERE unit_code = 'Kg'""").fetchone()[0]
    assert len(descr) == 254 and LONG.startswith(descr)


def test_summary_orders_maps_and_units_by_area(built):
    _, result, out = built
    s = json.loads((out / "summary.json").read_text())
    assert s == result.summary
    assert s["bbox"] == list(BOX) and s["generated_at"] == "2026-11-22T12:00:00+00:00"
    assert s["area_km2"] == pytest.approx(4 * 12305, rel=0.01)
    # 1:24,000 before 1:250,000, though map 2 covers more (2.12 square degrees to 1.8)
    d1, d2 = s["maps"]
    assert (d1["dataset_id"], d2["dataset_id"]) == ("d1", "d2")
    assert (d1["scale_denominator"], d2["scale_denominator"]) == (24_000, 250_000)
    assert d1["share_of_area"] == pytest.approx(1.8 / 4, rel=0.01)
    assert d1["citation"] == (
        "Doe, J., 2004, Surficial geology of the Test quadrangle: "
        "Test Geological Survey, Map 12, scale 1:24,000, "
        "https://example.org/map12."
    )

    units = d1["units"]
    # Qal and Qal? are one unit; Xx (no unit) and the uncoded polygon stand alone.
    assert [(u["unit_code"], u["unit_id"], sorted(u["codes"])) for u in units] == [
        ("Qal", "d1-Qal", ["Qal", "Qal?"]),
        ("Xx", None, ["Xx"]),
        (None, None, []),
    ]
    qal = units[0]
    assert qal["feature_count"] == 2
    assert qal["share_of_map"] == pytest.approx(1.25 / 1.8, rel=0.01)
    assert qal["share_of_area"] == pytest.approx(1.25 / 4, rel=0.01)
    assert qal["colour"] == "#fff4a6"  # Alluvium
    assert units[1]["colour"] == outputs.NO_DATA
    assert [u["unit_code"] for u in d2["units"]] == ["Kg", "Tb"]
    assert d2["units"][0]["colour"] == "#d9534f"  # Intrusive (03.02)


def test_summary_page_escapes_and_draws(built):
    _, _, out = built
    page = (out / "summary.html").read_text()
    assert "<script>" not in page and "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "Bedrock &lt;b&gt;map&lt;/b&gt;" in page
    assert 'href="javascript' not in page
    assert '<a href="https://example.org/map12">' in page
    assert page.count("<svg ") == 2
    assert 'class="badge">machine-read' in page  # the LLM-extracted Kg description
    # each map's units are labelled on its image where they have room
    svg1 = page[page.index('id="map-1"') : page.index('id="map-2"')]
    assert re.search(r"<text [^>]*>Qal</text>", svg1)
    # the table lists the units largest first
    assert svg1.index("<code>Qal</code>") < svg1.index("<code>Xx</code>")


def test_ungrouped_units_have_no_group(built):
    con, result, out = built
    rows = con.execute(f"""SELECT count(*), count(unit_group), count(canonical_description)
                             FROM ST_Read('{out}/geology.gpkg', layer='geology')""").fetchone()
    assert rows == (6, 0, 0)
    assert result.summary["unit_groups"] == []
    assert "Units on several maps" not in (out / "summary.html").read_text()


def test_a_unit_on_two_maps_is_summed_once(tmp_path, parquets, grouped):
    con = _duck()
    result = _build(con, tmp_path, parquets)
    out = tmp_path / "out"
    assert grouped == [
        {("d1", "Qal"), ("d2", "Kg"), ("d2", "Tb")}
    ]  # map 1's Tb only touches
    # The exports carry the group and its canonical text on both maps' polygons.
    rows = con.execute(f"""SELECT dataset_id, unit_code, unit_group, canonical_description
                             FROM ST_Read('{out}/geology.gpkg', layer='geology')
                            WHERE unit_group IS NOT NULL ORDER BY 1, 2""").fetchall()
    assert rows == [
        ("d1", "Qal", 5, "Canonical text."),
        ("d1", "Qal?", 5, "Canonical text."),
        ("d2", "Kg", 5, "Canonical text."),
    ]
    fc = json.loads((out / "geology.geojson").read_text())
    assert {f["properties"].get("unit_group") for f in fc["features"]} == {5, None}
    # The summary lists it once, its area summed: 1.25 + 2 square degrees.
    (g,) = result.summary["unit_groups"]
    assert (g["group_id"], g["unit_code"], g["name"]) == (5, "Qal", "Alluvium")
    assert [m["dataset_id"] for m in g["maps"]] == ["d2", "d1"]  # largest first
    assert g["feature_count"] == 3
    assert g["area_km2"] == pytest.approx(sum(m["area_km2"] for m in g["maps"]))
    assert g["share_of_area"] == pytest.approx(3.25 / 4, rel=0.01)
    page = (out / "summary.html").read_text()
    assert "Units on several maps (1)" in page
    section = page[page.index("Units on several maps") : page.index('id="map-1"')]
    assert '<a href="#map-2">2</a>, <a href="#map-1">1</a>' in section


def test_summarize_groups_names_by_the_largest_map_without_a_label():
    maps = [
        {
            "dataset_id": "a",
            "title": "A",
            "units": [
                {
                    "group_id": 1,
                    "unit_code": "Qel",
                    "name": "Loess",
                    "colour": "#f1e3bd",
                    "area_km2": 2.0,
                    "feature_count": 3,
                }
            ],
        },
        {
            "dataset_id": "b",
            "title": "B",
            "units": [
                {
                    "group_id": 1,
                    "unit_code": "Qe",
                    "name": "Eolian",
                    "colour": "#f1e3bd",
                    "area_km2": 5.0,
                    "feature_count": 1,
                },
                {
                    "group_id": 2,
                    "unit_code": "Qa",
                    "name": None,
                    "colour": "#fff4a6",
                    "area_km2": 9.0,
                    "feature_count": 1,
                },
            ],
        },
    ]
    (g,) = outputs.summarize_groups(maps, 10.0, {})  # group 2: on one map, left out
    assert (g["unit_code"], g["name"], g["area_km2"], g["share_of_area"]) == (
        "Qe",
        "Eolian",
        7.0,
        0.7,
    )
    (g,) = outputs.summarize_groups(maps, 10.0, {1: ("Qel", "Loess")})
    assert (g["unit_code"], g["name"]) == ("Qel", "Loess")


def test_classification_filters_the_maps(tmp_path, parquets, fake_db):
    con = _duck()
    result = _build(
        con, tmp_path, parquets, formats=["summary"], classification="bedrock"
    )
    assert [m["dataset_id"] for m in result.summary["maps"]] == ["d2"]
    assert result.summary["classification"] == "bedrock"
    assert [f.name for f in result.files] == ["summary.html", "summary.json"]


# ------------------------------------------------------------- pieces


def test_maps_without_permission_stay_out_of_the_exports(
    tmp_path, parquets, fake_db, monkeypatch
):
    # d2's publisher hasn't allowed redistribution (#182): no rows in any export,
    # but the summary still covers it and says so.
    monkeypatch.setattr(outputs, "exportable_ids", lambda conn, ids: {"d1"} & set(ids))
    con = _duck()
    result = _build(con, tmp_path, parquets)
    out = tmp_path / "out"
    assert result.withheld == ["d2"]
    ids = {
        r[0]
        for r in con.execute(
            f"SELECT dataset_id FROM ST_Read('{out}/geology.gpkg', layer='geology')"
        ).fetchall()
    }
    assert ids == {"d1"}
    geojson = json.loads((out / "geology.geojson").read_text())
    assert {f["properties"]["dataset_id"] for f in geojson["features"]} == {"d1"}
    with zipfile.ZipFile(out / "geology_shp.zip") as zf:
        zf.extractall(tmp_path / "shp")
        assert "summary.html covers every map" in zf.read("README.txt").decode()
    assert {
        r[0]
        for r in con.execute(
            f"SELECT dataset_id FROM ST_Read('{tmp_path}/shp/geology.shp')"
        ).fetchall()
    } == {"d1"}
    summary = json.loads((out / "summary.json").read_text())
    assert {m["dataset_id"]: m["in_exports"] for m in summary["maps"]} == {
        "d1": True,
        "d2": False,
    }
    page = (out / "summary.html").read_text()
    assert page.count("Not in the exports.") == 1
    assert "Maps marked <em>not in the exports</em>" in page


def test_every_map_exportable_has_no_notes(built):
    _, result, out = built
    assert result.withheld == []
    page = (out / "summary.html").read_text()
    assert "Not in the exports" not in page and "not in the exports" not in page


def test_exportable_ids_fails_closed_without_the_terms_tables():
    from sqlalchemy.exc import ProgrammingError

    from api import catalog

    class NoTables:
        def execute(self, *a, **k):
            raise ProgrammingError(
                "SELECT ...", {}, Exception('relation "dataset_terms" does not exist')
            )

    assert catalog.exportable_ids(NoTables(), ["d1"]) == set()
    assert catalog.exportable_ids(NoTables(), []) == set()


def test_parse_formats():
    assert outputs.parse_formats(None) == ("gpkg", "summary")
    assert outputs.parse_formats(["summary", "shp", "shp"]) == ("shp", "summary")
    with pytest.raises(ValueError, match="pdf"):
        outputs.parse_formats(["gpkg", "pdf"])


@pytest.mark.parametrize(
    "m, want",
    [
        (
            outputs.SourceMap(
                url="u",
                id="i",
                title="Geology of X.",
                authors="Roe, R.",
                publication_date="circa 1998",
                series="OFR 98-1",
            ),
            "Roe, R., 1998, Geology of X: OFR 98-1.",
        ),
        (
            outputs.SourceMap(url="u", id="i", title=None, map_scale="various"),
            "Untitled map: scale various.",
        ),
        (
            outputs.SourceMap(url="u", id="i", title="T", publication_date="n.d."),
            "n.d., T.",
        ),
    ],
)
def test_citation(m, want):
    assert outputs.citation(m) == want


def test_frame_keeps_proportions():
    f = outputs.Frame.fit((-71.2, 42.3, -71.0, 42.4))  # 0.2 x 0.1 degrees at 42 N
    assert f.width == outputs.MAP_MAX_PX
    assert f.width / f.height == pytest.approx(2 * 0.7396, rel=0.01)
    px, label = outputs.scale_bar(f)
    assert label == "2 km" and 0 < px <= f.width / 4


def test_lithology_colours_match_the_web_app():
    style = (
        Path(__file__).parents[1] / "web" / "src" / "explore" / "style.ts"
    ).read_text()
    block = style[style.index("export const LITHOLOGY") :]
    block = block[: block.index("];")]
    rows = re.findall(r"\['([\d.]+)',\s*'(#[0-9a-f]{6})',\s*'([^']+)'\]", block)
    assert tuple(rows) == outputs.LITHOLOGY
    assert re.search(rf"export const NO_DATA = '{outputs.NO_DATA}'", style)


# ------------------------------------------------- borrowed descriptions (#224)

LENDER = {
    "dataset_id": "d1",
    "unit_code_norm": "Xx",
    "unit_code_raw": "Xx",
    "evidence": "seam",
    "unit_id": "d9-Xx",
    "lender_unit_code_norm": "Xx",
    "name": "Loess",
    "full_name": None,
    "age_text": "Holocene",
    "age_min_ma": 0.0,
    "age_max_ma": 0.0117,
    "geomaterial": "silt",
    "geomaterial_std": "Loess",
    "geomaterial_std_hkey": "01.04.01",
    "description": "Wind-blown silt.",
    "description_source": "gems_dmu",
    "lender_dataset_id": "d9",
    "title": "OF-22-15D Digital Compilation",
    "authors": None,
    "publisher": "Test Geological Survey",
    "series": "Open-File Report 22-15D",
    "publication_date": "2023",
    "map_scale": "1:100,000",
    "classification": "surficial",
    "source_url": None,
}


def test_a_borrowed_description_is_exported_and_labelled(
    tmp_path, parquets, fake_db, monkeypatch
):
    # Xx has no row on map 1; a neighboring map describes the same unit.
    monkeypatch.setattr(
        outputs,
        "borrowed_descriptions",
        lambda conn, ids: Borrowed({("d1", "Xx"): LENDER}, {("d1", "Xx"): LENDER}),
    )
    con = _duck()
    _build(con, tmp_path, parquets)
    out = tmp_path / "out"
    xx = con.execute(f"""
        SELECT unit_id, unit_name, description, description_source, description_from
          FROM ST_Read('{out}/geology.gpkg', layer='geology')
         WHERE unit_code = 'Xx'""").fetchone()
    assert xx == (
        None,
        "Loess",
        "Wind-blown silt.",
        "gems_dmu",
        "Open-File Report 22-15D",
    )
    qal = con.execute(f"""
        SELECT description_from FROM ST_Read('{out}/geology.gpkg', layer='geology')
         WHERE unit_code = 'Qal'""").fetchone()
    assert qal == (None,)  # its own description: nothing borrowed

    s = json.loads((out / "summary.json").read_text())
    [u] = [u for u in s["maps"][0]["units"] if u["unit_code"] == "Xx"]
    assert (u["unit_id"], u["name"], u["description_from"]) == (
        None,
        "Loess",
        "Open-File Report 22-15D",
    )
    assert u["colour"] != outputs.NO_DATA
    html = (out / "summary.html").read_text()
    assert (
        "Borrowed from Open-File Report 22-15D, a neighboring map by the same publisher"
        in html
    )


def test_shapefile_readme_lists_description_from(built, tmp_path):
    assert "descr_from" in outputs.shapefile_readme()
