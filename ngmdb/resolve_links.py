"""Link resolver worker.

Scans `page` rows that are reachable via a `link` from a seed fact page
and have no corresponding `filereference` yet, runs each URL through the
resolver chain, and writes resulting candidates as FileReference rows
with status='pending'. Downloads happen in a separate worker.

Shared catalog pages (one page listing many publications) go through a
CatalogResolver instead: each seed page linking the catalog is matched
to one entry, only matched entries' files are inserted (tagged with
catalog_key), and every seed gets a catalog_match row (matched, or
unmatched with a reason). See ngmdb/resolvers/catalog.py.

Before dispatch, each URL is canonicalised:
  1. NGMDB `count_pub_refs.pl?url=` click wrappers are unwrapped.
  2. DOIs and handles are looked up to their registered landing URL,
     unless a host-specific resolver claims the identifier URL itself
     (e.g. UsgsPubsResolver for 10.3133 DOIs, DSpace 7 for known handle
     prefixes).
  3. Web-map-only targets (bbox-zoomed map viewers) are tagged and
     never resolved.
The final URL, the hops taken to reach it and the outcome are written
back to the destination page (`page.resolved_url`, `resolve_chain`,
`resolve_status`, `resolve_error`) so failures are queryable;
`page.url` keeps the original link target.

Re-runnable: inserting a duplicate URL is a no-op thanks to the unique
index on filereference.url (the page is still linked to the existing
row through page_filereference), catalog pages with catalog_match
rows are not picked up again, and other pages that produced no files
are retried on the next run.
"""

import json
import logging
import os
import uuid
from typing import NamedTuple, Optional

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from ngmdb.resolvers.arcgis_item import ArcGISItemResolver
from ngmdb.resolvers.arcgis_rest import ArcGISRestResolver
from ngmdb.resolvers.azlibrary import AZLibraryResolver
from ngmdb.resolvers.base import Unobtainable
from ngmdb.resolvers.box import BoxSharedLinkResolver
from ngmdb.resolvers.catalog import SeedRecord
from ngmdb.resolvers.cgs import CGSCatalogResolver, CGSDocumentResolver
from ngmdb.resolvers.colorado_gs import CgsResolver
from ngmdb.resolvers.dggs import DggsResolver
from ngmdb.resolvers.direct_file import DirectFileResolver
from ngmdb.resolvers.dogami import DogamiResolver
from ngmdb.resolvers.doi import follow_doi, is_doi
from ngmdb.resolvers.dspace7 import DSpace7Resolver
from ngmdb.resolvers.fgs import FgsResolver
from ngmdb.resolvers.generic_html import GenericHtmlResolver
from ngmdb.resolvers.handle import follow_handle, hop, is_handle
from ngmdb.resolvers.igs import IdahoResolver
from ngmdb.resolvers.indiana_dnr import IndianaDnrCatalogResolver
from ngmdb.resolvers.isgs import IsgsResolver
from ngmdb.resolvers.kgs import KgsResolver
from ngmdb.resolvers.lgs_index import LgsIndexResolver
from ngmdb.resolvers.mbmg import MbmgResolver
from ngmdb.resolvers.mdeq import MDEQResolver
from ngmdb.resolvers.mgs import MGSQuadrangleCatalogResolver
from ngmdb.resolvers.nbmg import NbmgResolver
from ngmdb.resolvers.nebraska_csd import NebraskaCsdResolver
from ngmdb.resolvers.nmbgmr import NmbgmrResolver
from ngmdb.resolvers.nps_datastore import NpsDataStoreResolver
from ngmdb.resolvers.ogs import OgsOgqCatalogResolver, OgsOgqFileResolver
from ngmdb.resolvers.scgs import SCGSPublicationsCatalogResolver
from ngmdb.resolvers.sciencebase import ScienceBaseResolver
from ngmdb.resolvers.sdgs import SdgsResolver
from ngmdb.resolvers.sniff import ContentTypeSniffer
from ngmdb.resolvers.ugs import UgsPubsResolver
from ngmdb.resolvers.unobtainable import UnobtainableResolver
from ngmdb.resolvers.usgs_pubs import UsgsPubsResolver
from ngmdb.resolvers.va_energy_store import VaEnergyStoreResolver
from ngmdb.resolvers.vermont import VermontResolver
from ngmdb.resolvers.wgnhs import WgnhsResolver
from ngmdb.resolvers.wrappers import is_webmap_only, unwrap_ngmdb_wrapper


