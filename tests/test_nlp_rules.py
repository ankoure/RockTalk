"""Rule pre-annotations for hand-labelling (#245) and the Label Studio config (#244).

No DB, no network. The example descriptions are public-domain rows from the
corpus (#232).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

from nlp import ls_tasks
from nlp import labelstudio as LS
from nlp import rules as R

DAKOTA = (
    "Fluvial, deltaic, and marginal marine deposits composed of light-gray and tan sandstone, "
    "carbonaceous shale, shaly sandstone, coal, and chert-pebble conglomerate. The lower part "
    "includes the Lytle Sandstone, a white, fine- to coarse-grained sandstone with variegated clay "
    "and pebbly beds (approximately 11 m thick), and the Glencairn Shale, which consists of "
    "olive-brown thin-bedded sandstone, gray and black shale, and clay (approximately 7.5 m thick). "
    "Total thickness of the Dakota Group ranges from 53 to 70 m (Taylor, 1975)."
)
QTDL = (
    "Unconsolidated, little-weathered gravel and sand flanking Little Washougal River; as much as "
    "5 m thick. Gravel is poorly sorted, composed of subangular to well-rounded clasts derived from "
    "Tertiary volcanic and granitic rocks of Cascade Range, Columbia River Basalt Group, and "
    "Troutdale Formation."
)
QT = (
    "Topographic benches less than 10.5 ft above modern stream channel of Core Creek. Thickness "
    "estimated to be between 5 and 10 ft. Age is Pleistocene. Area may be susceptible to periodic "
    "flooding."
)
TUC = (
    "A well-indurated, sandy cobble conglomerate is nonconformable upon the garnetiferous quartz "
    "monzonite of Pine Canyon. Cobble clasts include pink felsite, quartzite, and rare diabase. "
    "The general poor sorting and lack of marine fossils or of trace fossils suggest that this unit "
    "is nonmarine."
)


def spans(text, label=None):
    return [s for s in R.suggest(text).spans if label is None or s.label == label]


def texts(text, label):
    return [s.text for s in spans(text, label)]


@pytest.mark.parametrize("text", [DAKOTA, QTDL, QT, TUC])
def test_offsets_point_into_the_text(text):
    for s in spans(text):
        assert text[s.start : s.end] == s.text and s.text.strip() == s.text


def test_dakota_deposition_thickness_and_parts():
    dep = spans(DAKOTA, "DEPOSITION")
    assert dep[0].text == "Fluvial, deltaic, and marginal marine"
    assert dep[0].choices["environment"] == ["fluvial", "deltaic", "marginal marine"]
    thick = spans(DAKOTA, "THICKNESS")
    assert [t.text for t in thick] == [
        "approximately 11 m thick",
        "approximately 7.5 m thick",
        "ranges from 53 to 70 m",
    ]
    assert thick[2].choices["thickness_kind"] == ["total"]
    assert texts(DAKOTA, "PART") == ["lower part", "Lytle Sandstone", "Glencairn Shale"]
    sugg = R.suggest(DAKOTA)
    linked = {(sugg.spans[a].text, sugg.spans[b].text) for a, b in sugg.relations}
    assert linked == {
        ("approximately 11 m thick", "Lytle Sandstone"),
        ("approximately 7.5 m thick", "Glencairn Shale"),
    }
    lith = spans(DAKOTA, "LITHOLOGY")
    assert lith[0].text == "sandstone" and lith[0].choices["role"] == ["dominant"]
    assert "chert-pebble conglomerate" in [s.text for s in lith]
    assert not any("Lytle" in s.text or "Glencairn" in s.text for s in lith)


def test_qtdl_clasts_are_not_the_unit():
    assert texts(QTDL, "CLAST") == [
        "Tertiary volcanic and granitic rocks of Cascade Range, "
        "Columbia River Basalt Group, and Troutdale Formation"
    ]
    assert texts(QTDL, "AGE") == []  # "Tertiary" dates the source rocks
    assert "granitic" not in " ".join(texts(QTDL, "LITHOLOGY"))
    assert texts(QTDL, "THICKNESS") == ["as much as 5 m thick"]
    assert spans(QTDL, "THICKNESS")[0].choices["thickness_kind"] == ["maximum"]
    assert texts(QTDL, "CONSOLIDATION") == ["Unconsolidated"]


def test_qt_height_above_stream_is_not_thickness():
    assert texts(QT, "THICKNESS") == ["between 5 and 10 ft"]
    assert texts(QT, "AGE") == ["Pleistocene"]
    hz = spans(QT, "HAZARD")
    assert hz[0].text == "susceptible to periodic flooding" and hz[0].choices[
        "hazard_type"
    ] == ["flooding"]


def test_tuc_negation_inference_and_clasts():
    dep = spans(TUC, "DEPOSITION")
    assert [d.text for d in dep] == [
        "nonmarine"
    ]  # not the "marine" of "lack of marine fossils"
    assert dep[0].choices["basis"] == ["inferred"]
    assert texts(TUC, "CLAST") == ["pink felsite, quartzite, and rare diabase"]
    assert texts(TUC, "CONSOLIDATION") == ["well-indurated"]
    lith = texts(TUC, "LITHOLOGY")
    assert lith == [
        "sandy cobble conglomerate"
    ]  # the quartz monzonite is the unit below


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "Gravel (late Pleistocene to Holocene) of the valley.",
            ["late Pleistocene to Holocene"],
        ),
        ("Deposits of early Late Devonian age.", ["early Late Devonian"]),
        ("Older alluvium (Middle? Pleistocene).", ["Middle? Pleistocene"]),
        ("Present in kames and kame terraces.", []),  # "Present" is not an age here
        ("recent work by Smith and others.", []),
        ("Alluvium (Recent).", ["Recent"]),
        ("Peat dated at 8,500 ± 120 yr B.P. by radiocarbon.", ["8,500 ± 120 yr B.P."]),
        ("Accumulated about 12–30 ka.", ["about 12–30 ka"]),
        ("Flooded every 5 years.", []),
    ],
)
def test_age(text, expected):
    assert texts(text, "AGE") == expected


def test_numeric_age_method():
    s = spans("A K-Ar age of 90.9 ±2 Ma (biotite) was reported.", "AGE")
    assert s[0].choices["age_method"] == ["K-Ar"]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Beds 1 to 3 m thick.", []),
        ("Clasts as much as 2 m in diameter.", []),
        ("Terrace about 3 m above the creek.", []),
        ("A 1 ft to 2 ft thick deposit.", ["1 ft to 2 ft thick"]),
        ("Thickness as much as 900 m (2,950 ft).", ["as much as 900 m (2,950 ft)"]),
        (
            "Less than 3m (10 ft) thick, crudely stratified.",
            ["Less than 3m (10 ft) thick"],
        ),
        # The span takes in every cue its reader knows (LEN_CUES).
        ("No more than 5 m thick.", ["No more than 5 m thick"]),
        ("In excess of 300 m thick.", ["In excess of 300 m thick"]),
        ("Some 30 m thick.", ["Some 30 m thick"]),
        # rules-v2: a compound ("12-m-thick") ...
        ("Capped by a 30-foot-thick sandy limestone.", ["30-foot-thick"]),
        ("Forms a 400- to 600-m-thick section.", ["400- to 600-m-thick"]),
        ("A 2-4-m-thick (6.6 to 13.2 ft) basalt.", ["2-4-m-thick (6.6 to 13.2 ft)"]),
        ("Contains 10-cm-thick sandstone beds.", []),
        ("Dunes are 10-ft-high ridges; thickness unknown.", []),
        # ... and a word for the number.
        ("Generally several meters thick.", ["several meters thick"]),
        ("Up to a few tens of feet thick.", ["Up to a few tens of feet thick"]),
        ("Lava is tens of meters thick.", ["tens of meters thick"]),
        (
            "Deposits are one to three feet in thickness.",
            ["one to three feet in thickness"],
        ),
        ("Beds are several meters thick.", []),
        ("Beds are a few inches to a few feet thick.", []),
        ("Contains a 2- to 10-ft thick bed of sandstone.", []),
        ("Several meters above the stream.", []),
    ],
)
def test_thickness(text, expected):
    assert texts(text, "THICKNESS") == expected


@pytest.mark.parametrize(
    "text, span, environment",
    [
        ("Deposited in a shallow-marine environment.", "shallow-marine", "marine"),
        ("Deep-marine shale.", "Deep-marine", "marine"),
        ("Shallow marine sandstone.", "marine", "marine"),
        ("Non-marine sandstone.", "Non-marine", "nonmarine"),
        ("Sand deposited by melt-water streams.", "melt-water", "glacial: outwash"),
        ("Gravel laid down by meltwaters.", "meltwaters", "glacial: outwash"),
        ("Valley-train sand and gravel.", "Valley-train", "glacial: outwash"),
        ("Silt of the near-shore zone.", "near-shore", "marginal marine"),
        ("A veneer of glacial-lake clay.", "glacial-lake", "glacial: glaciolacustrine"),
        (
            "Silt deposited in ice-walled lakes.",
            "ice-walled lakes",
            "glacial: glaciolacustrine",
        ),
        ("Pro-glacial lake clay.", "Pro-glacial lake", "glacial: glaciolacustrine"),
    ],
)
def test_hyphenated_and_plural_environments(text, span, environment):
    """rules-v2: the keyword forms rules-v1 let through unmarked."""
    (s,) = spans(text, "DEPOSITION")
    assert s.text == span and s.choices["environment"] == [environment]


@pytest.mark.parametrize(
    "text, span, environment",
    [
        ("Stream-terrace deposits of sand.", "Stream-terrace deposits", "fluvial"),
        ("Gravel in terrace deposits.", "terrace deposits", "fluvial"),
        ("Sand of braided streams.", "braided streams", "fluvial"),
        ("Silt of natural levees.", "natural levees", "fluvial"),
        ("Marine terrace deposits of sand.", "Marine terrace deposits", "marine"),
        ("Kame terrace deposits.", "Kame terrace", "glacial: ice-contact"),
        ("Gravel of debris fans.", "debris fans", "alluvial fan"),
        ("Deposited by debris floods.", "debris floods", "debris flow"),
        ("Sand deposited by wind.", "deposited by wind", "eolian"),
        ("Sand in blowouts.", "blowouts", "eolian"),
        ("Lake-bottom silt and clay.", "Lake-bottom", "lacustrine"),
        ("Sand in tunnel valleys.", "tunnel valleys", "glacial: ice-contact"),
        ("Diamicton deposited by glaciers.", "glaciers", "glacial"),
        ("Rock-glacier rubble.", "Rock-glacier", "colluvial"),
        ("Moved by soil creep.", "soil creep", "colluvial"),
        ("A large gravity slide.", "gravity slide", "mass wasting"),
        ("Debris-avalanche blocks.", "Debris-avalanche", "mass wasting"),
        ("Grussy sand over granite.", "Grussy", "residual"),
        ("Topset beds of sand.", "Topset", "deltaic"),
        ("Sand in spits and bars.", "spits", "shoreline"),
        ("Subtidal dolomite.", "Subtidal", "tidal"),
        ("Brackish-water clay.", "Brackish-water", "marginal marine"),
        ("Outer-shelf mudstone.", "Outer-shelf", "marine"),
        ("Basalt erupted from a fissure.", "erupted", "volcanic"),
        ("Basaltic lavas.", "lavas", "volcanic"),
        ("Fill of road embankments.", "road embankments", "anthropogenic"),
        ("Piles of waste rock.", "waste rock", "anthropogenic"),
    ],
)
def test_mined_environment_keywords(text, span, environment):
    """rules-v2: keywords nlp/mine_keywords.py found unmarked in the corpus."""
    (s,) = spans(text, "DEPOSITION")
    assert s.text == span and s.choices["environment"] == [environment]


def test_mined_keywords_keep_their_limits():
    assert texts("Along steep stream embankments.", "DEPOSITION") == []
    assert texts("Glacier Peak tephra.", "DEPOSITION") == ["tephra"]
    assert texts("Rocks of greenschist facies.", "LITHOLOGY") == []
    assert texts("Granulite-facies rocks.", "LITHOLOGY") == []
    assert texts("Renewed movement on the fault.", "HAZARD") == []


def test_mined_rock_names_consolidation_and_hazards():
    assert texts("Quartz diorite and monzogranite.", "LITHOLOGY") == [
        "Quartz diorite",
        "monzogranite",
    ]
    assert texts("Lapilli tuff, wackestone and metagraywacke.", "LITHOLOGY") == [
        "Lapilli tuff",
        "wackestone",
        "metagraywacke",
    ]
    assert texts("Densely welded to nonwelded tuff.", "CONSOLIDATION") == [
        "Densely welded",
        "nonwelded",
    ]
    assert texts("Stiff, compact, non-cohesive silt.", "CONSOLIDATION") == [
        "Stiff",
        "compact",
        "non-cohesive",
    ]
    for text, span, kind in [
        ("Capable of renewed movement.", "renewed movement", "landslide"),
        ("Soils may be expansive.", "expansive", "swelling"),
        ("Clay shrinks and swells.", "shrinks and swells", "swelling"),
        ("Hydrocompactive silt.", "Hydrocompactive", "collapse"),
        ("Thaw unstable where ice rich.", "Thaw unstable", "subsidence"),
        ("Lateral bank erosion is common.", "Lateral bank erosion", "other"),
        (
            "Prone to periodic stream and sheet flooding.",
            "Prone to periodic stream and sheet flooding",
            "flooding",
        ),
    ]:
        (s,) = spans(text, "HAZARD")
        assert s.text == span and s.choices["hazard_type"] == [kind], text


def test_the_version_names_every_rule_prediction():
    assert R.VERSION == ls_tasks.MODEL_VERSION == "rules-v3"
    assert (
        ls_tasks.make_task(
            [
                {
                    "id": "1",
                    "unit_code_raw": "Qa",
                    "name": "Alluvium",
                    "age_text": None,
                    "description": "Sand, several meters thick.",
                    "description_source": "gems_dmu",
                    "geomaterial_std": None,
                    "geomaterial_method": None,
                    "geomaterial_score": None,
                    "schema_family": "gems",
                    "geomaterial_raw": None,
                    "publisher": "X",
                    "title": "T",
                    "source_url": None,
                    "terms_class": "public_domain",
                    "public": True,
                    "bbox_minx": None,
                    "bbox_miny": None,
                    "bbox_maxx": None,
                    "bbox_maxy": None,
                }
            ]
        )["predictions"][0]["model_version"]
        == "rules-v3"
    )


def test_a_thickness_span_reads_as_its_cue_says():
    """The span finder and the reader share their cues: "no more than" is
    in the span, so it isn't read as "more than"."""
    from nlp import record as REC

    (span,) = spans("The unit is no more than 5 m thick.", "THICKNESS")
    assert span.choices["thickness_kind"] == ["maximum"]
    assert REC.parse_thickness(span.text) == REC.Thickness(None, 5.0, "at_most")
    # "under" inside a word is no cue.
    (span,) = spans("Near Thunder Creek the unit is 5 m thick.", "THICKNESS")
    assert not span.choices.get("thickness_kind")
    for cue, phrases in R.LEN_CUES:
        for phrase in phrases:
            words = phrase.replace("\\", "").replace("?", "")
            (span,) = spans(f"The unit is {words} 5 m thick.", "THICKNESS")
            assert span.text == f"{words} 5 m thick", phrase
            assert REC.read_length(span.text).cue == cue, phrase


