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
    EARTH_RADIUS_KM,
    HEADLINE_OPTIONS,
    HL_START,
    HL_STOP,
    SYNONYM_GROUP_SQL,
    SYNONYM_GROUPS,
    SYNONYM_TOKEN_SQL,
    FeatureCode,
    UnitFeatures,
    UnitSearch,
    _synonym_rule_sql,
    bbox_area_km2,
    build_features_sql,
    build_snippets_sql,
    build_tsquery_sql,
    build_units_sql,
    unit_search_table_sql,
    code_units,
    group_code_units,
    units_of_code,
    group_feature_codes,
    is_valid_bbox,
    json_path,
    locate_unit_features,
    match_feature_codes,
    parse_bbox,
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


@pytest.mark.parametrize(
    "args",
    [
        ("1,2,3", None, None, None, None),  # three numbers
        ("a,b,c,d", None, None, None, None),  # not numbers
        ("-98,40,-104,44", None, None, None, None),  # minx > maxx
        ("0,0,200,10", None, None, None, None),  # out of range
        (None, -104, 40, None, None),  # partial
        ("-104,40,-98,44", -104, 40, -98, 44),  # both forms
    ],
)
def test_parse_bbox_rejects(args):
    with pytest.raises(ValueError):
        parse_bbox(*args)


@pytest.mark.parametrize(
    "box, ok",
    [
        ((-180, -90, 180, 90), True),  # the whole globe
        ((-104, 40, -98, 44), True),
        ((170, 0, -170, 10), False),  # across the antimeridian
        ((0, 0, 0, 1), False),  # no width
        ((-181, 0, 0, 1), False),
        ((0, 0, 1, 91), False),
    ],
)
def test_units_and_report_accept_the_same_boxes(box, ok):
    from api.bbox_report import ReportError, validate_bbox

    assert is_valid_bbox(*box) is ok
    if ok:
        assert parse_bbox(None, *box) == box
        validate_bbox(*box)
    else:
        with pytest.raises(ValueError, match="^invalid bbox$"):
            parse_bbox(None, *box)
        with pytest.raises(ReportError, match="^invalid bbox$"):
            validate_bbox(*box)


# ------------------------------------------------------------ bbox_area_km2


def test_bbox_area_whole_sphere():
    assert bbox_area_km2(-180, -90, 180, 90) == pytest.approx(
        4 * math.pi * EARTH_RADIUS_KM**2
    )


def test_bbox_area_one_degree_at_equator():
    # 1° of arc is 111.19 km on this sphere.
    assert bbox_area_km2(0, 0, 1, 1) == pytest.approx(111.19**2, rel=1e-3)


def test_bbox_area_shrinks_with_latitude():
    # A 1° cell at 60°N is about half the width of one at the equator.
    assert bbox_area_km2(0, 60, 1, 61) == pytest.approx(6088, rel=1e-3)


def test_bbox_area_boston_report_box():
    # A 0.2° x 0.1° box over Boston.
    assert bbox_area_km2(-71.2, 42.3, -71.0, 42.4) == pytest.approx(182.8, rel=1e-3)


# ----------------------------------------------------------- build_units_sql


def _norm(sql):
    return re.sub(r"\s+", " ", sql)


TSQ = "'loess' | 'loessial' | 'loessal'"  # a tsquery as build_tsquery_sql gives it


def test_tsquery_sql():
    """The search's tsquery is resolved first, so the search can bind it as
    a value the planner estimates from (#201)."""
    sql, params = build_tsquery_sql(UnitSearch(q="loess"))
    s = _norm(sql)
    # Synonyms on by default: member -> group token, then token -> group.
    assert (
        "ts_rewrite(ts_rewrite(websearch_to_tsquery('english', :q), :syn_token),"
        " :syn_group))::text AS tsquery"
    ) in s
    assert params == {
        "q": "loess",
        "syn_token": SYNONYM_TOKEN_SQL,
        "syn_group": SYNONYM_GROUP_SQL,
    }
    # A prepared statement keeps its custom plans, for the rest of the
    # transaction only.
    assert "set_config('plan_cache_mode', 'force_custom_plan', true)" in s
    assert set(re.findall(r"(?<!:):(\w+)", sql)) <= set(params)


