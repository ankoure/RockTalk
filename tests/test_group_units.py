"""Grouping map units across neighboring sheets (#220). No DB, no network."""

from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path

import pytest

from units import group_units as G
from units import unit_grouping as U

ROOT = Path(__file__).resolve().parent.parent

LOESS_12D = (
    "The unit is comprised chiefly of silt and fine sand deposited by wind. Unit Qel is "
    "typically around 1 m thick but can be areally extensive. The unit mantles upland areas "
    "surrounding the Yampa River and can be difficult to distinguish from weathered bedrock. "
    "Unmapped loess locally mantles unit Qgy along the Yampa River and near the Little Snake "
    "River. Loess is mapped separately and was compiled from NRCS Web Soil Survey and "
    "published 1:24,000-scale geologic maps."
)
LOESS_15D = LOESS_12D.replace("The unit is comprised chiefly", "Chiefly")
LOESS_18D = (
    "Chiefly silt and fine sand deposited by wind. Unit Qel is typically around 1 m thick but "
    "can be areally extensive. Unmapped loess locally mantles unit Qgy along the Yampa River. "
    "Loess is mapped separately and was compiled from NRCS Web Soil Survey (Soil survey "
    "geographic [SSURGO] databases) and published 1:24,000-scale geologic maps."
)


def occ(
    did,
    code="Qx",
    *,
    pub="Survey A",
    bbox=(0, 0, 1, 1),
    name=None,
    full_name=None,
    description=None,
    source="gems_dmu",
    scale="1:24,000",
):
    return U.Occurrence.from_row(
        {
            "dataset_id": did,
            "unit_code_norm": code,
            "unit_code_raw": code,
            "publisher": pub,
            "bbox_minx": bbox[0],
            "bbox_miny": bbox[1],
            "bbox_maxx": bbox[2],
            "bbox_maxy": bbox[3],
            "map_scale": scale,
            "map_unit_id": f"mu-{did}-{code}",
            "name": name,
            "full_name": full_name,
            "description": description,
            "description_source": source,
        }
    )


def east(i, w=1.0):
    """The i-th sheet in a row of touching sheets."""
    return (i * w, 0, (i + 1) * w, 1)


def placement(groups):
    return {
        m.occ.dataset_id: (gi, m.text_variant)
        for gi, g in enumerate(groups)
        for m in g.members
    }


# ---------------------------------------------------------------------------
# Text
# ---------------------------------------------------------------------------


def test_similarity_is_pg_trgm():
    # The pg_trgm documentation's example: similarity('word', 'two words') = 0.36363637
    assert U.similarity(U.trigrams("word"), U.trigrams("two words")) == pytest.approx(
        4 / 11
    )
    assert U.similarity(U.trigrams("Word"), U.trigrams("word")) == 1.0
    assert U.similarity(frozenset(), frozenset()) == 0.0


def test_grouping_and_canonical_picks_compare_text_the_same_way():
    # One copy of pg_trgm's trigrams, and one formula. They differ only on
    # two texts with no words: nothing to link on, but the same text.
    from units import canonical as C

    assert U.trigrams is C.trigrams
    a, b = U.trigrams("sand and gravel"), U.trigrams("sandy gravel, silt")
    assert 0 < U.similarity(a, b) == C.similarity(a, b) < 1
    assert U.similarity(a, frozenset()) == C.similarity(a, frozenset()) == 0.0
    assert (
        U.similarity(frozenset(), frozenset()),
        C.similarity(frozenset(), frozenset()),
    ) == (0.0, 1.0)


