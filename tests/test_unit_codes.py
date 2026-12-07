"""Unit-code normaliser and join coverage (#7)."""

import json
import os
from pathlib import Path

import pandas as pd
import pytest

from ingest import detect_schema as ds
from ingest import ingest_features as ing
from ingest import read_dmu
from ingest import tag_unit_columns
from units import unit_coverage as cov
from units.unit_codes import (
    GEOAGE_FONT_MAP,
    fold_unit_code,
    normalize_unit_code,
    parse_unit_code,
    unit_value,
)


# ---------------------------------------------------------------------------
# Normaliser
# ---------------------------------------------------------------------------


def test_queried():
    u = parse_unit_code("Qal?")
    assert (u.norm, u.queried, u.components) == ("Qal", True, ())
    assert parse_unit_code("Qal (?)").norm == "Qal"
    assert parse_unit_code("Qal").queried is False


@pytest.mark.parametrize(
    "raw,components",
    [
        ("Qal/Tb", ("Qal", "Tb")),
        ("Qal+Qc", ("Qal", "Qc")),
        ("Qa-Qc", ("Qa", "Qc")),
        ("Qa – Qc", ("Qa", "Qc")),
        ("Qal / Tb?", ("Qal", "Tb")),
        ("Tv-a", ()),  # suffix, not a second code
        ("Qal-1", ()),
        # CGS RGM-2 Oceanside: units 2 to 4 of the old paralic deposits, undivided
        ("Qop2-4", ("Qop2", "Qop3", "Qop4")),
        ("Qvop10–13", ("Qvop10", "Qvop11", "Qvop12", "Qvop13")),
        ("Qop1-2/Tb", ("Qop1-2", "Qop1", "Qop2", "Tb")),
        ("Qt3-1", ()),  # not ascending: not a range
        ("Qt2-2", ()),
        ("Qt1-99", ()),  # too wide to be a run of units
        ("Qt01-02", ()),
    ],
)
def test_composite(raw, components):
    u = parse_unit_code(raw)
    assert u.components == components
    assert u.raw == raw  # original kept for display


def test_composite_norm_keeps_whole_label():
    assert normalize_unit_code("Qal/Tb") == "Qal/Tb"


@pytest.mark.parametrize(
    "raw,norm",
    [
        ("Xbr\r\nXbr", "Xbr"),  # OGS OGQ-88: one label typed on two lines
        ("Qal\nQal\n", "Qal"),
        ("Qal\nTb", "Qal Tb"),  # two labels stay two
        ("Xbr Xbr", "Xbr Xbr"),  # on one line: not a line-wrapped copy
    ],
)
def test_label_repeated_on_lines(raw, norm):
    assert normalize_unit_code(raw) == norm


@pytest.mark.parametrize("raw", ["b'", "b′", "b’", "bʹ", "b´"])
def test_prime_and_apostrophe_equal(raw):
    assert normalize_unit_code(raw) == "b'"


@pytest.mark.parametrize(
    "raw,norm",
    [
        ("Q₁", "Q1"),
        ("Qt²", "Qt2"),
        ("pꞒ", "pC"),
        ("Ʀc", "TRc"),
        # Cambrian look-alikes in Montana BMG reports (#26).
        ("Єsh", "Csh"),
        ("pЄgg", "pCgg"),
        ("OЄs", "OCs"),
        ("€sm", "Csm"),
    ],
)
def test_subscripts_and_unicode_age_letters(raw, norm):
    assert normalize_unit_code(raw) == norm


@pytest.mark.parametrize(
    "raw,norm",
    [
        # Colorado GS OF-18-02 Milliken / OF-19-03 La Salle 'Formation' values
        ("Qa<sub>2</sub>", "Qa2"),
        ("Qgt<SUB>1</SUB>", "Qgt1"),
        ("Qg< sub >1</sub >", "Qg1"),
        ("Kp<sup>u</sup>", "Kpu"),
        ("<sub>2</sub>", "2"),
        ("Qa<sub>1</sub>/Qa<sub>2</sub>", "Qa1/Qa2"),
        ("<Qal>", "Qal"),  # an enclosing bracket is still stripped
    ],
)
def test_html_sub_and_sup_tags_are_dropped(raw, norm):
    assert normalize_unit_code(raw) == norm


