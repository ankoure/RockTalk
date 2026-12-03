"""The model in the labelling loop (#239): tags, windows, reading labels back, scoring.

No DB, no network. The torch tests build a tiny random encoder and a word-level
tokenizer in memory, and are skipped without the ``encoder`` dependency group.
"""

from __future__ import annotations

import json
import re

import pytest

from nlp import ls_model
from nlp import bio
from nlp import labelstudio as LS
from nlp import rules as R
from nlp import score as S

DAKOTA = (
    "Fluvial, deltaic, and marginal marine deposits composed of light-gray and tan sandstone, "
    "carbonaceous shale, shaly sandstone, coal, and chert-pebble conglomerate. The lower part "
    "includes the Lytle Sandstone, a white, fine- to coarse-grained sandstone with variegated clay "
    "and pebbly beds (approximately 11 m thick), and the Glencairn Shale, which consists of "
    "olive-brown thin-bedded sandstone, gray and black shale, and clay (approximately 7.5 m thick). "
    "Total thickness of the Dakota Group ranges from 53 to 70 m (Taylor, 1975)."
)
QT = (
    "Topographic benches less than 10.5 ft above modern stream channel of Core Creek. Thickness "
    "estimated to be between 5 and 10 ft. Age is Pleistocene. Area may be susceptible to periodic "
    "flooding."
)
TOKEN = re.compile(r"\w+|[^\w\s]")


def at(text, phrase):
    """``(start, end)`` of a phrase in a text."""
    i = text.index(phrase)
    return i, i + len(phrase)


AGE = at(QT, "Pleistocene")
THICK = at(QT, "between 5 and 10 ft")
HAZ = at(QT, "susceptible to periodic flooding")


def word_offsets(text):
    return [(m.start(), m.end()) for m in TOKEN.finditer(text)]


def task(text, sugg, version="rules-v1", text_id="t1", **data):
    return {
        "id": 1,
        "data": {"text": text, "text_id": text_id, **data},
        "predictions": [
            LS.prediction(sugg, version, "Sandstone", ["needs a second look"])
        ],
    }


# ---------------------------------------------------------------------------
# Tags and windows
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text", [DAKOTA, QT])
def test_tags_decode_round_trip(text):
    sugg = R.suggest(text)
    offs = word_offsets(text)
    tags = bio.tags(offs, [(s.label, s.start, s.end) for s in sugg.spans], R.LABELS)
    got = {(lab, s, e) for lab, s, e, *_ in bio.decode(offs, tags, R.LABELS, text)}
    want = {(s.label, s.start, s.end) for s in sugg.spans}
    assert got == want


def test_overlapping_labels_and_special_tokens():
    text = "Fluvial sandstone deposits"
    offs = [(0, 0), *word_offsets(text), (0, 0)]
    spans = [("DEPOSITION", 0, 26), ("LITHOLOGY", 8, 17)]
    tags = bio.tags(offs, spans, R.LABELS)
    dep, lit = R.LABELS.index("DEPOSITION"), R.LABELS.index("LITHOLOGY")
    assert [t[dep] for t in tags] == [bio.IGNORE, bio.B, bio.I, bio.I, bio.IGNORE]
    assert [t[lit] for t in tags] == [bio.IGNORE, bio.O, bio.B, bio.O, bio.IGNORE]
    assert {s[:3] for s in bio.decode(offs, tags, R.LABELS, text)} == set(spans)


def test_adjacent_spans_of_one_label_stay_apart():
    text = "sand gravel"
    offs = word_offsets(text)
    tags = bio.tags(offs, [("LITHOLOGY", 0, 4), ("LITHOLOGY", 5, 11)], R.LABELS)
    assert [s[1:3] for s in bio.decode(offs, tags, R.LABELS, text)] == [(0, 4), (5, 11)]


def test_snap_widens_to_words_and_trims_punctuation():
    text = "as much as 5 m thick, and 8,500 yr B.P. (about)"
    assert text[slice(*bio.snap(text, 2, 9))] == "much as"
    assert text[slice(*bio.snap(text, 11, 21))] == "5 m thick"
    assert text[slice(*bio.snap(text, 26, 40))] == "8,500 yr B.P."


def test_windows_cover_every_token_with_the_most_context():
    assert bio.windows(10, 16, 4) == [(0, 10)]
    wins = bio.windows(100, 40, 10)
    assert wins[0] == (0, 40) and wins[-1][1] == 100
    assert all(b - a <= 40 for a, b in wins)
    own = bio.owners(100, wins)
    for t, (w, pos) in enumerate(own):
        a, b = wins[w]
        assert a + pos == t
        # no other window gives this token more room on its tighter side
        assert all(
            min(t - a2, b2 - 1 - t) <= min(t - a, b - 1 - t)
            for a2, b2 in wins
            if a2 <= t < b2
        )


# ---------------------------------------------------------------------------
# Reading predictions and annotations back
# ---------------------------------------------------------------------------


