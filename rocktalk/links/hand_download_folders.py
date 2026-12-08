"""Folders for files downloaded by hand (docs/hand_downloads.md).

Some records' files can't be fetched by the crawler: a bot check, a
robots.txt rule, a login. A person can still get them through a browser.
This makes one empty folder per record to save those files in, and an
index.csv to work down:

    downloads/<set>/<publisher>/<ngmdb_id>_<short title>/
    downloads/<set>/index.csv

downloads/ is gitignored. The folder name starts with the NGMDB id, which
is what ties a file back to its record. Reads the DB; writes nothing to it.
Re-running adds folders for new records and rewrites index.csv; folders and
their files are never removed.

Run from rocktalk/:
    uv run python links/hand_download_folders.py wgnhs --publisher '%Wisconsin Geological%'
    uv run python links/hand_download_folders.py nhgs --publisher '%New Hampshire%' --status blocked
    uv run python links/hand_download_folders.py misc --ngmdb-id 64 4107
"""

import argparse
import csv
import re
import sys
from pathlib import Path

from sqlalchemy import text

if __package__ in (
    None,
    "",
):  # run as rocktalk/links/hand_download_folders.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connect

DOWNLOADS = Path(__file__).resolve().parents[2] / "downloads"
FACT_PAGE = "https://ngmdb.usgs.gov/Prodesc/proddesc_%s.htm"

RECORDS_SQL = """
    SELECT t.ngmdb_id, t.publisher, t.title, t.status, t.reason,
           (SELECT string_agg(DISTINCT p.url, ' | ')
              FROM page s
              JOIN link l ON l.source_page_id = s.id
              JOIN page p ON p.id = l.destination_page_id
             WHERE s.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || t.ngmdb_id || '.htm'
           ) AS links
      FROM record_triage t
     WHERE (CAST(:publisher AS TEXT) IS NULL OR t.publisher ILIKE CAST(:publisher AS TEXT))
       AND (CAST(:status AS TEXT) IS NULL OR t.status = CAST(:status AS TEXT))
       AND (CAST(:ids AS INTEGER[]) IS NULL OR t.ngmdb_id = ANY(CAST(:ids AS INTEGER[])))
     ORDER BY t.publisher, t.title
"""


def slug(s: str, limit: int) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:limit].rstrip("_")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("set", help="folder name under downloads/, e.g. wgnhs")
    parser.add_argument("--publisher", help="record_triage.publisher ILIKE this")
    parser.add_argument(
        "--status", help="record_triage.status (default 'blocked' unless --ngmdb-id)"
    )
    parser.add_argument("--ngmdb-id", type=int, nargs="+", help="only these records")
    args = parser.parse_args()
    if not (args.publisher or args.ngmdb_id):
        parser.error("give --publisher or --ngmdb-id")
    status = args.status or (None if args.ngmdb_id else "blocked")

    with connect.engine().connect() as conn:
        rows = (
            conn.execute(
                text(RECORDS_SQL),
                {"publisher": args.publisher, "status": status, "ids": args.ngmdb_id},
            )
            .mappings()
            .all()
        )
    if not rows:
        raise SystemExit("no records match")

    root = DOWNLOADS / slug(args.set, 60)
    out = []
    for r in rows:
        folder = (
            root
            / slug(r["publisher"] or "unknown", 60)
            / (f"{r['ngmdb_id']}_{slug(r['title'] or '', 40)}")
        )
        folder.mkdir(parents=True, exist_ok=True)
        out.append(
            {
                "ngmdb_id": r["ngmdb_id"],
                "publisher": r["publisher"],
                "title": r["title"],
                "status": r["status"],
                "reason": r["reason"],
                "fact_page": FACT_PAGE % r["ngmdb_id"],
                "links": r["links"],
                "folder": str(folder.relative_to(DOWNLOADS.parent)),
            }
        )
    with open(root / "index.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0]))
        w.writeheader()
        w.writerows(out)
    print(f"{len(out)} folders under {root.relative_to(DOWNLOADS.parent)}/")


if __name__ == "__main__":
    main()