def test_html_tags_dropped_before_the_geoage_map():
    # '<' is the GeoAge Proterozoic glyph; the tag must not become 'Ptsub>'.
    assert normalize_unit_code("Qa<sub>2</sub>", font_map=GEOAGE_FONT_MAP) == "Qa2"


def test_geoage_glyphs():
    # SDGS GQ24K-38: '^Ps' typed in FGDC GeoAge is the GIS code 'TRPs'.
    assert normalize_unit_code("^Ps", font_map=GEOAGE_FONT_MAP) == "TRPs"
    assert normalize_unit_code("=W", font_map=GEOAGE_FONT_MAP) == "pCW"
    assert normalize_unit_code("*Mm", font_map=GEOAGE_FONT_MAP) == "IPMm"
    assert normalize_unit_code("_s", font_map=GEOAGE_FONT_MAP) == "Cs"
    # The whole map is not applied unless the text is known to be in the
    # font: '/' stays a composite separator.
    assert parse_unit_code("Qal/Tb").components == ("Qal", "Tb")


@pytest.mark.parametrize(
    "raw,norm",
    [
        # A period glyph that starts a code is mapped by default (#40): Maryland
        # GS MapUnitAbbrev '*a' is the Pennsylvanian Allegheny Fm, 'IPa' in its
        # lookup sheet; ANNO_LABEL '_cm' is 'Ccm'.
        ("^Ps", "TRPs"),
        ("*a", "IPa"),
        ("_cm", "Ccm"),
        ("=W", "pCW"),
        ("|u", "Pzu"),
        ("[_Zl]", "CZl"),
        ("_cu?", "Ccu"),
        ("_cu/_cm", "Ccu/Ccm"),  # each part of a composite
        # Not a leading glyph, or not a period glyph with a safe prefix.
        ("Qal_1", "Qal_1"),
        ("_", "_"),
        ("^", "^"),
        ("*1", "*1"),
        ("{g", "{g"),
        (":w", ":w"),
    ],
)
def test_leading_geoage_glyph(raw, norm):
    assert normalize_unit_code(raw) == norm


def test_leading_glyph_components():
    assert parse_unit_code("_cu/_cm").components == ("Ccu", "Ccm")


@pytest.mark.parametrize(
    "raw,components",
    [
        # Maryland GS coverage overlay labels (#40, Keedysville UNIT_LABEL).
        ("Q on Ce", ("Q", "Ce")),
        ("Q on Cwar", ("Q", "Cwar")),
        ("water CZl", ("water", "CZl")),
        ("Water Ca", ("Water", "Ca")),
        # Prose, not codes.
        ("water bodies", ()),
        ("deposits on terraces", ()),
        ("Rockdale Run Formation", ()),
    ],
)
def test_overlay_labels(raw, components):
    u = parse_unit_code(raw)
    assert u.components == components
    assert u.norm == raw  # the whole label stays the norm


def test_font_glyph_map():
    from units.unit_codes import AGES_FONT_MAP, font_glyph_map

    assert font_glyph_map("FGDCGeoAge") is GEOAGE_FONT_MAP
    assert font_glyph_map("AAAGESLight") is AGES_FONT_MAP
    assert font_glyph_map("ABCDEF+AAAGESLight") is AGES_FONT_MAP
    assert AGES_FONT_MAP["\\"] == "C" and AGES_FONT_MAP["_"] == "C"
    for ordinary in ("TimesNewRoman", "TimesNewRoman,Bold", "Pages", "ArialMT", ""):
        assert font_glyph_map(ordinary) is None


@pytest.mark.parametrize(
    "raw,norm",
    [
        ("  Qal ", "Qal"),
        ("Qc   r", "Qc r"),
        ('"Qal"', "Qal"),
        ("“Qal”", "Qal"),
        ("[Qal]", "Qal"),
        ("(Qal)", "Qal"),
        ("'Qal'", "Qal"),
        ("tlx(e)", "tlx(e)"),
        ("(Qa)(Qb)", "(Qa)(Qb)"),
        ("Ｑａｌ", "Qal"),
    ],
)
def test_trim_quotes_brackets(raw, norm):
    assert normalize_unit_code(raw) == norm


