"""The n-gram mining of mine_keywords.py (#245): phrases inside the rules'
spans that also occur unmarked — as vocabulary gaps or context losses."""

from __future__ import annotations

from nlp import mine_keywords as M


def _spans(text: str, *marks: tuple[str, str]) -> list[tuple]:
    """Rule-span tuples ``(label, start, end, choices)`` from (label, phrase)."""
    out = []
    for label, phrase in marks:
        s = text.index(phrase)
        out.append((label, s, s + len(phrase), ()))
    return out


TEXTS = [
    {
        "id": "t0",
        "text": "Ground moraine blankets the upland and washboard moraine rides above it.",
        "units": 2,
        "genesis": None,
        "source": "gems_dmu",
    },
    {
        "id": "t1",
        "text": "A ground moraine sheet with washboard moraine knobs.",
        "units": 1,
        "genesis": None,
        "source": "gems_dmu",
    },
    {
        "id": "t2",
        "text": "Cobbles of washboard moraine lie in the ground moraine plain.",
        "units": 1,
        "genesis": None,
        "source": "pdf_text",
    },
]

SPANS = [
    _spans(
        TEXTS[0]["text"],
        ("DEPOSITION", "Ground moraine"),
        ("DEPOSITION", "washboard moraine"),
    ),
    _spans(
        TEXTS[1]["text"],
        ("DEPOSITION", "ground moraine"),
        ("DEPOSITION", "washboard moraine knobs"),
    ),
    [],  # t2: the rules found nothing
]


def test_harvests_bigrams_and_trigrams_whole_and_skips_stopword_edges():
    text = "Recessional moraines and kame terraces flank the moraine."
    keys = set(
        M._harvest_one(
            (0, text, [("DEPOSITION", 0, 20, ()), ("DEPOSITION", 12, 29, ())])
        )
    )
    assert "DEPOSITION\x1frecessional moraines" in keys
    # the phrase spanning the stopword is harvested whole; a bigram ending
    # dead on the stopword never is
    assert "DEPOSITION\x1fmoraines and kame" in keys  # an interior stopword is fine
    assert "DEPOSITION\x1fmoraines and" not in keys  # a phrase can't start with one
    assert "DEPOSITION\x1fand kame" not in keys
    assert "DEPOSITION\x1fthe moraine" not in keys


def test_ngram_rows_rank_the_winnable_unmarked_texts():
    rows = M.mine_ngrams(TEXTS, SPANS, jobs=1, min_pos=2, share_at=0.5, top=10)
    got = {(r["label"], r["term"]): r for r in rows}
    # "washboard moraine" is inside two spans, uncovered once: the rules
    # don't know the phrase (only its last word), so a vocabulary gap
    wash = got[("DEPOSITION", "washboard moraine")]
    assert wash["method"] == "n-grams: vocabulary gap"
    assert (wash["texts"], wash["unmarked"], wash["share"]) == (2, 1, 0.667)
    assert wash["examples"] and "washboard moraine" in wash["examples"][0]
    # "ground moraine" is inside two spans, uncovered once: the rules know
    # it alone (till), so the loss is a rule hand, not a missing keyword
    ground = got[("DEPOSITION", "ground moraine")]
    assert ground["method"] == "n-grams: context loss"
    assert (ground["texts"], ground["unmarked"], ground["share"]) == (2, 1, 0.667)
    assert ground["examples"] and "ground moraine" in ground["examples"][0]
    # ranked by the texts to win back, then the marked texts
    texts_and_unmarked = [
        (r["texts"], r["unmarked"]) for r in rows if r["label"] == "DEPOSITION"
    ]
    assert texts_and_unmarked == sorted(
        texts_and_unmarked, key=lambda x: (-x[1], -x[0])
    )