def test_lithology_names_and_clast_sizes():
    assert texts("Granite Wash Mountains: shale and siltstone.", "LITHOLOGY") == [
        "shale",
        "siltstone",
    ]
    assert texts("Cobble and pebble clasts are composed of basalt.", "LITHOLOGY") == []
    assert texts("Cobble and pebble clasts are composed of basalt.", "CLAST") == [
        "basalt"
    ]
    assert texts("Pebble to cobble gravel and sand.", "LITHOLOGY") == [
        "Pebble to cobble gravel",
        "sand",
    ]


def test_hazards():
    assert texts("Not prone to flooding.", "HAZARD") == []
    assert spans("Contains collapsible soils.", "HAZARD")[0].choices["hazard_type"] == [
        "collapse"
    ]
    assert texts("After which slope failure led to the slide.", "HAZARD") == []


# ---------------------------------------------------------------------------
# Label Studio config and predictions
# ---------------------------------------------------------------------------


def _config_controls() -> dict[str, set[str]]:
    root = ET.fromstring(LS.label_config())
    out = {}
    for el in root.iter():
        if el.get("name") and el.tag in (
            "Labels",
            "Choices",
            "Taxonomy",
            "Relations",
            "TextArea",
        ):
            out[el.get("name")] = {
                c.get("value") for c in el.iter() if c.get("value") is not None
            }
    return out


