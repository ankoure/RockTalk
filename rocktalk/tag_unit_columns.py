"""Tag each ingested Dataset with its unit-label column (fallback only).

The ingester sets Dataset.unit_column itself when it detects a known schema
family (GeMS/NCGMP09 'MapUnit', GRI 'GLG_SYM', UGS 'UnitSymbol', ...; see
detect_schema.py). This script only handles the remaining datasets, whose
unit_column is still NULL. Candidate column names come from the
schema-family crosswalk in detect_schema.py plus a few generic names.
Tagging a dataset also writes its feature_unit_codes rows, so it shows up in
unit_join_coverage (#7).

The ingester stores per-feature attributes as a JSON blob string in the
`attrs` parquet column (to keep the schema stable across heterogeneous
layers). This script inspects those JSON keys via DuckDB and promotes the
likely unit column name onto Dataset.unit_column.

Pass 1 (auto): if exactly one candidate key is present, set it.
Pass 2 (--review): for ambiguous datasets, print candidate keys with sample
values and prompt for a choice.

Run:
    uv run python rocktalk/tag_unit_columns.py            # auto pass only
    uv run python rocktalk/tag_unit_columns.py --review   # interactive review
"""

from __future__ import annotations

import argparse
import logging
import os

import duckdb
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

import detect_schema
from duckdb_s3 import configure_s3


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("tag_unit_columns")


# Unit columns named by the schema-family crosswalk (#3): GeMS 'MapUnit',
# NPS GRI 'GLG_SYM', UGS 'UnitSymbol', SDGS 'Formation_Symbol', DOGAMI
# 'UNIT', USGS ARC/INFO 'PTYPE', plus each family's DMU unit_code column.
CROSSWALK_COLUMNS = frozenset(
    c.lower()
    for f in detect_schema.FAMILIES
    for c in (f.unit_column, f.columns.get("unit_code"))
    if isinstance(c, str)
)

# Generic names seen outside the known families.
GENERIC_COLUMNS = frozenset({
    "unit_code", "symbol", "unit", "unitname", "unitsymbol", "map_unit",
    # Vermont GS town/quad surficial (*contact* polygon layers)
    "lithcode",
    # Nebraska CSD quadrangle shapefiles
    "geology",
})

CANDIDATES_CI = CROSSWALK_COLUMNS | GENERIC_COLUMNS


def _s3_url(bucket: str, key: str) -> str:
    return f"s3://{bucket}/{key}"


def _attrs_keys(con, url: str) -> dict[str, list]:
    """Return {key: [up to 5 distinct sample values]} from the first 500 rows."""
    rows = con.execute(
        "SELECT attrs FROM read_parquet(?) WHERE attrs IS NOT NULL LIMIT 500",
        [url],
    ).fetchall()
    samples: dict[str, list] = {}
    for (blob,) in rows:
        try:
            import json
            d = json.loads(blob) if isinstance(blob, str) else blob
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        for k, v in d.items():
            bucket = samples.setdefault(k, [])
            if v is not None and v not in bucket and len(bucket) < 5:
                bucket.append(v)
    return samples


def _match_candidates(keys) -> list[str]:
    return [k for k in keys if k.lower() in CANDIDATES_CI]


def _set_unit_column(engine, con, url, dataset_id, column):
    """Tag the dataset and write its feature_unit_codes (#7 coverage)."""
    from ingest_features import _write_feature_unit_codes, feature_unit_codes
    attrs = [b for (b,) in con.execute(
        "SELECT attrs FROM read_parquet(?) WHERE attrs IS NOT NULL", [url]).fetchall()]
    with engine.begin() as c:
        c.execute(text("UPDATE dataset SET unit_column = :u, updated_at = NOW() WHERE id = :id"),
                  {"u": column, "id": dataset_id})
        _write_feature_unit_codes(c, dataset_id, column, feature_unit_codes(attrs, column))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--review", action="store_true", help="interactively resolve ambiguous datasets")
    args = ap.parse_args()

    connection = os.getenv("CONNECTION_STRING")
    bucket = os.getenv("BUCKET_NAME")
    region = os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION")
    if not (connection and bucket):
        raise SystemExit("CONNECTION_STRING and BUCKET_NAME env vars are required")

    engine = create_engine(connection)
    con = duckdb.connect()
    configure_s3(con, profile=os.getenv("AWS_PROFILE"), region=region)

    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT id, s3_feature_key, title
              FROM dataset
             WHERE status = 'ingested'
               AND s3_feature_key IS NOT NULL
               AND unit_column IS NULL
        """)).mappings().all()

    log.info("candidates to tag: %d", len(rows))

    auto = 0
    failed = 0
    ambiguous: list[tuple] = []
    for r in rows:
        url = _s3_url(bucket, r["s3_feature_key"])
        try:
            samples = _attrs_keys(con, url)
        except Exception as e:
            log.warning("read failed for %s: %s", r["id"], e)
            failed += 1
            continue

        matches = _match_candidates(samples.keys())
        if len(matches) == 1:
            _set_unit_column(engine, con, url, r["id"], matches[0])
            auto += 1
        elif matches:
            ambiguous.append((r, url, samples, matches))

    log.info("auto-tagged: %d ambiguous: %d read failed: %d", auto, len(ambiguous), failed)
    if rows and failed == len(rows):
        # Usually S3 credentials (HTTP 403), not "nothing to tag" (#91).
        raise SystemExit(f"every parquet read failed ({failed}/{len(rows)}); "
                         "check AWS_PROFILE / S3 credentials")

    if args.review and ambiguous:
        for r, url, samples, matches in ambiguous:
            print("\n---")
            print(f"dataset={r['id']}  title={r['title']!r}")
            for i, k in enumerate(matches):
                vs = samples.get(k, [])
                print(f"  [{i}] {k}  samples={vs}")
            print("  [s] skip  [n] none")
            choice = input("pick: ").strip().lower()
            if choice == "s" or choice == "":
                continue
            if choice == "n":
                with engine.begin() as c:
                    c.execute(text("UPDATE dataset SET unit_column = '' WHERE id = :id"), {"id": r["id"]})
                continue
            try:
                picked = matches[int(choice)]
            except (ValueError, IndexError):
                print("  invalid; skipped")
                continue
            _set_unit_column(engine, con, url, r["id"], picked)


if __name__ == "__main__":
    main()