def test_norm_text_and_key():
    assert U.norm_text("Allu-\n vium  “Qal” – sand") == 'alluvium "qal" - sand'
    assert U.text_key(U.norm_text("Clay, silt; and SAND.")) == "clay silt and sand"
    assert U.norm_text(None) == ""


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name,codes,key",
    [
        ("Alluvium (Holocene)", ["Qal"], "alluvium"),
        ("Alluvial deposits", ["Qal"], "alluvium"),
        ("Qal - Younger alluvial deposits, undivided", ["Qal"], "alluvium younger"),
        ("Talus and colluvial deposits", [], "colluvium talus"),
        ("Zi", ["Zi"], None),
        ("", [], None),
        ("Landslide depsoits", [], "depsoit landslide"),
    ],
)
def test_name_key(name, codes, key):
    assert U.name_key(name, codes) == key


@pytest.mark.parametrize(
    "name,chain",
    [
        ("Ferron Sandstone Member of the Mancos Shale", ("ferron mbr", "mancos fm")),
        ("Inkom Formation of Brigham Group", ("inkom fm", "brigham gp")),
        ("Entrada Sandstone", ("entrada fm",)),
        ("WELLINGTON FORMATION", ("wellington fm",)),
        ("upper member of the Moenkopi Formation", ("upper mbr", "moenkopi fm")),
        ("Upper member", None),
        ("biotite granite", ("biotite fm",)),  # all lower case: can't tell, kept
        ("Biotite granite", None),  # mixed case: 'granite' needs a proper name
        ("Pikes Peak Granite", ("pikes peak fm",)),
        ("Sandstone and shale", None),
        ("Very high old alluvial fan deposits (Early Pleistocene)", None),
    ],
)
def test_formal_chain(name, chain):
    assert U.formal_chain(name) == chain


@pytest.mark.parametrize(
    "a,b,agree",
    [
        (
            {"name": "Inkom Formation"},
            {"name": "Inkom Formation of Brigham Group"},
            "formal",
        ),
        ({"name": "Entrada Formation"}, {"name": "Entrada Sandstone"}, "formal"),
        ({"name": "Alluvium (Holocene)"}, {"name": "Alluvial deposits"}, "name"),
        (
            {"name": "Sanadine trachyte porphyry"},
            {"name": "Sanidine trachyte porphyry"},
            "name",
        ),
        (
            {"name": "Inkom Formation", "full_name": "Zi"},
            {"name": "Inkom Formation"},
            "name",
        ),
        # different units, from #219 and the #224 session's checks
        (
            {"name": "Very high old alluvial fan deposits"},
            {"name": "Old alluvial fan deposits"},
            None,
        ),
        (
            {"name": "Ferron Sandstone Member of the Mancos Shale"},
            {"name": "Frontier Sandstone Member of the Mancos Shale"},
            None,
        ),
        ({"name": "Castlegate Sandstone"}, {"name": "Cedar Mountain Formation"}, None),
        ({"name": "Till"}, {"name": "Stream terrace deposits"}, None),
        (
            {"name": "Mutual Formation of Brigham Group"},
            {"name": "Inkom Formation of Brigham Group"},
            None,
        ),
        (
            {"name": "upper member of the Moenkopi Formation"},
            {"name": "upper member of the Chinle Formation"},
            None,
        ),
        ({"name": "Unit 1 gravel"}, {"name": "Unit 2 gravel"}, None),
        ({"name": "Upper member"}, {"name": "Lower member"}, None),
    ],
)
def test_names_agree(a, b, agree):
    a = {"unit_code_norm": "Kx", **a}
    b = {"unit_code_norm": "Kx", **b}
    assert U.names_agree(a, b) == agree
    assert U.names_agree(b, a) == agree


def test_a_name_that_is_only_the_code_is_no_name():
    assert (
        U.names_agree(
            {"name": "Qaly", "unit_code_norm": "Qaly"},
            {"name": "Qaly", "unit_code_norm": "Qaly"},
        )
        is None
    )
    # ...unless the code is a plain word
    assert (
        U.names_agree(
            {"name": "water", "unit_code_norm": "water"},
            {"full_name": "water", "unit_code_norm": "water"},
        )
        == "name"
    )
    assert (
        U.names_agree(
            {"name": "Mine Dump", "unit_code_norm": "Mine Dump"},
            {"name": "Mine Dump", "unit_code_norm": "Mine Dump"},
        )
        == "name"
    )


