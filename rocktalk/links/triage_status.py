"""Per-record triage status (issue #9).

Every NGMDB record should end with a downloaded file or an explicit
status saying why not. resolve_links.py records per-page outcomes in
`page.resolve_status` (and per-record catalog results in `catalog_match`),
and download_worker.py records `filereference.failure_status`; this script
rolls them up into one `record_status` row per record.

Subcommands:
    rollup [--publisher P] recompute automatic statuses (manual rows are kept);
                           --publisher limits it to records whose publisher
                           ILIKE P, leaving every other record's row as is
    load-manual [CSV]      load hand-researched statuses (default triage_manual.csv)
    report                 counts by state/status/publisher + acceptance checks
    probe URL              classify one URL live, without touching the DB
    purge-shared-generic   delete generic_html files taken from shared pages

Typical order after a crawl:
    resolve_links.py -> download_worker.py
    -> triage_status.py load-manual -> triage_status.py rollup -> report

Acceptance query:
    SELECT count(*) FROM record_triage WHERE triage_state = 'untriaged';
"""

import argparse
import csv
import logging
import os
import sys
from collections import defaultdict
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

if __package__ in (
    None,
    "",
):  # run as rocktalk/links/triage_status.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rocktalk.resolvers.generic_html import GenericHtmlResolver
from rocktalk.resolvers.http import robots_allowed, session
from rocktalk.triage import (
    STATUSES,
    FileEvidence,
    LinkEvidence,
    arcgis_item_id,
    check_arcgis_item,
    classify_exception,
    rollup_record,
)
from links.resolve_links import is_shared_page


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("triage_status")

MANUAL_CSV = Path(__file__).with_name("triage_manual.csv")
SEED_JOIN = """
  JOIN page s
    ON s.is_seed
   AND s.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
"""

# One row per (record, link), with the destination's outcome and, for
# shared catalog pages, this record's catalog_match row.
LINKS_SQL = (
    """
SELECT i.ngmdb_id,
       l.id                   AS link_id,
       d.url                  AS url,
       d.resolve_status       AS page_status,
       d.resolve_error        AS page_reason,
       d.resolve_evidence_url AS evidence_url,
       cm.status              AS catalog_status,
       cm.resolver            AS catalog_resolver,
       cm.reason              AS catalog_reason
  FROM ngmdb_item i
"""
    + SEED_JOIN
    + """
  LEFT JOIN link l           ON l.source_page_id = s.id
  LEFT JOIN page d           ON d.id = l.destination_page_id
  LEFT JOIN catalog_match cm ON cm.seed_page_id = s.id AND cm.destination_page_id = d.id
"""
)

# Files per link: the destination's own files, or the matched catalog entry's.
FILES_SQL = """
SELECT l.id AS link_id, fr.status, fr.file_type, fr.failure_status, fr.last_error
  FROM link l
  JOIN page s                ON s.id = l.source_page_id AND s.is_seed
  JOIN page_filereference pf ON pf.page_id = l.destination_page_id
  JOIN filereference fr      ON fr.id = pf.filereference_id
 WHERE fr.catalog_key IS NULL
UNION ALL
SELECT l.id, fr.status, fr.file_type, fr.failure_status, fr.last_error
  FROM link l
  JOIN catalog_match cm ON cm.seed_page_id = l.source_page_id
                       AND cm.destination_page_id = l.destination_page_id
                       AND cm.status = 'matched'
  JOIN filereference fr ON fr.resolver = cm.resolver AND fr.catalog_key = cm.catalog_key
"""

# Destination page -> number of distinct seed (fact) pages linking it.
LINK_COUNTS_SQL = """
    SELECT l.destination_page_id, count(DISTINCT l.source_page_id) AS n_records
      FROM link l
      JOIN page s ON s.id = l.source_page_id AND s.is_seed
     GROUP BY l.destination_page_id
"""

UPSERT_AUTO = text("""
    INSERT INTO record_status (ngmdb_id, status, reason, evidence_url, source, checked_at)
    VALUES (:ngmdb_id, :status, :reason, :evidence_url, 'auto', NOW())
    ON CONFLICT (ngmdb_id) DO UPDATE SET
        status = EXCLUDED.status,
        reason = EXCLUDED.reason,
        evidence_url = EXCLUDED.evidence_url,
        checked_at = NOW()
    WHERE record_status.source = 'auto'
""")

