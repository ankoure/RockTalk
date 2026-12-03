"""The model step (#236): nlp/extract.py's write-back rule and plan, model
artifacts (nlp/artifacts.py), harmonize_units.py keeping model answers,
release copies, and serving records in /units and report outputs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from units import harmonize_units as hu
from api import outputs as O
from api.search import UnitSearch, build_units_sql, unit_record
from harmonize import above_cut
from nlp import artifacts as A
from nlp import extract as X
from nlp import record as REC
from api.releases import EXTRACTION_TABLES

QTDL = (
    "Gravel and sand; clasts derived from Tertiary volcanic and granitic rocks. "
    "Thickness estimated to be between 5 and 10 ft. Age is Pleistocene. Unit is "
    "susceptible to periodic flooding. Deposited by streams."
)
TERM = "Sand and gravel of unspecified origin"
MODEL_GEO = {
    "geomaterial_std": TERM,
    "geomaterial_std_hkey": "01.01.01.01",
    "geomaterial_method": "model",
    "geomaterial_score": None,
    "geomaterial_evidence": "m",
}


def _rules(cols=None):
    calls = []

    def f():
        calls.append(1)
        return cols

    return f, calls


# ------------------------------------------------------------ write-back


@pytest.mark.parametrize("method", ["source", "manual"])
def test_never_over_source_or_manual(method):
    rules, calls = _rules()
    d = X.decide(method, 0.1, MODEL_GEO, rules)
    assert (d.action, d.reason) == ("keep", method)
    assert not calls


@pytest.mark.parametrize("method", ["rule", "llm"])
def test_over_a_rule_or_llm_answer_only_under_the_cut(method):
    rules, calls = _rules()
    assert X.decide(method, 0.69, MODEL_GEO, rules) == X.Decision(
        "write", "under cut", MODEL_GEO
    )
    assert X.decide(method, 0.7, MODEL_GEO, rules).action == "keep"
    # REAL 0.7 read back in binary counts as 0.7.
    assert X.decide(method, 0.699999988079071, MODEL_GEO, rules).action == "keep"
    assert X.decide(method, 0.95, MODEL_GEO, rules) == X.Decision("keep", "above cut")
    assert not calls


def test_fills_a_missing_answer():
    rules, _ = _rules()
    assert X.decide(None, None, MODEL_GEO, rules).reason == "no answer"
    # A method with no score is under the cut.
    assert X.decide("rule", None, MODEL_GEO, rules).action == "write"


def test_an_unverified_value_changes_nothing():
    rules, calls = _rules()
    assert X.decide("rule", 0.3, None, rules) == X.Decision(
        "keep", "model value not verified"
    )
    assert X.decide(None, None, None, rules).action == "keep"
    assert not calls


def test_an_earlier_models_answer_is_replaced_or_reverted():
    rule_low = {
        "geomaterial_method": "rule",
        "geomaterial_score": 0.5,
        "geomaterial_std": "x",
    }
    rule_high = {
        "geomaterial_method": "rule",
        "geomaterial_score": 0.9,
        "geomaterial_std": "y",
    }
    none = {
        "geomaterial_method": None,
        "geomaterial_score": None,
        "geomaterial_std": None,
    }
    f, calls = _rules(rule_low)
    assert X.decide("model", None, MODEL_GEO, f) == X.Decision(
        "write", "model replaces model", MODEL_GEO
    )
    assert calls == [1]
    f, _ = _rules(rule_high)
    assert X.decide("model", None, MODEL_GEO, f) == X.Decision(
        "revert", "rule above cut", rule_high
    )
    f, _ = _rules(rule_low)
    assert X.decide("model", None, None, f) == X.Decision(
        "revert", "model value not verified", rule_low
    )
    f, _ = _rules(none)
    assert X.decide("model", None, None, f).cols == none


def _summary(rec):
    return REC.summarise({"scheme_version": "1", **rec}, QTDL)


def test_writeback_columns():
    s = _summary(
        {
            "geomaterial": TERM,
            "lithology": [{"quote": "Gravel and sand", "role": "dominant"}],
            "age": [{"quote": "Pleistocene"}],
        }
    )
    geo = X.geomaterial_cols(s, "baseline-c1-abcdef0", 0.8)
    assert geo["geomaterial_method"] == "model" and geo["geomaterial_score"] == 0.8
    assert geo["geomaterial_evidence"] == 'baseline-c1-abcdef0: "Gravel and sand"'
    age = X.age_cols(s, "baseline-c1-abcdef0")
    assert (age["age_max_name"], age["age_method"], age["age_max_ma"]) == (
        "Pleistocene",
        "model",
        2.58,
    )
    assert set(geo) == set(X.GEO_COLS) and set(age) == set(X.AGE_COLS)
    empty = _summary({})
    assert X.geomaterial_cols(empty, "v") is None and X.age_cols(empty, "v") is None


def _unit(**kw):
    u = {
        "id": "u1",
        "dataset_id": "d1",
        "schema_family": None,
        "unit_code_raw": "Qtdl",
        "unit_code_norm": "Qtdl",
        "name": "Terrace deposits",
        "full_name": None,
        "age_text": None,
        "description": QTDL,
        "geomaterial": None,
        "geomaterial_confidence": None,
        "description_source": "pdf_text",
        "x_label_source": None,
        "x_input_sha256": None,
        "x_version": None,
        **{c: None for c in X.GEO_COLS + X.AGE_COLS},
    }
    u.update(kw)
    return u


def test_writeback_decides_geomaterial_and_age_apart():
    s = _summary(
        {
            "geomaterial": TERM,
            "lithology": [{"quote": "Gravel and sand", "role": "dominant"}],
            "age": [{"quote": "Pleistocene"}],
        }
    )
    u = _unit(
        geomaterial_method="rule",
        geomaterial_score=0.4,
        age_method="rule",
        age_score=0.9,
    )
    geo, age = X.writeback(u, s, "v", 0.75)
    assert (geo.action, age.action) == ("write", "keep")
    assert geo.cols["geomaterial_score"] == 0.75


def test_fresh_rules_for_a_model_answer():
    """Reverting gives the rules' own answer, computed without an LLM."""
    u = _unit(**MODEL_GEO)
    s = _summary({})  # this model has no GeoMaterial for it
    geo, _ = X.writeback(u, s, "v")
    assert geo.action == "revert"
    assert geo.cols["geomaterial_method"] in ("rule", None)