def test_tsquery_sql_without_synonyms():
    sql, params = build_tsquery_sql(UnitSearch(q="loess", synonyms=False))
    assert "ts_rewrite" not in sql and params == {"q": "loess"}
    assert "(websearch_to_tsquery('english', :q))::text AS tsquery" in _norm(sql)


def test_units_sql_minimal():
    sql, params = build_units_sql(UnitSearch(q="loess"), TSQ)
    s = _norm(sql)
    # The tsquery is a bound value, inlined where it's used rather than
    # computed once in a CTE the planner can't see into.
    assert "WITH tq AS NOT MATERIALIZED (SELECT CAST(:tsq AS tsquery) AS q)" in s
    assert "websearch_to_tsquery" not in s and "ts_rewrite" not in s
    assert "mu.description_tsv @@ tq.q" in s
    # Best row only, in map_unit_best's order: described first, then source
    # rank (migration 018), so an undescribed GRI <park>unit row doesn't hide
    # the PDF description.
    assert "NOT EXISTS" in s and "map_unit_source_rank(b.description_source)" in s
    assert (
        "(coalesce(octet_length(b.description), 0) = 0,"
        " map_unit_source_rank(b.description_source))"
        " < (coalesce(octet_length(mu.description), 0) = 0,"
        " map_unit_source_rank(mu.description_source))"
    ) in s
    assert "no_description" not in s
    assert "bbox_minx" not in s and "% :q" not in s
    assert params == {"tsq": TSQ, "limit": 50, "offset": 0, "hl_opts": HEADLINE_OPTIONS}
    # Every bind in the SQL has a value.
    assert set(re.findall(r"(?<!:):(\w+)", sql)) <= set(params)


def test_units_sql_reads_no_description_where_it_exists():
    """Migration 031 (#201): the better-row check compares the stored key,
    which idx_map_unit_best holds, rather than each sibling's text length."""
    for groups, collapse in ((False, True), (True, True), (True, False)):
        sql, params = build_units_sql(
            UnitSearch(q="loess", collapse=collapse),
            TSQ,
            groups=groups,
            no_description=True,
        )
        s = _norm(sql)
        assert (
            "NOT EXISTS ( SELECT 1 FROM map_unit b WHERE b.dataset_id = mu.dataset_id"
            " AND b.unit_code_norm = mu.unit_code_norm"
            " AND (b.no_description, map_unit_source_rank(b.description_source))"
            " < (mu.no_description, map_unit_source_rank(mu.description_source)))"
        ) in s
        assert "octet_length(b.description)" not in s
        # The hit's own `described` still reads its text, for the 50 returned.
        assert "coalesce(octet_length(mu.description), 0) > 0" in s
        assert set(re.findall(r"(?<!:):(\w+)", sql)) <= set(params)


def test_units_sql_bbox_overlap():
    sql, params = build_units_sql(UnitSearch(q="loess", bbox=(-104, 40, -98, 44)), TSQ)
    s = _norm(sql)
    for clause in (
        "d.bbox_minx <= :maxx",
        "d.bbox_maxx >= :minx",
        "d.bbox_miny <= :maxy",
        "d.bbox_maxy >= :miny",
    ):
        assert clause in s
    assert (params["minx"], params["miny"], params["maxx"], params["maxy"]) == (
        -104,
        40,
        -98,
        44,
    )


def test_units_sql_all_filters():
    sql, params = build_units_sql(
        UnitSearch(
            q="till",
            geomaterial="100%_sand",
            sources=["gems_dmu", "pdf_text"],
            min_confidence=0.7,
            fuzzy=True,
            limit=10,
            offset=20,
        ),
        "'till'",
    )
    s = _norm(sql)
    assert (
        "(mu.geomaterial ILIKE :geomaterial OR mu.geomaterial_std ILIKE :geomaterial)"
        in s
    )
    assert params["geomaterial"] == r"%100\%\_sand%"
    assert "mu.description_source IN (:src0, :src1)" in s
    assert (params["src0"], params["src1"]) == ("gems_dmu", "pdf_text")
    assert ":min_confidence" in s and "extraction_confidence IS NULL" in s
    # Fuzzy matches the name against the words as typed.
    assert "(mu.description_tsv @@ tq.q OR mu.name % :q)" in s
    assert "similarity(mu.name, :q)" in s and params["q"] == "till"
    assert (params["limit"], params["offset"]) == (10, 20)
    assert set(re.findall(r"(?<!:):(\w+)", sql)) <= set(params)


