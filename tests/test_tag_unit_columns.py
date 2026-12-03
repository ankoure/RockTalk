"""tag_unit_columns: candidate tiers, value checks and the tie-break (#114).

The layer shapes below are taken from the 504 datasets that had no unit
column after the 2026-11-18 ingest.
"""

import pytest
from sqlalchemy import create_engine, text

from ingest import tag_unit_columns as t


def _stats(**cols):
    """Column stats for a layer given as column -> list of per-feature values."""
    n = max(len(v) for v in cols.values())
    attrs = [
        {k: (v[i] if i < len(v) else None) for k, v in cols.items()} for i in range(n)
    ]
    return t.column_stats(attrs)


def _rep(*values, times=3):
    """Each value on ``times`` features."""
    return [v for v in values for _ in range(times)]


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value,expected",
    [
        ("Qal", True),
        ("TRc", True),
        ("Qap1nc3", True),
        ("c(s)", True),
        ("pr/bct", True),
        ("$al", True),
        ("!Pc", True),
        ("water", True),
        ("462", False),
        ("12", False),  # fill-pattern ids
        ("Silty Alluvium", False),
        ("Qal, Alluvium", False),  # names
        ("Mixed alluvium and colluvium", False),
        ("Qsw/[Qlp]/[Ql]/Qt", False),
    ],
)
def test_looks_like_code(value, expected):
    assert t.looks_like_code(value) is expected


def test_column_stats_counts_values_like_feature_unit_codes():
    s = t.column_stats(
        [
            '{"PTYPE": 12.0, "Unit": "Qal"}',
            {"PTYPE": 12, "Unit": " Qal "},
            {"PTYPE": None, "Unit": "<Null>"},
            "not json",
            {"PTYPE": 7, "Unit": ""},
        ]
    )
    assert s["PTYPE"].rows == 4
    assert s["PTYPE"].counts == {"12": 2, "7": 1}
    assert s["Unit"].counts == {"Qal": 2}  # placeholders and blanks left out
    assert s["Unit"].code_share == 1.0 and s["PTYPE"].code_share == 0.0


# ---------------------------------------------------------------------------
# Candidates and tiers
# ---------------------------------------------------------------------------


def test_every_crosswalk_column_has_a_tier():
    assert t.CROSSWALK_COLUMNS <= set(t.COLUMN_RANK)


def test_tier_order():
    def rank(c):
        return t.COLUMN_RANK[c][0]

    assert (
        rank("mapunit")
        < rank("unitsymbol")
        == rank("symbol")
        < rank("unit")
        < rank("unitname")
    )
    assert rank("label") == rank("formation") == t.UNIT_TIER


@pytest.mark.parametrize(
    "col",
    [
        "GUAbbrev",
        "MBMG_CODE",
        "MGSCODE",
        "GCM_CODE",
        "FMT",
        "FMTNEW",
        "MAPUNITS",
        "GEOCODE",
        "PLABL",
        "LABL",
        "LABEL",
        "FORMATION",
        "unit_label",
        "GEO_UNIT",
        "GEOABB",
        "G_Sym",
        "MUAbbv",
        "SURFGEOL",
        "surf_geol",
        "Form_Symbo",
        "UGS_SYM",
        "MAP_UNIT_24K",
        "MAP_UNIT_100K",
        "MAP_UNIT_INT",
        "PTYPE24K",
        "UNIT_ABBREV",
        "MapUnitLabel",
        "GEOUNIT",
        "MapLabel",
        "map_label",
        "CADTEXT",
        "DESCRIPTIO",
        "Descripton",
        "ULABEL",
        "QGEOCODE",
        "AQ_SYSTEMS",
        "AQ_SYTEMS",
        "AQUIFER_SY",
    ],
)
def test_publisher_columns_are_candidates(col):
    assert t._match_candidates([col, "Shape_Area", "OBJECTID"]) == [col]


def test_candidates_sorted_best_first():
    assert t._match_candidates(["UnitName", "Unit", "Symbol", "MapUnit"]) == [
        "MapUnit",
        "Symbol",
        "Unit",
        "UnitName",
    ]


# ---------------------------------------------------------------------------
# Choosing
# ---------------------------------------------------------------------------


def _choose(**cols):
    return t.choose_unit_column(_stats(**cols))


