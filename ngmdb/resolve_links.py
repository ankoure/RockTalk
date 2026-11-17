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

Re-runnable: inserting a duplicate URL is a no-op thanks to the unique
index on filereference.url (the page is still linked to the existing
row through page_filereference), and catalog pages with catalog_match
rows are not picked up again.
"""

import logging
import os
import uuid

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from ngmdb.resolvers.arcgis_item import ArcGISItemResolver
from ngmdb.resolvers.arcgis_rest import ArcGISRestResolver
from ngmdb.resolvers.azgs import AZGSResolver
from ngmdb.resolvers.base import Unobtainable
from ngmdb.resolvers.box import BoxSharedLinkResolver
from ngmdb.resolvers.catalog import SeedRecord
from ngmdb.resolvers.cgs import CGSCatalogResolver, CGSDocumentResolver
from ngmdb.resolvers.colorado_gs import CgsResolver
from ngmdb.resolvers.dggs import DggsResolver
from ngmdb.resolvers.direct_file import DirectFileResolver
from ngmdb.resolvers.dogami import DogamiResolver
from ngmdb.resolvers.doi import follow_doi, is_followable_doi
from ngmdb.resolvers.fgs import FgsResolver
from ngmdb.resolvers.dspace7 import DSpace7Resolver
from ngmdb.resolvers.generic_html import GenericHtmlResolver
from ngmdb.resolvers.handle import follow_handle, is_handle
from ngmdb.resolvers.igs import IdahoResolver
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
from ngmdb.resolvers.ugs import UgsPubsResolver
from ngmdb.resolvers.unobtainable import UnobtainableResolver
from ngmdb.resolvers.usgs_pubs import UsgsPubsResolver
from ngmdb.resolvers.va_energy_store import VaEnergyStoreResolver
from ngmdb.resolvers.vermont import VermontResolver
from ngmdb.resolvers.wgnhs import WgnhsResolver


load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("resolve_links")


# Ordered: first matching resolver wins. More specific hosts go first;
# DirectFileResolver is last because it's the cheapest to match.
# UnobtainableResolver comes first so its known dead ends never reach a
# network fetch.
# Handle.net and DOIs with a known prefix (doi.FOLLOW_PREFIXES) are
# followed first (see resolve_once): they redirect into one of these other
# hosts. Other DOIs reach the chain unfollowed, so resolvers can claim
# their own prefixes (e.g. UsgsPubsResolver maps 10.3133 DOIs to an
# indexId without a request).
# Handle.net is handled separately (see resolve_once) — it redirects
# into one of these other hosts, unless a resolver in HANDLE_RESOLVERS
# knows the handle prefix and can skip the redirect.
DSPACE7 = DSpace7Resolver()

RESOLVERS = [
    UnobtainableResolver(),
    ArcGISItemResolver(),
    ArcGISRestResolver(),
    DSPACE7,
    ScienceBaseResolver(),
    AZGSResolver(),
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
    GenericHtmlResolver(),
]

# Shared catalog pages. Checked before RESOLVERS so a catalog never falls
# through to GenericHtmlResolver (which would attach every file on it to
# every record linking it).
CATALOG_RESOLVERS = [
    MGSQuadrangleCatalogResolver(),
    OgsOgqCatalogResolver(),
    SCGSPublicationsCatalogResolver(),
    CGSCatalogResolver(),
]


# Resolvers that accept hdl.handle.net URLs directly (by handle prefix).
HANDLE_RESOLVERS = [DSPACE7]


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
              AND NOT EXISTS (
                  SELECT 1 FROM catalog_match cm WHERE cm.destination_page_id = p.id
              )
              AND (CAST(:after_id AS UUID) IS NULL OR p.id > CAST(:after_id AS UUID))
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


def resolve_once(engine, after_id=None, batch_size=500):
    inserted = 0
    last_id = after_id
    with engine.begin() as conn:
        pages = iter_unresolved_pages(conn, after_id=after_id, batch_size=batch_size)
        for page_id, url in pages:
            last_id = page_id
            target_url = url
            follow = (
                follow_handle if is_handle(target_url)
                else follow_doi if is_followable_doi(target_url)
                else None
            )
            if follow is not None:
            if is_handle(target_url) and not any(r.matches(target_url) for r in HANDLE_RESOLVERS):
                try:
                    target_url = follow(target_url)
                except Exception as e:
                    log.warning("redirect failed on %s: %s", url, e)
                    continue
            catalog = next((c for c in CATALOG_RESOLVERS if c.matches(target_url)), None)
            if catalog is not None:
                try:
                    with conn.begin_nested():
                        inserted += resolve_catalog_page(conn, page_id, target_url, catalog)
                except Exception as e:
                    log.warning("catalog %s failed on %s: %s", catalog.name, target_url, e)
                continue
            for resolver in RESOLVERS:
                if not resolver.matches(target_url):
                    continue
                try:
                    for candidate in resolver.resolve(target_url):
                        insert_file_reference(conn, page_id, candidate)
                        inserted += 1
                except Unobtainable as e:
                    # A final answer, not an error. Until issue #9 adds a
                    # status table, the log line is the record.
                    log.info(
                        "unobtainable [%s] via %s on %s: %s",
                        e.status, resolver.name, target_url, e.reason,
                    )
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
