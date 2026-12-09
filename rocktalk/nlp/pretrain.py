"""Pretraining a spaCy pipeline on the unit descriptions, before training on the labels (#240).

#240's question, in spaCy terms: does a span model (``spancat``) trained on
the labels do better when its token-to-vector layer (``tok2vec``) starts from
the unlabelled descriptions? The text can be used in two ways, alone or
together:

* **Corpus vectors:** floret vectors trained on the descriptions. They are
  built from character n-grams, so rare words ("diamicton", "Maastrichtian")
  still get a vector. tok2vec reads them as static vectors.
* **``spacy pretrain``:** tok2vec pretrained on the raw text, by predicting
  each word's first and last characters from its context. Training loads the
  weights with ``[initialize] init_tok2vec``.

Commands:

* ``corpus``: the train split's text, as JSONL for ``spacy pretrain`` and as
  tokenised lines for floret.
* ``docbin``: span annotations to spaCy DocBins. Until hand labels exist, the
  spans are the rules' suggestions (``rules-v1``, "silver"), which lets the
  experiment be rehearsed end to end.
* ``run``: the grid of arms × train sizes × seeds, trained with
  ``spacy train`` in parallel. Each model is scored on ``dev`` and
  ``dev_publisher``.
* ``report``: the grid as a table, with each arm's difference from the plain
  arm.

The corpus is a parquet with one row per distinct text: ``split``, the
text in ``text_clean`` (or ``text``), and #233's terms (``public``, or
``terms_class`` and ``dataset_use``). It is #234's
``units.parquet`` once that exists. The steps, with the floret and
``spacy pretrain`` commands between them, are in ``docs/nlp/pretrain.md``.
The pipeline config is ``rocktalk/nlp/spacy/spancat.cfg``.

The corpus helpers need no spaCy. The tests use them.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import random
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

CONFIG = Path(__file__).resolve().parent / "spacy" / "spancat.cfg"
SPANS_KEY = "sc"
LABELS = (
    "AGE",
    "THICKNESS",
    "DEPOSITION",
    "LITHOLOGY",
    "CLAST",
    "CONSOLIDATION",
    "HAZARD",
    "PART",
)
# #240's go/no-go fields. "Dominant lithology" is scored as the first
# LITHOLOGY span of a text, where the labels mark one as dominant.
GO_FIELDS = ("AGE", "THICKNESS", "DEPOSITION", "dominant LITHOLOGY")


# ---------------------------------------------------------------------------
# Corpus (no spaCy)
# ---------------------------------------------------------------------------


def load_corpus(
    path: Path | str,
    splits: set[str] | None = None,
    terms: set[str] | None = None,
    text_col: str | None = None,
    release: str = "private",
):
    """Rows of the corpus parquet, as a DataFrame with a ``text`` column.

    ``splits`` and ``terms`` keep only those splits and terms classes. Rows
    flagged ``is_template`` and empty texts are dropped.

    ``release`` is #233's (``nlp.terms``): ``private`` keeps every row and
    ``public`` only the rows whose text a public release may carry. A model
    whose weights may be published is trained on ``public`` rows alone,
    pretraining text and vectors included.
    """
    import pandas as pd
    from nlp import terms as T

    if release not in T.RELEASES:
        raise ValueError(f"release {release!r} is not one of {T.RELEASES}")
    df = pd.read_parquet(path)
    col = text_col or ("text_clean" if "text_clean" in df.columns else "text")
    df = df.assign(text=df[col].fillna(""))
    if "is_template" in df.columns:
        df = df[~df["is_template"].fillna(False).astype(bool)]
    if splits is not None:
        df = df[df["split"].isin(splits)]
    if terms is not None:
        df = df[df["terms_class"].isin(terms)]
    df = df[
        pd.Series(
            [T.in_release(release, p) for p in _public(df)], index=df.index, dtype=bool
        )
    ]
    return df[df["text"].str.strip() != ""].reset_index(drop=True)


def _public(df) -> list[bool]:
    """May each row's text go in a public release? The corpus's ``public``
    column if it has one, else ``terms.is_public`` on ``terms_class`` and
    ``dataset_use``. A corpus with neither has no public rows: the rule
    fails closed."""
    import pandas as pd
    from nlp import terms as T

    def val(x):
        return None if pd.isna(x) else x

    if "public" in df.columns:
        return [bool(val(x)) for x in df["public"]]
    if "terms_class" not in df.columns:
        return [False] * len(df)
    use = df["dataset_use"] if "dataset_use" in df.columns else [None] * len(df)
    return [
        T.is_public(val(c), val(u)) for c, u in zip(df["terms_class"], use, strict=True)
    ]


def nested_samples(n_rows: int, sizes: list[int], seed: int) -> dict[int, list[int]]:
    """Row indexes for each train size. Each smaller sample is a prefix of the larger
    ones, so a bigger size only adds texts."""
    order = list(range(n_rows))
    random.Random(seed).shuffle(order)
    return {n: sorted(order[:n]) for n in sizes}


@dataclass(frozen=True)
class Arm:
    """One way of starting tok2vec: with or without corpus vectors and pretrained weights."""

    name: str
    vectors: str | None = None  # a spaCy vectors directory (``spacy init vectors``)
    init_tok2vec: str | None = None  # a ``spacy pretrain`` weights file

    def overrides(self) -> list[str]:
        out = []
        if self.vectors:
            out += [
                "--paths.vectors",
                self.vectors,
                "--components.tok2vec.model.embed.include_static_vectors",
                "true",
            ]
        if self.init_tok2vec:
            out += ["--paths.init_tok2vec", self.init_tok2vec]
        return out


def parse_arm(spec: str) -> Arm:
    """``name[:vectors=DIR][:init_tok2vec=FILE]``, e.g. ``both:vectors=runs/vec:init_tok2vec=runs/pt/model9.bin``."""
    name, *opts = spec.split(":")
    kw = {}
    for o in opts:
        k, _, v = o.partition("=")
        if k not in ("vectors", "init_tok2vec") or not v:
            raise ValueError(f"bad arm option {o!r} in {spec!r}")
        kw[k] = v
    return Arm(name, **kw)


def summarise(results: list[dict], baseline: str = "plain") -> list[dict]:
    """Mean and sd over seeds per (eval split, size, arm, field), and each arm's
    difference from ``baseline`` on the same split and size."""
    groups: dict[tuple, list[float]] = {}
    for r in results:
        for field_, v in r["scores"].items():
            groups.setdefault((r["eval"], r["size"], r["arm"], field_), []).append(v)
    rows = []
    for (ev, size, arm, field_), vals in sorted(groups.items()):
        base = groups.get((ev, size, baseline, field_))
        rows.append(
            {
                "eval": ev,
                "size": size,
                "arm": arm,
                "field": field_,
                "n": len(vals),
                "mean": statistics.fmean(vals),
                "sd": statistics.stdev(vals) if len(vals) > 1 else 0.0,
                "delta": (statistics.fmean(vals) - statistics.fmean(base))
                if base and arm != baseline
                else None,
            }
        )
    return rows


# ---------------------------------------------------------------------------
# spaCy
# ---------------------------------------------------------------------------


def make_doc(
    nlp,
    text: str,
    spans: list[tuple[int, int, str]],
    dominant: tuple[int, int] | None = None,
):
    """A Doc with ``spans`` (character offsets) in ``doc.spans["sc"]``.

    Offsets that don't fall on token boundaries are widened to the tokens
    they touch. ``dominant`` marks the dominant LITHOLOGY span, kept in
    ``doc.spans["dominant"]`` for scoring. Returns (doc, number of spans
    widened, number of spans dropped).
    """
    doc = nlp.make_doc(text)
    out, seen, widened, dropped = [], set(), 0, 0
    for s, e, label in spans:
        sp = doc.char_span(s, e, label=label, alignment_mode="expand")
        if sp is None or not len(sp):
            dropped += 1
            continue
        widened += (sp.start_char, sp.end_char) != (s, e)
        key = (sp.start, sp.end, label)
        if key not in seen:
            seen.add(key)
            out.append(sp)
    doc.spans[SPANS_KEY] = out
    if dominant:
        sp = doc.char_span(*dominant, label="LITHOLOGY", alignment_mode="expand")
        doc.spans["dominant"] = [sp] if sp is not None and len(sp) else []
    return doc, widened, dropped


def silver_doc(nlp, text: str):
    """A Doc with ``rules-v1``'s suggested spans (the silver labels)."""
    from nlp import rules as R

    sugg = R.suggest(text).spans
    dom = next(
        (
            (s.start, s.end)
            for s in sugg
            if s.label == "LITHOLOGY" and s.choices.get("role") == ["dominant"]
        ),
        None,
    )
    return make_doc(nlp, text, [(s.start, s.end, s.label) for s in sugg], dom)


