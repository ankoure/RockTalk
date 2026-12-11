"""Lithology (GeMS GeoMaterial) and age harmonisation (#12). No DB, no network."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pandas as pd
import pytest

from ingest import detect_schema as ds
from units import harmonize_units as hu
from ingest import read_dmu
import harmonize as H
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
    assert (
        G.find_term("made or human-engineered land").name
        == '"Made" or human-engineered land'
    )
    # Surficial granularity raised in the issue's open questions.
    for t in (
        "Glacial till, mostly sandy",
        "Ice-contact and ice-marginal sediment, mostly coarse-grained",
        "Loess",
        "Dune sand",
    ):
        assert t in v


def test_rules_and_crosswalk_only_use_vocabulary_terms():
    assert all(
        r.term.name in G.vocabulary() for r in G.rules()
    )  # term() raises otherwise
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


@pytest.mark.parametrize(
    "text,max_ma,min_ma,max_name,min_name",
    [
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
    ],
)
def test_parse_age_grammar(text, max_ma, min_ma, max_name, min_name):
    r = A.parse_age(text)
    assert (r.max_ma, r.min_ma, r.max_name, r.min_name) == (
        max_ma,
        min_ma,
        max_name,
        min_name,
    )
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
    r = A.parse_age("about 12–30 ka")  # en dash
    assert (r.max_ma, r.min_ma) == (pytest.approx(0.03), pytest.approx(0.012))
    r = A.parse_age("8,500 ± 120 yr B.P.")  # the error term isn't the age
    assert (r.max_ma, r.min_ma) == (pytest.approx(0.0085), pytest.approx(0.0085))


def test_intervals_overlap():
    assert (
        A.intervals_overlap(251.902, 201.4, 201.4, 174.7) is False
    )  # shared boundary only
    assert A.intervals_overlap(2.58, 0, 0.129, 0.0117)
    assert A.intervals_overlap(0.012, 0.012, 0.0117, 0) is False
    assert A.intervals_overlap(0.012, 0.012, 2.58, 0)  # point inside


def test_unparseable_and_open_ended():
    assert A.parse_age(None) is None
    assert A.parse_age("unknown") is None
    assert A.parse_age("post-Miocene") is None
    assert A.parse_age("pre-Tertiary") is None


@pytest.mark.parametrize(
    "text,max_ma,min_ma",
    [
        ("Kasimovian-Gzelian", 307.0, 298.9),  # ICS stages
        ("Albian to Cenomanian", 113.0, 93.9),
        ("Callovian to Bathonian", 168.2, 161.5),
        ("Desmoinesian", 312.0, 306.5),  # North American regional stages
        ("Wolfcampian-Virgilian", 303.5, 285.0),
        ("Mississippisan-Valmeyeran", 358.9, 323.2),  # typo + regional
        ("1938 to present", 0.0005, 0),
    ],
)
def test_stages_regional_names_and_present(text, max_ma, min_ma):
    r = A.parse_age(text, fix_typos=True)
    assert (r.max_ma, r.min_ma) == (max_ma, min_ma)


@pytest.mark.parametrize(
    "typo,name",
    [
        ("Quarternary", "Quaternary"),
        ("Pliestocene", "Pleistocene"),
        ("Oilgocene", "Oligocene"),
        ("Middle? and Lower Trassic", "Early Triassic"),
        ("Early Ordivician", "Early Ordovician"),
        ("Lower Pennsylvanain", "Early Pennsylvanian"),
        ("Upper Cretatceous", "Late Cretaceous"),
    ],
)
def test_age_field_typos(typo, name):
    assert A.parse_age(typo) is None or A.parse_age(typo).max_name != name
    assert A.parse_age(typo, fix_typos=True).max_name == name


def test_typo_matching_leaves_other_words_alone():
    assert (
        A.parse_age("Missourian", fix_typos=True).max_name == "Missourian"
    )  # not Mississippian
    for text in (
        "Ogallala Formation",
        "Rotliegendes",
        "Tectonic rocks",
        "None specified",
        "undefined",
    ):
        assert A.parse_age(text, fix_typos=True) is None, text


def test_munsell_colours_are_not_ages():
    for text in ("5YR 5/1", "10YR 7-8/4", "7.5YR 4–6/4", "(5YR 5–6/4; 7.5YR 7/3–4)"):
        assert A.parse_age(text) is None, text
    assert A.parse_age("5,000 yr B.P.").max_ma == pytest.approx(0.005)


@pytest.mark.parametrize(
    "desc,expect",
    [
        ("Morrison Formation (Upper Jurassic)", (161.5, 145.0)),
        ("Terrace and pediment gravel (Holocene and Pleistocene)", (2.58, 0)),
        ("Owens Valley Group, Sandstone (Early Triassic or Permian)", (298.9, 247.2)),
        ("Basaltic andesite dikes (Pliocene?)", (5.333, 2.58)),
        ("Artificial channel fill (historical)", (0.0005, 0)),
        # Parentheticals that are not just an age are prose, not the unit's age.
        ("Conglomerate (likely derived from Permian formations)", None),
        ("Shale (Mississippian Borden Group)", None),
        ("Sand (of probable Cretaceous age)", None),
        ("Silt (5YR 5/1)", None),
        ("Holocene alluvium", None),
        (None, None),
    ],
)
def test_description_age(desc, expect):
    r = A.description_age(desc)
    assert (r and (r.max_ma, r.min_ma)) == expect


@pytest.mark.parametrize(
    "code,expect,conf",
    [
        ("Qal", ("Quaternary", "Quaternary"), A.CONF_CODE_PRIOR_STRONG),
        ("QTg", ("Tertiary", "Quaternary"), A.CONF_CODE_PRIOR_STRONG),
        ("Kgr", ("Cretaceous", "Cretaceous"), A.CONF_CODE_PRIOR_STRONG),
        ("TRc", ("Triassic", "Triassic"), A.CONF_CODE_PRIOR_STRONG),
        ("pCs", ("Precambrian", "Precambrian"), A.CONF_CODE_PRIOR_STRONG),
        ("IPs", ("Pennsylvanian", "Pennsylvanian"), A.CONF_CODE_PRIOR_STRONG),
        ("MDu", ("Devonian", "Mississippian"), A.CONF_CODE_PRIOR_STRONG),  # two symbols
        ("Xgn", ("Paleoproterozoic", "Paleoproterozoic"), A.CONF_CODE_PRIOR),
        ("Mi", ("Mississippian", "Mississippian"), A.CONF_CODE_PRIOR),  # or Miocene
        ("Pit", ("Permian", "Permian"), A.CONF_CODE_PRIOR),
        ("af", None, None),
        ("QUAT", None, None),
        (None, None, None),
        # Words and interval names, not codes.
        ("Water", None, None),
        ("Terrace", None, None),
        ("Delaware", None, None),
        ("No data", None, None),
        ("Sand pit", None, None),
        ("Ochoan", None, None),
        ("Paleozoic", None, None),
    ],
)
def test_code_prior(code, expect, conf):
    r = A.code_prior(code)
    assert (r and (r.max_name, r.min_name)) == expect
    if r:
        assert r.confidence == conf


@pytest.mark.parametrize(
    "code, names, rest",
    [
        ("QTg", ["Quaternary", "Tertiary"], "g"),
        ("PIPm", ["Permian", "Pennsylvanian"], "m"),
        ("Kgr", ["Cretaceous"], "gr"),
        ("T", ["Tertiary"], ""),
        ("QUAT", [], "QUAT"),
        ("Water", [], "Water"),
        (None, [], ""),
    ],
)
def test_code_symbols(code, names, rest):
    found, after = A.code_symbols(code)
    assert [i.name for i in found] == names
    assert after == rest


def test_harmonize_age_fallbacks_and_conflict():
    assert A.harmonize_age(None, None, "Qal").confidence == A.CONF_CODE_PRIOR_STRONG
    named = A.harmonize_age(None, "Holocene alluvium", "Qal")
    assert named.max_ma == 0.0117 and named.confidence == pytest.approx(
        A.CONF_EXACT * A.NAME_FACTOR
    )
    clash = A.harmonize_age("Jurassic", None, "Qal")
    assert clash.max_name == "Jurassic"
    assert clash.confidence == pytest.approx(A.CONF_EXACT * A.CONFLICT_FACTOR)
    assert "conflicts" in clash.evidence


def test_harmonize_age_reads_description_after_name():
    r = A.harmonize_age(None, None, "Jm", "Morrison Formation (Upper Jurassic)")
    assert (r.max_name, r.evidence) == (
        "Late Jurassic",
        "description: (Upper Jurassic)",
    )
    assert r.confidence == pytest.approx(A.CONF_EXACT * A.NAME_FACTOR)
    assert (
        A.harmonize_age(
            None, "Holocene alluvium", "Qal", "Gravel (Pleistocene)"
        ).max_name
        == "Holocene"
    )
    assert A.harmonize_age("Pliestocene", None, None, None).max_name == "Pleistocene"
    assert (
        A.harmonize_age(None, "Pliestocene gravel", None, None) is None
    )  # typos: age field only


# ---------------------------------------------------------------------------
# GeoMaterial
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expect",
    [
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
        (
            "Andesite dikes",
            "Fine-grained, intermediate-composition intrusive igneous rock",
        ),
        ("Diabase", "Fine-grained, mafic-composition intrusive igneous rock"),
        (
            "Biotite granite",
            "Coarse-grained, felsic-composition intrusive igneous rock",
        ),
        (
            "Quartz diorite",
            "Coarse-grained, intermediate-composition intrusive igneous rock",
        ),
        ("Granite gneiss", "Meta-felsic and intermediate rock"),
        ("Mica schist", "Schist and gneiss, of sedimentary-rock origin"),
        ("Serpentinite", "Meta-ultramafic rock"),
        ("Marble", "Meta-carbonate rock"),
        ("Silty till", "Glacial till, mostly silty"),
        (
            "Outwash sand and gravel",
            "Ice-contact and ice-marginal sediment, mostly coarse-grained",
        ),
        ("Glaciolacustrine clay", "Lacustrine sediment, mostly fine-grained"),
        ("Loess", "Loess"),
        ("Eolian sand", "Dune sand"),
        (
            "Landslide deposits",
            "Debris flows, landslides, and other localized mass-movement sediment",
        ),
        ("Talus", "Colluvium and other widespread mass-movement sediment"),
        ("Artificial fill", '"Made" or human-engineered land'),
        ("Mine tailings", '"Made" or human-engineered land'),
        ("Peat", "Peat and muck"),
        (
            "Volcanic and sedimentary rocks",
            "Sedimentary and extrusive igneous material",
        ),
        ("Lahar deposits", "Volcanic mass flow"),
    ],
)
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
    for raw, conf, score in [
        ("Alluvial sediment", "High", 0.95),
        ("Loess", "Low", 0.6),
        ("Mostly sandstone", None, 0.9),
    ]:
        r = G.harmonize_geomaterial(
            {
                "schema_family": "gems",
                "geomaterial": raw,
                "geomaterial_confidence": conf,
                "name": "Granite",
            }
        )
        assert (r.term.name, r.method, r.confidence) == (raw, "source", score)
    # Case/quote differences still count as the source term.
    r = G.harmonize_geomaterial(
        {
            "schema_family": "gems_partial",
            "geomaterial": "Made or human-engineered land",
        }
    )
    assert r.method == "source" and r.term.hkey == "06.03"


def test_vocabulary_lookup_keys_stay_distinct():
    assert len({G.norm_term(k) for k in G.vocabulary()}) == len(G.vocabulary())


@pytest.mark.parametrize(
    "raw, name, score",
    [
        # GeMS IndentedName instead of the GeoMaterial term.
        (
            "----Volcaniclastic (fragmental) material",
            "Volcaniclastic (fragmental) material",
            0.9,
        ),
        # Comma / hyphen differences.
        (
            "Schist and gneiss of sedimentary rock origin",
            "Schist and gneiss, of sedimentary-rock origin",
            0.9,
        ),
        # GeoMaterialConfidence joined on by an older lookup-table ingest.
        (
            "Alluvial sediment, mostly coarse-grained; high",
            "Alluvial sediment, mostly coarse-grained",
            0.95,
        ),
        ("Mostly mudstone; Low", "Mostly mudstone", 0.6),
        (
            'Made"" or human-engineered land; High',
            '"Made" or human-engineered land',
            0.95,
        ),
    ],
)
def test_gems_geomaterial_formatting_variants_pass_through(raw, name, score):
    r = G.harmonize_geomaterial({"schema_family": "gems", "geomaterial": raw})
    assert (r.term.name, r.method, r.confidence) == (name, "source", score)


def test_legacy_gems_terms_go_through_crosswalk():
    r = G.harmonize_geomaterial(
        {"schema_family": "gems", "geomaterial": "Glacial till-like deposit"}
    )
    assert (r.term.name, r.method, r.confidence) == (
        "Glacial till",
        "rule",
        G.CONF_CROSSWALK,
    )
    r = G.harmonize_geomaterial(
        {"schema_family": "gems", "geomaterial": "Eolian material"}
    )
    assert r.term.name == "Eolian sediment"


def test_ncgmp09_general_lithology_refined_by_name():
    r = G.harmonize_geomaterial(
        {
            "schema_family": "ncgmp09",
            "geomaterial": "Sedimentary rock",
            "name": "Navajo Sandstone",
        }
    )
    assert r.term.name == "Sandstone" and r.method == "rule"
    assert "refined by name" in r.evidence


def test_field_and_name_disagreement_keeps_field_with_penalty():
    r = G.harmonize_geomaterial(
        {
            "schema_family": "nps_gri",
            "geomaterial": "basalt",
            "name": "Navajo Sandstone",
        }
    )
    assert r.term.name == "Mafic-composition lava flows"
    assert r.confidence == pytest.approx(G.CONF_FIELD_RULE * G.DISAGREE_FACTOR)


def test_description_is_last_resort_and_llm_only_when_low():
    unit = {
        "schema_family": None,
        "name": "Kayenta Formation",
        "description": "Reddish-brown siltstone and fine-grained sandstone; ledge forming.",
    }
    r = G.harmonize_geomaterial(unit)
    assert r.term.name == "Sandstone and mudstone" and r.confidence == G.CONF_DESC_RULE

    calls = []

    def fake_llm(u):
        calls.append(u)
        return G.GeoResult(G.term("Mostly mudstone"), "llm", 0.8, "llm: 'siltstone'")

    r = G.harmonize_geomaterial(unit, llm=fake_llm)
    assert (r.term.name, r.method) == ("Mostly mudstone", "llm") and len(calls) == 1

    calls.clear()
    G.harmonize_geomaterial(
        {
            "schema_family": "gems",
            "geomaterial": "Loess",
            "geomaterial_confidence": "Low",
        },
        llm=fake_llm,
    )
    G.harmonize_geomaterial(
        {"schema_family": None, "name": "Alluvium", "description": "x"}, llm=fake_llm
    )
    assert calls == []  # source pass-through and confident rules never call the LLM


def test_ingested_family_rows_harmonise():
    """read_dmu rows from each family's crosswalk feed straight in."""
    ugs = read_dmu.map_rows(
        pd.DataFrame(
            {
                "UnitSymbol": ["Qal", "Tb"],
                "UnitName": ["Alluvium", "Basalt"],
                "Age_Strat": ["Holocene, Historical", "Miocene"],
                "Composition": ["sand", "basalt"],
                "Genesis": ["fluvial", ""],
            }
        ),
        ds.FAMILY_BY_NAME["ugs"],
    )
    for u in ugs:
        u["schema_family"] = "ugs"
    qal, tb = (harmonize_unit(u) for u in ugs)
    assert qal["geomaterial_std"] == "Alluvial sediment, mostly coarse-grained"
    assert (qal["age_max_ma"], qal["age_min_ma"]) == (0.0117, 0)
    assert tb["geomaterial_std"] == "Mafic-composition lava flows"
    assert tb["age_max_name"] == "Miocene"

    gems = read_dmu.map_rows(
        pd.DataFrame(
            [
                {
                    "MapUnit": "Qal",
                    "Name": "Alluvium",
                    "Age": "Holocene",
                    "GeoMaterial": "Alluvial sediment",
                    "GeoMaterialConfidence": "High",
                },
            ]
        ),
        ds.FAMILY_BY_NAME["gems"],
    )
    cols = harmonize_unit({**gems[0], "schema_family": "gems"})
    assert cols["geomaterial_std"] == gems[0]["geomaterial"]
    assert cols["geomaterial_method"] == "source"
    assert set(cols) == set(HARMONIZED_COLUMNS)