def test_config_is_xml_with_every_control():
    controls = _config_controls()
    assert set(R.LABELS) <= controls["label"]
    for name, _, values, _ in LS.PER_SPAN:
        assert set(values) <= controls[name]
    assert '"Made" or human-engineered land' in controls["geomaterial"]


@pytest.mark.parametrize("text", [DAKOTA, QTDL, QT, TUC])
def test_predictions_use_only_config_values(text):
    controls = _config_controls()
    pred = LS.prediction(
        R.suggest(text), "rules-v1", "Alluvial sediment", ["fields swapped"]
    )
    ids = set()
    for r in pred["result"]:
        if r["type"] == "relation":
            assert {r["from_id"], r["to_id"]} <= ids
            continue
        ids.add(r["id"])
        v = r["value"]
        if r["type"] == "labels":
            assert set(v["labels"]) <= controls["label"]
            assert text[v["start"] : v["end"]] == v["text"]
        elif r["type"] == "choices":
            assert set(v["choices"]) <= controls[r["from_name"]]
        elif r["type"] == "taxonomy":
            assert v["taxonomy"] == [
                [
                    "Sedimentary material",
                    "Sediment",
                    "Clastic sediment",
                    "Alluvial sediment",
                ]
            ]


def test_make_task_merges_copies_and_prefers_source_geomaterial():
    row = dict(
        id="u1",
        unit_code_raw="Qtdl",
        name="(Pleistocene)",
        age_text="Washougal River",
        description=QTDL,
        description_source="pdf_text",
        geomaterial_std="Granitic rock",
        geomaterial_method="rule",
        geomaterial_score=0.5,
        publisher="U.S. Geological Survey",
        title="Washougal",
        source_url="https://example.org",
        terms_class="public_domain",
    )
    copy = dict(
        row,
        id="u2",
        description="  " + QTDL.replace(" ", "  ") + "\n",
        description_source="gems_dmu",
        geomaterial_std="Alluvial sediment",
        geomaterial_method="source",
        geomaterial_score=0.9,
    )
    assert ls_tasks.text_key(row["description"]) == ls_tasks.text_key(
        copy["description"]
    )
    task = ls_tasks.make_task([row, copy])
    assert task["data"]["unit_ids"] == ["u2", "u1"]  # GeMS row first
    res = task["predictions"][0]["result"]
    assert [
        r["value"]["taxonomy"][0][-1] for r in res if r["from_name"] == "geomaterial"
    ] == ["Alluvial sediment"]
    assert [r["value"]["choices"] for r in res if r["from_name"] == "flags"] == [
        ["fields swapped"]
    ]


