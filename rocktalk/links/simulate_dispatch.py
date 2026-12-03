"""Dry-run the resolver dispatch and report links per resolver.

No resolver is executed and nothing is written. Each destination URL is
canonicalised (NGMDB wrappers are unwrapped statically) and assigned to
the first resolver that would handle it:

  - `sniff` when the URL is extensionless and matches a known download
    pattern; other extensionless URLs fall through to generic_html, as
    they would when the HEAD says "HTML"
  - `shared_page` when generic_html would run on a shared page (linked by
    >= SHARED_PAGE_MIN_RECORDS records or hand-listed; recorded as
    needs_catalog_match, see #9)

By default DOIs and handles are NOT looked up and are reported as
`doi (unfollowed)` / `handle (unfollowed)`. Pass --follow to resolve
them through the doi.org / hdl.handle.net APIs and then follow the
publisher's redirects, as resolve_links.py does (network; slow when
publishers are). --no-redirects does the API lookups only: fast, and
enough to pick a resolver unless a registered URL redirects to a
different host.

Input: destination pages from the DB (CONNECTION_STRING), weighted by
how many links point at them, or --urls FILE (one URL per line).

    uv run python rocktalk/links/simulate_dispatch.py [--follow | --no-redirects] [--urls FILE]
"""

import argparse
import os
import sys
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

if __package__ in (
    None,
    "",
):  # run as rocktalk/links/simulate_dispatch.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from links.resolve_links import (
    RESOLVERS,
    ResolveError,
    canonicalize,
    is_shared_page,
)
from rocktalk.resolvers.doi import is_doi
from rocktalk.resolvers.generic_html import GenericHtmlResolver
from rocktalk.resolvers.handle import is_handle
from rocktalk.resolvers.sniff import ContentTypeSniffer, looks_like_download
from rocktalk.resolvers.wrappers import is_webmap_only, unwrap_ngmdb_wrapper


def static_bucket(
    url: str, n_records: int, follow: bool, redirects: bool = True
) -> str:
    if follow:
        try:
            url, _ = canonicalize(url, redirects=redirects)
        except ResolveError:
            return "error (identifier)"
    else:
        url = unwrap_ngmdb_wrapper(url) or url
        if is_doi(url):
            return "doi (unfollowed)"
        if is_handle(url):
            return "handle (unfollowed)"
    if is_webmap_only(url):
        return "webmap_only"
    for resolver in RESOLVERS:
        if not resolver.matches(url):
            continue
        if isinstance(resolver, ContentTypeSniffer):
            if looks_like_download(url):
                return resolver.name
            continue
        if isinstance(resolver, GenericHtmlResolver) and is_shared_page(url, n_records):
            return "shared_page"
        return resolver.name
    return "none"


def load_from_db():
    from sqlalchemy import create_engine, text

    connection = os.getenv("CONNECTION_STRING")
    if not connection:
        raise SystemExit("CONNECTION_STRING env var is required (or pass --urls)")
    engine = create_engine(connection)
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
            SELECT p.url,
                   count(*) AS n_links,
                   count(DISTINCT l.source_page_id) AS n_records
              FROM page p
              JOIN link l ON l.destination_page_id = p.id
             GROUP BY p.url
        """)
        )
        return [(url, n_links, n_records) for url, n_links, n_records in rows]


def load_from_file(path):
    counts = Counter(line.strip() for line in open(path) if line.strip())
    # Without link sources, the number of occurrences stands in for records.
    return [(url, n, n) for url, n in counts.items()]


def main():
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument(
        "--follow",
        action="store_true",
        help="look up DOIs/handles and follow redirects (network)",
    )
    mode.add_argument(
        "--no-redirects",
        action="store_true",
        help="look up DOIs/handles via the APIs only; don't contact publishers",
    )
    ap.add_argument("--urls", help="file of URLs, one per line, instead of the DB")
    args = ap.parse_args()

    rows = load_from_file(args.urls) if args.urls else load_from_db()
    buckets = Counter()
    for url, n_links, n_records in rows:
        buckets[
            static_bucket(
                url,
                n_records,
                args.follow or args.no_redirects,
                redirects=not args.no_redirects,
            )
        ] += n_links

    total = sum(buckets.values())
    print("| resolver | links | % |\n|---|---:|---:|")
    for name, n in buckets.most_common():
        print(f"| `{name}` | {n:,} | {100 * n / total:.1f}% |")
    print(f"| **total** | **{total:,}** | |")


if __name__ == "__main__":
    main()
