"""Checks on labelled tasks, and how often suggestions were accepted (#245).

Run over a Label Studio export after every batch (``ls_tasks.py checks``).
Each check lists the tasks to look at again:

* ``age_unparsed``: an ``AGE`` span ``harmonize/age.py`` can't parse.
* ``thickness_no_number``: a ``THICKNESS`` span with no number in it, in
  digits or words.
* ``thickness_worded``: a ``THICKNESS`` span whose number is in words only
  ("several meters thick"): the worded form the rules suggest on purpose.
  Each one needs a decision when the record is built, so they list
  separately from the real gaps.
* ``thickness_kind_missing``: a ``THICKNESS`` span with no kind chosen.
* ``no_dominant_lithology``: no ``LITHOLOGY`` span with the role
  ``dominant`` (tasks flagged "not a unit description", "OCR garbage" or
  "several units in one text" are skipped: with several units there needn't
  be one).
* ``environment_missing``: a ``DEPOSITION`` span with no environment.
* ``environment_outside_vocabulary``: an environment the vocabulary
  (:data:`nlp.rules.ENVIRONMENTS`) doesn't hold, such as one from an older
  config.
* ``hazard_type_missing``: a ``HAZARD`` span with no type chosen.
* ``relation_orphan``: a ``THICKNESS`` span with no ``applies_to`` relation
  while the task names a ``PART``. An unlinked thickness applies to the
  whole unit, so this only lists a thickness alongside named parts.
* ``genesis_disagrees``: the UGS ``Genesis`` field names an environment and
  no ``DEPOSITION`` span has one of the same family ("glacial: till" and
  "glacial" are one family). The crosswalk is the environment patterns
  themselves, run over the Genesis value.
* ``geomaterial_disagrees``: the source's GeMS GeoMaterial and the labelled
  dominant GeoMaterial are on different branches of the GeoMaterial tree
  (skipped for "several units in one text" too).
* ``geomaterial_missing``: the task names no dominant GeoMaterial.
* ``needs_second_look``: the task carries the "needs a second look" flag.
* ``has_note``: the labeller left a note.

:func:`view_payloads` turns each list into a Label Studio Data Manager view
(a filter on task ids) to fix them in.

:func:`acceptance` compares each labelled task with the suggestions it was
shown: a suggested span is ``accepted`` when the final annotation has a span
with the same label, offsets and choices, ``edited`` when a span with the
same label overlaps it, and ``deleted`` otherwise. Spans the labeller added
count as ``added``.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache

from harmonize.age import parse_age
from nlp import labelstudio as LS
from nlp import rules as R
from nlp.ls_export import Labels, Region, parse_result

CHECKS = (
    "age_unparsed",
    "thickness_no_number",
    "thickness_worded",
    "thickness_kind_missing",
    "no_dominant_lithology",
    "environment_missing",
    "environment_outside_vocabulary",
    "hazard_type_missing",
    "relation_orphan",
    "genesis_disagrees",
    "geomaterial_disagrees",
    "geomaterial_missing",
    "needs_second_look",
    "has_note",
)
SKIP_FLAGS = {"not a unit description", "OCR garbage"}
# With several units in one text there needn't be one dominant lithology or
# GeoMaterial, and the source's doesn't have to match the labelled one.
SKIP_DOM = SKIP_FLAGS | {"several units in one text"}
MAX_VIEW_FILTERS = 500
_DIGIT = re.compile(r"\d")
# A number in words: the teens the first version missed, and the loose words
# the rules suggest as worded thicknesses ("a few", "several meters thick",
# "tens of meters thick").
_WORDS = re.compile(
    r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
    r"|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen"
    r"|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
    r"|hundred|thousand|million|billion|dozens?|couple|few|several|many"
    r"|tens|hundreds|thousands)\b",
    re.I,
)


def family(env: str) -> str:
    return env.split(":")[0].strip()


# Genesis values word things the descriptions don't: "volcanic", "human derived",
# "catastrophic gravity slide". Searched besides the environment patterns.
_GENESIS_EXTRA = (
    ("volcanic", r"volcanic|lavas?|pyroclastic|tuffs?|ash|ignimbrites?"),
    ("spring", r"springs?"),
    ("tidal", r"mudflats?|tidal"),
    ("anthropogenic", r"human|artificial|fill"),
    ("mass wasting", r"slides?|gravity|slump\w*"),
)


@lru_cache(maxsize=1)
def _genesis_res() -> list[tuple[str, re.Pattern]]:
    return [
        (env, re.compile(rf"\b(?:{pat})\b", re.I))
        for env, pat in (*R.ENVIRONMENTS, *_GENESIS_EXTRA)
    ]


def genesis_environments(genesis: str | None) -> set[str]:
    """Environments a UGS Genesis value names, by the environment patterns
    (a hyphen before the word allowed: "shallow-marine") and a few more."""
    if not genesis:
        return set()
    return {env for env, pat in _genesis_res() if pat.search(genesis)}


def _geo_related(a: list[str] | None, b: list[str] | None) -> bool:
    """Same term, or one is an ancestor of the other."""
    if not a or not b:
        return False
    n = min(len(a), len(b))
    return a[:n] == b[:n]


@dataclass
class Finding:
    check: str
    task_id: int | None
    text_id: str
    detail: str


def check_task(task: dict, labels: Labels) -> list[Finding]:
    d = task.get("data", {})
    tid, text_id = task.get("id"), d.get("text_id", "")
    out: list[Finding] = []

    def add(check: str, detail: str) -> None:
        out.append(Finding(check, tid, text_id, detail))

    for r in labels.by_label("AGE"):
        if parse_age(r.text) is None:
            add("age_unparsed", r.text)
    for r in labels.by_label("THICKNESS"):
        digit, word = _DIGIT.search(r.text), _WORDS.search(r.text)
        if not digit and not word:
            add("thickness_no_number", r.text)
        elif not digit:
            add("thickness_worded", r.text)
        if not r.choices.get("thickness_kind"):
            add("thickness_kind_missing", r.text)
    skipped = bool(SKIP_FLAGS & set(labels.flags))
    dom_skipped = bool(SKIP_DOM & set(labels.flags))
    if not dom_skipped and not any(
        "dominant" in r.choices.get("role", ()) for r in labels.by_label("LITHOLOGY")
    ):
        add(
            "no_dominant_lithology",
            f"{len(labels.by_label('LITHOLOGY'))} LITHOLOGY spans",
        )
    # An unlinked THICKNESS applies to the whole unit (dataset_card.md), so a
    # thickness only deserves another look when the task names parts.
    if not skipped and any(r.label == "PART" for r in labels.regions):
        linked = {a for a, _ in labels.relations}
        for r in labels.by_label("THICKNESS"):
            if r.id not in linked:
                add("relation_orphan", r.text)
    for r in labels.by_label("HAZARD"):
        if not r.choices.get("hazard_type"):
            add("hazard_type_missing", r.text)
    vocab = {env for env, _ in R.ENVIRONMENTS}
    labelled_envs: set[str] = set()
    for r in labels.by_label("DEPOSITION"):
        envs = r.choices.get("environment", ())
        if not envs:
            add("environment_missing", r.text)
        for e in envs:
            if e not in vocab:
                add("environment_outside_vocabulary", f"{e} ({r.text})")
        labelled_envs.update(envs)
    expected = genesis_environments(d.get("source_genesis"))
    if (
        not skipped
        and expected
        and not ({family(e) for e in expected} & {family(e) for e in labelled_envs})
    ):
        add(
            "genesis_disagrees",
            f"Genesis {d['source_genesis']!r} vs "
            f"{', '.join(sorted(labelled_envs)) or 'no DEPOSITION environment'}",
        )
    source_geo = d.get("source_geomaterial")
    if source_geo and not dom_skipped:
        src_path = LS.geomaterial_tree().get(source_geo)
        if src_path and not _geo_related(src_path, labels.geomaterial):
            add(
                "geomaterial_disagrees",
                f"source {source_geo!r} vs "
                f"{labels.geomaterial[-1] if labels.geomaterial else 'none'!r}",
            )
    if not dom_skipped and not labels.geomaterial:
        add("geomaterial_missing", "no dominant GeoMaterial")
    if "needs a second look" in labels.flags:
        add("needs_second_look", 'flagged "needs a second look"')
    if labels.note:
        add("has_note", labels.note[:120])
    return out


def run_checks(pairs: list[tuple[dict, dict]]) -> list[Finding]:
    """Findings over (task, final annotation) pairs."""
    out = []
    for task, ann in pairs:
        out += check_task(task, parse_result(ann.get("result") or []))
    return out


def summary(findings: list[Finding], n_tasks: int) -> dict[str, dict]:
    tasks = defaultdict(set)
    for f in findings:
        tasks[f.check].add(f.text_id if f.task_id is None else f.task_id)
    return {
        c: {"tasks": len(tasks[c]), "rate": len(tasks[c]) / n_tasks if n_tasks else 0.0}
        for c in CHECKS
    }


def _id_filters(ids: list[int]) -> list[dict]:
    """Data Manager filters matching exactly ``ids``: runs of consecutive ids
    (a batch is imported in one go) as ranges, the rest one by one."""
    items, run = [], []
    for i in sorted(set(ids)) + [None]:
        if run and i is not None and i == run[-1] + 1:
            run.append(i)
            continue
        if len(run) > 2:
            items.append(
                {
                    "filter": "filter:tasks:id",
                    "operator": "in",
                    "type": "Number",
                    "value": {"min": run[0], "max": run[-1]},
                }
            )
        else:
            items += [
                {
                    "filter": "filter:tasks:id",
                    "operator": "equal",
                    "type": "Number",
                    "value": x,
                }
                for x in run
            ]
        run = [i]
    return items


def view_payloads(
    findings: list[Finding],
    project_id: int,
    prefix: str = "check",
    max_filters: int = MAX_VIEW_FILTERS,
) -> list[dict]:
    """Data Manager views (POST /api/dm/views) for each check that found
    something: one view, or several parts when it needs more than
    ``max_filters`` filters."""
    ids: dict[str, set[int]] = defaultdict(set)
    for f in findings:
        if f.task_id is not None:
            ids[f.check].add(f.task_id)
    out = []
    for check in CHECKS:
        items = _id_filters(list(ids.get(check, ())))
        parts = [items[i : i + max_filters] for i in range(0, len(items), max_filters)]
        for n, part in enumerate(parts, start=1):
            title = f"{prefix}: {check}" + (
                f" ({n}/{len(parts)})" if len(parts) > 1 else ""
            )
            out.append(
                {
                    "project": project_id,
                    "data": {
                        "title": title,
                        "filters": {"conjunction": "or", "items": part},
                    },
                }
            )
    return out


# ---------------------------------------------------------------------------
# Acceptance of suggestions
# ---------------------------------------------------------------------------


@dataclass
class Acceptance:
    accepted: Counter = field(default_factory=Counter)  # by label
    edited: Counter = field(default_factory=Counter)
    deleted: Counter = field(default_factory=Counter)
    added: Counter = field(default_factory=Counter)
    geomaterial: Counter = field(
        default_factory=Counter
    )  # accepted / changed / added / removed
    tasks: int = 0
    unchanged_tasks: int = 0

    def rate(self, label: str | None = None) -> float | None:
        """Share of suggested spans accepted unchanged."""

        def total(c: Counter) -> int:
            return c[label] if label else sum(c.values())

        n = total(self.accepted) + total(self.edited) + total(self.deleted)
        return total(self.accepted) / n if n else None


def _same(a: Region, b: Region) -> bool:
    return (a.label, a.start, a.end) == (b.label, b.start, b.end) and {
        k: set(v) for k, v in a.choices.items() if v
    } == {k: set(v) for k, v in b.choices.items() if v}


def compare(suggested: Labels, final: Labels, acc: Acceptance) -> None:
    """Add one task's outcome to ``acc``."""
    used: set[int] = set()
    unchanged = True
    for s in suggested.regions:
        j = next(
            (j for j, f in enumerate(final.regions) if j not in used and _same(s, f)),
            None,
        )
        if j is not None:
            used.add(j)
            acc.accepted[s.label] += 1
            continue
        unchanged = False
        j = next(
            (
                j
                for j, f in enumerate(final.regions)
                if j not in used
                and f.label == s.label
                and f.start < s.end
                and s.start < f.end
            ),
            None,
        )
        if j is not None:
            used.add(j)
            acc.edited[s.label] += 1
        else:
            acc.deleted[s.label] += 1
    for j, f in enumerate(final.regions):
        if j not in used:
            unchanged = False
            acc.added[f.label] += 1
    sg, fg = suggested.geomaterial, final.geomaterial
    if sg or fg:
        outcome = (
            "accepted"
            if sg == fg
            else "changed"
            if sg and fg
            else "added"
            if fg
            else "removed"
        )
        acc.geomaterial[outcome] += 1
        unchanged &= outcome == "accepted"
    acc.tasks += 1
    acc.unchanged_tasks += unchanged


def acceptance(
    pairs: list[tuple[dict, dict]], shown: dict[int, dict]
) -> dict[str, Acceptance]:
    """Acceptance per pre-annotator (``model_version``), over (task, final
    annotation) pairs. ``shown`` maps the position in ``pairs`` to the
    prediction shown with that task; blind tasks are left out."""
    out: dict[str, Acceptance] = {}
    for i, (task, ann) in enumerate(pairs):
        pred = shown.get(i)
        if not pred:
            continue
        acc = out.setdefault(pred.get("model_version") or "unknown", Acceptance())
        compare(
            parse_result(pred.get("result") or []),
            parse_result(ann.get("result") or []),
            acc,
        )
    return out
