"""Unit description search (#11): SQL builders and helpers in rocktalk/api/search.py.

The Postgres query itself needs a live DB; these tests pin the pieces that
can go wrong without one (bbox parsing, filter wiring, snippet escaping) and
run the DuckDB feature filter against a local parquet.
"""

import json
import math
import re

import pytest

from api.search import (
    EARTH_RADIUS_KM, HEADLINE_OPTIONS, HL_START, HL_STOP, UnitSearch,
    bbox_area_km2, build_features_sql, build_units_sql, json_path, parse_bbox,
    snippet_html,
)


# ---------------------------------------------------------------- parse_bbox

def test_parse_bbox_from_string():
    assert parse_bbox("-104,40,-98,44", None, None, None, None) == (-104, 40, -98, 44)


def test_parse_bbox_from_parts():
    assert parse_bbox(None, -104, 40, -98, 44) == (-104, 40, -98, 44)


def test_parse_bbox_absent():
    assert parse_bbox(None, None, None, None, None) is None
    assert parse_bbox("", None, None, None, None) is None


@pytest.mark.parametrize("args", [
    ("1,2,3", None, None, None, None),           # three numbers
    ("a,b,c,d", None, None, None, None),         # not numbers
    ("-98,40,-104,44", None, None, None, None),  # minx > maxx
    ("0,0,200,10", None, None, None, None),      # out of range
    (None, -104, 40, None, None),                # partial
    ("-104,40,-98,44", -104, 40, -98, 44),       # both forms
])
def test_parse_bbox_rejects(args):
    with pytest.raises(ValueError):
        parse_bbox(*args)


# ------------------------------------------------------------ bbox_area_km2

def test_bbox_area_whole_sphere():
    assert bbox_area_km2(-180, -90, 180, 90) == pytest.approx(4 * math.pi * EARTH_RADIUS_KM ** 2)


def test_bbox_area_one_degree_at_equator():
    # 1° of arc is 111.19 km on this sphere.
    assert bbox_area_km2(0, 0, 1, 1) == pytest.approx(111.19 ** 2, rel=1e-3)


def test_bbox_area_shrinks_with_latitude():
    # A 1° cell at 60°N is about half the width of one at the equator.
    assert bbox_area_km2(0, 60, 1, 61) == pytest.approx(6088, rel=1e-3)


def test_bbox_area_boston_report_box():
    # A 0.2° x 0.1° box over Boston.
    assert bbox_area_km2(-71.2, 42.3, -71.0, 42.4) == pytest.approx(182.8, rel=1e-3)


# ----------------------------------------------------------- build_units_sql

def _norm(sql):
    return re.sub(r"\s+", " ", sql)


def test_units_sql_minimal():
    sql, params = build_units_sql(UnitSearch(q="loess"))
    s = _norm(sql)
    assert "websearch_to_tsquery('english', :q)" in s
    assert "mu.description_tsv @@ tq.q" in s
    # Best row only, in map_unit_best's order: described first, then source
    # rank (migration 018), so an undescribed GRI <park>unit row doesn't hide
    # the PDF description.
    assert "NOT EXISTS" in s and "map_unit_source_rank(b.description_source)" in s
    assert ("(coalesce(octet_length(b.description), 0) = 0,"
            " map_unit_source_rank(b.description_source))"
            " < (coalesce(octet_length(mu.description), 0) = 0,"
            " map_unit_source_rank(mu.description_source))") in s
    assert "bbox_minx" not in s and "% :q" not in s
    assert params == {"q": "loess", "limit": 50, "offset": 0, "hl_opts": HEADLINE_OPTIONS}
    # Every bind in the SQL has a value.
    assert set(re.findall(r"(?<!:):(\w+)", sql)) <= set(params)


def test_units_sql_bbox_overlap():
    sql, params = build_units_sql(UnitSearch(q="loess", bbox=(-104, 40, -98, 44)))
    s = _norm(sql)
    for clause in ("d.bbox_minx <= :maxx", "d.bbox_maxx >= :minx",
                   "d.bbox_miny <= :maxy", "d.bbox_maxy >= :miny"):
        assert clause in s
    assert (params["minx"], params["miny"], params["maxx"], params["maxy"]) == (-104, 40, -98, 44)