def test_needs_review():
    base = harmonize_unit(
        {
            "schema_family": "gems",
            "geomaterial": "Loess",
            "geomaterial_confidence": "Low",
            "age_text": "Pleistocene",
        }
    )
    assert not needs_review(base)  # low source confidence is the author's call
    weak = harmonize_unit(
        {"schema_family": None, "unit_code_raw": "Qx", "description": "sandstone"}
    )
    assert needs_review(weak)
    none = harmonize_unit({"schema_family": None, "name": "Kayenta Formation"})
    assert none["geomaterial_std"] is None and needs_review(none)


MADE = {
    "geomaterial_std": H.MADE_LAND,
    "geomaterial_std_hkey": "06.03",
    "geomaterial_method": "llm",
    "geomaterial_score": 0.9,
    "geomaterial_evidence": "llm: 'fill'",
}


def test_made_land_without_an_age_is_historical():
    cols = harmonize_unit(
        {"schema_family": None, "unit_code_raw": "af", "name": "Artificial fill"}
    )
    assert (cols["geomaterial_std"], cols["age_max_name"], cols["age_score"]) == (
        H.MADE_LAND,
        "Historical",
        H.CONF_MADE_LAND,
    )
    # Over a unit-code prior too; an age in the text still wins.
    assert (
        harmonize_unit({"unit_code_raw": "Qaf", **MADE}, keep_geo=True)["age_max_name"]
        == "Historical"
    )
    assert (
        harmonize_unit({"age_text": "Late Pleistocene", **MADE}, keep_geo=True)[
            "age_max_name"
        ]
        == "Late Pleistocene"
    )
    # An unsure GeoMaterial caps the age, so it stays in review.
    unsure = harmonize_unit({**MADE, "geomaterial_score": 0.3}, keep_geo=True)
    assert unsure["age_score"] == 0.3 and needs_review(unsure)


