"""Schema-v1 records -> what RockTalk stores and serves (#236): nlp/record.py."""

from __future__ import annotations

from typing import get_args

import pytest

from api.models import Environment, HazardType
from nlp import record as REC
from nlp import rules as R
from nlp.labelstudio import prediction

QTDL = (
    "Gravel and sand; clasts derived from Tertiary volcanic and granitic rocks. "
    "Thickness estimated to be between 5 and 10 ft. Age is Pleistocene. Unit is "
    "susceptible to periodic flooding. Deposited by streams."
)
DAKOTA = (
    "Fluvial, deltaic, and marginal marine deposits. Includes the Lytle Sandstone "
    "(approximately 11 m thick) at the base. Total thickness ranges from 53 to 70 m."
)


@pytest.mark.parametrize(
    "quote, lo, hi, qualifier",
    [
        ("ranges from 53 to 70 m", 53.0, 70.0, "range"),
        ("between 5 and 10 ft", 1.524, 3.048, "range"),
        ("as much as 5 m thick", None, 5.0, "at_most"),
        ("up to 2 to 3 m", None, 3.0, "at_most"),
        ("at least 30 ft", 9.144, None, "at_least"),
        ("about 12 m", 12.0, 12.0, "about"),
        ("1,200 ft thick", 365.76, 365.76, "exact"),
        ("10-30m", 10.0, 30.0, "range"),
        ("10–30 m", 10.0, 30.0, "range"),
        ("3 m (10 ft) thick", 3.0, 3.0, "exact"),  # the conversion after it is ignored
        ("5 ft to 10 ft", 1.524, 3.048, "range"),
        ("70 to 53 m", 53.0, 70.0, "range"),
        ("less than 1 m", None, 1.0, "at_most"),
        # The cues and forms shared with the dataset's reader (rules.LEN_CUES).
        ("no more than 5 m", None, 5.0, "at_most"),  # not "more than"
        ("in excess of 30 m", 30.0, None, "at_least"),
        ("2 m or more", 2.0, None, "at_least"),
        ("2 m or less", None, 2.0, "at_most"),
        ("some 30 m", 30.0, 30.0, "about"),
        ("averages 5 m", 5.0, 5.0, "about"),
        ("3 or 4 m", 3.0, 4.0, "range"),
        (".5 m", 0.5, 0.5, "exact"),
        ("1 inch", 0.025, 0.025, "exact"),
        ("thunder 5 m", 5.0, 5.0, "exact"),  # "under" inside a word is no cue
        ("0 to about 180 meters (0–600 ft)", 0.0, 180.0, "range"),
        ("10 to approximately 20 ft", 3.048, 6.096, "range"),
    ],
)
def test_parse_thickness(quote, lo, hi, qualifier):
    assert REC.parse_thickness(quote) == REC.Thickness(lo, hi, qualifier)


def test_read_length_keeps_what_was_written():
    n = REC.read_length("averages 5 to 10 ft thick")
    assert (n.ranged, n.cue, n.unit) == (True, "average", "ft")
    assert (round(n.lo, 4), round(n.hi, 4)) == (1.524, 3.048)
    assert REC.read_length("2 m plus").cue == "min"
    assert REC.read_length("about 2 m plus").cue == "approx"  # the cue before wins
    assert REC.read_length("6 in. thick").unit == "in"
    # the compounds rules-v2 marks
    assert REC.parse_thickness("30-foot-thick") == REC.Thickness(9.144, 9.144, "exact")
    assert REC.parse_thickness("400- to 600-m-thick") == REC.Thickness(
        400.0, 600.0, "range"
    )
    assert REC.parse_thickness("2-4-m-thick") == REC.Thickness(2.0, 4.0, "range")
    assert REC.parse_thickness("several meters thick") is None


@pytest.mark.parametrize(
    "quote", ["a few meters", "thick", "", None, "5 beds", "10,5 m"]
)
def test_parse_thickness_needs_a_length(quote):
    assert REC.parse_thickness(quote) is None


