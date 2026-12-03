"""Catalog-match Florida Geological Survey records to public files (#25).

67 FGS records share one destination, a floridadep.gov login form; the
other two link the FGS home page and a DOI that opens a Qlik app.
`FgsResolver` makes all three emit nothing (see `rocktalk/resolvers/fgs.py`).

This script parses each record's series from `ngmdb_item.series`
(`Open-File Map Series 58`, `Map Series 146`, `Report of Investigations
123`), looks the files up in the directory listings on
`publicfiles.dep.state.fl.us`, and adds a `seed page -> file page` link
per file with anchor text `catalog match: FGS <series>`. Each file page
is then an ordinary unresolved destination: `resolve_links.py` hands
PDFs/TIFs to `direct_file` and the MS146 ArcGIS layer to `arcgis_rest`,
and the `dataset_file` view joins the files to the right record only.

Records whose series can't be parsed or found are logged as unmatched.
When #9 lands its `catalog_entry` / record-status tables, move this onto
that framework.

Run (before resolve_links.py; idempotent):
    uv run python rocktalk/links/match_fgs_catalog.py [--dry-run]
"""

import argparse
import logging
import os
import sys
import uuid
from pathlib import Path
from urllib.parse import unquote, urlparse

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

if __package__ in (
    None,
    "",
):  # run as rocktalk/links/match_fgs_catalog.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rocktalk.resolvers.fgs import FgsCatalog, is_fgs_landing, match_record

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("match_fgs_catalog")

ANCHOR_PREFIX = "catalog match: FGS "

RECORDS_SQL = text("""
    SELECT DISTINCT i.ngmdb_id, i.series, i.title, s.id AS seed_page_id, d.url AS dest_url
      FROM ngmdb_item i
      JOIN page s ON s.is_seed
                 AND s.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
      JOIN link l ON l.source_page_id = s.id
      JOIN page d ON d.id = l.destination_page_id
     WHERE d.url ILIKE '%floridadep.gov%' OR d.url ILIKE '%doi.org/10.35256/%'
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


def _title_for(url):
    path = urlparse(url).path.rstrip("/")
    return unquote(path.rsplit("/", 1)[-1])[:512]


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
        rows = [r for r in conn.execute(RECORDS_SQL) if is_fgs_landing(r.dest_url)]
    # A record may link more than one FGS landing page; match it once.
    records = {r.ngmdb_id: r for r in rows}
    if not records:
        log.info("no records link FGS landing pages; nothing to do")
        return

    catalog = FgsCatalog()
    matched = files = 0
    with engine.begin() as conn:
        for r in records.values():
            m = match_record(catalog, r.ngmdb_id, r.series, r.title)
            if not m.urls:
                log.warning("ngmdb %s: %s; left unmatched", r.ngmdb_id, m.reason)
                continue
            matched += 1
            files += len(m.urls)
            log.info("ngmdb %s: %s -> %d file(s)", r.ngmdb_id, m.series, len(m.urls))
            if args.dry_run:
                for url in m.urls:
                    log.info("    %s", url)
                continue
            for url in m.urls:
                page_id = conn.execute(
                    UPSERT_PAGE_SQL,
                    {"id": str(uuid.uuid4()), "url": url, "title": _title_for(url)},
                ).scalar_one()
                conn.execute(
                    INSERT_LINK_SQL,
                    {
                        "id": str(uuid.uuid4()),
                        "src": r.seed_page_id,
                        "dst": page_id,
                        "anchor": f"{ANCHOR_PREFIX}{m.series}"[:512],
                    },
                )
    log.info(
        "matched %d of %d records, %d file links%s",
        matched,
        len(records),
        files,
        " (dry run)" if args.dry_run else "",
    )


if __name__ == "__main__":
    main()
