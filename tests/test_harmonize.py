"""Lithology (GeMS GeoMaterial) and age harmonisation (#12). No DB, no network."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pandas as pd
import pytest

import detect_schema as ds
import harmonize_units as hu
import read_dmu
from harmonize import HARMONIZED_COLUMNS, harmonize_unit, needs_review
from harmonize import age as A
from harmonize import evaluate as ev
from harmonize import geomaterial as G
from harmonize import llm as L


# ---------------------------------------------------------------------------
# Vocabularies
# ---------------------------------------------------------------------------

def test_geomaterial_vocabulary_is_the_gems_dict():
    v = G.vocabulary()
    assert len(v) == 101
    assert v["Alluvial sediment"].hkey == "01.01.01.03"
    assert G.term('"Made" or human-engineered land').hkey == "06.03"
    assert G.find_term("made or human-engineered land").name == '"Made" or human-engineered land'
    # Surficial granularity raised in the issue's open questions.
    for t in ("Glacial till, mostly sandy", "Ice-contact and ice-marginal sediment, mostly coarse-grained",
              "Loess", "Dune sand"):
        assert t in v


def test_rules_and_crosswalk_only_use_vocabulary_terms():
    assert all(r.term.name in G.vocabulary() for r in G.rules())  # term() raises otherwise
    assert all(t.name in G.vocabulary() for t in G.crosswalk().values())


def test_time_lexicon_bounds_are_ordered_and_nested():
    lex = A.lexicon()
    for iv in set(lex.values()):
        assert iv.max_ma >= iv.min_ma, iv
    q, h, p = A.lookup("Quaternary"), A.lookup("Holocene"), A.lookup("Pleistocene")
    assert (q.max_ma, q.min_ma) == (2.58, 0) and h.max_ma == p.min_ma == 0.0117
    assert A.lookup("Tertiary").max_ma == A.lookup("Paleogene").max_ma
    assert A.lookup("Tertiary").min_ma == A.lookup("Neogene").min_ma


# ---------------------------------------------------------------------------
# Age grammar
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,max_ma,min_ma,max_name,min_name", [
    ("Quaternary", 2.58, 0, "Quaternary", "Quaternary"),
    ("late Pleistocene to Holocene", 0.129, 0, "Late Pleistocene", "Holocene"),
    ("Holocene, Historical", 0.0117, 0, "Holocene", "Historical"),
    ("early to middle Miocene", 23.03, 11.63, "Early Miocene", "Middle Miocene"),
    ("Late Cretaceous-Paleocene", 100.5, 56.0, "Late Cretaceous", "Paleocene"),
    ("Upper Cretaceous", 100.5, 66.0, "Late Cretaceous", "Late Cretaceous"),
    ("Lower Carboniferous", 358.9, 323.2, "Mississippian", "Mississippian"),
    ("HOLOCENE AND LATE WISCONSIN", 0.030, 0, "Late Wisconsinan", "Holocene"),
    ("pre-Illinoian", 2.58, 0.19, "Pre-Illinoian", "Pre-Illinoian"),
    ("Middle Proterozoic", 1600, 1000, "Mesoproterozoic", "Mesoproterozoic"),
    ("mid-Miocene", 15.98, 11.63, "Middle Miocene", "Middle Miocene"),
    ("Recent", 0.0117, 0, "Holocene", "Holocene"),
])
def test_parse_age_grammar(text, max_ma, min_ma, max_name, min_name):
    r = A.parse_age(text)
    assert (r.max_ma, r.min_ma, r.max_name, r.min_name) == (max_ma, min_ma, max_name, min_name)
    assert r.confidence == A.CONF_EXACT


def test_tertiary_and_uncertainty():
    r = A.parse_age("Tertiary?")
    assert (r.max_ma, r.min_ma) == (66.0, 2.58)
    assert r.confidence == pytest.approx(A.CONF_EXACT * A.UNCERTAIN_FACTOR)


def test_modifier_without_chart_entry_splits_parent():
    r = A.parse_age("late Quaternary")
    assert r.max_ma == pytest.approx(0.86) and r.min_ma == 0
    assert r.confidence == A.CONF_SPLIT


def test_numeric_ages():
    assert (A.parse_age("10-15 Ma").max_ma, A.parse_age("10-15 Ma").min_ma) == (15, 10)
    assert A.parse_age("about 12,000 yr B.P.").max_ma == pytest.approx(0.012)
    assert A.parse_age("40 ka").min_ma == pytest.approx(0.04)
    assert A.parse_age("map unit") is None


def test_intervals_overlap():
    assert A.intervals_overlap(251.902, 201.4, 201.4, 174.7) is False  # shared boundary only
    assert A.intervals_overlap(2.58, 0, 0.129, 0.0117)
    assert A.intervals_overlap(0.012, 0.012, 0.0117, 0) is False
    assert A.intervals_overlap(0.012, 0.012, 2.58, 0)                   # point inside


def test_unparseable_and_open_ended():
    assert A.parse_age(None) is None
    assert A.parse_age("unknown") is None
    assert A.parse_age("post-Miocene") is None


@pytest.mark.parametrize("code,expect", [
    ("Qal", ("Quaternary", "Quaternary")),
    ("QTg", ("Tertiary", "Quaternary")),
    ("Kgr", ("Cretaceous", "Cretaceous")),
    ("TRc", ("Triassic", "Triassic")),
    ("Xgn", ("Paleoproterozoic", "Paleoproterozoic")),
    ("pCs", ("Precambrian", "Precambrian")),
    ("IPs", ("Pennsylvanian", "Pennsylvanian")),
    ("af", None),
    ("QUAT", None),
    (None, None),
])
def test_code_prior(code, expect):
    r = A.code_prior(code)
    assert (r and (r.max_name, r.min_name)) == expect
    if r:
        assert r.confidence == A.CONF_CODE_PRIOR


def test_harmonize_age_fallbacks_and_conflict():
    assert A.harmonize_age(None, None, "Qal").confidence == A.CONF_CODE_PRIOR
    named = A.harmonize_age(None, "Holocene alluvium", "Qal")
    assert named.max_ma == 0.0117 and named.confidence == pytest.approx(A.CONF_EXACT * A.NAME_FACTOR)
    clash = A.harmonize_age("Jurassic", None, "Qal")
    assert clash.max_name == "Jurassic"
    assert clash.confidence == pytest.approx(A.CONF_EXACT * A.CONFLICT_FACTOR)
    assert "conflicts" in clash.evidence


# ---------------------------------------------------------------------------
# GeoMaterial
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,expect", [
    ("Alluvium", "Alluvial sediment"),
    ("sand; fluvial", "Alluvial sediment, mostly coarse-grained"),
    ("Navajo Sandstone", "Sandstone"),
    ("Mancos Shale", "Mudstone"),
    ("Marine sandstone", "Sandstone"),
    ("Sandstone with granite clasts", "Sandstone"),
    ("Sandstone with minor shale", "Mostly sandstone"),
    ("Shale and sandstone", "Sandstone and mudstone"),
    ("Limestone with shale interbeds", "Mostly carbonate rock"),
    ("Bishop Tuff", "Pyroclastic flows"),
    ("Rhyolite ash-flow tuff", "Felsic-composition pyroclastic flows"),
    ("Basaltic andesite flows", "Intermediate-composition lava flows"),
    ("Basalt", "Mafic-composition lava flows"),
    ("Andesite dikes", "Fine-grained, intermediate-composition intrusive igneous rock"),
    ("Diabase", "Fine-grained, mafic-composition intrusive igneous rock"),
    ("Biotite granite", "Coarse-grained, felsic-composition intrusive igneous rock"),
    ("Quartz diorite", "Coarse-grained, intermediate-composition intrusive igneous rock"),
    ("Granite gneiss", "Meta-felsic and intermediate rock"),
    ("Mica schist", "Schist and gneiss, of sedimentary-rock origin"),
    ("Serpentinite", "Meta-ultramafic rock"),
    ("Marble", "Meta-carbonate rock"),
    ("Silty till", "Glacial till, mostly silty"),
    ("Outwash sand and gravel", "Ice-contact and ice-marginal sediment, mostly coarse-grained"),
    ("Glaciolacustrine clay", "Lacustrine sediment, mostly fine-grained"),
    ("Loess", "Loess"),
    ("Eolian sand", "Dune sand"),
    ("Landslide deposits", "Debris flows, landslides, and other localized mass-movement sediment"),
    ("Talus", "Colluvium and other widespread mass-movement sediment"),
    ("Artificial fill", '"Made" or human-engineered land'),
    ("Mine tailings", '"Made" or human-engineered land'),
    ("Peat", "Peat and muck"),
    ("Volcanic and sedimentary rocks", "Sedimentary and extrusive igneous material"),
    ("Lahar deposits", "Volcanic mass flow"),
])
def test_keyword_rules(text, expect):
    t, _, _ = G.classify_text(text)
    assert t.name == expect


def test_keyword_rules_no_match():
    assert G.classify_text("Kayenta Formation") is None
    assert G.classify_text("") is None


def test_generic_rule_loses_to_specific_and_is_discounted():
    t, span, generic = G.classify_text("Porphyritic basalt")
    assert t.name == "Mafic-composition lava flows" and not generic
    r = G.from_field("volcanic rocks of the range", "nps_gri")
    assert r.term.name == "Extrusive igneous material"
    assert r.confidence == pytest.approx(G.CONF_FIELD_RULE * G.GENERIC_FACTOR, abs=1e-3)


def test_gems_geomaterial_passes_through_unchanged():
    for raw, conf, score in [("Alluvial sediment", "High", 0.95), ("Loess", "Low", 0.6),
                             ("Mostly sandstone", None, 0.9)]:
        r = G.harmonize_geomaterial({"schema_family": "gems", "geomaterial": raw,
                                     "geomaterial_confidence": conf, "name": "Granite"})
        assert (r.term.name, r.method, r.confidence) == (raw, "source", score)
    # Case/quote differences still count as the source term.
    r = G.harmonize_geomaterial({"schema_family": "gems_partial",
                                 "geomaterial": "Made or human-engineered land"})
    assert r.method == "source" and r.term.hkey == "06.03"


def test_vocabulary_lookup_keys_stay_distinct():
    assert len({G.norm_term(k) for k in G.vocabulary()}) == len(G.vocabulary())


@pytest.mark.parametrize("raw, name, score", [
    # GeMS IndentedName instead of the GeoMaterial term.
    ("----Volcaniclastic (fragmental) material", "Volcaniclastic (fragmental) material", 0.9),
    # Comma / hyphen differences.
    ("Schist and gneiss of sedimentary rock origin",
     "Schist and gneiss, of sedimentary-rock origin", 0.9),
    # GeoMaterialConfidence joined on by an older lookup-table ingest.
    ("Alluvial sediment, mostly coarse-grained; high", "Alluvial sediment, mostly coarse-grained", 0.95),
    ("Mostly mudstone; Low", "Mostly mudstone", 0.6),
    ('Made"" or human-engineered land; High', '"Made" or human-engineered land', 0.95),
])
def test_gems_geomaterial_formatting_variants_pass_through(raw, name, score):
    r = G.harmonize_geomaterial({"schema_family": "gems", "geomaterial": raw})
    assert (r.term.name, r.method, r.confidence) == (name, "source", score)


def test_legacy_gems_terms_go_through_crosswalk():
    r = G.harmonize_geomaterial({"schema_family": "gems", "geomaterial": "Glacial till-like deposit"})
    assert (r.term.name, r.method, r.confidence) == ("Glacial till", "rule", G.CONF_CROSSWALK)
    r = G.harmonize_geomaterial({"schema_family": "gems", "geomaterial": "Eolian material"})
    assert r.term.name == "Eolian sediment"


def test_ncgmp09_general_lithology_refined_by_name():
    r = G.harmonize_geomaterial({"schema_family": "ncgmp09", "geomaterial": "Sedimentary rock",
                                 "name": "Navajo Sandstone"})
    assert r.term.name == "Sandstone" and r.method == "rule"
    assert "refined by name" in r.evidence


def test_field_and_name_disagreement_keeps_field_with_penalty():
    r = G.harmonize_geomaterial({"schema_family": "nps_gri", "geomaterial": "basalt",
                                 "name": "Navajo Sandstone"})
    assert r.term.name == "Mafic-composition lava flows"
    assert r.confidence == pytest.approx(G.CONF_FIELD_RULE * G.DISAGREE_FACTOR)


def test_description_is_last_resort_and_llm_only_when_low():
    unit = {"schema_family": None, "name": "Kayenta Formation",
            "description": "Reddish-brown siltstone and fine-grained sandstone; ledge forming."}
    r = G.harmonize_geomaterial(unit)
    assert r.term.name == "Sandstone and mudstone" and r.confidence == G.CONF_DESC_RULE

    calls = []

    def fake_llm(u):
        calls.append(u)
        return G.GeoResult(G.term("Mostly mudstone"), "llm", 0.8, "llm: 'siltstone'")

    r = G.harmonize_geomaterial(unit, llm=fake_llm)
    assert (r.term.name, r.method) == ("Mostly mudstone", "llm") and len(calls) == 1

    calls.clear()
    G.harmonize_geomaterial({"schema_family": "gems", "geomaterial": "Loess",
                             "geomaterial_confidence": "Low"}, llm=fake_llm)
    G.harmonize_geomaterial({"schema_family": None, "name": "Alluvium",
                             "description": "x"}, llm=fake_llm)
    assert calls == []  # source pass-through and confident rules never call the LLM


def test_ingested_family_rows_harmonise():
    """read_dmu rows from each family's crosswalk feed straight in."""
    ugs = read_dmu.map_rows(pd.DataFrame({
        "UnitSymbol": ["Qal", "Tb"], "UnitName": ["Alluvium", "Basalt"],
        "Age_Strat": ["Holocene, Historical", "Miocene"],
        "Composition": ["sand", "basalt"], "Genesis": ["fluvial", ""],
    }), ds.FAMILY_BY_NAME["ugs"])
    for u in ugs:
        u["schema_family"] = "ugs"
    qal, tb = (harmonize_unit(u) for u in ugs)
    assert qal["geomaterial_std"] == "Alluvial sediment, mostly coarse-grained"
    assert (qal["age_max_ma"], qal["age_min_ma"]) == (0.0117, 0)
    assert tb["geomaterial_std"] == "Mafic-composition lava flows"
    assert tb["age_max_name"] == "Miocene"

    gems = read_dmu.map_rows(pd.DataFrame([
        {"MapUnit": "Qal", "Name": "Alluvium", "Age": "Holocene",
         "GeoMaterial": "Alluvial sediment", "GeoMaterialConfidence": "High"},
    ]), ds.FAMILY_BY_NAME["gems"])
    cols = harmonize_unit({**gems[0], "schema_family": "gems"})
    assert cols["geomaterial_std"] == gems[0]["geomaterial"]
    assert cols["geomaterial_method"] == "source"
    assert set(cols) == set(HARMONIZED_COLUMNS)