def test_apply_guards_against_a_concurrent_change():
    class Conn:
        def __init__(self, n):
            self.n, self.calls = n, []

        def execute(self, stmt, params):
            self.calls.append((str(stmt), params))
            return type("R", (), {"rowcount": self.n})()

    u = _unit(geomaterial_method="rule", geomaterial_score=0.4)
    c = Conn(1)
    assert X._apply(c, u, X.Decision("write", "under cut", MODEL_GEO), X.GEO_COLS)
    sql, params = c.calls[0]
    assert "geomaterial_method IS NOT DISTINCT FROM :was_method" in sql
    assert "geomaterial_score IS NOT DISTINCT FROM CAST(:was_score AS REAL)" in sql
    assert params["was_method"] == "rule" and params["geomaterial_method"] == "model"
    assert not X._apply(
        Conn(0), u, X.Decision("write", "under cut", MODEL_GEO), X.GEO_COLS
    )
    c = Conn(1)
    assert (
        not X._apply(c, u, X.Decision("keep", "above cut"), X.GEO_COLS) and not c.calls
    )


# ------------------------------------------------------------ the plan


def test_input_hash_covers_the_context():
    a = X.UnitInput("Sand.", "Qs", "Sand", "Holocene")
    assert a.sha256 == X.UnitInput("Sand.", "Qs", "Sand", "Holocene").sha256
    assert a.sha256 != X.UnitInput("Sand.", "Qs2", "Sand", "Holocene").sha256
    assert len(a.sha256) == 64 and a.as_json()["input_sha256"] == a.sha256