def test_locate_uses_offsets_when_they_hold_the_quote():
    assert REC.locate("sand", QTDL, 11, 15) == (11, 15)
    # Wrong offsets: found by search instead.
    assert REC.locate("sand", QTDL, 0, 4) == (11, 15)


@pytest.mark.parametrize(
    "quote, text, span",
    [
        ("GRAVEL  and   sand", "Gravel and sand", (0, 15)),
        ("aggradation", "the aggra-\n dation terrace", (4, 18)),  # line-break hyphen
        ("fine-grained", "fine- grained sand", (0, 13)),
        ("12-30 ka", "about 12–30 ka ago", (6, 14)),  # en dash
        ("Stream’s bed", "a stream's bed", (2, 14)),
    ],
)
def test_locate_normalises_case_space_dashes(quote, text, span):
    assert REC.locate(quote, text) == span


def test_locate_misses():
    assert REC.locate("granite", QTDL) is None
    assert REC.locate("", QTDL) is None
    assert REC.locate("   ", QTDL) is None


def test_sentence_is_the_clause_around_the_quote():
    s, e = REC.locate("between 5 and 10 ft", QTDL)
    assert REC.sentence(QTDL, s, e) == "Thickness estimated to be between 5 and 10 ft."
    s, e = REC.locate("Gravel", QTDL)
    assert REC.sentence(QTDL, s, e) == "Gravel and sand;"
    t = "Silt, ca. 12 ka. Thick-bedded."
    assert REC.sentence(t, 0, 4) == "Silt, ca. 12 ka."


def _record(**fields):
    return {"scheme_version": "1", **fields}


def test_summarise_keeps_values_found_in_the_text():
    rec = _record(
        geomaterial="Sand and gravel of unspecified origin",
        lithology=[{"quote": "Gravel and sand", "role": "dominant"}],
        clast=[{"quote": "Tertiary volcanic and granitic rocks"}],
        thickness=[{"quote": "between 5 and 10 ft", "kind": "total"}],
        age=[{"quote": "Pleistocene", "certainty": "stated"}],
        deposition=[
            {
                "quote": "Deposited by streams",
                "environment": ["fluvial"],
                "basis": "stated",
            }
        ],
        hazard=[{"quote": "susceptible to periodic flooding", "type": "flooding"}],
    )
    s = REC.summarise(rec, QTDL)
    assert s.dropped == []
    assert s.kept == 7
    assert s.geomaterial["term"] == "Sand and gravel of unspecified origin"
    assert s.geomaterial["sentence"] == "Gravel and sand;"
    assert (s.thickness_min_m, s.thickness_max_m) == (1.524, 3.048)
    assert s.age["max_name"] == "Pleistocene" and s.age["max_ma"] == 2.58
    assert s.environments == ["fluvial"]
    assert s.hazard_types == ["flooding"]
    assert s.hazards[0]["sentence"] == "Unit is susceptible to periodic flooding."


def test_summarise_drops_what_the_text_doesnt_say():
    """A model's invented quote, an unknown term, a quote with no number."""
    rec = _record(
        geomaterial="Coarse-grained, felsic-composition intrusive igneous rock",
        lithology=[{"quote": "granite", "role": "dominant"}],  # not in the text
        thickness=[{"quote": "Thickness estimated"}],  # no length
        age=[{"quote": "Miocene"}],  # not in the text
        deposition=[{"quote": "Deposited by streams", "environment": ["riverine"]}],
        hazard=[{"quote": "periodic flooding", "type": "inundation"}],
    )
    s = REC.summarise(rec, QTDL)
    assert s.kept == 0
    assert s.geomaterial is None and s.age is None and s.thickness is None
    assert s.deposition == [] and s.hazards == []
    why = {d["field"]: d["why"] for d in s.dropped}
    assert why["lithology"] == "quote not in text"
    assert why["geomaterial"] == "no lithology quote in the text"
    assert why["thickness"] == "no length read from the quote"
    assert "vocabulary" in why["deposition"] and "hazard type" in why["hazard"]