def test_symbol_beats_name_utah_dm():
    ch = _choose(
        UNITNAME=_rep(
            "Mixed alluvium and colluvium", "Talus deposits", "Bishop Conglomerate"
        ),
        UNITSYMBOL=_rep("Qac", "Qmt", "Tb"),
    )
    assert (ch.outcome, ch.column) == ("auto", "UNITSYMBOL")
    assert ch.candidates == ["UNITSYMBOL", "UNITNAME"]


def test_map_unit_beats_unit_holding_code_and_name():
    # Geological Survey of Alabama: Unit = 'Qal, Alluvium'
    ch = _choose(
        MapUnit=_rep("Qal", "Mp", "Mm"),
        Unit=_rep(
            "Qal, Alluvium", "Mp, Pennington Formation", "Mm, Monteagle Limestone"
        ),
    )
    assert ch.column == "MapUnit"


def test_numeric_symbol_is_a_fill_pattern_not_a_unit():
    # USGS: SYMBOL holds fill-pattern ids, UNIT the codes, UNIT_CODE a number
    ch = _choose(
        SYMBOL=_rep("102", "108", "39"),
        UNIT=_rep("Qfo", "Qau", "Qay"),
        UNIT_CODE=_rep("1", "4", "8"),
    )
    assert (ch.outcome, ch.column) == ("auto", "UNIT")


def test_symbol_beats_geology_names_with_equal_counts():
    # Nebraska CSD: 'Geology' names and 'Map_Unit' codes for the same units
    ch = _choose(
        Geology=_rep("slopewash", "loess", "till"), Map_Unit=_rep("Qsw", "Ql1", "Qt")
    )
    assert ch.column == "Map_Unit"


def test_rival_with_more_codes_leaves_it_for_review():
    ch = _choose(
        MapUnit=_rep("Qvo", "Qvy", "QTpu"), Symbol=_rep("Qvo", "Qvy", "QTpu", "Qva")
    )
    assert ch.outcome == "ambiguous" and ch.column is None
    assert "Symbol has more distinct codes than MapUnit (4 > 3)" == ch.reason


def test_identical_columns_take_the_first_listed():
    codes = _rep("Qyas2", "Qoaps", "Kgdpb")
    assert _choose(PLABL=codes, LABL=codes).column == "LABL"
    assert _choose(POLYCODE=codes, MBMG_CODE=codes).column == "MBMG_CODE"


def test_publisher_code_columns_auto_tag():
    assert (
        _choose(
            GUAbbrev=_rep("e", "c(s)", "pr/bct"), GULabel=_rep("e", "c", "pr")
        ).column
        == "GUAbbrev"
    )
    assert (
        _choose(FMT=_rep("Qc", "Qsw", "Kmu"), DESCRIPTIO=_rep("a", "b", "c")).column
        == "FMT"
    )
    # USGS geo_net_polygon: MAPUNITS names, GEOCODE codes
    assert (
        _choose(
            MAPUNITS=_rep("ALLUVIUM", "EOLIAN SHEET SAND", "LOESS"),
            GEOCODE=_rep("al", "es", "Lake"),
        ).column
        == "GEOCODE"
    )


def test_indiana_aquifer_systems_are_named_not_coded():
    # UNC_AQSYS_<County>_CO_IN: NUM is a number, AQ_SYSTEM the system the text PDF describes
    ch = _choose(
        NUM=_rep("10", "11", "0"),
        AQ_SYSTEM=_rep("Bluffton Till", "Bluffton Till Subsystem", "Till Veneer"),
    )
    assert (ch.outcome, ch.column) == ("auto", "AQ_SYSTEM")


def test_label_only_when_codes_repeat():
    assert _choose(LABEL=_rep("Qss", "af", "Qlp")).column == "LABEL"
    unique = _choose(LABEL=["Qss", "af", "Qlp", "Qti", "R", "Qsw"])
    assert unique.outcome == "rejected" and "don't repeat" in unique.reason
    names = _choose(FORMATION=_rep("Bedrock near surface", "Alluvium undivided"))
    assert names.outcome == "rejected" and "not unit codes" in names.reason


def test_formation_codes_qualify():
    # USGS hugeol_poly: FORMATION holds the codes, NAME the names
    assert (
        _choose(
            FORMATION=_rep("bedrock", "c", "st", "al1"),
            NAME=_rep("BEDROCK, NEAR SURFACE", "COLLUVIUM", "SILT", "ALLUVIUM"),
        ).column
        == "FORMATION"
    )


