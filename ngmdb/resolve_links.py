"""Link resolver worker.

Scans `page` rows that are reachable via a `link` from a seed fact page
and have no corresponding `filereference` yet, runs each URL through the
resolver chain, and writes resulting candidates as FileReference rows
with status='pending'. Downloads happen in a separate worker.

Pages that yield nothing get a `page_status` row explaining why (dead
link, WAF block, login wall, ...; see ngmdb/triage.py), and are skipped on
later runs unless --recheck is given.

Shared catalog pages (claimed by a catalog_match extractor, linked by >= 3
records, or hand-listed as generic) never go through generic_html, which
would attach every file on the page to every record linking it. They get
page_status 'needs_catalog_match' and are left to match_catalogs.py.

Re-runnable: inserting a duplicate URL is a no-op thanks to the unique
index on filereference.url.

Run:
    uv run python ngmdb/resolve_links.py [--recheck]
"""

import argparse
import logging
import os
import uuid

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from catalog_match import LINK_COUNTS_SQL, extractor_for, is_catalog_page
from ngmdb.http import polite_session
from ngmdb.resolvers.arcgis_rest import ArcGISRestResolver
from ngmdb.resolvers.azgs import AZGSResolver
from ngmdb.resolvers.direct_file import DirectFileResolver
from ngmdb.resolvers.generic_html import GenericHtmlResolver
from ngmdb.resolvers.handle import follow_handle, is_handle
from ngmdb.resolvers.sciencebase import ScienceBaseResolver
from ngmdb.triage import (
    Outcome,
    arcgis_item_id,
    check_arcgis_item,
    classify_exception,
    classify_url,
)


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
    DirectFileResolver(),
    GenericHtmlResolver(),
]


def iter_unresolved_pages(conn, after_id=None, batch_size=500, recheck=False):
    """Yield (page_id, url) for destination pages not yet promoted.

    Paginates by page.id so repeat calls advance instead of re-scanning
    the same URLs that no resolver matches. Pages that already have a
    page_status are skipped unless `recheck`.
    """
    result = conn.execute(
        text("""
            SELECT DISTINCT p.id, p.url
            FROM page p
            JOIN link l ON l.destination_page_id = p.id
            LEFT JOIN filereference fr ON fr.source_page_id = p.id
            LEFT JOIN page_status ps ON ps.page_id = p.id
            WHERE fr.id IS NULL
              AND (CAST(:recheck AS BOOLEAN) OR ps.page_id IS NULL)
              -- Casts so psycopg 3 (server-side binding) can type the params.
              AND (CAST(:after_id AS UUID) IS NULL OR p.id > CAST(:after_id AS UUID))
            ORDER BY p.id
            LIMIT :batch_size
        """),
        {"after_id": after_id, "batch_size": batch_size, "recheck": recheck},
    )
    return list(result)


def load_link_counts(conn):
    """destination page id -> number of distinct records linking it."""
    return {row[0]: row[1] for row in conn.execute(text(LINK_COUNTS_SQL))}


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


def set_page_status(conn, page_id, outcome: Outcome):
    conn.execute(
        text("""
            INSERT INTO page_status (page_id, status, reason, http_status, evidence_url, checked_at)
            VALUES (:page_id, :status, :reason, :http_status, :evidence_url, NOW())
            ON CONFLICT (page_id) DO UPDATE SET
                status = EXCLUDED.status,
                reason = EXCLUDED.reason,
                http_status = EXCLUDED.http_status,
                evidence_url = EXCLUDED.evidence_url,
                checked_at = NOW()
        """),
        {
            "page_id": page_id,
            "status": outcome.status,
            "reason": outcome.reason[:4000],
            "http_status": outcome.http_status,
            "evidence_url": outcome.evidence_url,
        },
    )


def clear_page_status(conn, page_id):
    conn.execute(text("DELETE FROM page_status WHERE page_id = :id"), {"id": page_id})


