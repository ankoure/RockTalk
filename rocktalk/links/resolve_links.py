"""Link resolver worker.

Scans `page` rows that are reachable via a `link` from a seed fact page
and have no corresponding `filereference` yet, runs each URL through the
resolver chain, and writes resulting candidates as FileReference rows
with status='pending'. Downloads happen in a separate worker.

Shared catalog pages (one page listing many publications) go through a
CatalogResolver instead: each seed page linking the catalog is matched
to one entry, only matched entries' files are inserted (tagged with
catalog_key), and every seed gets a catalog_match row (matched, or
unmatched with a reason). See rocktalk/resolvers/catalog.py.

Before dispatch, each URL is canonicalised:
  1. NGMDB `count_pub_refs.pl?url=` click wrappers are unwrapped.
  2. DOIs and handles are looked up to their registered landing URL,
     unless a host-specific resolver claims the identifier URL itself
     (e.g. UsgsPubsResolver for 10.3133 DOIs, DSpace 7 for known handle
     prefixes).
  3. Web-map-only targets (bbox-zoomed map viewers) are tagged and
     never resolved.
A resolver may answer that its URL only points elsewhere (an ArcGIS
Document Link item, #10) by raising FollowUrl; the new URL is
canonicalised and dispatched again, and the hop is recorded.
The final URL, the hops taken to reach it and the outcome are written
back to the destination page (`page.resolved_url`, `resolve_chain`,
`resolve_status`, `resolve_error`) so failures are queryable;
`page.url` keeps the original link target.

Every page that yields no files gets a classified `resolve_status` (the
issue #9 vocabulary in rocktalk/triage.py: dead_link, blocked, login_required,
paywalled, webmap_only, unreachable, no_files, needs_catalog_match) with the
reason in `resolve_error`, and is skipped on later runs unless --recheck.
Shared pages (linked by >= SHARED_PAGE_MIN_RECORDS records, or listed in
GENERIC_URL_PATTERNS) never get generic_html files: they are fetched only
to diagnose them, and marked `needs_catalog_match`.
triage_status.py rolls these up into one status per NGMDB record.

Re-runnable: inserting a duplicate URL is a no-op thanks to the unique
index on filereference.url (the page is still linked to the existing
row through page_filereference), catalog pages with catalog_match
rows are not picked up again (unless a seed linking one has no
catalog_match row yet: a link added later), and other pages that
produced no files are retried with --recheck.

After a resolver learns to find more (UsgsPubsResolver following
downloads directories, #14), `--rerun-resolver NAME` runs NAME's pages
again: the ones it already got files from, and the ones without files
whose URL it now claims. New files are added; nothing is removed.

Run:
    uv run python rocktalk/links/resolve_links.py [--recheck] [--rerun-resolver NAME]
        [--url-regex REGEX]

--url-regex limits the run to pages whose URL matches (PostgreSQL `~*`),
e.g. one publisher's pages while other sources' links stay unresolved.
"""

import argparse
import json
import logging
import re
import sys
import uuid
from pathlib import Path
from typing import NamedTuple, Optional

from dotenv import load_dotenv
from sqlalchemy import text