def test_prediction_reads_back():
    sugg = R.suggest(DAKOTA)
    item = LS.labelled(task(DAKOTA, sugg), "prediction:rules-v1")
    assert [(s.label, s.start, s.end, s.choices) for s in item.spans] == [
        (s.label, s.start, s.end, s.choices) for s in sugg.spans
    ]
    assert item.relations == sugg.relations and item.relations
    assert item.geomaterial == "Sandstone" and item.flags == ["needs a second look"]
    assert LS.labelled(task(DAKOTA, sugg), "prediction:baseline-v1") is None
    assert LS.labelled(task(DAKOTA, sugg), "annotation") is None


def test_ground_truth_else_earliest_annotation_that_was_not_skipped():
    t = task(QT, R.suggest(QT))
    span = {
        "id": "x",
        "from_name": "label",
        "to_name": "text",
        "type": "labels",
        "value": {
            "start": AGE[0],
            "end": AGE[1],
            "text": "Pleistocene",
            "labels": ["AGE"],
        },
    }
    t["annotations"] = [
        {
            "id": 1,
            "created_at": "2027-06-01T10:00:00",
            "result": [],
            "was_cancelled": True,
        },
        {"id": 2, "created_at": "2027-06-02T10:00:00", "result": [span]},
        {
            "id": 3,
            "created_at": "2027-07-03T10:00:00",
            "result": [],
        },  # a blind re-label
    ]
    assert [(s.label, s.text) for s in LS.labelled(t).spans] == [("AGE", "Pleistocene")]
    t["annotations"][2]["ground_truth"] = True
    assert LS.labelled(t).spans == []


def test_span_scores_and_prediction_score():
    sp = R.Span("AGE", *AGE, "Pleistocene", score=0.91234)
    pred = LS.prediction(R.Suggestions([sp], []), "baseline-v1", score=0.5)
    assert pred["score"] == 0.5 and pred["result"][0]["score"] == 0.9123


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def item(spans, text=QT, text_id="t1", **data):
    return LS.Labelled(
        text_id,
        text,
        [R.Span(lab, s, e, text[s:e], dict(ch)) for lab, s, e, ch in spans],
        [],
        data,
    )


def test_score_exact_overlap_and_choices():
    gold = item(
        [
            ("AGE", *AGE, {}),
            ("THICKNESS", *THICK, {"thickness_kind": ["typical"]}),
            ("HAZARD", *HAZ, {"hazard_type": ["flooding"]}),
        ]
    )
    pred = item(
        [
            ("AGE", *AGE, {}),
            ("THICKNESS", THICK[0] + 8, THICK[1], {}),
            ("HAZARD", HAZ[0] + 15, HAZ[1], {"hazard_type": ["flooding"]}),
            ("PART", 0, 5, {}),
        ]
    )
    t = S.score([gold], [pred])["all"]["all"]
    assert (
        t.exact["AGE", "tp"] == 1
        and t.exact["HAZARD", "fp"] == 1
        and t.exact["HAZARD", "fn"] == 1
    )
    assert t.overlap["HAZARD", "tp"] == 1 and t.overlap["PART", "fp"] == 1
    assert t.choice["hazard_type", "right"] == 1
    assert (
        t.choice["thickness_kind", "total"] == 1
        and t.choice["thickness_kind", "right"] == 0
    )
    p, r, f, n = t.prf(t.overlap, R.LABELS)
    assert n == 3 and r == 1.0 and p == 0.75
    assert t.prf(t.exact, R.LABELS)[:2] == (0.25, 1 / 3)


def test_score_per_stratum_and_table():
    g = [
        item([("AGE", *AGE, {})], text_id="a", description_source="gems_dmu"),
        item([("AGE", *AGE, {})], text_id="b", description_source="pdf_text"),
    ]
    p = [item([("AGE", *AGE, {})], text_id="a"), item([], text_id="b")]
    res = S.score(g, p, ("description_source", "length"))
    assert res["description_source"]["gems_dmu"].micro_f1() == 1.0
    assert res["description_source"]["pdf_text"].micro_f1() == 0.0
    assert "| gems_dmu | 1 | 1.000 | 1.000 |" in S.table(res)


def test_score_cli_compares_pre_annotators(tmp_path, capsys):
    t = task(QT, R.suggest(QT), text_id="q")
    t["annotations"] = [{"id": 1, "result": t["predictions"][0]["result"]}]
    path = tmp_path / "export.json"
    path.write_text(json.dumps([t]))
    assert (
        ls_model.main(["score", str(path), "--pred-from", "prediction:rules-v1"]) == 0
    )
    n = len(R.suggest(QT).spans)
    assert (
        f"| **all (micro)** | {n} | 1.000 | 1.000 | 1.000 | 1.000 |"
        in capsys.readouterr().out
    )