def test_plan_skips_human_records_and_unchanged_inputs():
    seen = X.unit_input(_unit()).sha256
    units = [
        _unit(id="a"),
        _unit(id="b", dataset_id="d2"),  # a copy: same input
        _unit(id="c", x_label_source="human"),
        _unit(id="d", x_label_source="model", x_version="v1", x_input_sha256=seen),
        _unit(id="e", x_label_source="model", x_version="v0", x_input_sha256=seen),
        _unit(
            id="f",
            description="Silt.",
            x_label_source="model",
            x_version="v1",
            x_input_sha256=seen,
        ),  # its text changed
    ]
    todo, skipped = X.plan(units, "v1")
    assert dict(skipped) == {"human record": 1, "unchanged": 1}
    assert sorted(len(us) for _, us in todo.values()) == [1, 3]
    assert sorted(u["id"] for _, us in todo.values() for u in us) == [
        "a",
        "b",
        "e",
        "f",
    ]
    todo, skipped = X.plan(units, "v1", redo=True)
    assert dict(skipped) == {"human record": 1}


def test_scope_needs_something():
    with pytest.raises(SystemExit):
        X.Scope().sql()
    where, params = X.Scope(["d1"], "%Utah%").sql()
    assert "ANY(CAST(:dids AS uuid[]))" in where and "ILIKE :publisher" in where
    assert params == {"dids": ["d1"], "publisher": "%Utah%"}
    assert X.Scope(everything=True).sql() == ("TRUE", {})
    assert X.Scope(publisher="%Utah%").as_json() == {"publisher": "%Utah%"}


def test_upsert_never_overwrites_a_hand_label():
    assert "WHERE map_unit_extraction.label_source = 'model'" in X.UPSERT_SQL


def test_row_promotes_the_filters():
    s = _summary(
        {
            "thickness": [{"quote": "between 5 and 10 ft"}],
            "deposition": [
                {"quote": "Deposited by streams", "environment": ["fluvial"]}
            ],
            "hazard": [{"quote": "periodic flooding", "type": "flooding"}],
        }
    )
    inp = X.unit_input(_unit())
    r = X.row(_unit(), {"scheme_version": "1"}, s, inp, 7)
    assert (r["thickness_min_m"], r["thickness_max_m"]) == (1.524, 3.048)
    assert r["environments"] == ["fluvial"] and r["hazards"] == ["flooding"]
    assert r["run_id"] == 7 and r["input_sha256"] == inp.sha256
    assert json.loads(r["summary"])["dropped"] == []


# ------------------------------------------------------------ backends


def test_rules_backend_writes_records():
    ex = X.RulesBaseline("abcdef0123")
    assert ex.version == "rules-v1-abcdef0"
    [rec] = ex.extract([X.UnitInput(QTDL)])
    assert rec["geomaterial"] == TERM


def _model_dir(tmp_path: Path, records: list[dict]) -> Path:
    card = A.Card(
        name="baseline",
        version="baseline-c1-abcdef0",
        base_model="m",
        base_model_license="MIT",
        corpus_version="c1",
        dataset_version="d1",
        scheme_version="draft",
        terms_classes=["public_domain"],
        git_sha="abcdef0",
    )
    (tmp_path / "card.md").write_text(
        A.card_text(card, {s: "x" for s in A.CARD_SECTIONS})
    )
    (tmp_path / "metrics.json").write_text("{}")
    (tmp_path / "records.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in records)
    )
    return tmp_path