if __package__ in (
    None,
    "",
):  # run as rocktalk/links/resolve_links.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connect
from rocktalk.resolvers.arcgis_item import ArcGISItemResolver
from rocktalk.resolvers.arcgis_rest import ArcGISRestResolver
from rocktalk.resolvers.azlibrary import AZLibraryResolver
from rocktalk.resolvers.beg_store import BegStoreCatalogResolver, BegStoreResolver
from rocktalk.resolvers.box import BoxSharedLinkResolver
from rocktalk.resolvers.catalog import SeedRecord
from rocktalk.resolvers.cgs import CGSCatalogResolver, CGSDocumentResolver
from rocktalk.resolvers.colorado_gs import ColoradoPublicationResolver
from rocktalk.resolvers.dggs import DggsResolver
from rocktalk.resolvers.direct_file import DirectFileResolver
from rocktalk.resolvers.dogami import DogamiResolver
from rocktalk.resolvers.doi import follow_doi, is_doi
from rocktalk.resolvers.dspace7 import DSpace7Resolver
from rocktalk.resolvers.esploro import EsploroResolver
from rocktalk.resolvers.fgs import FgsResolver
from rocktalk.resolvers.generic_html import GenericHtmlResolver
from rocktalk.resolvers.gsa_alabama import GsaAlabamaCatalogResolver
from rocktalk.resolvers.handle import follow_handle, hop, is_handle
from rocktalk.resolvers.igs import IdahoResolver
from rocktalk.resolvers.indiana_dnr import IndianaDnrCatalogResolver
from rocktalk.resolvers.isgs import IsgsResolver
from rocktalk.resolvers.kgs import KgsResolver
from rocktalk.resolvers.kygs import KygsResolver
from rocktalk.resolvers.lgs_index import LgsIndexResolver
from rocktalk.resolvers.mbmg import MbmgResolver
from rocktalk.resolvers.mdeq import MDEQResolver
from rocktalk.resolvers.mgs import MGSQuadrangleCatalogResolver
from rocktalk.resolvers.mn_dnr_cga import MnDnrCgaCatalogResolver
from rocktalk.resolvers.nbmg import NbmgResolver
from rocktalk.resolvers.nebraska_csd import NebraskaCsdResolver
from rocktalk.resolvers.nmbgmr import NmbgmrResolver
from rocktalk.resolvers.nps_datastore import NpsDataStoreResolver
from rocktalk.resolvers.ogs import OgsOgqCatalogResolver, OgsOgqFileResolver
from rocktalk.resolvers.ojs import OjsResolver
from rocktalk.resolvers.pa_dcnr import PaDcnrResolver
from rocktalk.resolvers.scgs import SCGSPublicationsCatalogResolver
from rocktalk.resolvers.sciencebase import ScienceBaseResolver
from rocktalk.resolvers.sdgs import SdgsResolver
from rocktalk.resolvers.sniff import ContentTypeSniffer
from rocktalk.resolvers.ugs import UgsPubsResolver
from rocktalk.resolvers.unobtainable import UnobtainableResolver
from rocktalk.resolvers.usgs_pubs import UsgsPubsResolver
from rocktalk.resolvers.va_energy_store import VaEnergyStoreResolver
from rocktalk.resolvers.vermont import VermontCatalogResolver, VermontResolver
from rocktalk.resolvers.wgnhs import WgnhsResolver
from rocktalk.resolvers.wsgs import WsgsResolver
from rocktalk.resolvers.wvgs import WvgsCatalogResolver
from rocktalk.resolvers.wrappers import is_webmap_only, unwrap_ngmdb_wrapper
from rocktalk.resolvers.base import FollowUrl
from rocktalk.triage import Outcome, classify_exception, classify_url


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
    # Iowa GS (#42): claims 10.25820 DOIs, so they're not followed to the SPA.
    EsploroResolver(),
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
    # Kentucky GS: robots.txt disallows its pages and download folders, so
    # this refuses them unless KYGS_CRAWL_PERMITTED is set.
    KygsResolver(),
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
    BegStoreResolver(),
    WsgsResolver(),
    UsgsPubsResolver(),
    # Long tail A (#42): Indiana GWS journal galleys, Pennsylvania GS pages.
    OjsResolver(),
    PaDcnrResolver(),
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
    BegStoreCatalogResolver(),
    GsaAlabamaCatalogResolver(),
    MnDnrCgaCatalogResolver(),
    VermontCatalogResolver(),
    # West Virginia GES: GIS data sits behind a request form, so this only
    # gives each record its status (login_required / no_files).
    WvgsCatalogResolver(),
    # Colorado GS (#20): one publication per page, checked against each record.
    ColoradoPublicationResolver(),
]

# A destination linked by this many records is a shared page:
# generic_html would attach every file on it to all of them (#9).
SHARED_PAGE_MIN_RECORDS = 3

# Generic pages linked by fewer than SHARED_PAGE_MIN_RECORDS records: the
# hand-picked shared pages from the triage in issue #9.
GENERIC_URL_PATTERNS = (
    r"deq\.nc\.gov/.*/ncgs-publications/?$",  # 2 records
    r"^https?://(?:www\.)?floridadep\.gov/fgs/?$",  # 1 record
    # Pennsylvania GS publications-and-data landing page (#42), 1 record.
    r"^https?://(?:www\.)?dcnr\.pa\.gov/Geology/PublicationsAnddata/Pages/default\.aspx$",
)

