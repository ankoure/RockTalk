"""Canonical description per unit-group text variant (#221). No DB, no network."""

from __future__ import annotations

import csv
from datetime import datetime

import pytest

from units import canonical as C
from units import canonical_units as CU

LEX = frozenset(
    """
the unit is comprised chiefly of silt and fine sand deposited by wind qel typically around
thick but can be areally extensive mantles upland areas surrounding river difficult to
distinguish from weathered bedrock unmapped loess locally qgy along near little snake mapped
separately was compiled soil survey geographic databases published scale geologic maps
heterogeneous masses mixed country rock diverse size shape that have slid downslope
boulder pebble cobble gravel pebbly streams sheetwash debris flows flash floods on alluvial fans
in canyons mountain valleys poorly sorted younger deposits fan sandstone quadrangle
heterogeneous much has been disturbed human activities agricultural designation used
""".split()
)

# Colorado GS Qel on OF-22-12D/15D/17D/18D (#219's example), as stored.
QEL_12D = (
    "The unit is comprised chiefly of silt and fine sand deposited by wind. Unit Qel is "
    "typically around 1 m thick but can be areally extensive. The unit mantles upland areas "
    "surrounding the Yampa River and can be difficult to distinguish from weathered bedrock. "
    "Unmapped loess locally mantles unit Qgy along the Yampa River and near the Little Snake "
    "River. Loess is mapped separately and was compiled from NRCS Web Soil Survey (Soil "
    "survey geographic [SSURGO] databases CO 647, 648, 686; https://websoilsurvey.sc.egov."
    "usda.gov/) and published 1:24,000-scale geologic maps."
)
QEL_15D = (
    "Chiefly silt and fine sand deposited by wind. Unit Qel is typically around 1 m thick but "
    "can be areally extensive. The unit mantles upland areas surrounding the Yampa River and "
    "can be difficult to distinguish from weathered bedrock. Unmapped loess locally mantled "
    "unit Qgy along the Yampa River and. Loess is mapped separately and was compiled from "
    "NRCS Web Soil Survey (Soil survey geographic [SSURGO] databases CO 685, 686; "
    "https://websoilsurvey.sc.egov.usda.gov/) and published 1:24,000-scale geologic maps."
)


def copy(ds, text, src="gems_dmu", rank=0, year=2022, code="Qel", **kw):
    return C.Copy(
        dataset_id=ds,
        unit_code_norm=code,
        map_unit_id=f"mu-{ds}",
        description_source=src,
        source_rank=rank,
        description=text,
        publication_year=year,
        **kw,
    )


# ---------------------------------------------------------------------------
# Similarity: pg_trgm's
# ---------------------------------------------------------------------------


def test_similarity_matches_pg_trgm_on_qel():
    # Postgres: similarity() of the normalized texts = 0.9127726 (live DB, 2026-11-24).
    a, b = C.trigrams(C.normalize(QEL_12D)), C.trigrams(C.normalize(QEL_15D))
    assert C.similarity(a, b) == pytest.approx(0.9127726, abs=1e-6)
    assert C.similarity(a, a) == 1.0


def test_trigrams_pad_words_like_pg_trgm():
    # SELECT show_trgm('Cat') -> {"  c"," ca","at ","cat"}
    assert C.trigrams("Cat") == frozenset({"  c", " ca", "cat", "at "})


def test_normalize_collapses_whitespace_and_truncates():
    assert C.normalize("  Sand\n and\tGRAVEL ") == "sand and gravel"
    assert C.normalize("x" * 3000) == "x" * 2000


# ---------------------------------------------------------------------------
# Text quality
# ---------------------------------------------------------------------------


def test_junk_share_weighs_run_together_words_and_skips_proper_nouns():
    clean = "Poorly sorted silt, sand, and pebble, cobble, and boulder gravel deposited by streams"
    run = "Poorly sorted silt, sand, and pebble, cobble,andbouldergraveldepositedbystreams"
    assert C.junk_share(clean, LEX) == 0
    assert C.junk_share(run, LEX) > 0.3
    # A capitalized word up to 15 letters reads as a proper noun, not junk.
    assert C.junk_share("Peteetneet Creek gravel", LEX) == 0
    assert C.junk_share("Youngeralluvialfandeposits gravel", LEX) > 0.5
    assert (
        C.junk_share(run, frozenset()) == 0
    )  # no lexicon: the criterion falls through
    # Acronyms and URLs aren't junk; a long all-caps run is.
    assert (
        C.junk_share("NRCS SSURGO gravel, https://websoilsurvey.sc.egov.usda.gov/", LEX)
        == 0
    )
    assert C.junk_share("SANDANDGRAVELDEPOSITS gravel", LEX) > 0.5


