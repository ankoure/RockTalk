"""Label Studio tasks, the labelling order and the checks for unit descriptions (#244, #245).

One task per distinct description. Copies (same text after lowercasing and
collapsing whitespace) become one task, with every ``map_unit`` id that shares
it in ``unit_ids``. OGDC-8 attribute templates are left out, since rules parse
them. A task is shown with one pre-annotator's suggestions, as a prediction
named by its ``model_version``: ``rules-v2`` (:mod:`nlp.rules`),
``sibling-transfer`` (:mod:`nlp.transfer`) or ``baseline-<version>`` (the
model in the loop, #239). The labeller accepts, fixes or deletes them.

    uv run python rocktalk/nlp/ls_tasks.py config --out rocktalk/nlp/label_config.xml
    uv run python rocktalk/nlp/ls_tasks.py config-check --project-id 1
    uv run python rocktalk/nlp/ls_tasks.py build --limit 2000 --seed 1 --out review/ls_tasks.json --report
    uv run python rocktalk/nlp/ls_tasks.py report review/ls_tasks.json --examples 10
    uv run python rocktalk/nlp/ls_tasks.py show "Gravel and sand, as much as 5 m thick."

The labelling order (:mod:`nlp.order`, docs/nlp/labelling_plan.md):

    uv run python rocktalk/nlp/ls_tasks.py plan --out review/ls_plan.json [--export ls_export.json]
    uv run python rocktalk/nlp/ls_tasks.py batch --plan review/ls_plan.json --export ls_export.json \
        --out review/ls_batches/batch_03.json [--model-predictions review/ls_queue_scored.json]
    uv run python rocktalk/nlp/ls_tasks.py import --project-id 1 --batch review/ls_batches/batch_03.json
    uv run python rocktalk/nlp/ls_tasks.py pending --plan review/ls_plan.json --export ls_export.json \
        --out review/ls_queue.json   # then: ls_model.py predict <model> review/ls_queue.json
    uv run python rocktalk/nlp/ls_tasks.py export --project-id 1 --out ls_export.json
    uv run python rocktalk/nlp/ls_tasks.py checks --export ls_export.json --out review/ls_checks.json
    uv run python rocktalk/nlp/ls_tasks.py progress --plan review/ls_plan.json --export ls_export.json \
        --batches review/ls_batches/*.json
    uv run python rocktalk/nlp/ls_tasks.py score --export ls_export.json   # #235: vs the gold tier

``build`` and ``plan`` only read the database, in a read-only transaction.
``batch``, ``checks`` and ``progress`` read files only; ``checks --post``
creates Label Studio views, and ``export`` downloads every task from Label
Studio (docs/nlp/labelstudio.md).

Use terms (#233, ``nlp.terms``): tasks are the private dataset's, so by
default they hold every class. Each task says whether its text may go in a
public release (``public``: any of its copies comes from a source that
allows it). ``--release public`` keeps only those copies; ``--terms`` keeps
only some classes.

Not done yet (#234): line-break hyphen joining and the other text cleaning,
and splits. Task text is the description with whitespace runs collapsed, and
every offset points into it. Near-duplicate clusters are :mod:`nlp.near_dup`'s
until #234's corpus has them.
"""

from __future__ import annotations

import argparse
import collections
import csv
import hashlib
import json
import random
import re
import sys
import time
from pathlib import Path

if __package__ in (
    None,
    "",
):  # run as rocktalk/nlp/ls_tasks.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connect
from nlp import labelstudio as LS
from nlp import ls_export as X
from nlp import order as O
from nlp import rules as R
from nlp import terms as T
from nlp import transfer

MODEL_VERSION = R.VERSION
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
TEMPLATE = re.compile(r"\[MSU:")

# #220's text variants: the members of one unit group whose texts match its
# anchor's. Their texts join one near-duplicate cluster.
GROUPS_SQL = """
SELECT g.group_id, g.text_variant, m.id::text AS id
  FROM unit_group_member g
  JOIN map_unit m ON m.dataset_id = g.dataset_id AND m.unit_code_norm = g.unit_code_norm
"""

