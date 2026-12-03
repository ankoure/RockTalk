"""Package the hand-labelled descriptions as a versioned training dataset (#243).

Inputs:

* **A Label Studio JSON export** (#244) of tasks made by ``ls_tasks.py``.
  Every task with a submitted annotation becomes one row, keyed by
  ``text_id``. Its ``data`` must carry ``text`` (every offset points into it),
  ``text_id`` and ``unit_ids``, plus ``split`` and ``cluster_id`` from #234's
  corpus unless the context table has them per unit. ``tier: gold`` (or
  ``--gold``) marks #235's blind gold tasks.
* **A per-unit context table** (parquet): citation fields, use terms and the
  publishers' own lithology and age fields for every ``map_unit`` id the tasks
  name. ``context`` writes it from the database, read-only. #234's
  ``units.parquet`` can stand in once it carries these columns
  (:data:`CONTEXT_COLUMNS`).

Output, under ``<out>/<version>/`` (and ``<version>-public/`` with
``--public``, holding only rows :func:`nlp.terms.is_public` allows, #233):

    data/{train,dev,test,test_publisher}.parquet and .jsonl
    README.md       the dataset card: docs/nlp/dataset_card.md, filled in
    CHANGELOG.md
    manifest.json   inputs (sha256), scheme and code version, counts, label
                    quality, and the sha256 of every data file
    fixups.jsonl    human spans a normaliser couldn't read (#241's fix-up list)

Every value in a row has a ``provenance``:

* ``human``: a span or document-level value from the annotation of record.
  ``origin`` says whether a pre-annotation was accepted unchanged
  (``accepted``, so ``from_suggestion`` is true), edited (``edited``) or
  drawn by hand (``manual``); ``suggested_by`` names the pre-annotator.
* ``rule``: computed by code from a human span: ages in Ma
  (``harmonize.age``), thickness in metres (:func:`parse_thickness`), a
  GeoMaterial term for a lithology (``harmonize.geomaterial``). Same offsets
  as the span it came from.
* ``source``: the publisher's own structured field (GeMS ``GeoMaterial``,
  UGS ``Composition; Genesis``, NPS GRI ``MJ_LITH``, a GeMS / UGS ``Age`` ...),
  named in ``source_field``. No offsets.

Where a ``source`` value and the human one disagree, the row keeps both and
lists the pair in ``disagreements``.

Commands (from rocktalk/):

    uv run python -m nlp.build_dataset context --export ls_export.json --out context.parquet
    uv run python -m nlp.build_dataset build --export ls_export.json --context context.parquet \\
        --version v0.1 --out dataset [--previous dataset/v0.0] [--public]
    uv run python -m nlp.build_dataset verify dataset/v0.1 --export ls_export.json \\
        --context context.parquet
    uv run python -m nlp.export_bio dataset/v0.1
    uv run --with huggingface_hub python -m nlp.build_dataset publish dataset/v0.1 \
        --s3 --hf OWNER/NAME

``build`` gives the same data files, byte for byte, from the same inputs and
code; ``verify`` rebuilds a version and compares. ``publish`` uploads to
``s3://$BUCKET_NAME/nlp/dataset/<version>/`` and to a Hugging Face dataset
repo (``huggingface_hub`` reads the token from ``HF_TOKEN`` or ``hf auth
login``). It creates the repo private, and refuses to put a build that isn't
``--public`` into a public repo. A Zenodo DOI for a public release is made
by hand, from the Hugging Face tag.

Until #241 freezes scheme v1, records are ``v1-draft``: the draft labels and
choices of :mod:`nlp.rules`, converted by :func:`to_record`.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

if __package__ in (None, ""):  # run as a script: rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nlp import labelstudio as LS  # noqa: E402
from nlp import rules as R  # noqa: E402
from nlp import terms as T  # noqa: E402

Counter = collections.Counter

SCHEME_VERSION = "v1-draft"
DATASET_NAME = "rocktalk-unit-descriptions"
SPLITS = ("train", "dev", "test", "test_publisher")
TEST_SPLITS = ("test", "test_publisher")
TIERS = ("gold", "labelled")
# Most permissive first. A text several units share is public if any copy is
# (nlp.terms, #233), and is credited to a public copy's source.
TERMS_ORDER = ("public_domain", "attribution", "restricted", "unknown", "unclassified")
LICENSES = {
    "public_domain": "public domain",
    "attribution": "free to use with credit to the source (publisher's terms)",
    "restricted": "copyright reserved by the publisher",
    "unknown": "the source states no terms",
    "unclassified": "terms not classified yet",
}
SOURCE_ORDER = (
    "gems_dmu",
    "lookup_table",
    "attribute",
    "fgdc_metadata",
    "doc_text",
    "pdf_text",
    "pdf_ocr",
    "llm_extracted",
    "manual",
)
# Descriptions read from a publisher's table, so their age field is the
# publisher's own. PDF and document rows get theirs from our extractors.
STRUCTURED_SOURCES = ("gems_dmu", "lookup_table", "attribute", "fgdc_metadata")
PROVENANCES = ("human", "rule", "source")
ORIGINS = ("manual", "accepted", "edited")
LS_ORIGIN = {
    "manual": "manual",
    "prediction": "accepted",
    "prediction-changed": "edited",
}
# Per-span choice controls (nlp.labelstudio.PER_SPAN) -> record key, by label
CHOICE_KEYS = {
    "age_certainty": "certainty",
    "age_method": "method",
    "thickness_kind": "kind",
    "environment": "environments",
    "basis": "basis",
    "role": "role",
    "hazard_type": "type",
}
LABEL_CHOICES: dict[str, list[str]] = collections.defaultdict(list)
for _name, _lab, _vals, _how in LS.PER_SPAN:
    LABEL_CHOICES[_lab].append(_name)
MULTI_CHOICES = {name for name, _, _, how in LS.PER_SPAN if how == "multiple"}
LENGTH_BUCKETS = ((0, 200), (200, 500), (500, 1000), (1000, 10**9))
BUCKET_NAMES = tuple(
    f"{lo}-{hi}" if hi < 10**9 else f"{lo}+" for lo, hi in LENGTH_BUCKETS
)

CONTEXT_COLUMNS = (
    "map_unit_id",
    "dataset_id",
    "unit_code_raw",
    "name",
    "full_name",
    "age_text",
    "description",
    "description_source",
    "schema_family",
    "source_lithology",
    "geomaterial_std",
    "geomaterial_method",
    "age_max_ma",
    "age_min_ma",
    "age_method",
    "dataset_title",
    "authors",
    "publisher",
    "series",
    "publication_date",
    "map_scale",
    "source_url",
    "terms_class",
    "terms_evidence",
    "terms_url",
    "dataset_use",
    "public",
)


class DatasetError(ValueError):
    """The inputs would make a dataset that breaks one of its guarantees."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        more = f"\n  ... and {len(problems) - 20} more" if len(problems) > 20 else ""
        super().__init__(
            f"{len(problems)} problem(s):\n  " + "\n  ".join(problems[:20]) + more
        )


# ---------------------------------------------------------------------------
# Reading a Label Studio export
# ---------------------------------------------------------------------------


@dataclass
class Region:
    """One labelled span with its per-span choices."""

    id: str
    label: str
    start: int
    end: int
    text: str
    choices: dict[str, list[str]] = field(default_factory=dict)
    origin: str = "manual"  # manual | accepted | edited
    part: str | None = None  # PART region id a THICKNESS applies to


@dataclass
class Annotation:
    id: Any
    annotator: str
    created_at: str
    updated_at: str
    lead_time: float | None
    ground_truth: bool
    suggested_by: str | None  # model_version of the prediction it started from
    regions: list[Region]
    geomaterial: str | None = None
    geomaterial_origin: str | None = None
    flags: list[str] = field(default_factory=list)
    note: str | None = None
    errors: list[str] = field(default_factory=list)
    suggested: list[Region] = field(default_factory=list)  # the prediction's regions
    suggested_geomaterial: str | None = None

    @property
    def blind(self) -> bool:
        """Labelled without a suggestion in view."""
        return self.suggested_by is None and all(
            r.origin == "manual" for r in self.regions
        )


def _utf16_index(text: str) -> list[int] | None:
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