@pytest.mark.parametrize(
    "text,kind",
    [
        ("trachyandes\N{SOFT HYPHEN} ite", "soft_hyphen"),
        ("well-sorted sand- stone", "broken_hyphen"),
        ("Brown to dark-brown, heteroge-neous masses", "broken_hyphen"),
        ("along the Yampa River and. Loess is", "dangling"),
        ("thickness ( Derkey and others, 2004)", "spaced_punct"),
        ("plagioclase \xab5 mm)", "bad_chars"),
        ("main stream S} and its tributaries", "bad_chars"),
        ("Franciscan Complex m\xc3\xa9lange", "mojibake"),
        ("as much as 45 m (i50 ft) thick", "ocr_digit"),
        ("0.640 ? 0.004 Ma", "lost_char"),
        ("Low relief (< m thick) eolian sand", "lost_char"),
        ("very fine sand vfs): Fine", "unbalanced"),
        ("sand; c o m m o n l y includes", "letter_run"),
        ("alluvial valleys.\nvalleys.", "doubled_word"),
        ("(Holocene) \N{EN DASH} Angular boulders", "name_prefix"),
        ("Lower limestone member \N{MINUS SIGN} Medium-bedded", "name_prefix"),
        ("Younger alluvial-fan deposits--Poorly sorted", "name_prefix"),
    ],
)
def test_defects_found(text, kind):
    assert C.defects(text, LEX)[kind] >= 1, C.defects(text, LEX)


@pytest.mark.parametrize(
    "text",
    [
        "Sandstone, fine- to medium-grained; thin- to thick-bedded.",
        "Munsell 10R7/4 and 5GY8/1 in the NE1/4 of section 12; unit Qal2.",
        "Cretaceous? sandstone, and distally(?) derived silt (s) and clay (c).",
        "Surface boulders common (~SSE of granite).",
        "less than 1 m (<3 ft) thick",
        "Variable brown, brown-gray, and gray; sand, sand and gravel.",
    ],
)
def test_clean_text_has_no_defects(text):
    d = C.defects(text, LEX)
    assert not any(d.values()), d


def test_cut_start_and_end():
    assert C.is_cut_end("Deposits have abundant bar and swale topography, while")
    assert C.is_cut_end("Thickness from 60 120 meters \N{EN DASH}")
    assert not C.is_cut_end("Thickness varies; probably does not exceed 61 m (200 ft)")
    assert C.is_cut_start("calcareous loam, silt loam, and sandy loam")
    assert not C.is_cut_start("Yellowish-brown calcareous loam")
    assert not C.is_cut_start("15-56 ft thick beds")


def test_assess_penalizes_short_and_broken_copies():
    q12 = C.assess(QEL_12D, LEX, longest=len(C.normalize(QEL_12D)))
    q15 = C.assess(QEL_15D, LEX, longest=len(C.normalize(QEL_12D)))
    assert q12.score > q15.score
    assert q15.defects["dangling"] == 1 and q15.completeness < 1
    assert "dangling 1" in q15.summary()


def test_numbers():
    assert C.numbers("0 to 60 feet (0-18 m); 2,560 Ma") == frozenset(
        {"0", "60", "18", "2560"}
    )


def test_publication_year():
    from api.catalog import publication_year

    assert publication_year("2019-05") == 2019
    assert publication_year("May 2008") == 2008
    assert publication_year(None) is None


def test_source_tier_merges_structured_sources():
    assert {C.source_tier(r) for r in (0, 1, 2, 3)} == {0}
    assert C.source_tier(4) == 4 and C.source_tier(6) == 6


# ---------------------------------------------------------------------------
# pick: the order of criteria
# ---------------------------------------------------------------------------


def test_single_copy():
    p = C.pick([copy("a", "Sand.")], LEX)
    assert p.reason == "only_copy" and p.canonical.dataset_id == "a"


def test_copy_without_text_never_wins():
    p = C.pick(
        [copy("a", ""), copy("b", "Sand and gravel.", src="pdf_ocr", rank=6)], LEX
    )
    assert p.canonical.dataset_id == "b" and p.reason == "only_copy"