def test_units_sql_headline_only_on_limited_rows():
    sql, _ = build_units_sql(UnitSearch(q="lahar"), "'lahar'")
    hits = sql.index("hits AS (")
    limit = sql.index("LIMIT :limit")
    headline = sql.index("ts_headline")
    assert hits < limit < headline


def test_units_sql_without_groups_reads_no_group_table():
    """Data from before unit groups (#222): the query is as it was."""
    sql, _ = build_units_sql(UnitSearch(q="loess"), TSQ)
    assert "unit_group" not in sql and "NULL::integer AS group_id" in _norm(sql)


def test_units_sql_collapses_groups():
    sql, params = build_units_sql(
        UnitSearch(q="loess", bbox=(-108, 40, -106, 41)), TSQ, groups=True
    )
    s = _norm(sql)
    assert (
        "LEFT JOIN unit_group_member gm ON gm.dataset_id = mu.dataset_id"
        " AND gm.unit_code_norm = mu.unit_code_norm"
    ) in s
    # One row per group, its best match; an ungrouped unit is its own.
    assert (
        "SELECT DISTINCT ON (group_id, CASE WHEN group_id IS NULL THEN id END) *" in s
    )
    assert (
        "ORDER BY group_id, CASE WHEN group_id IS NULL THEN id END, rank DESC,"
        " dataset_id, unit_code_norm"
    ) in s
    # limit and offset count the collapsed hits, and the headline runs after.
    best, limit, headline = (
        sql.index("best AS ("),
        sql.index("LIMIT :limit"),
        sql.index("ts_headline"),
    )
    assert best < limit < headline
    assert "d.bbox_minx <= :maxx" in s
    assert set(re.findall(r"(?<!:):(\w+)", sql)) <= set(params)


def test_units_sql_with_groups_but_not_collapsed():
    sql, params = build_units_sql(
        UnitSearch(q="loess", collapse=False), TSQ, groups=True
    )
    s = _norm(sql)
    assert "DISTINCT ON" not in s and "gm.group_id AS group_id" in s
    assert "LEFT JOIN unit_group_member gm" in s
    assert set(re.findall(r"(?<!:):(\w+)", sql)) <= set(params)


@pytest.mark.parametrize(
    "groups, collapse", [(True, True), (True, False), (False, True)]
)
def test_units_sql_finds_its_hits_in_the_search_table(groups, collapse):
    """A release's unit_search (#201) holds only the rows the better-row
    check keeps, with their groups, so the search makes neither join."""
    sql, params = build_units_sql(
        UnitSearch(q="loess", collapse=collapse, fuzzy=True, geomaterial="silt"),
        TSQ,
        groups=groups,
        no_description=True,
        search_table=True,
    )
    s = _norm(sql)
    assert "FROM unit_search mu JOIN dataset d ON d.id = mu.dataset_id" in s
    assert "NOT EXISTS" not in s and "unit_group_member" not in s
    assert "mu.group_id AS group_id" in s
    assert "d.status = 'ingested'" in s
    assert "(mu.description_tsv @@ tq.q OR mu.name % :q)" in s
    assert ("DISTINCT ON" in s) == (groups and collapse)
    # The hits' own columns, and the headline's text, come from map_unit,
    # for the rows returned only.
    found, limit, units, headline = (
        sql.index("FROM unit_search mu"),
        sql.index("LIMIT :limit"),
        sql.index("JOIN map_unit mu ON mu.id ="),
        sql.index("ts_headline"),
    )
    assert found < limit < units < headline
    assert s.count("FROM map_unit") == 0 and s.count("JOIN map_unit mu") == 1
    assert set(re.findall(r"(?<!:):(\w+)", sql)) <= set(params)