def test_keep_geo_keeps_stored_geomaterial_without_calling_llm():
    def llm(unit):
        raise AssertionError("LLM called for a kept GeoMaterial")

    cols = harmonize_unit(
        {"schema_family": None, "name": "Alluvium", **MADE}, llm=llm, keep_geo=True
    )
    assert {k: cols[k] for k in MADE} == MADE


def test_water_and_unmapped_need_no_age():
    water = harmonize_unit(
        {"schema_family": None, "unit_code_raw": "w", "name": "Water"}
    )
    assert water["geomaterial_std"] == "Water or ice" and water["age_max_ma"] is None
    ok = {**water, "geomaterial_score": 0.9}
    assert not needs_review(ok)
    assert not needs_review({**ok, "geomaterial_std": "Unmapped area"})
    assert needs_review({**ok, "geomaterial_std": "Alluvial sediment"})


# ---------------------------------------------------------------------------
# LLM step (no network: fake client)
# ---------------------------------------------------------------------------

UNIT = {
    "unit_code_raw": "Jk",
    "name": "Kayenta Formation",
    "age_text": "Early Jurassic",
    "description": "Reddish-brown siltstone with lenses of fine-grained sandstone.",
}


def test_llm_result_validation():
    r = L.to_result(
        {
            "geomaterial": "Mostly mudstone",
            "confidence": 0.9,
            "evidence": ["reddish-brown  SILTSTONE", "invented phrase"],
        },
        UNIT,
    )
    assert (r.term.name, r.method, r.confidence) == ("Mostly mudstone", "llm", 0.9)
    assert "invented" not in r.evidence and "SILTSTONE" in r.evidence

    r = L.to_result(
        {"geomaterial": "Mudstone", "confidence": 1.4, "evidence": ["nope"]}, UNIT
    )
    assert r.confidence == pytest.approx(L.MAX_CONFIDENCE * L.UNVERIFIED_FACTOR)
    assert (
        L.to_result({"geomaterial": "Granite", "confidence": 0.9, "evidence": []}, UNIT)
        is None
    )


