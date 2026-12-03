"""Harmonise map_unit lithology (GeMS GeoMaterial) and age (ICS, Ma) - issue #12.

Fills the columns added by migrations/014_harmonize_map_unit.sql. See
rocktalk/harmonize/ for the vocabularies and rules.

Run:
    uv run python rocktalk/units/harmonize_units.py run                    # rules only, new rows
    uv run python rocktalk/units/harmonize_units.py run --redo             # every row (not 'manual')
    uv run python rocktalk/units/harmonize_units.py run --dataset-id <uuid>
    uv run python rocktalk/units/harmonize_units.py run --llm              # + Claude for low-confidence units
    uv run python rocktalk/units/harmonize_units.py run --llm --llm-backend claude-code  # via `claude -p`
    uv run python rocktalk/units/harmonize_units.py report                 # coverage and acceptance numbers
    uv run python rocktalk/units/harmonize_units.py apply-review review/harmonize_queue.csv
    uv run python rocktalk/units/harmonize_units.py sample --n 100 [--by method] --out review/harmonize_sample.csv
    uv run python rocktalk/units/harmonize_units.py evaluate review/harmonize_sample.csv [--llm | --stored]

Values a model wrote (method 'model', rocktalk/nlp/extract.py, #236) are kept
while the rules' answer stays under the review cut, and replaced once it
doesn't.

Low-confidence results are appended to review/harmonize_queue.csv, next to
the PDF extraction queue from #6 (review/pdf_dmu_queue.csv). A reviewer fills
``manual_geomaterial`` and/or ``manual_age_text``; ``apply-review`` writes
them back with method 'manual', which later runs never overwrite.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

if __package__ in (
    None,
    "",
):  # run as rocktalk/units/harmonize_units.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harmonize import (
    HARMONIZED_COLUMNS,
    above_cut,
    age_columns,
    harmonize_unit,
    needs_review,
)
from harmonize import evaluate as ev
from harmonize.age import parse_age
from harmonize.geomaterial import LLM_THRESHOLD, find_term

log = logging.getLogger("harmonize_units")

REVIEW_DIR = Path(__file__).resolve().parents[2] / "review"
DEFAULT_REVIEW_CSV = REVIEW_DIR / "harmonize_queue.csv"
COMMIT_EVERY = 500

UNIT_COLUMNS = (
    "id",
    "dataset_id",
    "schema_family",
    "unit_code_raw",
    "unit_code_norm",
    "name",
    "full_name",
    "age_text",
    "description",
    "geomaterial",
    "geomaterial_confidence",
    "description_source",
) + HARMONIZED_COLUMNS

# Units the LLM still has to see: below the threshold, not from the source, a
# reviewer or a model (#236), not classified by the LLM yet, and with text to
# classify.
# geomaterial_score is REAL, and REAL 0.7 < NUMERIC 0.7 in Postgres, so the
# threshold is cast to REAL too; otherwise rule scores of exactly 0.7, which
# harmonize_geomaterial counts as passing, would be selected on every run.
NEEDS_LLM_SQL = f"""
    coalesce(geomaterial_method, '') NOT IN ('source', 'manual', 'llm', 'model')
    AND coalesce(geomaterial_score, 0) < CAST({LLM_THRESHOLD} AS REAL)
    AND geomaterial_llm_at IS NULL
    AND (nullif(description, '') IS NOT NULL OR nullif(name, '') IS NOT NULL)
"""
MANUAL_REVIEW_COLUMNS = ("manual_geomaterial", "manual_age_text")
# An age field the rules couldn't read: no age, or one from a fallback
# (name, description, made land, unit code) rather than the field itself.
AGE_TEXT_UNREAD_SQL = """
    nullif(trim(age_text), '') IS NOT NULL AND coalesce(age_method, '') <> 'manual'
    AND (age_max_ma IS NULL OR age_evidence ~ '^(name: |description: |human-made land|unit code )')