def _offsets(text: str, value: dict, u16: list[int] | None) -> tuple[int, int] | None:
    s, e = value.get("start"), value.get("end")
    if not isinstance(s, int) or not isinstance(e, int):
        return None
    want = value.get("text")
    if want is None or text[s:e] == want:
        return s, e
    if u16 and e < len(u16) and text[u16[s] : u16[e]] == want:
        return u16[s], u16[e]
    return None


def _annotator(completed_by: Any) -> str:
    """A label for the annotator that carries no e-mail address or name."""
    uid = completed_by.get("id") if isinstance(completed_by, dict) else completed_by
    return f"annotator_{uid}" if uid is not None else "annotator_unknown"


def parse_result(text: str, result: list[dict]) -> tuple[list[Region], dict, list[str]]:
    """Label Studio result items -> regions, document-level values, errors."""
    u16 = _utf16_index(text)
    items: dict[str, list[dict]] = collections.defaultdict(list)
    doc: dict[str, Any] = {"flags": []}
    relations, errors = [], []
    for it in result:
        if it.get("type") == "relation":
            relations.append(it)
        elif it.get("from_name") == "geomaterial" and it.get("type") == "taxonomy":
            paths = it["value"].get("taxonomy") or []
            if paths and paths[0]:
                doc["geomaterial"] = paths[0][-1]
                doc["geomaterial_origin"] = LS_ORIGIN.get(
                    it.get("origin", "manual"), "manual"
                )
        elif it.get("from_name") == "flags" and "start" not in it.get("value", {}):
            doc["flags"] = sorted(it["value"].get("choices") or [])
        elif it.get("from_name") == "note":
            note = "\n".join(it["value"].get("text") or []).strip()
            doc["note"] = note or None
        elif it.get("id") is not None:
            items[str(it["id"])].append(it)
    regions: dict[str, Region] = {}
    for rid, group in items.items():
        lab = next((g for g in group if g.get("type") == "labels"), None)
        if lab is None:
            continue  # per-span choices left behind by a deleted span
        labels = lab["value"].get("labels") or []
        if len(labels) != 1 or labels[0] not in R.LABELS:
            errors.append(f"region {rid}: labels {labels}")
            continue
        where = _offsets(text, lab["value"], u16)
        if where is None:
            errors.append(
                f"region {rid}: offsets {lab['value'].get('start')}-"
                f"{lab['value'].get('end')} don't give {lab['value'].get('text')!r}"
            )
            continue
        s, e = where
        choices = {
            g["from_name"]: sorted(g["value"].get("choices") or [])
            for g in group
            if g.get("type") == "choices"
        }
        # Label Studio keeps one origin per region: manual, prediction, or
        # prediction-changed once anything about it was edited.
        found = {LS_ORIGIN.get(g["origin"], "manual") for g in group if g.get("origin")}
        origin = (
            "unknown"
            if not found  # not recorded: _resolve_origins decides
            else found.pop()
            if len(found) == 1
            else "edited"
        )
        regions[rid] = Region(rid, labels[0], s, e, text[s:e], choices, origin)
    for rel in relations:
        a, b = regions.get(str(rel.get("from_id"))), regions.get(str(rel.get("to_id")))
        if a is None or b is None:
            errors.append(
                f"relation {rel.get('from_id')}->{rel.get('to_id')}: no such span"
            )
            continue
        if {a.label, b.label} != {"THICKNESS", "PART"}:
            errors.append(
                f"relation {a.label} {a.text!r} -> {b.label} {b.text!r}: only "
                "THICKNESS -> PART is in the scheme"
            )
            continue
        th, part = (a, b) if a.label == "THICKNESS" else (b, a)
        th.part = part.id
    ordered = sorted(
        regions.values(), key=lambda r: (r.start, r.end, R.LABELS.index(r.label), r.id)
    )
    return ordered, doc, errors


def _key(r: Region) -> tuple:
    return (r.label, r.start, r.end)


def _resolve_origins(regions: list[Region], suggested: list[Region] | None) -> None:
    """Fill in an origin Label Studio didn't record, by comparing with the
    prediction the annotation started from."""
    by_id = {r.id: r for r in suggested or []}
    by_key = {_key(r): r for r in suggested or []}
    for r in regions:
        if r.origin != "unknown":
            continue
        p = by_id.get(r.id) or by_key.get(_key(r))
        if p is None:
            r.origin = "manual"
        else:
            same = _key(p) == _key(r) and p.choices == r.choices and p.part == r.part
            r.origin = "accepted" if same else "edited"


def _predictions(task: dict) -> dict[Any, dict]:
    """Prediction id -> prediction dict (exports list either dicts or ids)."""
    out = {}
    for i, p in enumerate(task.get("predictions") or []):
        if isinstance(p, dict):
            out[p.get("id", f"p{i}")] = p
    return out


def parse_annotation(task: dict, ann: dict) -> Annotation:
    text = task["data"]["text"]
    preds = _predictions(task)
    parent = ann.get("prediction") or preds.get(ann.get("parent_prediction")) or {}
    suggested_by = parent.get("model_version") if parent else None
    if suggested_by is None and ann.get("parent_prediction") is not None:
        suggested_by = "unknown"
    regions, doc, errors = parse_result(text, ann.get("result") or [])
    suggested, sdoc, _ = parse_result(text, parent.get("result") or [])
    _resolve_origins(regions, suggested)
    if (
        doc.get("geomaterial")
        and doc.get("geomaterial_origin") == "manual"
        and not any(it.get("origin") for it in ann.get("result") or [])
    ):
        # no origins recorded at all: compare with the suggestion
        doc["geomaterial_origin"] = (
            "accepted" if doc["geomaterial"] == sdoc.get("geomaterial") else "manual"
        )
    return Annotation(
        id=ann.get("id"),
        annotator=_annotator(ann.get("completed_by")),
        created_at=str(ann.get("created_at") or ""),
        updated_at=str(ann.get("updated_at") or ""),
        lead_time=ann.get("lead_time"),
        ground_truth=bool(ann.get("ground_truth")),
        suggested_by=suggested_by,
        regions=regions,
        geomaterial=doc.get("geomaterial"),
        geomaterial_origin=doc.get("geomaterial_origin"),
        flags=doc["flags"],
        note=doc.get("note"),
        errors=errors,
        suggested=suggested,
        suggested_geomaterial=sdoc.get("geomaterial"),
    )


def annotations(task: dict) -> list[Annotation]:
    """Submitted annotations, the one of record first.

    The one of record is the ground-truth one if any, else the earliest. The
    rest are re-labels: #235's blind self-agreement set and #245's drift
    checks. They feed the card's quality numbers, not the rows."""
    anns = [
        parse_annotation(task, a)
        for a in task.get("annotations") or []
        if not a.get("was_cancelled")
    ]
    return sorted(anns, key=lambda a: (not a.ground_truth, a.created_at, str(a.id)))


def load_export(path: Path) -> list[dict]:
    tasks = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(tasks, list):
        raise DatasetError(
            [f"{path}: not a Label Studio JSON export (a list of tasks)"]
        )
    return tasks


# ---------------------------------------------------------------------------
# Normalisers: rule values from human spans
# ---------------------------------------------------------------------------

_LEN_FACTOR = {
    "m": 1.0,
    "meter": 1.0,
    "meters": 1.0,
    "metre": 1.0,
    "metres": 1.0,
    "ft": 0.3048,
    "feet": 0.3048,
    "foot": 0.3048,
    "cm": 0.01,
    "centimeter": 0.01,
    "centimeters": 0.01,
    "centimetre": 0.01,
    "centimetres": 0.01,
    "mm": 0.001,
    "km": 1000.0,
    "kilometer": 1000.0,
    "kilometers": 1000.0,
    "kilometre": 1000.0,
    "kilometres": 1000.0,
    "in": 0.0254,
    "in.": 0.0254,
    "inch": 0.0254,
    "inches": 0.0254,
}
_LEN_NUM = r"\d[\d,]*(?:\.\d+)?"
_LEN_UNIT = (
    r"(?:meters?|metres?|m|feet|foot|ft|centimeters?|centimetres?|cm|mm"
    r"|kilometers?|kilometres?|km|inches|inch|in\.)"
)
_LEN_RE = re.compile(
    rf"(?P<a>{_LEN_NUM})\s*(?P<ua>{_LEN_UNIT})?(?![a-z])"
    rf"(?:\s*(?:-|–|—|to|and)\s*(?P<b>{_LEN_NUM})\s*(?P<ub>{_LEN_UNIT})?(?![a-z]))?",
    re.I,
)
# Qualifiers just before the first number (or after it: "5 m or more").
_QUALIFIERS = (
    (
        "max",
        r"as much as|up to|as thick as|at most|a maximum of|maximum of|maximum|max\."
        r"|less than|under|not more than|<|≤",
    ),
    (
        "min",
        r"more than|greater than|at least|a minimum of|minimum of|minimum|over|exceeds?"
        r"|>|≥",
    ),
    ("average", r"averages?|average of|an average of|mean"),
    (
        "approx",
        r"about|approximately|approx\.|roughly|nearly|almost|around|some|~|ca\.",
    ),
)
_QUAL_AFTER = (("min", r"or more|\+|plus"), ("max", r"or less"))


