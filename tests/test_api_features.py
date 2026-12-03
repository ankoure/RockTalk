"""DuckDB SQL over the feature parquets (rocktalk/api/features.py, #101) and
the sorted parquet layout it relies on (rocktalk/ingest/feature_parquet.py).

The queries run against small parquets written here, both in the sorted
layout (with the ``bbox`` covering column) and in the layout written before
#101 (without it), since the API meets both.
"""

import json

import geopandas as gpd
import pyarrow.parquet as pq
import pytest
from shapely import wkt as shapely_wkt

from ingest import feature_parquet
from api.features import (
    CoveringCache,
    FeatureFile,
    build_features_at_sql,
    build_report_counts_sql,
    build_report_features_sql,
    build_unit_extent_sql,
    intersects_sql,
    missing_covering,
    nearest_per_file,
    query_feature_files,
    unit_code_sql,
)


def _duck():
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
    except Exception as e:  # offline
        pytest.skip(f"duckdb spatial unavailable: {e}")
    return con


def _square(x, y, size=1.0):
    return f"POLYGON(({x} {y},{x + size} {y},{x + size} {y + size},{x} {y + size},{x} {y}))"


# Unit codes as sources store them: padded, a float, a composite, none.
ROWS = [
    ("poly", {"MapUnit": " Qal\t", "x": 1}, _square(0, 0)),
    ("poly", {"MapUnit": "Qal", "x": 2}, _square(1, 0)),
    ("poly", {"MapUnit": "Tb", "x": 3}, _square(0, 1)),
    ("poly", {"MapUnit": 12.0, "x": 4}, _square(1, 1)),
    ("poly", {"MapUnit": "", "x": 5}, _square(5, 5)),
    ("poly", {"Other": "Qal", "x": 6}, _square(10, 10)),
    ("poly", {"MapUnit": "Qal/Tb", "x": 7}, _square(20, 20, 2)),
]


def _frame(rows=ROWS):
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
def files(tmp_path):
    """The same rows as an old (unsorted, no covering) and a new parquet."""
    old, new = tmp_path / "old.parquet", tmp_path / "new.parquet"
    _frame().to_parquet(old, index=False)
    feature_parquet.write_feature_parquet(_frame(), new)
    return str(old), str(new)


# ----------------------------------------------------------- the layout


def test_sorted_layout_has_covering_and_same_rows(files):
    old, new = files
    assert not feature_parquet.is_sorted_layout(pq.ParquetFile(old).metadata)
    assert feature_parquet.is_sorted_layout(pq.ParquetFile(new).metadata)
    a, b = gpd.read_parquet(old), gpd.read_parquet(new)
    assert sorted(a["attrs"]) == sorted(b["attrs"])
    # geopandas hides the covering column when it reads the file back
    assert pq.ParquetFile(new).schema_arrow.names == [
        "source_layer",
        "attrs",
        "geom",
        "bbox",
    ]