UNITS_SQL = f"""
SELECT m.id::text AS id, m.unit_code_raw, m.name, m.age_text, m.description,
       m.description_source, m.geomaterial_std, m.geomaterial_method, m.geomaterial_score,
       m.schema_family, m.geomaterial AS geomaterial_raw,
       d.publisher, d.title, d.source_url, coalesce(t.terms_class, 'unclassified') AS terms_class,
       {T.PUBLIC_SQL} AS public,
       d.bbox_minx, d.bbox_miny, d.bbox_maxx, d.bbox_maxy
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
    return hashlib.md5(re.sub(r"\s+", " ", text.lower()).strip().encode()).hexdigest()[
        :16
    ]


def _swapped(name: str | None) -> bool:
    """A name that is only an age in parentheses, as the PDF extractor sometimes leaves it."""
    from harmonize.age import parse_age

    n = (name or "").strip()
    return bool(re.fullmatch(r"\([^()]{3,40}\)", n)) and parse_age(n) is not None


def _geomaterial(rows: list[dict]) -> str | None:
    for r in rows:
        if r["geomaterial_method"] == "source" and r["geomaterial_std"]:
            return r["geomaterial_std"]
    best = max(
        (
            r
            for r in rows
            if r["geomaterial_std"] and (r["geomaterial_score"] or 0) >= 0.7
        ),
        key=lambda r: r["geomaterial_score"],
        default=None,
    )
    return best["geomaterial_std"] if best else None


def _genesis(rows: list[dict]) -> str | None:
    """UGS ``Genesis``: the part after "; " in its ``Composition; Genesis`` field."""
    for r in rows:
        raw = r.get("geomaterial_raw") or ""
        if r.get("schema_family") == "ugs" and ";" in raw:
            return raw.split(";", 1)[1].strip() or None
    return None


def task_data(rows: list[dict]) -> dict:
    """A task's data (no predictions) from the map_unit rows sharing one text."""
    # The representative's source and terms are shown, so a public copy
    # comes first when there is one.
    rows = sorted(
        rows,
        key=lambda r: (
            not r.get("public"),
            SOURCE_ORDER.index(r["description_source"])
            if r["description_source"] in SOURCE_ORDER
            else 99,
        ),
    )
    rep = rows[0]
    text = clean(rep["description"])
    header = " — ".join(x for x in (rep["unit_code_raw"], rep["name"]) if x)
    if rep["age_text"]:
        header += f" ({rep['age_text']})"
    context = " · ".join(
        x
        for x in (
            rep["publisher"],
            rep["title"],
            rep["source_url"],
            f"source: {rep['description_source']}",
            f"{len(rows)} units share this text" if len(rows) > 1 else None,
        )
        if x
    )
    return {
        "text": text,
        "header": header or "(no code or name)",
        "context": context,
        "text_id": text_key(rep["description"]),
        "unit_ids": [r["id"] for r in rows],
        "unit_code": rep["unit_code_raw"],
        "name": rep["name"],
        "age_text": rep["age_text"],
        "publisher": rep["publisher"],
        "description_source": rep["description_source"],
        "terms_class": rep["terms_class"],
        "public": bool(rep.get("public")),
        "length": len(text),
        "length_bucket": O.length_bucket(len(text)),
        "region": O.region(
            rep.get("bbox_minx"),
            rep.get("bbox_miny"),
            rep.get("bbox_maxx"),
            rep.get("bbox_maxy"),
        ),
        "source_geomaterial": next(
            (
                r["geomaterial_std"]
                for r in rows
                if r["geomaterial_method"] == "source" and r["geomaterial_std"]
            ),
            None,
        ),
        "source_genesis": _genesis(rows),
        "geomaterial_prefill": _geomaterial(rows),
        "flags_prefill": ["fields swapped"] if _swapped(rep["name"]) else [],
    }


def rules_prediction(data: dict, sugg: R.Suggestions | None = None) -> dict:
    return LS.prediction(
        sugg or R.suggest(data["text"]),
        MODEL_VERSION,
        data.get("geomaterial_prefill"),
        data.get("flags_prefill"),
    )


def make_task(rows: list[dict]) -> dict:
    data = task_data(rows)
    return {"data": data, "predictions": [rules_prediction(data)]}