@pytest.mark.parametrize(
    "cols,why",
    [
        ({"SYMBOL": ["0"] * 20, "UNIT_CODE": [None] * 20}, "one value"),  # MGS sgnt
        (
            {"map_unit": ["SM, SW, SP", "SP-SM"] + [None] * 30},
            "filled for 2/32",
        ),  # DGGS deposit_polygons
        (
            {"MAP_SYM": [], "Symbol": _rep("1", "45", "2")},
            "not unit codes",
        ),  # MD structure points
    ],
)
def test_rejected(cols, why):
    ch = _choose(**{k: v for k, v in cols.items() if v})
    assert ch.outcome == "rejected" and why in ch.reason


def test_new_publisher_columns_auto_tag():
    # Washington DNR: MAP_UNIT_100K holds the codes, MAP_UNIT_100K_SYMBOL the names
    ch = _choose(
        MAP_UNIT_100K=_rep("Qls", "Qa", "wtr"),
        MAP_UNIT_100K_LABEL=_rep("Qls", "Qa", "wtr"),
        MAP_UNIT_100K_SYMBOL=_rep(
            "Quaternary alluvium", "Water", "Tertiary sedimentary rocks"
        ),
    )
    assert (ch.outcome, ch.column) == ("auto", "MAP_UNIT_100K")
    # Colorado GS: GEOL_CL2_ is a record number, DESCRIPTIO / CADTEXT hold the codes
    assert (
        _choose(GEOL_CL2_=list(range(9)), DESCRIPTIO=_rep("Qta", "Xmg", "PPm")).column
        == "DESCRIPTIO"
    )
    assert (
        _choose(GEOL2CL_=list(range(9)), CADTEXT=_rep("Qls", "Kp", "Qg1")).column
        == "CADTEXT"
    )
    # SDGS shapefile: grid_code is a number
    assert (
        _choose(
            grid_code=_rep("4", "1", "3"), Form_Symbo=_rep("To", "Qe", "Qal")
        ).column
        == "Form_Symbo"
    )


def test_map_label_beats_formation_names():
    # MGS Aitkin / Wadena: Formation holds one-word names that pass as codes
    ch = _choose(
        Formation=_rep("Aitkin", "Cromwell", "Independence"),
        MapLabel=_rep("als", "cmo", "ano", "ant"),
        Map_label=_rep("als", "cmo", "ano", "ant"),
    )
    assert (ch.outcome, ch.column) == ("auto", "MapLabel")


def test_description_column_holding_text_is_rejected():
    ch = _choose(DESCRIPTIO=_rep("Alluvium and colluvium", "Glacial till, undivided"))
    assert ch.outcome == "rejected" and "not unit codes" in ch.reason


def test_no_candidate():
    ch = _choose(ID=[1, 2, 3], SHAPE_Area=[1.0, 2.0, 3.0])
    assert (ch.outcome, ch.candidates) == ("none", [])


# ---------------------------------------------------------------------------
# Documented codes (map_unit rows)
# ---------------------------------------------------------------------------


def _doc(*codes):
    return t.DocCodes(frozenset(codes), frozenset(c.lower() for c in codes))


def test_documented_column_wins_whatever_its_name():
    # USGS Alligator Ridge: the codes are in NAME; the PDF DMU documents them
    ch = t.choose_unit_column(
        _stats(
            GEOLOGY__1=_rep("0", "231", "246"),
            TYPE=_rep("map unit", "breccia zones"),
            NAME=_rep("Qa", "Qao", "Mj", "Tv"),
        ),
        _doc("Qa", "Qao", "Mj", "Dg", "Ely"),
    )
    assert (ch.outcome, ch.column) == ("auto", "NAME")
    assert ch.reason == "NAME: 3 of its 4 codes have map_unit rows"


def test_documented_codes_settle_a_tie():
    # USGS Glasgow: MAPUNIT holds names, UNIT the codes the PDF documents
    stats = _stats(
        MAPUNIT=_rep("LOAMY TILL", "SHEETWASH ALLUVIUM", "BEDROCK"),
        UNIT=_rep("tks", "tlx", "al", "R"),
    )
    assert t.choose_unit_column(stats).outcome == "ambiguous"
    ch = t.choose_unit_column(stats, _doc("tks", "tlx", "al", "caa"))
    assert (ch.outcome, ch.column) == ("auto", "UNIT")


