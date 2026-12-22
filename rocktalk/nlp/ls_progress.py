"""Progress report on the labelling (#244, #245).

From a Label Studio export, the plan, and the batch files imported:

* **Done:** tasks labelled, per tier.
* **Pace:** median seconds per task (Label Studio's ``lead_time``) by length
  bucket, and the hours left to finish each tier at that pace. A bucket with
  fewer than :data:`MIN_TIMED` timed tasks uses the overall median.
* **Acceptance per pre-annotator:** the share of suggested spans kept
  unchanged, per label (:func:`nlp.ls_checks.acceptance`).
* **Checks:** how many labelled tasks each check lists.
* **Blind re-labels:** span agreement between each re-label and the earlier
  annotation of the same text, exact label and offsets, overall and per
  label (F1), and the agreement of the per-span choices on matched spans
  (:class:`nlp.score.Tally`).
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict

from nlp import labelstudio as LS
from nlp import ls_checks as C
from nlp import rules as R
from nlp import score as S
from nlp.ls_export import labelled, shown_prediction
from nlp.order import TIERS, length_bucket

MIN_TIMED = 10


def _bucket(task: dict) -> str:
    d = task.get("data", task)
    return d.get("length_bucket") or length_bucket(len(d.get("text", "")))


def _labelled(task: dict, ann: dict) -> LS.Labelled:
    """A task's annotation as :class:`nlp.score.Tally` reads it."""
    d = task["data"]
    spans, relations, geo, flags = LS.parse_result(d["text"], ann.get("result") or [])
    return LS.Labelled(
        str(d.get("text_id")), d["text"], spans, relations, d, geo, flags
    )


def span_f1(a: list, b: list) -> float | None:
    sa = Counter((r.label, r.start, r.end) for r in a)
    sb = Counter((r.label, r.start, r.end) for r in b)
    if not sa and not sb:
        return None
    return 2 * sum((sa & sb).values()) / (sum(sa.values()) + sum(sb.values()))


def progress(
    plan: list[dict], exported: list[dict], imported: dict | None = None
) -> dict:
    pairs = labelled(exported)
    main = [(t, a) for t, a in pairs if not t["data"].get("relabel_of")]
    done_ids = {t["data"]["text_id"] for t, _ in main}

    tiers = Counter(t["data"]["tier"] for t in plan)
    tiers_done = Counter(t["data"].get("tier", "?") for t, _ in main)

    times: dict[str, list[float]] = defaultdict(list)
    for t, a in main:
        if a.get("lead_time"):
            times[_bucket(t)].append(float(a["lead_time"]))
    every = [x for v in times.values() for x in v]
    overall = statistics.median(every) if every else None
    per_bucket = {b: (statistics.median(v), len(v)) for b, v in times.items()}

    def secs(bucket: str) -> float | None:
        med, n = per_bucket.get(bucket, (None, 0))
        return med if n >= MIN_TIMED else overall

    left: dict[str, float] = defaultdict(float)
    left_tasks: Counter = Counter()
    for t in plan:
        d = t["data"]
        if d["text_id"] in done_ids:
            continue
        left_tasks[d["tier"]] += 1
        s = secs(_bucket(t))
        if s is not None:
            left[d["tier"]] += s / 3600

    shown = {
        i: p for i, (t, _) in enumerate(main) if (p := shown_prediction(t, imported))
    }
    acc = C.acceptance(main, shown)

    findings = C.run_checks(main)

    first = {t["data"]["text_id"]: (t, a) for t, a in main}
    f1s = []
    relabel_tally = S.Tally()
    for t, a in pairs:
        orig_id = t["data"].get("relabel_of")
        orig = first.get(orig_id or "")
        if orig_id and orig is not None:
            og, oa = orig
            g, p = _labelled(og, oa), _labelled(t, a)
            relabel_tally.add(g, p)
            f = span_f1(g.spans, p.spans)
            if f is not None:
                f1s.append(f)

    t = relabel_tally
    return {
        "labelled": len(main),
        "plan": len(plan),
        "tiers": {
            k: (tiers_done[k], tiers[k], left_tasks[k], left.get(k))
            for k in TIERS
            if tiers[k]
        },
        "pace": {
            "overall_s": overall,
            "timed": len(every),
            "by_bucket": dict(
                sorted(
                    per_bucket.items(),
                    key=lambda kv: int(kv[0].split("-")[0].rstrip("+")),
                )
            ),
        },
        "acceptance": acc,
        "checks": C.summary(findings, len(main)),
        "findings": findings,
        "relabel": {
            "tasks": len(f1s),
            "mean_f1": statistics.mean(f1s) if f1s else None,
            "per_label_f1": {
                lab: t.prf(t.exact, (lab,))[2]
                for lab in R.LABELS
                if t.prf(t.exact, (lab,))[3]
            },
            "choices": {
                name: (
                    t.choice[name, "right"] / t.choice[name, "total"],
                    t.choice[name, "total"],
                )
                for name, *_ in LS.PER_SPAN
                if t.choice[name, "total"]
            },
        },
    }


def format_report(p: dict) -> str:
    lines = [f"{p['labelled']} of {p['plan']} texts labelled"]
    lines.append(f"{'tier':<9}{'done':>7}{'of':>8}{'left':>8}{'hours left':>12}")
    total_h = 0.0
    for tier, (done, n, left, hours) in p["tiers"].items():
        total_h += hours or 0
        lines.append(
            f"{tier:<9}{done:>7}{n:>8}{left:>8}{'' if hours is None else f'{hours:,.0f}':>12}"
        )
    pace = p["pace"]
    if pace["overall_s"] is None:
        lines.append("pace: no timed annotations yet")
    else:
        lines.append(f"hours left in all tiers: {total_h:,.0f}")
        lines.append(
            f"pace: median {pace['overall_s']:.0f} s per task over {pace['timed']} timed"
        )
        for b, (med, n) in pace["by_bucket"].items():
            lines.append(f"  {b + ' chars':<14}{med:>6.0f} s  ({n} tasks)")
    if p["acceptance"]:
        lines.append("acceptance of suggestions (spans kept unchanged):")
        for version, acc in sorted(p["acceptance"].items()):
            rate = acc.rate()
            per = ", ".join(
                f"{lab} {r:.0%}" for lab in R.LABELS if (r := acc.rate(lab)) is not None
            )
            lines.append(
                f"  {version}: {'-' if rate is None else f'{rate:.0%}'} over {acc.tasks} tasks, "
                f"{acc.unchanged_tasks} submitted unchanged; added {sum(acc.added.values())} spans"
            )
            if per:
                lines.append(f"    {per}")
            if acc.geomaterial:
                lines.append(
                    "    GeoMaterial: "
                    + ", ".join(f"{k} {v}" for k, v in acc.geomaterial.most_common())
                )
    lines.append("checks (labelled tasks listed):")
    for check, s in p["checks"].items():
        lines.append(f"  {check:<32}{s['tasks']:>6}  {s['rate']:.1%}")
    r = p["relabel"]
    if r["tasks"]:
        lines.append(
            f"blind re-labels: {r['tasks']}, span F1 against the first label {r['mean_f1']:.2f}"
        )
        per = ", ".join(f"{lab} {v:.2f}" for lab, v in r["per_label_f1"].items())
        if per:
            lines.append(f"  by label (exact F1): {per}")
        ch = ", ".join(f"{name} {v:.0%} ({n})" for name, (v, n) in r["choices"].items())
        if ch:
            lines.append(f"  choices on matched spans: {ch}")
    return "\n".join(lines)
