"""Seed the `ngmdb_item` table from the NGMDB catalog search API.

The USGS spider reads its start URLs from `ngmdb_item.ngmdb_id`, so this
must run before `run_spiders.py` on a fresh database. Replaces the old
setup_db_entries.ipynb notebook.

Query: catalog entries tagged with the surficial-geology theme
(geologictheme=geolgensur) that have GIS data (format=gis). The API
returns 100 rows per page and reports the total in filter.total_count.
The notebook also sent publisher_list=usgs, but the API ignores it
(results include state surveys and the total is unchanged), so it is
omitted here.

Idempotent: re-running refreshes the catalog fields of existing rows.

Run:
    uv run python rocktalk/links/seed_ngmdb_items.py
"""

import logging
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv
from sqlalchemy import text

if __package__ in (
    None,
    "",
):  # run as rocktalk/links/seed_ngmdb_items.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connect

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("seed_ngmdb_items")

SEARCH_URL = "https://ngmdb.usgs.gov/ngm-bin/ngm_search_json.pl"
SEARCH_PARAMS = {"geologictheme": "geolgensur", "format": "gis"}
PAGE_SIZE = 100  # fixed by the API; `start` is a 1-based row offset
PAGE_DELAY_S = 1.0
_TIMEOUT = (10, 60)

UPSERT_SQL = text("""
    INSERT INTO ngmdb_item (ngmdb_id, title, authors, publisher, series,
                            publication_year, map_scale, parent_id)
    VALUES (:ngmdb_id, :title, :authors, :publisher, :series,
            :publication_year, :map_scale, :parent_id)
    ON CONFLICT (ngmdb_id) DO UPDATE SET
        title = EXCLUDED.title,
        authors = EXCLUDED.authors,
        publisher = EXCLUDED.publisher,
        series = EXCLUDED.series,
        publication_year = EXCLUDED.publication_year,
        map_scale = EXCLUDED.map_scale,
        parent_id = EXCLUDED.parent_id,
        updated_at = NOW()
""")


def _int_or_none(value):
    if value is None or value == "":
        return None
    return int(value)


def fetch_page(session, start):
    """Return (results, total_count) for the page beginning at row `start`."""
    r = session.get(
        SEARCH_URL, params={**SEARCH_PARAMS, "start": start}, timeout=_TIMEOUT
    )
    r.raise_for_status()
    body = r.json()["ngmdb_catalog_search"]
    return body["results"], int(body["filter"]["total_count"])


def to_row(result):
    return {
        "ngmdb_id": int(result["id"]),
        "title": result.get("title"),
        "authors": result.get("authors"),
        "publisher": result.get("published_by"),
        "series": result.get("series"),
        "publication_year": _int_or_none(result.get("year")),
        "map_scale": result.get("scale"),
        "parent_id": _int_or_none(result.get("parent")),
    }


def main():
    engine = connect.engine()
    session = requests.Session()

    start, total, fetched = 1, None, 0
    while total is None or start <= total:
        results, total = fetch_page(session, start)
        if not results:
            break
        with engine.begin() as conn:
            conn.execute(UPSERT_SQL, [to_row(r) for r in results])
        fetched += len(results)
        log.info("start=%d: %d rows (%d/%d)", start, len(results), fetched, total)
        start += PAGE_SIZE
        time.sleep(PAGE_DELAY_S)

    with engine.connect() as conn:
        count = conn.execute(text("SELECT count(*) FROM ngmdb_item")).scalar()
    log.info(
        "Done: fetched %d catalog rows; ngmdb_item now has %d rows", fetched, count
    )


if __name__ == "__main__":
    main()