# Wrapper -> DOI -> landing page is 2 hops; leave headroom, avoid loops.
MAX_HOPS = 5

# page.resolve_status is 'resolved' or one of triage.STATUSES.
STATUS_RESOLVED = "resolved"
STATUS_NO_FILES = "no_files"
STATUS_WEBMAP_ONLY = "webmap_only"
STATUS_SHARED_PAGE = "needs_catalog_match"


def is_shared_page(url: str, n_records: int) -> bool:
    return (n_records or 0) >= SHARED_PAGE_MIN_RECORDS or any(
        re.search(p, url or "", re.I) for p in GENERIC_URL_PATTERNS
    )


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
                raise ResolveError(
                    f"identifier lookup failed for {current}: {e}", chain
                ) from e
            continue
        return current, chain
    raise ResolveError(
        f"more than {MAX_HOPS} wrapper/identifier hops from {url}", chain
    )


class PageOutcome(NamedTuple):
    resolved_url: Optional[str]
    chain: list
    status: str
    candidates: list
    error: Optional[str]  # the reason, for any status but 'resolved'
    http_status: Optional[int] = None
    evidence_url: Optional[str] = None


class Dispatch(NamedTuple):
    status: str
    resolver: Optional[str]
    candidates: list
    error: Optional[str]
    http_status: Optional[int] = None
    evidence_url: Optional[str] = None
    # Set when the resolver handed back another URL to resolve instead.
    follow: Optional[FollowUrl] = None


def _failed(outcome: Outcome, resolver_name, suffix="") -> Dispatch:
    return Dispatch(
        outcome.status,
        resolver_name,
        [],
        outcome.reason + suffix,
        outcome.http_status,
        outcome.evidence_url,
    )


def _diagnose_shared(resolver, url, n_records) -> Dispatch:
    """Fetch a shared page to explain it, without creating any files.

    A blocked or dead shared page is reported as such, not just as
    'needs a catalog resolver'.
    """
    shared = f"shared page linked by {n_records or 0} record(s)"
    try:
        found = f"page lists {sum(1 for _ in resolver.resolve(url))} file link(s)"
    except Exception as e:
        outcome = classify_exception(e, url)
        if outcome.status != STATUS_NO_FILES:
            return _failed(outcome, resolver.name, f" ({shared})")
        found = outcome.reason
    return Dispatch(
        STATUS_SHARED_PAGE,
        resolver.name,
        [],
        f"{shared}; {found}; no catalog resolver yet",
        None,
        url,
    )


def dispatch(url: str, n_records: int = 1) -> Dispatch:
    """Run `url` through the resolver chain.

    Never raises for resolver failures: they come back classified
    (dead_link, blocked, ...; see rocktalk/triage.py) with the reason in
    `error`.
    """
    last_name = None
    for resolver in RESOLVERS:
        if not resolver.matches(url):
            continue
        last_name = resolver.name
        if isinstance(resolver, GenericHtmlResolver) and is_shared_page(url, n_records):
            return _diagnose_shared(resolver, url, n_records)
        try:
            candidates = list(resolver.resolve(url))
        except FollowUrl as f:
            return Dispatch("follow", resolver.name, [], None, follow=f)
        except Exception as e:
            return _failed(classify_exception(e, url), resolver.name)
        if candidates:
            return Dispatch(STATUS_RESOLVED, resolver.name, candidates, None)
        if resolver.exclusive:
            return Dispatch(
                STATUS_NO_FILES,
                resolver.name,
                [],
                f"resolver {resolver.name} returned no files",
                None,
                url,
            )
    if last_name is None:
        scheme = url.split(":", 1)[0] if ":" in url else "?"
        return Dispatch(
            "unreachable", None, [], f"no resolver for URL scheme '{scheme}'", None, url
        )
    return Dispatch(
        STATUS_NO_FILES, last_name, [], "no resolver produced files", None, url
    )