def test_a_short_text_stands_in_for_a_missing_name():
    a = occ("a", "11", description="Bluffton Till Subsystem")
    b = occ("b", "11", description="Bluffton Till Subsystem", bbox=east(1))
    assert a.name_keys == {"bluffton subsystem till"}
    long = occ(
        "c",
        "11",
        description="Till of the Bluffton moraine, mostly loam with few pebbles",
    )
    assert not long.name_keys
    assert U.names_agree(a, b) == "name"


# ---------------------------------------------------------------------------
# Candidates and link kinds
# ---------------------------------------------------------------------------


def test_candidates_need_publisher_code_and_nearby_bbox():
    os_ = [
        occ("a", bbox=east(0)),
        occ("b", bbox=(1.005, 0, 2, 1)),  # 0.005° gap: neighbors
        occ("c", bbox=(3, 0, 4, 1)),  # far away
        occ("d", bbox=east(1), pub="Survey B"),  # other publisher
        occ("e", "Qy", bbox=east(1)),
    ]  # other code
    pairs = U.candidate_pairs(os_)
    assert [(p.a.dataset_id, p.b.dataset_id) for p in pairs] == [("a", "b")]
    assert pairs[0].relation == "touches" and pairs[0].same_scale is True


def test_relation_and_scale():
    a = occ("a", bbox=(0, 0, 1, 1), scale="1:100,000")
    b = occ("b", bbox=(0.2, 0.2, 0.4, 0.4), scale="1:24,000")
    (p,) = U.candidate_pairs([a, b])
    assert p.relation == "overlaps" and p.same_scale is False
    (q,) = U.candidate_pairs([a, occ("c", bbox=east(1), scale=None)])
    assert q.relation == "touches" and q.same_scale is None


def classify(a, b, verdict=None):
    p = U.make_pair(a, b)
    p.verdict = verdict
    return U.classify(p)


def test_link_kinds():
    t = "Poorly sorted sand and gravel in active channels, bars and low terraces of modern streams."
    assert (
        classify(occ("a", description=t), occ("b", description=t.upper()))
        == "identical"
    )
    assert (
        classify(
            occ("a", description=t),
            occ("b", description=t.replace("modern", "present-day")),
        )
        == "near_duplicate"
    )
    # different text, names agree
    assert (
        classify(
            occ("a", name="Alluvium", description=t),
            occ("b", name="Alluvial deposits", description="Silt and clay."),
        )
        == "same_unit"
    )
    # different text, different names: the shared code alone is no link
    assert (
        classify(
            occ("a", name="Very high old alluvial fan deposits", description=t),
            occ("b", name="Old alluvial fan deposits", description="Silt."),
        )
        is None
    )
    # an undescribed row links on its name
    assert (
        classify(occ("a", name="Alluvium"), occ("b", name="Alluvium", description=t))
        == "same_unit"
    )
    assert classify(occ("a"), occ("b", description=t)) is None


def test_identical_short_texts_link_but_short_near_duplicates_need_names():
    assert (
        classify(occ("a", "w", description="water"), occ("b", "w", description="water"))
        == "identical"
    )
    a = occ("a", name="Outwash", description="Sand and gravel")
    b = occ("b", name="Kame gravel", description="Sand and gravels")
    assert U.make_pair(a, b).sim >= U.NEAR_DUPLICATE
    assert classify(a, b) is None
    assert (
        classify(a, occ("b", name="Outwash deposits", description="Sand and gravels"))
        == "near_duplicate"
    )


def test_verdicts_override():
    t = "Poorly sorted sand and gravel in active channels, bars and low terraces of modern streams."
    a, b = occ("a", description=t), occ("b", description=t)
    assert classify(a, b, "different_unit") is None
    assert classify(occ("a", name="X"), occ("b", name="Y"), "same_unit") == "manual"


