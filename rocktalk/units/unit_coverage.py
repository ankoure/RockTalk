"""Unit-code join coverage per dataset (#7): the acceptance metric.

Prints the ``unit_join_coverage`` view: for each dataset, how many distinct
unit codes in the features match a ``map_unit`` row, and how many of those
have a description.

``--refresh`` backfills ``feature_unit_codes`` from each ingested dataset's
parquet (for datasets ingested before migration 012, or tagged later by
tag_unit_columns.py) and renormalises existing ``map_unit`` codes with
:mod:`unit_codes`.

:func:`compute_coverage` is the same metric in Python, used by
``ingest_features.py --local`` and the tests. Keep it in step with the
``feature_unit_match`` view.

Run:
    uv run python rocktalk/units/unit_coverage.py                    # all datasets
    uv run python rocktalk/units/unit_coverage.py --dataset <uuid> --unmatched
    uv run python rocktalk/units/unit_coverage.py --format csv > coverage.csv
    uv run python rocktalk/units/unit_coverage.py --refresh          # backfill, then print
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
import tempfile
from pathlib import Path

if __package__ in (
    None,
    "",
):  # run as rocktalk/units/unit_coverage.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import s3_cache
from units.unit_codes import fold_unit_code, normalize_unit_code, parse_unit_code

from api.queries import COVERAGE_SQL  # shared with GET /coverage

log = logging.getLogger("unit_coverage")

COLUMNS = (
    "dataset_id",
    "title",
    "codes_in_features",
    "codes_matched",
    "codes_with_description",
    "match_rate",
    "description_rate",
    "features",
    "features_matched",
    "codes_matched_fallback",
    "unmatched_codes",
    "codes_described_via_group",
    "description_rate_with_groups",
)


# ---------------------------------------------------------------------------
# Python implementation of feature_unit_match / unit_join_coverage
# ---------------------------------------------------------------------------


def _has_description(u: dict) -> bool:
    return bool((u.get("description") or "").strip()) and not (
        u.get("paragraph_style") or ""
    ).lower().startswith("heading")


def _candidates(
    norm: str, components, best: dict[str, dict], by_fold: dict[str, list[dict]]
):
    """(method, unit) for every map unit one feature code matches, in method
    order: exact, fold, component, component_fold, a composite's parts in
    label order. Fold matches count only when exactly one unit has that
    folded code."""
    if norm in best:
        yield "exact", best[norm]
    hits = by_fold.get(fold_unit_code(norm), [])
    if len(hits) == 1:
        yield "fold", hits[0]
    for c in components:
        if c in best:
            yield "component", best[c]
    for c in components:
        hits = by_fold.get(c.lower(), [])
        if len(hits) == 1:
            yield "component_fold", hits[0]


def match_code(
    norm: str, components, best: dict[str, dict], by_fold: dict[str, list[dict]]
) -> tuple[str, dict] | tuple[None, None]:
    """Best map unit for one feature code: the first described match, else
    the first match (migration 021). So a composite label whose own row only
    names it ('Qlgb/Qafo') takes a described part ('Qlgb')."""
    first = None
    for method, u in _candidates(norm, components, best, by_fold):
        if _has_description(u):
            return method, u
        first = first or (method, u)
    return first or (None, None)


def compute_coverage(feature_codes: list[dict], units: list[dict]) -> dict:
    """Coverage of ``feature_codes`` (ingest_features.feature_unit_codes rows)
    against ``units`` (map_unit dicts). Mirrors unit_join_coverage."""
    best: dict[str, dict] = {}
    for u in units:
        norm = u.get("unit_code_norm")
        if norm is not None:
            best.setdefault(norm, u)  # first wins, like _write_map_units
    by_fold: dict[str, list[dict]] = {}
    for norm, u in best.items():
        by_fold.setdefault(fold_unit_code(norm), []).append(u)

    per_norm: dict[str, dict] = {}
    for f in feature_codes:
        norm = f["unit_code_norm"]
        rec = per_norm.setdefault(norm, {"n_features": 0})
        rec["n_features"] += f.get("n_features", 0)
        if "method" not in rec:
            method, u = match_code(norm, f.get("components") or (), best, by_fold)
            rec.update(method=method, has_description=bool(u) and _has_description(u))

    n = len(per_norm)
    matched = [k for k, r in per_norm.items() if r["method"]]
    with_desc = [k for k, r in per_norm.items() if r["has_description"]]
    return {
        "codes_in_features": n,
        "codes_matched": len(matched),
        "codes_with_description": len(with_desc),
        "match_rate": round(len(matched) / n, 4) if n else None,
        "description_rate": round(len(with_desc) / n, 4) if n else None,
        "features": sum(r["n_features"] for r in per_norm.values()),
        "features_matched": sum(per_norm[k]["n_features"] for k in matched),
        "codes_matched_fallback": sum(
            1 for r in per_norm.values() if r["method"] not in (None, "exact")
        ),
        "unmatched_codes": sorted(k for k, r in per_norm.items() if not r["method"]),
    }


# ---------------------------------------------------------------------------
# Refresh (backfill)
# ---------------------------------------------------------------------------

# Rows whose unit_code_norm is the feature code the extractor resolved the
# printed label to, not a normalisation of unit_code_raw: 'IP m1' printed
# (GeologicAge glyph) is PPm1, 'Tg' is the GIS's QTg, 'TRPsg' is TrPsg.
# They are normalised when written (extract_pdf_dmu; csd_units for the Word
# units documents it stores as doc_text), so --refresh leaves them.
RESOLVED_SOURCES = ("pdf_text", "doc_text", "pdf_ocr", "llm_extracted")


def renormalize_map_units(conn, dataset_id) -> dict:
    """Recompute unit_code_norm / unit_code_fold from unit_code_raw.

    Rows that collide on (dataset, norm, source) after renormalising (e.g.
    'Qal' and 'Qal?' from the same DMU) keep one row, preferring the
    unqueried code, then source order; the others are deleted. Re-ingesting
    the dataset restores them under the same rule. PDF, Word-document and
    LLM rows (``RESOLVED_SOURCES``) are left alone: their raw label isn't
    their code.
    """
    from sqlalchemy import text

    rows = (
        conn.execute(
            text("""
        SELECT id, unit_code_raw, unit_code_norm, unit_code_fold, description_source,
               (source_locator->>'row') AS src_row
          FROM map_unit
         WHERE dataset_id = :did AND unit_code_raw IS NOT NULL
    """),
            {"did": dataset_id},
        )
        .mappings()
        .all()
    )

    def order(r):
        u = parse_unit_code(r["unit_code_raw"])
        row = r["src_row"]
        return (
            u.queried if u else True,
            int(row) if row and row.isdigit() else 1 << 30,
            str(r["id"]),
        )

    rows = [r for r in rows if r["description_source"] not in RESOLVED_SOURCES]
    keep: dict[tuple, dict] = {}
    drop: list = []
    for r in sorted(rows, key=order):
        norm = normalize_unit_code(r["unit_code_raw"])
        key = (norm, r["description_source"]) if norm is not None else (None, r["id"])
        if key in keep:
            drop.append(r["id"])
            continue
        keep[key] = {
            "id": r["id"],
            "norm": norm,
            "fold": fold_unit_code(norm),
            "changed": (norm, fold_unit_code(norm))
            != (r["unit_code_norm"], r["unit_code_fold"]),
        }
    changed = [k for k in keep.values() if k["changed"]]
    if drop:
        conn.execute(text("DELETE FROM map_unit WHERE id = ANY(:ids)"), {"ids": drop})
    if changed:
        # Clear first: unique (dataset, norm, source) is checked per row.
        conn.execute(
            text("UPDATE map_unit SET unit_code_norm = NULL WHERE id = ANY(:ids)"),
            {"ids": [k["id"] for k in changed]},
        )
        for k in changed:
            conn.execute(
                text("""
                UPDATE map_unit SET unit_code_norm = :norm, unit_code_fold = :fold,
                                    updated_at = NOW()
                 WHERE id = :id
            """),
                k,
            )
    return {"renormalized": len(changed), "deleted_duplicates": len(drop)}


def refresh_feature_codes(
    conn, s3, bucket, dataset_id, s3_key, unit_column, workdir: Path
) -> int:
    """Rewrite feature_unit_codes for one dataset from its parquet."""
    import pandas as pd
    from ingest.ingest_features import _write_feature_unit_codes, feature_unit_codes

    local = s3_cache.download_file(
        s3, bucket, s3_key, workdir / f"{dataset_id}.parquet"
    )
    try:
        attrs = pd.read_parquet(local, columns=["attrs"])["attrs"]
    finally:
        local.unlink(missing_ok=True)
    codes = feature_unit_codes(attrs, unit_column)
    _write_feature_unit_codes(conn, dataset_id, unit_column, codes)
    return len(codes)


def refresh(engine, dataset_ids: list[str] | None = None) -> None:
    import boto3
    from sqlalchemy import text

    bucket = os.getenv("BUCKET_NAME")
    if not bucket:
        raise SystemExit("BUCKET_NAME env var is required for --refresh")
    profile = os.getenv("AWS_PROFILE")
    s3 = (boto3.Session(profile_name=profile) if profile else boto3.Session()).client(
        "s3"
    )

    where = "AND id::text = ANY(:ids)" if dataset_ids else ""
    with engine.connect() as conn:
        rows = (
            conn.execute(
                text(f"""
            SELECT id, s3_feature_key, nullif(unit_column, '') AS unit_column
              FROM dataset
             WHERE status = 'ingested' {where}
        """),
                {"ids": dataset_ids or []},
            )
            .mappings()
            .all()
        )
    log.info("refreshing %d datasets", len(rows))
    with tempfile.TemporaryDirectory(prefix="unit_cov_") as tmp:
        for r in rows:
            try:
                with engine.begin() as conn:
                    stats = renormalize_map_units(conn, r["id"])
                    if r["unit_column"] and r["s3_feature_key"]:
                        stats["feature_codes"] = refresh_feature_codes(
                            conn,
                            s3,
                            bucket,
                            r["id"],
                            r["s3_feature_key"],
                            r["unit_column"],
                            Path(tmp),
                        )
                log.info("dataset=%s %s", r["id"], stats)
            except Exception as e:
                log.warning("dataset=%s refresh failed: %s", r["id"], e)


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def fetch_coverage(conn, dataset_ids: list[str] | None = None) -> list[dict]:
    from sqlalchemy import text

    where = "WHERE c.dataset_id::text = ANY(:ids)" if dataset_ids else ""
    return [
        dict(r)
        for r in conn.execute(
            text(COVERAGE_SQL.format(where=where)), {"ids": dataset_ids or []}
        ).mappings()
    ]


def _pct(v) -> str:
    return "-" if v is None else f"{v * 100:.1f}%"


def format_table(rows: list[dict], unmatched: bool = False) -> str:
    # "+borrowed": codes described only by a neighboring sheet's same unit
    # (#224), and the description rate counting them. Native rates exclude them.
    head = (
        f"{'dataset_id':36}  {'codes':>5}  {'matched':>13}  {'described':>13}  "
        f"{'+borrowed':>13}  {'features':>9}  title"
    )
    lines = [head, "-" * len(head)]
    for r in rows:
        lines.append(
            f"{r['dataset_id']:36}  {r['codes_in_features']:>5}  "
            f"{r['codes_matched']:>4} {_pct(r['match_rate']):>8}  "
            f"{r['codes_with_description']:>4} {_pct(r['description_rate']):>8}  "
            f"{r.get('codes_described_via_group') or 0:>4} "
            f"{_pct(r.get('description_rate_with_groups')):>8}  "
            f"{r['features']:>9}  {(r.get('title') or '')[:60]}"
        )
        if unmatched and r["unmatched_codes"]:
            lines.append(f"{'':38}unmatched: {', '.join(r['unmatched_codes'])}")
    n = len(rows)
    full = sum(1 for r in rows if r["match_rate"] == 1)
    lines.append(f"\n{n} datasets; {full} fully matched")
    return "\n".join(lines)


def main(argv=None):
    from dotenv import load_dotenv
    from sqlalchemy import create_engine

    load_dotenv()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--dataset", action="append", metavar="UUID", help="limit to these datasets"
    )
    ap.add_argument("--format", choices=("table", "csv", "json"), default="table")
    ap.add_argument(
        "--unmatched", action="store_true", help="list unmatched codes (table)"
    )
    ap.add_argument(
        "--refresh",
        action="store_true",
        help="backfill feature_unit_codes and renormalise map_unit first",
    )
    args = ap.parse_args(argv)

    connection = os.getenv("CONNECTION_STRING")
    if not connection:
        raise SystemExit("CONNECTION_STRING env var is required")
    engine = create_engine(connection)
    if args.refresh:
        refresh(engine, args.dataset)
    with engine.connect() as conn:
        rows = fetch_coverage(conn, args.dataset)

    if args.format == "json":
        print(json.dumps(rows, indent=2, default=str))
    elif args.format == "csv":
        w = csv.DictWriter(sys.stdout, fieldnames=COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({**r, "unmatched_codes": " ".join(r["unmatched_codes"])})
    else:
        print(format_table(rows, unmatched=args.unmatched))


if __name__ == "__main__":
    with s3_cache.exit_on_cap():
        main()
