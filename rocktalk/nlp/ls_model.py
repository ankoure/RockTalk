"""The model in the labelling loop: train it, pre-annotate a batch, score it (#239, #245).

After each labelling batch (about 2,000 tasks), export the Label Studio
project as JSON, retrain on every annotation in it, score it on gold, then
pre-annotate the next batch's tasks:

    uv run --group encoder python rocktalk/nlp/ls_model.py train review/ls_export.json \
        --corpus-version <#234 snapshot>
    uv run --group encoder python rocktalk/nlp/ls_model.py score review/ls_export.json --split gold \
        --pred review/ls_export.baseline.json --pred-from prediction:rules-v1 \
        --pred-from prediction:<version>
    uv run --group encoder python rocktalk/nlp/ls_model.py predict review/nlp/models/<version> \
        queue.json --out queue.baseline.json
    uv run python rocktalk/nlp/artifacts.py publish review/nlp/models/<version>   # #236

``train`` learns from ``--from annotation`` (the default: the latest
annotation of each task that wasn't skipped) or from a pre-annotator's
predictions (``--from prediction:rules-v1``, to test the pipeline before
there are labels). Gold tasks (``tier: gold`` or a ``test`` split, #235)
are never trained on. Dev is the task's ``split`` (#234) if it has one,
else a stable hash of ``text_id``. The model's version, which is also its
Label Studio ``model_version``, is ``<name>-<corpus version>-<git sha>``
(name ``baseline``), and its folder holds the ``card.md`` and
``metrics.json`` that #236's ``nlp/artifacts.py`` publishes to
``s3://$BUCKET_NAME/nlp/models/<name>/<version>/``.

``predict`` adds the model's prediction to each task, with a ``score``
(confidence: Label Studio sorts by it, least sure first) and
``data.model_uncertainty``, which #245's batch order reads. GeoMaterial and
flags are copied from the task's ``rules-v1`` prediction. In Label Studio,
pick the model version to show in the project's Annotation settings.

``score`` compares annotations with each pre-annotator, per label, per
choice and per stratum, as markdown (``docs/nlp/results.md``).
"""

from __future__ import annotations

import argparse
import collections
import json
import subprocess
import sys
import time
from pathlib import Path

if __package__ in (
    None,
    "",
):  # run as rocktalk/nlp/ls_model.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nlp import labelstudio as LS
from nlp import rules as R
from nlp import score as S