def test_units_sql_all_filters():
    sql, params = build_units_sql(UnitSearch(
        q="till", geomaterial="100%_sand", sources=["gems_dmu", "pdf_text"],
        min_confidence=0.7, fuzzy=True, limit=10, offset=20))
    s = _norm(sql)
    assert "mu.geomaterial ILIKE :geomaterial" in s
    assert params["geomaterial"] == r"%100\%\_sand%"
    assert "mu.description_source IN (:src0, :src1)" in s
    assert (params["src0"], params["src1"]) == ("gems_dmu", "pdf_text")
    assert ":min_confidence" in s and "extraction_confidence IS NULL" in s
    assert "(mu.description_tsv @@ tq.q OR mu.name % :q)" in s
    assert "similarity(mu.name, :q)" in s
    assert (params["limit"], params["offset"]) == (10, 20)
    assert set(re.findall(r"(?<!:):(\w+)", sql)) <= set(params)


def test_units_sql_headline_only_on_limited_rows():
    sql, _ = build_units_sql(UnitSearch(q="lahar"))
    hits = sql.index("hits AS (")
    limit = sql.index("LIMIT :limit")
    headline = sql.index("ts_headline")
    assert hits < limit < headline


# --------------------------------------------------------------- snippet_html

def test_snippet_html_escapes_then_marks():
    raw = f"<b>Gray</b> {HL_START}loess{HL_STOP} & silt"
    assert snippet_html(raw) == "&lt;b&gt;Gray&lt;/b&gt; <mark>loess</mark> &amp; silt"


def test_snippet_html_none():
    assert snippet_html(None) is None


# ------------------------------------------------------------ features SQL

def test_json_path_quotes_odd_names():
    assert json_path("MapUnit") == '$."MapUnit"'
    assert json_path('MAP "UNIT"') == '$."MAP \\"UNIT\\""'


def test_features_sql_needs_unit_column_without_norm():
    with pytest.raises(ValueError):
        build_features_sql("x.parquet", None, "Qal", None, False, 10)


def test_features_sql_prefers_norm_column():
    sql, params = build_features_sql("x.parquet", "MapUnit", "Qal", None, True, 10)
    assert "unit_code_norm = ?" in sql and "json_extract_string" not in sql
    assert params == ["x.parquet", "Qal", 10]


def _duck_spatial():
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
    except Exception as e:  # offline
        pytest.skip(f"duckdb spatial unavailable: {e}")
    return con


def test_features_sql_filters_attrs_by_unit_code(tmp_path):
    con = _duck_spatial()
    path = str(tmp_path / "part.parquet")
    rows = [
        ("poly", {"MapUnit": " Qal ", "x": 1}, "POLYGON((0 0,1 0,1 1,0 1,0 0))"),
        ("poly", {"MapUnit": "Qal?", "x": 2}, "POLYGON((0 0,1 0,1 1,0 1,0 0))"),
        ("poly", {"MapUnit": "Qal", "x": 3}, "POLYGON((10 10,11 10,11 11,10 11,10 10))"),
        ("poly", {"MapUnit": "Tb", "x": 4}, "POLYGON((0 0,1 0,1 1,0 1,0 0))"),
        ("poly", {"Other": "Qal", "x": 5}, "POLYGON((0 0,1 0,1 1,0 1,0 0))"),
    ]
    con.execute("CREATE TABLE f (source_layer VARCHAR, attrs VARCHAR, geom GEOMETRY)")
    for layer, attrs, wkt in rows:
        con.execute("INSERT INTO f VALUES (?, ?, ST_GeomFromText(?))",
                    [layer, json.dumps(attrs), wkt])
    con.execute(f"COPY f TO '{path}' (FORMAT parquet)")

    def xs(bbox, limit=100):
        sql, params = build_features_sql(path, "MapUnit", "Qal", bbox, False, limit)
        return sorted(json.loads(a)["x"] for _, a, _ in con.execute(sql, params).fetchall())

    # Trimmed match, 'Qal?' stays distinct (read_dmu.normalize_unit_code).
    assert xs(None) == [1, 3]
    assert xs((-1, -1, 2, 2)) == [1]
    assert len(xs(None, limit=1)) == 1
