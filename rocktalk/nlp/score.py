"""Score suggested spans against labelled ones (#235, #239).

Scores any pre-annotator the same way: the rules (``rules-v1``), sibling
transfer, the encoder (``baseline-<version>``). Both sides are
:class:`nlp.labelstudio.Labelled`, matched by ``text_id``.

* **Spans:** precision, recall and F1 per label, both exact (same label,
  start and end) and by overlap (same label, any shared character; each
  span is matched at most once, largest overlap first).
* **Per-span choices:** accuracy on overlap-matched pairs where the labelled
  span has a value for that choice. Multiple-choice values (environment)
  count as right only when the sets are equal.
* **Per stratum:** every number again for each value of a task field, such
  as ``description_source`` or ``publisher``, or ``length`` (a bucket).

Thickness in metres and age as an interval overlap need #241's record
conversion (``ls_to_record.py``); they join here once it exists.
"""

from __future__ import annotations

import collections
from collections.abc import Callable, Iterable

from nlp import rules as R
from nlp.labelstudio import PER_SPAN, Labelled

LENGTH_BUCKETS = (
    (200, "<200"),
    (500, "200-499"),
    (1200, "500-1199"),
    (float("inf"), "1200+"),
)


def length_bucket(text: str) -> str:
    return next(name for top, name in LENGTH_BUCKETS if len(text) < top)


def stratum_of(field: str) -> Callable[[Labelled], str]:
    if field == "length":
        return lambda x: length_bucket(x.text)
    return lambda x: str(x.data.get(field) or "(none)")


def _match_overlap(gold: list[R.Span], pred: list[R.Span]) -> list[tuple[int, int]]:
    """One-to-one (gold, pred) pairs of the same label, largest overlap first."""
    cands = []
    for i, g in enumerate(gold):
        for j, p in enumerate(pred):
            ov = min(g.end, p.end) - max(g.start, p.start)
            if g.label == p.label and ov > 0:
                cands.append((ov, i, j))
    used_g, used_p, out = set(), set(), []
    for _, i, j in sorted(cands, reverse=True):
        if i not in used_g and j not in used_p:
            used_g.add(i)
            used_p.add(j)
            out.append((i, j))
    return out


class Tally:
    """Counts for one stratum."""

    def __init__(self):
        self.texts = 0
        self.exact = collections.Counter()  # (label, "tp"|"fp"|"fn")
        self.overlap = collections.Counter()
        self.choice = collections.Counter()  # (control, "right"|"total")

    def add(self, gold: Labelled, pred: Labelled) -> None:
        self.texts += 1
        g_keys = collections.Counter((s.label, s.start, s.end) for s in gold.spans)
        p_keys = collections.Counter((s.label, s.start, s.end) for s in pred.spans)
        for lab in R.LABELS:
            g = sum(v for k, v in g_keys.items() if k[0] == lab)
            p = sum(v for k, v in p_keys.items() if k[0] == lab)
            tp = sum(min(v, p_keys[k]) for k, v in g_keys.items() if k[0] == lab)
            self.exact[lab, "tp"] += tp
            self.exact[lab, "fp"] += p - tp
            self.exact[lab, "fn"] += g - tp
        pairs = _match_overlap(gold.spans, pred.spans)
        matched = collections.Counter(gold.spans[i].label for i, _ in pairs)
        for lab in R.LABELS:
            g = sum(1 for s in gold.spans if s.label == lab)
            p = sum(1 for s in pred.spans if s.label == lab)
            self.overlap[lab, "tp"] += matched[lab]
            self.overlap[lab, "fp"] += p - matched[lab]
            self.overlap[lab, "fn"] += g - matched[lab]
        for i, j in pairs:
            gs, ps = gold.spans[i], pred.spans[j]
            for name, lab, _, kind in PER_SPAN:
                if gs.label != lab or not gs.choices.get(name):
                    continue
                want, got = gs.choices[name], ps.choices.get(name) or []
                right = (
                    set(want) == set(got) if kind == "multiple" else got[:1] == want[:1]
                )
                self.choice[name, "total"] += 1
                self.choice[name, "right"] += right

    @staticmethod
    def prf(
        c: collections.Counter, labels: Iterable[str]
    ) -> tuple[float, float, float, int]:
        tp = sum(c[lab, "tp"] for lab in labels)
        fp = sum(c[lab, "fp"] for lab in labels)
        fn = sum(c[lab, "fn"] for lab in labels)
        p = tp / (tp + fp) if tp + fp else 0.0
        r = tp / (tp + fn) if tp + fn else 0.0
        f = 2 * p * r / (p + r) if p + r else 0.0
        return p, r, f, tp + fn

    def micro_f1(self, exact: bool = False) -> float:
        return self.prf(self.exact if exact else self.overlap, R.LABELS)[2]


