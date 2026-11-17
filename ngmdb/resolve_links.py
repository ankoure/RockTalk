"""Link resolver worker.

Scans `page` rows that are reachable via a `link` from a seed fact page
and have no corresponding `filereference` yet, runs each URL through the
resolver chain, and writes resulting candidates as FileReference rows
with status='pending'. Downloads happen in a separate worker.

Before dispatch, each URL is canonicalised:
  1. NGMDB `count_pub_refs.pl?url=` click wrappers are unwrapped.
  2. DOIs and handles are looked up to their registered landing URL.
  3. Web-map-only targets (bbox-zoomed map viewers) are tagged and
     never resolved.
The final URL, the hops taken to reach it and the outcome are written
back to the destination page (`page.resolved_url`, `resolve_chain`,
`resolve_status`, `resolve_error`) so failures are queryable;
`page.url` keeps the original link target.

Re-runnable: inserting a duplicate URL is a no-op thanks to the unique
index on filereference.url, and pages that produced no files are
retried on the next run.
"""

import json
import logging
import os
import uuid
from typing import NamedTuple, Optional

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from ngmdb.resolvers.arcgis_rest import ArcGISRestResolver
from ngmdb.resolvers.direct_file import DirectFileResolver
from ngmdb.resolvers.doi import follow_doi, is_doi
from ngmdb.resolvers.dspace7 import DSpace7Resolver
from ngmdb.resolvers.generic_html import GenericHtmlResolver
from ngmdb.resolvers.handle import follow_handle, hop, is_handle
from ngmdb.resolvers.sciencebase import ScienceBaseResolver
from ngmdb.resolvers.sniff import ContentTypeSniffer
from ngmdb.resolvers.wrappers import is_webmap_only, unwrap_ngmdb_wrapper


load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("resolve_links")


# Ordered: the first matching *exclusive* resolver ends the chain.
# Host-specific resolvers go first, then direct files (cheapest), then
# the content-type sniffer for extensionless URLs (non-exclusive: if the
# URL isn't a file it falls through), and generic_html as a last resort.
RESOLVERS = [
    ArcGISRestResolver(),
    ScienceBaseResolver(),
    DSpace7Resolver(),
    DirectFileResolver(),
    ContentTypeSniffer(),
    GenericHtmlResolver(),
]

# A destination linked by this many records is a shared catalog page:
# generic_html would attach every file on it to all of them (#9).
SHARED_PAGE_MIN_RECORDS = 3

# Wrapper → DOI → landing page is 2 hops; leave headroom, avoid loops.
MAX_HOPS = 5

STATUS_RESOLVED = "resolved"
STATUS_NO_FILES = "no_files"
STATUS_WEBMAP_ONLY = "webmap_only"
STATUS_SHARED_PAGE = "shared_page"
STATUS_ERROR = "error"


class ResolveError(Exception):
    def __init__(self, message, chain):
        super().__init__(message)
        self.chain = chain


def canonicalize(url: str, redirects: bool = True):
    """Unwrap NGMDB wrappers and follow DOIs/handles to a landing URL.

    Returns (final_url, chain) where chain is the list of hops taken,
    e.g. [{"step": "unwrap", "url": …}, {"step": "doi", "url": …},
    {"step": "redirect", "url": …, "status": 200}]; empty if `url` was
    used as-is. redirects=False stops at the registered URL of a
    DOI/handle without contacting its host. Raises ResolveError (carrying the partial chain) if an
    identifier can't be resolved.
    """
    current = url
    chain = []
    for _ in range(MAX_HOPS):
        unwrapped = unwrap_ngmdb_wrapper(current)
        if unwrapped:
            current = unwrapped
            chain.append(hop("unwrap", current))
            continue
        try:
            if is_doi(current):
                current = follow_doi(current, chain, redirects)
                continue
            if is_handle(current):
                current = follow_handle(current, chain, redirects)
                continue
        except Exception as e:
            raise ResolveError(f"identifier lookup failed for {current}: {e}", chain) from e
        return current, chain
    raise ResolveError(f"more than {MAX_HOPS} wrapper/identifier hops from {url}", chain)


