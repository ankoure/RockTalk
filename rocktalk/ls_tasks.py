"""Label Studio tasks with rule pre-annotations for unit descriptions (#244, #245).

One task per distinct description. Copies (same text after lowercasing and
collapsing whitespace) become one task, with every ``map_unit`` id that shares
it in ``unit_ids``. OGDC-8 attribute templates are left out, since rules parse
them. Each task carries a ``rules-v1`` prediction from :mod:`nlp.rules`: the
labeller accepts, fixes or deletes the suggested spans.

    uv run python rocktalk/ls_tasks.py config --out rocktalk/nlp/label_config.xml
    uv run python rocktalk/ls_tasks.py build --limit 2000 --seed 1 --out review/ls_tasks.json --report
    uv run python rocktalk/ls_tasks.py report review/ls_tasks.json --examples 10
    uv run python rocktalk/ls_tasks.py show "Gravel and sand, as much as 5 m thick."

``build`` only reads the database, in a read-only transaction.

Use terms (#233, ``nlp.terms``): tasks are the private dataset's, so by
default they hold every class. Each task says whether its text may go in a
public release (``public``: any of its copies comes from a source that
allows it). ``--release public`` keeps only those copies; ``--terms`` keeps
only some classes.

Not done yet (#234): line-break hyphen joining and the other text cleaning,
near-duplicate clusters, and splits. Task text is the description with
whitespace runs collapsed, and every offset points into it.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import random
import re
import sys
from pathlib import Path

from nlp import labelstudio as LS
from nlp import rules as R
from nlp import terms as T

MODEL_VERSION = "rules-v1"
SOURCE_ORDER = ("gems_dmu", "lookup_table", "attribute", "fgdc_metadata", "doc_text", "pdf_text",
                "pdf_ocr", "llm_extracted", "manual")
TEMPLATE = re.compile(r"\[MSU:")

UNITS_SQL = f"""
SELECT m.id::text AS id, m.unit_code_raw, m.name, m.age_text, m.description,
       m.description_source, m.geomaterial_std, m.geomaterial_method, m.geomaterial_score,
       d.publisher, d.title, d.source_url, coalesce(t.terms_class, 'unclassified') AS terms_class,
       {T.PUBLIC_SQL} AS public
  FROM map_unit m
  JOIN dataset d ON d.id = m.dataset_id
  LEFT JOIN dataset_terms t ON t.dataset_id = m.dataset_id
  LEFT JOIN publisher_terms p ON p.publisher = d.publisher
 WHERE m.description <> ''