def test_needs_review():
    base = harmonize_unit({"schema_family": "gems", "geomaterial": "Loess",
                           "geomaterial_confidence": "Low", "age_text": "Pleistocene"})
    assert not needs_review(base)  # low source confidence is the author's call
    weak = harmonize_unit({"schema_family": None, "unit_code_raw": "Qx",
                           "description": "sandstone"})
    assert needs_review(weak)
    none = harmonize_unit({"schema_family": None, "name": "Kayenta Formation"})
    assert none["geomaterial_std"] is None and needs_review(none)


# ---------------------------------------------------------------------------
# LLM step (no network: fake client)
# ---------------------------------------------------------------------------

UNIT = {"unit_code_raw": "Jk", "name": "Kayenta Formation", "age_text": "Early Jurassic",
        "description": "Reddish-brown siltstone with lenses of fine-grained sandstone."}


def test_llm_result_validation():
    r = L.to_result({"geomaterial": "Mostly mudstone", "confidence": 0.9,
                     "evidence": ["reddish-brown  SILTSTONE", "invented phrase"]}, UNIT)
    assert (r.term.name, r.method, r.confidence) == ("Mostly mudstone", "llm", 0.9)
    assert "invented" not in r.evidence and "SILTSTONE" in r.evidence

    r = L.to_result({"geomaterial": "Mudstone", "confidence": 1.4, "evidence": ["nope"]}, UNIT)
    assert r.confidence == pytest.approx(L.MAX_CONFIDENCE * L.UNVERIFIED_FACTOR)
    assert L.to_result({"geomaterial": "Granite", "confidence": 0.9, "evidence": []}, UNIT) is None


