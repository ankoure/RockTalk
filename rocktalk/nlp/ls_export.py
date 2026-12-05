"""Read Label Studio tasks, predictions and annotations (#244, #245).

A Label Studio result is a flat list of items. A span is a ``labels`` item;
its per-span choices are ``choices`` items with the same ``id`` and the same
offsets. Relations, the document-level GeoMaterial (a ``taxonomy`` item),
the flags and the note are items of their own. :func:`fold_result` folds
the list into :class:`Labels`, :func:`parse_result` also sorts the spans,
and :func:`to_result` writes it back. Every reader of a result goes through
them: ``nlp.labelstudio`` (spans for the models) and ``nlp.build_dataset``
(checked regions for the dataset) build their own types from the
:class:`Labels`.

Label Studio counts offsets in UTF-16 code units, as JavaScript does;
:func:`offsets` turns them into Python's.

The JSON export (``exportType=JSON``) holds every task with its
``annotations``. Its ``predictions`` are ids unless the export expands them,
so the predictions shown are read from the task files imported
(:func:`imported_predictions`), keyed on the task's ``text_id`` and
``relabel_of``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

DOC_IDS = {"geomaterial": "doc-geomaterial", "flags": "doc-flags", "note": "doc-note"}


@dataclass
class Region:
    id: str
    label: str
    start: int
    end: int
    text: str
    choices: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # As the result has them, for readers that check or score a span. Two
    # regions are equal without them.
    labels: tuple[str, ...] = field(default=(), compare=False)  # ``label`` is the first
    score: float | None = field(default=None, compare=False)  # a model's confidence
    # Label Studio's ``origin`` of each item with this id: manual, prediction
    # or prediction-changed.
    origins: tuple[str, ...] = field(default=(), compare=False)


@dataclass
class Labels:
    regions: list[Region] = field(default_factory=list)
    relations: list[tuple[str, str]] = field(
        default_factory=list
    )  # region ids: from -> to
    geomaterial: list[str] | None = None  # taxonomy path, root first
    flags: tuple[str, ...] = ()
    note: str = ""
    geomaterial_origin: str | None = field(default=None, compare=False)
    note_lines: tuple[str, ...] = field(default=(), compare=False)  # the note, unjoined

    def by_label(self, label: str) -> list[Region]:
        return [r for r in self.regions if r.label == label]


def fold_result(result: list[dict] | None) -> Labels:
    """The items of a result as :class:`Labels`, spans in the order the
    result lists them and offsets as it gives them.

    It doesn't judge the result: an item with no label, or offsets that
    aren't numbers, comes through as it is, for the caller to check. A span
    is a ``labels`` item with an id (the first, if an id repeats); ``choices``
    items with a span's id are its choices."""
    out = Labels()
    regions: dict[str, Region] = {}
    choices: dict[str, dict[str, tuple[str, ...]]] = {}
    origins: dict[str, list[str]] = {}
    for item in result or []:
        kind, name, value = (
            item.get("type"),
            item.get("from_name"),
            item.get("value") or {},
        )
        rid = item.get("id")
        if kind == "relation":
            out.relations.append((item.get("from_id"), item.get("to_id")))
            continue
        if kind == "taxonomy" and name == "geomaterial":
            paths = value.get("taxonomy") or []
            out.geomaterial = list(paths[0]) if paths and paths[0] else None
            out.geomaterial_origin = item.get("origin")
            continue
        if kind == "choices" and name == "flags" and "start" not in value:
            out.flags = tuple(value.get("choices") or ())
            continue
        if name == "note":
            out.note_lines = tuple(value.get("text") or ())
            out.note = " ".join(out.note_lines)
            continue
        if rid is None or kind not in ("labels", "choices"):
            continue
        if item.get("origin"):
            origins.setdefault(rid, []).append(item["origin"])
        if kind == "choices":
            choices.setdefault(rid, {})[name] = tuple(value.get("choices") or ())
        elif rid not in regions:
            labels = tuple(value.get("labels") or ())
            regions[rid] = Region(
                rid,
                labels[0] if labels else "",
                value.get("start"),
                value.get("end"),
                value.get("text") or "",
                labels=labels,
                score=item.get("score"),
            )
    for rid, region in regions.items():
        region.choices.update(choices.get(rid, {}))
        region.origins = tuple(origins.get(rid, ()))
    out.regions = list(regions.values())
    return out


def parse_result(result: list[dict] | None) -> Labels:
    """:func:`fold_result`, with the spans in reading order."""
    out = fold_result(result)
    out.regions.sort(key=lambda r: (r.start, -r.end, r.label))
    return out


def code_points(text: str) -> list[int] | None:
    """UTF-16 code unit offset -> code point index, if the two differ.

    Label Studio's offsets come from JavaScript strings, which count a
    character beyond the Basic Multilingual Plane as two."""
    if all(ord(c) < 0x10000 for c in text):
        return None
    index = []
    for i, c in enumerate(text):
        index.append(i)
        if ord(c) >= 0x10000:
            index.append(i)
    index.append(len(text))
    return index