def test_records_file_backend(tmp_path, monkeypatch):
    inp = X.UnitInput(QTDL, "Qtdl")
    d = _model_dir(
        tmp_path, [{"input_sha256": inp.sha256, "record": {"geomaterial": TERM}}]
    )
    monkeypatch.setenv("BUCKET_NAME", "bkt")
    ex = X.load_backend(f"records:{d}")
    assert (ex.name, ex.version, ex.corpus_version) == (
        "baseline",
        "baseline-c1-abcdef0",
        "c1",
    )
    assert ex.artifact_uri == "s3://bkt/nlp/models/baseline/baseline-c1-abcdef0/"
    assert ex.extract([inp, X.UnitInput("other")]) == [{"geomaterial": TERM}, None]


def test_records_file_needs_hash_and_record(tmp_path):
    d = _model_dir(tmp_path, [{"record": {}}])
    with pytest.raises(ValueError, match="records.jsonl:1"):
        X.RecordsFile(d)


def test_load_backend_rejects_unknown():
    with pytest.raises(SystemExit):
        X.load_backend("gguf:x")
    with pytest.raises(SystemExit):
        X.load_backend("records")


def test_results_row():
    from datetime import datetime

    s = {
        "scope": {"publisher": "%Utah%"},
        "version": "v",
        "texts": 3,
        "rows_written": 4,
        "values_kept": 10,
        "values_dropped": 2,
        "units_per_minute": 120.0,
        "geomaterial": {"write: under cut": 2, "keep: above cut": 1},
        "age": {"revert: rule above cut": 1},
    }
    assert X.results_row(5, datetime(2026, 12, 3), s) == (
        "| 5 | 2026-12-03 | `v` | %Utah% | 3 | 4 | 10 / 2 | 2 | 0 | 120.0 |"
    )


# ------------------------------------------------------------ artifacts


def test_model_version_and_prefix():
    v = A.model_version("baseline", "2026-12-01", "0123456789abcdef")
    assert v == "baseline-2026-12-01-0123456"
    assert A.model_prefix("baseline", v) == f"nlp/models/baseline/{v}/"
    for bad in (
        ("Base", "c", "abcdef0"),
        ("b/x", "c", "abcdef0"),
        ("b", "c/1", "abcdef0"),
        ("b", "c", "xyz"),
    ):
        with pytest.raises(ValueError):
            A.model_version(*bad)
    with pytest.raises(ValueError):
        A.model_prefix("baseline", "other-c-abcdef0")


def test_card_round_trip_and_check(tmp_path):
    d = _model_dir(tmp_path, [])
    card, problems = A.check_dir(d)
    assert problems == []
    assert card.terms_classes == ["public_domain"] and card.corpus_version == "c1"
    (d / "card.md").write_text(A.card_text(card))  # sections left TODO
    assert "card.md still has a TODO section" in A.check_dir(d)[1]
    (d / "metrics.json").unlink()
    assert "no metrics.json" in A.check_dir(d)[1]
    with pytest.raises(ValueError, match="lacks"):
        A.read_card("---\nname: x\n---\n")
    with pytest.raises(ValueError, match="no front matter"):
        A.read_card("# card")


class FakeS3:
    def __init__(self, keys=()):
        self.objects = {k: 1 for k in keys}
        self.uploaded = []

    def get_paginator(self, _):
        s3 = self

        class P:
            def paginate(self, Bucket, Prefix):
                yield {
                    "Contents": [
                        {"Key": k, "Size": n}
                        for k, n in s3.objects.items()
                        if k.startswith(Prefix)
                    ]
                }

        return P()

    def upload_file(self, path, bucket, key):
        self.uploaded.append(key)
        self.objects[key] = 1


def test_publish_uploads_the_card_last_and_never_overwrites(tmp_path):
    d = _model_dir(tmp_path, [])
    (d / "adapter").mkdir()
    (d / "adapter" / "weights.bin").write_bytes(b"x")
    s3 = FakeS3()
    uri = A.publish(s3, "bkt", d)
    assert uri == "s3://bkt/nlp/models/baseline/baseline-c1-abcdef0/"
    assert s3.uploaded[-1].endswith("/card.md")
    assert "nlp/models/baseline/baseline-c1-abcdef0/adapter/weights.bin" in s3.uploaded
    with pytest.raises(ValueError, match="never"):
        A.publish(s3, "bkt", d)
    assert A.list_models(s3, "bkt") == [
        {"name": "baseline", "version": "baseline-c1-abcdef0", "uri": uri}
    ]