def _num(s: str) -> float:
    return float(s.replace(",", ""))


def parse_thickness(text: str) -> dict | None:
    """A THICKNESS span -> min and max in metres and a qualifier.

    The first length with a unit counts: "10 ft (3 m)" is 10 ft.
    "as much as 5 m" has only a max, "more than 30 m" only a min."""
    for m in _LEN_RE.finditer(text):
        unit = m.group("ub") or m.group("ua")
        if unit is None:
            continue
        a_unit = m.group("ua") or unit
        f_a, f_b = _LEN_FACTOR[a_unit.lower()], _LEN_FACTOR[unit.lower()]
        a = _num(m.group("a")) * f_a
        b = _num(m.group("b")) * f_b if m.group("b") else None
        before, after = text[: m.start()], text[m.end() :]
        qualifier = next(
            (
                q
                for q, rx in _QUALIFIERS
                if re.search(rf"(?:^|\W)(?:{rx})\s*$", before, re.I)
            ),
            None,
        )
        if qualifier is None and m.group("b") is None:
            qualifier = next(
                (
                    q
                    for q, rx in _QUAL_AFTER
                    if re.match(rf"\s*(?:{rx})(?!\w)", after, re.I)
                ),
                None,
            )
        if b is not None:
            lo, hi = min(a, b), max(a, b)
        elif qualifier == "max":
            lo, hi = None, a
        elif qualifier == "min":
            lo, hi = a, None
        else:
            lo = hi = a
        return {
            "min_m": None if lo is None else round(lo, 4),
            "max_m": None if hi is None else round(hi, 4),
            "qualifier": qualifier,
            "unit": unit.lower().rstrip("."),
        }
    return None


def _round_ma(x: float) -> float:
    return float(f"{x:.9g}")


def normalise(r: Region) -> tuple[str, dict, str] | None:
    """(field, value, rule) computed from a human span, or None if the span has
    no normaliser. A span that has one but doesn't parse raises ValueError."""
    if r.label == "AGE":
        from harmonize.age import parse_age

        res = parse_age(r.text)
        if res is None:
            raise ValueError("harmonize.age can't parse it")
        return (
            "age_ma",
            {
                "max_ma": _round_ma(res.max_ma),
                "min_ma": _round_ma(res.min_ma),
                "max_name": res.max_name or None,
                "min_name": res.min_name or None,
            },
            "harmonize.age.parse_age",
        )
    if r.label == "THICKNESS":
        res = parse_thickness(r.text)
        if res is None:
            raise ValueError("no length with a unit")
        return "thickness_m", res, "nlp.build_dataset.parse_thickness"
    if r.label == "LITHOLOGY":
        from harmonize.geomaterial import classify_text

        hit = classify_text(r.text)
        if hit is None:
            raise ValueError("no GeoMaterial term matches")
        t, _, generic = hit
        return (
            "lithology_geomaterial",
            {"term": t.name, "hkey": t.hkey, "generic": generic},
            "harmonize.geomaterial.classify_text",
        )
    return None


# ---------------------------------------------------------------------------
# Source values: the publishers' own structured fields
# ---------------------------------------------------------------------------


def source_field_name(
    family: str | None, description_source: str | None, canonical: str
) -> str:
    """The publisher's column(s) behind a canonical map_unit field, by schema family."""
    try:
        from ingest import detect_schema
    except ImportError:  # pragma: no cover
        return canonical
    fam = next((f for f in detect_schema.FAMILIES if f.name == family), None)
    if fam is None:
        return {"geomaterial": "lithology field", "age_text": "age field"}[canonical]
    cols = (
        getattr(fam, "attribute_columns", None)
        if description_source == "attribute"
        else None
    ) or fam.columns
    col = cols.get(canonical)
    if col is None:
        return {"geomaterial": "lithology field", "age_text": "age field"}[canonical]
    if isinstance(col, str):
        return col
    names: list[str] = []
    for c in col:  # ('Composition', 'Compositio', 'Genesis'): DBF truncations
        if not any(n.startswith(c) or c.startswith(n) for n in names):
            names.append(c)
    return "; ".join(names)


def source_values(units: list[dict]) -> list[dict]:
    """``source`` entries for a text: each distinct publisher lithology and age value."""
    from harmonize.age import parse_age
    from harmonize.geomaterial import from_field

    out: dict[tuple, dict] = {}
    for u in units:
        raw = (u.get("source_lithology") or "").strip()
        if raw:
            name = source_field_name(
                u.get("schema_family"), u.get("description_source"), "geomaterial"
            )
            res = from_field(raw, u.get("schema_family"))
            key = ("geomaterial", name, raw)
            if key not in out:
                out[key] = {
                    "field": "geomaterial",
                    "source_field": name,
                    "value": {
                        "raw": raw,
                        "term": res.name if res else None,
                        "hkey": res.term.hkey if res else None,
                        "term_method": res.method if res else None,
                    },
                    "n_units": 0,
                }
            out[key]["n_units"] += 1
        age = (u.get("age_text") or "").strip()
        if age and u.get("description_source") in STRUCTURED_SOURCES:
            name = source_field_name(
                u.get("schema_family"), u.get("description_source"), "age_text"
            )
            key = ("age", name, age)
            if key not in out:
                res = parse_age(age, fix_typos=True)
                out[key] = {
                    "field": "age",
                    "source_field": name,
                    "value": {
                        "raw": age,
                        "max_ma": _round_ma(res.max_ma) if res else None,
                        "min_ma": _round_ma(res.min_ma) if res else None,
                    },
                    "n_units": 0,
                }
            out[key]["n_units"] += 1
    return [out[k] for k in sorted(out)]


def _geo_relation(human: str, source: str) -> str:
    """same | narrower (human is under source) | broader | different."""
    from harmonize.geomaterial import find_term

    if human == source:
        return "same"
    h, s = find_term(human), find_term(source)
    if h is None or s is None:
        return "different"
    if h.is_under(s):
        return "narrower"
    if s.is_under(h):
        return "broader"
    return "different"


def compare_sources(
    ann: Annotation, rule_ages: list[dict], sources: list[dict]
) -> list[dict]:
    """Each comparison of a human value with a source one: field, relation."""
    from harmonize.age import intervals_overlap

    out = []
    for s in sources:
        v = s["value"]
        if s["field"] == "geomaterial" and ann.geomaterial and v["term"]:
            rel = _geo_relation(ann.geomaterial, v["term"])
            out.append(
                {
                    "field": "geomaterial",
                    "source_field": s["source_field"],
                    "human": ann.geomaterial,
                    "source": v["term"],
                    "relation": rel,
                }
            )
        elif s["field"] == "age" and rule_ages and v["max_ma"] is not None:
            hi = max(a["max_ma"] for a in rule_ages)
            lo = min(a["min_ma"] for a in rule_ages)
            ok = intervals_overlap(hi, lo, v["max_ma"], v["min_ma"])
            out.append(
                {
                    "field": "age",
                    "source_field": s["source_field"],
                    "human": f"{hi:g}-{lo:g} Ma",
                    "source": v["raw"],
                    "relation": "overlap" if ok else "different",
                }
            )
    return out


# ---------------------------------------------------------------------------
# Records and rows
# ---------------------------------------------------------------------------

_RECORD_LISTS = {
    "AGE": "ages",
    "THICKNESS": "thicknesses",
    "DEPOSITION": "depositions",
    "LITHOLOGY": "lithologies",
    "CLAST": "clasts",
    "CONSOLIDATION": "consolidations",
    "HAZARD": "hazards",
    "PART": "parts",
}