@pytest.mark.parametrize("raw", [None, "", "  ", "?", "<Null>", "nan", float("nan")])
def test_empty(raw):
    assert normalize_unit_code(raw) is None


def test_case_kept_fold_alongside():
    assert normalize_unit_code("TB") != normalize_unit_code("Tb")
    assert parse_unit_code("TB").fold == parse_unit_code("Tb").fold == "tb"
    assert fold_unit_code(None) is None


def test_read_dmu_uses_normaliser():
    rows = read_dmu.map_rows(
        pd.DataFrame(
            [
                {"MapUnit": "Qal?", "Name": "Alluvium"},
                {"MapUnit": "b′", "Name": "Basalt"},
            ]
        ),
        ds.FAMILY_BY_NAME["gems"],
    )
    assert [
        (r["unit_code_raw"], r["unit_code_norm"], r["unit_code_fold"]) for r in rows
    ] == [("Qal?", "Qal", "qal"), ("b′", "b'", "b'")]


# ---------------------------------------------------------------------------
# Feature codes and coverage
# ---------------------------------------------------------------------------


def _attrs(*codes, col="MapUnit"):
    return [json.dumps({col: c, "OBJECTID": i}) for i, c in enumerate(codes)]


def test_feature_unit_codes_counts_and_normalises():
    attrs = _attrs("Qal", "Qal", "Qal?", " Qc ", None, "", "Qal/Tb") + [
        json.dumps({"OTHER": 1}),
        {"mapunit": "Qt"},
    ]
    rows = {r["unit_code_raw"]: r for r in ing.feature_unit_codes(attrs, "MapUnit")}
    assert rows["Qal"]["n_features"] == 2
    assert rows["Qal?"]["unit_code_norm"] == "Qal" and rows["Qal?"]["queried"]
    assert rows["Qc"]["unit_code_norm"] == "Qc"
    assert rows["Qal/Tb"]["components"] == ["Qal", "Tb"]
    assert rows["Qt"]["n_features"] == 1  # column matched case-insensitively
    assert set(rows) == {"Qal", "Qal?", "Qc", "Qal/Tb", "Qt"}


@pytest.mark.parametrize(
    "attrs,want",
    [
        ({"LITHCODE": " Qt "}, "Qt"),
        ({"LithCode": 12.0}, "12"),
        ({"lithcode": 12.5}, "12.5"),
        ({"LithCode": 7}, "7"),
        ({"LithCode": "  "}, None),
        ({"LithCode": None}, None),
        ({"OTHER": "Qt"}, None),
    ],
)
def test_unit_value_matches_the_column_in_any_case(attrs, want):
    assert unit_value(attrs, "lithcode") == want


def _parquet_in_s3(monkeypatch, blobs):
    """s3_cache.download_file writes a feature parquet with these attrs."""
    import s3_cache

    def download(s3, bucket, key, dest):
        pd.DataFrame({"attrs": blobs}).to_parquet(dest)
        return Path(dest)

    monkeypatch.setattr(s3_cache, "download_file", download)


def test_feature_attrs_reads_the_objects_and_removes_its_download(
    tmp_path, monkeypatch
):
    from ingest.feature_parquet import feature_attrs

    _parquet_in_s3(monkeypatch, ['{"MapUnit": "Qal"}', "not json", None, "[1]"])
    assert feature_attrs(None, "b", "k", tmp_path) == [{"MapUnit": "Qal"}]
    assert list(tmp_path.iterdir()) == []