load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("resolve_links")


# Ordered: the first matching *exclusive* resolver ends the chain.
# Host-specific resolvers go first, then direct files (cheapest), then
# the content-type sniffer for extensionless URLs (non-exclusive: if the
# URL isn't a file it falls through), and generic_html as a last resort.
# UnobtainableResolver comes first so its known dead ends never reach a
# network fetch.
DSPACE7 = DSpace7Resolver()

RESOLVERS = [
    UnobtainableResolver(),
    ArcGISItemResolver(),
    ArcGISRestResolver(),
    DSPACE7,
    ScienceBaseResolver(),
    AZLibraryResolver(),
    NpsDataStoreResolver(),
    OgsOgqFileResolver(),  # before DirectFile: adds the entry's GIS zip
    CGSDocumentResolver(),
    IdahoResolver(),
    MDEQResolver(),
    VaEnergyStoreResolver(),
    NmbgmrResolver(),
    UgsPubsResolver(),
    NbmgResolver(),
    DogamiResolver(),
    KgsResolver(),
    WgnhsResolver(),
    FgsResolver(),
    # Dead www.sdgs.usd.edu links -> sddenr.net; must precede DirectFile.
    SdgsResolver(),
    IsgsResolver(),
    VermontResolver(),
    # Dead lsu.edu/lgs/maps/*.pdf|zip links; must precede DirectFileResolver.
    LgsIndexResolver(),
    BoxSharedLinkResolver(),
    MbmgResolver(),
    NebraskaCsdResolver(),
    DggsResolver(),
    CgsResolver(),
    UsgsPubsResolver(),
    DirectFileResolver(),
    ContentTypeSniffer(),
    GenericHtmlResolver(),
]

# The catch-all tail of RESOLVERS. Only the host-specific resolvers before
# it may claim a DOI/handle URL and so stop canonicalize() from following it.
_GENERIC_RESOLVERS = (DirectFileResolver, ContentTypeSniffer, GenericHtmlResolver)

# Shared catalog pages. Checked before RESOLVERS so a catalog never falls
# through to GenericHtmlResolver (which would attach every file on it to
# every record linking it).
CATALOG_RESOLVERS = [
    MGSQuadrangleCatalogResolver(),
    OgsOgqCatalogResolver(),
    SCGSPublicationsCatalogResolver(),
    CGSCatalogResolver(),
    IndianaDnrCatalogResolver(),
]

# A destination linked by this many records is a shared page:
# generic_html would attach every file on it to all of them (#9).
SHARED_PAGE_MIN_RECORDS = 3

# Wrapper -> DOI -> landing page is 2 hops; leave headroom, avoid loops.
MAX_HOPS = 5

STATUS_RESOLVED = "resolved"
STATUS_NO_FILES = "no_files"
STATUS_WEBMAP_ONLY = "webmap_only"
STATUS_SHARED_PAGE = "shared_page"
STATUS_UNOBTAINABLE = "unobtainable"
STATUS_ERROR = "error"


class ResolveError(Exception):
    def __init__(self, message, chain):
        super().__init__(message)
        self.chain = chain


def claims_identifier(url: str) -> bool:
    """True if a host-specific resolver handles this DOI/handle URL itself."""
    if any(c.matches(url) for c in CATALOG_RESOLVERS):
        return True
    return any(
        r.matches(url) for r in RESOLVERS if not isinstance(r, _GENERIC_RESOLVERS)
    )