def test_make_task_says_whether_its_text_is_public_and_shows_a_public_copy():
    row = dict(
        id="u1",
        unit_code_raw="Qtdl",
        name="Terrace deposits",
        age_text=None,
        description=QTDL,
        description_source="gems_dmu",
        geomaterial_std=None,
        geomaterial_method=None,
        geomaterial_score=None,
        publisher="Strict Survey",
        title="Restricted sheet",
        source_url="https://example.org/r",
        terms_class="restricted",
        public=False,
    )
    copy = dict(
        row,
        id="u2",
        description_source="pdf_text",
        publisher="U.S. Geological Survey",
        title="Federal sheet",
        terms_class="public_domain",
        public=True,
    )
    task = ls_tasks.make_task([row, copy])
    assert task["data"]["public"] is True
    assert (
        task["data"]["terms_class"] == "public_domain"
    )  # the public copy represents it
    assert task["data"]["unit_ids"] == ["u2", "u1"]
    assert ls_tasks.make_task([row])["data"]["public"] is False


# ---------------------------------------------------------------------------
# rules-v3 (the n-gram shortlist, review/keywords-ngrams/shortlist.txt)
# ---------------------------------------------------------------------------


def test_v3_correlation_keeps_the_age_span():
    for text in (
        "correlated with Pleistocene strata",
        "tentatively correlated with late Pleistocene glacial deposits",
        "deposits correlated with Pleistocene sea levels",
    ):
        s = R.suggest(text)
        age = next(sp for sp in s.spans if sp.label == "AGE")
        assert age.choices["age_method"] == ["correlation"]
    # every other stratigraphic relation stays a drop
    assert not any(
        sp.label == "AGE" for sp in R.suggest("overlies the Pleistocene deposits").spans
    )