def test_every_reader_of_a_parquet_gives_the_same_codes(tmp_path, monkeypatch):
    # The column in another case and a float code: csd_units read neither,
    # and extract_pdf_dmu read the float as '12.0'.
    from descriptions import csd_units, extract_pdf_dmu
    from ingest.feature_parquet import feature_attrs

    blobs = [json.dumps({"LITHCODE": c}) for c in ("Qt", 12.0, " Qal ", "Qt", "")]
    _parquet_in_s3(monkeypatch, blobs)
    want = ["12", "Qal", "Qt"]
    assert csd_units.feature_codes(None, "b", "k", "LithCode", tmp_path) == want
    attrs = feature_attrs(None, "b", "k", tmp_path)
    assert [
        r["unit_code_raw"] for r in ing.feature_unit_codes(attrs, "LithCode")
    ] == want
    assert sorted(extract_pdf_dmu.codes_from_attrs(attrs, "LithCode").raw) == want


def test_feature_unit_codes_numeric_ptype():
    rows = ing.feature_unit_codes([{"PTYPE": 12.0}, {"PTYPE": 12}], "PTYPE")
    assert rows == [
        {
            "unit_code_raw": "12",
            "unit_code_norm": "12",
            "unit_code_fold": "12",
            "queried": False,
            "components": [],
            "n_features": 2,
        }
    ]


def _unit(code, descr="text", style="Standard"):
    norm = normalize_unit_code(code)
    return {
        "unit_code_raw": code,
        "unit_code_norm": norm,
        "unit_code_fold": fold_unit_code(norm),
        "description": descr,
        "paragraph_style": style,
    }


def test_compute_coverage():
    feats = ing.feature_unit_codes(
        _attrs("Qal", "Qal?", "QC", "Qal/Tx", "TB", "Zz", "Qt"), "MapUnit"
    )
    units = [
        _unit(None, None, "Heading1"),
        _unit("Qal"),
        _unit("Qc"),
        _unit("Tb"),
        _unit("tb"),  # Tb/tb: TB is ambiguous
        _unit("Qt", descr="  "),
    ]
    c = cov.compute_coverage(feats, units)
    assert c["codes_in_features"] == 6  # Qal and Qal? share a norm
    assert c["codes_matched"] == 4  # Qal, QC (fold), Qal/Tx (component), Qt
    assert c["codes_with_description"] == 3  # Qt has a blank description
    assert c["codes_matched_fallback"] == 2
    assert c["unmatched_codes"] == ["TB", "Zz"]
    assert c["match_rate"] == round(4 / 6, 4)
    assert c["features"] == 7 and c["features_matched"] == 5


def test_heading_paragraph_style_is_not_a_description():
    feats = ing.feature_unit_codes(_attrs("Qs"), "MapUnit")
    c = cov.compute_coverage(feats, [_unit("Qs", "Surficial deposits", "Heading2")])
    assert (c["codes_matched"], c["codes_with_description"]) == (1, 0)


def test_empty_coverage():
    c = cov.compute_coverage([], [_unit("Qal")])
    assert c["codes_in_features"] == 0 and c["match_rate"] is None


def test_described_part_beats_name_only_composite_row():
    # UGS names-only datasets (#16): the GIS unit table lists the composite
    # with a name and no description; the booklet describes its parts.
    units = [_unit("Qlgb/Qafo", None), _unit("Qlgb"), _unit("Qafo")]
    assert cov.match_code(
        "Qlgb/Qafo", ("Qlgb", "Qafo"), {u["unit_code_norm"]: u for u in units}, {}
    ) == ("component", units[1])
    feats = ing.feature_unit_codes(_attrs("Qlgb/Qafo", "Qlgb"), "MapUnit")
    c = cov.compute_coverage(feats, units)
    assert (
        c["codes_matched"],
        c["codes_with_description"],
        c["codes_matched_fallback"],
    ) == (2, 2, 1)


def test_described_composite_row_and_undescribed_parts():
    best = {
        u["unit_code_norm"]: u for u in (_unit("Qa/Qb"), _unit("Qa", None), _unit("Qb"))
    }
    # The composite's own described row keeps it.
    assert cov.match_code("Qa/Qb", ("Qa", "Qb"), best, {}) == ("exact", best["Qa/Qb"])
    # No row of its own: the first described part, not the first part.
    assert cov.match_code("Qa+Qb", ("Qa", "Qb"), best, {}) == ("component", best["Qb"])
    # Nothing described: the first match in method order, as before.
    best["Qb"]["description"] = None
    best["Qa/Qb"]["description"] = None
    assert cov.match_code("Qa/Qb", ("Qa", "Qb"), best, {}) == ("exact", best["Qa/Qb"])
    assert cov.match_code("Qa+Qb", ("Qa", "Qb"), best, {}) == ("component", best["Qa"])