"""

REVIEW_COLUMNS = (
    "map_unit_id",
    "dataset_id",
    "schema_family",
    "unit_code_raw",
    "name",
    "age_text",
    "geomaterial",
    "description",
    "geomaterial_std",
    "geomaterial_method",
    "geomaterial_score",
    "geomaterial_evidence",
    "age_max_name",
    "age_min_name",
    "age_max_ma",
    "age_min_ma",
    "age_score",
    "age_evidence",
    "manual_geomaterial",
    "manual_age_text",
)


def _engine():
    load_dotenv()
    conn = os.getenv("CONNECTION_STRING")
    if not conn:
        raise SystemExit("CONNECTION_STRING env var is required")
    return create_engine(conn)


def _llm(args):
    if not getattr(args, "llm", False):
        return None
    from harmonize.llm import ClaudeClassifier, ClaudeCodeClassifier

    cls = (
        ClaudeCodeClassifier if args.llm_backend == "claude-code" else ClaudeClassifier
    )
    return cls(model=args.model, effort=args.effort)


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


def _update(
    conn,
    unit_id,
    cols: dict,
    keep_geo: bool,
    keep_age: bool,
    llm_answered: bool = False,
) -> None:
    keys = [
        k
        for k in HARMONIZED_COLUMNS
        if not (keep_geo and k.startswith("geomaterial"))
        and not (keep_age and k.startswith("age"))
    ]
    sets = ", ".join(f"{k} = :{k}" for k in keys)
    if llm_answered:
        sets += ", geomaterial_llm_at = NOW()"
    conn.execute(
        text(
            f"UPDATE map_unit SET {sets}, harmonized_at = NOW(), updated_at = NOW() "
            f"WHERE id = :id"
        ),
        {**{k: cols[k] for k in keys}, "id": unit_id},
    )


class _AnswerTracker:
    """Wraps the LLM classifier to tell whether it answered for the current unit."""

    def __init__(self, llm):
        self.llm, self.answered = llm, False

    def __call__(self, unit: dict):
        res = self.llm(unit)
        self.answered = self.answered or res is not None
        return res


def _has_manual(r: dict) -> bool:
    return any((r.get(c) or "").strip() for c in MANUAL_REVIEW_COLUMNS)


def update_review(rows: list[dict], processed, path: Path) -> int:
    """Bring the review queue up to date for the units a run processed.

    The queue holds one row per map unit. A processed unit's row is replaced
    with its new values, dropped when it no longer needs review, or added;
    manual_* values already typed into the queue are always kept. Rows of
    units the run didn't touch stay as they are. Returns how many processed
    units are in the queue.
    """
    processed = list(
        dict.fromkeys(str(i) for i in processed)
    )  # run order: new rows append in it
    new = {str(r["map_unit_id"]): r for r in rows}
    queue: dict[str, dict] = {}
    if path.exists():
        with open(path, newline="", encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):  # older queues were append-only: last row wins
                prev = queue.get(r["map_unit_id"])
                if prev and _has_manual(prev) and not _has_manual(r):
                    r = {**r, **{c: prev.get(c, "") for c in MANUAL_REVIEW_COLUMNS}}
                queue[r["map_unit_id"]] = r
    for uid in processed:
        old = queue.get(uid)
        if uid in new:
            row = {**new[uid], "map_unit_id": uid}
            if old and _has_manual(old):
                row.update({c: old.get(c, "") for c in MANUAL_REVIEW_COLUMNS})
            queue[uid] = row
        elif old is not None and not _has_manual(old):
            del queue[uid]
    if not queue and not path.exists():
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=REVIEW_COLUMNS, extrasaction="ignore")
        w.writeheader()
        w.writerows(queue.values())
    os.replace(tmp, path)
    return sum(1 for uid in processed if uid in queue)


def kept_values(u: dict, llm_on: bool = False) -> tuple[bool, bool]:
    """Whether a run keeps a unit's stored GeoMaterial and its stored age.

    Manual values are never replaced; LLM values only by another LLM run.
    A model's value (method 'model', nlp/extract.py, #236) stands while the
    rules stay under the review cut; at or above it, the rules' answer wins.
    """
    keep_geo = u["geomaterial_method"] == "manual" or (
        not llm_on and u["geomaterial_method"] == "llm"
    )
    keep_age = u["age_method"] == "manual"
    geo_model, age_model = (
        u["geomaterial_method"] == "model",
        u["age_method"] == "model",
    )
    if geo_model or age_model:
        fresh = harmonize_unit(u, keep_geo=not geo_model)
        keep_geo = keep_geo or (geo_model and not above_cut(fresh["geomaterial_score"]))
        keep_age = keep_age or (age_model and not above_cut(fresh["age_score"]))
    return keep_geo, keep_age


def cmd_run(args) -> dict:
    engine = _engine()
    llm = _llm(args)
    if args.needs_llm and llm is None:
        raise SystemExit("--needs-llm needs --llm")
    where = ["unit_code_norm IS NOT NULL"]
    params: dict = {}
    if args.dataset_id:
        where.append("dataset_id = :did")
        params["did"] = args.dataset_id
    if args.needs_llm:
        where.append(NEEDS_LLM_SQL)
    elif not args.redo:
        where.append("harmonized_at IS NULL")
    sql = f"SELECT {', '.join(UNIT_COLUMNS)} FROM map_unit WHERE {' AND '.join(where)} ORDER BY dataset_id"
    if args.limit:
        sql += f" LIMIT {int(args.limit)}"

    with engine.connect() as conn:
        units = [dict(r) for r in conn.execute(text(sql), params).mappings()]
    log.info("%d map_unit rows to harmonise", len(units))

    stats = {"rows": 0, "queued": 0, "geomaterial": {}, "age_resolved": 0}
    tracker = _AnswerTracker(llm) if llm is not None else None
    # With the LLM on, commit after every unit: a run stopped by a usage limit
    # or Ctrl-C keeps every answer it paid for, and --needs-llm resumes after it.
    commit_every = 1 if llm is not None else COMMIT_EVERY
    log_every = 50 if llm is not None else COMMIT_EVERY
    review: list[dict] = []
    done: list = []
    pending_review: list[dict] = []
    pending: list = []
    conn = engine.connect()
    tx = conn.begin()
    try:
        for i, u in enumerate(units, 1):
            keep_geo, keep_age = kept_values(u, llm_on=llm is not None)
            if tracker is not None:
                tracker.answered = False
            cols = harmonize_unit(u, llm=tracker, keep_geo=keep_geo)
            answered = tracker is not None and tracker.answered
            if not args.dry_run:
                _update(conn, u["id"], cols, keep_geo, keep_age, llm_answered=answered)
            # What the row holds now, for the stats and the review queue.
            held = {
                **cols,
                **{
                    k: u[k]
                    for k in HARMONIZED_COLUMNS
                    if (keep_geo and k.startswith("geomaterial"))
                    or (keep_age and k.startswith("age"))
                },
            }
            m = held["geomaterial_method"] or "none"
            stats["geomaterial"][m] = stats["geomaterial"].get(m, 0) + 1
            stats["age_resolved"] += held["age_max_ma"] is not None
            stats["rows"] += 1
            pending.append(u["id"])
            if not (keep_geo and keep_age) and needs_review(held):
                pending_review.append({**u, **held, "map_unit_id": u["id"]})
            if i % commit_every == 0 or i == len(units):
                if not args.dry_run:
                    tx.commit()
                    tx = conn.begin()
                done += pending
                review += pending_review
                pending, pending_review = [], []
            if i % log_every == 0:
                extra = (
                    f"  llm calls={llm.calls} failures={llm.failures}"
                    if llm is not None
                    else ""
                )
                log.info("%d / %d%s", i, len(units), extra)
        if args.dry_run:
            tx.rollback()
    finally:
        conn.close()  # rolls back anything not committed
        if args.dry_run:
            stats["queued"] = len(review)
        else:
            stats["queued"] = update_review(review, done, args.review_csv)
    if llm is not None:
        stats["llm_calls"] = llm.calls
        stats["llm_failures"] = llm.failures
        if hasattr(llm, "api_equivalent_usd"):
            stats["llm_api_equivalent_usd"] = round(llm.api_equivalent_usd, 2)
    return stats


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------


def cmd_report(args) -> dict:
    engine = _engine()
    with engine.connect() as conn:
        by_method = [
            dict(r)
            for r in conn.execute(
                text("""
            SELECT coalesce(schema_family, description_source) AS family,
                   coalesce(geomaterial_method, 'none') AS geomaterial_method,
                   count(*) AS n,
                   round(avg(geomaterial_score)::numeric, 3) AS mean_score
              FROM map_unit WHERE unit_code_norm IS NOT NULL
             GROUP BY 1, 2 ORDER BY 1, 2
        """)
            ).mappings()
        ]
        gems = (
            conn.execute(
                text("""
            SELECT count(*) AS n_with_source,
                   count(*) FILTER (WHERE geomaterial_method = 'source') AS n_passthrough,
                   count(*) FILTER (WHERE geomaterial_method = 'manual') AS n_manual
              FROM map_unit
             WHERE unit_code_norm IS NOT NULL AND schema_family IN ('gems', 'gems_partial', 'ak_gems')
               AND geomaterial IS NOT NULL
        """)
            )
            .mappings()
            .one()
        )
        not_in_vocab = [
            dict(r)
            for r in conn.execute(
                text("""
            SELECT geomaterial, count(*) AS n
              FROM map_unit
             WHERE schema_family IN ('gems', 'gems_partial', 'ak_gems') AND geomaterial IS NOT NULL
               AND coalesce(geomaterial_method, '') <> 'source'
             GROUP BY 1 ORDER BY 2 DESC LIMIT 25
        """)
            ).mappings()
        ]
        age = (
            conn.execute(
                text(f"""
            SELECT count(*) AS n,
                   count(*) FILTER (WHERE age_max_ma IS NOT NULL) AS resolved,
                   count(*) FILTER (WHERE {AGE_TEXT_UNREAD_SQL}) AS text_unparsed,
                   count(*) FILTER (WHERE age_evidence LIKE 'description: %') AS from_description,
                   count(*) FILTER (WHERE age_evidence LIKE 'human-made land%') AS from_made_land,
                   count(*) FILTER (WHERE age_evidence LIKE 'unit code%') AS from_code_only
              FROM map_unit WHERE unit_code_norm IS NOT NULL
        """)
            )
            .mappings()
            .one()
        )
        unparsed_ages = [
            dict(r)
            for r in conn.execute(
                text(f"""
            SELECT age_text, count(*) AS n FROM map_unit
             WHERE unit_code_norm IS NOT NULL AND {AGE_TEXT_UNREAD_SQL}
             GROUP BY 1 ORDER BY 2 DESC LIMIT 25
        """)
            ).mappings()
        ]
    n = gems["n_with_source"]
    return {
        "geomaterial_by_family_method": by_method,
        "gems_passthrough": {
            **dict(gems),
            "rate": round(gems["n_passthrough"] / n, 3) if n else None,
            "target>=0.95": (gems["n_passthrough"] / n >= 0.95) if n else None,
        },
        "gems_values_not_in_vocab": not_in_vocab,
        "age": dict(age),
        "top_unparsed_age_text": unparsed_ages,
    }


# ---------------------------------------------------------------------------
# apply-review
# ---------------------------------------------------------------------------


def read_review(path: Path) -> dict[str, dict]:
    """Last reviewed row per map_unit_id (older queues can repeat a unit)."""
    out: dict[str, dict] = {}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            if (r.get("manual_geomaterial") or "").strip() or (
                r.get("manual_age_text") or ""
            ).strip():
                out[r["map_unit_id"]] = r
    return out


def manual_columns(r: dict) -> dict:
    """Validated manual values -> map_unit columns. ValueError on bad input."""
    cols: dict = {}
    g = (r.get("manual_geomaterial") or "").strip()
    if g:
        t = find_term(g)
        if t is None:
            raise ValueError(f"{g!r} is not a GeoMaterialDict term")
        cols.update(
            {
                "geomaterial_std": t.name,
                "geomaterial_std_hkey": t.hkey,
                "geomaterial_method": "manual",
                "geomaterial_score": 1.0,
                "geomaterial_evidence": "manual review",
            }
        )
    a = (r.get("manual_age_text") or "").strip()
    if a:
        res = parse_age(a)
        if res is None:
            raise ValueError(f"cannot parse manual age {a!r}")
        res.method, res.confidence, res.evidence = "manual", 1.0, f"manual review: {a}"
        cols.update(age_columns(res))
    return cols


def cmd_apply_review(args) -> dict:
    reviewed = read_review(args.path)
    engine = _engine()
    applied, errors = 0, []
    with engine.begin() as conn:
        for uid, r in reviewed.items():
            try:
                cols = manual_columns(r)
            except ValueError as e:
                errors.append({"map_unit_id": uid, "error": str(e)})
                continue
            sets = ", ".join(f"{k} = :{k}" for k in cols)
            conn.execute(
                text(
                    f"UPDATE map_unit SET {sets}, harmonized_at = NOW(), updated_at = NOW() "
                    f"WHERE id = :id"
                ),
                {**cols, "id": uid},
            )
            applied += 1
    return {"applied": applied, "errors": errors}


# ---------------------------------------------------------------------------
# sample / evaluate
# ---------------------------------------------------------------------------


def cmd_sample(args) -> dict:
    engine = _engine()
    with engine.connect() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                text("""
            SELECT m.id AS map_unit_id, m.dataset_id, m.schema_family, m.description_source,
                   m.unit_code_raw, m.unit_code_norm, m.name, m.full_name, m.age_text,
                   m.geomaterial, m.geomaterial_confidence, m.description,
                   m.geomaterial_method, m.geomaterial_score,
                   CASE WHEN m.description_source IN ('gems_dmu', 'lookup_table', 'attribute',
                                                      'fgdc_metadata') THEN 'A'
                        WHEN d.s3_feature_key IS NOT NULL THEN 'B'
                        ELSE 'C' END AS archetype
              FROM map_unit_best m JOIN dataset d ON d.id = m.dataset_id
        """)
            ).mappings()
        ]
    picked = ev.stratified_sample(rows, n=args.n, seed=args.seed, by=args.by)
    population = ev.strata_sizes(rows, args.by)
    ev.write_sample(picked, args.out)
    sidecar = ev.write_strata(args.out, picked, population, args.by)
    key = ev.STRATIFY[args.by]
    strata: dict[str, dict] = {}
    for r in picked:
        s = strata.setdefault(key(r), {"sampled": 0, "population": population[key(r)]})
        s["sampled"] += 1
    return {
        "by": args.by,
        "population": sum(population.values()),
        "sampled": len(picked),
        "out": str(args.out),
        "strata_file": str(sidecar),
        "strata": dict(sorted(strata.items())),
    }


def stored_values(ids: list[str]) -> dict[str, dict]:
    """Harmonised columns as stored in map_unit, by id."""
    with _engine().connect() as conn:
        rows = conn.execute(
            text(
                f"SELECT id, {', '.join(HARMONIZED_COLUMNS)} FROM map_unit "
                "WHERE id = ANY(CAST(:ids AS uuid[]))"
            ),
            {"ids": ids},
        ).mappings()
        return {str(r["id"]): dict(r) for r in rows}


def cmd_evaluate(args) -> dict:
    if args.stored and args.llm:
        raise SystemExit("--stored scores the stored values; it doesn't run the LLM")
    llm = _llm(args)
    labels = ev.read_labels(args.path)
    stored = stored_values([r["map_unit_id"] for r in labels]) if args.stored else None
    scored = ev.score_rows(labels, llm=llm, stored=stored)
    if args.scored_out:
        with open(args.scored_out, "w", newline="", encoding="utf-8") as fh:
            keys = list(dict.fromkeys(k for r in scored for k in r))
            w = csv.DictWriter(fh, fieldnames=keys)
            w.writeheader()
            w.writerows(scored)
    out = ev.metrics(scored, ev.read_strata(args.path))
    if llm is not None:
        out["llm_calls"], out["llm_failures"] = llm.calls, llm.failures
    return out


# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def llm_flags(p):
        p.add_argument(
            "--llm",
            action="store_true",
            help="classify low-confidence units with Claude",
        )
        p.add_argument(
            "--llm-backend",
            choices=["api", "claude-code"],
            default="api",
            help="api: Messages API, billed per token; claude-code: headless "
            "`claude -p` on Claude Code's login (e.g. a Pro/Max plan)",
        )
        p.add_argument("--model", default="claude-opus-5-5")
        p.add_argument(
            "--effort", default="low", choices=["low", "medium", "high", "xhigh", "max"]
        )

    p = sub.add_parser("run", help="harmonise map_unit rows")
    p.add_argument("--dataset-id")
    p.add_argument("--redo", action="store_true", help="also rows already harmonised")
    p.add_argument("--limit", type=int)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument(
        "--needs-llm",
        action="store_true",
        help="with --llm: only units below the LLM threshold that the LLM hasn't "
        "classified yet (resumable; already-harmonised rows included)",
    )
    p.add_argument("--review-csv", type=Path, default=DEFAULT_REVIEW_CSV)
    llm_flags(p)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("report", help="coverage and acceptance numbers")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("apply-review", help="write reviewed values back as 'manual'")
    p.add_argument("path", type=Path)
    p.set_defaults(func=cmd_apply_review)

    p = sub.add_parser("sample", help="stratified sample to hand-label")
    p.add_argument("--n", type=int, default=100)
    p.add_argument("--seed", type=int, default=12)
    p.add_argument("--out", type=Path, default=REVIEW_DIR / "harmonize_sample.csv")
    p.add_argument(
        "--by",
        choices=sorted(ev.STRATIFY),
        default="family",
        help="family: schema family x archetype, proportional; method: stored "
        "GeoMaterial method x review cut (evaluate with --stored)",
    )
    p.set_defaults(func=cmd_sample)

    p = sub.add_parser("evaluate", help="score a labelled sample")
    p.add_argument("path", type=Path)
    p.add_argument("--scored-out", type=Path, help="write per-row predictions here")
    p.add_argument(
        "--stored",
        action="store_true",
        help="score the values stored in map_unit instead of re-running",
    )
    llm_flags(p)
    p.set_defaults(func=cmd_evaluate)

    args = ap.parse_args(argv)
    print(json.dumps(args.func(args), indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