# ---------------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------------


def test_loess_lands_in_one_group_one_text():
    os_ = [
        occ(
            "12D",
            "Qel",
            name="loess",
            description=LOESS_12D,
            bbox=(-108, 40.5, -107, 41),
        ),
        occ(
            "17D",
            "Qel",
            name="loess",
            description=LOESS_12D,
            bbox=(-107, 40.5, -106, 41),
        ),
        occ(
            "15D",
            "Qel",
            name="Loess",
            description=LOESS_15D,
            bbox=(-108, 40, -107, 40.5),
        ),
        occ(
            "18D",
            "Qel",
            name="Loess",
            description=LOESS_18D,
            bbox=(-107, 40, -106, 40.5),
        ),
    ]
    (g,) = U.build_groups(os_)
    assert g.kind == "same_text" and len(g.members) == 4
    assert {m.text_variant for m in g.members} == {1}
    assert g.anchor.dataset_id in (
        "12D",
        "17D",
    )  # most trusted source, then longest text
    root = [m for m in g.members if m.joined_by is None]
    assert [m.occ for m in root] == [g.anchor]
    assert all(
        m.via is not None and m.relation == "touches" for m in g.members if m.joined_by
    )


def test_no_chaining_on_text():
    words = (
        "light gray thin bedded micritic limestone with interbeds of calcareous shale chert "
        "nodules and sparse brachiopods forms prominent ledges above the slope forming shale "
        "member thickness about forty meters near the type section where the unit rests on "
        "dolomite"
    ).split()
    edit1 = {
        1: "dark",
        2: "thick",
        9: "red",
        11: "gypsum",
        13: "abundant",
        14: "crinoids",
    }
    edit2 = {
        17: "subdued",
        18: "benches",
        25: "sixty",
        26: "feet",
        29: "reference",
        35: "quartzite",
    }
    base = " ".join(words)
    step1 = " ".join(edit1.get(i, w) for i, w in enumerate(words))
    step2 = " ".join(edit2.get(i, edit1.get(i, w)) for i, w in enumerate(words))
    a, b, c = (
        occ("A", description=base, bbox=east(0)),
        occ("B", description=step1, bbox=east(1)),
        occ("C", description=step2, bbox=east(2)),
    )
    sim = lambda x, y: U.similarity(x.grams, y.grams)  # noqa: E731
    # each step edits a few words: A~B and B~C link, but C has drifted away from A
    assert sim(a, b) >= U.NEAR_DUPLICATE and sim(b, c) >= U.NEAR_DUPLICATE
    assert sim(a, c) < U.VARIANT_ANCHOR_MIN
    (g,) = U.build_groups([a, b, c])
    assert g.anchor is a and {m.occ.dataset_id for m in g.members} == {"A", "B"}


def test_a_variant_with_two_names_does_not_bridge_two_units():
    # AZGS Qo: DGM-137 carries DGM-138's text under DGM-139's name.
    text_138 = (
        "Coarse gravelly high remnant alluvial fans with very strong calcic soil development "
        "where surfaces are reasonably well preserved. Cobbles and boulders are common."
    )
    o138 = occ(
        "138",
        "Qo",
        name="Very high old alluvial fan deposits (Early Pleistocene)",
        description=text_138,
        bbox=east(0),
    )
    o137 = occ(
        "137",
        "Qo",
        name="Old alluvial fan deposits (Early Pleistocene)",
        description=text_138,
        bbox=east(1),
    )
    o139 = occ(
        "139",
        "Qo",
        name="Old alluvial fan deposits (Early Pleistocene)",
        description="very high remnant alluvial fan deposits",
        bbox=east(2),
    )
    where = placement(U.build_groups([o138, o137, o139]))
    assert where["137"] == where["138"]
    assert where.get("139") is None or where["139"][0] != where["138"][0]