def test_fold_never_overrides_an_exact_match():
    # An undescribed exact match isn't passed over for a described unit in
    # another case: if the fold is unambiguous, the exact row is the only one.
    units = [_unit("Tb", None), _unit("TB")]
    best = {u["unit_code_norm"]: u for u in units}
    by_fold = {"tb": units}
    assert cov.match_code("Tb", (), best, by_fold) == ("exact", units[0])


class _RecordingConn:
    def __init__(self, results=()):
        self.calls, self.results = [], list(results)

    def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params))
        return self.results.pop(0) if self.results else None


def test_write_feature_unit_codes():
    conn = _RecordingConn()
    codes = ing.feature_unit_codes(_attrs("Qal", "Qal?"), "MapUnit")
    ing._write_feature_unit_codes(conn, "ds-1", "MapUnit", codes)
    assert "DELETE FROM feature_unit_codes" in conn.calls[0][0]
    inserts = [p for sql, p in conn.calls if "INSERT INTO feature_unit_codes" in sql]
    assert [
        (p["unit_code_raw"], p["unit_code_norm"], p["queried"]) for p in inserts
    ] == [("Qal", "Qal", False), ("Qal?", "Qal", True)]
    assert all(
        p["dataset_id"] == "ds-1" and p["unit_column"] == "MapUnit" for p in inserts
    )


def test_write_map_units_stores_fold():
    units = read_dmu.map_rows(
        pd.DataFrame([{"MapUnit": "QAL", "Name": "x"}]), ds.FAMILY_BY_NAME["gems"]
    )
    units[0]["source_locator"] = {"table": "DescriptionOfMapUnits", "row": 0}
    conn = _RecordingConn()
    ing._write_map_units(conn, "ds-1", "fr-1", ds.FAMILY_BY_NAME["gems"], units)
    (ins,) = [p for sql, p in conn.calls if "INSERT INTO map_unit" in sql]
    assert (ins["unit_code_norm"], ins["unit_code_fold"]) == ("QAL", "qal")


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


def test_renormalize_map_units_dedupes_queried():
    rows = [
        {
            "id": "a",
            "unit_code_raw": "Qal?",
            "unit_code_norm": "Qal?",
            "unit_code_fold": None,
            "description_source": "gems_dmu",
            "src_row": "1",
        },
        {
            "id": "b",
            "unit_code_raw": "Qal",
            "unit_code_norm": "Qal",
            "unit_code_fold": None,
            "description_source": "gems_dmu",
            "src_row": "2",
        },
        {
            "id": "c",
            "unit_code_raw": "Q₁",
            "unit_code_norm": "Q₁",
            "unit_code_fold": None,
            "description_source": "gems_dmu",
            "src_row": "3",
        },
    ]
    conn = _RecordingConn([_Rows(rows)])
    stats = cov.renormalize_map_units(conn, "ds-1")
    assert stats == {"renormalized": 2, "deleted_duplicates": 1}
    delete = next(p for sql, p in conn.calls if "DELETE FROM map_unit" in sql)
    assert delete["ids"] == ["a"]  # the queried 'Qal?' loses to 'Qal'
    updates = {
        p["id"]: (p["norm"], p["fold"])
        for sql, p in conn.calls
        if "SET unit_code_norm = :norm" in sql
    }
    assert updates == {"b": ("Qal", "qal"), "c": ("Q1", "q1")}