def load_units(
    terms: set[str] | None, release: str = T.DEFAULT_RELEASE, with_groups: bool = False
):
    """text_id -> the map_unit rows sharing that text, those ``release`` may
    carry (#233); with ``with_groups``, also #220's text variants as lists of
    map_unit ids (one snapshot)."""
    from dotenv import find_dotenv, load_dotenv
    from sqlalchemy import text as sql

    load_dotenv(find_dotenv(usecwd=True))
    engine = connect.engine()
    groups: dict[str, list[dict]] = collections.defaultdict(list)
    unit_groups: dict[tuple[int, int], list[str]] = collections.defaultdict(list)
    with engine.connect() as conn:
        conn.execute(sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        for r in conn.execute(sql(UNITS_SQL)).mappings():
            if TEMPLATE.search(r["description"]) or (
                terms and r["terms_class"] not in terms
            ):
                continue
            if not T.in_release(release, r["public"]):
                continue
            groups[text_key(r["description"])].append(dict(r))
        if with_groups:
            for gid, variant, uid in conn.execute(sql(GROUPS_SQL)):
                unit_groups[(gid, variant)].append(uid)
    return (groups, list(unit_groups.values())) if with_groups else groups


def plan_tasks(
    groups: dict[str, list[dict]], unit_groups: list[list[str]]
) -> list[dict]:
    """Every distinct text as a task (data only), with its near-duplicate cluster
    (:mod:`nlp.near_dup`; #220's text variants are candidates) and whether its
    rule suggestions mention a thickness or hazard."""
    from nlp import near_dup

    tasks = [{"data": task_data(groups[k])} for k in sorted(groups)]
    by_unit = {u: t["data"]["text_id"] for t in tasks for u in t["data"]["unit_ids"]}
    texts = {t["data"]["text_id"]: t["data"]["text"] for t in tasks}
    linked = [{by_unit[u] for u in g if u in by_unit} for g in unit_groups]
    cluster, edges = near_dup.clusters(
        texts, candidates=[g for g in linked if len(g) > 1]
    )
    size = collections.Counter(cluster.values())
    for t in tasks:
        d = t["data"]
        labels = {sp.label for sp in R.suggest(d["text"]).spans}
        d.update(
            cluster_id=cluster[d["text_id"]],
            cluster_size=size[cluster[d["text_id"]]],
            near_duplicates=len(edges[d["text_id"]]),
            hint=sorted(labels & {"THICKNESS", "HAZARD"}),
        )
    return tasks


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _spans(task: dict) -> list[dict]:
    return [
        r for r in task["predictions"][0]["result"] if r.get("from_name") == "label"
    ]


def report(tasks: list[dict], examples: int = 0, seed: int = 0, out=sys.stdout) -> None:
    n = len(tasks)
    per_label = collections.Counter()
    tasks_with = collections.Counter()
    choice_counts: dict[str, collections.Counter] = collections.defaultdict(
        collections.Counter
    )
    for t in tasks:
        res = t["predictions"][0]["result"]
        labels = [r["value"]["labels"][0] for r in res if r.get("from_name") == "label"]
        per_label.update(labels)
        tasks_with.update(set(labels))
        for r in res:
            if r.get("type") == "choices" and r.get("from_name") not in ("flags",):
                for v in r["value"]["choices"]:
                    choice_counts[r["from_name"]][v] += 1
    rels = sum(
        1
        for t in tasks
        for r in t["predictions"][0]["result"]
        if r.get("type") == "relation"
    )
    geo = sum(
        1
        for t in tasks
        for r in t["predictions"][0]["result"]
        if r.get("from_name") == "geomaterial"
    )
    print(
        f"{n} tasks, {sum(per_label.values())} suggested spans "
        f"({sum(per_label.values()) / max(n, 1):.1f} per task), {rels} relations, "
        f"GeoMaterial pre-filled on {geo} ({geo / max(n, 1):.0%})",
        file=out,
    )
    print(f"{'label':<14}{'tasks with':>12}{'spans':>8}", file=out)
    for lab in R.LABELS:
        print(
            f"{lab:<14}{tasks_with[lab] / max(n, 1):>11.0%} {per_label[lab]:>7}",
            file=out,
        )
    for name, c in choice_counts.items():
        print(
            f"{name}: " + ", ".join(f"{k} {v}" for k, v in c.most_common(12)), file=out
        )
    rng = random.Random(seed)
    for t in rng.sample(tasks, min(examples, n)):
        text = t["data"]["text"]
        marks = sorted(
            (
                (r["value"]["start"], r["value"]["end"], r["value"]["labels"][0])
                for r in _spans(t)
            ),
            key=lambda x: (x[0], -x[1]),
        )
        pieces, pos = [], 0
        for s, e, lab in marks:
            if s < pos:  # nested or overlapping: show it after the text
                continue
            pieces += [text[pos:s], f"⟦{lab}: {text[s:e]}⟧"]
            pos = e
        pieces.append(text[pos:])
        print(
            f"\n--- {t['data']['header']} [{t['data']['description_source']}, "
            f"{t['data']['publisher']}]\n{''.join(pieces)}",
            file=out,
        )


# ---------------------------------------------------------------------------
# Batches
# ---------------------------------------------------------------------------


def load_model_predictions(path: Path) -> dict[str, dict]:
    """The model in the loop's suggestions (#239), text_id -> ``{"model_version",
    "result", "uncertainty"}``.

    Reads the tasks file ``ls_model.py predict`` writes (its ``baseline-*``
    prediction, and ``data.model_uncertainty`` or 1 - the prediction's score),
    or JSON lines of ``{"text_id", "model_version", "result", "uncertainty"}``.
    """
    out = {}
    if path.suffix == ".jsonl":
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    p = json.loads(line)
                    out[p["text_id"]] = p
        return out
    for t in X.load_tasks(path):
        preds = [
            p
            for p in t.get("predictions") or []
            if str(p.get("model_version", "")).startswith("baseline-")
        ]
        if not preds:
            continue
        p, d = preds[-1], t["data"]
        unc = d.get("model_uncertainty")
        if unc is None:
            unc = 1 - float(p.get("score") or 0)
        out[d["text_id"]] = {
            "model_version": p["model_version"],
            "result": p["result"],
            "uncertainty": float(unc),
        }
    return out


def _sibling_sources(
    exported: list[dict],
) -> dict[str, list[tuple[str, str, X.Labels]]]:
    """cluster_id -> (text_id, text, final labels) of its labelled texts."""
    out: dict[str, list] = collections.defaultdict(list)
    for task, ann in X.labelled(exported):
        d = task["data"]
        if not d.get("relabel_of") and d.get("cluster_id"):
            out[d["cluster_id"]].append(
                (d["text_id"], d["text"], X.parse_result(ann.get("result") or []))
            )
    return out


def assemble_batch(
    tier: str,
    batch: list[dict],
    relabel: list[dict],
    exported: list[dict],
    name: str,
    model: dict[str, dict] | None = None,
    seed: int = 1,
) -> tuple[list[dict], str | None, collections.Counter]:
    """Import-ready tasks for one batch, the pre-annotator they carry, and counts."""
    stats: collections.Counter = collections.Counter()
    version = None
    if tier in ("core", "queue"):
        version = (
            next(iter(model.values()))["model_version"] if model else MODEL_VERSION
        )
    elif tier == "sibling":
        version = transfer.MODEL_VERSION
    sources = _sibling_sources(exported) if tier == "sibling" else {}
    out = []
    for t in batch:
        d = {
            k: v
            for k, v in t["data"].items()
            if k not in ("batch", "preannotator", "relabel_of")
        }
        d.update(batch=name, preannotator=version or "none")
        task: dict = {"data": d}
        if tier in ("core", "queue"):
            if model:
                p = model[d["text_id"]]
                d["model_uncertainty"] = round(float(p.get("uncertainty", 0)), 4)
                task["predictions"] = [
                    {
                        "model_version": p["model_version"],
                        "result": p["result"],
                        "score": round(1 - float(p.get("uncertainty", 0)), 4),
                    }
                ]
            else:
                task["predictions"] = [rules_prediction(d)]
        elif tier == "sibling":
            cands = sources.get(d["cluster_id"], [])
            best = transfer.best_source(d["text"], [(k, text) for k, text, _ in cands])
            if best and best[1] >= transfer.MIN_SIM:
                key, sim = best
                _, src_text, src_labels = next(c for c in cands if c[0] == key)
                tr = transfer.transfer(src_text, src_labels, d["text"])
                d.update(transfer_from=key, transfer_similarity=round(sim, 3))
                task["predictions"] = [
                    {
                        "model_version": transfer.MODEL_VERSION,
                        "score": round(tr.share_kept, 3),
                        "result": X.to_result(tr.labels),
                    }
                ]
                stats["spans transferred"] += tr.kept
                stats["spans dropped"] += tr.dropped
            else:
                # A poorly matching transfer mostly wastes the delete key and
                # can pull the label: import blind instead.
                d["preannotator"] = "none"
                stats["sibling blind"] += 1
        stats[tier] += 1
        out.append(task)
    rng = random.Random(seed)
    for t in relabel:
        d = {
            k: v
            for k, v in t["data"].items()
            if k
            not in ("batch", "preannotator", "transfer_from", "transfer_similarity")
        }
        d.update(
            tier="relabel", relabel_of=d["text_id"], batch=name, preannotator="none"
        )
        out.insert(rng.randint(0, len(out)), {"data": d})
        stats["relabel"] += 1
    return out, version, stats


def batch_name(exported: list[dict], tier: str) -> str:
    n = len({t["data"].get("batch") for t in exported if t["data"].get("batch")})
    return f"{n + 1:02d}-{tier}"


def _gold_text_ids(path: Path, tasks: list[dict]) -> list[str]:
    """text_ids of the units in a CSV with a ``map_unit_id`` column (#12's sample)."""
    by_unit = {u: t["data"]["text_id"] for t in tasks for u in t["data"]["unit_ids"]}
    with open(path, newline="", encoding="utf-8") as fh:
        ids = [by_unit.get(r["map_unit_id"]) for r in csv.DictReader(fh)]
    return list(dict.fromkeys(i for i in ids if i))


def ls_headers(url: str, key: str) -> dict[str, str]:
    """Auth headers for Label Studio's API. A Personal Access Token (a JWT; the
    default since legacy tokens are off per organization in 1.23) is exchanged
    for an access token; a legacy token is sent as is."""
    import requests

    if key.count(".") == 2:
        r = requests.post(
            f"{url}/api/token/refresh/", json={"refresh": key}, timeout=30
        )
        r.raise_for_status()
        return {"Authorization": f"Bearer {r.json()['access']}"}
    return {"Authorization": f"Token {key}"}


def ls_api() -> tuple[str, dict[str, str]]:
    """Label Studio's URL and auth headers, from LABEL_STUDIO_URL and
    LABEL_STUDIO_API_KEY (the environment or .env). The access token a
    personal access token gives lasts minutes: call again per long job."""
    url, key = connect.require_env("LABEL_STUDIO_URL", "LABEL_STUDIO_API_KEY")
    url = url.rstrip("/")
    return url, ls_headers(url, key)


def ls_projects() -> list[dict]:
    """Every project the token's user can see."""
    import requests

    url, headers = ls_api()
    out: list[dict] = []
    page: str | None = f"{url}/api/projects?page_size=100"
    while page:
        r = requests.get(page, headers=headers, timeout=30)
        r.raise_for_status()
        body = r.json()
        if isinstance(body, list):
            return body
        out += body["results"]
        page = body.get("next")
    return out


def download_export(project_id: int, out: Path) -> int:
    """Write a project's JSON export to ``out``: every task, labelled or not
    (``download_all_tasks``), as ``plan --export`` and ``batch --export``
    want it. Returns its size in bytes. Written to ``out.part`` first, and
    refused if it doesn't end like a JSON list (a cut-off download)."""
    import requests

    url, headers = ls_api()
    part = out.with_name(out.name + ".part")
    with requests.get(
        f"{url}/api/projects/{project_id}/export",
        params={"exportType": "JSON", "download_all_tasks": "true"},
        headers=headers,
        stream=True,
        timeout=(30, 900),
    ) as r:
        r.raise_for_status()
        with open(part, "wb") as fh:
            for chunk in r.iter_content(1 << 20):
                fh.write(chunk)
    with open(part, "rb") as fh:
        head = fh.read(64).lstrip()
        fh.seek(max(0, part.stat().st_size - 64))
        tail = fh.read().rstrip()
    if not (head.startswith(b"[") and tail.endswith(b"]")):
        part.unlink()
        raise SystemExit(f"project {project_id}: the export isn't a whole JSON list")
    part.replace(out)
    return out.stat().st_size


def cmd_export(args) -> None:
    if args.project_id is not None:
        targets = [(args.project_id, args.out)]
    else:
        targets = [
            (p["id"], args.out / f"project-{p['id']}.json") for p in ls_projects()
        ]
        if not targets:
            print("no Label Studio projects to export")
    for project_id, path in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        size = download_export(project_id, path)
        tasks = X.load_tasks(path)
        annotated = len(X.labelled(tasks))
        print(
            f"project {project_id}: {size / 1e6:.1f} MB -> {path}, "
            f"{len(tasks)} tasks, {annotated} labelled"
        )


def _dup_views(
    url: str, headers: dict[str, str], project_id: int, titles: set[str]
) -> int:
    """Delete the project's Data Manager views titled like the payloads about
    to be posted, so re-running ``checks`` replaces them instead of piling up
    one more view per check per run. Returns how many were deleted."""
    import requests

    removed = 0
    page: str | None = f"{url}/api/dm/views?project={project_id}"
    while page:
        r = requests.get(page, headers=headers, timeout=30)
        r.raise_for_status()
        body = r.json()
        items = body if isinstance(body, list) else body.get("results") or []
        for v in items:
            if (v.get("data") or {}).get("title") in titles:
                requests.delete(
                    f"{url}/api/dm/views/{v['id']}", headers=headers, timeout=30
                ).raise_for_status()
                removed += 1
        page = None if isinstance(body, list) else body.get("next")
    return removed


def _post_views(payloads: list[dict]) -> None:
    import requests

    url, headers = ls_api()
    titles = {p["data"]["title"] for p in payloads}
    for project_id in sorted({p["project"] for p in payloads}):
        replaced = _dup_views(url, headers, project_id, titles)
        if replaced:
            print(f"project {project_id}: replaced {replaced} earlier check view(s)")
    for p in payloads:
        r = requests.post(f"{url}/api/dm/views", json=p, headers=headers, timeout=30)
        r.raise_for_status()
        print(
            f"view {r.json()['id']}: {p['data']['title']} ({len(p['data']['filters']['items'])} tasks)"
        )


def batch_version(tasks: list[dict]) -> str | None:
    """The one ``model_version`` a batch's predictions carry, or None when
    none do (gold, relabels). A batch holds one pre-annotator only."""
    versions = {
        p.get("model_version")
        for t in tasks
        for p in (t.get("predictions") or [])
        if isinstance(p, dict)
    }
    if len(versions) > 1:
        raise SystemExit(f"the batch holds several pre-annotators: {sorted(versions)}")
    return versions.pop() if versions else None


def cmd_import(args) -> None:
    """Upload a batch file into Label Studio and set the project's
    pre-annotator to the one its predictions carry, the two manual steps of
    docs/nlp/labelstudio.md's daily use in one command."""
    import requests

    tasks = X.load_tasks(args.batch)
    if not tasks:
        raise SystemExit(f"{args.batch}: no tasks to import")
    version = batch_version(tasks)
    if args.dry_run:
        print(f"{len(tasks)} tasks, pre-annotator {version or 'none'} (dry run)")
        return
    url, headers = ls_api()
    with open(args.batch, "rb") as fh:
        r = requests.post(
            f"{url}/api/projects/{args.project_id}/import",
            headers=headers,
            files={"file": (args.batch.name, fh, "application/json")},
            timeout=(30, 900),
        )
    r.raise_for_status()
    body = r.json()
    count = (
        len(body)
        if isinstance(body, list)
        else body.get("task_count") or len(body.get("task_ids") or [])
    )
    if count != len(tasks):
        raise SystemExit(
            f"Label Studio took {count} of the {len(tasks)} tasks in {args.batch}; "
            "check the Data Manager before labelling"
        )
    if version:
        requests.patch(
            f"{url}/api/projects/{args.project_id}",
            json={"model_version": version},
            headers=headers,
            timeout=30,
        ).raise_for_status()
        print(
            f"imported {count} tasks into project {args.project_id}; "
            f"pre-annotator set to {version!r}"
        )
    else:
        print(
            f"imported {count} tasks into project {args.project_id}; "
            "no suggestions (labelled blind)"
        )


def config_differs(generated: str, pasted: str) -> str | None:
    """None when both XMLs mean the same tree, else the first difference."""
    import xml.etree.ElementTree as ET

    try:
        a = ET.canonicalize(xml_data=generated, strip_text=True)
        b = ET.canonicalize(xml_data=pasted, strip_text=True)
    except ET.ParseError as e:
        return f"XML doesn't parse: {e}"
    if a == b:
        return None
    alines, blines = a.splitlines(), b.splitlines()
    for i, (x, y) in enumerate(zip(alines, blines), start=1):
        if x != y:
            return f"line {i}: {x.strip()!r} != {y.strip()!r}"
    return f"one has {len(alines)} lines, the other {len(blines)}"


def cmd_config_check(args) -> None:
    """The project's pasted labelling config against today's generated one,
    so a vocabulary change that wasn't re-pasted is caught, not discovered
    after labels are made (ls_checks' environment_outside_vocabulary)."""
    import requests

    url, headers = ls_api()
    r = requests.get(
        f"{url}/api/projects/{args.project_id}", headers=headers, timeout=30
    )
    r.raise_for_status()
    pasted = r.json().get("label_config") or ""
    diff = config_differs(LS.label_config(), pasted)
    if diff is None:
        print(f"project {args.project_id}: the config matches the generated one")
    else:
        raise SystemExit(
            f"project {args.project_id}: the config is not the generated one "
            f"({diff}). Re-run `ls_tasks.py config` and paste it again "
            "(docs/nlp/labelstudio.md)."
        )


def _as_labelled(task: dict, result: list[dict]) -> LS.Labelled:
    """The task's data under a (prediction's) ``result``, as ``nlp.score`` reads it."""
    d = task["data"]
    spans, rels, geo, flags = LS.parse_result(d["text"], result)
    return LS.Labelled(str(d.get("text_id")), d["text"], spans, rels, d, geo, flags)


def cmd_score(args) -> None:
    """Score a pre-annotator's spans and choices against the labelled gold
    tier (#235): the current rules, or a model's predictions (--model-
    predictions, ``ls_model.py predict``'s output). ``nlp.score`` does the
    scoring; this pairs and prints it."""
    from nlp.score import as_dict, score, table

    exported = X.load_tasks(args.export)
    gold_tasks = [
        t
        for t, _ in X.labelled(exported)
        if t["data"].get("tier") == "gold" and not t["data"].get("relabel_of")
    ]
    if not gold_tasks:
        raise SystemExit("no labelled gold-tier tasks in the export")
    if args.model_predictions:
        preds = load_model_predictions(args.model_predictions)
        version = next(iter(preds.values()))["model_version"]
    else:
        preds = None
        version = f"rules now ({MODEL_VERSION})"
    pairs, missing = [], 0
    for t in gold_tasks:
        g = LS.labelled(t)
        if g is None:
            continue
        if preds is not None:
            p = preds.get(t["data"]["text_id"])
            if p is None:
                missing += 1
                continue
            lab = _as_labelled(t, p["result"])
        else:
            lab = _as_labelled(t, rules_prediction(t["data"])["result"])
        pairs.append((g, lab))
    result = score((g for g, _ in pairs), (p for _, p in pairs), (args.by,))
    print(table(result, f"{version} vs gold"))
    if missing:
        print(f"{missing} gold texts the prediction file doesn't cover, left out")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(as_dict(result), indent=1), encoding="utf-8")
        print(f"-> {args.out}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("config", help="write the Label Studio labelling config")
    p.add_argument("--out", type=Path, default=None)
    p = sub.add_parser(
        "build", help="tasks with rule pre-annotations, from the database (read-only)"
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--limit", type=int, default=None, help="random sample of distinct texts"
    )
    p.add_argument("--seed", type=int, default=1)
    p.add_argument(
        "--terms",
        default=None,
        help="comma-separated terms classes to keep, e.g. public_domain,attribution",
    )
    p.add_argument(
        "--release",
        choices=T.RELEASES,
        default=T.DEFAULT_RELEASE,
        help="private (default): every class; public: only text a public release "
        "may carry (#233)",
    )
    p.add_argument("--report", action="store_true")
    p.add_argument("--examples", type=int, default=0)
    p = sub.add_parser("report", help="coverage of the suggestions in a tasks file")
    p.add_argument("tasks", type=Path)
    p.add_argument("--examples", type=int, default=5)
    p.add_argument("--seed", type=int, default=0)
    p = sub.add_parser("show", help="suggestions for one text")
    p.add_argument("text")
    p = sub.add_parser(
        "plan",
        help="every text with its cluster, tier and priority (database, read-only)",
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--export",
        type=Path,
        help="Label Studio export: imported texts keep their tier",
    )
    p.add_argument(
        "--gold-units",
        type=Path,
        help="CSV with map_unit_id: their texts go into gold first",
    )
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--gold", type=int, default=O.GOLD_N)
    p.add_argument("--core", type=int, default=O.CORE_N)
    p.add_argument(
        "--terms", default=None, help="comma-separated terms classes to keep"
    )
    p.add_argument(
        "--nonpublic-in-order",
        action="store_true",
        help="don't move texts a public release can't carry to the end of the queue",
    )
    p = sub.add_parser("batch", help="the next batch to import, with its suggestions")
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument(
        "--export",
        type=Path,
        help="Label Studio JSON export (all tasks); none: nothing imported yet",
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("-n", type=int, default=O.BATCH_N)
    p.add_argument("--seed", type=int, default=None, help="default: the batch number")
    p.add_argument("--tier", choices=O.TIERS, help="take the batch from this tier")
    p.add_argument(
        "--model-predictions",
        type=Path,
        help="the model in the loop's output (#239): ls_model.py predict's tasks file, "
        "or JSONL; its suggestions and uncertainty",
    )
    p.add_argument("--nonpublic-in-order", action="store_true")
    p = sub.add_parser(
        "pending",
        help=f"a tier's texts not imported yet, with {MODEL_VERSION} suggestions "
        "(for the model in the loop to score)",
    )
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--export", type=Path)
    p.add_argument("--tier", choices=O.TIERS, default="queue")
    p.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("checks", help="label checks on a Label Studio export")
    p.add_argument("--export", type=Path, required=True)
    p.add_argument("--out", type=Path, help="write the findings as JSON")
    p.add_argument(
        "--project-id", type=int, help="Label Studio project, for --views / --post"
    )
    p.add_argument(
        "--views", type=Path, help="write one Data Manager view per check (JSON)"
    )
    p.add_argument(
        "--post",
        action="store_true",
        help="create the views (LABEL_STUDIO_URL; LABEL_STUDIO_API_KEY, a personal "
        "access token or a legacy token)",
    )
    p.add_argument("--batch", help="only tasks of this batch (data.batch)")
    p = sub.add_parser(
        "progress", help="pace, acceptance per pre-annotator, checks, hours left"
    )
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--export", type=Path, required=True)
    p.add_argument(
        "--batches",
        type=Path,
        nargs="*",
        default=[],
        help="batch files imported (the suggestions shown, if the export holds only ids)",
    )
    p = sub.add_parser(
        "export",
        help="download Label Studio's JSON export, every task (LABEL_STUDIO_URL, "
        "LABEL_STUDIO_API_KEY)",
    )
    p.add_argument(
        "--project-id",
        type=int,
        help="this project, written to --out; default: every project, as "
        "--out/project-<id>.json",
    )
    p.add_argument("--out", type=Path, required=True)
    p = sub.add_parser(
        "import",
        help="upload a batch into Label Studio and set its pre-annotator "
        "(the two manual steps of daily use in one command)",
    )
    p.add_argument("--batch", type=Path, required=True, help="the batch file")
    p.add_argument("--project-id", type=int, required=True)
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="print the task count and pre-annotator, and touch nothing",
    )
    p = sub.add_parser(
        "config-check",
        help="compare a project's pasted labelling config with the generated one",
    )
    p.add_argument("--project-id", type=int, required=True)
    p = sub.add_parser(
        "score",
        help="span and choice scores against the labelled gold tier (#235)",
    )
    p.add_argument("--export", type=Path, required=True)
    p.add_argument(
        "--model-predictions",
        type=Path,
        help="the model to score (ls_model.py predict's output); "
        "default: the current rules, computed now over the gold texts",
    )
    p.add_argument(
        "--by",
        default="description_source",
        help="score again per value of this task field",
    )
    p.add_argument("--out", type=Path, help="write score.as_dict JSON")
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
        print(
            f"{len(tasks)} tasks from {sum(len(g) for g in groups.values())} units "
            f"({len(groups)} distinct texts; {sum(t['data']['public'] for t in tasks)} "
            f"public) -> {args.out}"
        )
        if args.report or args.examples:
            report(tasks, args.examples, args.seed)
    elif args.cmd == "report":
        report(
            json.loads(args.tasks.read_text(encoding="utf-8")), args.examples, args.seed
        )
    elif args.cmd == "show":
        text = clean(args.text)
        sugg = R.suggest(text)
        for i, sp in enumerate(sugg.spans):
            print(
                f"{i:>3} {sp.label:<14}{sp.start:>5}-{sp.end:<5} {sp.text!r} {sp.choices or ''} [{sp.rule}]"
            )
        for a, b in sugg.relations:
            print(f"    {a} applies_to {b}")
    elif args.cmd == "plan":
        cmd_plan(args)
    elif args.cmd == "batch":
        cmd_batch(args)
    elif args.cmd == "pending":
        imported = (
            {t["data"]["text_id"] for t in X.load_tasks(args.export)}
            if args.export
            else set()
        )
        tasks = [
            {"data": t["data"], "predictions": [rules_prediction(t["data"])]}
            for t in X.load_tasks(args.plan)
            if t["data"]["tier"] == args.tier and t["data"]["text_id"] not in imported
        ]
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(tasks, ensure_ascii=False), encoding="utf-8")
        print(f"{len(tasks)} {args.tier} tasks not imported -> {args.out}")
    elif args.cmd == "checks":
        cmd_checks(args)
    elif args.cmd == "export":
        import requests

        try:
            cmd_export(args)
        except requests.RequestException as e:
            raise SystemExit(f"export: {e}") from None
    elif args.cmd == "import":
        import requests

        try:
            cmd_import(args)
        except requests.RequestException as e:
            raise SystemExit(f"import: {e}") from None
    elif args.cmd == "config-check":
        import requests

        try:
            cmd_config_check(args)
        except requests.RequestException as e:
            raise SystemExit(f"config-check: {e}") from None
    elif args.cmd == "score":
        cmd_score(args)
    elif args.cmd == "progress":
        from nlp import ls_progress

        plan = X.load_tasks(args.plan)
        p = ls_progress.progress(
            plan, X.load_tasks(args.export), X.imported_predictions(args.batches)
        )
        print(ls_progress.format_report(p))
    return 0


