"""Backfill the Dataset catalog from Page + Metadata.

Creates one Dataset row per Page that has fact-page metadata, pivoting the
key/value Metadata rows into typed columns. Spatial columns are left NULL
for the ingester to populate.

Idempotent: re-runs skip pages that already have a backfill row
(source_layer IS NULL). Ingester-produced sibling rows (source_layer IS NOT
NULL) are ignored by the partial unique index.
"""

import logging
import os
import re

from dotenv import load_dotenv
from sqlalchemy import create_engine, text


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


def classify(title: str | None, series: str | None) -> str:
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


SELECT_PAGES = """
SELECT
    p.id   AS page_id,
    p.url  AS page_url,
    MAX(CASE WHEN m.key = 'title'            THEN m.value END) AS title,
    MAX(CASE WHEN m.key = 'authors'          THEN m.value END) AS authors,
    MAX(CASE WHEN m.key = 'publisher'        THEN m.value END) AS publisher,
    MAX(CASE WHEN m.key = 'series'           THEN m.value END) AS series,
    MAX(CASE WHEN m.key = 'publication_date' THEN m.value END) AS publication_date,
    MAX(CASE WHEN m.key = 'map_scale'        THEN m.value END) AS map_scale
FROM page p
JOIN metadata m ON m.page_id = p.id
WHERE m.key = ANY(:keys)
GROUP BY p.id, p.url
HAVING MAX(CASE WHEN m.key = 'title' THEN m.value END) IS NOT NULL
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
    connection = os.getenv("CONNECTION_STRING")
    if not connection:
        raise SystemExit("CONNECTION_STRING env var is required")

    engine = create_engine(connection)

    with engine.connect() as conn:
        rows = conn.execute(text(SELECT_PAGES), {"keys": list(META_KEYS)}).mappings().all()

    log.info("candidate pages: %d", len(rows))

    inserted = 0
    with engine.begin() as conn:
        for r in rows:
            cls = classify(r["title"], r["series"])
            result = conn.execute(INSERT_SQL, {
                "page_id":          r["page_id"],
                "page_url":         r["page_url"],
                "title":            r["title"],
                "authors":          r["authors"],
                "publisher":        r["publisher"],
                "series":           r["series"],
                "publication_date": r["publication_date"],
                "map_scale":        r["map_scale"],
                "classification":   cls,
            })
            inserted += result.rowcount or 0

    log.info("inserted=%d skipped=%d", inserted, len(rows) - inserted)


if __name__ == "__main__":
    main()