def test_manual_choice_wins_and_newest_choice_breaks_ties():
    t1, t2 = datetime(2026, 1, 1), datetime(2026, 2, 1)
    p = C.pick(
        [
            copy("a", QEL_12D),
            copy("b", QEL_15D, manual_at=t1),
            copy("c", QEL_12D, manual_at=t2),
        ],
        LEX,
    )
    assert p.canonical.dataset_id == "c" and p.reason == "manual"
    assert "newest of 2 choices" in p.detail


def test_source_tier_beats_quality():
    p = C.pick(
        [
            copy("a", "Brown sand.", src="pdf_ocr", rank=6),
            copy("b", "Brown sand, silt and", src="pdf_text", rank=4),
        ],
        LEX,
    )
    assert p.canonical.dataset_id == "b" and p.reason == "source_rank"
    assert "pdf_text over pdf_ocr" in p.detail


def test_structured_sources_are_one_tier():
    # A lookup table with words run together loses to a clean attribute copy.
    clean = "Poorly sorted pebble and cobble gravel with boulders, sand, and silt."
    p = C.pick(
        [
            copy("a", clean.replace("and silt", "andsilt"), src="lookup_table", rank=1),
            copy("b", clean, src="attribute", rank=2),
        ],
        LEX,
    )
    assert p.canonical.dataset_id == "b" and p.reason == "text_quality"


def test_quality_picks_the_complete_copy_on_qel():
    p = C.pick([copy("15d", QEL_15D), copy("12d", QEL_12D)], LEX)
    assert p.canonical.dataset_id == "12d" and p.reason == "text_quality"
    assert p.numbers_differ  # CO 647, 648 vs 685


def test_medoid_breaks_a_quality_tie():
    # Same length and quality; y shares more with x and z than they share
    # with each other.
    copies = [
        copy("x", "Sand and gravel deposited by streams on fans."),
        copy("y", "Sand and gravel deposited by rivers on fans."),
        copy("z", "Sand and gravel deposited by rivers in bars."),
    ]
    p = C.pick(copies, frozenset())
    assert (p.canonical.dataset_id, p.reason) == ("y", "medoid")
    assert p.medoid[("y", "Qel")] > max(p.medoid[("x", "Qel")], p.medoid[("z", "Qel")])


def test_newest_then_tie():
    p = C.pick([copy("a", "Sand.", year=2001), copy("b", "Sand.", year=2010)], LEX)
    assert p.canonical.dataset_id == "b" and p.reason == "newest"
    p = C.pick([copy("b", "Sand."), copy("a", "Sand.")], LEX)
    assert p.canonical.dataset_id == "a" and p.reason == "tie"
    assert "same text" in p.detail and "lowest dataset id" in p.detail


QEL_18D = (
    "Chiefly silt and fine sand deposited by wind. Unit Qel is typically around 1 m thick "
    "but can be areally extensive. Unmapped loess locally mantles unit Qgy along the Yampa "
    "River. Loess is mapped separately and was compiled from NRCS Web Soil Survey (Soil survey "
    "geographic [SSURGO] databases CO 644, 645, 646, 647, 648; https://websoilsurvey.sc.egov."
    "usda.gov/) and published 1:24,000-scale geologic maps."
)


def test_qel_block_resolves_to_one_canonical_text():
    # #221 acceptance: #220 puts all four OF-22 sheets in one text variant.
    copies = [
        copy("4f45-12d", QEL_12D),
        copy("391e-15d", QEL_15D),
        copy("5ebf-17d", QEL_12D),
        copy("1d93-18d", QEL_18D),
    ]
    p = C.pick(copies, LEX)
    assert p.canonical.description == QEL_12D
    assert p.canonical.dataset_id == "4f45-12d" and p.reason == "tie"  # 12D = 17D
    q = p.quality
    assert q[("4f45-12d", "Qel")].score > max(
        q[("391e-15d", "Qel")].score, q[("1d93-18d", "Qel")].score
    )


def test_pick_is_independent_of_input_order():
    copies = [copy("12d", QEL_12D), copy("15d", QEL_15D), copy("17d", QEL_12D)]
    picks = {
        C.pick(list(order), LEX).canonical.dataset_id
        for order in (copies, copies[::-1], copies[1:] + copies[:1])
    }
    assert picks == {"12d"}


# ---------------------------------------------------------------------------
# pick_label
# ---------------------------------------------------------------------------


def vp(tv, members, src_rank=0, text="Sand.", year=2020):
    c = copy(f"d{tv}", text, rank=src_rank, year=year)
    return C.VariantPick(text_variant=tv, members=members, pick=C.pick([c], LEX))


