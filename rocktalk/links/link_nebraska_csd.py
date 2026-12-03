"""Link Nebraska CSD records to their STATEMAP quad folder (#29).

Of the 57 Nebraska records in NGMDB, 19 have no usable link:
- 12 have no link at all;
- 6 link `snr.unl.edu/data/geologysoils/STATEMAP/quadsearch.aspx`, and 1
  links `.../STATEMAP/index.aspx`. Both pages are 404, and they were
  shared search pages anyway;
- Marty's link `.../digitalgeologicmaps/Marty_Files/Marty_Quad.pdf` is
  dead. Its files are in the `Marty_SD` folder now.

For each record whose publisher is Nebraska CSD or the Nebraska
Geological Survey, this matches the quad name in the title to CSD's
StatemapQuads catalog (see resolvers/nebraska_csd.py). It then adds a
Link from the seed (fact) page to the quad folder,
`.../digitalgeologicmapscleaned/<Quad>/`, just as the spider does for
NGMDB's own links. `resolve_links.py` then expands that folder into the
quad's files.

A record already linked into its matched folder is left alone, since its
NGMDB link resolves to the same files. Stack-map records get the
`<Quad>_Stk` folder.

Idempotent: pages and links are upserted.

Run (from rocktalk/, like the other workers), before resolve_links.py:
    uv run python links/link_nebraska_csd.py [--dry-run]
"""

import argparse
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

if __package__ in (
    None,
    "",
):  # run as rocktalk/links/link_nebraska_csd.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rocktalk.pipelines import _upsert_link, _upsert_page
from rocktalk.resolvers.nebraska_csd import (
    build_index,
    fetch_catalog,
    folder_url,
    match_record,
    parse_url,
)


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("link_nebraska_csd")

PUBLISHERS = (
    "University of Nebraska Conservation and Survey Division",
    "Nebraska Geological Survey",
)
SEED_URL = "https://ngmdb.usgs.gov/Prodesc/proddesc_{ngmdb_id}.htm"
ANCHOR_TEXT = "CSD STATEMAP quad folder (catalog match)"


def plan_link(title: str, existing_urls, index):
    """Return (folder_url or None, note) for one record."""
    match = match_record(title, index)
    if match.folder is None:
        return None, f"{match.method}: {match.detail}"
    linked = {f.lower() for f, _ in filter(None, map(parse_url, existing_urls))}
    if match.folder.lower() in linked:
        return None, f"already linked into {match.folder}"
    return folder_url(match.folder), f"{match.method}: {match.folder}"


def load_records(conn):
    """[(ngmdb_id, title, seed_page_id, [destination urls])] for NE records."""
    rows = conn.execute(
        text("""
            SELECT i.ngmdb_id, i.title, p.id,
                   array_remove(array_agg(d.url), NULL) AS urls
            FROM ngmdb_item i
            LEFT JOIN page p
                   ON p.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
            LEFT JOIN link l ON l.source_page_id = p.id
            LEFT JOIN page d ON d.id = l.destination_page_id
            WHERE i.publisher = ANY(:publishers)
            GROUP BY i.ngmdb_id, i.title, p.id
            ORDER BY i.ngmdb_id
        """),
        {"publishers": list(PUBLISHERS)},
    )
    return [(r[0], r[1], r[2], list(r[3] or [])) for r in rows]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--dry-run", action="store_true", help="print the plan, write nothing"
    )
    args = ap.parse_args()

    connection = os.getenv("CONNECTION_STRING")
    if not connection:
        raise SystemExit("CONNECTION_STRING env var is required")
    engine = create_engine(connection)
    index = build_index(fetch_catalog())
    log.info("StatemapQuads: %d quad folders with products", len(index))

    counts = {"linked": 0, "skipped": 0, "no_seed": 0}
    with engine.begin() as conn:
        for ngmdb_id, title, seed_id, urls in load_records(conn):
            target, note = plan_link(title or "", urls, index)
            if target is None:
                log.info("%d: skip (%s)", ngmdb_id, note)
                counts["skipped"] += 1
                continue
            if seed_id is None:
                log.warning("%d: no seed page; crawl it first (%s)", ngmdb_id, note)
                counts["no_seed"] += 1
                continue
            log.info("%d: link %s (%s)", ngmdb_id, target, note)
            counts["linked"] += 1
            if args.dry_run:
                continue
            dest_id = _upsert_page(
                conn, url=target, title=None, crawl_run_id=None, is_seed=False
            )
            _upsert_link(
                conn,
                source_page_id=seed_id,
                destination_page_id=dest_id,
                anchor_text=ANCHOR_TEXT,
            )
    log.info("done%s: %s", " (dry run)" if args.dry_run else "", counts)


if __name__ == "__main__":
    main()