def test_units_sql_record_filters_join_the_search_table():
    sql, _ = build_units_sql(
        UnitSearch(q="loess", max_thickness_m=3.0),
        TSQ,
        groups=True,
        records=True,
        search_table=True,
    )
    s = _norm(sql)
    assert (
        "FROM unit_search mu JOIN dataset d ON d.id = mu.dataset_id"
        " JOIN map_unit_extraction x ON x.map_unit_id = mu.id"
    ) in s


def test_unit_search_table_sql():
    """What publish_release.py runs to build a release's search table."""
    ddl = [_norm(x) for x in unit_search_table_sql("release_x", groups=True)]
    create, storage, insert = ddl[:3]
    assert create.startswith("CREATE TABLE release_x.unit_search AS SELECT mu.id,")
    assert create.endswith("WITH NO DATA")
    # In the row before any row is written, as migration 031 has it.
    assert storage == (
        "ALTER TABLE release_x.unit_search"
        " ALTER COLUMN description_tsv SET STORAGE MAIN"
    )
    assert insert.startswith("INSERT INTO release_x.unit_search SELECT mu.id,")
    for s in (create, insert):
        # The rows the search's own check keeps, from the release's tables.
        assert (
            "FROM release_x.map_unit mu LEFT JOIN release_x.unit_group_member gm" in s
        )
        assert "gm.group_id AS group_id" in s
        assert "mu.unit_code_norm IS NOT NULL" in s
        assert (
            "NOT EXISTS ( SELECT 1 FROM release_x.map_unit b"
            " WHERE b.dataset_id = mu.dataset_id"
            " AND b.unit_code_norm = mu.unit_code_norm"
            " AND (coalesce(octet_length(b.description), 0) = 0,"
        ) in s
    indexes = ddl[3:]
    assert "CREATE UNIQUE INDEX ON release_x.unit_search (id)" in indexes
    assert "CREATE INDEX ON release_x.unit_search (dataset_id)" in indexes
    assert (
        "CREATE INDEX ON release_x.unit_search USING gin (description_tsv)" in indexes
    )
    assert (
        "CREATE INDEX ON release_x.unit_search USING gin (name gin_trgm_ops)" in indexes
    )
    # Every column the search filters or ranks on while `mu` is this table.
    for col in (
        "name",
        "geomaterial",
        "geomaterial_std",
        "description_source",
        "extraction_confidence",
        "description_tsv",
        "unit_code_norm",
    ):
        assert f"mu.{col}" in create

    plain = _norm(unit_search_table_sql("release_x", groups=False)[0])
    assert "unit_group_member" not in plain and "NULL::integer AS group_id" in plain


def test_snippets_sql_uses_the_same_query():
    _, p1 = build_units_sql(UnitSearch(q="loess"), TSQ)
    s2, p2 = build_snippets_sql(TSQ, ["b", "a", "b"])
    assert "WITH tq AS NOT MATERIALIZED (SELECT CAST(:tsq AS tsquery) AS q)" in _norm(
        s2
    )
    assert p2["ids"] == ["a", "b"] and p2["hl_opts"] == p1["hl_opts"]
    assert p2["tsq"] == p1["tsq"] == TSQ
    assert set(re.findall(r"(?<!:):(\w+)", s2)) <= set(p2)


# --------------------------------------------------------------- snippet_html


def test_snippet_html_escapes_then_marks():
    raw = f"<b>Gray</b> {HL_START}loess{HL_STOP} & silt"
    assert snippet_html(raw) == "&lt;b&gt;Gray&lt;/b&gt; <mark>loess</mark> &amp; silt"


def test_snippet_html_none():
    assert snippet_html(None) is None


# ----------------------------------------------------------------- synonyms


def test_synonym_rules_cover_every_term():
    for i, group in enumerate(SYNONYM_GROUPS):
        for term in group:
            assert f"('{term}', 'syn {i}')" in SYNONYM_TOKEN_SQL
            assert f"('{term}', 'syn {i}')" in SYNONYM_GROUP_SQL
    assert SYNONYM_GROUP_SQL.endswith("GROUP BY g")


def test_synonym_terms_appear_once():
    terms = [t for g in SYNONYM_GROUPS for t in g]
    assert len(terms) == len(set(terms))