def test_same_unit_group_of_two_texts():
    a = occ(
        "a",
        name="Inkom Formation",
        description="Olive-green and maroon slate and argillite.",
        bbox=east(0),
    )
    b = occ(
        "b",
        name="Inkom Formation of Brigham Group",
        description="Grayish-yellow to reddish-orange mudstone and sandstone.",
        bbox=east(1),
    )
    c = occ(
        "c", name="Inkom Formation", source="attribute", bbox=east(2)
    )  # undescribed
    (g,) = U.build_groups([a, b, c])
    assert g.kind == "same_unit" and len(g.members) == 3
    assert sorted(m.text_variant for m in g.members) == [1, 2, 3]
    assert {m.joined_by for m in g.members} == {None, "same_unit"}


def test_far_and_foreign_occurrences_stay_out():
    t = "Poorly sorted sand and gravel in active channels, bars and low terraces of modern streams."
    groups = U.build_groups(
        [
            occ("a", description=t, bbox=east(0)),
            occ("b", description=t, bbox=east(5)),
            occ("c", description=t, bbox=east(1), pub="Survey B"),
        ]
    )
    assert groups == []


def test_verdicts_split_and_merge():
    t = "Poorly sorted sand and gravel in active channels, bars and low terraces of modern streams."
    a, b, c = (
        occ("a", description=t, bbox=east(0)),
        occ("b", description=t, bbox=east(1)),
        occ("c", description=t, bbox=east(2)),
    )
    (g,) = U.build_groups([a, b, c])
    assert len(g.members) == 3
    # b ~ c is a different unit: c can't join a's and b's group, through b or a
    groups = U.build_groups([a, b, c], verdicts={(b.key, c.key): "different_unit"})
    where = placement(groups)
    assert where["a"] == where["b"] and where.get("c", (None,))[0] != where["a"][0]
    # a manual merge joins units whose names disagree, even when not neighbors
    x = occ("x", "Qe", name="Eolian sand", description="Wind-blown silt.", bbox=east(0))
    y = occ(
        "y",
        "Qel",
        name="Loess",
        description="Silt and fine sand deposited by wind.",
        bbox=east(4),
    )
    (g,) = U.build_groups([x, y], verdicts={(x.key, y.key): "same_unit"})
    assert {m.joined_by for m in g.members} == {None, "manual"}
    assert [m.relation for m in g.members if m.joined_by] == [None]
    # 'same_unit' keeps two texts apart even when they'd be near-duplicates
    (g,) = U.build_groups([a, b], verdicts={(a.key, b.key): "same_unit"})
    assert g.kind == "same_unit"


def test_singletons_and_unlinked_get_no_group():
    assert U.build_groups([occ("a", description="Sand.")]) == []
    assert (
        U.build_groups(
            [occ("a", name="X", bbox=east(0)), occ("b", name="Y", bbox=east(1))]
        )
        == []
    )


# ---------------------------------------------------------------------------
# group_units.py: sampling, scoring, verdict files
# ---------------------------------------------------------------------------