def score_docs(nlp, gold_docs) -> dict[str, float]:
    """Span F1 (exact match) overall and per label, and dominant-lithology accuracy.

    Dominant lithology: of the texts whose labels mark one, the share where the
    model's first LITHOLOGY span has the same tokens.
    """
    from spacy.pipeline.spancat import spancat_score
    from spacy.training import Example

    # Not nlp.evaluate: it predicts on copies of the examples, and the
    # dominant-lithology check below needs the predicted spans.
    preds = nlp.pipe((d.text for d in gold_docs), batch_size=256)
    examples = [Example(p, g) for p, g in zip(preds, gold_docs, strict=True)]
    scores = spancat_score(examples, spans_key=SPANS_KEY)
    out = {"ALL": scores[f"spans_{SPANS_KEY}_f"] or 0.0}
    per = scores.get(f"spans_{SPANS_KEY}_per_type") or {}
    for lab in LABELS:
        out[lab] = per.get(lab, {}).get("f", 0.0)
    hit = n = 0
    for ex in examples:
        dom = ex.reference.spans.get("dominant")
        if not dom:
            continue
        n += 1
        pred = sorted(
            (
                s
                for s in ex.predicted.spans.get(SPANS_KEY, [])
                if s.label_ == "LITHOLOGY"
            ),
            key=lambda s: s.start,
        )
        hit += bool(pred) and (pred[0].start, pred[0].end) == (dom[0].start, dom[0].end)
    out["dominant LITHOLOGY"] = hit / n if n else 0.0
    return out


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def cmd_corpus(args) -> int:
    import spacy

    nlp = spacy.blank("en")
    df = load_corpus(
        args.corpus, splits={"train"}, terms=_set(args.terms), release=args.release
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    words = 0
    with (
        open(out / "pretrain.jsonl", "w", encoding="utf-8") as jl,
        open(out / "floret.txt", "w", encoding="utf-8") as fl,
    ):
        for doc in nlp.tokenizer.pipe(df["text"], batch_size=1000):
            jl.write(json.dumps({"text": doc.text}, ensure_ascii=False) + "\n")
            toks = [t.text for t in doc if not t.is_space]
            fl.write(" ".join(toks) + "\n")
            words += len(toks)
    stats = {
        "corpus": str(args.corpus),
        "release": args.release,
        "terms": args.terms,
        "texts": len(df),
        "chars": int(df["text"].str.len().sum()),
        "tokens": words,
    }
    (out / "corpus.json").write_text(json.dumps(stats, indent=1), encoding="utf-8")
    print(json.dumps(stats))
    return 0


def cmd_docbin(args) -> int:
    """Silver DocBins: nested train samples, and dev / dev_publisher samples."""
    import spacy
    from spacy.tokens import DocBin

    from nlp import rules as R

    nlp = spacy.blank("en")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    sizes = sorted(int(x) for x in args.train_sizes.split(","))
    stats = {
        "source": R.VERSION,
        "corpus": str(args.corpus),
        "seed": args.seed,
        "files": {},
    }

    def write(name: str, texts) -> None:
        db, n_spans, widened, dropped, labels = (
            DocBin(store_user_data=False),
            0,
            0,
            0,
            {},
        )
        for t in texts:
            doc, w, d = silver_doc(nlp, t)
            db.add(doc)
            n_spans += len(doc.spans[SPANS_KEY])
            widened, dropped = widened + w, dropped + d
            for sp in doc.spans[SPANS_KEY]:
                labels[sp.label_] = labels.get(sp.label_, 0) + 1
        db.to_disk(out / f"{name}.spacy")
        stats["files"][name] = {
            "docs": len(db),
            "spans": n_spans,
            "widened": widened,
            "dropped": dropped,
            "labels": labels,
        }
        print(name, json.dumps(stats["files"][name]))

    train = load_corpus(
        args.corpus, splits={"train"}, terms=_set(args.terms), release=args.release
    )
    for n, idx in nested_samples(len(train), sizes, args.seed).items():
        write(f"train_{n}", train["text"].iloc[idx])
    for split in ("dev", "dev_publisher"):
        df = load_corpus(args.corpus, splits={split})
        sizes = [min(args.eval_size, len(df))]
        if split == "dev":  # a smaller dev set for early stopping during training
            sizes.insert(0, min(args.early_stop_size, sizes[0]))
        idx = nested_samples(len(df), sizes, args.seed)
        write(split, df["text"].iloc[idx[sizes[-1]]])
        if split == "dev":
            write("dev_early", df["text"].iloc[idx[sizes[0]]])
    (out / "docbin.json").write_text(json.dumps(stats, indent=1), encoding="utf-8")
    return 0


def _train_one(job: dict) -> dict:
    """Train one (arm, size, seed) with ``spacy train``; score model-best on each eval set."""
    out = Path(job["out"])
    model = out / "model-best"
    if not (model / "meta.json").exists():
        out.mkdir(parents=True, exist_ok=True)
        cmd = [
            sys.executable,
            "-m",
            "spacy",
            "train",
            str(job["config"]),
            "--output",
            str(out),
            "--paths.train",
            job["train"],
            "--paths.dev",
            job["dev"],
            "--system.seed",
            str(job["seed"]),
            *job["overrides"],
            *job["extra"],
        ]
        t0 = time.time()
        with open(out / "train.log", "w", encoding="utf-8") as log:
            rc = subprocess.run(
                cmd, stdout=log, stderr=subprocess.STDOUT, env=job["env"], check=False
            ).returncode
        if rc:
            return {**job, "error": f"spacy train exit {rc}, see {out / 'train.log'}"}
        (out / "seconds").write_text(str(round(time.time() - t0)))
    scored = out / "scores.json"
    done = json.loads(scored.read_text(encoding="utf-8")) if scored.exists() else {}
    if set(job["evals"]) - set(done):
        import spacy
        from spacy.tokens import DocBin

        nlp = spacy.load(model)
        for name, path in job["evals"].items():
            if name not in done:
                done[name] = score_docs(
                    nlp, list(DocBin().from_disk(path).get_docs(nlp.vocab))
                )
        scored.write_text(json.dumps(done, indent=1), encoding="utf-8")
    secs = int((out / "seconds").read_text()) if (out / "seconds").exists() else None
    return {
        **job,
        "results": [
            {
                "arm": job["arm"],
                "size": job["size"],
                "seed": job["seed"],
                "eval": name,
                "scores": done[name],
                "train_seconds": secs,
            }
            for name in job["evals"]
        ],
    }


def cmd_run(args) -> int:
    data = Path(args.docbins)
    arms = [parse_arm(a) for a in args.arm]
    if "plain" not in {a.name for a in arms}:
        arms.insert(0, Arm("plain"))
    sizes = [int(x) for x in args.train_sizes.split(",")]
    seeds = [int(x) for x in args.seeds.split(",")]
    evals = {n: str(data / f"{n}.spacy") for n in args.evals.split(",")}
    env = {
        **os.environ,
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
    }
    early = data / "dev_early.spacy"
    jobs = [
        {
            "arm": a.name,
            "size": n,
            "seed": s,
            "config": str(args.config),
            "train": str(data / f"train_{n}.spacy"),
            "dev": str(early) if early.exists() else evals["dev"],
            "evals": evals,
            "overrides": a.overrides(),
            "extra": args.override or [],
            "env": env,
            "out": str(Path(args.out) / a.name / str(n) / str(s)),
        }
        for n in sizes
        for a in arms
        for s in seeds
    ]
    results_path = Path(args.out) / "results.jsonl"
    results_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"{len(jobs)} runs, {args.jobs} at a time")
    with concurrent.futures.ProcessPoolExecutor(args.jobs) as pool:
        for done in pool.map(_train_one, jobs):
            if "error" in done:
                print(
                    f"{done['arm']} {done['size']} seed {done['seed']}: {done['error']}"
                )
                continue
            with open(results_path, "a", encoding="utf-8") as fh:
                fh.writelines(json.dumps(r) + "\n" for r in done["results"])
            r = done["results"][0]
            print(
                f"{r['arm']:<10} {r['size']:>6} seed {r['seed']}: {r['eval']} "
                f"F {r['scores']['ALL']:.3f} ({r['train_seconds']} s)"
            )
    return cmd_report(argparse.Namespace(results=str(results_path), baseline="plain"))


