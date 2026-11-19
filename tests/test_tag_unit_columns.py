"""tag_unit_columns: candidate tiers, value checks and the tie-break (#114).

The layer shapes below are taken from the 504 datasets that had no unit
column after the 2026-11-18 ingest.
"""

import pytest
from sqlalchemy import create_engine, text

import tag_unit_columns as t


def _stats(**cols):
    """Column stats for a layer given as column -> list of per-feature values."""
    n = max(len(v) for v in cols.values())
    attrs = [{k: (v[i] if i < len(v) else None) for k, v in cols.items()} for i in range(n)]
    return t.column_stats(attrs)


def _rep(*values, times=3):
    """Each value on ``times`` features."""
    return [v for v in values for _ in range(times)]


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value,expected", [
    ("Qal", True), ("TRc", True), ("Qap1nc3", True), ("c(s)", True), ("pr/bct", True),
    ("$al", True), ("!Pc", True), ("water", True),
    ("462", False), ("12", False),                      # fill-pattern ids
    ("Silty Alluvium", False), ("Qal, Alluvium", False),  # names
    ("Mixed alluvium and colluvium", False), ("Qsw/[Qlp]/[Ql]/Qt", False),
])
def test_looks_like_code(value, expected):
    assert t.looks_like_code(value) is expected


def test_column_stats_counts_values_like_feature_unit_codes():
    s = t.column_stats([
        '{"PTYPE": 12.0, "Unit": "Qal"}', {"PTYPE": 12, "Unit": " Qal "},
        {"PTYPE": None, "Unit": "<Null>"}, "not json", {"PTYPE": 7, "Unit": ""},
    ])
    assert s["PTYPE"].rows == 4
    assert s["PTYPE"].counts == {"12": 2, "7": 1}
    assert s["Unit"].counts == {"Qal": 2}          # placeholders and blanks left out
    assert s["Unit"].code_share == 1.0 and s["PTYPE"].code_share == 0.0


# ---------------------------------------------------------------------------
# Candidates and tiers
# ---------------------------------------------------------------------------

def test_every_crosswalk_column_has_a_tier():
    assert t.CROSSWALK_COLUMNS <= set(t.COLUMN_RANK)


def test_tier_order():
    rank = lambda c: t.COLUMN_RANK[c][0]
    assert rank("mapunit") < rank("unitsymbol") == rank("symbol") < rank("unit") < rank("unitname")
    assert rank("label") == rank("formation") == t.UNIT_TIER


@pytest.mark.parametrize("col", ["GUAbbrev", "MBMG_CODE", "MGSCODE", "GCM_CODE", "FMT", "FMTNEW",
                                 "MAPUNITS", "GEOCODE", "PLABL", "LABL", "LABEL", "FORMATION",
                                 "unit_label", "GEO_UNIT", "GEOABB", "G_Sym", "MUAbbv",
                                 "SURFGEOL", "surf_geol"])
def test_publisher_columns_are_candidates(col):
    assert t._match_candidates([col, "Shape_Area", "OBJECTID"]) == [col]


def test_candidates_sorted_best_first():
    assert t._match_candidates(["UnitName", "Unit", "Symbol", "MapUnit"]) == \
        ["MapUnit", "Symbol", "Unit", "UnitName"]


# ---------------------------------------------------------------------------
# Choosing
# ---------------------------------------------------------------------------

def _choose(**cols):
    return t.choose_unit_column(_stats(**cols))


def test_symbol_beats_name_utah_dm():
    ch = _choose(UNITNAME=_rep("Mixed alluvium and colluvium", "Talus deposits", "Bishop Conglomerate"),
                 UNITSYMBOL=_rep("Qac", "Qmt", "Tb"))
    assert (ch.outcome, ch.column) == ("auto", "UNITSYMBOL")
    assert ch.candidates == ["UNITSYMBOL", "UNITNAME"]