UPSERT_MANUAL = text("""
    INSERT INTO record_status (ngmdb_id, status, reason, evidence_url, source, checked_at)
    VALUES (:ngmdb_id, :status, :reason, :evidence_url, 'manual', NOW())
    ON CONFLICT (ngmdb_id) DO UPDATE SET
        status = EXCLUDED.status,
        reason = EXCLUDED.reason,
        evidence_url = EXCLUDED.evidence_url,
        source = 'manual',
        checked_at = NOW()
""")


def _engine():
    connection = os.getenv("CONNECTION_STRING")
    if not connection:
        raise SystemExit("CONNECTION_STRING env var is required")
    return create_engine(connection)


def gather_evidence(conn):
    """ngmdb_id -> list[LinkEvidence] for every record with a crawled fact page."""
    files = defaultdict(list)
    for r in conn.execute(text(FILES_SQL)).mappings():
        files[r["link_id"]].append(
            FileEvidence(
                r["status"], r["file_type"], r["failure_status"], r["last_error"]
            )
        )
    links = defaultdict(list)
    for r in conn.execute(text(LINKS_SQL)).mappings():
        per_record = links[r["ngmdb_id"]]
        if r["link_id"] is None:
            continue
        per_record.append(
            LinkEvidence(
                url=r["url"],
                page_status=r["page_status"],
                page_reason=r["page_reason"],
                evidence_url=r["evidence_url"],
                files=files.get(r["link_id"], []),
                catalog_status=r["catalog_status"],
                catalog_resolver=r["catalog_resolver"],
                catalog_reason=r["catalog_reason"],
            )
        )
    return dict(links)


def cmd_rollup(args):
    engine = _engine()
    with engine.begin() as conn:
        evidence = gather_evidence(conn)
        if args.publisher:
            keep = set(
                conn.execute(
                    text("SELECT ngmdb_id FROM ngmdb_item WHERE publisher ILIKE :p"),
                    {"p": args.publisher},
                ).scalars()
            )
            evidence = {k: v for k, v in evidence.items() if k in keep}
            if not evidence:
                raise SystemExit(
                    f"no crawled records with publisher ILIKE {args.publisher!r}"
                )
        written = cleared = 0
        counts = defaultdict(int)
        for ngmdb_id, links in evidence.items():
            outcome = rollup_record(links)
            if outcome is None:
                result = conn.execute(
                    text(
                        "DELETE FROM record_status WHERE ngmdb_id = :id AND source = 'auto'"
                    ),
                    {"id": ngmdb_id},
                )
                cleared += result.rowcount or 0
                continue
            conn.execute(
                UPSERT_AUTO,
                {
                    "ngmdb_id": ngmdb_id,
                    "status": outcome.status,
                    "reason": outcome.reason,
                    "evidence_url": outcome.evidence_url,
                },
            )
            counts[outcome.status] += 1
            written += 1
    log.info(
        "records=%d auto statuses written=%d cleared=%d",
        len(evidence),
        written,
        cleared,
    )
    for status, n in sorted(counts.items(), key=lambda x: -x[1]):
        log.info("  %-20s %d", status, n)


def cmd_load_manual(args):
    path = Path(args.csv)
    with path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    bad = [r for r in rows if r["status"] not in STATUSES]
    if bad:
        raise SystemExit(
            f"unknown status in {path}: {sorted({r['status'] for r in bad})}"
        )
    engine = _engine()
    with engine.begin() as conn:
        known = {r[0] for r in conn.execute(text("SELECT ngmdb_id FROM ngmdb_item"))}
        loaded = 0
        for r in rows:
            ngmdb_id = int(r["ngmdb_id"])
            if ngmdb_id not in known:
                log.warning("skipping %s: not in ngmdb_item", ngmdb_id)
                continue
            conn.execute(
                UPSERT_MANUAL,
                {
                    "ngmdb_id": ngmdb_id,
                    "status": r["status"],
                    "reason": r["reason"],
                    "evidence_url": r.get("evidence_url") or None,
                },
            )
            loaded += 1
    log.info("loaded %d manual statuses from %s", loaded, path)