def cmd_report(args) -> int:
    results = [
        json.loads(x)
        for x in Path(args.results).read_text(encoding="utf-8").splitlines()
        if x
    ]
    # A rerun appends: keep the last result per (arm, size, seed, eval).
    last = {(r["arm"], r["size"], r["seed"], r["eval"]): r for r in results}
    rows = summarise(list(last.values()), args.baseline)
    order = list(
        dict.fromkeys(r["arm"] for r in results)
    )  # the baseline, then as first run
    fields = ["ALL", *GO_FIELDS, *[x for x in LABELS if x not in GO_FIELDS]]
    for ev in sorted({r["eval"] for r in rows}):
        for size in sorted({r["size"] for r in rows if r["eval"] == ev}):
            sub = {
                (r["arm"], r["field"]): r
                for r in rows
                if r["eval"] == ev and r["size"] == size
            }
            arms = sorted(
                {a for a, _ in sub}, key=lambda a: (a != args.baseline, order.index(a))
            )
            n = max(r["n"] for r in sub.values())
            print(
                f"\n{ev}, {size} training texts, {n} seeds: F1 (or accuracy) x100, mean ± sd"
                f" [difference from {args.baseline}]"
            )
            print("| arm | " + " | ".join(fields) + " |")
            print("|---" * (len(fields) + 1) + "|")
            for a in arms:
                cells = []
                for f in fields:
                    r = sub.get((a, f))
                    if not r:
                        cells.append("")
                        continue
                    c = f"{100 * r['mean']:.1f} ± {100 * r['sd']:.1f}"
                    if r["delta"] is not None:
                        c += f" [{100 * r['delta']:+.1f}]"
                    cells.append(c)
                print(f"| {a} | " + " | ".join(cells) + " |")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _set(s: str | None) -> set[str] | None:
    return set(s.split(",")) if s else None