class _FakeMessages:
    def __init__(self, payload, stop_reason="end_turn"):
        self.payload, self.stop_reason, self.kwargs = payload, stop_reason, None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(
            stop_reason=self.stop_reason,
            content=[SimpleNamespace(type="text", text=json.dumps(self.payload))],
            # The vocabulary prompt comes from the cache after the first call.
            usage=SimpleNamespace(
                input_tokens=100, cache_read_input_tokens=10_000, output_tokens=50
            ),
        )


def _fake_client(msgs):
    return SimpleNamespace(beta=SimpleNamespace(messages=msgs))


def test_claude_classifier_request_shape():
    msgs = _FakeMessages(
        {
            "geomaterial": "Mostly mudstone",
            "confidence": 0.85,
            "evidence": ["siltstone with lenses of fine-grained sandstone"],
        }
    )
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
    assert kw["max_tokens"] == 4096
    # Opus: $4 / M input (cache reads at 0.1x), $20 / M output.
    assert clf.api_equivalent_usd == pytest.approx(((100 + 1_000) * 4 + 50 * 20) / 1e6)


def test_claude_classifier_refusal_returns_none():
    clf = L.ClaudeClassifier(
        client=_fake_client(_FakeMessages({}, stop_reason="refusal"))
    )
    assert clf(UNIT) is None and clf.failures == 1