def shared_generic_rows(conn):
    """filereference rows generic_html took from shared pages."""
    counts = {row[0]: row[1] for row in conn.execute(text(LINK_COUNTS_SQL))}
    rows = (
        conn.execute(
            text("""
        SELECT DISTINCT fr.id, fr.status, p.id AS page_id, p.url
          FROM filereference fr
          JOIN page_filereference pf ON pf.filereference_id = fr.id
          JOIN page p ON p.id = pf.page_id
         WHERE fr.resolver = 'generic_html'
    """)
        )
        .mappings()
        .all()
    )
    return [r for r in rows if is_shared_page(r["url"], counts.get(r["page_id"], 0))]


def cmd_report(args):
    engine = _engine()
    with engine.connect() as conn:
        print("== records by triage_state")
        for state, n in conn.execute(
            text(
                "SELECT triage_state, count(*) FROM record_triage GROUP BY 1 ORDER BY 2 DESC"
            )
        ):
            print(f"  {state:<22} {n}")

        print("\n== status by publisher (top 40)")
        for pub, status, src, n in conn.execute(
            text("""
            SELECT publisher, status, status_source, count(*)
              FROM record_triage WHERE status IS NOT NULL
             GROUP BY 1, 2, 3 ORDER BY 4 DESC LIMIT 40
        """)
        ):
            print(f"  {n:>5}  {status:<20} {src:<6} {pub}")

        print("\n== catalog match rates")
        for resolver, total, matched in conn.execute(
            text("""
            SELECT resolver, count(*), count(*) FILTER (WHERE status = 'matched')
              FROM catalog_match GROUP BY 1 ORDER BY 1
        """)
        ):
            print(f"  {resolver:<22} {matched}/{total} ({matched / total:.0%})")

        untriaged = conn.execute(
            text("SELECT count(*) FROM record_triage WHERE triage_state = 'untriaged'")
        ).scalar()
        violations = shared_generic_rows(conn)
        print("\n== acceptance")
        print(f"  records with neither a downloaded file nor a status: {untriaged}")
        print(
            f"  generic_html files from shared pages:                {len(violations)}"
        )
        if violations:
            print(
                "  (run `triage_status.py purge-shared-generic --yes` to remove them)"
            )


def cmd_purge_shared_generic(args):
    engine = _engine()
    with engine.begin() as conn:
        rows = shared_generic_rows(conn)
        pages = sorted({r["url"] for r in rows})
        print(
            f"{len(rows)} generic_html filereference rows on {len(pages)} shared pages"
        )
        for url in pages[:20]:
            print("  ", url)
        if not args.yes:
            print("dry run; pass --yes to delete (S3 objects are left in place)")
            return
        conn.execute(
            text("DELETE FROM filereference WHERE id = ANY(:ids)"),
            {"ids": [r["id"] for r in rows]},
        )
        print(
            f"deleted {len(rows)} rows; run `resolve_links.py --recheck` to mark the pages"
        )


def cmd_probe(args):
    """Classify one URL the way resolve_links.py would, without the DB."""
    url = args.url
    print(f"url:            {url}")
    print(f"robots allowed: {robots_allowed(url)}")
    item_id = arcgis_item_id(url)
    if item_id:
        outcome = check_arcgis_item(item_id, session())
        print(
            f"arcgis item:    {item_id} -> {outcome.status + ': ' + outcome.reason if outcome else 'live'}"
        )
        if outcome:
            return
    if is_shared_page(url, 0):
        print(
            "shared page:    yes (resolve_links.py would not keep generic_html files from it)"
        )
    try:
        files = list(GenericHtmlResolver().resolve(url))
        print(f"files:          {len(files)}")
        for f in files[:15]:
            print("  ", f.file_type, f.url)
    except Exception as e:
        outcome = classify_exception(e, url)
        print(f"status:         {outcome.status}")
        print(f"reason:         {outcome.reason}")
        print(f"http_status:    {outcome.http_status}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("rollup")
    p.add_argument(
        "--publisher",
        help="only records whose publisher ILIKE this (e.g. '%%Wisconsin%%')",
    )
    p.set_defaults(func=cmd_rollup)
    p = sub.add_parser("load-manual")
    p.add_argument("csv", nargs="?", default=str(MANUAL_CSV))
    p.set_defaults(func=cmd_load_manual)
    sub.add_parser("report").set_defaults(func=cmd_report)
    p = sub.add_parser("probe")
    p.add_argument("url")
    p.set_defaults(func=cmd_probe)
    p = sub.add_parser("purge-shared-generic")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_purge_shared_generic)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
