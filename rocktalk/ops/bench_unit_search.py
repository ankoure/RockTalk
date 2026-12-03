"""Time GET /units's query on the live corpus (#11 acceptance: p95 < 500 ms).

Runs a fixed set of searches the way GET /units does (``build_tsquery_sql``,
then ``build_units_sql``) with EXPLAIN ANALYZE, so the times are Postgres's
own planning + execution of the search, without the network or the API
process. Each search runs ``--runs`` times; the first is often slower while
the pages it needs are read into cache. Everything runs in a read-only
transaction.

``read`` is the pages the fastest run found outside Postgres's shared
buffers, and ``io`` the time it waited for them, summed over parallel
workers (with track_io_timing on, as it is on Crunchy Bridge). On a small plan most of a broad search's time
is that wait (#201), so a run on a machine whose memory holds the whole
table says little about the live one: compare pages read instead.

    uv run python rocktalk/ops/bench_unit_search.py
    uv run python rocktalk/ops/bench_unit_search.py --runs 5 --max-p95-ms 500

It runs the query the API would: where the data has unit groups (#222),
each group is one hit (``--no-collapse`` times the plain search instead).

Exits 1 when the p95 over all runs is above ``--max-p95-ms``. Broad terms
(sand, gravel, clay) are the slow ones: their cost grows with the number of
matching units, so re-run this as the corpus grows. Another heavy query on
the database at the same time (the unit_join_coverage view, a bulk load)
can double these numbers, so check pg_stat_activity before believing a bad
run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

if __package__ in (
    None,
    "",
):  # run as rocktalk/ops/bench_unit_search.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.search import UnitSearch, build_tsquery_sql, build_units_sql
from api.unit_groups import group_tables

# USGS I-1420 (NK-14), the Platte River 4° x 6° quadrangle.
PLATTE = (-102.0, 40.0, -96.0, 44.0)

SEARCHES: list[dict] = [
    {"q": "loess"},
    {"q": "loess", "bbox": PLATTE},
    {"q": "varved clay"},
    {"q": "lahar"},
    {"q": "loess over till"},
    {"q": "glacial till"},
    {"q": "alluvium"},
    {"q": "basalt"},
    {"q": "granite"},
    {"q": '"Morrison Formation"'},
    {"q": "sandstone shale"},
    {"q": "limestone -dolomite"},
    {"q": "glacial", "geomaterial": "till"},
    {"q": "Morison", "fuzzy": True},
    # Broad terms: thousands of matches to rank.
    {"q": "sand"},
    {"q": "gravel"},
    {"q": "clay"},
    {"q": "sand or gravel"},
    {"q": "sand", "bbox": PLATTE},
    {"q": "sand", "fuzzy": True},
    {"q": "sand", "offset": 150},
    {"q": "silt", "limit": 200},
    {"q": "alluvium", "synonyms": False},
]


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile."""
    s = sorted(values)
    return s[max(0, min(len(s) - 1, round(p / 100 * len(s)) - 1))]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--runs", type=int, default=3, help="times to run each search")
    ap.add_argument("--max-p95-ms", type=float, default=500.0)
    ap.add_argument(
        "--no-collapse",
        action="store_true",
        help="don't collapse unit groups to one hit, as /units?collapse=false",
    )
    args = ap.parse_args(argv)

    load_dotenv()
    engine = create_engine(os.environ["CONNECTION_STRING"])
    times: list[float] = []
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        tables = group_tables(conn)
        groups = tables.groups
        print(
            f"unit groups: {'yes' if groups else 'none'}"
            + (f", collapsed: {'no' if args.no_collapse else 'yes'}" if groups else "")
            + f"; no_description (migration 031): {'yes' if tables.no_description else 'no'}\n"
        )
        for search in SEARCHES:
            s = UnitSearch(**search, collapse=not args.no_collapse)
            tsq_sql, tsq_params = build_tsquery_sql(s)
            tsquery = conn.execute(text(tsq_sql), tsq_params).one().tsquery
            sql, params = build_units_sql(
                s, tsquery, groups=groups, no_description=tables.no_description
            )
            runs = []
            for _ in range(args.runs):
                plan = conn.execute(
                    text("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql), params
                ).scalar()[0]
                runs.append(
                    (plan["Planning Time"] + plan["Execution Time"], plan["Plan"])
                )
            best = min(runs, key=lambda r: r[0])[1]
            ms = [t for t, _ in runs]
            times += ms
            print(
                f"{json.dumps(search):58s} {best['Actual Rows']:4d} rows  "
                f"min {min(ms):7.1f}  max {max(ms):7.1f} ms  "
                f"read {best.get('Shared Read Blocks', 0):6d}  "
                f"io {best.get('I/O Read Time', 0):6.0f} ms"
            )
    p50, p95 = percentile(times, 50), percentile(times, 95)
    print(
        f"\n{len(times)} runs: p50 {p50:.1f} ms, p95 {p95:.1f} ms, max {max(times):.1f} ms"
    )
    if p95 > args.max_p95_ms:
        print(f"p95 is above {args.max_p95_ms:.0f} ms", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