# ------------------------------------------------------------ harmonize_units


def test_harmonize_keeps_a_model_answer_while_the_rules_stay_under_the_cut():
    # The rules can't read this unit: their answer is under the cut.
    u = {
        "schema_family": None,
        "name": "Unit 3",
        "description": "Mixed deposits.",
        "age_text": None,
        "unit_code_raw": "u3",
        "geomaterial_method": "model",
        "age_method": "model",
    }
    assert hu.kept_values(u) == (True, True)
    # Here they read a GeoMaterial field at the cut or above: theirs wins.
    u = {
        "schema_family": "gems",
        "geomaterial": "Sand and gravel of unspecified origin",
        "geomaterial_confidence": "High",
        "name": "Alluvium",
        "age_text": "Holocene",
        "geomaterial_method": "model",
        "age_method": "model",
    }
    assert hu.kept_values(u) == (False, False)
    assert hu.kept_values({"geomaterial_method": "llm", "age_method": "manual"}) == (
        True,
        True,
    )
    assert hu.kept_values(
        {"geomaterial_method": "llm", "age_method": "rule"}, llm_on=True
    ) == (False, False)


def test_needs_llm_skips_model_answers():
    assert "'model'" in hu.NEEDS_LLM_SQL


def test_above_cut():
    assert above_cut(0.7) and above_cut(0.699999988079071) and not above_cut(0.69)
    assert not above_cut(None)


# ------------------------------------------------------------ releases and serving


class SqlLog:
    """A connection that records SQL and answers to_regclass with ``tables``."""

    def __init__(self, tables):
        self.tables, self.sql = set(tables), []

    def execute(self, stmt, params=None):
        sql = str(stmt)
        self.sql.append(sql)
        value = (params or {}).get("t", "").split(".")[-1] in self.tables
        return type("R", (), {"scalar": lambda self: value, "rowcount": 3})()


def test_release_copies_the_record_tables(monkeypatch):
    from publish import publish_release as P

    assert EXTRACTION_TABLES == ("map_unit_extraction", "model_run")
    conn = SqlLog(EXTRACTION_TABLES)
    monkeypatch.setattr(P, "insertable_columns", lambda conn, t: "a, b")
    counts = P.copy_extractions(conn, "rocktalk", "release_x")
    assert counts == {"map_unit_extraction": 3, "model_run": 3}
    sql = "\n".join(conn.sql)
    assert "WHERE map_unit_id IN (SELECT id FROM release_x.map_unit)" in sql
    assert "WHERE id IN (SELECT model_run_id FROM release_x.map_unit_extraction)" in sql
    assert "EXCLUDING IDENTITY" in sql
    # A pipeline before migration 033: no records in the release.
    assert (
        P.copy_extractions(SqlLog(["map_unit_extraction"]), "rocktalk", "release_x")
        == {}
    )


TSQ = "'loess'"


def test_units_sql_without_records_has_null_record_columns():
    sql, params = build_units_sql(UnitSearch(q="loess"), TSQ)
    assert "NULL::jsonb AS record_summary" in sql and "map_unit_extraction" not in sql


def test_units_sql_with_records_returns_the_summary():
    sql, _ = build_units_sql(UnitSearch(q="loess"), TSQ, records=True)
    assert "LEFT JOIN map_unit_extraction xr ON xr.map_unit_id = h.id" in sql
    assert "xr.summary AS record_summary" in sql and "mr.version AS record_model" in sql
    assert "JOIN map_unit_extraction x ON" not in sql  # no filter: no inner join