class _FakeMessages:
    def __init__(self, payload, stop_reason="end_turn"):
        self.payload, self.stop_reason, self.kwargs = payload, stop_reason, None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(stop_reason=self.stop_reason,
                               content=[SimpleNamespace(type="text", text=json.dumps(self.payload))])


def _fake_client(msgs):
    return SimpleNamespace(beta=SimpleNamespace(messages=msgs))


def test_claude_classifier_request_shape():
    msgs = _FakeMessages({"geomaterial": "Mostly mudstone", "confidence": 0.85,
                          "evidence": ["siltstone with lenses of fine-grained sandstone"]})
    clf = L.ClaudeClassifier(client=_fake_client(msgs))
    r = clf(UNIT)
    assert r.term.name == "Mostly mudstone" and r.confidence == 0.85
    kw = msgs.kwargs
    assert kw["model"] == "claude-opus-5-5"
    fmt = kw["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    assert len(fmt["schema"]["properties"]["geomaterial"]["enum"]) == 101
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "Mostly carbonate rock" in kw["system"][0]["text"]
    assert "Kayenta Formation" in kw["messages"][0]["content"]
    assert kw["fallbacks"] == "default"


def test_claude_classifier_refusal_returns_none():
    clf = L.ClaudeClassifier(client=_fake_client(_FakeMessages({}, stop_reason="refusal")))
    assert clf(UNIT) is None and clf.failures == 1


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def test_allocate_gives_every_stratum_one_and_sums_to_n():
    q = ev.allocate({"gems/A": 900, "ugs/A": 60, "none/C": 30, "tiny/B": 1}, 100)
    assert sum(q.values()) == 100
    assert all(v >= 1 for v in q.values()) and q["tiny/B"] == 1
    assert q["gems/A"] > q["ugs/A"] > q["none/C"]
    assert sum(ev.allocate({"a": 3, "b": 2}, 100).values()) == 5


def test_stratified_sample_is_deterministic():
    rows = [{"map_unit_id": i, "schema_family": f, "archetype": "A"}
            for i, f in enumerate(["gems"] * 50 + ["ugs"] * 10)]
    a = ev.stratified_sample(rows, n=10, seed=1)
    assert [r["map_unit_id"] for r in a] == [r["map_unit_id"] for r in ev.stratified_sample(rows, 10, 1)]
    assert {r["schema_family"] for r in a} == {"gems", "ugs"}


def test_parent_match():
    t = G.term
    assert ev.parent_match(t("Alluvial sediment"), t("Alluvial sediment, mostly coarse-grained"))
    assert ev.parent_match(t("Glacial till"), t("Alluvial sediment"))  # siblings
    assert not ev.parent_match(t("Sandstone"), t("Alluvial sediment"))


def test_score_and_metrics(tmp_path):
    rows = [
        {"map_unit_id": "1", "schema_family": "gems", "archetype": "A",
         "geomaterial": "Alluvial sediment", "age_text": "Holocene",
         "gold_geomaterial": "Alluvial sediment", "gold_age_text": "late Holocene"},
        {"map_unit_id": "2", "schema_family": "", "archetype": "C", "name": "Alluvium",
         "age_text": "Pleistocene", "gold_geomaterial": "Alluvial sediment, mostly fine-grained",
         "gold_age_max_ma": "1.0", "gold_age_min_ma": "0.5"},
        {"map_unit_id": "3", "schema_family": "", "archetype": "C", "name": "Kayenta Formation",
         "age_text": "Triassic", "gold_geomaterial": "Sandstone", "gold_age_text": "Early Jurassic"},
    ]
    path = tmp_path / "labels.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    m = ev.metrics(ev.score_rows(ev.read_labels(path)))
    o = m["overall"]
    assert o["geomaterial_labelled"] == 3
    assert o["geomaterial_exact"] == pytest.approx(1 / 3, abs=1e-3)
    assert o["geomaterial_parent"] == pytest.approx(2 / 3, abs=1e-3)
    assert o["age_overlap"] == pytest.approx(2 / 3, abs=1e-3)
    assert m["targets"]["geomaterial_exact>=0.85"] is False
    assert set(m["by_stratum"]) == {"gems/A", "none/C"}


def test_bad_gold_term_is_an_error():
    with pytest.raises(ValueError, match="not a GeoMaterialDict term"):
        ev.score_rows([{"map_unit_id": "1", "gold_geomaterial": "Granite"}])


# ---------------------------------------------------------------------------
# Runner helpers
# ---------------------------------------------------------------------------

class _RecordingConn:
    def __init__(self):
        self.calls = []

    def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params))