def catalog_outcome(url, n_records, generic):
    """Status for a shared/generic page; never creates files.

    With an extractor, match_catalogs.py fetches the catalog itself. Without
    one, the page is still fetched (but nothing is inserted) so a blocked or
    dead shared page is reported as such, not just as 'needs a matcher'.
    """
    shared = f"shared/generic page linked by {n_records or 0} record(s)"
    extractor = extractor_for(url)
    if extractor:
        return Outcome("needs_catalog_match", f"{shared}; catalog extractor '{extractor.name}'",
                       None, url)
    try:
        found = f"page lists {sum(1 for _ in generic.resolve(url))} file link(s)"
    except Exception as e:
        outcome = classify_exception(e, url)
        if outcome.status != "no_files":
            return Outcome(outcome.status, f"{outcome.reason} ({shared})", outcome.http_status,
                           outcome.evidence_url)
        found = outcome.reason
    return Outcome("needs_catalog_match", f"{shared}; {found}; no catalog extractor yet", None, url)


def resolve_page(conn, page_id, url, n_records, session):
    """Run one destination page through the chain. Returns files inserted."""
    target_url = url
    if is_handle(target_url):
        try:
            target_url = follow_handle(target_url)
        except Exception as e:
            log.warning("handle redirect failed on %s: %s", url, e)
            set_page_status(conn, page_id, classify_exception(e, url))
            return 0

    item_id = arcgis_item_id(target_url)
    if item_id:
        try:
            outcome = check_arcgis_item(item_id, session)
        except Exception as e:
            outcome = classify_exception(e, target_url)
        if outcome:
            set_page_status(conn, page_id, outcome)
            return 0

    # A login wall is a login wall even when many records share it (FGS).
    outcome = classify_url(target_url)
    if outcome:
        set_page_status(conn, page_id, outcome)
        return 0

    catalog = is_catalog_page(target_url, n_records)
    for resolver in RESOLVERS:
        if not resolver.matches(target_url):
            continue
        if catalog and resolver.name == GenericHtmlResolver.name:
            set_page_status(conn, page_id, catalog_outcome(target_url, n_records, resolver))
            return 0
        inserted = 0
        try:
            for candidate in resolver.resolve(target_url):
                insert_file_reference(conn, page_id, candidate)
                inserted += 1
        except Exception as e:
            outcome = classify_exception(e, target_url)
            if inserted == 0:
                log.info("%s on %s: %s", outcome.status, target_url, outcome.reason)
                set_page_status(conn, page_id, outcome)
                return 0
            log.warning("resolver %s failed part-way on %s: %s", resolver.name, target_url, e)
        if inserted == 0:
            set_page_status(conn, page_id, Outcome(
                "no_files", f"resolver {resolver.name} returned no files", None, target_url))
        else:
            clear_page_status(conn, page_id)
        return inserted

    scheme = target_url.split(":", 1)[0] if ":" in target_url else "?"
    set_page_status(conn, page_id, Outcome(
        "unreachable", f"no resolver for URL scheme '{scheme}'", None, target_url))
    return 0


def resolve_once(engine, after_id=None, batch_size=500, recheck=False, link_counts=None,
                 session=None):
    inserted = 0
    last_id = after_id
    session = session or polite_session()
    with engine.begin() as conn:
        if link_counts is None:
            link_counts = load_link_counts(conn)
        pages = iter_unresolved_pages(conn, after_id=after_id, batch_size=batch_size,
                                      recheck=recheck)
        for page_id, url in pages:
            last_id = page_id
            inserted += resolve_page(conn, page_id, url, link_counts.get(page_id, 0), session)
    return len(pages), inserted, last_id


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--recheck", action="store_true",
                        help="re-run pages that already have a page_status")
    args = parser.parse_args()

    connection = os.getenv("CONNECTION_STRING")
    if not connection:
        raise SystemExit("CONNECTION_STRING env var is required")
    engine = create_engine(connection)
    with engine.connect() as conn:
        link_counts = load_link_counts(conn)
    session = polite_session()

    total_scanned = 0
    total_inserted = 0
    cursor = None
    while True:
        scanned, inserted, cursor = resolve_once(
            engine, after_id=cursor, recheck=args.recheck, link_counts=link_counts,
            session=session,
        )
        total_scanned += scanned
        total_inserted += inserted
        log.info("batch: scanned=%d inserted=%d", scanned, inserted)
        if scanned == 0:
            break
    log.info("done. total scanned=%d inserted=%d", total_scanned, total_inserted)


if __name__ == "__main__":
    main()