def _load(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else [data]


def _items(tasks: list[dict], source: str) -> list[LS.Labelled]:
    return [x for x in (LS.labelled(t, source) for t in tasks) if x is not None]


BASE_LICENSES = {"microsoft/deberta-v3": "MIT", "answerdotai/ModernBERT": "Apache-2.0"}


def _git_sha() -> tuple[str, bool]:
    """The commit of the code doing the training, and whether the tree has changes."""
    here = Path(__file__).resolve().parent
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=here,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        dirty = bool(
            subprocess.run(
                ["git", "status", "--porcelain", "--untracked-files=no"],
                cwd=here,
                capture_output=True,
                text=True,
            ).stdout.strip()
        )
        return sha, dirty
    except (OSError, subprocess.CalledProcessError):
        return "0000000", True


def _card(meta: dict, info: dict, dev_table: str) -> str:
    """card.md as #236's nlp/artifacts.py reads it: key: value front matter, then
    Intended use, Training, Scores, Known failures."""
    front = {
        k: meta[k]
        for k in (
            "name",
            "version",
            "base_model",
            "base_model_license",
            "corpus_version",
            "dataset_version",
            "scheme_version",
        )
    }
    front["terms_classes"] = "[" + ", ".join(meta["train_terms"]) + "]"
    front["git_sha"] = meta["git_sha"]
    hist = "\n".join(
        f"| {r['epoch']} | {r['loss']:.4f} | {r.get('dev_f1_exact', float('nan')):.3f} | "
        f"{r.get('dev_f1_overlap', float('nan')):.3f} | {r['train_s']:.0f} |"
        for r in info["history"]
    )
    terms = ", ".join(f"{k} {v:,}" for k, v in meta["train_terms"].items())
    silver = meta["label_source"].startswith("prediction:")
    scored_against = (
        "Dev scores against the pre-annotator's suggestions (silver), not human labels: they show "
        "the model can learn the labels, not that they are right."
        if silver
        else "Dev scores against the human labels of the dev split."
    )
    first_failure = (
        "Trained on a pre-annotator's suggestions, so it learns their mistakes too."
        if silver
        else "Labels from one annotator."
    )
    return (
        "---\n"
        + "".join(f"{k}: {v}\n" for k, v in front.items())
        + f"""---

# {meta["version"]}

## Intended use

The encoder span tagger in RockTalk's labelling loop (#239). It pre-annotates
map-unit descriptions in Label Studio (#244, #245) as model version
`{meta["version"]}`: spans for {", ".join(meta["labels"])}; per-span choices
({", ".join(h[0] for h in meta["heads"])}); THICKNESS -> PART relations by the
rules' heuristic; a task `score` (1 - uncertainty) and a `score` per span.
A labelling aid: its suggestions are accepted or fixed by hand. Records written
into RockTalk from it (#236) go through #241's record conversion.

## Training

- **Base:** `{meta["base_model"]}` ({meta["base_model_license"]}).
- **Labels from:** `{meta["label_source"]}` in `{meta["export"]}`.
- **Texts:** {meta["n_train"]:,} train, {meta["n_dev"]:,} dev; {meta["n_test_held_out"]:,} gold/test
  texts held out, never trained on.
- **Terms classes of the training texts (#233):** {terms}.
- **Code:** commit `{meta["git_sha"][:7]}`{" with uncommitted changes" if meta["git_dirty"] else ""}.
- **Time:** {info["train_seconds"] / 60:.1f} min on {info["device"]}, best epoch {info["best_epoch"]}.
- **Settings:** `{json.dumps(meta["config"])}`.

| Epoch | Loss | Dev F1 exact | Dev F1 overlap | Seconds |
|---|---:|---:|---:|---:|
{hist}

## Scores

{scored_against}
Gold scores (#235), when run, are in `metrics.json` and `docs/nlp/results.md`.

{dev_table or "No dev split."}
## Known failures

- {first_failure}
- GeoMaterial and flags are not predicted: the prediction copies the rules'.
- Relations come from a heuristic over the predicted spans, not from the model.
- Texts longer than {meta["config"]["max_len"]} tokens are read in overlapping windows.
- US geological map units, in English.
"""
    )


def cmd_train(args) -> int:
    import torch

    from nlp import encoder as E

    tasks = _load(args.export)
    items = _items(tasks, args.label_from)
    split = collections.defaultdict(list)
    for it in items:
        split[E.dev_split(it, args.dev_pct)].append(it)
    train, dev = split["train"], split["dev"]
    if args.max_train and len(train) > args.max_train:
        train = sorted(train, key=lambda x: x.text_id)[: args.max_train]
    if args.max_dev and len(dev) > args.max_dev:
        dev = sorted(dev, key=lambda x: x.text_id)[: args.max_dev]
    print(
        f"{len(items)} labelled tasks from {args.label_from}: {len(train)} train, {len(dev)} dev, "
        f"{len(split['test'])} gold/test held out"
    )
    given = {
        "base": args.base,
        "epochs": args.epochs,
        "lr": args.lr,
        "budget": args.budget,
        "max_len": args.max_len,
        "patience": args.patience,
        "seed": args.seed,
    }
    cfg = E.TrainConfig(**{k: v for k, v in given.items() if v is not None})
    sha, dirty = _git_sha()
    version = args.version or f"{args.name}-{args.corpus_version}-{sha[:7]}"
    out = args.out or Path("review/nlp/models") / version
    if (out / "card.md").exists():
        raise SystemExit(f"{out} already holds a model: a version is never replaced")
    device = torch.device(args.device) if args.device else None
    model, tok, info = E.train(
        train, dev, cfg, device, log=lambda m: print(m, flush=True)
    )
    dev_table, dev_scores = "", None
    if dev:
        preds = E.predict(
            model, tok, [d.text for d in dev], cfg.max_len, cfg.stride, cfg.budget
        )
        res = S.score(
            dev,
            [E.as_labelled(d, p) for d, p in zip(dev, preds)],
            ("description_source", "length"),
        )
        dev_table, dev_scores = S.table(res, f"{version} on dev"), S.as_dict(res)
        print(dev_table)
    license_ = args.base_license or next(
        (v for k, v in BASE_LICENSES.items() if cfg.base.startswith(k)), "unknown"
    )
    dataset_version = args.dataset_version or (
        args.label_from.split(":", 1)[1]
        if args.label_from.startswith("prediction:")
        else "unversioned"
    )
    meta = {
        "name": args.name,
        "version": version,
        "base_model": cfg.base,
        "base_model_license": license_,
        "corpus_version": args.corpus_version,
        "dataset_version": dataset_version,
        "scheme_version": args.scheme_version,
        "git_sha": sha,
        "git_dirty": dirty,
        "label_source": args.label_from,
        "export": str(args.export),
        "n_train": len(train),
        "n_dev": len(dev),
        "n_test_held_out": len(split["test"]),
        "train_terms": dict(
            collections.Counter(
                t.data.get("terms_class") or "unknown" for t in train
            ).most_common()
        ),
        "config": cfg.__dict__,
        "train": info,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "labels": list(model.labels),
        "heads": [list(h) for h in model.heads],
    }
    metrics = {
        "version": version,
        "gold": None,
        "dev": {"label_source": args.label_from, "scores": dev_scores},
        "train_seconds": info["train_seconds"],
        "device": info["device"],
    }
    E.save(
        model,
        tok,
        out,
        meta,
        {
            "card.md": _card(meta, info, dev_table),
            "metrics.json": json.dumps(metrics, indent=2),
        },
    )
    print(f"{version}: {info['train_seconds'] / 60:.1f} min -> {out}")
    return 0


def cmd_predict(args) -> int:
    import torch

    from nlp import encoder as E

    device = torch.device(args.device) if args.device else None
    model, tok, meta = E.load(args.model, device)
    if args.threads:
        torch.set_num_threads(args.threads)
    version = args.version or meta.get("version") or meta["name"]
    tasks = _load(args.tasks)
    if args.limit:
        tasks = tasks[: args.limit]
    texts = [t["data"]["text"] for t in tasks]
    cfg = meta["config"]
    t0 = time.time()
    preds = E.predict(
        model,
        tok,
        texts,
        cfg["max_len"],
        cfg["stride"],
        args.budget,
        next(model.parameters()).device,
    )
    secs = max(time.time() - t0, 1e-6)
    for t, p in zip(tasks, preds):
        # GeoMaterial and flags: the model doesn't predict them, so keep the rules'.
        # #245's plan files carry the rules' values as data.*_prefill instead.
        doc = LS.labelled(t, f"prediction:{args.doc_from}") if args.doc_from else None
        geo = doc.geomaterial if doc else t["data"].get("geomaterial_prefill")
        flags = doc.flags if doc else t["data"].get("flags_prefill")
        t["predictions"] = [
            x for x in t.get("predictions") or [] if x.get("model_version") != version
        ]
        t["predictions"].append(
            LS.prediction(
                R.Suggestions(p.spans, p.relations),
                version,
                geo,
                flags,
                score=1 - p.uncertainty,
            )
        )
        t["data"]["model_uncertainty"] = round(p.uncertainty, 4)
    units = sum(len(t["data"].get("unit_ids") or [1]) for t in tasks)
    dev_name = (
        torch.cuda.get_device_name(0)
        if next(model.parameters()).is_cuda
        else f"CPU, {torch.get_num_threads()} threads"
    )
    print(
        f"{len(tasks)} texts ({units} units) in {secs:.1f}s on {dev_name}: "
        f"{len(tasks) / secs * 60:,.0f} texts/min, {units / secs * 60:,.0f} units/min"
    )
    unc = sorted(p.uncertainty for p in preds)
    if unc:
        q = lambda f: unc[min(len(unc) - 1, int(f * len(unc)))]  # noqa: E731
        print(f"uncertainty: median {q(0.5):.3f}, p90 {q(0.9):.3f}, max {unc[-1]:.3f}")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(tasks, ensure_ascii=False), encoding="utf-8")
        print(f"-> {args.out} (prediction {version})")
    return 0