@pytest.mark.parametrize(
    "bad", ["it's", "Alluvium", "glacio-fluvial", "till ", "a;drop"]
)
def test_synonym_terms_must_be_plain_words(bad):
    # They are spliced into SQL text, so anything else is refused.
    with pytest.raises(ValueError):
        _synonym_rule_sql((("till", bad),))


# ------------------------------------------------------ match_feature_codes


def fc(raw, norm=None, components=(), n=1, col="MapUnit"):
    return FeatureCode(
        raw=raw,
        norm=norm or raw,
        components=tuple(components),
        n_features=n,
        unit_column=col,
    )


def _raws(groups):
    return {unit: sorted(c.raw for c in codes) for unit, codes in groups.items()}


def test_match_exact_and_queried():
    # 'Qal?' normalises to 'Qal' (unit_codes.parse_unit_code).
    got = match_feature_codes(["Qal", "Tb"], [fc("Qal"), fc("Qal?", "Qal"), fc("Tb")])
    assert _raws(got) == {"Qal": ["Qal", "Qal?"], "Tb": ["Tb"]}


def test_match_case_fold_only_when_unambiguous():
    units = ["Qal", "Tb", "TB"]
    got = match_feature_codes(units, [fc("QAL"), fc("tb"), fc("TB")])
    # QAL -> Qal (one unit folds to qal); tb is ambiguous; TB is exact.
    assert _raws(got) == {"Qal": ["QAL"], "TB": ["TB"]}


def test_match_composite_goes_to_every_named_unit():
    got = match_feature_codes(["Qal", "Tb"], [fc("Qal/Tb", components=["Qal", "Tb"])])
    assert _raws(got) == {"Qal": ["Qal/Tb"], "Tb": ["Qal/Tb"]}


def test_match_composite_exact_unit_wins():
    # The DMU describes the composite itself: its polygons are that unit's only.
    got = match_feature_codes(
        ["Qal", "Tb", "Qal/Tb"], [fc("Qal/Tb", components=["Qal", "Tb"])]
    )
    assert _raws(got) == {"Qal/Tb": ["Qal/Tb"]}


def test_match_composite_name_only_row_yields_to_described_parts():
    # UGS names-only datasets (#16): the GIS lists 'Qlgb/Qafo' with a name,
    # the booklet describes Qlgb. The label belongs to its parts first, as if
    # the composite row weren't there, and to the composite row too.
    units = ["Qlgb", "Qafo", "Qlgb/Qafo"]
    code = fc("Qlgb/Qafo", components=["Qlgb", "Qafo"])
    got = match_feature_codes(units, [code], described={"Qlgb"})
    assert _raws(got) == {
        "Qlgb": ["Qlgb/Qafo"],
        "Qafo": ["Qlgb/Qafo"],
        "Qlgb/Qafo": ["Qlgb/Qafo"],
    }
    # Labelled by the described part, even when it isn't named first.
    assert code_units(units, [code], described={"Qafo"}) == {
        "Qlgb/Qafo": ["Qafo", "Qlgb", "Qlgb/Qafo"]
    }
    # A described composite row, or no described part: the row alone.
    assert code_units(units, [code], described={"Qlgb/Qafo", "Qlgb"}) == {
        "Qlgb/Qafo": ["Qlgb/Qafo"]
    }
    assert code_units(units, [code], described=set()) == {"Qlgb/Qafo": ["Qlgb/Qafo"]}


def test_match_composite_without_row_labelled_by_described_part():
    code = fc("Qal/Tb", components=["Qal", "Tb"])
    assert code_units(["Qal", "Tb"], [code], described={"Tb"}) == {
        "Qal/Tb": ["Tb", "Qal"]
    }
    assert code_units(["Qal", "Tb"], [code]) == {"Qal/Tb": ["Qal", "Tb"]}


def test_match_described_never_moves_a_plain_code():
    # Tb has an exact match; TB being described doesn't take it over.
    got = code_units(["Tb", "TB"], [fc("Tb"), fc("tb")], described={"TB"})
    assert got == {"Tb": ["Tb"]}


