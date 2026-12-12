"""Backfill the Dataset catalog from Page + Metadata (+ ngmdb_item).

Creates one Dataset row per seed fact page, pivoting the key/value Metadata
rows into typed columns and filling any gaps from the matching ngmdb_item
catalog record. Spatial columns are left NULL for the ingester to populate.

Idempotent: re-runs skip pages that already have a backfill row
(source_layer IS NULL). Ingester-produced sibling rows (source_layer IS NOT
NULL) are ignored by the partial unique index.
"""

import logging
import re
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import text

if __package__ in (
    None,
    "",
):  # run as rocktalk/ingest/backfill_datasets.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connect

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("backfill_datasets")


META_KEYS = ("title", "authors", "publisher", "series", "publication_date", "map_scale")

SURFICIAL_RE = re.compile(
    r"\b(surficial|quaternary|unconsolidated|alluvi|glacial|soil|regolith)\b",
    re.IGNORECASE,
)
BEDROCK_RE = re.compile(
    r"\b(bedrock|lithologic|geologic\s+map|basement|plutonic|volcanic|metamorphic)\b",
    re.IGNORECASE,
)


def classify(title: str | None, series: str | None, themes=()) -> str:
    """A dataset's classification. An NGMDB entry tagged with one of the
    two map themes, surficial or bedrock (``ngmdb_item.themes``; its other
    tags don't count), is that; one tagged with both, or with neither known,
    goes by the words of its title and series."""
    maps = [t for t in themes or () if t in ("surficial", "bedrock")]
    if len(maps) == 1:
        return maps[0]
    blob = " ".join(x for x in (title, series) if x)
    if not blob:
        return "other"
    s = bool(SURFICIAL_RE.search(blob))
    b = bool(BEDROCK_RE.search(blob))
    if s and b:
        return "mixed"
    if s:
        return "surficial"
    if b:
        return "bedrock"
    return "other"


# One row per seed fact page. Fields come from the parsed fact page
# (`metadata`) when present and fall back to the catalog API record in
# `ngmdb_item`, which is populated for every seeded page. This keeps the
# backfill working even if the fact-page parser misses a field.
SELECT_PAGES = """
WITH parsed AS (
    SELECT
        m.page_id,
        MAX(CASE WHEN m.key = 'title'            THEN m.value END) AS title,
        MAX(CASE WHEN m.key = 'authors'          THEN m.value END) AS authors,
        MAX(CASE WHEN m.key = 'publisher'        THEN m.value END) AS publisher,
        MAX(CASE WHEN m.key = 'series'           THEN m.value END) AS series,
        MAX(CASE WHEN m.key = 'publication_date' THEN m.value END) AS publication_date,
        MAX(CASE WHEN m.key = 'map_scale'        THEN m.value END) AS map_scale
    FROM metadata m
    WHERE m.key = ANY(:keys)
    GROUP BY m.page_id
)
SELECT
    p.id   AS page_id,
    p.url  AS page_url,
    COALESCE(md.title,            i.title)                  AS title,
    COALESCE(md.authors,          i.authors)                AS authors,
    COALESCE(md.publisher,        i.publisher)              AS publisher,
    COALESCE(md.series,           i.series)                 AS series,
    COALESCE(md.publication_date, i.publication_year::text) AS publication_date,
    COALESCE(md.map_scale,        i.map_scale)              AS map_scale,
    i.themes                                                AS themes
FROM page p
LEFT JOIN parsed md ON md.page_id = p.id
LEFT JOIN ngmdb_item i
       ON p.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
WHERE (p.is_seed OR md.page_id IS NOT NULL)
  AND COALESCE(md.title, i.title) IS NOT NULL
"""


INSERT_SQL = text("""
INSERT INTO dataset (
    source_page_id, source_url,
    title, authors, publisher, series, publication_date, map_scale,
    classification, status
) VALUES (
    :page_id, :page_url,
    :title, :authors, :publisher, :series, :publication_date, :map_scale,
    :classification, 'pending'
)
ON CONFLICT DO NOTHING
""")


def main():
    engine = connect.engine()

    with engine.connect() as conn:
        rows = (
            conn.execute(text(SELECT_PAGES), {"keys": list(META_KEYS)}).mappings().all()
        )

    log.info("candidate pages: %d", len(rows))

    inserted = 0
    with engine.begin() as conn:
        for r in rows:
            cls = classify(r["title"], r["series"], r["themes"])
            result = conn.execute(
                INSERT_SQL,
                {
                    "page_id": r["page_id"],
                    "page_url": r["page_url"],
                    "title": r["title"],
                    "authors": r["authors"],
                    "publisher": r["publisher"],
                    "series": r["series"],
                    "publication_date": r["publication_date"],
                    "map_scale": r["map_scale"],
                    "classification": cls,
                },
            )
            inserted += result.rowcount or 0

    log.info("inserted=%d skipped=%d", inserted, len(rows) - inserted)


if __name__ == "__main__":
    main()
