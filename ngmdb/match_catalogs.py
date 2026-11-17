"""Catalog matcher worker (issues #9, #21).

Some publishers' NGMDB links point at one shared catalog page (or at dead
per-item pages under it). The per-URL resolver chain can't tell which
entry belongs to which record, so `resolve_links.py` skips these URLs (see
`IndianaDnrResolver`). This worker handles them per record instead:

1. find seed (fact) pages that link into a known catalog,
2. fetch and parse the catalog once,
3. match each record to its entry (by title, then URL slug),
4. insert the entry's files as FileReference rows with
   source_page_id = the seed page (the `dataset_file` view picks them up
   directly), and
5. upsert a `catalog_match` row: matched, or unmatched with a reason.

Re-runnable: FileReference.url is unique and catalog_match is keyed by
(seed_page_id, catalog).

Catalogs so far:
- indiana_dnr_aqsys: Indiana DNR aquifer-systems county maps (#21)
"""

import logging
import os
import uuid
from dataclasses import dataclass
from typing import Callable

import requests
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from ngmdb.resolvers import indiana_dnr
from ngmdb.settings import USER_AGENT


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("match_catalogs")


@dataclass
class Catalog:
    name: str
    url: str
    # SQL ILIKE pattern that pre-filters destination URLs.
    url_like: str
    is_catalog_url: Callable[[str], bool]
    load: Callable[[requests.Session], dict]
    match: Callable[[str, list, dict], "indiana_dnr.Match"]
    # Which files of a matched entry to attach.
    candidates: Callable[["indiana_dnr.Match"], list]


CATALOGS = [
    Catalog(
        name=indiana_dnr.CATALOG,
        url=indiana_dnr.CATALOG_URL,
        url_like="%in.gov/dnr/water/ground-water-wells/assessment-maps-and-publications/aquifer-systems-mapping-%",
        is_catalog_url=indiana_dnr.is_catalog_url,
        load=lambda session: indiana_dnr.fetch_catalog(session=session),
        match=indiana_dnr.match_record,
        candidates=lambda m: m.entry.candidates(m.kind),
    ),
]


# Seed pages linking into a catalog, with the best available title:
# parsed fact-page metadata, then the backfilled dataset row, then the
# ngmdb_item catalog record.
SELECT_RECORDS = text("""
    SELECT s.id AS seed_page_id,
           COALESCE(MAX(m.value), MAX(d.title), MAX(i.title)) AS title,
           ARRAY_AGG(DISTINCT dst.url) AS link_urls
      FROM page s
      JOIN link l   ON l.source_page_id = s.id
      JOIN page dst ON dst.id = l.destination_page_id
      LEFT JOIN metadata m ON m.page_id = s.id AND m.key = 'title'
      LEFT JOIN dataset d  ON d.source_page_id = s.id AND d.source_layer IS NULL
      LEFT JOIN ngmdb_item i
             ON s.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
     WHERE dst.url ILIKE :url_like
     GROUP BY s.id
""")

INSERT_FILE = text("""
    INSERT INTO filereference (id, url, source_page_id, file_type, resolver, status)
    VALUES (:id, :url, :page_id, :file_type, :resolver, 'pending')
    ON CONFLICT (url) DO NOTHING
""")

UPSERT_MATCH = text("""
    INSERT INTO catalog_match
        (seed_page_id, catalog, catalog_url, entry_key, method, status, reason, checked_at)
    VALUES
        (:seed_page_id, :catalog, :catalog_url, :entry_key, :method, :status, :reason, NOW())
    ON CONFLICT (seed_page_id, catalog) DO UPDATE SET
        catalog_url = EXCLUDED.catalog_url,
        entry_key   = EXCLUDED.entry_key,
        method      = EXCLUDED.method,
        status      = EXCLUDED.status,
        reason      = EXCLUDED.reason,
        checked_at  = NOW()
""")


def plan(catalog, entries, records):
    """Pure matching step: yield (record, Match, [FileCandidate]) per record.

    `records` are mappings with seed_page_id, title, link_urls.
    """
    for rec in records:
        urls = [u for u in rec["link_urls"] or [] if catalog.is_catalog_url(u)]
        if not urls:
            continue
        m = catalog.match(rec["title"], urls, entries)
        files = catalog.candidates(m) if m.status == "matched" else []
        yield rec, m, files


def match_catalog(engine, catalog, session):
    with engine.connect() as conn:
        records = conn.execute(SELECT_RECORDS, {"url_like": catalog.url_like}).mappings().all()
    if not records:
        log.info("%s: no linked records", catalog.name)
        return 0, 0, 0

    entries = catalog.load(session)
    log.info("%s: %d records, %d catalog entries", catalog.name, len(records), len(entries))

    matched = unmatched = inserted = 0
    with engine.begin() as conn:
        for rec, m, files in plan(catalog, entries, records):
            for f in files:
                res = conn.execute(INSERT_FILE, {
                    "id": str(uuid.uuid4()),
                    "url": f.url,
                    "page_id": rec["seed_page_id"],
                    "file_type": f.file_type,
                    "resolver": f.resolver,
                })
                inserted += res.rowcount
            conn.execute(UPSERT_MATCH, {
                "seed_page_id": rec["seed_page_id"],
                "catalog": catalog.name,
                "catalog_url": catalog.url,
                "entry_key": m.entry.key if m.entry else None,
                "method": m.method,
                "status": m.status,
                "reason": m.reason,
            })
            if m.status == "matched":
                matched += 1
                if m.reason:
                    log.warning("%s: %s", rec["title"], m.reason)
            else:
                unmatched += 1
                log.warning("%s: unmatched: %s", rec["title"], m.reason)
    log.info("%s: matched=%d unmatched=%d files inserted=%d",
             catalog.name, matched, unmatched, inserted)
    return matched, unmatched, inserted


def main():
    connection = os.getenv("CONNECTION_STRING")
    if not connection:
        raise SystemExit("CONNECTION_STRING env var is required")
    engine = create_engine(connection)

    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT

    for catalog in CATALOGS:
        try:
            match_catalog(engine, catalog, session)
        except Exception as e:
            log.error("%s failed: %s", catalog.name, e)


if __name__ == "__main__":
    main()
