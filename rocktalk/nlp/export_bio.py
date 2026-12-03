"""Token-level BIO tags from a dataset version, for encoder training (#243, #239).

    uv run python -m nlp.export_bio dataset/v0.1 [--out dataset/v0.1/bio]

Writes ``bio/<split>.jsonl`` and ``bio/labels.json``. Each line holds:

* ``tokens``, with their character ``starts`` and ``ends`` in ``text``:
  words and single punctuation marks (``\\w+|[^\\w\\s]``). Label Studio
  snaps spans to whole words, so a span starts and ends on token
  boundaries.
* ``tags``: ``[token][label]``, BIO per span label (O=0, B=1, I=2), in
  ``labels.json`` order. #239's ``nlp.bio.tags`` makes the same tags for
  subword tokens. Spans of different labels may overlap or nest.
* ``ner_tags``: one tag per token ("B-AGE", "I-AGE", "O"), for
  token-classification scripts that take a single sequence. Where spans
  overlap, the one that starts first wins, then the longer. The others are
  counted as dropped.
* ``spans``: each human span's label, token range and per-span choices,
  for per-span heads (kind, role, basis, environment).

Only human spans are tagged. A span whose boundary falls inside a token is
counted as misaligned, and the token is tagged anyway.
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

if __package__ in (None, ""):  # run as a script: rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nlp import rules as R  # noqa: E402
from nlp.build_dataset import SPLITS, read_rows  # noqa: E402

TOKEN = re.compile(r"\w+|[^\w\s]")
O, B, I = 0, 1, 2  # noqa: E741


def tokenize(text: str) -> list[tuple[str, int, int]]:
    return [(m.group(), m.start(), m.end()) for m in TOKEN.finditer(text)]


def _covered(offsets: list[tuple[int, int]], start: int, end: int) -> list[int]:
    return [t for t, (s, e) in enumerate(offsets) if s < end and e > start]


def label_tags(
    offsets: list[tuple[int, int]],
    spans: list[tuple[str, int, int]],
    labels: tuple[str, ...] = R.LABELS,
) -> list[list[int]]:
    """``[token][label]`` BIO tags. A token is in a span if their characters overlap."""
    out = [[O] * len(labels) for _ in offsets]
    index = {lab: k for k, lab in enumerate(labels)}
    for lab, s, e in sorted(spans, key=lambda x: (x[1], -x[2])):
        k = index[lab]
        for i, t in enumerate(_covered(offsets, s, e)):
            if i == 0:
                out[t][k] = B
            elif out[t][k] == O:  # a touching span of the same label keeps its own B
                out[t][k] = I
    return out


def flat_tags(
    offsets: list[tuple[int, int]], spans: list[tuple[str, int, int]]
) -> tuple[list[str], list[str]]:
    """One tag per token, and the labels of spans dropped because they overlap another."""
    tags = ["O"] * len(offsets)
    dropped = []
    for lab, s, e in sorted(
        spans, key=lambda x: (x[1], -(x[2] - x[1]), R.LABELS.index(x[0]))
    ):
        toks = _covered(offsets, s, e)
        if not toks or any(tags[t] != "O" for t in toks):
            dropped.append(lab)
            continue
        tags[toks[0]] = f"B-{lab}"
        for t in toks[1:]:
            tags[t] = f"I-{lab}"
    return tags, dropped


def bio_row(row: dict) -> tuple[dict, dict]:
    """One dataset row -> its BIO line, and counts (spans, dropped, misaligned)."""
    toks = tokenize(row["text"])
    offsets = [(s, e) for _, s, e in toks]
    starts, ends = {s for s, _ in offsets}, {e for _, e in offsets}
    human = [
        s
        for s in row["spans"]
        if s["provenance"] == "human"
        and s["start"] is not None
        and s["label"] in R.LABELS
    ]
    spans = [(s["label"], s["start"], s["end"]) for s in human]
    flat, dropped = flat_tags(offsets, spans)
    stats = collections.Counter(spans=len(spans), tokens=len(toks))
    for lab in dropped:
        stats[f"dropped:{lab}"] += 1
    out_spans = []
    for s in human:
        stats["misaligned"] += s["start"] not in starts or s["end"] not in ends
        cov = _covered(offsets, s["start"], s["end"])
        out_spans.append(
            {
                "label": s["label"],
                "start": s["start"],
                "end": s["end"],
                "token_start": cov[0] if cov else None,
                "token_end": cov[-1] + 1 if cov else None,
                "choices": json.loads(s["value"]) if s["value"] else {},
                "origin": s["origin"],
            }
        )
    line = {
        "text_id": row["text_id"],
        "split": row["split"],
        "tier": row["tier"],
        "text": row["text"],
        "tokens": [t for t, _, _ in toks],
        "starts": [s for s, _ in offsets],
        "ends": [e for _, e in offsets],
        "tags": label_tags(offsets, spans),
        "ner_tags": flat,
        "spans": out_spans,
    }
    return line, stats


def export(
    version_dir: Path, out: Path | None = None
) -> dict[str, collections.Counter]:
    out = out or version_dir / "bio"
    out.mkdir(parents=True, exist_ok=True)
    rows = read_rows(version_dir)
    report: dict[str, collections.Counter] = {}
    for split in SPLITS:
        part = [r for r in rows if r["split"] == split]
        if not part:
            continue
        total = collections.Counter(rows=len(part))
        with open(out / f"{split}.jsonl", "w", encoding="utf-8", newline="\n") as fh:
            for r in part:
                line, stats = bio_row(r)
                total.update(stats)
                fh.write(json.dumps(line, ensure_ascii=False) + "\n")
        report[split] = total
    labels = {
        "labels": list(R.LABELS),
        "tags": ["O", "B", "I"],
        "ner_tags": ["O"] + [f"{p}-{lab}" for lab in R.LABELS for p in ("B", "I")],
    }
    (out / "labels.json").write_text(
        json.dumps(labels, indent=2) + "\n", encoding="utf-8"
    )
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("version_dir", type=Path)
    ap.add_argument("--out", type=Path, help="default: <version_dir>/bio")
    args = ap.parse_args(argv)
    for split, c in export(args.version_dir, args.out).items():
        dropped = sum(v for k, v in c.items() if k.startswith("dropped:"))
        print(
            f"{split}: {c['rows']} texts, {c['tokens']} tokens, {c['spans']} spans, "
            f"{dropped} left out of ner_tags (overlap), {c['misaligned']} misaligned"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
