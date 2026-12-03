"""spaCy pretraining experiment helpers (#240).

No DB, no network. The spaCy tests are skipped unless the `nlp` group is
installed: `uv run --group nlp pytest tests/test_nlp_pretrain.py`.
"""

from __future__ import annotations

import pandas as pd
import pytest
from nlp import pretrain as P


def test_load_corpus_filters(tmp_path):
    df = pd.DataFrame(
        {
            "text": ["raw a", "raw b", "raw c", "raw d", "raw e"],
            "text_clean": [
                "Sand and gravel.",
                "Clay.",
                "[MSU: no data]",
                "  ",
                "Basalt flows.",
            ],
            "split": ["train", "train", "train", "train", "dev"],
            "terms_class": [
                "public_domain",
                "restricted",
                "public_domain",
                "public_domain",
                "attribution",
            ],
            "is_template": [False, False, True, False, False],
        }
    )
    path = tmp_path / "units.parquet"
    df.to_parquet(path)
    # text_clean wins over text; templates and blank texts go
    assert list(P.load_corpus(path)["text"]) == [
        "Sand and gravel.",
        "Clay.",
        "Basalt flows.",
    ]
    assert list(
        P.load_corpus(path, splits={"train"}, terms={"public_domain"})["text"]
    ) == ["Sand and gravel."]
    assert list(P.load_corpus(path, splits={"dev"}, text_col="text")["text"]) == [
        "raw e"
    ]


def test_load_corpus_without_optional_columns(tmp_path):
    path = tmp_path / "pilot.parquet"
    pd.DataFrame(
        {
            "text": ["Till.", "Loess."],
            "split": ["train", "dev"],
            "terms_class": ["unknown", "unknown"],
        }
    ).to_parquet(path)
    assert list(P.load_corpus(path, splits={"dev"})["text"]) == ["Loess."]


def test_load_corpus_release(tmp_path):
    df = pd.DataFrame(
        {
            "text": ["A.", "B.", "C.", "D.", "E."],
            "split": ["train"] * 5,
            "terms_class": [
                "public_domain",
                "restricted",
                "attribution",
                "unknown",
                None,
            ],
            "dataset_use": [None, "permitted", "refused", None, None],
        }
    )
    path = tmp_path / "units.parquet"
    df.to_parquet(path)
    assert list(P.load_corpus(path)["text"]) == ["A.", "B.", "C.", "D.", "E."]
    # #233: a public class unless the publisher refused, or a publisher that agreed
    assert list(P.load_corpus(path, release="public")["text"]) == ["A.", "B."]
    # the corpus's own `public` column wins
    df.assign(public=[False, False, False, True, None]).to_parquet(path)
    assert list(P.load_corpus(path, release="public")["text"]) == ["D."]
    # no terms at all: nothing is public
    df[["text", "split"]].to_parquet(path)
    assert P.load_corpus(path, release="public").empty
    assert len(P.load_corpus(path, splits={"dev"}, release="public").columns) > 0
    with pytest.raises(ValueError):
        P.load_corpus(path, release="internal")


def test_nested_samples_grow_by_adding():
    s = P.nested_samples(100, [10, 40], seed=3)
    assert len(s[10]) == 10 and len(s[40]) == 40
    assert set(s[10]) <= set(s[40])
    assert s == P.nested_samples(100, [10, 40], seed=3)
    assert s[10] != P.nested_samples(100, [10, 40], seed=4)[10]


def test_arms_and_their_overrides():
    assert P.parse_arm("plain").overrides() == []
    both = P.parse_arm("both:vectors=runs/vec:init_tok2vec=runs/pt/model19.bin")
    assert both == P.Arm("both", "runs/vec", "runs/pt/model19.bin")
    assert both.overrides() == [
        "--paths.vectors",
        "runs/vec",
        "--components.tok2vec.model.embed.include_static_vectors",
        "true",
        "--paths.init_tok2vec",
        "runs/pt/model19.bin",
    ]
    with pytest.raises(ValueError):
        P.parse_arm("x:weights=foo")