def test_match_composite_parts_fold_and_dedupe():
    got = match_feature_codes(
        ["Qal"],
        [
            fc("QAL+qal", components=["QAL", "qal"]),
            fc("Xx/Yy", components=["Xx", "Yy"]),
        ],
    )
    assert _raws(got) == {"Qal": ["QAL+qal"]}
    assert len(got["Qal"]) == 1


def test_group_feature_codes_by_dataset():
    feature_rows = [
        {
            "dataset_id": "d1",
            "unit_code_raw": "Qal?",
            "unit_code_norm": "Qal",
            "components": [],
            "n_features": 3,
            "unit_column": "MapUnit",
        },
        {
            "dataset_id": "d1",
            "unit_code_raw": "Qal",
            "unit_code_norm": "Qal",
            "components": None,
            "n_features": 4,
            "unit_column": "MapUnit",
        },
        {
            "dataset_id": "d2",
            "unit_code_raw": "Tb",
            "unit_code_norm": "Tb",
            "components": [],
            "n_features": 1,
            "unit_column": "PTYPE",
        },
    ]
    unit_rows = [{"dataset_id": "d1", "unit_code_norm": "Qal"}]
    got = group_feature_codes(feature_rows, unit_rows)
    assert _raws(got["d1"]) == {"Qal": ["Qal", "Qal?"]}
    assert got["d2"] == {}  # codes recorded, but no map units to match
    assert "d3" not in got


# ----------------------------------------------------- locate_unit_features

CODES = {"d1": {"Qal": [fc("Qal", n=4), fc("Qal?", "Qal", n=3)]}, "d2": {}}


def test_locate_counts_matched_codes():
    assert locate_unit_features(
        CODES, "d1", "Qal", has_parquet=True, dataset_unit_column="MapUnit"
    ) == UnitFeatures("MapUnit", ("Qal", "Qal?"), 7)


def test_locate_unit_with_no_polygons():
    found = locate_unit_features(
        CODES, "d1", "Tb", has_parquet=True, dataset_unit_column="MapUnit"
    )
    assert found == UnitFeatures("MapUnit", (), 0)


def test_locate_without_parquet():
    assert (
        locate_unit_features(
            CODES, "d1", "Qal", has_parquet=False, dataset_unit_column="MapUnit"
        )
        is None
    )


def test_locate_falls_back_when_codes_not_recorded():
    # Ingested before feature_unit_codes and not refreshed: look for the
    # unit's own code, count unknown.
    assert locate_unit_features(
        CODES, "d9", "Qal", has_parquet=True, dataset_unit_column="GEOCODE"
    ) == UnitFeatures("GEOCODE", ("Qal",), None)
    assert (
        locate_unit_features(
            CODES, "d9", "Qal", has_parquet=True, dataset_unit_column=None
        )
        is None
    )


# ------------------------------------------------------------ features SQL


def test_json_path_quotes_odd_names():
    assert json_path("MapUnit") == '$."MapUnit"'
    assert json_path('MAP "UNIT"') == '$."MAP \\"UNIT\\""'


def test_features_sql_adds_float_form_of_integer_codes():
    _, params = build_features_sql("x.parquet", "PTYPE", ["12", "Qal", "-3"], None, 10)
    assert params[1] == ["-3", "-3.0", "12", "12.0", "Qal"]


def _duck_spatial():
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
    except Exception as e:  # offline
        pytest.skip(f"duckdb spatial unavailable: {e}")
    return con