def to_record(ann: Annotation, rule_values: dict[str, dict]) -> dict:
    """The schema-v1 (draft) record of one annotation.

    Flat on purpose (#241): lists of spans per label, each with its offsets,
    its per-span choices and its normalised values; a thickness names its part
    by index into ``parts``."""
    rec: dict[str, Any] = {
        "scheme_version": SCHEME_VERSION,
        "geomaterial": ann.geomaterial,
        "flags": ann.flags,
        "note": ann.note,
    }
    for k in _RECORD_LISTS.values():
        rec[k] = []
    parts = [r for r in ann.regions if r.label == "PART"]
    part_index = {r.id: i for i, r in enumerate(parts)}
    for r in ann.regions:
        item: dict[str, Any] = {
            "text": r.text,
            "start": r.start,
            "end": r.end,
            **_choice_value(r, with_part=False),
        }
        if r.label == "THICKNESS":
            item["part"] = part_index.get(r.part) if r.part else None
        v = rule_values.get(r.id)
        if v and r.label == "AGE":
            item.update(max_ma=v["max_ma"], min_ma=v["min_ma"])
        elif r.label == "AGE":
            item.update(max_ma=None, min_ma=None)
        if r.label == "THICKNESS":
            item.update(
                min_m=v["min_m"] if v else None,
                max_m=v["max_m"] if v else None,
                qualifier=v["qualifier"] if v else None,
            )
        if r.label == "LITHOLOGY":
            item["geomaterial"] = v["term"] if v else None
        rec[_RECORD_LISTS[r.label]].append(item)
    return rec


def _span(**kw) -> dict:
    base = {
        "field": None,
        "label": None,
        "start": None,
        "end": None,
        "text": None,
        "value": None,
        "provenance": None,
        "origin": None,
        "from_suggestion": None,
        "suggested_by": None,
        "source_field": None,
        "rule": None,
        "region_id": None,
    }
    base.update(kw)
    base["value"] = json.dumps(base["value"], ensure_ascii=False, sort_keys=True)
    return base


def _choice_value(r: Region, with_part: bool = True) -> dict:
    """The span's per-span choices, every one its label has (None or [] if unset)."""
    v: dict[str, Any] = {}
    for name in LABEL_CHOICES.get(r.label, []):
        vals = r.choices.get(name, [])
        v[CHOICE_KEYS[name]] = (
            vals if name in MULTI_CHOICES else (vals[0] if vals else None)
        )
    if with_part and r.label == "THICKNESS":
        v["part_region"] = r.part
    return v


def _terms_rank(u: dict) -> int:
    c = u.get("terms_class") or "unclassified"
    return TERMS_ORDER.index(c) if c in TERMS_ORDER else len(TERMS_ORDER)


def unit_public(u: dict) -> bool:
    """May this unit's text go in a public release (nlp.terms, #233)?

    The context table's ``public`` column if it has one, else the rule over
    ``terms_class`` and ``dataset_use``. With neither, no: the rule fails
    closed."""
    if u.get("public") is not None:
        return bool(u["public"])
    if "dataset_use" not in u:
        return False
    cls = u.get("terms_class")
    return T.is_public(
        None if cls in (None, "unclassified") else cls, u.get("dataset_use")
    )


def _representative(units: list[dict]) -> dict:
    """The copy whose source a row shows and credits: a public one if any."""
    return min(
        units,
        key=lambda u: (
            not unit_public(u),
            _terms_rank(u),
            SOURCE_ORDER.index(u["description_source"])
            if u.get("description_source") in SOURCE_ORDER
            else 99,
            str(u["map_unit_id"]),
        ),
    )


_CC = re.compile(
    r"\b(?:CC[ -]?(?P<kind>BY(?:[ -]?(?:SA|NC|ND)){0,2}|0)"
    r"|Creative Commons (?P<long>Attribution(?:[- ](?:ShareAlike|NonCommercial"
    r"|NoDerivatives|NoDerivs)){0,2}|Zero))(?:[ -]?v?(?P<ver>\d\.\d))?",
    re.I,
)


def licence(u: dict) -> tuple[str, str]:
    """(the text's licence, the labels' licence) for a unit.

    A Creative Commons licence named in the terms evidence wins over the
    class's plain-words licence. Labels are CC BY 4.0, except on CC BY-SA
    text, where they take the text's licence (docs/data_terms.md)."""
    cls = u.get("terms_class") or "unclassified"
    m = _CC.search(u.get("terms_evidence") or "")
    text_lic = LICENSES.get(cls, cls)
    if m:
        kind = (m.group("kind") or m.group("long") or "").upper()
        kind = (
            kind.replace("ATTRIBUTION", "BY")
            .replace("SHAREALIKE", "SA")
            .replace("NONCOMMERCIAL", "NC")
            .replace("NODERIVATIVES", "ND")
            .replace("NODERIVS", "ND")
            .replace("ZERO", "0")
        )
        kind = re.sub(r"[ -]+", "-", kind)
        text_lic = (
            "CC"
            + ("0" if kind == "0" else "-" + kind)
            + (
                f"-{m.group('ver')}"
                if m.group("ver")
                else ("-1.0" if kind == "0" else "")
            )
        )
    labels = text_lic if text_lic.startswith("CC-BY-SA") else T.LABEL_LICENSE
    return text_lic, labels


def citation(u: dict) -> str:
    from api.outputs import SourceMap, citation as cite

    return cite(
        SourceMap(
            url="",
            id=str(u.get("dataset_id") or ""),
            title=u.get("dataset_title"),
            authors=u.get("authors"),
            publisher=u.get("publisher"),
            series=u.get("series"),
            publication_date=u.get("publication_date"),
            map_scale=u.get("map_scale"),
            source_url=u.get("source_url"),
        )
    )


@dataclass
class Built:
    rows: list[dict]
    fixups: list[dict]
    quality: dict
    problems: list[str]