def score(
    gold: Iterable[Labelled], pred: Iterable[Labelled], strata: tuple[str, ...] = ()
) -> dict[str, dict[str, Tally]]:
    """``{"all": {"all": Tally}, field: {value: Tally}}`` over texts in both."""
    by_id = {p.text_id: p for p in pred}
    out: dict[str, dict[str, Tally]] = {"all": collections.defaultdict(Tally)}
    funcs = {f: stratum_of(f) for f in strata}
    for f in strata:
        out[f] = collections.defaultdict(Tally)
    for g in gold:
        p = by_id.get(g.text_id)
        if p is None:
            continue
        out["all"]["all"].add(g, p)
        for f, fn in funcs.items():
            out[f][fn(g)].add(g, p)
    return out


def table(result: dict[str, dict[str, Tally]], name: str = "") -> str:
    """Markdown: per-label spans, per-span choices, then micro F1 per stratum."""
    t = result["all"]["all"]
    lines = [
        f"**{name}**, {t.texts} texts" if name else f"{t.texts} texts",
        "",
        "| Label | Gold spans | P (overlap) | R (overlap) | F1 (overlap) | F1 (exact) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for lab in (*R.LABELS, None):
        labs = R.LABELS if lab is None else (lab,)
        p, r, f, n = t.prf(t.overlap, labs)
        fe = t.prf(t.exact, labs)[2]
        lines.append(
            f"| {lab or '**all (micro)**'} | {n:,} | {p:.3f} | {r:.3f} | {f:.3f} | {fe:.3f} |"
        )
    if t.choice:
        lines += [
            "",
            "| Per-span choice | Matched spans with a value | Accuracy |",
            "|---|---:|---:|",
        ]
        for name, *_ in PER_SPAN:
            n = t.choice[name, "total"]
            if n:
                lines.append(f"| {name} | {n:,} | {t.choice[name, 'right'] / n:.3f} |")
    for field, groups in result.items():
        if field == "all":
            continue
        lines += [
            "",
            f"| {field} | Texts | F1 (overlap) | F1 (exact) |",
            "|---|---:|---:|---:|",
        ]
        for value, tally in sorted(groups.items(), key=lambda kv: -kv[1].texts):
            lines.append(
                f"| {value} | {tally.texts:,} | {tally.micro_f1():.3f} | "
                f"{tally.micro_f1(exact=True):.3f} |"
            )
    return "\n".join(lines) + "\n"


def as_dict(result: dict[str, dict[str, Tally]]) -> dict:
    """The numbers of :func:`table`, as JSON (a model's ``metrics.json``)."""

    def tally(t: Tally, full: bool) -> dict:
        out = {
            "texts": t.texts,
            "f1_overlap": round(t.micro_f1(), 4),
            "f1_exact": round(t.micro_f1(exact=True), 4),
        }
        if full:
            out["labels"] = {}
            for lab in R.LABELS:
                p, r, f, n = t.prf(t.overlap, (lab,))
                out["labels"][lab] = {
                    "gold": n,
                    "p_overlap": round(p, 4),
                    "r_overlap": round(r, 4),
                    "f1_overlap": round(f, 4),
                    "f1_exact": round(t.prf(t.exact, (lab,))[2], 4),
                }
            out["choices"] = {
                name: {
                    "n": t.choice[name, "total"],
                    "accuracy": round(
                        t.choice[name, "right"] / t.choice[name, "total"], 4
                    ),
                }
                for name, *_ in PER_SPAN
                if t.choice[name, "total"]
            }
        return out

    return {
        "all": tally(result["all"]["all"], True),
        **{
            f: {v: tally(t, False) for v, t in g.items()}
            for f, g in result.items()
            if f != "all"
        },
    }