def test_map_unit_beats_unit_holding_code_and_name():
    # Geological Survey of Alabama: Unit = 'Qal, Alluvium'
    ch = _choose(MapUnit=_rep("Qal", "Mp", "Mm"),
                 Unit=_rep("Qal, Alluvium", "Mp, Pennington Formation", "Mm, Monteagle Limestone"))
    assert ch.column == "MapUnit"


def test_numeric_symbol_is_a_fill_pattern_not_a_unit():
    # USGS: SYMBOL holds fill-pattern ids, UNIT the codes, UNIT_CODE a number
    ch = _choose(SYMBOL=_rep("102", "108", "39"), UNIT=_rep("Qfo", "Qau", "Qay"),
                 UNIT_CODE=_rep("1", "4", "8"))
    assert (ch.outcome, ch.column) == ("auto", "UNIT")


def test_symbol_beats_geology_names_with_equal_counts():
    # Nebraska CSD: 'Geology' names and 'Map_Unit' codes for the same units
    ch = _choose(Geology=_rep("slopewash", "loess", "till"), Map_Unit=_rep("Qsw", "Ql1", "Qt"))
    assert ch.column == "Map_Unit"


def test_rival_with_more_codes_leaves_it_for_review():
    ch = _choose(MapUnit=_rep("Qvo", "Qvy", "QTpu"), Symbol=_rep("Qvo", "Qvy", "QTpu", "Qva"))
    assert ch.outcome == "ambiguous" and ch.column is None
    assert "Symbol has more distinct codes than MapUnit (4 > 3)" == ch.reason


def test_identical_columns_take_the_first_listed():
    codes = _rep("Qyas2", "Qoaps", "Kgdpb")
    assert _choose(PLABL=codes, LABL=codes).column == "LABL"
    assert _choose(POLYCODE=codes, MBMG_CODE=codes).column == "MBMG_CODE"


def test_publisher_code_columns_auto_tag():
    assert _choose(GUAbbrev=_rep("e", "c(s)", "pr/bct"), GULabel=_rep("e", "c", "pr")).column == "GUAbbrev"
    assert _choose(FMT=_rep("Qc", "Qsw", "Kmu"), DESCRIPTIO=_rep("a", "b", "c")).column == "FMT"
    # USGS geo_net_polygon: MAPUNITS names, GEOCODE codes
    assert _choose(MAPUNITS=_rep("ALLUVIUM", "EOLIAN SHEET SAND", "LOESS"),
                   GEOCODE=_rep("al", "es", "Lake")).column == "GEOCODE"


def test_indiana_aquifer_systems_are_named_not_coded():
    # UNC_AQSYS_<County>_CO_IN: NUM is a number, AQ_SYSTEM the system the text PDF describes
    ch = _choose(NUM=_rep("10", "11", "0"),
                 AQ_SYSTEM=_rep("Bluffton Till", "Bluffton Till Subsystem", "Till Veneer"))
    assert (ch.outcome, ch.column) == ("auto", "AQ_SYSTEM")


def test_label_only_when_codes_repeat():
    assert _choose(LABEL=_rep("Qss", "af", "Qlp")).column == "LABEL"
    unique = _choose(LABEL=["Qss", "af", "Qlp", "Qti", "R", "Qsw"])
    assert unique.outcome == "rejected" and "don't repeat" in unique.reason
    names = _choose(FORMATION=_rep("Bedrock near surface", "Alluvium undivided"))
    assert names.outcome == "rejected" and "not unit codes" in names.reason


def test_formation_codes_qualify():
    # USGS hugeol_poly: FORMATION holds the codes, NAME the names
    assert _choose(FORMATION=_rep("bedrock", "c", "st", "al1"),
                   NAME=_rep("BEDROCK, NEAR SURFACE", "COLLUVIUM", "SILT", "ALLUVIUM")).column == "FORMATION"


