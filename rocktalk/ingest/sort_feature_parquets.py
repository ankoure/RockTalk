"""Rewrite feature parquets in the sorted layout, once (#101).

``ingest_features.py`` now writes each dataset's parquet Hilbert-sorted, with
a ``bbox`` covering column and small row groups (``feature_parquet.py``), so
the API's bbox queries read only the row groups they need. This rewrites the
parquets written before that, in place, with the same rows.

- A parquet that already has the covering column is skipped, so the script
  can be re-run: after a branch with the old ingester re-ingests some
  datasets, run it again to sort those.
- Each rewrite is checked before upload: the same row count, the same
  columns plus ``bbox``, and the same multiset of geometries and attrs.
- The upload is conditional on the object's ETag (S3 ``If-Match``): if
  another session re-ingests the dataset meanwhile, its new file is kept
  and the dataset is reported as changed.

Only the row order changes, which nothing depends on: the API, the tile
build and ``feature_unit_codes`` read rows by value.

Run:
    uv run python rocktalk/ingest/sort_feature_parquets.py --dry-run     # count, write nothing
    uv run python rocktalk/ingest/sort_feature_parquets.py               # every ingested dataset
    uv run python rocktalk/ingest/sort_feature_parquets.py --dataset-id <uuid> ...
    uv run python rocktalk/ingest/sort_feature_parquets.py --workers 8
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

import boto3
import duckdb
import geopandas as gpd
import pyarrow.parquet as pq
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError
from dotenv import load_dotenv
from sqlalchemy import bindparam, create_engine, text

if __package__ in (
    None,
    "",
):  # run as rocktalk/ingest/sort_feature_parquets.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ingest import feature_parquet
import s3_cache
from duckdb_s3 import configure_s3


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("sort_feature_parquets")

PROBE_BATCH = 200


@dataclass
class Outcome:
    dataset_id: str
    key: str
    status: str  # sorted | already_sorted | changed | failed | dry_run
    rows: int = 0
    bytes_before: int = 0
    bytes_after: int = 0
    row_groups: int = 0
    error: str | None = None


def unsorted_keys(con, bucket: str, keys: list[str]) -> set[str]:
    """The keys whose parquet has no ``bbox`` column (one footer read each)."""
    out = set()
    for i in range(0, len(keys), PROBE_BATCH):
        batch = keys[i : i + PROBE_BATCH]
        urls = [f"s3://{bucket}/{k}" for k in batch]
        covered = {
            r[0]
            for r in con.execute(
                "SELECT DISTINCT file_name FROM parquet_schema(?) WHERE name = 'bbox'",
                [urls],
            ).fetchall()
        }
        out.update(k for k, u in zip(batch, urls) if u not in covered)
    return out


def _fingerprint(gdf: gpd.GeoDataFrame) -> Counter:
    """Order-free fingerprint of the rows: (layer, attrs, WKB) hashes."""
    wkb = gdf.geometry.to_wkb()
    return Counter(
        hashlib.blake2b(
            f"{layer}\x00{a}".encode() + (g or b""), digest_size=16
        ).digest()
        for layer, a, g in zip(gdf["source_layer"], gdf["attrs"], wkb)
    )


def rewrite(path: Path, out: Path) -> tuple[int, int]:
    """Write ``path``'s rows to ``out`` in the sorted layout and check them.
    Returns (rows, row groups). Raises if anything differs."""
    before = gpd.read_parquet(path)
    feature_parquet.write_feature_parquet(before, out)
    after = gpd.read_parquet(out)  # geopandas leaves the covering column out
    pf = pq.ParquetFile(out)
    meta = pf.metadata
    if not feature_parquet.is_sorted_layout(meta):
        raise RuntimeError("rewritten file has no bbox covering")
    if pf.schema_arrow.names != [*before.columns, "bbox"]:
        raise RuntimeError(
            f"columns changed: {list(before.columns)} -> {pf.schema_arrow.names}"
        )
    if len(after) != len(before) or _fingerprint(before) != _fingerprint(after):
        raise RuntimeError("rows changed")
    return len(after), meta.num_row_groups


def process(
    s3, bucket: str, dataset_id: str, key: str, workdir: Path, dry_run: bool
) -> Outcome:
    o = Outcome(dataset_id, key, "failed")
    src, dst = (
        workdir / f"{dataset_id}.in.parquet",
        workdir / f"{dataset_id}.out.parquet",
    )
    try:
        # Through the shared cache: a --dry-run, or a second pass, doesn't
        # download every parquet again.
        etag = s3_cache.fetch(s3, bucket, key, src).etag
        o.bytes_before = src.stat().st_size
        if feature_parquet.is_sorted_layout(pq.ParquetFile(src).metadata):
            o.status = "already_sorted"
            return o
        o.rows, o.row_groups = rewrite(src, dst)
        o.bytes_after = dst.stat().st_size
        if dry_run:
            o.status = "dry_run"
            return o
        try:
            with open(dst, "rb") as f:
                put = s3.put_object(Bucket=bucket, Key=key, Body=f, IfMatch=etag)
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code")
            if code in ("PreconditionFailed", "ConditionalRequestConflict", "412"):
                o.status = "changed"
                return o
            raise
        s3_cache.put_file(bucket, key, dst, etag=put.get("ETag"))
        o.status = "sorted"
    except Exception as e:
        o.error = f"{type(e).__name__}: {e}"
    finally:
        src.unlink(missing_ok=True)
        dst.unlink(missing_ok=True)
    return o


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="rewrite and check locally, upload nothing",
    )
    ap.add_argument("--dataset-id", action="append", help="only these datasets")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, help="at most this many datasets")
    args = ap.parse_args(argv)

    connection = os.getenv("CONNECTION_STRING")
    bucket = os.getenv("BUCKET_NAME")
    if not (connection and bucket):
        raise SystemExit("CONNECTION_STRING and BUCKET_NAME env vars are required")
    profile = os.getenv("AWS_PROFILE") or None
    region = os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION")
    s3 = (boto3.Session(profile_name=profile) if profile else boto3.Session()).client(
        "s3", config=BotoConfig(max_pool_connections=max(10, 2 * args.workers))
    )
    engine = create_engine(connection)

    q = text(
        """SELECT id::text AS id, s3_feature_key FROM dataset
                 WHERE status = 'ingested' AND s3_feature_key IS NOT NULL
                 {where} ORDER BY id""".format(
            where="AND id::text IN :ids" if args.dataset_id else ""
        )
    )
    if args.dataset_id:
        q = q.bindparams(bindparam("ids", expanding=True))
    with engine.connect() as conn:
        rows = conn.execute(
            q, {"ids": args.dataset_id} if args.dataset_id else {}
        ).all()

    con = duckdb.connect()
    configure_s3(con, profile=profile, region=region)
    todo = unsorted_keys(con, bucket, [k for _, k in rows])
    log.info("%d of %d parquets need sorting", len(todo), len(rows))
    rows = [(i, k) for i, k in rows if k in todo][: args.limit]

    outcomes: list[Outcome] = []
    with (
        tempfile.TemporaryDirectory(prefix="sort_parquets-") as tmp,
        ThreadPoolExecutor(max(1, args.workers)) as pool,
    ):
        futures = [
            pool.submit(process, s3, bucket, i, k, Path(tmp), args.dry_run)
            for i, k in rows
        ]
        for n, fut in enumerate(as_completed(futures), 1):
            o = fut.result()
            outcomes.append(o)
            if o.status == "failed":
                log.warning("%s: %s", o.dataset_id, o.error)
            elif o.status == "changed":
                log.warning(
                    "%s: replaced while sorting it; left as it is now", o.dataset_id
                )
            if n % 50 == 0 or n == len(futures):
                log.info("%d/%d", n, len(futures))

    by = Counter(o.status for o in outcomes)
    done = [o for o in outcomes if o.status in ("sorted", "dry_run")]
    log.info(
        "%s; %.2f GB -> %.2f GB, %d rows in %d row groups",
        dict(by),
        sum(o.bytes_before for o in done) / 1e9,
        sum(o.bytes_after for o in done) / 1e9,
        sum(o.rows for o in done),
        sum(o.row_groups for o in done),
    )
    return 1 if by.get("failed") else 0


if __name__ == "__main__":
    with s3_cache.exit_on_cap():
        raise SystemExit(main())