def build_rows(
    tasks: list[dict],
    context: dict[str, dict],
    gold: set[str] | None = None,
    allow_missing: bool = False,
) -> Built:
    """Rows, fix-ups and label-quality numbers from an export and the context table."""
    rows, fixups, problems = [], [], []
    q = Quality()
    seen: dict[str, Any] = {}
    for task in tasks:
        data = task.get("data") or {}
        anns = annotations(task)
        if not anns:
            continue  # unlabelled texts aren't in the dataset
        tid = data.get("text_id")
        if not tid or "text" not in data:
            problems.append(f"task {task.get('id')}: no text_id or text")
            continue
        if tid in seen:
            problems.append(f"text_id {tid}: in tasks {seen[tid]} and {task.get('id')}")
            continue
        seen[tid] = task.get("id")
        text = data["text"]
        unit_ids = sorted(str(u) for u in data.get("unit_ids") or [])
        units = [context[u] for u in unit_ids if u in context]
        missing = [u for u in unit_ids if u not in context]
        if missing and not allow_missing:
            problems.append(
                f"text_id {tid}: {len(missing)} unit id(s) not in the context table, "
                f"e.g. {missing[0]}"
            )
            continue
        if not units:
            problems.append(f"text_id {tid}: no unit in the context table")
            continue
        rec_ann, others = anns[0], anns[1:]
        for e in rec_ann.errors:
            problems.append(f"text_id {tid} (task {task.get('id')}): {e}")

        split, cluster = _split_cluster(tid, data, units, problems)
        tier = (
            "gold"
            if (
                data.get("tier") == "gold"
                or data.get("gold") is True
                or (gold and tid in gold)
            )
            else "labelled"
        )

        spans, rule_values, rule_ages = [], {}, []
        for r in rec_ann.regions:
            sugg = rec_ann.suggested_by if r.origin in ("accepted", "edited") else None
            spans.append(
                _span(
                    field=r.label.lower(),
                    label=r.label,
                    start=r.start,
                    end=r.end,
                    text=r.text,
                    value=_choice_value(r),
                    provenance="human",
                    origin=r.origin,
                    from_suggestion=r.origin == "accepted",
                    suggested_by=sugg,
                    region_id=r.id,
                )
            )
            try:
                norm = normalise(r)
            except ValueError as e:
                fixups.append(
                    {
                        "text_id": tid,
                        "region_id": r.id,
                        "label": r.label,
                        "text": r.text,
                        "reason": str(e),
                    }
                )
                continue
            if norm:
                fld, val, rule = norm
                rule_values[r.id] = val
                if fld == "age_ma":
                    rule_ages.append(val)
                spans.append(
                    _span(
                        field=fld,
                        label=r.label,
                        start=r.start,
                        end=r.end,
                        text=r.text,
                        value=val,
                        provenance="rule",
                        rule=rule,
                        region_id=r.id,
                    )
                )
        if rec_ann.geomaterial:
            spans.append(
                _span(
                    field="geomaterial",
                    value=rec_ann.geomaterial,
                    provenance="human",
                    origin=rec_ann.geomaterial_origin,
                    from_suggestion=rec_ann.geomaterial_origin == "accepted",
                    suggested_by=rec_ann.suggested_by
                    if rec_ann.geomaterial_origin in ("accepted", "edited")
                    else None,
                )
            )
        if rec_ann.flags:
            spans.append(_span(field="flags", value=rec_ann.flags, provenance="human"))
        sources = source_values(units)
        for s in sources:
            spans.append(
                _span(
                    field=s["field"],
                    value=s["value"],
                    provenance="source",
                    source_field=s["source_field"],
                )
            )
        comparisons = compare_sources(rec_ann, rule_ages, sources)
        disagreements = [c for c in comparisons if c["relation"] == "different"]

        rep = _representative(units)
        text_lic, labels_lic = licence(rep)
        preds = _predictions(task)
        row = {
            "text_id": tid,
            "text": text,
            "text_raw": rep.get("description") or text,
            "unit_ids": unit_ids,
            "n_units": len(unit_ids),
            "unit_code": rep.get("unit_code_raw"),
            "name": rep.get("name"),
            "age_text": rep.get("age_text"),
            "source_lithology": rep.get("source_lithology"),
            "description_source": rep.get("description_source"),
            "schema_family": rep.get("schema_family"),
            "dataset_id": str(rep.get("dataset_id") or ""),
            "dataset_title": rep.get("dataset_title"),
            "publisher": rep.get("publisher"),
            "source_url": rep.get("source_url"),
            "citation": citation(rep),
            "terms_class": rep.get("terms_class") or "unclassified",
            "terms_classes": sorted(
                {u.get("terms_class") or "unclassified" for u in units},
                key=lambda c: TERMS_ORDER.index(c) if c in TERMS_ORDER else 99,
            ),
            "dataset_use": rep.get("dataset_use"),
            "public": unit_public(rep),
            "license": text_lic,
            "labels_license": labels_lic,
            "attribution": citation(rep),
            "terms_evidence": rep.get("terms_evidence"),
            "terms_url": rep.get("terms_url"),
            "split": split,
            "cluster_id": cluster,
            "tier": tier,
            "record": json.dumps(
                to_record(rec_ann, rule_values), ensure_ascii=False, sort_keys=True
            ),
            "spans": spans,
            "disagreements": json.dumps(
                disagreements, ensure_ascii=False, sort_keys=True
            ),
            "scheme_version": SCHEME_VERSION,
            "task_id": task.get("id"),
            "annotation_id": rec_ann.id,
            "annotator": rec_ann.annotator,
            "lead_time": rec_ann.lead_time,
            "labelled_at": rec_ann.updated_at or rec_ann.created_at,
            "suggested_by": rec_ann.suggested_by,
            "predictions_available": sorted(
                {p.get("model_version") or "unknown" for p in preds.values()}
            ),
            "n_relabels": len(others),
        }
        rows.append(row)
        q.add(task, rec_ann, others, comparisons, row)
    rows.sort(key=lambda r: r["text_id"])
    problems += check_rows(rows)
    return Built(rows, fixups, q.summary(), problems)


def _split_cluster(tid: str, data: dict, units: list[dict], problems: list[str]):
    split = data.get("split")
    cluster = data.get("cluster_id")
    if split is None:
        found = {u.get("split") for u in units} - {None}
        if len(found) > 1:
            problems.append(f"text_id {tid}: its units are in splits {sorted(found)}")
        split = min(found) if found else None
    if cluster is None:
        found = {u.get("cluster_id") for u in units} - {None}
        if len(found) > 1:
            problems.append(
                f"text_id {tid}: its units are in clusters {sorted(map(str, found))}"
            )
        cluster = min(map(str, found)) if found else None
    if split is None:
        problems.append(f"text_id {tid}: no split (task data or context table)")
    if cluster is None:
        problems.append(f"text_id {tid}: no cluster_id (task data or context table)")
    return split, None if cluster is None else str(cluster)


def check_rows(rows: list[dict], public: bool = False) -> list[str]:
    """The dataset's guarantees. Empty when they all hold.

    * every span's offsets give back its text;
    * every value has a provenance;
    * no cluster crosses splits, and gold rows are in a test split;
    * a public build holds only rows ``nlp.terms.is_public`` allows."""
    problems = []
    cluster_split: dict[str, str] = {}
    for row in rows:
        tid = row["text_id"]
        if row["split"] not in SPLITS:
            problems.append(f"text_id {tid}: split {row['split']!r}")
        if row["tier"] not in TIERS:
            problems.append(f"text_id {tid}: tier {row['tier']!r}")
        if row["tier"] == "gold" and row["split"] not in TEST_SPLITS:
            problems.append(f"text_id {tid}: gold, but in split {row['split']!r}")
        c = row["cluster_id"]
        if c is not None and cluster_split.setdefault(c, row["split"]) != row["split"]:
            problems.append(
                f"cluster {c}: in splits {cluster_split[c]!r} and {row['split']!r}"
            )
        for s in row["spans"]:
            if s["provenance"] not in PROVENANCES:
                problems.append(
                    f"text_id {tid}: {s['field']} has provenance {s['provenance']!r}"
                )
            if (
                s["start"] is not None
                and row["text"][s["start"] : s["end"]] != s["text"]
            ):
                problems.append(
                    f"text_id {tid}: {s['field']} {s['start']}-{s['end']} doesn't "
                    f"give back {s['text']!r}"
                )
            if s["provenance"] == "source" and not s["source_field"]:
                problems.append(
                    f"text_id {tid}: source value {s['field']} names no field"
                )
        if public:
            cls = None if row["terms_class"] == "unclassified" else row["terms_class"]
            if not (row["public"] and T.is_public(cls, row.get("dataset_use"))):
                problems.append(
                    f"text_id {tid}: {row['terms_class']} text "
                    f"(dataset_use {row.get('dataset_use')!r}) in a public build"
                )
    return problems


# ---------------------------------------------------------------------------
# Label quality
# ---------------------------------------------------------------------------


def agreement(a: Annotation, b: Annotation) -> dict[str, Counter]:
    """Counts for span F1 (exact and overlapping) per label and per-span choice
    agreement on exact matches. #235's score.py scores models the same way."""
    out: dict[str, Counter] = collections.defaultdict(Counter)
    for lab in R.LABELS:
        ra = [r for r in a.regions if r.label == lab]
        rb = [r for r in b.regions if r.label == lab]
        c = out[lab]
        c["a"] += len(ra)
        c["b"] += len(rb)
        kb = {(r.start, r.end): r for r in rb}
        for r in ra:
            m = kb.get((r.start, r.end))
            if m is None:
                continue
            c["exact"] += 1
            for name in r.choices.keys() | m.choices.keys():
                c[f"choice:{name}"] += 1
                c[f"choice_same:{name}"] += r.choices.get(name) == m.choices.get(name)
        used = set()
        for r in ra:
            j = next(
                (
                    i
                    for i, x in enumerate(rb)
                    if i not in used and x.start < r.end and r.start < x.end
                ),
                None,
            )
            if j is not None:
                used.add(j)
                c["overlap"] += 1
    if a.geomaterial or b.geomaterial:
        out["geomaterial"]["n"] += 1
        out["geomaterial"]["same"] += a.geomaterial == b.geomaterial
    return out