def test_summarise_means_sds_and_deltas():
    def r(arm, seed, f):
        return {
            "arm": arm,
            "size": 500,
            "seed": seed,
            "eval": "dev",
            "scores": {"AGE": f},
        }

    rows = P.summarise(
        [r("plain", 1, 0.60), r("plain", 2, 0.70), r("pre", 1, 0.70), r("pre", 2, 0.74)]
    )
    by = {x["arm"]: x for x in rows}
    assert by["plain"]["mean"] == pytest.approx(0.65) and by["plain"]["delta"] is None
    assert by["pre"]["mean"] == pytest.approx(0.72)
    assert by["pre"]["delta"] == pytest.approx(0.07)
    assert by["pre"]["sd"] == pytest.approx(0.028284, abs=1e-5)


# ---------------------------------------------------------------------------
# spaCy
# ---------------------------------------------------------------------------


def _nlp():
    spacy = pytest.importorskip("spacy")
    return spacy.blank("en")


def test_make_doc_widens_and_dedupes_spans():
    nlp = _nlp()
    text = "Gravel and sand, as much as 5 m thick (Pleistocene)."
    spans = [
        (0, 6, "LITHOLOGY"),
        (0, 6, "LITHOLOGY"),  # a duplicate
        (17, 37, "THICKNESS"),
        (40, 47, "AGE"),
    ]  # "Pleisto": widened to the token
    doc, widened, dropped = P.make_doc(nlp, text, spans, dominant=(0, 6))
    got = [(s.text, s.label_) for s in doc.spans[P.SPANS_KEY]]
    assert got == [
        ("Gravel", "LITHOLOGY"),
        ("as much as 5 m thick", "THICKNESS"),
        ("Pleistocene", "AGE"),
    ]
    assert (widened, dropped) == (1, 0)
    assert [s.text for s in doc.spans["dominant"]] == ["Gravel"]


def test_silver_doc_marks_the_dominant_lithology():
    nlp = _nlp()
    doc, _, _ = P.silver_doc(
        nlp, "Gravel and sand, as much as 5 m thick (Pleistocene)."
    )
    assert [(s.text, s.label_) for s in doc.spans[P.SPANS_KEY]] == [
        ("Gravel", "LITHOLOGY"),
        ("sand", "LITHOLOGY"),
        ("as much as 5 m thick", "THICKNESS"),
        ("Pleistocene", "AGE"),
    ]
    assert [s.text for s in doc.spans["dominant"]] == ["Gravel"]


def test_score_docs_on_a_perfect_and_an_empty_model():
    nlp = _nlp()
    gold, _, _ = P.make_doc(
        nlp,
        "Clay and silt.",
        [(0, 4, "LITHOLOGY"), (9, 13, "LITHOLOGY")],
        dominant=(0, 4),
    )

    from spacy.tokens import Span

    class Echo:
        """Stands in for a pipeline: predicts the gold spans (in reverse order), or none."""

        def __init__(self, spans):
            self.spans = spans

        def pipe(self, texts, batch_size=None):
            for text in texts:
                doc = nlp.make_doc(text)
                doc.spans[P.SPANS_KEY] = [
                    Span(doc, s.start, s.end, label=s.label_)
                    for s in reversed(self.spans)
                ]
                yield doc

    gold_spans = list(gold.spans[P.SPANS_KEY])
    good = P.score_docs(Echo(gold_spans), [gold])
    assert (
        good["ALL"] == 1.0
        and good["LITHOLOGY"] == 1.0
        and good["dominant LITHOLOGY"] == 1.0
    )
    bad = P.score_docs(Echo([]), [gold])
    assert bad["ALL"] == 0.0 and bad["dominant LITHOLOGY"] == 0.0
    # both lithologies found, but "silt" labelled AGE: the first LITHOLOGY is still "Clay"
    half = P.score_docs(Echo([gold_spans[0], Span(gold, 2, 3, label="AGE")]), [gold])
    assert half["ALL"] == pytest.approx(0.5) and half["dominant LITHOLOGY"] == 1.0
    # "silt" alone: the first LITHOLOGY span isn't the dominant one
    assert P.score_docs(Echo([gold_spans[1]]), [gold])["dominant LITHOLOGY"] == 0.0
