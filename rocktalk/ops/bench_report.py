"""Time GET /report against the number of candidate parquets (#185).

How long /report takes grows with a box's candidate datasets (the catalog
rows whose extent overlaps it, one parquet each), not its area. This times a
deployed /report over a fixed sample of boxes, to pick a limit on what it
answers inline before sending bigger boxes to report jobs (POST /reports),
and to re-check it as the corpus grows or the API moves.

    uv run python rocktalk/ops/bench_report.py --base-url https://rocktalk.gtfscast.com \\
        --key-file ~/.config/ngmdb/api_key
    uv run python rocktalk/ops/bench_report.py --boxes 60 --target-s 10 --csv review/bench_report.csv

Boxes are centred on ingested datasets (a fixed random sample, --seed), in
sizes from 0.05° to 5°, skipping any over --max-area-km2. Each box is asked
for once, in order of size, so most reads are cold. Candidates are counted
with the API's own catalog query (CONNECTION_STRING). Requests run one at a
time. The summary gives the time per bucket of candidate counts, and the
largest bucket edge whose p90 stays under --target-s. Only summaries are
timed: with geometry=true, the response size is what costs, not the reads.

Boxes the server refuses (a 400, over its area cap) drop out of the
summary.

Run it from anywhere. The parquet reads happen on the server, and a
summary is a few KB, so a workstation's link adds well under a second.
"""

from __future__ import annotations

import argparse
import csv
import os
import random
import statistics
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

if __package__ in (
    None,
    "",
):  # run as rocktalk/ops/bench_report.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.queries import CATALOG_SQL
from api.search import bbox_area_km2

SIZES_DEG = (0.05, 0.1, 0.25, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0)
BUCKETS = (5, 10, 20, 30, 40, 50, 75, 100, 150, 200, 300)

CENTRES_SQL = """
SELECT (bbox_minx + bbox_maxx) / 2 AS x, (bbox_miny + bbox_maxy) / 2 AS y
  FROM dataset
 WHERE status = 'ingested' AND s3_feature_key IS NOT NULL
   AND (bbox_maxx - bbox_minx) * (bbox_maxy - bbox_miny) < 1
 ORDER BY id
"""


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile."""
    s = sorted(values)
    return s[max(0, min(len(s) - 1, round(p / 100 * len(s)) - 1))]


def sample_boxes(
    centres: list[tuple[float, float]], n: int, seed: int, max_area_km2: float
) -> list[tuple[float, float, float, float]]:
    rng = random.Random(seed)
    boxes = []
    for i in range(n * 3):
        if len(boxes) >= n:
            break
        x, y = rng.choice(centres)
        h = SIZES_DEG[i % len(SIZES_DEG)] / 2
        box = (
            round(max(-180, x - h), 4),
            round(max(-90, y - h), 4),
            round(min(180, x + h), 4),
            round(min(90, y + h), 4),
        )
        if max_area_km2 and bbox_area_km2(*box) > max_area_km2:
            continue
        boxes.append(box)
    return sorted(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))


def count_candidates(conn, box) -> int:
    minx, miny, maxx, maxy = box
    sql = CATALOG_SQL.format(classification_clause="", dataset_clause="")
    return conn.execute(
        text(f"SELECT count(*) FROM ({sql}) c"),
        {"minx": minx, "miny": miny, "maxx": maxx, "maxy": maxy},
    ).scalar()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--base-url",
        default=os.getenv("ROCKTALK_API_URL", "https://rocktalk.gtfscast.com"),
    )
    ap.add_argument(
        "--key-file", type=Path, help="file holding the API key; else ROCKTALK_API_KEY"
    )
    ap.add_argument("--boxes", type=int, default=45)
    ap.add_argument("--seed", type=int, default=185)
    ap.add_argument(
        "--max-area-km2",
        type=float,
        default=250_000,
        help="skip boxes larger than this (0: none)",
    )
    ap.add_argument(
        "--target-s",
        type=float,
        default=10.0,
        help="the inline answer time the suggested threshold keeps p90 under",
    )
    ap.add_argument("--timeout-s", type=float, default=300.0)
    ap.add_argument("--csv", type=Path, help="also write each box's row here")
    args = ap.parse_args(argv)

    load_dotenv()
    key = (
        args.key_file.expanduser().read_text().strip()
        if args.key_file
        else os.getenv("ROCKTALK_API_KEY")
    )
    if not key:
        raise SystemExit("give --key-file or set ROCKTALK_API_KEY")
    engine = create_engine(os.environ["CONNECTION_STRING"])

    with engine.connect() as conn:
        centres = [(r.x, r.y) for r in conn.execute(text(CENTRES_SQL))]
        boxes = sample_boxes(centres, args.boxes, args.seed, args.max_area_km2)
        files = [count_candidates(conn, b) for b in boxes]

    rows = []
    session = requests.Session()
    session.headers["X-API-Key"] = key
    for box, n in zip(boxes, files):
        params = dict(zip(("minx", "miny", "maxx", "maxy"), box))
        t0 = time.monotonic()
        r = session.get(
            f"{args.base_url.rstrip('/')}/api/report",
            params=params,
            timeout=args.timeout_s,
        )
        dt = time.monotonic() - t0
        hit = len(r.json().get("datasets", [])) if r.ok else None
        rows.append(
            {
                "minx": box[0],
                "miny": box[1],
                "maxx": box[2],
                "maxy": box[3],
                "area_km2": round(bbox_area_km2(*box)),
                "candidates": n,
                "datasets_hit": hit,
                "status": r.status_code,
                "seconds": round(dt, 2),
                "bytes": len(r.content),
            }
        )
        print(
            f"{n:5d} files  {rows[-1]['area_km2']:>9,} km²  {r.status_code}  {dt:7.2f} s  "
            f"{hit if hit is not None else r.text[:80]}",
            flush=True,
        )

    if args.csv:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        with args.csv.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)

    ok = [r for r in rows if r["status"] == 200]
    print(f"\n{'files ≤':>8} {'boxes':>6} {'median s':>9} {'p90 s':>7} {'max s':>7}")
    lo = -1
    for edge in (*BUCKETS, max([r["candidates"] for r in ok], default=0)):
        times = [r["seconds"] for r in ok if lo < r["candidates"] <= edge]
        lo = edge
        if times:
            print(
                f"{edge:>8} {len(times):>6} {statistics.median(times):>9.2f} "
                f"{percentile(times, 90):>7.2f} {max(times):>7.2f}"
            )
    # The largest edge such that every bucket up to it keeps p90 under target.
    suggested, lo = 0, -1
    for edge in BUCKETS:
        times = [r["seconds"] for r in ok if lo < r["candidates"] <= edge]
        lo = edge
        if times and percentile(times, 90) > args.target_s:
            break
        suggested = edge
    print(f"\nLargest candidate count with p90 ≤ {args.target_s:g} s: {suggested}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