def test_label_prefers_source_then_size():
    assert C.pick_label([vp(1, 3, src_rank=4), vp(2, 1, src_rank=0)]) == (
        2,
        "source_rank",
    )
    assert C.pick_label([vp(1, 1), vp(2, 3)]) == (2, "members")
    assert C.pick_label([vp(1, 2), vp(2, 2)]) == (1, "anchor")
    assert C.pick_label([vp(1, 2)]) == (1, "only_variant")


# ---------------------------------------------------------------------------
# canonical_units: build_picks, rows, conflicts, sample, evaluate
# ---------------------------------------------------------------------------


def member(
    gid,
    tv,
    ds,
    text,
    src="gems_dmu",
    rank=0,
    kind="same_unit",
    code="Qel",
    date="2022",
    mu=True,
    manual_at=None,
):
    return {
        "group_id": gid,
        "publisher": "Colorado Geological Survey",
        "group_kind": kind,
        "group_label_id": None,
        "text_variant": tv,
        "dataset_id": ds,
        "unit_code_norm": code,
        "joined_by": None,
        "map_unit_id": f"mu-{ds}" if mu else None,
        "description_source": src,
        "source_rank": rank,
        "description": text,
        "name": "Loess",
        "title": f"OF-22-{ds}",
        "publication_date": date,
        "manual_at": manual_at,
    }


QEL_GROUP = [
    member(7, 1, "12D", QEL_12D),
    member(7, 1, "15D", QEL_15D),
    member(7, 1, "17D", QEL_12D),
    member(
        7,
        2,
        "18D",
        "Chiefly silt and fine sand deposited by wind. Loess is mapped separately.",
    ),
]


def test_build_picks_on_qel_group():
    (g,) = CU.build_picks(QEL_GROUP, LEX)
    v1, v2 = g.variants
    assert (v1.members, v1.pick.canonical.dataset_id) == (
        3,
        "12D",
    )  # 12D = 17D, lower id
    assert v2.pick.reason == "only_copy"
    assert (g.label_variant, g.label_reason) == (1, "members")
    assert g.label_map_unit_id == "mu-12D"
    rows = CU.variant_rows([g])
    assert [r["is_group_label"] for r in rows] == [True, False]
    assert rows[0]["label_reason"] == "members" and rows[1]["label_reason"] is None
    assert set(rows[0]) == set(CU.VARIANT_COLUMNS)


def test_build_picks_skips_variant_without_rows():
    rows = QEL_GROUP + [
        member(8, 1, "X1", None, mu=False),
        member(8, 1, "X2", None, mu=False),
    ]
    groups = {g.group_id: g for g in CU.build_picks(rows, LEX)}
    assert groups[8].variants == [] and groups[8].skipped == 1
    assert groups[8].label_map_unit_id is None
    assert CU.pick_stats(list(groups.values()))["variants_skipped_no_row"] == 1


def test_copy_rows_lists_differing_variants_canonical_first():
    groups = CU.build_picks(QEL_GROUP, LEX)
    out = CU.copy_rows(groups, QEL_GROUP)
    assert list(out) == [(7, 1)]  # variant 2 has one copy
    rows = out[(7, 1)]
    assert rows[0]["is_canonical"] == "yes" and rows[0]["dataset_id"] == "12D"
    assert [r["is_canonical"] for r in rows[1:]] == ["", ""]
    same = [member(9, 1, "A", "Sand."), member(9, 1, "B", "Sand.")]
    assert CU.copy_rows(CU.build_picks(same, LEX), same) == {}
    assert list(
        CU.copy_rows(CU.build_picks(same, LEX), same, only_differing=False)
    ) == [(9, 1)]


def conflict_row(
    gid, tv, geo, hkey, amax, amin, rgeo=None, rhkey=None, ramax=None, ramin=None
):
    return {
        "group_id": gid,
        "publisher": "UGS",
        "group_kind": "same_unit",
        "text_variant": tv,
        "dataset_id": f"d{gid}{tv}{geo}",
        "unit_code_norm": "Zi",
        "own_geomaterial": geo,
        "own_hkey": hkey,
        "own_age_max": amax,
        "own_age_min": amin,
        "own_age_max_name": None,
        "own_age_min_name": None,
        "geomaterial_std": rgeo or geo,
        "geomaterial_std_hkey": rhkey or hkey,
        "age_max_ma": ramax if ramax is not None else amax,
        "age_min_ma": ramin if ramin is not None else amin,
    }


