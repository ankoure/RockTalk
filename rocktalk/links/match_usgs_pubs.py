"""Link USGS records that have no NGMDB link to their Pubs Warehouse record (#14).

23 USGS records' fact pages have no outbound link. Most are legacy-series
maps (MF, I, OF, SIM), and `ngmdb_item.series` names the publication
("Miscellaneous Field Studies Map MF-2354"), so the Pubs Warehouse indexId
follows from it (`mf2354`; usgs_pubs.index_id_from_series). The record is
fetched and accepted only if its title matches the NGMDB title
(usgs_pubs.titles_match). Each match adds a
`seed page -> pubs.usgs.gov/publication/<indexId>` link with anchor text
`catalog match: USGS Pubs <indexId>`; resolve_links.py then resolves it
with UsgsPubsResolver like any other link.

Records it can't place are logged and left with their `no_link` status.
The data releases among them (series "Data Release") are GeMS databases
NGMDB itself serves through a Cloudflare Turnstile form; their statuses
are hand-recorded in triage_manual.csv.

Run (before resolve_links.py; idempotent):
    uv run python rocktalk/links/match_usgs_pubs.py [--dry-run]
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
):  # run as rocktalk/links/match_usgs_pubs.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rocktalk.resolvers.usgs_pubs import (
    UsgsPubsResolver,
    index_id_from_series,
    titles_match,
)

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("match_usgs_pubs")

PUBLISHER = "U.S. Geological Survey"
ANCHOR_PREFIX = "catalog match: USGS Pubs "
PUBLICATION_URL = "https://pubs.usgs.gov/publication/{}"

RECORDS_SQL = text("""
    SELECT i.ngmdb_id, i.title, i.series, s.id AS seed_page_id
      FROM ngmdb_item i
      JOIN page s ON s.is_seed
                 AND s.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
     WHERE i.publisher = :publisher
       -- No link at all; a record matched on an earlier run has its
       -- catalog-match link and isn't picked up again.
       AND NOT EXISTS (SELECT 1 FROM link l WHERE l.source_page_id = s.id)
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


def match_record(resolver, title, series):
    """(indexId, Pubs title) for a record, or (None, reason)."""
    index_id = index_id_from_series(series)
    if not index_id:
        return None, f"no series number in {series!r}"
    record = resolver.fetch_record(index_id)
    if not record:
        return None, f"no Pubs Warehouse record {index_id}"
    pubs_title = record.get("title") or ""
    if not titles_match(title, pubs_title):
        return None, f"{index_id} is {pubs_title!r}, not this map"
    return index_id, pubs_title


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
        records = list(conn.execute(RECORDS_SQL, {"publisher": PUBLISHER}))
    resolver = UsgsPubsResolver()
    matched = 0
    with engine.begin() as conn:
        for r in records:
            index_id, detail = match_record(resolver, r.title, r.series)
            if index_id is None:
                log.info("ngmdb %s: unmatched: %s", r.ngmdb_id, detail)
                continue
            url = PUBLICATION_URL.format(index_id)
            log.info("ngmdb %s: %s -> %s", r.ngmdb_id, r.series, url)
            matched += 1
            if args.dry_run:
                continue
            page_id = conn.execute(
                UPSERT_PAGE_SQL,
                {"id": str(uuid.uuid4()), "url": url, "title": detail[:512]},
            ).scalar_one()
            conn.execute(
                INSERT_LINK_SQL,
                {
                    "id": str(uuid.uuid4()),
                    "src": r.seed_page_id,
                    "dst": page_id,
                    "anchor": f"{ANCHOR_PREFIX}{index_id}",
                },
            )
    log.info(
        "matched %d of %d unlinked %s records%s",
        matched,
        len(records),
        PUBLISHER,
        " (dry run)" if args.dry_run else "",
    )


if __name__ == "__main__":
    main()