def main(argv: list[str] | None = None) -> int:
    from nlp import terms as T

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser(
        "corpus", help="train-split text for spacy pretrain (JSONL) and floret"
    )
    p.add_argument("--corpus", required=True)
    p.add_argument("--out", required=True)
    p.add_argument(
        "--release",
        choices=T.RELEASES,
        default=T.DEFAULT_RELEASE,
        help="#233: private (default) is every row; public only text a public "
        "release may carry, for a model whose weights may be published",
    )
    p.add_argument("--terms", help="terms classes to keep as well, e.g. public_domain")

    p = sub.add_parser(
        "docbin", help="silver (rules-v1) DocBins: nested train samples, dev sets"
    )
    p.add_argument("--corpus", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--train-sizes", default="500,2000")
    p.add_argument(
        "--eval-size", type=int, default=1000, help="texts in dev and dev_publisher"
    )
    p.add_argument(
        "--early-stop-size",
        type=int,
        default=300,
        help="texts in dev_early, the part of dev that training checks as it goes",
    )
    p.add_argument(
        "--release",
        choices=T.RELEASES,
        default=T.DEFAULT_RELEASE,
        help="#233 release for the train samples (dev sets are never trained on)",
    )
    p.add_argument("--terms", help="terms classes for the train samples as well")
    p.add_argument("--seed", type=int, default=240)

    p = sub.add_parser("run", help="train the arms x sizes x seeds grid and score it")
    p.add_argument("--docbins", required=True, help="directory from docbin")
    p.add_argument("--out", required=True)
    p.add_argument(
        "--arm",
        action="append",
        default=[],
        help="name[:vectors=DIR][:init_tok2vec=FILE]; repeat. 'plain' is always run",
    )
    p.add_argument("--train-sizes", default="500,2000")
    p.add_argument("--seeds", default="1,2,3")
    p.add_argument("--evals", default="dev,dev_publisher")
    p.add_argument("--config", default=str(CONFIG))
    p.add_argument("--jobs", type=int, default=8)
    p.add_argument(
        "--override",
        action="append",
        help="extra spacy train args, e.g. "
        "--override=--training.max_steps --override=2000",
    )

    p = sub.add_parser("report", help="table of a run's results.jsonl")
    p.add_argument("results")
    p.add_argument("--baseline", default="plain")
    args = ap.parse_args(argv)
    return {
        "corpus": cmd_corpus,
        "docbin": cmd_docbin,
        "run": cmd_run,
        "report": cmd_report,
    }[args.cmd](args)


if __name__ == "__main__":
    # Run as a script: import the rest of the package (nlp.rules) the way the
    # scripts in rocktalk/ do.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.exit(main())
