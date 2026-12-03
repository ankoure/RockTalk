"""Write a report's outputs for a box into a directory, without the job queue (#187).

The formats are api/outputs.py's: a GeoPackage, GeoJSON or zipped shapefile
of the polygons cut to the box, and a summary page (summary.html, with its
data in summary.json). The report worker (#185) calls the same
``build_outputs``, then uploads the directory to S3.

    uv run python rocktalk/ops/report_outputs.py --bbox=-71.09,42.35,-71.05,42.37 --out /tmp/report
    uv run python rocktalk/ops/report_outputs.py --bbox=... --format gpkg --format shp --out /tmp/r

Catalog and units come from Postgres (CONNECTION_STRING), and the polygons
from the feature parquets in BUCKET_NAME, like /report. From a workstation,
the parquet row groups in the box cross the internet as S3 egress, so boxes
are capped (--max-area-km2). FEATURES_BASE_URL, or --features-base-url,
reads a local copy laid out like the bucket instead.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

import duckdb
from dotenv import load_dotenv
from sqlalchemy import create_engine

if __package__ in (
    None,
    "",
):  # run as rocktalk/ops/report_outputs.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.outputs import DEFAULT_FORMATS, FORMATS, build_outputs
from api.search import bbox_area_km2, parse_bbox
from duckdb_s3 import configure_s3

log = logging.getLogger("report_outputs")

DEFAULT_MAX_AREA_KM2 = 2_500


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--bbox",
        required=True,
        help="minx,miny,maxx,maxy in degrees (--bbox=-71.1,... when it starts with -)",
    )
    ap.add_argument("--out", required=True, help="directory to write the files into")
    ap.add_argument(
        "--format",
        action="append",
        choices=FORMATS,
        dest="formats",
        help=f"repeat for several (default: {', '.join(DEFAULT_FORMATS)})",
    )
    ap.add_argument(
        "--classification",
        choices=("surficial", "bedrock", "mixed", "other"),
        help="only datasets mapped as this kind of geology",
    )
    ap.add_argument(
        "--max-area-km2",
        type=float,
        default=DEFAULT_MAX_AREA_KM2,
        help="refuse larger boxes, 0 for no cap (default %(default)s)",
    )
    ap.add_argument(
        "--features-base-url",
        default=os.getenv("FEATURES_BASE_URL"),
        help="read parquets from here instead of s3://$BUCKET_NAME",
    )
    ap.add_argument(
        "--memory-limit",
        default=os.getenv("DUCKDB_MEMORY_LIMIT"),
        help="DuckDB memory_limit, e.g. 2GB",
    )
    args = ap.parse_args(argv)

    try:
        box = parse_bbox(args.bbox, None, None, None, None)
    except ValueError as e:
        ap.error(str(e))
    area = bbox_area_km2(*box)
    if args.max_area_km2 and area > args.max_area_km2:
        ap.error(
            f"the box covers {area:,.0f} km², over --max-area-km2 {args.max_area_km2:,.0f}"
        )

    connection, bucket = os.getenv("CONNECTION_STRING"), os.getenv("BUCKET_NAME")
    base = (args.features_base_url or "").rstrip("/") or None
    if not connection or not (bucket or base):
        ap.error(
            "CONNECTION_STRING, and BUCKET_NAME or --features-base-url, are required"
        )

    con = duckdb.connect(
        config={"memory_limit": args.memory_limit} if args.memory_limit else {}
    )
    con.execute("INSTALL spatial; LOAD spatial;")
    if not base:
        profile = os.getenv("AWS_PROFILE") or None
        region = (
            os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "us-east-1"
        )
        configure_s3(con, profile=profile, region=region)
    root = base or f"s3://{bucket}"

    engine = create_engine(connection)
    t0 = time.monotonic()
    try:
        result = build_outputs(
            engine,
            con,
            box,
            args.out,
            feature_url=lambda k: f"{root}/{k}",
            formats=args.formats,
            classification=args.classification,
        )
    finally:
        con.close()
        engine.dispose()
    log.info(
        f"{result.datasets_read} datasets read, {result.features:,} polygons in "
        f"{area:,.1f} km², {time.monotonic() - t0:.1f} s"
    )
    for f in result.files:
        print(f"{os.path.join(args.out, f.name)}\t{f.bytes:,} bytes\t{f.content_type}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