def test_update_keeps_manual_columns():
    cols = harmonize_unit({"schema_family": None, "name": "Alluvium", "age_text": "Holocene"})
    conn = _RecordingConn()
    hu._update(conn, "u1", cols, keep_geo=True, keep_age=False)
    sql, params = conn.calls[0]
    assert "geomaterial_std" not in sql and "age_max_ma = :age_max_ma" in sql
    assert params["id"] == "u1" and params["age_max_ma"] == 0.0117


def test_review_roundtrip_and_manual_validation(tmp_path):
    q = tmp_path / "queue.csv"
    cols = harmonize_unit({"schema_family": None, "name": "Kayenta Formation"})
    hu.append_review([{"map_unit_id": "u1", "name": "Kayenta Formation", **cols}], q)
    hu.append_review([{"map_unit_id": "u2", "name": "Moenave", **cols}], q)
    df = pd.read_csv(q, dtype=str, keep_default_na=False)
    assert list(df.columns) == list(hu.REVIEW_COLUMNS)
    df.loc[0, "manual_geomaterial"] = "Mostly mudstone"
    df.loc[0, "manual_age_text"] = "Early Jurassic"
    df.to_csv(q, index=False)

    reviewed = hu.read_review(q)
    assert list(reviewed) == ["u1"]
    m = hu.manual_columns(reviewed["u1"])
    assert (m["geomaterial_std"], m["geomaterial_method"], m["geomaterial_score"]) == \
        ("Mostly mudstone", "manual", 1.0)
    assert (m["age_max_ma"], m["age_min_ma"], m["age_method"]) == (201.4, 174.7, "manual")

    with pytest.raises(ValueError):
        hu.manual_columns({"manual_geomaterial": "Granite"})
    with pytest.raises(ValueError):
        hu.manual_columns({"manual_age_text": "old"})
