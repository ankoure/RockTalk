"""Read Label Studio tasks, predictions and annotations (#244, #245).

A Label Studio result is a flat list of items. A span is a ``labels`` item;
its per-span choices are ``choices`` items with the same ``id`` and the same
offsets. Relations, the document-level GeoMaterial (a ``taxonomy`` item),
the flags and the note are items of their own. :func:`parse_result` folds
the list into :class:`Labels`, and :func:`to_result` writes it back.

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


@dataclass
class Labels:
    regions: list[Region] = field(default_factory=list)
    relations: list[tuple[str, str]] = field(
        default_factory=list
    )  # region ids: from -> to
    geomaterial: list[str] | None = None  # taxonomy path, root first
    flags: tuple[str, ...] = ()
    note: str = ""

    def by_label(self, label: str) -> list[Region]:
        return [r for r in self.regions if r.label == label]


def parse_result(result: list[dict]) -> Labels:
    out = Labels()
    regions: dict[str, Region] = {}
    choices: dict[str, dict[str, tuple[str, ...]]] = {}
    for item in result or []:
        kind, name, value = (
            item.get("type"),
            item.get("from_name"),
            item.get("value") or {},
        )
        if kind == "relation":
            out.relations.append((item["from_id"], item["to_id"]))
        elif kind == "labels":
            rid = item["id"]
            regions[rid] = Region(
                rid,
                value["labels"][0],
                value["start"],
                value["end"],
                value.get("text", ""),
            )
        elif kind == "taxonomy" and name == "geomaterial":
            paths = value.get("taxonomy") or []
            out.geomaterial = list(paths[0]) if paths else None
        elif kind == "choices" and name == "flags":
            out.flags = tuple(value.get("choices") or ())
        elif kind == "choices":
            choices.setdefault(item.get("id", ""), {})[name] = tuple(
                value.get("choices") or ()
            )
        elif kind == "textarea" and name == "note":
            out.note = " ".join(value.get("text") or [])
    for rid, ch in choices.items():
        if rid in regions:
            regions[rid].choices.update(ch)
    out.regions = sorted(regions.values(), key=lambda r: (r.start, -r.end, r.label))
    return out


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


def final_annotation(task: dict) -> dict | None:
    """The task's latest annotation that wasn't skipped, or None."""
    anns = [a for a in task.get("annotations") or [] if not a.get("was_cancelled")]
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
