"""Match records that link shared catalog pages to their own files (issue #9).

For each extractor in catalog_match.EXTRACTORS:
  1. fetch and parse its catalog page into `catalog_entry` rows
  2. find the records whose fact page links a URL the extractor handles
  3. match them (series number -> quad/county name -> fuzzy title)
  4. write `catalog_match` (NULL entry = unmatched/ambiguous, the manual list)
  5. give each matched record its own files: a Page per file URL, a Link
     from the record's seed page (anchor 'catalog:<extractor> <role>') and
     a pending FileReference (resolver 'catalog:<extractor>')

Step 5 is what keeps files per-record: the dataset_file view and the
download worker see them exactly like files the fact page linked directly.

Run:
    uv run python ngmdb/match_catalogs.py [--extractor NAME] [--html FILE]
                                          [--dry-run] [--unmatched-csv PATH]
"""

import argparse
import csv
import json
import logging
import os
import sys
import uuid

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from catalog_match import EXTRACTORS, get_extractor
from catalog_match.base import Record
from catalog_match.matcher import match_records, summarize
from ngmdb.http import polite_session, robots_allowed


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("match_catalogs")

_TIMEOUT = (10, 60)

RECORDS_SQL = """
SELECT DISTINCT i.ngmdb_id, i.title, i.series, i.map_scale, s.id AS seed_page_id, d.url
  FROM ngmdb_item i
  JOIN page s
    ON s.is_seed
   AND s.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
  JOIN link l ON l.source_page_id = s.id
  JOIN page d ON d.id = l.destination_page_id
"""


def fetch_catalog(extractor, session):
    url = extractor.catalog_url
    if not robots_allowed(url):
        raise RuntimeError(f"robots.txt disallows {url}")
    r = session.get(url, timeout=_TIMEOUT)
    r.raise_for_status()
    return r.text, r.url


def records_for(conn, extractor):
    """Records whose seed page links a URL this extractor handles."""
    out = {}
    for row in conn.execute(text(RECORDS_SQL)).mappings():
        if extractor.handles(row["url"]) and row["ngmdb_id"] not in out:
            out[row["ngmdb_id"]] = row
    return out


def upsert_entries(conn, extractor, entries, catalog_url):
    ids = {}
    for e in entries:
        row = conn.execute(text("""
            INSERT INTO catalog_entry (id, extractor, entry_key, catalog_url, series_number,
                                       place_names, scale, title, files, fetched_at)
            VALUES (:id, :extractor, :key, :catalog_url, :series, :places, :scale, :title,
                    CAST(:files AS JSONB), NOW())
            ON CONFLICT (extractor, entry_key) DO UPDATE SET
                catalog_url = EXCLUDED.catalog_url,
                series_number = EXCLUDED.series_number,
                place_names = EXCLUDED.place_names,
                scale = EXCLUDED.scale,
                title = EXCLUDED.title,
                files = EXCLUDED.files,
                fetched_at = NOW()
            RETURNING id
        """), {
            "id": str(uuid.uuid4()),
            "extractor": extractor.name,
            "key": e.key,
            "catalog_url": catalog_url,
            "series": e.series,
            "places": list(e.places),
            "scale": e.scale,
            "title": e.title,
            "files": json.dumps([f.__dict__ for f in e.files]),
        }).fetchone()
        ids[e.key] = row[0]
    # Entries that disappeared from the catalog (their matches cascade away).
    conn.execute(text("""
        DELETE FROM catalog_entry WHERE extractor = :extractor AND NOT (entry_key = ANY(:keys))
    """), {"extractor": extractor.name, "keys": list(ids)})
    return ids


def write_match(conn, extractor, m, entry_id):
    conn.execute(text("""
        INSERT INTO catalog_match (ngmdb_id, extractor, catalog_entry_id, method, score, note,
                                   matched_at)
        VALUES (:ngmdb_id, :extractor, :entry_id, :method, :score, :note, NOW())
        ON CONFLICT (ngmdb_id, extractor) DO UPDATE SET
            catalog_entry_id = EXCLUDED.catalog_entry_id,
            method = EXCLUDED.method,
            score = EXCLUDED.score,
            note = EXCLUDED.note,
            matched_at = NOW()
    """), {
        "ngmdb_id": m.record.ngmdb_id,
        "extractor": extractor.name,
        "entry_id": entry_id,
        "method": m.method,
        "score": m.score,
        "note": m.note,
    })