class Quality:
    """Label-quality numbers for the card, gathered row by row."""

    def __init__(self):
        self.self_agree: dict[str, Counter] = collections.defaultdict(Counter)
        self.inter_agree: dict[str, Counter] = collections.defaultdict(Counter)
        self.blind_vs_sugg: dict[str, Counter] = collections.defaultdict(Counter)
        self.n_self = self.n_inter = self.n_blind_pairs = 0
        self.accept: dict[tuple[str, str], Counter] = collections.defaultdict(Counter)
        self.source: dict[str, Counter] = collections.defaultdict(Counter)
        self.lead: dict[str, list[float]] = collections.defaultdict(list)
        self.lead_tier: dict[str, list[float]] = collections.defaultdict(list)

    @staticmethod
    def _merge(into, part):
        for k, c in part.items():
            into[k].update(c)

    def add(self, task, rec: Annotation, others: list[Annotation], comparisons, row):
        anns = [rec] + others
        blind = [a for a in anns if a.blind]
        same_person = [
            (x, y)
            for i, x in enumerate(blind)
            for y in blind[i + 1 :]
            if x.annotator == y.annotator
        ]
        if same_person:
            self.n_self += 1
            self._merge(self.self_agree, agreement(*same_person[0]))
        two_people = [
            (x, y)
            for i, x in enumerate(blind)
            for y in blind[i + 1 :]
            if x.annotator != y.annotator
        ]
        if two_people:
            self.n_inter += 1
            self._merge(self.inter_agree, agreement(*two_people[0]))
        sugg = [a for a in anns if not a.blind]
        if blind and sugg:
            self.n_blind_pairs += 1
            self._merge(self.blind_vs_sugg, agreement(blind[0], sugg[0]))
        if rec.suggested_by:
            self._acceptance(task, rec)
        for c in comparisons:
            self.source[f"{c['field']} ({c['source_field']})"][c["relation"]] += 1
        if rec.lead_time is not None:
            n = len(row["text"])
            bucket = next(
                name
                for (lo, hi), name in zip(LENGTH_BUCKETS, BUCKET_NAMES)
                if lo <= n < hi
            )
            self.lead[bucket].append(float(rec.lead_time))
            self.lead_tier[row["tier"]].append(float(rec.lead_time))

    def _acceptance(self, task, rec: Annotation):
        mv = rec.suggested_by
        kept = {r.id for r in rec.regions} | {_key(r) for r in rec.regions}
        for p in rec.suggested:
            c = self.accept[(mv, p.label)]
            c["suggested"] += 1
            c["kept"] += p.id in kept or _key(p) in kept
        for r in rec.regions:
            self.accept[(mv, r.label)][r.origin] += 1
        if rec.suggested_geomaterial:
            c = self.accept[(mv, "geomaterial")]
            c["suggested"] += 1
            c["kept"] += rec.geomaterial is not None
            c[rec.geomaterial_origin or "manual"] += rec.geomaterial is not None
        elif rec.geomaterial:
            self.accept[(mv, "geomaterial")]["manual"] += 1

    def summary(self) -> dict:
        def f1(c):
            return {
                "exact_f1": _ratio(2 * c["exact"], c["a"] + c["b"]),
                "overlap_f1": _ratio(2 * c["overlap"], c["a"] + c["b"]),
                "spans": c["a"] + c["b"],
            }

        def table(d):
            out = {lab: f1(d[lab]) for lab in R.LABELS if d[lab]["a"] + d[lab]["b"]}
            choices = Counter()
            for lab in R.LABELS:
                for k, v in d[lab].items():
                    if k.startswith("choice"):
                        choices[k] += v
            out["choices"] = {
                k.split(":", 1)[1]: _ratio(
                    choices[f"choice_same:{k.split(':', 1)[1]}"], choices[k]
                )
                for k in sorted(choices)
                if k.startswith("choice:")
            }
            g = d["geomaterial"]
            out["geomaterial"] = _ratio(g["same"], g["n"])
            return out

        accept = {}
        for (mv, lab), c in sorted(self.accept.items()):
            accept.setdefault(mv, {})[lab] = {
                "suggested": c["suggested"],
                "accepted": c["accepted"],
                "edited": c["edited"],
                "deleted": c["suggested"] - c["kept"],
                "added": c["manual"],
                "acceptance": _ratio(c["accepted"], c["suggested"]),
            }
        return {
            "self_agreement": {"tasks": self.n_self, **table(self.self_agree)},
            "inter_annotator": {"tasks": self.n_inter, **table(self.inter_agree)},
            "blind_vs_suggested": {
                "tasks": self.n_blind_pairs,
                **table(self.blind_vs_sugg),
            },
            "acceptance": accept,
            "source_agreement": {
                k: dict(sorted(v.items())) for k, v in sorted(self.source.items())
            },
            "lead_time_median_s": {
                k: round(statistics.median(self.lead[k]), 1)
                for k in BUCKET_NAMES
                if self.lead[k]
            },
            "lead_time_median_s_by_tier": {
                k: round(statistics.median(v), 1)
                for k, v in sorted(self.lead_tier.items())
            },
        }


def _ratio(a: float, b: float) -> float | None:
    return round(a / b, 4) if b else None


# ---------------------------------------------------------------------------
# Writing a version
# ---------------------------------------------------------------------------


def _arrow_schema():
    import pyarrow as pa

    span = pa.struct(
        [
            ("field", pa.string()),
            ("label", pa.string()),
            ("start", pa.int32()),
            ("end", pa.int32()),
            ("text", pa.string()),
            ("value", pa.string()),
            ("provenance", pa.string()),
            ("origin", pa.string()),
            ("from_suggestion", pa.bool_()),
            ("suggested_by", pa.string()),
            ("source_field", pa.string()),
            ("rule", pa.string()),
            ("region_id", pa.string()),
        ]
    )
    s = pa.string()
    return pa.schema(
        [
            ("text_id", s),
            ("text", s),
            ("text_raw", s),
            ("unit_ids", pa.list_(s)),
            ("n_units", pa.int32()),
            ("unit_code", s),
            ("name", s),
            ("age_text", s),
            ("source_lithology", s),
            ("description_source", s),
            ("schema_family", s),
            ("dataset_id", s),
            ("dataset_title", s),
            ("publisher", s),
            ("source_url", s),
            ("citation", s),
            ("terms_class", s),
            ("terms_classes", pa.list_(s)),
            ("dataset_use", s),
            ("public", pa.bool_()),
            ("license", s),
            ("labels_license", s),
            ("attribution", s),
            ("terms_evidence", s),
            ("terms_url", s),
            ("split", s),
            ("cluster_id", s),
            ("tier", s),
            ("record", s),
            ("spans", pa.list_(span)),
            ("disagreements", s),
            ("scheme_version", s),
            ("task_id", s),
            ("annotation_id", s),
            ("annotator", s),
            ("lead_time", pa.float64()),
            ("labelled_at", s),
            ("suggested_by", s),
            ("predictions_available", pa.list_(s)),
            ("n_relabels", pa.int32()),
        ]
    )