def test_age_conflict():
    assert not CU.age_conflict(
        [(2.58, 0.0117), (0.129, 0.0)]
    )  # Pleistocene vs Late Pleist.-Holocene
    assert CU.age_conflict([(66.0, 56.0), (2.58, 0.0)])  # Paleocene vs Quaternary
    assert not CU.age_conflict([(66.0, 56.0), (None, None)])
    assert not CU.age_conflict([(5.3, None), (5.0, 2.6)])


def test_group_conflicts_in_and_across_variants():
    rows = [
        # Group 1: copies of one text harmonised apart, fixed by the canonical values.
        conflict_row(1, 1, "Loess", "01.01.01.06", 0.129, 0.0),
        conflict_row(
            1, 1, "Silt", "01.01.01.02", 0.129, 0.0, rgeo="Loess", rhkey="01.01.01.06"
        ),
        # Group 2: two variants of a formation, Paleozoic vs Quaternary age.
        conflict_row(2, 1, "Sandstone", "01.02.01.02", 541.0, 485.4),
        conflict_row(2, 2, "Sandstone", "01.02.01.02", 2.58, 0.0),
    ]
    e1, e2 = CU.group_conflicts(rows)
    assert (
        e1["own_lithology"]
        and e1["own_lithology_in_variant"]
        and not e1["own_lithology_coarse"]
    )
    assert not e1["resolved_lithology"]
    assert e2["own_age"] and not e2["own_age_in_variant"] and not e2["own_lithology"]
    s = CU.conflict_summary([e1, e2])
    assert s["total"]["own_lithology"] == 1 and s["total"]["own_age"] == 1
    assert s["by_publisher"]["UGS"]["groups"] == 2


def test_draw_sample_weights_and_backfill():
    by_variant = {}
    for i in range(3):
        by_variant[(i, 1)] = [
            {"description_source": "pdf_ocr"},
            {"description_source": "gems_dmu"},
        ]
    for i in range(10, 40):
        by_variant[(i, 1)] = [{"description_source": "pdf_text"}]
    for i in range(50, 90):
        by_variant[(i, 1)] = [{"description_source": "gems_dmu"}]
    sample = CU.draw_sample(by_variant, 20, seed=1)
    counts = {
        s: sum(1 for x, _ in sample if x == s) for s in ("ocr", "pdf", "structured")
    }
    assert len(sample) == 20 and counts["ocr"] == 3  # OCR is short: the rest backfills
    assert counts["pdf"] >= 10
    assert CU.draw_sample(by_variant, 20, seed=1) == sample  # same seed, same sample


def test_evaluate_rows():
    rows = [
        {"stratum": "ocr", "is_canonical": "yes", "pick_ok": "y"},
        {"stratum": "ocr", "is_canonical": "", "pick_ok": ""},
        {"stratum": "pdf", "is_canonical": "yes", "pick_ok": "No"},
        {"stratum": "pdf", "is_canonical": "yes", "pick_ok": "yes"},
        {"stratum": "pdf", "is_canonical": "yes", "pick_ok": ""},
    ]
    out = CU.evaluate_rows(rows)
    assert (out["labelled"], out["ok"], out["share_ok"]) == (3, 2, 0.667)
    assert out["target>=0.90"] is False
    assert out["by_stratum"]["pdf"]["unlabelled"] == 1


def test_read_choices(tmp_path):
    p = tmp_path / "review.csv"
    with open(p, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CU.REVIEW_COLUMNS)
        w.writeheader()
        w.writerow(
            {"dataset_id": "a", "unit_code_norm": "Qal", "manual_canonical": "x"}
        )
        w.writerow(
            {"dataset_id": "b", "unit_code_norm": "Qal", "manual_canonical": "-"}
        )
        w.writerow({"dataset_id": "c", "unit_code_norm": "Qal", "manual_canonical": ""})
    sets, clears = CU.read_choices(p)
    assert [r["dataset_id"] for r in sets] == ["a"] and [
        r["dataset_id"] for r in clears
    ] == ["b"]


def test_scope_requires_one_flag():
    from types import SimpleNamespace as NS

    assert CU.scope(NS(publisher="UGS", dataset_id=None, group_id=None, all=False))[
        1
    ] == {"publisher": "UGS"}
    assert CU.scope(NS(publisher=None, dataset_id=None, group_id=[3, 4], all=False))[
        1
    ] == {"gids": [3, 4]}
    assert CU.scope(NS(publisher=None, dataset_id=None, group_id=None, all=True)) == (
        "TRUE",
        {},
    )
    with pytest.raises(SystemExit):
        CU.scope(NS(publisher=None, dataset_id=None, group_id=None, all=False))
