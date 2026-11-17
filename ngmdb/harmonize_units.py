"""Harmonise map_unit lithology (GeMS GeoMaterial) and age (ICS, Ma) - issue #12.

Fills the columns added by migrations/011_harmonize_map_unit.sql. See
ngmdb/harmonize/ for the vocabularies and rules.

Run:
    uv run python ngmdb/harmonize_units.py run                    # rules only, new rows
    uv run python ngmdb/harmonize_units.py run --redo             # every row (not 'manual')
    uv run python ngmdb/harmonize_units.py run --dataset-id <uuid>
    uv run python ngmdb/harmonize_units.py run --llm              # + Claude for low-confidence units
    uv run python ngmdb/harmonize_units.py report                 # coverage and acceptance numbers
    uv run python ngmdb/harmonize_units.py apply-review review/harmonize_queue.csv
    uv run python ngmdb/harmonize_units.py sample --n 100 --out review/harmonize_sample.csv
    uv run python ngmdb/harmonize_units.py evaluate review/harmonize_sample.csv [--llm]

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

from harmonize import HARMONIZED_COLUMNS, age_columns, harmonize_unit, needs_review
from harmonize import evaluate as ev
from harmonize.age import parse_age
from harmonize.geomaterial import find_term

log = logging.getLogger("harmonize_units")

REVIEW_DIR = Path(__file__).resolve().parent.parent / "review"
DEFAULT_REVIEW_CSV = REVIEW_DIR / "harmonize_queue.csv"
COMMIT_EVERY = 500

UNIT_COLUMNS = ("id", "dataset_id", "schema_family", "unit_code_raw", "unit_code_norm", "name",
                "full_name", "age_text", "description", "geomaterial", "geomaterial_confidence",
                "geomaterial_method", "age_method", "description_source")

REVIEW_COLUMNS = (
    "map_unit_id", "dataset_id", "schema_family", "unit_code_raw", "name", "age_text",
    "geomaterial", "description",
    "geomaterial_std", "geomaterial_method", "geomaterial_score", "geomaterial_evidence",
    "age_max_name", "age_min_name", "age_max_ma", "age_min_ma", "age_score", "age_evidence",
    "manual_geomaterial", "manual_age_text",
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
    from harmonize.llm import ClaudeClassifier
    return ClaudeClassifier(model=args.model, effort=args.effort)


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------

def _update(conn, unit_id, cols: dict, keep_geo: bool, keep_age: bool) -> None:
    keys = [k for k in HARMONIZED_COLUMNS
            if not (keep_geo and k.startswith("geomaterial")) and not (keep_age and k.startswith("age"))]
    sets = ", ".join(f"{k} = :{k}" for k in keys)
    conn.execute(text(f"UPDATE map_unit SET {sets}, harmonized_at = NOW(), updated_at = NOW() "
                      f"WHERE id = :id"), {**{k: cols[k] for k in keys}, "id": unit_id})


def append_review(rows: list[dict], path: Path) -> int:
    if not rows:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=REVIEW_COLUMNS, extrasaction="ignore")
        if new:
            w.writeheader()
        for r in rows:
            w.writerow(r)
    return len(rows)


def cmd_run(args) -> dict:
    engine = _engine()
    llm = _llm(args)
    where = ["unit_code_norm IS NOT NULL"]
    params: dict = {}
    if args.dataset_id:
        where.append("dataset_id = :did")
        params["did"] = args.dataset_id
    if not args.redo:
        where.append("harmonized_at IS NULL")
    sql = f"SELECT {', '.join(UNIT_COLUMNS)} FROM map_unit WHERE {' AND '.join(where)} ORDER BY dataset_id"
    if args.limit:
        sql += f" LIMIT {int(args.limit)}"

    with engine.connect() as conn:
        units = [dict(r) for r in conn.execute(text(sql), params).mappings()]
    log.info("%d map_unit rows to harmonise", len(units))

    stats = {"rows": 0, "queued": 0, "geomaterial": {}, "age_resolved": 0}
    review: list[dict] = []
    conn = engine.connect()
    tx = conn.begin()
    try:
        for i, u in enumerate(units, 1):
            keep_geo = u["geomaterial_method"] == "manual"
            keep_age = u["age_method"] == "manual"
            cols = harmonize_unit(u, llm=None if keep_geo else llm)
            if not args.dry_run:
                _update(conn, u["id"], cols, keep_geo, keep_age)
            m = "manual" if keep_geo else (cols["geomaterial_method"] or "none")
            stats["geomaterial"][m] = stats["geomaterial"].get(m, 0) + 1
            stats["age_resolved"] += cols["age_max_ma"] is not None or keep_age
            stats["rows"] += 1
            if not (keep_geo and keep_age) and needs_review(cols):
                review.append({**u, **cols, "map_unit_id": u["id"]})
            if i % COMMIT_EVERY == 0 and not args.dry_run:
                tx.commit()
                tx = conn.begin()
                log.info("%d / %d", i, len(units))
        if args.dry_run:
            tx.rollback()
        else:
            tx.commit()
    finally:
        conn.close()

    stats["queued"] = append_review(review, args.review_csv) if not args.dry_run else len(review)
    if llm is not None:
        stats["llm_calls"] = llm.calls
        stats["llm_failures"] = llm.failures
    return stats


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------

def cmd_report(args) -> dict:
    engine = _engine()
    with engine.connect() as conn:
        by_method = [dict(r) for r in conn.execute(text("""
            SELECT coalesce(schema_family, description_source) AS family,
                   coalesce(geomaterial_method, 'none') AS geomaterial_method,
                   count(*) AS n,
                   round(avg(geomaterial_score)::numeric, 3) AS mean_score
              FROM map_unit WHERE unit_code_norm IS NOT NULL
             GROUP BY 1, 2 ORDER BY 1, 2
        """)).mappings()]
        gems = conn.execute(text("""
            SELECT count(*) AS n_with_source,
                   count(*) FILTER (WHERE geomaterial_method = 'source') AS n_passthrough,
                   count(*) FILTER (WHERE geomaterial_method = 'manual') AS n_manual
              FROM map_unit
             WHERE unit_code_norm IS NOT NULL AND schema_family IN ('gems', 'gems_partial')
               AND geomaterial IS NOT NULL
        """)).mappings().one()
        not_in_vocab = [dict(r) for r in conn.execute(text("""
            SELECT geomaterial, count(*) AS n
              FROM map_unit
             WHERE schema_family IN ('gems', 'gems_partial') AND geomaterial IS NOT NULL
               AND coalesce(geomaterial_method, '') <> 'source'
             GROUP BY 1 ORDER BY 2 DESC LIMIT 25
        """)).mappings()]
        age = conn.execute(text("""
            SELECT count(*) AS n,
                   count(*) FILTER (WHERE age_max_ma IS NOT NULL) AS resolved,
                   count(*) FILTER (WHERE age_text IS NOT NULL AND age_max_ma IS NULL) AS text_unparsed,
                   count(*) FILTER (WHERE age_evidence LIKE 'unit code%') AS from_code_only
              FROM map_unit WHERE unit_code_norm IS NOT NULL
        """)).mappings().one()
        unparsed_ages = [dict(r) for r in conn.execute(text("""
            SELECT age_text, count(*) AS n FROM map_unit
             WHERE unit_code_norm IS NOT NULL AND age_text IS NOT NULL AND age_max_ma IS NULL
             GROUP BY 1 ORDER BY 2 DESC LIMIT 25
        """)).mappings()]
    n = gems["n_with_source"]
    return {
        "geomaterial_by_family_method": by_method,
        "gems_passthrough": {**dict(gems),
                             "rate": round(gems["n_passthrough"] / n, 3) if n else None,
                             "target>=0.95": (gems["n_passthrough"] / n >= 0.95) if n else None},
        "gems_values_not_in_vocab": not_in_vocab,
        "age": dict(age),
        "top_unparsed_age_text": unparsed_ages,
    }


# ---------------------------------------------------------------------------
# apply-review
# ---------------------------------------------------------------------------

def read_review(path: Path) -> dict[str, dict]:
    """Last reviewed row per map_unit_id (the queue is append-only)."""
    out: dict[str, dict] = {}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            if (r.get("manual_geomaterial") or "").strip() or (r.get("manual_age_text") or "").strip():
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
        cols.update({"geomaterial_std": t.name, "geomaterial_std_hkey": t.hkey,
                     "geomaterial_method": "manual", "geomaterial_score": 1.0,
                     "geomaterial_evidence": "manual review"})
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
            conn.execute(text(f"UPDATE map_unit SET {sets}, harmonized_at = NOW(), updated_at = NOW() "
                              f"WHERE id = :id"), {**cols, "id": uid})
            applied += 1
    return {"applied": applied, "errors": errors}


# ---------------------------------------------------------------------------
# sample / evaluate
# ---------------------------------------------------------------------------

def cmd_sample(args) -> dict:
    engine = _engine()
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(text("""
            SELECT m.id AS map_unit_id, m.dataset_id, m.schema_family, m.description_source,
                   m.unit_code_raw, m.unit_code_norm, m.name, m.full_name, m.age_text,
                   m.geomaterial, m.geomaterial_confidence, m.description,
                   CASE WHEN m.description_source IN ('gems_dmu', 'lookup_table', 'attribute',
                                                      'fgdc_metadata') THEN 'A'
                        WHEN d.s3_feature_key IS NOT NULL THEN 'B'
                        ELSE 'C' END AS archetype
              FROM map_unit_best m JOIN dataset d ON d.id = m.dataset_id
        """)).mappings()]
    picked = ev.stratified_sample(rows, n=args.n, seed=args.seed)
    ev.write_sample(picked, args.out)
    strata: dict[str, int] = {}
    for r in picked:
        strata[ev.stratum(r)] = strata.get(ev.stratum(r), 0) + 1
    return {"population": len(rows), "sampled": len(picked), "out": str(args.out), "strata": strata}


def cmd_evaluate(args) -> dict:
    llm = _llm(args)
    scored = ev.score_rows(ev.read_labels(args.path), llm=llm)
    if args.scored_out:
        with open(args.scored_out, "w", newline="", encoding="utf-8") as fh:
            keys = list(dict.fromkeys(k for r in scored for k in r))
            w = csv.DictWriter(fh, fieldnames=keys)
            w.writeheader()
            w.writerows(scored)
    out = ev.metrics(scored)
    if llm is not None:
        out["llm_calls"], out["llm_failures"] = llm.calls, llm.failures
    return out


# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def llm_flags(p):
        p.add_argument("--llm", action="store_true",
                       help="classify low-confidence units with Claude (billed API calls)")
        p.add_argument("--model", default="claude-opus-5-5")
        p.add_argument("--effort", default="low", choices=["low", "medium", "high", "xhigh", "max"])

    p = sub.add_parser("run", help="harmonise map_unit rows")
    p.add_argument("--dataset-id")
    p.add_argument("--redo", action="store_true", help="also rows already harmonised")
    p.add_argument("--limit", type=int)
    p.add_argument("--dry-run", action="store_true")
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
    p.set_defaults(func=cmd_sample)

    p = sub.add_parser("evaluate", help="score a labelled sample")
    p.add_argument("path", type=Path)
    p.add_argument("--scored-out", type=Path, help="write per-row predictions here")
    llm_flags(p)
    p.set_defaults(func=cmd_evaluate)

    args = ap.parse_args(argv)
    print(json.dumps(args.func(args), indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
