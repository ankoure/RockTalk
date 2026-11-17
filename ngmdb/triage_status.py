"""Per-record triage status (issue #9).

Every NGMDB record should end with a downloaded file or an explicit
status saying why not. resolve_links.py records per-page outcomes in
`page_status` and download_worker.py records `filereference.failure_status`;
this script rolls them up into one `record_status` row per record.

Subcommands:
    rollup                 recompute automatic statuses (manual rows are kept)
    load-manual [CSV]      load hand-researched statuses (default triage_manual.csv)
    report                 counts by state/status/publisher + acceptance checks
    probe URL              classify one URL live, without touching the DB
    purge-shared-generic   delete generic_html files taken from shared pages

Typical order after a crawl:
    resolve_links.py -> match_catalogs.py -> download_worker.py
    -> triage_status.py load-manual -> triage_status.py rollup -> report

Acceptance query:
    SELECT count(*) FROM record_triage WHERE triage_state = 'untriaged';
"""

import argparse
import csv
import logging
import os
from collections import defaultdict
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from catalog_match import LINK_COUNTS_SQL, is_catalog_page
from ngmdb.http import polite_session, robots_allowed
from ngmdb.resolvers.generic_html import GenericHtmlResolver
from ngmdb.triage import (
    STATUSES,
    FileEvidence,
    LinkEvidence,
    arcgis_item_id,
    check_arcgis_item,
    classify_exception,
    rollup_record,
)


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("triage_status")

MANUAL_CSV = Path(__file__).with_name("triage_manual.csv")
CATALOG_ANCHOR_PREFIX = "catalog:"