def cmd_plan(args) -> None:
    t0 = time.time()
    terms = set(args.terms.split(",")) if args.terms else None
    groups, unit_groups = load_units(terms, with_groups=True)
    tasks = plan_tasks(groups, unit_groups)
    fixed = {}
    if args.export:
        for t in X.load_tasks(args.export):
            d = t["data"]
            if not d.get("relabel_of") and d.get("tier"):
                fixed[d["text_id"]] = d["tier"]
    gold_ids = _gold_text_ids(args.gold_units, tasks) if args.gold_units else []
    tiers = O.assign(
        tasks,
        seed=args.seed,
        n_gold=args.gold,
        n_core=args.core,
        fixed=fixed,
        gold_ids=gold_ids,
        public_first=not args.nonpublic_in_order,
    )
    tasks.sort(key=lambda t: t["data"]["priority"])
    clusters = collections.Counter(t["data"]["cluster_id"] for t in tasks)
    meta = {
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "seed": args.seed,
        "texts": len(tasks),
        "units": sum(len(g) for g in groups.values()),
        "clusters": len(clusters),
        "multi_text_clusters": sum(1 for v in clusters.values() if v > 1),
        "tiers": dict(tiers),
        "fixed_from_export": len(fixed),
        "gold_units_given": len(gold_ids),
        "terms": sorted(terms) if terms else None,
        "public_texts": sum(t["data"]["public"] for t in tasks),
        "public_first": not args.nonpublic_in_order,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps({"meta": meta, "tasks": tasks}, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(meta, indent=1))
    print(f"-> {args.out} in {time.time() - t0:.0f} s")


def cmd_batch(args) -> None:
    plan = X.load_tasks(args.plan)
    if plan and not args.nonpublic_in_order and "public" not in plan[0]["data"]:
        print(
            f"warning: {args.plan} predates the tasks' public flag (#259): the queue falls back "
            "to the terms class. Run `ls_tasks.py plan` again (with --export) to fix the order.",
            file=sys.stderr,
        )
    exported = X.load_tasks(args.export) if args.export else []
    model = (
        load_model_predictions(args.model_predictions)
        if args.model_predictions
        else None
    )
    seed = (
        args.seed
        if args.seed is not None
        else len({t["data"].get("batch") for t in exported}) + 1
    )
    tier, batch, relabel = O.next_batch(
        plan,
        exported,
        n=args.n,
        seed=seed,
        uncertainty={
            k: float(p.get("uncertainty", 0)) for k, p in (model or {}).items()
        },
        only=set(model) if model else None,
        tier=args.tier,
        public_first=not args.nonpublic_in_order,
    )
    if not batch:
        print(f"nothing to import ({tier})")
        return
    name = batch_name(exported, tier)
    tasks, version, stats = assemble_batch(
        tier,
        batch,
        relabel,
        exported,
        name,
        model if tier in ("core", "queue") else None,
        seed,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(tasks, ensure_ascii=False), encoding="utf-8")
    print(f"batch {name}: {len(tasks)} tasks -> {args.out}")
    print("  " + ", ".join(f"{k} {v}" for k, v in stats.items()))
    if version:
        print(
            f"  suggestions: {version}. Import, then set the project's predictions to "
            f"model version {version!r} (Settings > Annotation > Prelabeling)."
        )
    else:
        print("  no suggestions: labelled blind.")


def cmd_checks(args) -> None:
    from nlp import ls_checks as C

    exported = X.load_tasks(args.export)
    pairs = [
        (t, a)
        for t, a in X.labelled(exported)
        if not args.batch or t["data"].get("batch") == args.batch
    ]
    findings = C.run_checks(pairs)
    print(f"{len(pairs)} labelled tasks")
    for check, s in C.summary(findings, len(pairs)).items():
        print(f"  {check:<32}{s['tasks']:>6}  {s['rate']:.1%}")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps([f.__dict__ for f in findings], ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
    if args.views or args.post:
        if args.project_id is None:
            raise SystemExit("--views and --post need --project-id")
        payloads = C.view_payloads(
            findings,
            args.project_id,
            prefix=f"check {args.batch}" if args.batch else "check",
        )
        if args.views:
            args.views.write_text(json.dumps(payloads, indent=1), encoding="utf-8")
        if args.post:
            _post_views(payloads)


if __name__ == "__main__":
    sys.exit(main())