def attach_files(conn, extractor, seed_page_id, entry):
    """Seed page -> Link -> Page(file url) -> pending FileReference, per file."""
    added = 0
    for f in entry.files:
        page_id = conn.execute(text("""
            INSERT INTO page (id, url, is_seed) VALUES (:id, :url, FALSE)
            ON CONFLICT (url) DO UPDATE SET updated_at = NOW()
            RETURNING id
        """), {"id": str(uuid.uuid4()), "url": f.url}).fetchone()[0]
        anchor = f"catalog:{extractor.name} {entry.key} {f.role or ''}".strip()[:512]
        conn.execute(text("""
            INSERT INTO link (id, source_page_id, destination_page_id, anchor_text)
            VALUES (:id, :src, :dst, :anchor)
            ON CONFLICT (source_page_id, destination_page_id) DO NOTHING
        """), {"id": str(uuid.uuid4()), "src": seed_page_id, "dst": page_id, "anchor": anchor})
        result = conn.execute(text("""
            INSERT INTO filereference (id, url, source_page_id, file_type, resolver, status)
            VALUES (:id, :url, :page_id, :file_type, :resolver, 'pending')
            ON CONFLICT (url) DO NOTHING
        """), {
            "id": str(uuid.uuid4()),
            "url": f.url,
            "page_id": page_id,
            "file_type": f.file_type,
            "resolver": f"catalog:{extractor.name}",
        })
        added += result.rowcount or 0
    return added


def run_extractor(engine, extractor, html=None, base_url=None, dry_run=False, session=None):
    if html is None:
        html, base_url = fetch_catalog(extractor, session or polite_session())
    base_url = base_url or extractor.catalog_url
    entries = extractor.parse(html, base_url)
    by_key = {e.key: e for e in entries}

    with engine.connect() as conn:
        rows = records_for(conn, extractor)
    records = [Record(r["ngmdb_id"], r["title"], r["series"], r["map_scale"])
               for r in rows.values()]
    matches = match_records(extractor, records, entries)
    summary = summarize(matches)
    summary["entries"] = len(entries)
    if dry_run:
        return matches, summary

    with engine.begin() as conn:
        entry_ids = upsert_entries(conn, extractor, entries, base_url)
        files_added = 0
        for m in matches:
            entry_id = entry_ids[m.entry.key] if m.entry else None
            write_match(conn, extractor, m, entry_id)
            if m.entry:
                files_added += attach_files(conn, extractor, rows[m.record.ngmdb_id]["seed_page_id"],
                                            by_key[m.entry.key])
        summary["files_added"] = files_added
    return matches, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--extractor", action="append",
                        help="run only this extractor (repeatable); default: all")
    parser.add_argument("--html", help="parse this saved copy instead of fetching (one extractor)")
    parser.add_argument("--dry-run", action="store_true", help="match and report; write nothing")
    parser.add_argument("--unmatched-csv", help="write unmatched/ambiguous records here")
    args = parser.parse_args()

    extractors = [get_extractor(n) for n in args.extractor] if args.extractor else list(EXTRACTORS)
    if args.html and len(extractors) != 1:
        raise SystemExit("--html needs exactly one --extractor")

    connection = os.getenv("CONNECTION_STRING")
    if not connection:
        raise SystemExit("CONNECTION_STRING env var is required")
    engine = create_engine(connection)
    session = polite_session()

    unmatched = []
    for extractor in extractors:
        html = open(args.html).read() if args.html else None
        try:
            matches, summary = run_extractor(engine, extractor, html=html,
                                             dry_run=args.dry_run, session=session)
        except Exception as e:
            log.error("%s: %s", extractor.name, e)
            continue
        log.info("%s: %s", extractor.name, summary)
        unmatched += [(extractor.name, m) for m in matches if m.entry is None]

    if args.unmatched_csv:
        out = open(args.unmatched_csv, "w", newline="")
    else:
        out = sys.stdout
        if unmatched:
            print("\nunmatched / ambiguous (manual review):")
    w = csv.writer(out)
    if args.unmatched_csv or unmatched:
        w.writerow(["extractor", "ngmdb_id", "method", "note", "series", "title"])
    for name, m in unmatched:
        w.writerow([name, m.record.ngmdb_id, m.method, m.note or "", m.record.series or "",
                    m.record.title or ""])
    if args.unmatched_csv:
        out.close()
        log.info("wrote %d unmatched records to %s", len(unmatched), args.unmatched_csv)


if __name__ == "__main__":
    main()
