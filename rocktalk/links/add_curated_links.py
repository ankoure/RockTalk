"""Attach hand-verified source links to NGMDB records.

Some records have no NGMDB link, link only to a homepage, or are missing
the GIS data that the publisher hosts somewhere NGMDB doesn't point to.
Each CSV in `curated_links/` lists extra links found by hand, with
the evidence behind each match:

    ngmdb_id,url,anchor_text,evidence

For each row this adds a Link from the record's seed (fact) page to a
shell Page for `url`, exactly as the spider does for NGMDB's own links.
`resolve_links.py` then resolves them like any other link, and the
`dataset_file` view joins the files to the dataset.

Idempotent: pages and links are upserted. Rows whose seed page hasn't
been crawled yet are reported and skipped; re-run after the crawl.

Run (from rocktalk/, like the other workers):
    uv run python links/add_curated_links.py
"""

import csv
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

if __package__ in (
    None,
    "",
):  # run as rocktalk/links/add_curated_links.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rocktalk.pipelines import _upsert_link, _upsert_page


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("add_curated_links")

CURATED_DIR = Path(__file__).resolve().parent / "curated_links"
SEED_URL = "https://ngmdb.usgs.gov/Prodesc/proddesc_{ngmdb_id}.htm"
FIELDS = ("ngmdb_id", "url", "anchor_text", "evidence")


def load_rows(directory: Path = CURATED_DIR):
    """Yield validated row dicts from every CSV in `directory`."""
    for path in sorted(directory.glob("*.csv")):
        with path.open(newline="") as f:
            reader = csv.DictReader(f)
            if tuple(reader.fieldnames or ()) != FIELDS:
                raise ValueError(f"{path.name}: header must be {','.join(FIELDS)}")
            for lineno, row in enumerate(reader, start=2):
                if not row["url"].startswith(("http://", "https://")):
                    raise ValueError(f"{path.name}:{lineno}: bad url {row['url']!r}")
                if not row["evidence"].strip():
                    raise ValueError(f"{path.name}:{lineno}: evidence is required")
                yield {
                    "source": path.name,
                    "ngmdb_id": int(row["ngmdb_id"]),
                    "url": row["url"].strip(),
                    "anchor_text": row["anchor_text"].strip() or None,
                }


def main():
    connection = os.getenv("CONNECTION_STRING")
    if not connection:
        raise SystemExit("CONNECTION_STRING env var is required")
    engine = create_engine(connection)

    added = missing = 0
    with engine.begin() as conn:
        for row in load_rows():
            seed_id = conn.execute(
                text("SELECT id FROM page WHERE url = :u"),
                {"u": SEED_URL.format(ngmdb_id=row["ngmdb_id"])},
            ).scalar()
            if seed_id is None:
                log.warning(
                    "%s: no seed page for ngmdb_id %d; crawl it first",
                    row["source"],
                    row["ngmdb_id"],
                )
                missing += 1
                continue
            dest_id = _upsert_page(
                conn,
                url=row["url"],
                title=None,
                crawl_run_id=None,
                is_seed=False,
            )
            _upsert_link(
                conn,
                source_page_id=seed_id,
                destination_page_id=dest_id,
                anchor_text=row["anchor_text"],
            )
            added += 1
    log.info("done. linked=%d missing_seed=%d", added, missing)


if __name__ == "__main__":
    main()