def test_documented_tie_keeps_a_candidate_under_the_share():
    # MGS Redwood: MAPLABEL has one undocumented code more than MapLabel_1
    ch = t.choose_unit_column(
        _stats(
            MAPLABEL=_rep("Qa", "Qb", "Qc", "X1", "X2"),
            MapLabel_1=_rep("Qa", "Qb", "Qc", "X1"),
        ),
        _doc("Qa", "Qb", "Qc"),
    )
    assert (ch.outcome, ch.column) == ("auto", "MAPLABEL")
    # ... and wins with more documented codes than the key that passed the share
    ch = t.choose_unit_column(
        _stats(
            MAPLABEL=_rep("Qa", "Qb", "Qc", "Qd", "X1", "X2", "X3", "X4", "X5"),
            OTHER=_rep("Qa", "Qb", "Qc", times=9),
        ),
        _doc("Qa", "Qb", "Qc", "Qd"),
    )
    assert ch.column == "MAPLABEL" and ch.candidates == ["MAPLABEL", "OTHER"]


def test_documented_codes_match_folded():
    ch = t.choose_unit_column(
        _stats(GEO=_rep("QAL", "QTG", "AF")), _doc("Qal", "QTg", "af")
    )
    assert ch.column == "GEO"


def test_documented_tie_prefers_a_candidate_column():
    # USGS Sanders: PTYPE24K and the font-encoded GEOFNT24K match the same codes
    codes = _rep("Qa2", "Qg1", "Qa3")
    ch = t.choose_unit_column(
        _stats(GEOFNT24K=codes, PTYPE24K=codes), _doc("Qa2", "Qg1", "Qa3")
    )
    assert ch.column == "PTYPE24K"
    tie = t.choose_unit_column(
        _stats(A_CODE=codes, B_CODE=codes), _doc("Qa2", "Qg1", "Qa3")
    )
    assert tie.outcome == "ambiguous" and tie.candidates == ["A_CODE", "B_CODE"]


@pytest.mark.parametrize(
    "cols,doc",
    [
        # too few documented codes
        ({"GEO": _rep("Qa", "Ql", "x1", "x2")}, ("Qa", "Ql")),
        # under half of the column's codes are documented
        ({"GEO": _rep("Qa", "Ql", "Qt", "x1", "x2", "x3", "x4")}, ("Qa", "Ql", "Qt")),
        # numbers never count: an FGDC domain 1..6 against a county number
        ({"COUNTY": _rep("1", "2", "3", "4")}, ("1", "2", "3", "4")),
        # sparse key
        ({"NOTE": ["Qa", "Ql", "Qt"] + [None] * 10}, ("Qa", "Ql", "Qt")),
    ],
)
def test_weak_documented_matches_fall_back_to_tiers(cols, doc):
    ch = t.choose_unit_column(_stats(**cols), _doc(*doc))
    assert ch.outcome == "none"


def test_documented_codes_none_matching_uses_tiers():
    ch = t.choose_unit_column(
        _stats(UNITSYMBOL=_rep("Qmt", "Tb")), _doc("Allownulls", "Datatype")
    )
    assert (ch.outcome, ch.column) == ("auto", "UNITSYMBOL")


# ---------------------------------------------------------------------------
# Reports and main()
# ---------------------------------------------------------------------------