class _FakeRun:
    """Stands in for subprocess.run; replays `claude -p --output-format json` results."""

    def __init__(self, *outputs):
        self.outputs, self.calls = list(outputs), []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        out = self.outputs.pop(0)
        stdout = out if isinstance(out, str) else json.dumps(out)
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")


def _cc_ok(payload, cost=0.01):
    return {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "api_error_status": None,
        "result": json.dumps(payload),
        "structured_output": payload,
        "total_cost_usd": cost,
    }


def test_claude_code_classifier_runs_claude_p_without_tools(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    run = _FakeRun(
        _cc_ok(
            {
                "geomaterial": "Mostly mudstone",
                "confidence": 0.85,
                "evidence": ["siltstone with lenses of fine-grained sandstone"],
            }
        )
    )
    clf = L.ClaudeCodeClassifier(run=run)
    r = clf(UNIT)
    assert (r.term.name, r.method, r.confidence) == ("Mostly mudstone", "llm", 0.85)
    cmd, kw = run.calls[0]

    def flag(name):
        return cmd[cmd.index(name) + 1]

    assert (
        cmd[:2] == ["claude", "-p"] and "--bare" not in cmd
    )  # --bare ignores the plan login
    assert flag("--model") == "claude-opus-5-5" and flag("--tools") == ""
    assert (
        len(json.loads(flag("--json-schema"))["properties"]["geomaterial"]["enum"])
        == 101
    )
    assert "Mostly carbonate rock" in flag("--system-prompt")
    assert "Kayenta Formation" in kw["input"]
    assert "ANTHROPIC_API_KEY" not in kw["env"]
    assert clf.api_equivalent_usd == pytest.approx(0.01)


def test_claude_code_classifier_failures():
    clf = L.ClaudeCodeClassifier(
        run=_FakeRun(
            {
                "type": "result",
                "subtype": "error_max_turns",
                "is_error": True,
                "result": "x",
            },
            "not json",
        )
    )
    assert clf(UNIT) is None and clf(UNIT) is None and clf.failures == 2

    # A run of failures (e.g. the plan's usage limit) stops instead of draining the queue.
    clf = L.ClaudeCodeClassifier(run=_FakeRun(*["boom"] * 5))
    for _ in range(4):
        assert clf(UNIT) is None
    with pytest.raises(RuntimeError, match="5 times in a row"):
        clf(UNIT)

    # Login problems stop at once.
    clf = L.ClaudeCodeClassifier(
        run=_FakeRun(
            {
                "type": "result",
                "subtype": "success",
                "is_error": True,
                "api_error_status": 401,
                "result": "Invalid API key · Please run /login",
            }
        )
    )
    with pytest.raises(RuntimeError, match="401"):
        clf(UNIT)


def test_llm_backend_flag_picks_classifier(monkeypatch):
    args = SimpleNamespace(
        llm=True, llm_backend="claude-code", model="claude-opus-5-5", effort="low"
    )
    assert isinstance(hu._llm(args), L.ClaudeCodeClassifier)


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
    rows = [
        {"map_unit_id": i, "schema_family": f, "archetype": "A"}
        for i, f in enumerate(["gems"] * 50 + ["ugs"] * 10)
    ]
    a = ev.stratified_sample(rows, n=10, seed=1)
    assert [r["map_unit_id"] for r in a] == [
        r["map_unit_id"] for r in ev.stratified_sample(rows, 10, 1)
    ]
    assert {r["schema_family"] for r in a} == {"gems", "ugs"}


def test_parent_match():
    t = G.term
    assert ev.parent_match(
        t("Alluvial sediment"), t("Alluvial sediment, mostly coarse-grained")
    )
    assert ev.parent_match(t("Glacial till"), t("Alluvial sediment"))  # siblings
    assert not ev.parent_match(t("Sandstone"), t("Alluvial sediment"))


def test_score_and_metrics(tmp_path):
    rows = [
        {
            "map_unit_id": "1",
            "schema_family": "gems",
            "archetype": "A",
            "geomaterial": "Alluvial sediment",
            "age_text": "Holocene",
            "gold_geomaterial": "Alluvial sediment",
            "gold_age_text": "late Holocene",
        },
        {
            "map_unit_id": "2",
            "schema_family": "",
            "archetype": "C",
            "name": "Alluvium",
            "age_text": "Pleistocene",
            "gold_geomaterial": "Alluvial sediment, mostly fine-grained",
            "gold_age_max_ma": "1.0",
            "gold_age_min_ma": "0.5",
        },
        {
            "map_unit_id": "3",
            "schema_family": "",
            "archetype": "C",
            "name": "Kayenta Formation",
            "age_text": "Triassic",
            "gold_geomaterial": "Sandstone",
            "gold_age_text": "Early Jurassic",
        },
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


@pytest.mark.parametrize(
    "method,score,expect",
    [
        ("llm", 0.7, "llm/accepted"),
        ("llm", 0.69, "llm/review"),
        ("llm", None, "llm/review"),
        ("rule", 0.95, "rule/accepted"),
        ("rule", 0.5, "rule/review"),
        ("source", 0.6, "source"),
        ("manual", 1.0, None),
        (None, None, None),
    ],
)
def test_method_stratum(method, score, expect):
    assert (
        ev.method_stratum({"geomaterial_method": method, "geomaterial_score": score})
        == expect
    )


def test_allocate_shares():
    big = dict.fromkeys(ev.METHOD_QUOTAS, 5000)
    assert ev.allocate_shares(big, 100, ev.METHOD_QUOTAS) == {
        "llm/accepted": 25,
        "llm/review": 25,
        "rule/accepted": 25,
        "rule/review": 15,
        "source": 10,
    }
    assert sum(ev.allocate_shares(big, 10, ev.METHOD_QUOTAS).values()) == 10
    # A stratum too small for its share passes the rest on; unknown strata get nothing.
    q = ev.allocate_shares(
        {**big, "rule/review": 4, "none": 900}, 100, ev.METHOD_QUOTAS
    )
    assert q["rule/review"] == 4 and sum(q.values()) == 100 and "none" not in q
    assert sum(ev.allocate_shares({"source": 3}, 100, ev.METHOD_QUOTAS).values()) == 3


def _method_rows():
    rows, i = [], 0
    for method, score, n in [
        ("llm", 0.8, 40),
        ("llm", 0.5, 40),
        ("rule", 0.9, 40),
        ("rule", 0.4, 40),
        ("source", 0.95, 40),
        (None, None, 40),
        ("manual", 1.0, 5),
    ]:
        for _ in range(n):
            rows.append(
                {
                    "map_unit_id": f"u{i:03d}",
                    "geomaterial_method": method,
                    "geomaterial_score": score,
                }
            )
            i += 1
    return rows


def test_stratified_sample_by_method():
    rows = _method_rows()
    a = ev.stratified_sample(rows, n=20, seed=3, by="method")
    assert len(a) == 20
    assert {ev.method_stratum(r) for r in a} == set(
        ev.METHOD_QUOTAS
    )  # no 'none' or manual
    # Same seed, same units, whatever order the rows come in.
    b = ev.stratified_sample(list(reversed(rows)), n=20, seed=3, by="method")
    assert sorted(r["map_unit_id"] for r in a) == sorted(r["map_unit_id"] for r in b)


def test_strata_sidecar_and_weighted_metrics(tmp_path):
    rows = _method_rows()
    picked = [
        r for r in rows if r["map_unit_id"] in ("u000", "u001", "u040", "u080", "u160")
    ]
    sample = tmp_path / "s.csv"
    ev.write_sample(picked, sample)
    ev.write_strata(sample, picked, ev.strata_sizes(rows, "method"), "method")
    strata = ev.read_strata(sample)
    assert strata["population"] == {
        "llm/accepted": 40,
        "llm/review": 40,
        "rule/accepted": 40,
        "rule/review": 40,
        "source": 40,
    }
    assert strata["units"]["u040"] == "llm/review"
    assert (
        "geomaterial_method" not in sample.read_text().splitlines()[0]
    )  # labelling stays blind
    assert ev.read_strata(tmp_path / "other.csv") is None

    # Stored answers: llm/accepted 1 of 2 right, llm/review wrong, rule/accepted and source right.
    def stored(term):
        return {"geomaterial_std": term, "geomaterial_method": "x", "age_max_ma": None}

    labels = [
        {"map_unit_id": u, "gold_geomaterial": "Sandstone"}
        for u in ("u000", "u001", "u040", "u080", "u160")
    ]
    got = {
        "u000": stored("Sandstone"),
        "u001": stored("Mudstone"),
        "u040": stored("Mudstone"),
        "u080": stored("Sandstone"),
        "u160": stored("Sandstone"),
    }
    m = ev.metrics(ev.score_rows(labels, stored=got), strata)
    assert m["by_sample_stratum"]["llm/accepted"]["geomaterial_exact"] == 0.5
    assert m["by_sample_stratum"]["llm/accepted"]["population"] == 40
    # Weighted by population (40 each): answered (0.5 + 0 + 1 + 1) / 4; accepted (0.5 + 1 + 1) / 3.
    assert m["weighted"]["answered"]["geomaterial_exact"] == 0.625
    assert m["weighted"]["accepted"]["geomaterial_exact"] == pytest.approx(
        0.833, abs=1e-3
    )
    assert m["targets"]["geomaterial_exact>=0.85"] is False


def test_score_rows_stored_misses_count_as_unanswered():
    (r,) = ev.score_rows(
        [{"map_unit_id": "gone", "gold_geomaterial": "Sandstone"}], stored={}
    )
    assert r["geo_exact"] is False and r["pred_geomaterial_std"] is None


def test_evaluate_stored_and_llm_conflict(tmp_path):
    args = SimpleNamespace(stored=True, llm=True, path=tmp_path / "s.csv")
    with pytest.raises(SystemExit, match="--stored"):
        hu.cmd_evaluate(args)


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
    cols = harmonize_unit(
        {"schema_family": None, "name": "Alluvium", "age_text": "Holocene"}
    )
    conn = _RecordingConn()
    hu._update(conn, "u1", cols, keep_geo=True, keep_age=False)
    sql, params = conn.calls[0]
    assert "geomaterial_std" not in sql and "age_max_ma = :age_max_ma" in sql
    assert params["id"] == "u1" and params["age_max_ma"] == 0.0117


def test_update_marks_llm_answers():
    cols = harmonize_unit({"schema_family": None, "name": "Alluvium"})
    conn = _RecordingConn()
    hu._update(conn, "u1", cols, keep_geo=False, keep_age=False, llm_answered=True)
    hu._update(conn, "u2", cols, keep_geo=False, keep_age=False)
    assert "geomaterial_llm_at = NOW()" in conn.calls[0][0]
    assert "geomaterial_llm_at" not in conn.calls[1][0]


def test_answer_tracker():
    t = hu._AnswerTracker(lambda unit: None if unit.get("fail") else "res")
    t({"fail": True})
    assert t.answered is False
    t({})
    assert t.answered is True


def _queue(path):
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def test_update_review_keeps_one_row_per_unit(tmp_path):
    q = tmp_path / "queue.csv"

    def row(uid, name):
        return {"map_unit_id": uid, "name": name, "geomaterial_std": "Sediment"}

    assert hu.update_review([], ["x"], q) == 0 and not q.exists()

    assert (
        hu.update_review(
            [row("u1", "A"), row("u2", "B"), row("u3", "C")], ["u1", "u2", "u3"], q
        )
        == 3
    )
    df = _queue(q)
    df.loc[df.map_unit_id == "u2", "manual_geomaterial"] = "Mostly mudstone"
    df.to_csv(q, index=False)

    # Second run over u1-u3 and a new u4: u1 updated in place, u2 (reviewed) and
    # u3 (no longer needs review) handled, u4 added, u5 (not processed) untouched.
    with open(q, "a", newline="") as fh:
        fh.write("u5,,,,E" + "," * (len(hu.REVIEW_COLUMNS) - 5) + "\n")
    n = hu.update_review(
        [row("u1", "A2"), row("u2", "B2"), row("u4", "D")], ["u1", "u2", "u3", "u4"], q
    )
    df = _queue(q)
    assert n == 3
    assert list(df.map_unit_id) == ["u1", "u2", "u5", "u4"]
    assert df.set_index("map_unit_id").loc["u1", "name"] == "A2"
    u2 = df.set_index("map_unit_id").loc["u2"]
    assert (u2["name"], u2["manual_geomaterial"]) == ("B2", "Mostly mudstone")

    # A reviewed unit stays even once it no longer needs review.
    hu.update_review([], ["u2"], q)
    assert "u2" in set(_queue(q).map_unit_id)


def test_update_review_collapses_old_append_only_duplicates(tmp_path):
    q = tmp_path / "queue.csv"
    pd.DataFrame(
        [
            {"map_unit_id": "u1", "name": "old", "manual_geomaterial": "Sandstone"},
            {"map_unit_id": "u1", "name": "newer"},
        ],
        columns=hu.REVIEW_COLUMNS,
    ).to_csv(q, index=False)
    hu.update_review([], [], q)
    df = _queue(q)
    assert len(df) == 1 and (df.name[0], df.manual_geomaterial[0]) == (
        "newer",
        "Sandstone",
    )


def test_review_roundtrip_and_manual_validation(tmp_path):
    q = tmp_path / "queue.csv"
    cols = harmonize_unit({"schema_family": None, "name": "Kayenta Formation"})
    hu.update_review(
        [{"map_unit_id": "u1", "name": "Kayenta Formation", **cols}], ["u1"], q
    )
    hu.update_review([{"map_unit_id": "u2", "name": "Moenave", **cols}], ["u2"], q)
    df = pd.read_csv(q, dtype=str, keep_default_na=False)
    assert list(df.columns) == list(hu.REVIEW_COLUMNS)
    df.loc[0, "manual_geomaterial"] = "Mostly mudstone"
    df.loc[0, "manual_age_text"] = "Early Jurassic"
    df.to_csv(q, index=False)

    reviewed = hu.read_review(q)
    assert list(reviewed) == ["u1"]
    m = hu.manual_columns(reviewed["u1"])
    assert (m["geomaterial_std"], m["geomaterial_method"], m["geomaterial_score"]) == (
        "Mostly mudstone",
        "manual",
        1.0,
    )
    assert (m["age_max_ma"], m["age_min_ma"], m["age_method"]) == (
        201.4,
        174.7,
        "manual",
    )

    with pytest.raises(ValueError):
        hu.manual_columns({"manual_geomaterial": "Granite"})
    with pytest.raises(ValueError):
        hu.manual_columns({"manual_age_text": "old"})