# ---------------------------------------------------------------------------
# The encoder (needs the encoder group)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def tiny():
    """A 2-layer random BERT and a word-level tokenizer over the test texts."""
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    from tokenizers import Tokenizer, models, pre_tokenizers

    words = sorted({w for t in (DAKOTA, QT) for w in TOKEN.findall(t)})
    vocab = {w: i for i, w in enumerate(["[PAD]", "[UNK]", "[CLS]", "[SEP]", *words])}
    tk = Tokenizer(models.WordLevel(vocab, unk_token="[UNK]"))
    tk.pre_tokenizer = pre_tokenizers.Sequence([pre_tokenizers.Whitespace()])
    tok = transformers.PreTrainedTokenizerFast(
        tokenizer_object=tk,
        pad_token="[PAD]",
        unk_token="[UNK]",
        cls_token="[CLS]",
        sep_token="[SEP]",
    )
    cfg = transformers.BertConfig(
        vocab_size=len(vocab),
        hidden_size=64,
        num_hidden_layers=2,
        num_attention_heads=2,
        intermediate_size=128,
        max_position_embeddings=64,
    )
    torch.manual_seed(0)
    return torch, tok, cfg


def test_encoder_learns_spans_and_round_trips(tiny, tmp_path, monkeypatch):
    torch, tok, cfg = tiny
    from nlp import encoder as E

    monkeypatch.setattr(
        E,
        "load_encoder",
        lambda name, pretrained=True: (
            __import__("transformers").AutoModel.from_config(cfg).float()
        ),
    )
    monkeypatch.setattr(
        "transformers.AutoTokenizer.from_pretrained", lambda *_a, **_k: tok
    )
    items = [
        LS.labelled(task(t, R.suggest(t), text_id=str(i)), "prediction:rules-v1")
        for i, t in enumerate((DAKOTA, QT))
    ]
    # Windows of 24 tokens: Dakota (about 140 tokens) is read in several.
    conf = E.TrainConfig(
        base="tiny",
        epochs=60,
        lr=3e-3,
        head_lr=3e-3,
        max_len=24,
        stride=8,
        budget=4096,
        patience=100,
        warmup=0.0,
        freeze_embeddings=False,
    )  # random embeddings: they must learn
    model, tok2, info = E.train(
        items, items, conf, torch.device("cpu"), log=lambda *_: None
    )
    assert info["history"][-1]["dev_f1_overlap"] > 0.9
    preds = E.predict(model, tok2, [DAKOTA, QT], 24, 8, device=torch.device("cpu"))
    res = S.score(items, [E.as_labelled(i, p) for i, p in zip(items, preds)])
    assert res["all"]["all"].micro_f1() > 0.9
    assert all(0 <= p.uncertainty <= 1 for p in preds)
    assert all(0 < s.score <= 1 for p in preds for s in p.spans)
    for p, t in zip(preds, (DAKOTA, QT)):
        assert all(t[s.start : s.end] == s.text for s in p.spans)

    E.save(
        model, tok2, tmp_path / "m", {"name": "baseline-test", "config": conf.__dict__}
    )
    monkeypatch.setattr(
        "transformers.AutoTokenizer.from_pretrained", lambda path, *_a, **_k: tok
    )
    model2, _, meta = E.load(tmp_path / "m", torch.device("cpu"))
    again = E.predict(model2, tok, [DAKOTA, QT], 24, 8, device=torch.device("cpu"))
    assert [[(s.label, s.start, s.end, s.choices) for s in p.spans] for p in again] == [
        [(s.label, s.start, s.end, s.choices) for s in p.spans] for p in preds
    ]
    assert meta["labels"] == list(R.LABELS)


def test_long_training_texts_split_into_pieces_that_fit():
    pytest.importorskip("torch")
    from nlp import encoder as E

    n, max_len, stride = 1000, 66, 16
    offs = [(i * 2, i * 2 + 1) for i in range(n)]
    wins = bio.windows(n, max_len - 2, stride)
    spans = [(10, 12, 0, {"age_certainty": 1}), (300, 330, 1, {})]
    ex = E.Encoded(
        "x" * 2 * n,
        list(range(n)),
        offs,
        wins,
        bio.owners(n, wins),
        [[0] * 8 for _ in range(n)],
        spans,
    )
    pieces = E.split_long(ex, 4, max_len, stride)
    assert len(pieces) > 1 and all(len(p.wins) <= 4 for p in pieces)
    covered = set()
    start = 0
    for p in pieces:
        first = ex.ids.index(p.ids[0])
        assert p.ids == ex.ids[first : first + len(p.ids)] and first <= start
        covered |= set(p.ids)
        start = first + len(p.ids)
        for s, e, lab, _ in p.spans:
            assert p.ids[s] == ex.ids[first + s]
    assert covered == set(ex.ids)
    assert sum(len(p.spans) for p in pieces) >= 2
    assert E.split_long(ex, 100, max_len, stride) == [ex]
