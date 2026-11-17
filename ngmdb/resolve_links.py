"""Link resolver worker.

Scans `page` rows that are reachable via a `link` from a seed fact page
and have no corresponding `filereference` yet, runs each URL through the
resolver chain, and writes resulting candidates as FileReference rows
with status='pending'. Downloads happen in a separate worker.

Re-runnable: inserting a duplicate URL is a no-op thanks to the unique
index on filereference.url; the page is still linked to the existing row
through page_filereference.
"""

import logging
import os
import uuid

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from ngmdb.resolvers.arcgis_rest import ArcGISRestResolver
from ngmdb.resolvers.azgs import AZGSResolver
from ngmdb.resolvers.direct_file import DirectFileResolver
from ngmdb.resolvers.generic_html import GenericHtmlResolver
from ngmdb.resolvers.handle import follow_handle, is_handle
from ngmdb.resolvers.mbmg import MbmgResolver
from ngmdb.resolvers.nps_datastore import NpsDataStoreResolver
from ngmdb.resolvers.sciencebase import ScienceBaseResolver


load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("resolve_links")


# Ordered: first matching resolver wins. More specific hosts go first;
# DirectFileResolver is last because it's the cheapest to match.
# Handle.net is handled separately (see resolve_once) — it redirects
# into one of these other hosts.
RESOLVERS = [
    ArcGISRestResolver(),
    ScienceBaseResolver(),
    AZGSResolver(),
    NpsDataStoreResolver(),
    MbmgResolver(),
    DirectFileResolver(),
    GenericHtmlResolver(),
]


def iter_unresolved_pages(conn, after_id=None, batch_size=500):
    """Yield (page_id, url) for destination pages not yet promoted.

    Paginates by page.id so repeat calls advance instead of re-scanning
    the same URLs that no resolver matches.
    """
    result = conn.execute(
        text("""
            SELECT DISTINCT p.id, p.url
            FROM page p
            JOIN link l ON l.destination_page_id = p.id
            LEFT JOIN page_filereference pf ON pf.page_id = p.id
            WHERE pf.page_id IS NULL
              AND (:after_id IS NULL OR p.id > CAST(:after_id AS UUID))
            ORDER BY p.id
            LIMIT :batch_size
        """),
        {"after_id": after_id, "batch_size": batch_size},
    )
    return list(result)


def insert_file_reference(conn, page_id, candidate):
    """Insert the file if it's new, and link it to this page either way.

    Several landing pages can resolve to one file (MBMG OF-441 maps A/B/C
    share one zip). The URL stays unique, and page_filereference holds
    every page that produced it.
    """
    conn.execute(
        text("""
            INSERT INTO filereference
                (id, url, source_page_id, file_type, resolver, status)
            VALUES
                (:id, :url, :page_id, :file_type, :resolver, 'pending')
            ON CONFLICT (url) DO NOTHING
        """),
        {
            "id": str(uuid.uuid4()),
            "url": candidate.url,
            "page_id": page_id,
            "file_type": candidate.file_type,
            "resolver": candidate.resolver,
        },
    )
    conn.execute(
        text("""
            INSERT INTO page_filereference (page_id, filereference_id)
            SELECT :page_id, id FROM filereference WHERE url = :url
            ON CONFLICT DO NOTHING
        """),
        {"page_id": page_id, "url": candidate.url},
    )


def resolve_once(engine, after_id=None, batch_size=500):
    inserted = 0
    last_id = after_id
    with engine.begin() as conn:
        pages = iter_unresolved_pages(conn, after_id=after_id, batch_size=batch_size)
        for page_id, url in pages:
            last_id = page_id
            target_url = url
            if is_handle(target_url):
                try:
                    target_url = follow_handle(target_url)
                except Exception as e:
                    log.warning("handle redirect failed on %s: %s", url, e)
                    continue
            for resolver in RESOLVERS:
                if not resolver.matches(target_url):
                    continue
                try:
                    for candidate in resolver.resolve(target_url):
                        insert_file_reference(conn, page_id, candidate)
                        inserted += 1
                except Exception as e:
                    log.warning("resolver %s failed on %s: %s", resolver.name, target_url, e)
                break
    return len(pages), inserted, last_id


def main():
    connection = os.getenv("CONNECTION_STRING")
    if not connection:
        raise SystemExit("CONNECTION_STRING env var is required")
    engine = create_engine(connection)

    total_scanned = 0
    total_inserted = 0
    cursor = None
    while True:
        scanned, inserted, cursor = resolve_once(engine, after_id=cursor)
        total_scanned += scanned
        total_inserted += inserted
        log.info("batch: scanned=%d inserted=%d", scanned, inserted)
        if scanned == 0:
            break
    log.info("done. total scanned=%d inserted=%d", total_scanned, total_inserted)


if __name__ == "__main__":
    main()