def test_a_geomaterial_needs_a_vocabulary_term():
    s = REC.summarise(
        _record(
            geomaterial="Gravelly stuff",
            lithology=[{"quote": "Gravel", "role": "dominant"}],
        ),
        QTDL,
    )
    assert s.geomaterial is None
    assert s.dropped == [
        {
            "field": "geomaterial",
            "quote": "Gravelly stuff",
            "why": "not a GeoMaterial term",
        }
    ]


def test_geomaterial_falls_back_to_the_dominant_lithology_term():
    rec = _record(
        lithology=[
            {
                "quote": "sand",
                "role": "subordinate",
                "geomaterial": "Silt and clay of unspecified origin",
            },
            {
                "quote": "Gravel",
                "role": "dominant",
                "geomaterial": "Alluvial sediment, mostly coarse-grained",
            },
        ]
    )
    s = REC.summarise(rec, QTDL)
    assert s.geomaterial["term"] == "Alluvial sediment, mostly coarse-grained"
    assert s.geomaterial["quote"] == "Gravel"


def test_thickness_of_a_part_isnt_the_units():
    rec = _record(
        thickness=[
            {"quote": "approximately 11 m thick", "part": "Lytle Sandstone"},
            {"quote": "ranges from 53 to 70 m", "kind": "total"},
        ]
    )
    s = REC.summarise(rec, DAKOTA)
    assert (s.thickness_min_m, s.thickness_max_m) == (53.0, 70.0)
    assert [v["part"] for v in s.thickness["values"]] == ["Lytle Sandstone", None]


def test_thickness_range_covers_every_statement():
    t = "Typically 2 to 3 m thick; locally as much as 10 m thick."
    s = REC.summarise(
        _record(
            thickness=[{"quote": "2 to 3 m thick"}, {"quote": "as much as 10 m thick"}]
        ),
        t,
    )
    assert (s.thickness_min_m, s.thickness_max_m) == (2.0, 10.0)
    s = REC.summarise(_record(thickness=[{"quote": "as much as 10 m thick"}]), t)
    assert (s.thickness_min_m, s.thickness_max_m) == (None, 10.0)


def test_age_is_the_envelope_of_the_stated_ages():
    t = "Late Pleistocene alluvium, about 12-30 ka, overlying Holocene silt."
    s = REC.summarise(
        _record(age=[{"quote": "Late Pleistocene"}, {"quote": "Holocene"}]), t
    )
    assert s.age["max_name"] == "Late Pleistocene" and s.age["min_name"] == "Holocene"
    assert s.age["min_ma"] == 0.0 and len(s.age["values"]) == 2


def test_summary_json_is_what_the_api_serves():
    s = REC.summarise(
        _record(hazard=[{"quote": "periodic flooding", "type": "flooding"}]), QTDL
    )
    assert set(s.as_json()) == {
        "geomaterial",
        "age",
        "thickness",
        "deposition",
        "hazards",
    }


def test_a_bad_record_shape_reads_as_empty():
    s = REC.summarise(
        {"age": "Pleistocene", "thickness": [3, None], "lithology": {}}, QTDL
    )
    assert s.kept == 0 and s.age is None and s.thickness is None


def test_record_from_label_studio_prediction():
    """The rules' pre-annotations, as Label Studio has them (nlp.labelstudio)."""
    pred = prediction(R.suggest(QTDL), "rules-v1")
    rec = REC.record_from_ls(QTDL, pred["result"])
    assert rec["scheme_version"] == REC.SCHEME_VERSION
    assert [x["quote"] for x in rec["clast"]] == [
        "Tertiary volcanic and granitic rocks"
    ]
    assert rec["hazard"][0]["type"] == "flooding"
    assert rec["deposition"][0]["environment"] == ["fluvial"]
    # The unit's lithology is the gravel and sand, not the granitic clasts.
    assert rec["geomaterial"] == "Sand and gravel of unspecified origin"
    s = REC.summarise(rec, QTDL)
    assert s.dropped == []
    assert s.geomaterial["term"] == "Sand and gravel of unspecified origin"