EVIDENCE_SQL = """
SELECT i.ngmdb_id,
       l.id            AS link_id,
       d.url           AS url,
       l.anchor_text   AS anchor_text,
       ps.status       AS page_status,
       ps.reason       AS page_reason,
       ps.evidence_url AS evidence_url,
       fr.status       AS fr_status,
       fr.file_type    AS file_type,
       fr.failure_status,
       fr.last_error
  FROM ngmdb_item i
  JOIN page s
    ON s.is_seed
   AND s.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
  LEFT JOIN link l           ON l.source_page_id = s.id
  LEFT JOIN page d           ON d.id = l.destination_page_id
  LEFT JOIN page_status ps   ON ps.page_id = d.id
  LEFT JOIN filereference fr ON fr.source_page_id = d.id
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
    links = defaultdict(dict)
    for r in conn.execute(text(EVIDENCE_SQL)).mappings():
        per_record = links[r["ngmdb_id"]]
        if r["link_id"] is None:
            continue
        ev = per_record.get(r["link_id"])
        if ev is None:
            ev = per_record[r["link_id"]] = LinkEvidence(
                url=r["url"],
                page_status=r["page_status"],
                page_reason=r["page_reason"],
                evidence_url=r["evidence_url"],
                via_catalog=(r["anchor_text"] or "").startswith(CATALOG_ANCHOR_PREFIX),
            )
        if r["fr_status"] is not None:
            ev.files.append(FileEvidence(r["fr_status"], r["file_type"], r["failure_status"],
                                         r["last_error"]))
    return {k: list(v.values()) for k, v in links.items()}


def catalog_notes(conn):
    notes = defaultdict(list)
    rows = conn.execute(text("""
        SELECT ngmdb_id, extractor, method, note FROM catalog_match
         WHERE catalog_entry_id IS NULL
    """))
    for ngmdb_id, extractor, method, note in rows:
        notes[ngmdb_id].append(f"{extractor} {method}" + (f" ({note})" if note else ""))
    return notes


def cmd_rollup(args):
    engine = _engine()
    with engine.begin() as conn:
        evidence = gather_evidence(conn)
        notes = catalog_notes(conn)
        written = cleared = 0
        counts = defaultdict(int)
        for ngmdb_id, links in evidence.items():
            outcome = rollup_record(links, notes.get(ngmdb_id, ()))
            if outcome is None:
                result = conn.execute(
                    text("DELETE FROM record_status WHERE ngmdb_id = :id AND source = 'auto'"),
                    {"id": ngmdb_id},
                )
                cleared += result.rowcount or 0
                continue
            conn.execute(UPSERT_AUTO, {
                "ngmdb_id": ngmdb_id,
                "status": outcome.status,
                "reason": outcome.reason,
                "evidence_url": outcome.evidence_url,
            })
            counts[outcome.status] += 1
            written += 1
    log.info("records=%d auto statuses written=%d cleared=%d", len(evidence), written, cleared)
    for status, n in sorted(counts.items(), key=lambda x: -x[1]):
        log.info("  %-20s %d", status, n)


def cmd_load_manual(args):
    path = Path(args.csv)
    with path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    bad = [r for r in rows if r["status"] not in STATUSES]
    if bad:
        raise SystemExit(f"unknown status in {path}: {sorted({r['status'] for r in bad})}")
    engine = _engine()
    with engine.begin() as conn:
        known = {r[0] for r in conn.execute(text("SELECT ngmdb_id FROM ngmdb_item"))}
        loaded = 0
        for r in rows:
            ngmdb_id = int(r["ngmdb_id"])
            if ngmdb_id not in known:
                log.warning("skipping %s: not in ngmdb_item", ngmdb_id)
                continue
            conn.execute(UPSERT_MANUAL, {
                "ngmdb_id": ngmdb_id,
                "status": r["status"],
                "reason": r["reason"],
                "evidence_url": r.get("evidence_url") or None,
            })
            loaded += 1
    log.info("loaded %d manual statuses from %s", loaded, path)


def shared_generic_rows(conn):
    """filereference rows generic_html took from catalog/shared pages."""
    counts = {row[0]: row[1] for row in conn.execute(text(LINK_COUNTS_SQL))}
    rows = conn.execute(text("""
        SELECT fr.id, fr.status, p.id AS page_id, p.url
          FROM filereference fr
          JOIN page p ON p.id = fr.source_page_id
         WHERE fr.resolver = 'generic_html'
    """)).mappings().all()
    return [r for r in rows if is_catalog_page(r["url"], counts.get(r["page_id"], 0))]


def cmd_report(args):
    engine = _engine()
    with engine.connect() as conn:
        print("== records by triage_state")
        for state, n in conn.execute(text(
            "SELECT triage_state, count(*) FROM record_triage GROUP BY 1 ORDER BY 2 DESC"
        )):
            print(f"  {state:<22} {n}")

        print("\n== status by publisher (top 40)")
        for pub, status, src, n in conn.execute(text("""
            SELECT publisher, status, status_source, count(*)
              FROM record_triage WHERE status IS NOT NULL
             GROUP BY 1, 2, 3 ORDER BY 4 DESC LIMIT 40
        """)):
            print(f"  {n:>5}  {status:<20} {src:<6} {pub}")

        print("\n== catalog match rates")
        for extractor, total, matched in conn.execute(text("""
            SELECT extractor, count(*), count(catalog_entry_id)
              FROM catalog_match GROUP BY 1 ORDER BY 1
        """)):
            print(f"  {extractor:<22} {matched}/{total} ({matched / total:.0%})")

        untriaged = conn.execute(text(
            "SELECT count(*) FROM record_triage WHERE triage_state = 'untriaged'"
        )).scalar()
        violations = shared_generic_rows(conn)
        print("\n== acceptance")
        print(f"  records with neither a downloaded file nor a status: {untriaged}")
        print(f"  generic_html files from shared/catalog pages:        {len(violations)}")
        if violations:
            print("  (run `triage_status.py purge-shared-generic --yes` to remove them)")


def cmd_purge_shared_generic(args):
    engine = _engine()
    with engine.begin() as conn:
        rows = shared_generic_rows(conn)
        pages = sorted({r["url"] for r in rows})
        print(f"{len(rows)} generic_html filereference rows on {len(pages)} shared/catalog pages")
        for url in pages[:20]:
            print("  ", url)
        if not args.yes:
            print("dry run; pass --yes to delete (S3 objects are left in place)")
            return
        conn.execute(text("DELETE FROM filereference WHERE id = ANY(:ids)"),
                     {"ids": [r["id"] for r in rows]})
        print(f"deleted {len(rows)} rows; re-run resolve_links.py to mark the pages")


def cmd_probe(args):
    """Classify one URL the way resolve_links.py would, without the DB."""
    url = args.url
    session = polite_session()
    print(f"url:            {url}")
    print(f"robots allowed: {robots_allowed(url)}")
    item_id = arcgis_item_id(url)
    if item_id:
        outcome = check_arcgis_item(item_id, session)
        print(f"arcgis item:    {item_id} -> {outcome.status + ': ' + outcome.reason if outcome else 'live'}")
        if outcome:
            return
    if is_catalog_page(url, 0):
        print("catalog page:   yes (resolve_links.py would not run generic_html on it)")
    try:
        files = list(GenericHtmlResolver(session).resolve(url))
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
    sub.add_parser("rollup").set_defaults(func=cmd_rollup)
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