def cmd_score(args) -> int:
    gold_tasks = _load(args.gold)
    gold = _items(gold_tasks, args.gold_from)
    if args.split:
        gold = [
            g for g in gold if args.split in (g.data.get("split"), g.data.get("tier"))
        ]
    pred_tasks = _load(args.pred) if args.pred else gold_tasks
    strata = tuple(s for s in (args.strata or "").split(",") if s)
    out = []
    for source in args.pred_from:
        res = S.score(gold, _items(pred_tasks, source), strata)
        out.append(S.table(res, f"{source} against {args.gold_from}"))
    text = "\n".join(out)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("train", help="fine-tune the encoder on a Label Studio export")
    p.add_argument(
        "export", type=Path, help="Label Studio JSON export (or a tasks file)"
    )
    p.add_argument(
        "--from",
        dest="label_from",
        default="annotation",
        help="annotation, or prediction:<model_version> (default: annotation)",
    )
    p.add_argument("--name", default="baseline", help="model name (default: baseline)")
    p.add_argument(
        "--corpus-version", default="unversioned", help="#234's corpus snapshot"
    )
    p.add_argument(
        "--dataset-version",
        default=None,
        help="#243's dataset version (default: the --from model version, or unversioned)",
    )
    p.add_argument(
        "--scheme-version", default="draft", help="#241's scheme (default: draft)"
    )
    p.add_argument(
        "--version",
        default=None,
        help="override <name>-<corpus version>-<git sha>, the Label Studio model_version",
    )
    p.add_argument(
        "--out",
        type=Path,
        default=None,
        help="model folder (default: review/nlp/models/<version>)",
    )
    p.add_argument(
        "--base-license",
        default=None,
        help="the base model's licence, if it isn't DeBERTa-v3 (MIT) or ModernBERT (Apache-2.0)",
    )
    # Defaults for these are nlp.encoder.TrainConfig's.
    p.add_argument(
        "--base", default=None, help="Hugging Face encoder (default: DeBERTa-v3-base)"
    )
    p.add_argument("--epochs", type=int, default=None)
    p.add_argument("--lr", type=float, default=None)
    p.add_argument("--budget", type=int, default=None, help="padded tokens per batch")
    p.add_argument("--max-len", type=int, default=None, help="tokens per window")
    p.add_argument(
        "--patience", type=int, default=None, help="epochs without a better dev F1"
    )
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--dev-pct", type=int, default=10)
    p.add_argument("--max-train", type=int, default=None)
    p.add_argument("--max-dev", type=int, default=2000)
    p.add_argument(
        "--device", default=None, help="cuda or cpu (default: cuda if there is one)"
    )
    p = sub.add_parser(
        "predict", help="add the model's prediction to Label Studio tasks"
    )
    p.add_argument("model", type=Path)
    p.add_argument("tasks", type=Path)
    p.add_argument("--out", type=Path, default=None)
    p.add_argument(
        "--version", default=None, help="model_version (default: the model's name)"
    )
    p.add_argument(
        "--doc-from",
        default="rules-v1",
        help="model_version whose GeoMaterial and flags to copy ('' for none)",
    )
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--budget", type=int, default=4096, help="padded tokens per batch")
    p.add_argument("--device", default=None)
    p.add_argument("--threads", type=int, default=None, help="CPU threads")
    p = sub.add_parser("score", help="score pre-annotators against annotations")
    p.add_argument("gold", type=Path, help="Label Studio export with the annotations")
    p.add_argument(
        "--pred",
        type=Path,
        default=None,
        help="tasks file with the predictions (default: the export itself)",
    )
    p.add_argument("--gold-from", default="annotation")
    p.add_argument(
        "--pred-from",
        action="append",
        required=True,
        help="prediction:<model_version>; repeat to compare several",
    )
    p.add_argument(
        "--split", default=None, help="only tasks with this split or tier, e.g. gold"
    )
    p.add_argument("--strata", default="description_source,length")
    p.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)
    return {"train": cmd_train, "predict": cmd_predict, "score": cmd_score}[args.cmd](
        args
    )


if __name__ == "__main__":
    sys.exit(main())