def offsets(
    text: str, start, end, want: str | None = None, index: list[int] | None = None
) -> tuple[int, int] | None:
    """Where a span is in ``text``, from the offsets a result gives it.

    ``want`` is the span's text as the result has it and ``index`` is
    ``code_points(text)``. The offsets are taken as they are if they give
    ``want`` (or there's no ``want`` to check), else read as UTF-16 code
    units. None if they aren't integers or give ``want`` neither way."""
    if not isinstance(start, int) or not isinstance(end, int):
        return None
    if not want or text[start:end] == want:
        return start, end
    if index and end < len(index) and text[index[start] : index[end]] == want:
        return index[start], index[end]
    return None


def to_result(labels: Labels) -> list[dict]:
    """Label Studio result items for ``labels``: the inverse of :func:`parse_result`."""
    result = []
    for r in labels.regions:
        where = {"start": r.start, "end": r.end, "text": r.text}
        result.append(
            {
                "id": r.id,
                "from_name": "label",
                "to_name": "text",
                "type": "labels",
                "value": {**where, "labels": [r.label]},
            }
        )
        for name, values in r.choices.items():
            result.append(
                {
                    "id": r.id,
                    "from_name": name,
                    "to_name": "text",
                    "type": "choices",
                    "value": {**where, "choices": list(values)},
                }
            )
    for a, b in labels.relations:
        result.append(
            {
                "type": "relation",
                "from_id": a,
                "to_id": b,
                "direction": "right",
                "labels": ["applies_to"],
            }
        )
    if labels.geomaterial:
        result.append(
            {
                "id": DOC_IDS["geomaterial"],
                "from_name": "geomaterial",
                "to_name": "text",
                "type": "taxonomy",
                "value": {"taxonomy": [list(labels.geomaterial)]},
            }
        )
    if labels.flags:
        result.append(
            {
                "id": DOC_IDS["flags"],
                "from_name": "flags",
                "to_name": "text",
                "type": "choices",
                "value": {"choices": list(labels.flags)},
            }
        )
    if labels.note:
        result.append(
            {
                "id": DOC_IDS["note"],
                "from_name": "note",
                "to_name": "text",
                "type": "textarea",
                "value": {"text": [labels.note]},
            }
        )
    return result


# ---------------------------------------------------------------------------
# Tasks and annotations
# ---------------------------------------------------------------------------


def load_tasks(path: Path) -> list[dict]:
    """A JSON list of tasks: an export, a batch or a plan file."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return data["tasks"] if isinstance(data, dict) else data


def task_key(task: dict) -> tuple[str, str]:
    """(text_id, relabel_of): a blind re-label is a second task over the same text."""
    d = task.get("data", task)
    return d.get("text_id", ""), d.get("relabel_of") or ""


def submitted(task: dict) -> list[dict]:
    """The task's annotations that weren't skipped."""
    return [a for a in task.get("annotations") or [] if not a.get("was_cancelled")]


def record_key(ann: dict) -> tuple:
    """Sorts a task's annotations with the one of record first: the one marked
    ground truth, else the earliest. Later ones are blind re-labels (#235's
    self-agreement, #245's drift checks), scored against it, not replacing it."""
    i = ann.get("id")
    by_id = (0, i, "") if isinstance(i, int) else (1, 0, str(i or ""))
    return (not ann.get("ground_truth"), str(ann.get("created_at") or ""), by_id)


def annotation_of_record(task: dict) -> dict | None:
    """The annotation whose labels are the task's gold (see :func:`record_key`),
    or None. Not :func:`final_annotation`, which is what was said last."""
    return min(submitted(task), key=record_key, default=None)


def final_annotation(task: dict) -> dict | None:
    """The task's latest annotation that wasn't skipped, or None."""
    anns = submitted(task)
    if not anns:
        return None
    return max(
        anns,
        key=lambda a: (
            a.get("updated_at") or a.get("created_at") or "",
            a.get("id", 0),
        ),
    )


def labelled(tasks: list[dict]) -> list[tuple[dict, dict]]:
    """(task, its final annotation) for every labelled task."""
    out = []
    for t in tasks:
        ann = final_annotation(t)
        if ann is not None:
            out.append((t, ann))
    return out


def imported_predictions(batch_files: list[Path]) -> dict[tuple[str, str], dict]:
    """task_key -> the prediction it was imported with, from the batch files."""
    out: dict[tuple[str, str], dict] = {}
    for path in batch_files:
        for t in load_tasks(path):
            preds = t.get("predictions") or []
            if preds and isinstance(preds[0], dict):
                out[task_key(t)] = preds[0]
    return out


def shown_prediction(
    task: dict, imported: dict[tuple[str, str], dict] | None = None
) -> dict | None:
    """The prediction shown with ``task``: from the export if it was expanded, else
    from the imported batch files. None for a blind task."""
    preds = [
        p
        for p in task.get("predictions") or []
        if isinstance(p, dict) and "result" in p
    ]
    if preds:
        return preds[0]
    return (imported or {}).get(task_key(task))
