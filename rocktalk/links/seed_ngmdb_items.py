"""Seed the `ngmdb_item` table from the NGMDB catalog search API.

The USGS spider reads its start URLs from `ngmdb_item.ngmdb_id`, so this
must run before `run_spiders.py` on a fresh database. Replaces the old
setup_db_entries.ipynb notebook.

Query: catalog entries that have GIS data (format=gis), once for each of
NGMDB's five geologic themes (THEME_CODES). An entry can be tagged with
several; its row records which (``ngmdb_item.themes``,
migrations/035_ngmdb_item_themes.sql). The API returns 100 rows per page
and reports the total in filter.total_count.
The notebook also sent publisher_list=usgs, but the API ignores it
(results include state surveys and the total is unchanged), so it is
omitted here.

Every theme is always asked for, so every row gets its full set of tags.
``--themes`` says which entries get a row, and defaults to the two that are
geologic maps, surficial and bedrock. With ``--themes surficial``, an entry
tagged bedrock only is left out, and one tagged with both still records
both.

The other three themes are recorded as tags but not seeded by default. On
2026-12-12, 534 entries had one of them and neither map theme, and those
are derived or hazard products, not maps of geologic units: bedrock
topography and structure contours (structure), tsunami inundation and
shoreline change (engineering, 226 of its 263 from Alaska DGGS),
shaded relief, fault catalogs and basin outlines (other).

Idempotent: re-running refreshes the catalog fields and tags of existing
rows. It never deletes a row.

Run:
    uv run python rocktalk/links/seed_ngmdb_items.py                     # surficial and bedrock
    uv run python rocktalk/links/seed_ngmdb_items.py --themes surficial  # as before #35
    uv run python rocktalk/links/seed_ngmdb_items.py --dry-run           # count, write nothing
"""

import argparse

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
# NGMDB's geologictheme code for each theme: the catalog search form's
# Geology options (Bedrock, Surficial, Structural, Engineering, Other).
THEME_CODES = {
    "surficial": "geolgensur",
    "bedrock": "geolgenbed",
    "structure": "geolstruc",
    "engineering": "geoleng",
    "other": "geolother",
}
# The themes that are geologic maps: what is seeded unless --themes says so.
MAP_THEMES = ("bedrock", "surficial")
PAGE_SIZE = 100  # fixed by the API; `start` is a 1-based row offset
PAGE_DELAY_S = 1.0
_TIMEOUT = (10, 60)

UPSERT_SQL = text("""
    INSERT INTO ngmdb_item (ngmdb_id, title, authors, publisher, series,
                            publication_year, map_scale, parent_id, themes)
    VALUES (:ngmdb_id, :title, :authors, :publisher, :series,
            :publication_year, :map_scale, :parent_id, :themes)
    ON CONFLICT (ngmdb_id) DO UPDATE SET
        title = EXCLUDED.title,
        authors = EXCLUDED.authors,
        publisher = EXCLUDED.publisher,
        series = EXCLUDED.series,
        publication_year = EXCLUDED.publication_year,
        map_scale = EXCLUDED.map_scale,
        parent_id = EXCLUDED.parent_id,
        themes = EXCLUDED.themes,
        updated_at = NOW()
""")


def _int_or_none(value):
    if value is None or value == "":
        return None
    return int(value)


def fetch_page(session, theme, start):
    """Return (results, total_count) for one theme's page beginning at row `start`."""
    r = session.get(
        SEARCH_URL,
        params={"geologictheme": THEME_CODES[theme], "format": "gis", "start": start},
        timeout=_TIMEOUT,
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


def fetch_theme(session, theme, delay=PAGE_DELAY_S):
    """Every catalog row of one theme, as to_row() gives them."""
    rows, start, total = [], 1, None
    while total is None or start <= total:
        results, total = fetch_page(session, theme, start)
        if not results:
            break
        rows += [to_row(r) for r in results]
        log.info(
            "%s start=%d: %d rows (%d/%d)", theme, start, len(results), len(rows), total
        )
        start += PAGE_SIZE
        time.sleep(delay)
    return rows


def collect(session, delay=PAGE_DELAY_S):
    """{ngmdb_id: row} over every theme, each row with ``themes``: the
    themes whose listing has the entry, sorted."""
    out = {}
    for theme in THEME_CODES:
        for row in fetch_theme(session, theme, delay):
            out.setdefault(row["ngmdb_id"], {**row, "themes": []})["themes"].append(
                theme
            )
    for row in out.values():
        row["themes"].sort()
    return out


def wanted(rows, themes):
    """The rows tagged with any of ``themes``, by id."""
    return [r for _, r in sorted(rows.items()) if set(r["themes"]) & set(themes)]


def tag_summary(rows) -> str:
    """How many rows have each map theme, both or neither, and how many
    carry each of the other tags."""
    maps, others = {}, {}
    for r in rows:
        key = " and ".join(t for t in r["themes"] if t in MAP_THEMES) or "neither"
        maps[key] = maps.get(key, 0) + 1
        for t in r["themes"]:
            if t not in MAP_THEMES:
                others[t] = others.get(t, 0) + 1
    out = [f"{n} {k}" for k, n in sorted(maps.items())]
    if others:
        out.append(
            "also tagged: " + ", ".join(f"{n} {t}" for t, n in sorted(others.items()))
        )
    return "; ".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--themes",
        nargs="+",
        choices=sorted(THEME_CODES),
        default=list(MAP_THEMES),
        help="seed entries tagged with any of these (default: bedrock surficial)",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="fetch and count; write nothing to the database",
    )
    args = ap.parse_args(argv)

    rows = wanted(collect(requests.Session()), args.themes)
    log.info("%d catalog entries: %s", len(rows), tag_summary(rows))

    engine = connect.engine()
    with engine.connect() as conn:
        have = set(conn.execute(text("SELECT ngmdb_id FROM ngmdb_item")).scalars())
    new = sum(1 for r in rows if r["ngmdb_id"] not in have)
    if args.dry_run:
        log.info(
            "dry run: %d new rows, %d to refresh; nothing written", new, len(rows) - new
        )
        return
    with engine.begin() as conn:
        for i in range(0, len(rows), 500):
            conn.execute(UPSERT_SQL, rows[i : i + 500])
    with engine.connect() as conn:
        count = conn.execute(text("SELECT count(*) FROM ngmdb_item")).scalar()
    log.info(
        "Done: %d new rows, %d refreshed; ngmdb_item now has %d rows",
        new,
        len(rows) - new,
        count,
    )


if __name__ == "__main__":
    main()