def test_v3_a_comparison_than_is_no_relation():
    d = R.suggest("Thickness 1-9 m, locally more than 23 m Flood-plain alluvium")
    assert any(
        sp.label == "DEPOSITION" and "flood" in sp.text.lower() for sp in d.spans
    )
    # an environment word that is a relation's object stays dropped
    assert not any(
        sp.label == "DEPOSITION"
        for sp in R.suggest("deposits 10 feet above the modern floodplain").spans
    )


def test_v3_age_suffix_spellings():
    def age(text: str) -> R.Span:
        return next(sp for sp in R.suggest(text).spans if sp.label == "AGE")

    assert age("13.5 to 7 cal. yr B.P.").text == "13.5 to 7 cal. yr B.P."
    assert age("radiocarbon ages of 2,270 and less than 600 yr B.P.").text == (
        "600 yr B.P."
    )
    assert age("2,076±45 14C yr").text == "2,076±45 14C yr"
    assert (
        age("dated at about 18-19 m.y.").text == "about 18-19 m.y."
    )  # _span keeps the qualifier


def test_v3_thick_as():
    t = next(
        sp
        for sp in R.suggest("The unit is as thick as 25 m in the canyon.").spans
        if sp.label == "THICKNESS"
    )
    assert t.text == "as thick as 25 m"
    assert t.choices["thickness_kind"] == ["maximum"]