@pytest.mark.parametrize("collapse", [True, False])
def test_units_sql_record_filters(collapse):
    s = UnitSearch(
        q="loess",
        collapse=collapse,
        max_thickness_m=3.0,
        environments=["eolian", "fluvial"],
        hazards=["collapse"],
    )
    sql, params = build_units_sql(s, TSQ, groups=True, records=True)
    assert "JOIN map_unit_extraction x ON x.map_unit_id = mu.id" in sql
    assert "x.thickness_max_m <= :max_thickness_m" in sql
    assert "x.environments && CAST(:environments AS text[])" in sql
    assert "x.hazards && CAST(:hazards AS text[])" in sql
    assert params["max_thickness_m"] == 3.0 and params["environments"] == [
        "eolian",
        "fluvial",
    ]
    assert params["hazards"] == ["collapse"]


def test_units_sql_record_filter_without_records_matches_nothing():
    sql, params = build_units_sql(UnitSearch(q="loess", max_thickness_m=3.0), TSQ)
    assert "AND FALSE" in sql and "max_thickness_m" not in params


def test_unit_record_from_a_row():
    assert unit_record({"record_source": None}) is None
    s = _summary({"hazard": [{"quote": "periodic flooding", "type": "flooding"}]})
    r = unit_record(
        {
            "record_source": "model",
            "record_model": "v",
            "record_scheme": "1",
            "record_summary": json.dumps({**s.as_json(), "dropped": []}),
        }
    )
    assert r["source"] == "model" and r["model"] == "v"
    assert r["hazards"][0]["type"] == "flooding" and r["deposition"] == []
    assert "dropped" not in r
    from api.models import UnitRecord

    UnitRecord.model_validate(r)


def test_report_lists_thickness_deposition_and_hazards_with_sentences():
    s = _summary(
        {
            "thickness": [{"quote": "between 5 and 10 ft"}],
            "deposition": [
                {
                    "quote": "Deposited by streams",
                    "environment": ["fluvial"],
                    "basis": "inferred",
                }
            ],
            "hazard": [{"quote": "periodic flooding", "type": "flooding"}],
        }
    )
    rec = O.report_record(
        "model", "baseline-c1-abcdef0", {**s.as_json(), "dropped": []}
    )
    assert (rec["thickness_min_m"], rec["thickness_max_m"]) == (1.524, 3.048)
    html = O._record_html(rec)
    assert "<strong>Thickness</strong>: 1.52–3.05 m" in html
    assert "<q>Thickness estimated to be between 5 and 10 ft.</q>" in html
    assert "fluvial (inferred)" in html and "<strong>Hazard</strong>: flooding" in html
    assert "baseline-c1-abcdef0" in html
    assert O._record_html(None) == ""


@pytest.mark.parametrize(
    "lo, hi, out",
    [
        (1.524, 3.048, "1.52–3.05 m"),
        (None, 5.0, "up to 5 m"),
        (30.0, None, "at least 30 m"),
        (12.0, 12.0, "12 m"),
        (100.0, 1200.0, "100–1,200 m"),
        (None, None, ""),
    ],
)
def test_fmt_thickness(lo, hi, out):
    assert O.fmt_thickness(lo, hi) == out


def test_unit_records_skips_records_with_nothing_to_list():
    class Conn:
        def execute(self, stmt, params):
            rows = [
                {
                    "map_unit_id": "a",
                    "label_source": "human",
                    "version": None,
                    "summary": {"thickness": None, "deposition": [], "hazards": []},
                },
                {
                    "map_unit_id": "b",
                    "label_source": "model",
                    "version": "v",
                    "summary": json.dumps(
                        {
                            "hazards": [
                                {"type": "flooding", "quote": "q", "sentence": "s"}
                            ]
                        }
                    ),
                },
            ]
            return type("R", (), {"mappings": lambda self: rows})()

    out = O.unit_records(Conn(), ["a", "b"])
    assert list(out) == ["b"] and out["b"]["hazards"][0]["type"] == "flooding"
    assert O.unit_records(Conn(), []) == {}