@pytest.mark.parametrize("cols,why", [
    ({"SYMBOL": ["0"] * 20, "UNIT_CODE": [None] * 20}, "one value"),           # MGS sgnt
    ({"map_unit": ["SM, SW, SP", "SP-SM"] + [None] * 30}, "filled for 2/32"),  # DGGS deposit_polygons
    ({"MAP_SYM": [], "Symbol": _rep("1", "45", "2")}, "not unit codes"),        # MD structure points
])
def test_rejected(cols, why):
    ch = _choose(**{k: v for k, v in cols.items() if v})
    assert ch.outcome == "rejected" and why in ch.reason


def test_no_candidate():
    ch = _choose(ID=[1, 2, 3], SHAPE_Area=[1.0, 2.0, 3.0])
    assert (ch.outcome, ch.candidates) == ("none", [])


# ---------------------------------------------------------------------------
# Reports and main()
# ---------------------------------------------------------------------------

def test_format_summary():
    results = [
        ({"id": "a", "publisher": "UGS", "keys": ["UNITSYMBOL"]}, t.Choice("auto", "UNITSYMBOL", ["UNITSYMBOL"])),
        ({"id": "b", "publisher": "UGS", "keys": ["UNITSYMBOL"]}, t.Choice("auto", "UNITSYMBOL", ["UNITSYMBOL"])),
        ({"id": "c", "publisher": "OGS", "keys": ["ID", "SHAPE_Area"]}, t.Choice("none")),
        ({"id": "d", "publisher": "IDNR", "keys": ["TWP", "RNG", "OBJECTID"]}, t.Choice("none")),
        ({"id": "e", "publisher": "USGS"}, t.Choice("ambiguous", None, ["MapUnit", "Symbol"])),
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
        c.execute(text("CREATE TABLE dataset (id TEXT, s3_feature_key TEXT, title TEXT, publisher TEXT,"
                       " status TEXT, unit_column TEXT)"))
        c.execute(text("INSERT INTO dataset VALUES"
                       " ('a', 'features/a.parquet', 'A', 'UGS', 'ingested', NULL),"
                       " ('b', 'features/b.parquet', 'B', 'OGS', 'ingested', NULL),"
                       " ('c', 'features/c.parquet', 'C', 'USGS', 'ingested', NULL)"))
    monkeypatch.setenv("CONNECTION_STRING", url)
    monkeypatch.setenv("BUCKET_NAME", "bucket")
    monkeypatch.setattr(t, "configure_s3", lambda con, **kw: None)
    layers = {
        "a": _stats(UNITNAME=_rep("Talus deposits", "Bishop Conglomerate"), UNITSYMBOL=_rep("Qmt", "Tb")),
        "b": _stats(ID=[1, 2, 3]),
        "c": _stats(MapUnit=_rep("Qvo", "Qvy"), Symbol=_rep("Qvo", "Qvy", "Qva")),
    }
    monkeypatch.setattr(t, "_column_stats", lambda con, url: layers[url.split("/")[-1][0]])
    tagged = []
    monkeypatch.setattr(t, "_set_unit_column",
                        lambda engine, con, url, did, col: tagged.append((did, col)))
    return engine, tagged


def test_auto_pass_tags_only_clear_winners(catalog, tmp_path, capsys):
    engine, tagged = catalog
    t.main(["--csv", str(tmp_path / "out.csv")])
    assert tagged == [("a", "UNITSYMBOL")]
    out = capsys.readouterr().out
    assert "datasets: 3" in out
    rows = (tmp_path / "out.csv").read_text().splitlines()
    assert rows[0] == "dataset_id,publisher,title,outcome,column,candidates,reason"
    assert any(r.startswith("c,USGS,C,ambiguous,,MapUnit Symbol,") for r in rows)


def test_dry_run_writes_nothing(catalog, capsys):
    engine, tagged = catalog
    t.main(["--dry-run"])
    assert tagged == []
    assert "  auto           1" in capsys.readouterr().out


def test_dataset_filter(catalog):
    engine, tagged = catalog
    t.main(["--dataset", "b", "--dataset", "c"])
    assert tagged == []


def test_dry_run_and_review_are_exclusive(catalog):
    with pytest.raises(SystemExit):
        t.main(["--dry-run", "--review"])