def test_features_sql_filters_attrs_by_raw_codes(tmp_path):
    con = _duck_spatial()
    path = str(tmp_path / "part.parquet")
    near, far = (
        "POLYGON((0 0,1 0,1 1,0 1,0 0))",
        "POLYGON((10 10,11 10,11 11,10 11,10 10))",
    )
    rows = [
        ("poly", {"MapUnit": " Qal\t", "x": 1}, near),
        ("poly", {"MapUnit": "Qal?", "x": 2}, near),
        ("poly", {"MapUnit": "Qal", "x": 3}, far),
        ("poly", {"MapUnit": "Tb", "x": 4}, near),
        ("poly", {"Other": "Qal", "x": 5}, near),
        ("poly", {"MapUnit": "Qal/Tb", "x": 6}, near),
        ("poly", {"MapUnit": 12.0, "x": 7}, near),
        ("poly", {"MapUnit": "Qal\u00a0", "x": 8}, near),
    ]
    con.execute("CREATE TABLE f (source_layer VARCHAR, attrs VARCHAR, geom GEOMETRY)")
    for layer, attrs, wkt in rows:
        con.execute(
            "INSERT INTO f VALUES (?, ?, ST_GeomFromText(?))",
            [layer, json.dumps(attrs), wkt],
        )
    con.execute(f"COPY f TO '{path}' (FORMAT parquet)")

    def xs(codes, bbox=None, limit=100):
        sql, params = build_features_sql(path, "MapUnit", codes, bbox, limit)
        return sorted(
            json.loads(a)["x"] for _, a, _ in con.execute(sql, params).fetchall()
        )

    # The raw codes match_feature_codes gives unit Qal.
    assert xs(["Qal", "Qal?", "Qal/Tb"]) == [1, 2, 3, 6, 8]
    assert xs(["Qal", "Qal?", "Qal/Tb"], bbox=(-1, -1, 2, 2)) == [1, 2, 6, 8]
    assert xs(["Tb", "Qal/Tb"]) == [4, 6]
    assert xs(["12"]) == [7]  # stored as JSON 12.0, recorded as code '12'
    assert len(xs(["Qal"], limit=1)) == 1


# ---------------------------------------------- code -> unit, for labelling


def test_code_units_turns_the_match_around():
    got = code_units(
        ["Qal", "Tb", "TB"],
        [
            fc("Qal?", "Qal"),
            fc("QAL"),
            fc("tb"),
            fc("Tb/Qal", components=["Tb", "Qal"]),
            fc("Zz"),
        ],
    )
    # A composite names its units in label order; ambiguous and unknown codes are left out.
    assert got == {"Qal?": ["Qal"], "QAL": ["Qal"], "Tb/Qal": ["Tb", "Qal"]}


def test_group_code_units_and_fallback():
    feature_rows = [
        {
            "dataset_id": "d1",
            "unit_code_raw": "Qal?",
            "unit_code_norm": "Qal",
            "components": None,
            "n_features": 3,
            "unit_column": "MapUnit",
        }
    ]
    unit_rows = [
        {"dataset_id": "d1", "unit_code_norm": "Qal"},
        {"dataset_id": "d2", "unit_code_norm": "Tb"},
    ]
    by = group_code_units(feature_rows, unit_rows)
    assert by == {"d1": {"Qal?": ["Qal"]}}
    assert units_of_code(by, "d1", "Qal?", {"Qal"}) == ["Qal"]
    assert units_of_code(by, "d1", "Qal", {"Qal"}) == []  # recorded codes are complete
    # d2's feature codes aren't recorded: a code names the unit with that code.
    assert units_of_code(by, "d2", "Tb", {"Tb"}) == ["Tb"]
    assert units_of_code(by, "d2", "Tx", {"Tb"}) == []
    assert units_of_code(by, "d2", None, {"Tb"}) == []


def test_group_codes_read_described_from_unit_rows():
    feature_rows = [
        {
            "dataset_id": "d1",
            "unit_code_raw": "Qlgb/Qafo",
            "unit_code_norm": "Qlgb/Qafo",
            "components": ["Qlgb", "Qafo"],
            "n_features": 5,
            "unit_column": "UnitSymbol",
        }
    ]
    unit_rows = [
        {"dataset_id": "d1", "unit_code_norm": "Qlgb/Qafo", "described": False},
        {"dataset_id": "d1", "unit_code_norm": "Qlgb", "described": True},
        {"dataset_id": "d1", "unit_code_norm": "Qafo", "described": False},
    ]
    by = group_code_units(feature_rows, unit_rows)
    assert by == {"d1": {"Qlgb/Qafo": ["Qlgb", "Qafo", "Qlgb/Qafo"]}}
    got = group_feature_codes(feature_rows, unit_rows)["d1"]
    assert {u: [c.raw for c in cs] for u, cs in got.items()} == {
        "Qlgb": ["Qlgb/Qafo"],
        "Qafo": ["Qlgb/Qafo"],
        "Qlgb/Qafo": ["Qlgb/Qafo"],
    }