class PageRow(NamedTuple):
    id: object
    url: str
    n_records: int
    resolved_url: Optional[str] = None
    # Selected only because of --rerun-resolver; see wanted_for_rerun().
    rerun_only: bool = False
    has_rerun_files: bool = False


def iter_unresolved_pages(
    conn,
    after_id=None,
    batch_size=500,
    recheck=False,
    rerun_resolver=None,
    url_regex=None,
):
    """Return [PageRow] for destination pages not yet promoted.

    n_records is the number of distinct fact pages linking the
    destination. Paginates by page.id so repeat calls advance instead of
    re-scanning the same URLs that no resolver matches. Pages that already
    have a resolve_status are skipped unless `recheck`. `url_regex`
    keeps only pages whose URL matches it (case-insensitive).

    With `rerun_resolver`, pages that resolver already took files from,
    and pages without files that have a resolve_status, are returned too
    (`rerun_only`); wanted_for_rerun() narrows the latter to the URLs the
    resolver claims.

    A catalog page (one with catalog_match rows) comes back only when a
    seed links it that has no catalog_match row yet: a curated link added
    after the page was resolved (Colorado GS OF-14-14 to the OF-96-01 page,
    #20). Resolving it again upserts every seed's match.
    """
    result = conn.execute(
        text("""
            WITH cand AS (
                SELECT p.id, p.url, p.resolved_url, p.resolve_status,
                       EXISTS (SELECT 1 FROM page_filereference pf WHERE pf.page_id = p.id)
                           AS has_files,
                       CAST(:rerun AS TEXT) IS NOT NULL AND EXISTS (
                           SELECT 1 FROM page_filereference pf
                             JOIN filereference f ON f.id = pf.filereference_id
                            WHERE pf.page_id = p.id AND f.resolver = CAST(:rerun AS TEXT)
                       ) AS has_rerun_files,
                       EXISTS (
                           SELECT 1 FROM catalog_match cm WHERE cm.destination_page_id = p.id
                       ) AS is_catalog,
                       EXISTS (
                           SELECT 1 FROM link l JOIN page s ON s.id = l.source_page_id
                            WHERE l.destination_page_id = p.id AND s.is_seed
                              AND NOT EXISTS (
                                  SELECT 1 FROM catalog_match cm
                                   WHERE cm.destination_page_id = p.id
                                     AND cm.seed_page_id = l.source_page_id)
                       ) AS unmatched_seed
                  FROM page p
                 WHERE (CAST(:after_id AS UUID) IS NULL OR p.id > CAST(:after_id AS UUID))
                   AND (CAST(:url_regex AS TEXT) IS NULL OR p.url ~* CAST(:url_regex AS TEXT))
                   AND EXISTS (SELECT 1 FROM link l WHERE l.destination_page_id = p.id)
            )
            SELECT c.id, c.url,
                   (SELECT count(DISTINCT l.source_page_id) FROM link l
                     WHERE l.destination_page_id = c.id) AS n_records,
                   c.resolved_url,
                   NOT (c.is_catalog
                        OR (NOT c.has_files
                            AND (CAST(:recheck AS BOOLEAN) OR c.resolve_status IS NULL)))
                       AS rerun_only,
                   c.has_rerun_files
              FROM cand c
             WHERE (c.is_catalog AND c.unmatched_seed)
                OR (NOT c.is_catalog
                    AND ((NOT c.has_files
                          AND (CAST(:recheck AS BOOLEAN) OR c.resolve_status IS NULL))
                         OR c.has_rerun_files
                         OR (CAST(:rerun AS TEXT) IS NOT NULL AND NOT c.has_files)))
             ORDER BY c.id
             LIMIT :batch_size
        """),
        {
            "after_id": after_id,
            "batch_size": batch_size,
            "recheck": recheck,
            "rerun": rerun_resolver,
            "url_regex": url_regex,
        },
    )
    return [PageRow(*r) for r in result]


def wanted_for_rerun(row: PageRow, rerun_resolver) -> bool:
    """Whether a page selected for --rerun-resolver should be dispatched:
    it has files from that resolver, or the resolver claims its URL."""
    if not row.rerun_only:
        return True
    if row.has_rerun_files:
        return True
    resolver = next(
        (r for r in (*RESOLVERS, *CATALOG_RESOLVERS) if r.name == rerun_resolver), None
    )
    return bool(resolver) and any(
        resolver.matches(u) for u in (row.resolved_url, row.url) if u
    )