def test_ngrams_filtered_by_floor_and_rate():
    # "clay plain" has no marked texts at all: nothing is harvested
    only_neg = [
        {
            "id": "t9",
            "text": "A clay plain",
            "units": 1,
            "genesis": None,
            "source": "doc_text",
        }
    ]
    rows = M.mine_ngrams(only_neg, [[]], jobs=1, min_pos=2, share_at=0.5, top=10)
    assert rows == []
    # "gravel plain": marked once, unmarked twice — below the marked rate
    t = "A gravel plain"
    texts = [
        {"id": "a", "text": t, "units": 1, "genesis": None, "source": "doc_text"},
        {"id": "b", "text": t, "units": 1, "genesis": None, "source": "doc_text"},
        {"id": "c", "text": t, "units": 1, "genesis": None, "source": "doc_text"},
    ]
    rows = M.mine_ngrams(
        texts,
        [_spans(t, ("LITHOLOGY", "gravel plain")), [], []],
        jobs=1,
        min_pos=1,
        share_at=0.6,
        top=10,
    )
    assert all("gravel plain" not in r["term"] for r in rows)


def test_a_partly_covered_window_is_not_evidence():
    # "ground moraine" overlapped by a span that covers part of it: not
    # counted unmarked, and not counted marked either
    t = "Brow ground moraine"
    texts = [{"id": "t", "text": t, "units": 1, "genesis": None, "source": "doc_text"}]
    partial = [("DEPOSITION", 0, 10, ())]  # "Brow ground"
    rows = M.mine_ngrams(texts, [partial], jobs=1, min_pos=1, share_at=0.5, top=10)
    assert rows == []  # marked 0 (not whole), unmarked 0 (partly covered: skipped)


def test_sentence_breaks_and_clast_nests_are_not_evidence():
    texts = [
        # harvests "river terrace" inside a span
        {
            "id": "h",
            "text": "The blue river terrace gravels mantle it.",
            "units": 1,
            "genesis": None,
            "source": "gems_dmu",
        },
        # "River." then "Terrace after terrace." is two sentences
        {
            "id": "s",
            "text": "Up the Blue River. Terrace after terrace.",
            "units": 1,
            "genesis": None,
            "source": "pdf_text",
        },
        # "lava flows" inside a CLAST span: the rules drop AGE, DEPOSITION
        # and LITHOLOGY there on purpose
        {
            "id": "c",
            "text": "Clasts of lava flows eroded.",
            "units": 1,
            "genesis": None,
            "source": "pdf_text",
        },
        {
            "id": "l",
            "text": "Lava flows cap the mesa.",
            "units": 1,
            "genesis": None,
            "source": "pdf_text",
        },
    ]
    spans = [
        _spans(texts[0]["text"], ("DEPOSITION", "river terrace")),
        [],
        [("CLAST", 0, 26, ())],
        _spans(texts[3]["text"], ("DEPOSITION", "Lava flows")),
    ]
    rows = M.mine_ngrams(texts, spans, jobs=1, min_pos=1, share_at=0.5, top=10)
    got = {(r["label"], r["term"]) for r in rows}
    assert ("DEPOSITION", "river terrace") not in got
    assert ("DEPOSITION", "lava flows") not in got
    # what's left is the miner doing its job, not a mis-count: the CLAST
    # phrase does appear outside clast spans
    assert got == {("CLAST", "lava flows")}
    assert rows[0]["method"] == "n-grams: vocabulary gap"


def test_a_phrase_marked_everywhere_is_no_candidate():
    texts = [
        {
            "id": "a",
            "text": "Ground moraine broad",
            "units": 1,
            "genesis": None,
            "source": "doc_text",
        },
        {
            "id": "b",
            "text": "a ground moraine",
            "units": 1,
            "genesis": None,
            "source": "doc_text",
        },
    ]
    spans = [
        _spans(texts[0]["text"], ("DEPOSITION", "Ground moraine")),
        _spans(texts[1]["text"], ("DEPOSITION", "ground moraine")),
    ]
    # marked in every text it occurs in, uncovered in none: nothing to win back
    assert M.mine_ngrams(texts, spans, jobs=1, min_pos=2, share_at=0.5, top=10) == []