def _for_arrow(row: dict) -> dict:
    r = dict(row)
    for k in ("task_id", "annotation_id"):
        r[k] = None if r[k] is None else str(r[k])
    return r


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_data(rows: list[dict], out: Path) -> dict[str, str]:
    """data/<split>.parquet and .jsonl for every split with rows; their sha256."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    data = out / "data"
    data.mkdir(parents=True, exist_ok=True)
    schema = _arrow_schema()
    files = {}
    for split in SPLITS:
        part = [_for_arrow(r) for r in rows if r["split"] == split]
        if not part:
            continue
        table = pa.Table.from_pylist(part, schema=schema)
        pq.write_table(
            table,
            data / f"{split}.parquet",
            compression="zstd",
            write_statistics=False,
            store_schema=True,
        )
        with open(data / f"{split}.jsonl", "w", encoding="utf-8", newline="\n") as fh:
            for r in part:
                fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
        for ext in ("parquet", "jsonl"):
            files[f"data/{split}.{ext}"] = _sha256(data / f"{split}.{ext}")
    return files


def counts(rows: list[dict]) -> dict:
    by = lambda key: dict(sorted(Counter(r[key] or "(none)" for r in rows).items()))  # noqa: E731
    split_tier = {
        s: dict(sorted(Counter(r["tier"] for r in rows if r["split"] == s).items()))
        for s in SPLITS
        if any(r["split"] == s for r in rows)
    }
    spans = Counter()
    texts_with = Counter()
    prov = Counter()
    origin = Counter()
    for r in rows:
        labs = set()
        for s in r["spans"]:
            prov[s["provenance"]] += 1
            if s["provenance"] == "human" and s["label"]:
                spans[s["label"]] += 1
                labs.add(s["label"])
                origin[s["origin"]] += 1
        texts_with.update(labs)
    return {
        "texts": len(rows),
        "units": sum(r["n_units"] for r in rows),
        "clusters": len({r["cluster_id"] for r in rows}),
        "by_split_tier": split_tier,
        "by_tier": by("tier"),
        "by_source": by("description_source"),
        "by_publisher": by("publisher"),
        "by_terms_class": by("terms_class"),
        "public": sum(1 for r in rows if r["public"]),
        "by_annotator": by("annotator"),
        "spans_by_label": {lab: spans[lab] for lab in R.LABELS if spans[lab]},
        "texts_with_label": {
            lab: texts_with[lab] for lab in R.LABELS if texts_with[lab]
        },
        "values_by_provenance": dict(sorted(prov.items())),
        "human_spans_by_origin": dict(sorted(origin.items())),
        "disagreements": sum(1 for r in rows if r["disagreements"] != "[]"),
        "characters": sum(len(r["text"]) for r in rows),
    }


def changelog_entry(
    version: str, rows: list[dict], previous: Path | None
) -> tuple[str, str]:
    """(this version's entry, the earlier changelog) in Markdown."""
    old_text = ""
    prev_rows: dict[str, dict] = {}
    prev_version = None
    if previous:
        prev_rows = {r["text_id"]: r for r in read_rows(previous)}
        prev_version = json.loads((previous / "manifest.json").read_text())["version"]
        if (previous / "CHANGELOG.md").exists():
            old_text = (previous / "CHANGELOG.md").read_text(encoding="utf-8")
            old_text = re.sub(r"^# Changelog\s*", "", old_text)
    now = {r["text_id"]: r for r in rows}
    added = [t for t in now if t not in prev_rows]
    removed = [t for t in prev_rows if t not in now]
    changed = [
        t for t in now if t in prev_rows and now[t]["record"] != prev_rows[t]["record"]
    ]
    moved = [
        t for t in now if t in prev_rows and now[t]["split"] != prev_rows[t]["split"]
    ]
    c = counts(rows)
    lines = [f"## {version}", ""]
    if prev_version:
        lines.append(
            f"Since {prev_version}: {plural(len(added), 'text')} added, {len(changed)} "
            f"relabelled, {len(removed)} removed, {len(moved)} moved to another split."
        )
    else:
        lines.append("First version.")
    tiers = ", ".join(f"{v} {k}" for k, v in c["by_tier"].items())
    lines.append(
        f"{plural(c['texts'], 'text')} ({tiers}), {plural(c['units'], 'map unit')}, "
        f"scheme {SCHEME_VERSION}."
    )
    if added and prev_version:
        by_split = Counter(now[t]["split"] for t in added)
        lines.append(
            "Added by split: "
            + ", ".join(f"{s} {by_split[s]}" for s in SPLITS if by_split[s])
            + "."
        )
    return "\n".join(lines) + "\n", old_text


def plural(n: int, word: str) -> str:
    return f"{n:,} {word}" + ("" if n == 1 else "s")


def read_rows(version_dir: Path) -> list[dict]:
    rows = []
    for split in SPLITS:
        p = version_dir / "data" / f"{split}.jsonl"
        if p.exists():
            with open(p, encoding="utf-8") as fh:
                rows += [json.loads(line) for line in fh if line.strip()]
    return rows


def _git() -> dict:
    root = Path(__file__).resolve().parents[2]
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        dirty = bool(
            subprocess.run(
                ["git", "status", "--porcelain", "--", "rocktalk"],
                cwd=root,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
        )
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}
    return {"commit": commit, "dirty": dirty}


def _context_meta(path: Path) -> dict:
    import pyarrow.parquet as pq

    meta = pq.read_schema(path).metadata or {}
    raw = meta.get(b"rocktalk")
    return json.loads(raw) if raw else {}


def read_context(path: Path) -> dict[str, dict]:
    import pyarrow.parquet as pq

    table = pq.read_table(path)
    missing = [
        c
        for c in ("map_unit_id", "description_source", "terms_class")
        if c not in table.column_names
    ]
    if missing:
        raise DatasetError([f"{path}: no column(s) {missing}"])
    return {str(r["map_unit_id"]): r for r in table.to_pylist()}


def build(
    export: Path,
    context_path: Path,
    version: str,
    out: Path,
    *,
    previous: Path | None = None,
    public: bool = False,
    gold_path: Path | None = None,
    export_id: str | None = None,
    corpus_manifest: Path | None = None,
    allow_missing: bool = False,
) -> dict:
    """Build one version (and its public variant); return the full build's manifest."""
    tasks = load_export(export)
    context = read_context(context_path)
    gold = set(gold_path.read_text().split()) if gold_path else None
    built = build_rows(tasks, context, gold, allow_missing)
    if built.problems:
        raise DatasetError(built.problems)
    inputs = {
        "export": {
            "file": export.name,
            "sha256": _sha256(export),
            "export_id": export_id,
            "tasks": len(tasks),
            "annotations": sum(len(t.get("annotations") or []) for t in tasks),
        },
        "context": {
            "file": context_path.name,
            "sha256": _sha256(context_path),
            **_context_meta(context_path),
        },
        "gold": {"file": gold_path.name, "sha256": _sha256(gold_path)}
        if gold_path
        else None,
        "corpus": json.loads(corpus_manifest.read_text()) if corpus_manifest else None,
    }
    built_on = (
        max((r["labelled_at"] or "")[:10] for r in built.rows) if built.rows else None
    )
    args = {"labels_license": T.LABEL_LICENSE, "allow_missing": allow_missing}
    variants = [(version, built.rows, False)]
    if public:
        pub = [r for r in built.rows if r["public"]]
        problems = check_rows(pub, public=True)
        if problems:
            raise DatasetError(problems)
        variants.append((f"{version}-public", pub, True))
    manifest_full = None
    for name, rows, is_public in variants:
        vdir = out / name
        if vdir.exists():
            shutil.rmtree(vdir)
        vdir.mkdir(parents=True)
        files = write_data(rows, vdir)
        prev = None
        if previous:
            prev = (
                previous.parent / f"{previous.name}-public" if is_public else previous
            )
            prev = prev if prev.exists() else None
        entry, older = changelog_entry(name, rows, prev)
        (vdir / "CHANGELOG.md").write_text(
            "# Changelog\n\n" + entry + ("\n" + older if older else ""),
            encoding="utf-8",
        )
        fix = [f for f in built.fixups if f["text_id"] in {r["text_id"] for r in rows}]
        with open(vdir / "fixups.jsonl", "w", encoding="utf-8", newline="\n") as fh:
            for f in fix:
                fh.write(json.dumps(f, ensure_ascii=False, sort_keys=True) + "\n")
        manifest = {
            "name": DATASET_NAME,
            "version": name,
            "public": is_public,
            "scheme_version": SCHEME_VERSION,
            "built_on": built_on,
            "previous": prev.name if prev else None,
            "inputs": inputs,
            "args": args,
            "code": _git(),
            "counts": counts(rows),
            "quality": built.quality,
            "fixups": len(fix),
            "fixups_by_label": dict(sorted(Counter(f["label"] for f in fix).items())),
            "files": files,
        }
        if is_public:
            manifest["quality_note"] = "label quality is measured on the full dataset"
        (vdir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        from nlp import dataset_card

        (vdir / "README.md").write_text(
            dataset_card.render(manifest, rows, vdir), encoding="utf-8"
        )
        if manifest_full is None:
            manifest_full = manifest
    return manifest_full


def verify(
    version_dir: Path, export: Path, context_path: Path, gold: Path | None = None
) -> list[str]:
    """Rebuild a version from its inputs; list every data file that differs."""
    manifest = json.loads((version_dir / "manifest.json").read_text())
    problems = []
    for key, path in (("export", export), ("context", context_path), ("gold", gold)):
        want = (manifest["inputs"].get(key) or {}).get("sha256")
        if want and (path is None or _sha256(path) != want):
            problems.append(
                f"{key}: {path} isn't the input {version_dir.name} was built from"
            )
    if problems:
        return problems
    version = manifest["version"].removesuffix("-public")
    with tempfile.TemporaryDirectory() as tmp:
        build(
            export,
            context_path,
            version,
            Path(tmp),
            public=manifest["public"],
            gold_path=gold,
            export_id=manifest["inputs"]["export"].get("export_id"),
            allow_missing=manifest["args"].get("allow_missing", False),
        )
        again = json.loads(
            (Path(tmp) / manifest["version"] / "manifest.json").read_text()
        )
    for f in sorted(set(manifest["files"]) | set(again["files"])):
        if manifest["files"].get(f) != again["files"].get(f):
            problems.append(f"{f}: differs")
    return problems


# ---------------------------------------------------------------------------
# Context table, from the database
# ---------------------------------------------------------------------------

CONTEXT_SQL = f"""
SELECT m.id::text AS map_unit_id, m.dataset_id::text AS dataset_id, m.unit_code_raw, m.name,
       m.full_name, m.age_text, m.description, m.description_source,
       coalesce(m.schema_family, d.schema_family) AS schema_family,
       m.geomaterial AS source_lithology, m.geomaterial_std, m.geomaterial_method,
       m.age_max_ma, m.age_min_ma, m.age_method,
       d.title AS dataset_title, d.authors, d.publisher, d.series, d.publication_date,
       d.map_scale, d.source_url,
       coalesce(t.terms_class, 'unclassified') AS terms_class, t.evidence AS terms_evidence,
       p.terms_url, p.dataset_use, {T.PUBLIC_SQL} AS public
  FROM map_unit m
  JOIN dataset d ON d.id = m.dataset_id
  LEFT JOIN dataset_terms t ON t.dataset_id = m.dataset_id
  LEFT JOIN publisher_terms p ON p.publisher = d.publisher
 WHERE m.id = ANY(CAST(:ids AS uuid[]))
"""


def write_context(unit_ids: list[str], out: Path, corpus: Path | None = None) -> int:
    """Context rows for the given units, read in one read-only snapshot."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    from dotenv import find_dotenv, load_dotenv
    from sqlalchemy import create_engine, text as sql

    load_dotenv(find_dotenv(usecwd=True))
    engine = create_engine(os.environ["CONNECTION_STRING"])
    rows = []
    ids = sorted(set(unit_ids))
    with engine.connect() as conn:
        conn.execute(sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        snapshot = conn.execute(sql("SELECT now()::text")).scalar()
        for i in range(0, len(ids), 5000):
            rows += [
                dict(r)
                for r in conn.execute(
                    sql(CONTEXT_SQL), {"ids": ids[i : i + 5000]}
                ).mappings()
            ]
    if corpus:
        extra = {
            str(r["map_unit_id"]): r
            for r in pq.read_table(
                corpus, columns=["map_unit_id", "split", "cluster_id"]
            ).to_pylist()
        }
        for r in rows:
            e = extra.get(r["map_unit_id"], {})
            r["split"], r["cluster_id"] = e.get("split"), e.get("cluster_id")
    rows.sort(key=lambda r: r["map_unit_id"])
    table = pa.Table.from_pylist(rows)
    meta = {
        "snapshot_at": snapshot,
        "units": len(rows),
        "corpus": corpus.name if corpus else None,
    }
    table = table.replace_schema_metadata({b"rocktalk": json.dumps(meta).encode()})
    out.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, out, compression="zstd")
    return len(rows)


# ---------------------------------------------------------------------------
# Hosting
# ---------------------------------------------------------------------------


def publish_s3(version_dir: Path, bucket: str | None = None) -> str:
    import boto3

    bucket = bucket or os.environ["BUCKET_NAME"]
    prefix = f"nlp/dataset/{version_dir.name}/"
    s3 = boto3.client("s3")
    for p in sorted(version_dir.rglob("*")):
        if p.is_file():
            s3.upload_file(
                str(p), bucket, prefix + p.relative_to(version_dir).as_posix()
            )
    return f"s3://{bucket}/{prefix}"


def publish_hf(version_dir: Path, repo_id: str) -> str:
    """Upload a version to a Hugging Face dataset repo, tagged with the version.

    A new repo is created private. A build that isn't public never goes into a
    public repo."""
    from huggingface_hub import HfApi

    manifest = json.loads((version_dir / "manifest.json").read_text())
    api = HfApi()
    api.create_repo(repo_id, repo_type="dataset", private=True, exist_ok=True)
    info = api.repo_info(repo_id, repo_type="dataset")
    if not info.private and not manifest["public"]:
        raise SystemExit(
            f"{repo_id} is public and {manifest['version']} isn't a public build "
            f"(--public): not uploading"
        )
    api.upload_folder(
        folder_path=str(version_dir),
        repo_id=repo_id,
        repo_type="dataset",
        commit_message=f"{manifest['version']}",
        delete_patterns=["data/*", "bio/*"],
    )
    api.create_tag(repo_id, tag=manifest["version"], repo_type="dataset", exist_ok=True)
    return f"https://huggingface.co/datasets/{repo_id}/tree/{manifest['version']}"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser(
        "context",
        help="context table for an export's units, from the database (read-only)",
    )
    p.add_argument("--export", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--corpus", type=Path, help="#234's units.parquet, for split and cluster_id"
    )
    p = sub.add_parser(
        "build", help="build a version from an export and a context table"
    )
    p.add_argument("--export", type=Path, required=True)
    p.add_argument("--context", type=Path, required=True)
    p.add_argument("--version", required=True, help="e.g. v0.1")
    p.add_argument(
        "--out", type=Path, required=True, help="parent directory of the version"
    )
    p.add_argument(
        "--previous", type=Path, help="the version before, for the changelog"
    )
    p.add_argument(
        "--public",
        action="store_true",
        help="also write <version>-public: only rows nlp.terms allows (#233)",
    )
    p.add_argument(
        "--gold", type=Path, help="file of gold text_ids, if tasks don't say"
    )
    p.add_argument("--export-id", help="Label Studio export id, for the manifest")
    p.add_argument(
        "--corpus-manifest", type=Path, help="#234's manifest.json, for the card"
    )
    p.add_argument(
        "--allow-missing",
        action="store_true",
        help="build even if some unit ids aren't in the context table",
    )
    p = sub.add_parser("verify", help="rebuild a version and compare its data files")
    p.add_argument("version_dir", type=Path)
    p.add_argument("--export", type=Path, required=True)
    p.add_argument("--context", type=Path, required=True)
    p.add_argument("--gold", type=Path)
    p = sub.add_parser("publish", help="upload a version to S3 and / or Hugging Face")
    p.add_argument("version_dir", type=Path)
    p.add_argument(
        "--s3", action="store_true", help="s3://$BUCKET_NAME/nlp/dataset/<version>/"
    )
    p.add_argument(
        "--hf", metavar="REPO_ID", help="Hugging Face dataset repo, e.g. owner/name"
    )
    args = ap.parse_args(argv)

    if args.cmd == "context":
        ids = sorted(
            {
                str(u)
                for t in load_export(args.export)
                for u in (t.get("data") or {}).get("unit_ids") or []
            }
        )
        n = write_context(ids, args.out, args.corpus)
        print(f"{n} of {len(ids)} units -> {args.out}")
    elif args.cmd == "build":
        try:
            m = build(
                args.export,
                args.context,
                args.version,
                args.out,
                previous=args.previous,
                public=args.public,
                gold_path=args.gold,
                export_id=args.export_id,
                corpus_manifest=args.corpus_manifest,
                allow_missing=args.allow_missing,
            )
        except DatasetError as e:
            print(f"not built: {e}", file=sys.stderr)
            return 1
        c = m["counts"]
        print(
            f"{m['version']}: {c['texts']} texts, {c['units']} units, "
            f"{sum(c['spans_by_label'].values())} human spans, {m['fixups']} fix-ups, "
            f"{c['disagreements']} with source disagreements -> {args.out / m['version']}"
        )
        print(
            "  "
            + ", ".join(f"{s} {sum(v.values())}" for s, v in c["by_split_tier"].items())
        )
    elif args.cmd == "verify":
        problems = verify(args.version_dir, args.export, args.context, args.gold)
        for p_ in problems:
            print(p_)
        print("identical" if not problems else f"{len(problems)} difference(s)")
        return 1 if problems else 0
    elif args.cmd == "publish":
        if not (args.s3 or args.hf):
            ap.error("publish: give --s3 and / or --hf")
        if args.s3:
            print(publish_s3(args.version_dir))
        if args.hf:
            print(publish_hf(args.version_dir, args.hf))
    return 0


if __name__ == "__main__":
    sys.exit(main())