def test_record_from_ls_reads_choices_relations_taxonomy_and_scores():
    text = "Includes the Lytle Sandstone (approximately 11 m thick). Fluvial sand."
    result = [
        {
            "id": "r0",
            "from_name": "label",
            "to_name": "text",
            "type": "labels",
            "score": 0.9,
            "value": {
                "start": 13,
                "end": 28,
                "text": "Lytle Sandstone",
                "labels": ["PART"],
            },
        },
        {
            "id": "r1",
            "from_name": "label",
            "to_name": "text",
            "type": "labels",
            "score": 0.8,
            "value": {
                "start": 30,
                "end": 54,
                "text": "approximately 11 m thick",
                "labels": ["THICKNESS"],
            },
        },
        {
            "id": "r1",
            "from_name": "thickness_kind",
            "to_name": "text",
            "type": "choices",
            "value": {"start": 30, "end": 54, "choices": ["total"]},
        },
        {"type": "relation", "from_id": "r1", "to_id": "r0", "labels": ["applies_to"]},
        {
            "id": "r2",
            "from_name": "label",
            "to_name": "text",
            "type": "labels",
            "score": 0.7,
            "value": {
                "start": 57,
                "end": 64,
                "text": "Fluvial",
                "labels": ["DEPOSITION"],
            },
        },
        {
            "id": "r2",
            "from_name": "environment",
            "to_name": "text",
            "type": "choices",
            "value": {"choices": ["fluvial"]},
        },
        {
            "id": "r3",
            "from_name": "label",
            "to_name": "text",
            "type": "labels",
            "score": 0.65,
            "value": {"start": 65, "end": 69, "text": "sand", "labels": ["LITHOLOGY"]},
        },
        {
            "id": "r3",
            "from_name": "role",
            "to_name": "text",
            "type": "choices",
            "value": {"choices": ["dominant"]},
        },
        {
            "id": "doc",
            "from_name": "geomaterial",
            "to_name": "text",
            "type": "taxonomy",
            "value": {
                "taxonomy": [
                    [
                        "Sedimentary material",
                        "Sediment",
                        "Clastic sediment",
                        "Alluvial sediment",
                    ]
                ]
            },
        },
        {
            "id": "f",
            "from_name": "flags",
            "to_name": "text",
            "type": "choices",
            "value": {"choices": ["needs a second look"]},
        },
    ]
    rec = REC.record_from_ls(text, result)
    assert rec["thickness"] == [
        {
            "quote": "approximately 11 m thick",
            "start": 30,
            "end": 54,
            "score": 0.8,
            "kind": "total",
            "part": "Lytle Sandstone",
        }
    ]
    assert rec["deposition"][0]["environment"] == ["fluvial"]
    assert rec["lithology"][0]["role"] == "dominant"
    assert rec["geomaterial"] == "Alluvial sediment"  # the taxonomy's leaf
    assert rec["flags"] == ["needs a second look"]
    s = REC.summarise(rec, text)
    assert (
        s.thickness["min_m"] is None and s.thickness["max_m"] is None
    )  # only a part's
    assert REC.score_of(s, rec) == 0.65


def test_record_vocabularies_match_the_api():
    """The API repeats them (its image has no rocktalk/nlp)."""
    assert list(get_args(Environment)) == list(
        dict.fromkeys(e for e, _ in R.ENVIRONMENTS)
    )
    assert list(get_args(HazardType)) == list(R.HAZARD_TYPES)
    assert set(get_args(Environment)) == REC.ENVIRONMENTS