def test_renormalize_map_units_leaves_pdf_rows():
    # extract_pdf_dmu stores the printed label as raw and the feature code it
    # resolved to as norm (SDGS GQ24K-09: 'IP m1' is PPm1, 'Tg' is QTg).
    # Renormalising from raw broke every non-exact PDF match (#34).
    rows = [
        {
            "id": "p1",
            "unit_code_raw": "IP m1",
            "unit_code_norm": "PPm1",
            "unit_code_fold": "ppm1",
            "description_source": "pdf_text",
            "src_row": None,
        },
        {
            "id": "p2",
            "unit_code_raw": "Tg",
            "unit_code_norm": "QTg",
            "unit_code_fold": "qtg",
            "description_source": "pdf_ocr",
            "src_row": None,
        },
        {
            "id": "l1",
            "unit_code_raw": "TRPsg",
            "unit_code_norm": "TrPsg",
            "unit_code_fold": "trpsg",
            "description_source": "llm_extracted",
            "src_row": None,
        },
        # csd_units resolves a Word units document's label the same way (#29).
        {
            "id": "d1",
            "unit_code_raw": "Qes 2",
            "unit_code_norm": "Qes2",
            "unit_code_fold": "qes2",
            "description_source": "doc_text",
            "src_row": None,
        },
        {
            "id": "a1",
            "unit_code_raw": "Q₁",
            "unit_code_norm": "Q₁",
            "unit_code_fold": None,
            "description_source": "attribute",
            "src_row": None,
        },
    ]
    conn = _RecordingConn([_Rows(rows)])
    assert cov.renormalize_map_units(conn, "ds-1") == {
        "renormalized": 1,
        "deleted_duplicates": 0,
    }
    updates = {p["id"] for sql, p in conn.calls if "SET unit_code_norm = :norm" in sql}
    assert updates == {"a1"}


def test_format_table():
    out = cov.format_table(
        [
            {
                "dataset_id": "00000000-0000-0000-0000-000000000001",
                "title": "PIR 2002-1C",
                "codes_in_features": 20,
                "codes_matched": 20,
                "codes_with_description": 16,
                "match_rate": 1.0,
                "description_rate": 0.8,
                "features": 900,
                "features_matched": 900,
                "codes_matched_fallback": 0,
                "unmatched_codes": [],
            }
        ]
    )
    assert "100.0%" in out and "80.0%" in out and "1 fully matched" in out


# ---------------------------------------------------------------------------
# Column discovery
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "col", ["GLG_SYM", "Formation_Symbol", "UnitSymbol", "MapUnit", "PTYPE", "LITHCODE"]
)
def test_tag_candidates_from_crosswalk(col):
    assert tag_unit_columns._match_candidates([col, "Shape_Area", "OBJECTID"]) == [col]


def test_every_family_unit_column_is_a_candidate():
    for fam in ds.FAMILIES:
        if isinstance(fam.unit_column, str):
            assert fam.unit_column.lower() in tag_unit_columns.CANDIDATES_CI
    # A family with several possible unit columns (vt_surficial) sets
    # unit_column at ingest, so only its main column has to be a tagging
    # candidate; generic ones such as 'VALUE_' would be poor guesses
    # for other publishers.
    vt = ds.FAMILY_BY_NAME["vt_surficial"]
    assert vt.unit_columns[0].lower() in tag_unit_columns.CANDIDATES_CI


# ---------------------------------------------------------------------------
# Acceptance: AKDGGS PIR 2002-1C (opt-in, see test_ingest_schema.py)
# ---------------------------------------------------------------------------

SAMPLES = Path(os.environ.get("GEMS_SAMPLES_DIR", "/nonexistent"))


def test_akdggs_pir2002_1c_full_coverage():
    path = SAMPLES / "pir2002_001c_eagle_a1_surficial_geo_fed_gems.zip"
    if not path.exists():
        pytest.skip("PIR 2002-1C not in GEMS_SAMPLES_DIR")
    res = ing.ingest_local([path])
    c = ing.local_coverage(res)
    assert c["match_rate"] == 1.0, c["unmatched_codes"]
    assert (c["codes_in_features"], c["codes_with_description"]) == (16, 16)
    # DMU: 23 rows, 16 with descriptions (the other 7 are headings).
    assert len(res.units) == 23
    assert sum(1 for u in res.units if (u.get("description") or "").strip()) == 16