"""


def clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\f\v ]+", " ", text)
    return re.sub(r" ?\n[ \n]*", "\n", text).strip()


def text_key(text: str) -> str:
    return hashlib.md5(re.sub(r"\s+", " ", text.lower()).strip().encode()).hexdigest()[:16]


def _swapped(name: str | None) -> bool:
    """A name that is only an age in parentheses, as the PDF extractor sometimes leaves it."""
    from harmonize.age import parse_age
    n = (name or "").strip()
    return bool(re.fullmatch(r"\([^()]{3,40}\)", n)) and parse_age(n) is not None


def _geomaterial(rows: list[dict]) -> str | None:
    for r in rows:
        if r["geomaterial_method"] == "source" and r["geomaterial_std"]:
            return r["geomaterial_std"]
    best = max((r for r in rows if r["geomaterial_std"] and (r["geomaterial_score"] or 0) >= 0.7),
               key=lambda r: r["geomaterial_score"], default=None)
    return best["geomaterial_std"] if best else None


def make_task(rows: list[dict]) -> dict:
    # The representative's source and terms are shown, so a public copy
    # comes first when there is one.
    rows = sorted(rows, key=lambda r: (not r.get("public"),
                                       SOURCE_ORDER.index(r["description_source"])
                                       if r["description_source"] in SOURCE_ORDER else 99))
    rep = rows[0]
    text = clean(rep["description"])
    header = " — ".join(x for x in (rep["unit_code_raw"], rep["name"]) if x)
    if rep["age_text"]:
        header += f" ({rep['age_text']})"
    context = " · ".join(x for x in (
        rep["publisher"], rep["title"], rep["source_url"], f"source: {rep['description_source']}",
        f"{len(rows)} units share this text" if len(rows) > 1 else None) if x)
    flags = ["fields swapped"] if _swapped(rep["name"]) else []
    pred = LS.prediction(R.suggest(text), MODEL_VERSION, _geomaterial(rows), flags)
    return {
        "data": {
            "text": text, "header": header or "(no code or name)", "context": context,
            "text_id": text_key(rep["description"]), "unit_ids": [r["id"] for r in rows],
            "unit_code": rep["unit_code_raw"], "name": rep["name"], "age_text": rep["age_text"],
            "publisher": rep["publisher"], "description_source": rep["description_source"],
            "terms_class": rep["terms_class"], "public": bool(rep.get("public")),
        },
        "predictions": [pred],
    }


def load_units(terms: set[str] | None,
               release: str = T.DEFAULT_RELEASE) -> dict[str, list[dict]]:
    from dotenv import find_dotenv, load_dotenv
    from sqlalchemy import create_engine, text as sql
    load_dotenv(find_dotenv(usecwd=True))
    engine = create_engine(os.environ["CONNECTION_STRING"])
    groups: dict[str, list[dict]] = collections.defaultdict(list)
    with engine.connect() as conn:
        conn.execute(sql("SET TRANSACTION READ ONLY"))
        for r in conn.execute(sql(UNITS_SQL)).mappings():
            if TEMPLATE.search(r["description"]) or (terms and r["terms_class"] not in terms):
                continue
            if not T.in_release(release, r["public"]):
                continue
            groups[text_key(r["description"])].append(dict(r))
    return groups


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def _spans(task: dict) -> list[dict]:
    return [r for r in task["predictions"][0]["result"] if r.get("from_name") == "label"]


def report(tasks: list[dict], examples: int = 0, seed: int = 0, out=sys.stdout) -> None:
    n = len(tasks)
    per_label = collections.Counter()
    tasks_with = collections.Counter()
    choice_counts: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for t in tasks:
        res = t["predictions"][0]["result"]
        labels = [r["value"]["labels"][0] for r in res if r.get("from_name") == "label"]
        per_label.update(labels)
        tasks_with.update(set(labels))
        for r in res:
            if r.get("type") == "choices" and r.get("from_name") not in ("flags",):
                for v in r["value"]["choices"]:
                    choice_counts[r["from_name"]][v] += 1
    rels = sum(1 for t in tasks for r in t["predictions"][0]["result"] if r.get("type") == "relation")
    geo = sum(1 for t in tasks for r in t["predictions"][0]["result"] if r.get("from_name") == "geomaterial")
    print(f"{n} tasks, {sum(per_label.values())} suggested spans "
          f"({sum(per_label.values()) / max(n, 1):.1f} per task), {rels} relations, "
          f"GeoMaterial pre-filled on {geo} ({geo / max(n, 1):.0%})", file=out)
    print(f"{'label':<14}{'tasks with':>12}{'spans':>8}", file=out)
    for lab in R.LABELS:
        print(f"{lab:<14}{tasks_with[lab] / max(n, 1):>11.0%} {per_label[lab]:>7}", file=out)
    for name, c in choice_counts.items():
        print(f"{name}: " + ", ".join(f"{k} {v}" for k, v in c.most_common(12)), file=out)
    rng = random.Random(seed)
    for t in rng.sample(tasks, min(examples, n)):
        text = t["data"]["text"]
        marks = sorted(((r["value"]["start"], r["value"]["end"], r["value"]["labels"][0])
                       for r in _spans(t)), key=lambda x: (x[0], -x[1]))
        pieces, pos = [], 0
        for s, e, lab in marks:
            if s < pos:          # nested or overlapping: show it after the text
                continue
            pieces += [text[pos:s], f"⟦{lab}: {text[s:e]}⟧"]
            pos = e
        pieces.append(text[pos:])
        print(f"\n--- {t['data']['header']} [{t['data']['description_source']}, "
              f"{t['data']['publisher']}]\n{''.join(pieces)}", file=out)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("config", help="write the Label Studio labelling config")
    p.add_argument("--out", type=Path, default=None)
    p = sub.add_parser("build", help="tasks with rule pre-annotations, from the database (read-only)")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--limit", type=int, default=None, help="random sample of distinct texts")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--terms", default=None,
                   help="comma-separated terms classes to keep, e.g. public_domain,attribution")
    p.add_argument("--release", choices=T.RELEASES, default=T.DEFAULT_RELEASE,
                   help="private (default): every class; public: only text a public release "
                        "may carry (#233)")
    p.add_argument("--report", action="store_true")
    p.add_argument("--examples", type=int, default=0)
    p = sub.add_parser("report", help="coverage of the suggestions in a tasks file")
    p.add_argument("tasks", type=Path)
    p.add_argument("--examples", type=int, default=5)
    p.add_argument("--seed", type=int, default=0)
    p = sub.add_parser("show", help="suggestions for one text")
    p.add_argument("text")
    args = ap.parse_args(argv)

    if args.cmd == "config":
        xml = LS.label_config()
        if args.out:
            args.out.write_text(xml, encoding="utf-8")
        else:
            sys.stdout.write(xml)
    elif args.cmd == "build":
        terms = set(args.terms.split(",")) if args.terms else None
        groups = load_units(terms, args.release)
        keys = sorted(groups)
        if args.limit and args.limit < len(keys):
            keys = random.Random(args.seed).sample(keys, args.limit)
        tasks = [make_task(groups[k]) for k in keys]
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(tasks, ensure_ascii=False), encoding="utf-8")
        print(f"{len(tasks)} tasks from {sum(len(g) for g in groups.values())} units "
              f"({len(groups)} distinct texts; {sum(t['data']['public'] for t in tasks)} "
              f"public) -> {args.out}")
        if args.report or args.examples:
            report(tasks, args.examples, args.seed)
    elif args.cmd == "report":
        report(json.loads(args.tasks.read_text(encoding="utf-8")), args.examples, args.seed)
    elif args.cmd == "show":
        text = clean(args.text)
        sugg = R.suggest(text)
        for i, sp in enumerate(sugg.spans):
            print(f"{i:>3} {sp.label:<14}{sp.start:>5}-{sp.end:<5} {sp.text!r} {sp.choices or ''} [{sp.rule}]")
        for a, b in sugg.relations:
            print(f"    {a} applies_to {b}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