def test_format_summary():
    results = [
        (
            {"id": "a", "publisher": "UGS", "keys": ["UNITSYMBOL"]},
            t.Choice("auto", "UNITSYMBOL", ["UNITSYMBOL"]),
        ),
        (
            {"id": "b", "publisher": "UGS", "keys": ["UNITSYMBOL"]},
            t.Choice("auto", "UNITSYMBOL", ["UNITSYMBOL"]),
        ),
        (
            {"id": "c", "publisher": "OGS", "keys": ["ID", "SHAPE_Area"]},
            t.Choice("none"),
        ),
        (
            {"id": "d", "publisher": "IDNR", "keys": ["TWP", "RNG", "OBJECTID"]},
            t.Choice("none"),
        ),
        (
            {"id": "e", "publisher": "USGS"},
            t.Choice("ambiguous", None, ["MapUnit", "Symbol"]),
        ),
    ]
    out = t.format_summary(results)
    assert "datasets: 5" in out
    assert "  auto           2" in out and "  none           2" in out
    assert "UNITSYMBOL                   2" in out
    assert "MapUnit + Symbol" in out
    keys = out.split("no candidate column:")[-1]
    assert "TWP" in keys and "RNG" in keys
    assert "SHAPE_Area" not in keys and "OBJECTID" not in keys and " ID " not in keys


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'cat.db'}"
    engine = create_engine(url)
    with engine.begin() as c:
        c.execute(
            text(
                "CREATE TABLE dataset (id TEXT, s3_feature_key TEXT, title TEXT, publisher TEXT,"
                " status TEXT, unit_column TEXT)"
            )
        )
        c.execute(
            text(
                "INSERT INTO dataset VALUES"
                " ('a', 'features/a.parquet', 'A', 'UGS', 'ingested', NULL),"
                " ('b', 'features/b.parquet', 'B', 'OGS', 'ingested', NULL),"
                " ('c', 'features/c.parquet', 'C', 'USGS', 'ingested', NULL),"
                " ('d', 'features/d.parquet', 'D', 'USGS', 'ingested', NULL),"
                " ('e', 'features/e.parquet', 'E', 'MGS', 'ingested', NULL)"
            )
        )
        c.execute(
            text(
                "CREATE TABLE map_unit (dataset_id TEXT, unit_code_norm TEXT, unit_code_fold TEXT,"
                " description_source TEXT)"
            )
        )
        c.execute(
            text(
                "INSERT INTO map_unit VALUES ('d', 'Qa', 'qa', 'pdf_text'), ('d', 'Qao', 'qao', 'pdf_ocr'),"
                " ('d', 'Mj', 'mj', 'pdf_text'), ('c', 'Qx', 'qx', 'pdf_text'),"
                # an ingester lookup table describing another column: not evidence
                " ('e', 'silt', 'silt', 'lookup_table'), ('e', 'sand', 'sand', 'lookup_table'),"
                " ('e', 'gravel', 'gravel', 'lookup_table')"
            )
        )
    monkeypatch.setenv("CONNECTION_STRING", url)
    monkeypatch.setenv("BUCKET_NAME", "bucket")
    # No S3: each parquet's "local copy" is its key; _column_stats is faked below.
    monkeypatch.setattr(t, "_local_parquet", lambda bucket, key, workdir: key)
    layers = {
        "a": _stats(
            UNITNAME=_rep("Talus deposits", "Bishop Conglomerate"),
            UNITSYMBOL=_rep("Qmt", "Tb"),
        ),
        "b": _stats(ID=[1, 2, 3]),
        "c": _stats(MapUnit=_rep("Qvo", "Qvy"), Symbol=_rep("Qvo", "Qvy", "Qva")),
        "d": _stats(GEOLOGY_=list(range(9)), NAME=_rep("Qa", "Qao", "Mj")),
        "e": _stats(
            Textural_m=_rep("silt", "sand", "gravel"), MAPLABEL=_rep("Qc", "Qat", "Qt")
        ),
    }
    monkeypatch.setattr(
        t, "_column_stats", lambda con, url: layers[url.split("/")[-1][0]]
    )
    tagged = []
    monkeypatch.setattr(
        t,
        "_set_unit_column",
        lambda engine, con, url, did, col: tagged.append((did, col)),
    )
    return engine, tagged


def test_auto_pass_tags_only_clear_winners(catalog, tmp_path, capsys):
    engine, tagged = catalog
    t.main(["--csv", str(tmp_path / "out.csv")])
    assert sorted(tagged) == [("a", "UNITSYMBOL"), ("d", "NAME"), ("e", "MAPLABEL")]
    out = capsys.readouterr().out
    assert "datasets: 5" in out
    rows = (tmp_path / "out.csv").read_text().splitlines()
    assert rows[0] == "dataset_id,publisher,title,outcome,column,candidates,reason"
    assert any(r.startswith("c,USGS,C,ambiguous,,MapUnit Symbol,") for r in rows)


def test_dry_run_writes_nothing(catalog, capsys):
    engine, tagged = catalog
    t.main(["--dry-run"])
    assert tagged == []
    assert "  auto           3" in capsys.readouterr().out


def test_dataset_filter(catalog):
    engine, tagged = catalog
    t.main(["--dataset", "b", "--dataset", "c"])
    assert tagged == []


def test_dry_run_and_review_are_exclusive(catalog):
    with pytest.raises(SystemExit):
        t.main(["--dry-run", "--review"])
