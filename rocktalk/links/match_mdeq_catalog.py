"""Catalog-match MDEQ records that link only the shared category listing (#37).

Four MDEQ records (OF-320 Yazoo City, OF-321 Tinsley, OF-322 Satartia,
OF-323 Greenwood) link `www.mdeq.ms.gov/geology_publication_categories/
open-file-reports/` instead of their own publication post. MDEQResolver
deliberately emits nothing for that page, because files attached to it
would fan out to every record that links it (see #9).

This script finds each record's post by OF number (parsed from
`ngmdb_item.series`) in the paginated listing and adds a
`seed page -> post page` link with anchor text `catalog match: MDEQ OF-NNN`.
The post is then an ordinary unresolved destination: `resolve_links.py`
runs MDEQResolver on it and the `dataset_file` view joins its files to
the right record only.

Records whose OF number can't be parsed or found are logged; they stay
attached to the category page with no files. When #9 lands its
`catalog_entry` / record-status tables, move this onto that framework.

Run (before resolve_links.py; idempotent):
    uv run python rocktalk/links/match_mdeq_catalog.py [--dry-run]
"""

import argparse
import logging
import os
import sys
import uuid
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

if __package__ in (
    None,
    "",
):  # run as rocktalk/links/match_mdeq_catalog.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rocktalk.resolvers.mdeq import (
    find_catalog_entries,
    is_category_page,
    of_number_from_series,
)

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("match_mdeq_catalog")

ANCHOR_PREFIX = "catalog match: MDEQ OF-"

RECORDS_SQL = text("""
    SELECT i.ngmdb_id, i.series, s.id AS seed_page_id, d.url AS category_url
      FROM ngmdb_item i
      JOIN page s ON s.is_seed
                 AND s.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
      JOIN link l ON l.source_page_id = s.id
      JOIN page d ON d.id = l.destination_page_id
     WHERE d.url ILIKE '%mdeq.ms.gov/geology_publication_categories/%'
     ORDER BY i.ngmdb_id
""")

UPSERT_PAGE_SQL = text("""
    INSERT INTO page (id, url, title, is_seed)
    VALUES (:id, :url, :title, FALSE)
    ON CONFLICT (url) DO UPDATE
        SET title = COALESCE(page.title, EXCLUDED.title),
            updated_at = NOW()
    RETURNING id
""")

INSERT_LINK_SQL = text("""
    INSERT INTO link (id, source_page_id, destination_page_id, anchor_text)
    VALUES (:id, :src, :dst, :anchor)
    ON CONFLICT (source_page_id, destination_page_id) DO NOTHING
""")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--dry-run", action="store_true", help="match and log, write nothing"
    )
    args = ap.parse_args()

    connection = os.getenv("CONNECTION_STRING")
    if not connection:
        raise SystemExit("CONNECTION_STRING env var is required")
    engine = create_engine(connection)

    with engine.connect() as conn:
        records = [
            r for r in conn.execute(RECORDS_SQL) if is_category_page(r.category_url)
        ]
    if not records:
        log.info("no MDEQ records link the category listing; nothing to do")
        return

    wanted = {}
    for r in records:
        n = of_number_from_series(r.series)
        if n is None:
            log.warning(
                "ngmdb %s: no OF number in series %r; left unmatched",
                r.ngmdb_id,
                r.series,
            )
            continue
        wanted.setdefault(n, []).append(r)

    start_url = records[0].category_url
    found = find_catalog_entries(start_url, wanted.keys())

    matched = 0
    with engine.begin() as conn:
        for n, recs in sorted(wanted.items()):
            entry = found.get(n)
            if entry is None:
                for r in recs:
                    log.warning(
                        "ngmdb %s: OF-%d not in MDEQ listing; left unmatched",
                        r.ngmdb_id,
                        n,
                    )
                continue
            for r in recs:
                log.info("ngmdb %s: OF-%d -> %s", r.ngmdb_id, n, entry.url)
                matched += 1
                if args.dry_run:
                    continue
                page_id = conn.execute(
                    UPSERT_PAGE_SQL,
                    {
                        "id": str(uuid.uuid4()),
                        "url": entry.url,
                        "title": entry.title[:512],
                    },
                ).scalar_one()
                conn.execute(
                    INSERT_LINK_SQL,
                    {
                        "id": str(uuid.uuid4()),
                        "src": r.seed_page_id,
                        "dst": page_id,
                        "anchor": f"{ANCHOR_PREFIX}{n}",
                    },
                )
    log.info(
        "matched %d of %d records%s",
        matched,
        len(records),
        " (dry run)" if args.dry_run else "",
    )


if __name__ == "__main__":
    main()