class PageOutcome(NamedTuple):
    resolved_url: Optional[str]
    chain: list
    status: str
    candidates: list
    error: Optional[str]


def dispatch(url: str, n_records: int = 1):
    """Run `url` through the resolver chain.

    Returns (status, resolver_name, candidates, error). Never raises for
    resolver failures; they come back as status='error'.
    """
    last_name = None
    for resolver in RESOLVERS:
        if not resolver.matches(url):
            continue
        last_name = resolver.name
        if isinstance(resolver, GenericHtmlResolver) and n_records >= SHARED_PAGE_MIN_RECORDS:
            return STATUS_SHARED_PAGE, resolver.name, [], f"linked by {n_records} records"
        try:
            candidates = list(resolver.resolve(url))
        except Exception as e:
            return STATUS_ERROR, resolver.name, [], f"{resolver.name}: {e}"
        if candidates:
            return STATUS_RESOLVED, resolver.name, candidates, None
        if resolver.exclusive:
            break
    return STATUS_NO_FILES, last_name, [], None


def iter_unresolved_pages(conn, after_id=None, batch_size=500):
    """Return [(page_id, url, n_records)] for destination pages not yet promoted.

    n_records is the number of distinct fact pages linking the
    destination. Paginates by page.id so repeat calls advance instead of
    re-scanning the same URLs that no resolver matches.
    """
    result = conn.execute(
        text("""
            SELECT p.id, p.url, count(DISTINCT l.source_page_id) AS n_records
            FROM page p
            JOIN link l ON l.destination_page_id = p.id
            WHERE NOT EXISTS (
                    SELECT 1 FROM filereference fr WHERE fr.source_page_id = p.id
                  )
              AND (:after_id IS NULL OR p.id > CAST(:after_id AS UUID))
            GROUP BY p.id, p.url
            ORDER BY p.id
            LIMIT :batch_size
        """),
        {"after_id": after_id, "batch_size": batch_size},
    )
    return list(result)


def insert_file_reference(conn, page_id, candidate) -> int:
    result = conn.execute(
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
    return result.rowcount


def record_outcome(conn, page_id, outcome: PageOutcome):
    conn.execute(
        text("""
            UPDATE page
               SET resolved_url = :resolved_url,
                   resolve_chain = CAST(:chain AS JSONB),
                   resolve_status = :status,
                   resolve_error = :error,
                   resolved_at = NOW()
             WHERE id = :id
        """),
        {
            "id": page_id,
            "resolved_url": outcome.resolved_url,
            "chain": json.dumps(outcome.chain),
            "status": outcome.status,
            "error": outcome.error[:4000] if outcome.error else None,
        },
    )


def resolve_page(url: str, n_records: int) -> PageOutcome:
    try:
        target, chain = canonicalize(url)
    except ResolveError as e:
        return PageOutcome(None, e.chain, STATUS_ERROR, [], str(e))
    if is_webmap_only(target):
        return PageOutcome(target, chain, STATUS_WEBMAP_ONLY, [], None)
    status, _, candidates, error = dispatch(target, n_records)
    return PageOutcome(target, chain, status, candidates, error)


def resolve_once(engine, after_id=None, batch_size=500):
    inserted = 0
    last_id = after_id
    with engine.connect() as conn:
        pages = iter_unresolved_pages(conn, after_id=after_id, batch_size=batch_size)
    # Network I/O happens outside any transaction; each page commits on
    # its own so a crash mid-batch keeps the work already done.
    for page_id, url, n_records in pages:
        last_id = page_id
        outcome = resolve_page(url, n_records)
        if outcome.error:
            log.warning("%s: %s (%s)", outcome.status, url, outcome.error)
        with engine.begin() as conn:
            for candidate in outcome.candidates:
                inserted += insert_file_reference(conn, page_id, candidate)
            record_outcome(conn, page_id, outcome)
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