def insert_file_reference(conn, page_id, candidate):
    """Insert the file if it's new, and link it to this page either way.

    Several landing pages can resolve to one file (MBMG OF-441 maps A/B/C
    share one zip). The URL stays unique, and page_filereference holds
    every page that produced it.

    A catalog candidate for a URL the same resolver inserted before it was a
    catalog resolver (colorado_gs, #20) takes over that row's catalog_key,
    which the row lacked. Without a key the `dataset_file` view would still
    give the file to every record linking the page, matched or not.
    """
    conn.execute(
        text("""
            INSERT INTO filereference
                (id, url, source_page_id, file_type, resolver, catalog_key,
                 status, last_error)
            VALUES
                (:id, :url, :page_id, :file_type, :resolver, :catalog_key,
                 :status, :reason)
            ON CONFLICT (url) DO UPDATE
               SET catalog_key = EXCLUDED.catalog_key
             WHERE filereference.catalog_key IS NULL
               AND EXCLUDED.catalog_key IS NOT NULL
               AND filereference.resolver = EXCLUDED.resolver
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
            log.info(
                "catalog %s: seed %s unmatched: %s",
                resolver.name,
                match.seed_page_id,
                match.reason,
            )
    for candidate in result.candidates:
        insert_file_reference(conn, page_id, candidate)
    matched = sum(1 for m in result.matches if m.catalog_key)
    log.info(
        "catalog %s: %d/%d seeds matched, %d files",
        resolver.name,
        matched,
        len(result.matches),
        len(result.candidates),
    )
    return len(result.candidates)


def record_outcome(conn, page_id, outcome: PageOutcome):
    conn.execute(
        text("""
            UPDATE page
               SET resolved_url = :resolved_url,
                   resolve_chain = CAST(:chain AS JSONB),
                   resolve_status = :status,
                   resolve_error = :error,
                   resolve_http_status = :http_status,
                   resolve_evidence_url = :evidence_url,
                   resolved_at = NOW()
             WHERE id = :id
        """),
        {
            "id": page_id,
            "resolved_url": outcome.resolved_url,
            "chain": json.dumps(outcome.chain),
            "status": outcome.status,
            "error": outcome.error[:4000] if outcome.error else None,
            "http_status": outcome.http_status,
            "evidence_url": outcome.evidence_url,
        },
    )


def _identifier_failure(url, e: "ResolveError") -> PageOutcome:
    outcome = classify_exception(e.__cause__ or e, url)
    return PageOutcome(
        None,
        e.chain,
        outcome.status,
        [],
        str(e),
        outcome.http_status,
        outcome.evidence_url,
    )


def _precheck(target) -> Optional[Outcome]:
    """Verdicts that need no resolver: web maps and login URLs.

    Deleted/private ArcGIS items are classified by ArcGISItemResolver,
    which fetches the item JSON anyway.
    """
    if is_webmap_only(target):
        return Outcome(
            STATUS_WEBMAP_ONLY,
            "interactive map viewer, not a publication",
            None,
            target,
        )
    # A login wall is a login wall even when many records share it (FGS).
    return classify_url(target)


def _outcome_for(target, chain, n_records) -> PageOutcome:
    """Dispatch `target`, following any FollowUrl hops a resolver returns."""
    chain = list(chain)
    for _ in range(MAX_HOPS):
        pre = _precheck(target)
        if pre:
            return PageOutcome(
                target,
                chain,
                pre.status,
                [],
                pre.reason,
                pre.http_status,
                pre.evidence_url,
            )
        d = dispatch(target, n_records)
        if d.follow is None:
            return PageOutcome(
                target,
                chain,
                d.status,
                d.candidates,
                d.error,
                d.http_status,
                d.evidence_url,
            )
        chain.append(hop(d.follow.step, d.follow.url))
        try:
            target, more = canonicalize(d.follow.url)
        except ResolveError as e:
            e.chain = chain + e.chain
            return _identifier_failure(d.follow.url, e)
        chain.extend(more)
    return PageOutcome(
        target,
        chain,
        "unreachable",
        [],
        f"more than {MAX_HOPS} resolver hops from {chain[0]['url']}",
        None,
        target,
    )


def resolve_page(url: str, n_records: int) -> PageOutcome:
    """Canonicalise and dispatch a non-catalog page (no DB access)."""
    try:
        target, chain = canonicalize(url)
    except ResolveError as e:
        return _identifier_failure(url, e)
    return _outcome_for(target, chain, n_records)


def _resolve_catalog(engine, page_id, target, chain, catalog):
    with engine.begin() as conn:
        try:
            with conn.begin_nested():
                n = resolve_catalog_page(conn, page_id, target, catalog)
            # Per-record results (matched / unmatched + reason) are in catalog_match.
            outcome = PageOutcome(target, chain, STATUS_RESOLVED, [], None)
        except Exception as e:
            log.warning("catalog %s failed on %s: %s", catalog.name, target, e)
            n = 0
            o = classify_exception(e, target)
            outcome = PageOutcome(
                target,
                chain,
                o.status,
                [],
                f"{catalog.name}: {o.reason}",
                o.http_status,
                o.evidence_url,
            )
        record_outcome(conn, page_id, outcome)
    return n


def resolve_once(
    engine,
    after_id=None,
    batch_size=500,
    recheck=False,
    rerun_resolver=None,
    url_regex=None,
):
    inserted = 0
    last_id = after_id
    with engine.connect() as conn:
        pages = iter_unresolved_pages(
            conn,
            after_id=after_id,
            batch_size=batch_size,
            recheck=recheck,
            rerun_resolver=rerun_resolver,
            url_regex=url_regex,
        )
    # Network I/O happens outside any long transaction; each page commits
    # on its own so a crash mid-batch keeps the work already done.
    for row in pages:
        page_id, url, n_records = row.id, row.url, row.n_records
        last_id = page_id
        if not wanted_for_rerun(row, rerun_resolver):
            continue
        try:
            target, chain = canonicalize(url)
        except ResolveError as e:
            outcome = _identifier_failure(url, e)
        else:
            catalog = next((c for c in CATALOG_RESOLVERS if c.matches(target)), None)
            if catalog is not None:
                # Catalog matching needs the seeds from the DB, so it runs
                # inside the page's transaction.
                inserted += _resolve_catalog(engine, page_id, target, chain, catalog)
                continue
            outcome = _outcome_for(target, chain, n_records)
        if outcome.status != STATUS_RESOLVED:
            log.info("%s: %s (%s)", outcome.status, url, outcome.error)
        with engine.begin() as conn:
            for candidate in outcome.candidates:
                insert_file_reference(conn, page_id, candidate)
                inserted += 1
            record_outcome(conn, page_id, outcome)
    return len(pages), inserted, last_id


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--recheck",
        action="store_true",
        help="re-run pages that already have a resolve_status",
    )
    parser.add_argument(
        "--rerun-resolver",
        metavar="NAME",
        help="also re-run pages resolver NAME (e.g. usgs_pubs) got files "
        "from, and pages without files whose URL it claims; new "
        "files are added, none removed",
    )
    parser.add_argument(
        "--url-regex",
        metavar="REGEX",
        help="only pages whose URL matches REGEX (case-insensitive)",
    )
    args = parser.parse_args()
    if args.rerun_resolver and args.rerun_resolver not in {
        r.name for r in (*RESOLVERS, *CATALOG_RESOLVERS)
    }:
        parser.error(f"unknown resolver {args.rerun_resolver!r}")

    engine = connect.engine()

    total_scanned = 0
    total_inserted = 0
    cursor = None
    while True:
        scanned, inserted, cursor = resolve_once(
            engine,
            after_id=cursor,
            recheck=args.recheck,
            rerun_resolver=args.rerun_resolver,
            url_regex=args.url_regex,
        )
        total_scanned += scanned
        total_inserted += inserted
        log.info("batch: scanned=%d inserted=%d", scanned, inserted)
        if scanned == 0:
            break
    log.info("done. total scanned=%d inserted=%d", total_scanned, total_inserted)


if __name__ == "__main__":
    main()