def test_v3_proglacial():
    d = next(
        sp
        for sp in R.suggest("silty clay deposited in proglacial or lowland lakes").spans
        if sp.label == "DEPOSITION"
    )
    assert "glacial" in d.choices["environment"]
    # the '-lakes' forms keep their specific environment
    d = next(
        sp
        for sp in R.suggest("bedded proglacial lake sediments").spans
        if sp.label == "DEPOSITION"
    )
    assert d.choices["environment"] == ["glacial: glaciolacustrine"]


def test_v3_size_modifier_compounds():
    assert any(
        sp.label == "LITHOLOGY" and sp.text.lower().startswith("coarse sandy")
        for sp in R.suggest("a coarse sandy gravel.").spans
    )
    assert any(
        sp.label == "LITHOLOGY" and "fine sandy gravel" in sp.text.lower()
        for sp in R.suggest("fine sandy gravel and cobbles.").spans
    )


def test_v3_clasts_eroded_from():
    assert any(
        sp.label == "CLAST"
        for sp in R.suggest("Interpreted as debris eroded from older volcanoes.").spans
    )


def test_v3_hazard_flooding_additions():
    for text in (
        "prone to shallow sheet flooding near the fan toe.",
        "bank failure due to undercutting and lateral erosion during flow events.",
    ):
        assert any(
            sp.label == "HAZARD" and sp.choices.get("hazard_type") == ["flooding"]
            for sp in R.suggest(text).spans
        )


def test_v3_part_member_spellings():
    s = R.suggest(
        "quartzite with limestone rip-up clasts called the Gilman Sandstone member "
        "of the Chaffee Group."
    )
    assert any(
        sp.label == "PART" and "Gilman Sandstone member" in sp.text for sp in s.spans
    )
    s = R.suggest("till of the Wausau and Edgar Members of the Marathon Formation.")
    assert any(sp.label == "PART" and sp.text == "Edgar Members" for sp in s.spans)
