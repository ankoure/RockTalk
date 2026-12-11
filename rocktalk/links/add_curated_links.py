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

Every CSV is applied unless ``--csv`` names some: a source's run then
leaves the other sources' rows (perhaps not yet reviewed) alone.

Run (from rocktalk/, like the other workers):
    uv run python links/add_curated_links.py [--csv colorado_gs.csv ...]
"""

import argparse
import csv
import logging
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import text

if __package__ in (
    None,
    "",
):  # run as rocktalk/links/add_curated_links.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connect
from rocktalk.parsers.ngmdb import NGMDB_FACTPAGE_URL
from rocktalk.pipelines import upsert_link, upsert_page


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("add_curated_links")

CURATED_DIR = Path(__file__).resolve().parent / "curated_links"
FIELDS = ("ngmdb_id", "url", "anchor_text", "evidence")


def load_rows(directory: Path = CURATED_DIR, names: list[str] | None = None):
    """Yield validated row dicts from every CSV in `directory`, or only from
    the files `names` (ValueError when one is not there)."""
    paths = sorted(directory.glob("*.csv"))
    if names:
        missing = sorted(set(names) - {p.name for p in paths})
        if missing:
            raise ValueError(f"no such curated link file: {', '.join(missing)}")
        paths = [p for p in paths if p.name in names]
    for path in paths:
        # Not csvio.read_rows: the header is checked exactly, and a file with
        # a header and no rows has no first row to check. utf-8-sig, as there:
        # a spreadsheet's byte-order mark is not part of the first column's name.
        with path.open(newline="", encoding="utf-8-sig") as f:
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


def main(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--csv",
        action="append",
        metavar="NAME",
        help="apply only this file of curated_links/ (repeatable), e.g. colorado_gs.csv",
    )
    args = ap.parse_args(argv)
    rows = list(load_rows(names=args.csv))  # every file is checked before any write
    engine = connect.engine()

    added = missing = 0
    with engine.begin() as conn:
        for row in rows:
            seed_id = conn.execute(
                text("SELECT id FROM page WHERE url = :u"),
                {"u": NGMDB_FACTPAGE_URL.format(ngmdb_id=row["ngmdb_id"])},
            ).scalar()
            if seed_id is None:
                log.warning(
                    "%s: no seed page for ngmdb_id %d; crawl it first",
                    row["source"],
                    row["ngmdb_id"],
                )
                missing += 1
                continue
            dest_id = upsert_page(conn, url=row["url"])
            upsert_link(
                conn,
                source_page_id=seed_id,
                destination_page_id=dest_id,
                anchor_text=row["anchor_text"],
            )
            added += 1
    log.info("done. linked=%d missing_seed=%d", added, missing)


if __name__ == "__main__":
    main()