def canonicalize(url: str, redirects: bool = True):
    """Unwrap NGMDB wrappers and follow DOIs/handles to a landing URL.

    Returns (final_url, chain) where chain is the list of hops taken,
    e.g. [{"step": "unwrap", "url": ...}, {"step": "doi", "url": ...},
    {"step": "redirect", "url": ..., "status": 200}]; empty if `url` was
    used as-is. A DOI/handle that a host-specific resolver claims is not
    followed. redirects=False stops at the registered URL of a DOI/handle
    without contacting its host. Raises ResolveError (carrying the
    partial chain) if an identifier can't be resolved.
    """
    current = url
    chain = []
    for _ in range(MAX_HOPS):
        unwrapped = unwrap_ngmdb_wrapper(current)
        if unwrapped:
            current = unwrapped
            chain.append(hop("unwrap", current))
            continue
        if (is_doi(current) or is_handle(current)) and not claims_identifier(current):
            follow = follow_doi if is_doi(current) else follow_handle
            try:
                current = follow(current, chain, redirects)
            except Exception as e:
                raise ResolveError(f"identifier lookup failed for {current}: {e}", chain) from e
            continue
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
    resolver failures; they come back as status='error' (or
    'unobtainable' for a resolver's final "no free file here").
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
        except Unobtainable as e:
            return STATUS_UNOBTAINABLE, resolver.name, [], f"{e.status}: {e.reason}"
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
            LEFT JOIN page_filereference pf ON pf.page_id = p.id
            WHERE pf.page_id IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM catalog_match cm WHERE cm.destination_page_id = p.id
              )
              AND (CAST(:after_id AS UUID) IS NULL OR p.id > CAST(:after_id AS UUID))
            GROUP BY p.id, p.url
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
                (id, url, source_page_id, file_type, resolver, catalog_key,
                 status, last_error)
            VALUES
                (:id, :url, :page_id, :file_type, :resolver, :catalog_key,
                 :status, :reason)
            ON CONFLICT (url) DO NOTHING
        """),
        {
            "id": str(uuid.uuid4()),
            "url": candidate.url,
            "page_id": page_id,
            "file_type": candidate.file_type,
            "resolver": candidate.resolver,
            "catalog_key": candidate.catalog_key,
            "status": candidate.status,
            "reason": candidate.reason,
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


def _int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def seeds_linking(conn, page_id):
    """SeedRecords for every seed fact page that links `page_id`.

    Prefers the parsed fact-page metadata, falling back to the NGMDB
    catalog API record in ngmdb_item (same rule as backfill_datasets).
    """
    rows = conn.execute(
        text("""
            SELECT s.id,
                   COALESCE(mt.value, i.title)  AS title,
                   COALESCE(ms.value, i.series) AS series,
                   COALESCE(my.value, i.publication_year::text) AS year
              FROM link l
              JOIN page s ON s.id = l.source_page_id
              LEFT JOIN metadata mt ON mt.page_id = s.id AND mt.key = 'title'
              LEFT JOIN metadata ms ON ms.page_id = s.id AND ms.key = 'series'
              LEFT JOIN metadata my ON my.page_id = s.id AND my.key = 'publication_date'
              LEFT JOIN ngmdb_item i
                     ON s.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
             WHERE l.destination_page_id = :page_id
               AND s.is_seed
        """),
        {"page_id": page_id},
    )
    return [
        SeedRecord(seed_page_id=r[0], title=r[1], series=r[2], year=_int_or_none(r[3]))
        for r in rows
    ]


def upsert_catalog_match(conn, page_id, resolver_name, match):
    conn.execute(
        text("""
            INSERT INTO catalog_match
                (id, seed_page_id, destination_page_id, resolver,
                 catalog_key, status, method, reason)
            VALUES
                (:id, :seed, :dest, :resolver, :key, :status, :method, :reason)
            ON CONFLICT (seed_page_id, destination_page_id) DO UPDATE
               SET resolver = EXCLUDED.resolver,
                   catalog_key = EXCLUDED.catalog_key,
                   status = EXCLUDED.status,
                   method = EXCLUDED.method,
                   reason = EXCLUDED.reason,
                   updated_at = NOW()
        """),
        {
            "id": str(uuid.uuid4()),
            "seed": match.seed_page_id,
            "dest": page_id,
            "resolver": resolver_name,
            "key": match.catalog_key,
            "status": match.status,
            "method": match.method,
            "reason": match.reason,
        },
    )


def resolve_catalog_page(conn, page_id, url, resolver):
    """Match seeds to catalog entries; return the number of files inserted."""
    seeds = seeds_linking(conn, page_id)
    result = resolver.resolve_catalog(url, seeds)
    for match in result.matches:
        upsert_catalog_match(conn, page_id, resolver.name, match)
        if match.catalog_key is None:
            log.info("catalog %s: seed %s unmatched: %s", resolver.name, match.seed_page_id, match.reason)
    for candidate in result.candidates:
        insert_file_reference(conn, page_id, candidate)
    matched = sum(1 for m in result.matches if m.catalog_key)
    log.info("catalog %s: %d/%d seeds matched, %d files",
             resolver.name, matched, len(result.matches), len(result.candidates))
    return len(result.candidates)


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


def _outcome_for(target, chain, n_records) -> PageOutcome:
    if is_webmap_only(target):
        return PageOutcome(target, chain, STATUS_WEBMAP_ONLY, [], None)
    status, _, candidates, error = dispatch(target, n_records)
    return PageOutcome(target, chain, status, candidates, error)


def resolve_page(url: str, n_records: int) -> PageOutcome:
    """Canonicalise and dispatch a non-catalog page (no DB access)."""
    try:
        target, chain = canonicalize(url)
    except ResolveError as e:
        return PageOutcome(None, e.chain, STATUS_ERROR, [], str(e))
    return _outcome_for(target, chain, n_records)


def _resolve_catalog(engine, page_id, target, chain, catalog):
    with engine.begin() as conn:
        try:
            with conn.begin_nested():
                n = resolve_catalog_page(conn, page_id, target, catalog)
            outcome = PageOutcome(
                target, chain, STATUS_RESOLVED if n else STATUS_NO_FILES, [], None
            )
        except Exception as e:
            log.warning("catalog %s failed on %s: %s", catalog.name, target, e)
            n = 0
            outcome = PageOutcome(target, chain, STATUS_ERROR, [], f"{catalog.name}: {e}")
        record_outcome(conn, page_id, outcome)
    return n


def resolve_once(engine, after_id=None, batch_size=500):
    inserted = 0
    last_id = after_id
    with engine.connect() as conn:
        pages = iter_unresolved_pages(conn, after_id=after_id, batch_size=batch_size)
    # Network I/O happens outside any long transaction; each page commits
    # on its own so a crash mid-batch keeps the work already done.
    for page_id, url, n_records in pages:
        last_id = page_id
        try:
            target, chain = canonicalize(url)
        except ResolveError as e:
            outcome = PageOutcome(None, e.chain, STATUS_ERROR, [], str(e))
        else:
            catalog = next((c for c in CATALOG_RESOLVERS if c.matches(target)), None)
            if catalog is not None:
                # Catalog matching needs the seeds from the DB, so it runs
                # inside the page's transaction.
                inserted += _resolve_catalog(engine, page_id, target, chain, catalog)
                continue
            outcome = _outcome_for(target, chain, n_records)
        if outcome.status == STATUS_UNOBTAINABLE:
            log.info("unobtainable: %s (%s)", url, outcome.error)
        elif outcome.error:
            log.warning("%s: %s (%s)", outcome.status, url, outcome.error)
        with engine.begin() as conn:
            for candidate in outcome.candidates:
                insert_file_reference(conn, page_id, candidate)
                inserted += 1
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