def test_stratified_pairs_takes_up_to_n_per_cell():
    t = "Poorly sorted sand and gravel in active channels, bars and low terraces of modern streams."
    os_ = [
        occ(f"d{i}", f"Q{i % 3}", description=t, bbox=east(i // 3)) for i in range(30)
    ]
    pairs = U.candidate_pairs(os_)
    picked, pop = G.stratified_pairs(pairs, per_cell=2, seed=1)
    assert pop == {"identical/other": len(pairs)}
    assert len(picked) == 2
    assert (
        G.stratified_pairs(pairs, per_cell=2, seed=1)[0] == picked
    )  # same seed, same pairs


def test_metrics():
    scored = [
        {
            "pair_id": "1",
            "label": "same_text",
            "found": True,
            "stratum": "near/AZGS",
            "link": "identical",
            "outcome": "same_variant",
        },
        {
            "pair_id": "2",
            "label": "same_unit",
            "found": True,
            "stratum": "near/AZGS",
            "link": "same_unit",
            "outcome": "same_group",
        },
        {
            "pair_id": "3",
            "label": "different_unit",
            "found": True,
            "stratum": "near/AZGS",
            "link": "same_unit",
            "outcome": "same_group",
        },
        {
            "pair_id": "4",
            "label": "same_unit",
            "found": True,
            "stratum": "<0.3/UGS",
            "link": None,
            "outcome": "apart",
        },
    ]
    m = G.metrics(scored, {"near/AZGS": 30, "<0.3/UGS": 10})
    assert m["precision"]["text_links"]["rate"] == 1.0
    assert m["precision"]["same_unit"] == {
        "n": 2,
        "correct": 1,
        "rate": 0.5,
        "weighted": 0.5,
    }
    assert m["recall"]["grouped"]["rate"] == round(2 / 3, 3)
    assert m["recall"]["grouped"]["weighted"] == round(
        20 / 30, 3
    )  # AZGS: 10 each, UGS: 10
    assert [e["pair_id"] for e in m["errors"]] == ["3"]
    assert m["by_publisher"]["AZGS"]["same_unit_errors"] == 1
    assert m["by_publisher"]["UGS"]["missed_one_unit"] == 1
    assert m["targets"] == {
        "text_links_precision>=0.98": True,
        "same_unit_precision>=0.95": False,
    }


def test_read_verdicts_orders_pairs(tmp_path):
    p = tmp_path / "v.csv"
    p.write_text(
        "dataset_id_a,unit_code_norm_a,dataset_id_b,unit_code_norm_b,verdict,note\n"
        "bbb,Qal,aaa,Qal,different_unit,two units\n"
        "aaa,Qe,ccc,Qel,clear,\n"
        "aaa,Qx,ccc,Qx,,\n"
    )
    rows = G.read_verdicts(p)
    assert rows == [
        {
            "da": "aaa",
            "ca": "Qal",
            "db": "bbb",
            "cb": "Qal",
            "verdict": "different_unit",
            "note": "two units",
        },
        {
            "da": "aaa",
            "ca": "Qe",
            "db": "ccc",
            "cb": "Qel",
            "verdict": "clear",
            "note": None,
        },
    ]
    p.write_text("dataset_id_a,unit_code_norm,dataset_id_b,label\naaa,Qal,bbb,maybe\n")
    with pytest.raises(SystemExit):
        G.read_verdicts(p)


def test_outcome():
    a, b, c = occ("a", bbox=east(0)), occ("b", bbox=east(1)), occ("c", bbox=east(2))
    where = {a.key: (0, 1), b.key: (0, 2)}
    assert G.outcome(U.make_pair(a, b), where) == "same_group"
    assert G.outcome(U.make_pair(a, c), where) == "apart"
    assert G.outcome(U.make_pair(a, a), {a.key: (0, 1)}) == "same_variant"


# ---------------------------------------------------------------------------
# The labelled sample (acceptance)
# ---------------------------------------------------------------------------


def test_labelled_sample_meets_the_issue():
    path = ROOT / "rocktalk" / "units" / "unit_group_labels.csv"
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) >= 200
    assert {r["label"] for r in rows} == set(G.LABEL_VALUES)
    assert len({r["pair_id"] for r in rows}) == len(rows)
    pubs = Counter(r["publisher"] for r in rows)
    for p in (
        "Arizona Geological Survey",
        "Utah Geological Survey",
        "Oklahoma Geological Survey",
        "Colorado Geological Survey",
    ):
        assert pubs[p] >= 20, p
    strata = json.loads(G.strata_path(path).read_text())
    assert set(strata["pairs"]) == {r["pair_id"] for r in rows}
    bands = Counter(s.split("/")[0] for s in strata["pairs"].values())
    assert set(bands) == {"identical", "near", "0.5-0.8", "0.3-0.5", "<0.3", "no_text"}
