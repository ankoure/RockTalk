"""Link resolver worker.

Scans `page` rows that are reachable via a `link` from a seed fact page
and have no corresponding `filereference` yet, runs each URL through the
resolver chain, and writes resulting candidates as FileReference rows
with status='pending'. Downloads happen in a separate worker.

Re-runnable: inserting a duplicate URL is a no-op thanks to the unique
index on filereference.url.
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
from ngmdb.resolvers.handle import follow_handle, is_doi, is_handle
from ngmdb.resolvers.nps_datastore import NpsDataStoreResolver
from ngmdb.resolvers.sciencebase import ScienceBaseResolver
from ngmdb.resolvers.usgs_pubs import UsgsPubsResolver


load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("resolve_links")


# Ordered: first matching resolver wins. More specific hosts go first;
# DirectFileResolver is last because it's the cheapest to match.
# Handle.net and DOIs are handled separately (see resolve_once): they
# redirect into one of these other hosts. USGS Pubs DOIs (10.3133) are the
# exception; UsgsPubsResolver maps them to an indexId without a request.
RESOLVERS = [
    ArcGISRestResolver(),
    ScienceBaseResolver(),
    AZGSResolver(),
    NpsDataStoreResolver(),
    UsgsPubsResolver(),
    DirectFileResolver(),
    GenericHtmlResolver(),
]


_USGS_PUBS = next(r for r in RESOLVERS if isinstance(r, UsgsPubsResolver))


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
            LEFT JOIN filereference fr ON fr.source_page_id = p.id
            WHERE fr.id IS NULL
              AND (:after_id IS NULL OR p.id > CAST(:after_id AS UUID))
            ORDER BY p.id
            LIMIT :batch_size
        """),
        {"after_id": after_id, "batch_size": batch_size},
    )
    return list(result)


def insert_file_reference(conn, page_id, candidate):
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


def resolve_once(engine, after_id=None, batch_size=500):
    inserted = 0
    last_id = after_id
    with engine.begin() as conn:
        pages = iter_unresolved_pages(conn, after_id=after_id, batch_size=batch_size)
        for page_id, url in pages:
            last_id = page_id
            target_url = url
            needs_redirect = is_handle(target_url) or (
                is_doi(target_url) and not _USGS_PUBS.matches(target_url)
            )
            if needs_redirect:
                try:
                    target_url = follow_handle(target_url)
                except Exception as e:
                    log.warning("redirect failed on %s: %s", url, e)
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