def test_hilbert_order_groups_neighbours():
    # Points along a line, shuffled: sorted, consecutive rows are close.
    import random

    rows = [("p", {"i": i}, _square(i % 10, i // 10, 0.5)) for i in range(100)]
    random.Random(1).shuffle(rows)
    out = feature_parquet.hilbert_sorted(_frame(rows))
    b = out.geometry.bounds
    x, y = (b.minx + b.maxx) / 2, (b.miny + b.maxy) / 2
    steps = [
        ((x[i] - x[i + 1]) ** 2 + (y[i] - y[i + 1]) ** 2) ** 0.5
        for i in range(len(x) - 1)
    ]
    assert max(steps) < 3  # unsorted, neighbours are up to ~12 apart


def test_row_groups_follow_bytes(monkeypatch):
    frame = _frame([("p", {"i": i}, _square(i, 0)) for i in range(2000)])
    monkeypatch.setattr(feature_parquet, "ROW_GROUP_BYTES", 10_000)
    assert feature_parquet.row_group_rows(frame) == feature_parquet.MIN_ROW_GROUP_ROWS
    monkeypatch.setattr(feature_parquet, "ROW_GROUP_BYTES", 10**12)
    assert feature_parquet.row_group_rows(frame) == feature_parquet.MAX_ROW_GROUP_ROWS


def test_covering_lets_duckdb_skip_row_groups(tmp_path, monkeypatch):
    con = _duck()
    monkeypatch.setattr(feature_parquet, "MIN_ROW_GROUP_ROWS", 10)
    monkeypatch.setattr(feature_parquet, "ROW_GROUP_BYTES", 1)  # 10 rows a group
    path = str(tmp_path / "grid.parquet")
    feature_parquet.write_feature_parquet(
        _frame([("p", {"i": i}, _square(i % 20, i // 20)) for i in range(400)]), path
    )
    where, params = intersects_sql((0.2, 0.2, 0.8, 0.8), has_covering=True)
    sql = f"SELECT count(*) FROM read_parquet(?) WHERE {where}"
    assert con.execute(sql, [path, *params]).fetchone()[0] == 1
    plan = con.execute("EXPLAIN ANALYZE " + sql, [path, *params]).fetchall()[0][1]
    scanned, total = map(int, plan.split("Row Groups Scanned:")[1].split()[0:3:2])
    assert total == 40 and scanned <= 2


# ------------------------------------------------------------ unit codes


def test_unit_code_sql_matches_the_ingester(files):
    con = _duck()
    code, params = unit_code_sql("MapUnit")
    got = con.execute(
        f"SELECT {code} FROM read_parquet(?) ORDER BY attrs->>'x'", [*params, files[1]]
    ).fetchall()
    # trimmed, 12.0 -> '12', '' and a missing key -> NULL
    assert [c for (c,) in got] == ["Qal", "Qal", "Tb", "12", None, None, "Qal/Tb"]
    assert unit_code_sql(None) == ("CAST(NULL AS VARCHAR)", [])


# ---------------------------------------------------------------- /report


@pytest.mark.parametrize("which", [0, 1])
def test_report_counts(files, which):
    con = _duck()
    f = FeatureFile(files[which], "MapUnit", has_covering=bool(which))
    sql, params = build_report_counts_sql([f], (-0.5, -0.5, 1.5, 1.5))
    got = {code: n for _, code, n in con.execute(sql, params).fetchall()}
    assert got == {"Qal": 2, "Tb": 1, "12": 1}


def test_report_counts_mixed_layouts_and_no_unit_column(files):
    con = _duck()
    old, new = files
    sql, params = build_report_counts_sql(
        [FeatureFile(old, None, has_covering=False), FeatureFile(new, "MapUnit")],
        (4, 4, 30, 30),
    )
    got = sorted(con.execute(sql, params).fetchall(), key=lambda r: (r[0], str(r[1])))
    assert got == [(new, None, 2), (new, "Qal/Tb", 1), (old, None, 3)]


def test_report_features_carry_geometry(files):
    con = _duck()
    sql, params = build_report_features_sql([FeatureFile(files[1])], (19, 19, 23, 23))
    ((url, layer, attrs, geom),) = con.execute(sql, params).fetchall()
    assert json.loads(attrs)["x"] == 7 and json.loads(geom)["type"] == "Polygon"


# ----------------------------------------------------------- /features/at


@pytest.mark.parametrize("which", [0, 1])
def test_features_at_inside_and_near(files, which):
    con = _duck()
    f = FeatureFile(files[which], "MapUnit", has_covering=bool(which))

    def at(lon, lat, tol):
        sql, params = build_features_at_sql([f], lon, lat, tol)
        return nearest_per_file(con.execute(sql, params).fetchall(), limit=5)

    # Inside x=1, and within the tolerance of x=2 and x=3: only x=1 answers.
    (row,) = at(0.95, 0.95, 0.1)[f.url]
    assert json.loads(row[2])["x"] == 1 and row[3] == "Qal" and row[4] == 0
    # In the gap between squares 5 and 7, nearer 5's corner.
    (row,) = at(6.05, 6.05, 0.2)[f.url]
    assert json.loads(row[2])["x"] == 5 and 0 < row[4] < 0.2
    assert at(50, 50, 0.01) == {}


def test_nearest_per_file_limits_ties():
    rows = [("a", None, "{}", "Q", 0.0)] * 4 + [
        ("a", None, "{}", "T", 0.5),
        ("b", None, "{}", "T", 0.3),
    ]
    got = nearest_per_file(rows, limit=2)
    assert len(got["a"]) == 2 and all(r[4] == 0 for r in got["a"])
    assert got["b"][0][4] == 0.3


# ------------------------------------------------------- /units/{id}/extent


@pytest.mark.parametrize("which", [0, 1])
def test_unit_extent(files, which):
    con = _duck()
    f = FeatureFile(files[which], "MapUnit", has_covering=bool(which))
    sql, params = build_unit_extent_sql(f, ["Qal", "Qal/Tb"])
    n, *box = con.execute(sql, params).fetchone()
    assert n == 3 and box == pytest.approx([0, 0, 22, 22])
    sql, params = build_unit_extent_sql(f, ["12"])  # stored as 12.0
    assert con.execute(sql, params).fetchone()[0] == 1


# ------------------------------------------------- old files, no covering


def test_missing_covering_is_detected(files):
    con = _duck()
    sql, params = build_report_counts_sql(
        [FeatureFile(files[0], "MapUnit")], (0, 0, 1, 1)
    )
    with pytest.raises(Exception) as e:
        con.execute(sql, params)
    assert missing_covering(e.value)
    assert not missing_covering(ValueError('"bbox"'))


def test_query_retries_without_covering_and_remembers(files):
    con = _duck()
    old, new = files
    calls = []

    def query(sql, params):
        calls.append(sql)
        return con.execute(sql, params).fetchall()

    cache = CoveringCache()
    fs = [FeatureFile(old, "MapUnit"), FeatureFile(new, "MapUnit")]

    def build(fs):
        return build_report_counts_sql(fs, (-0.5, -0.5, 1.5, 1.5))

    rows = query_feature_files(fs, build, query, cache)
    assert sorted(n for _, _, n in rows) == [1, 1, 1, 1, 2, 2]
    assert cache.get(old) is False and cache.get(new) is True
    assert len(calls) == 3  # failed, probed, retried
    calls.clear()
    query_feature_files(fs, build, query, cache)
    assert len(calls) == 1  # answered from the cache


def test_covering_cache_expires():
    t = [0.0]
    cache = CoveringCache(ttl=10, clock=lambda: t[0])
    cache.set("a", False)
    assert cache.get("a") is False
    t[0] = 11
    assert cache.get("a") is True  # unknown again: assume the new layout
    assert cache.get("never-seen") is True
