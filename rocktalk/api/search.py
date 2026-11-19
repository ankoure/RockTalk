"""Unit description search (issue #11): SQL builders and helpers.

Kept free of env / DB / S3 setup so tests can import it directly; the
endpoints in ``main.py`` wire these to Postgres and DuckDB.

GET /units runs one Postgres query (``build_units_sql``):
  1. ``description_tsv @@ websearch_to_tsquery`` hits the GIN index on
     ``map_unit`` (migration 011);
  2. a NOT EXISTS against a row ``map_unit_best`` would rank higher for the
     same (dataset, unit) (a described row, then a more trusted
     ``description_source``) keeps only what it would pick, without
     materialising DISTINCT ON over the whole table;
  3. the bbox filter on ``dataset`` (``idx_dataset_bbox``);
  4. rank + LIMIT in an inner query, so ``ts_headline`` (which re-parses the
     description) only runs on the rows returned.

GET /units/{id}/features filters the dataset's feature parquet in DuckDB by
unit code (``build_features_sql``).
"""

from __future__ import annotations

import html
import math
import re
from dataclasses import dataclass, field


DESCRIPTION_SOURCES = (
    "gems_dmu", "lookup_table", "attribute", "fgdc_metadata",
    "pdf_text", "pdf_ocr", "llm_extracted", "manual",
)

# Sentinels ts_headline wraps matches in. Control characters never occur in
# the descriptions we store, so the snippet can be HTML-escaped first and the
# sentinels swapped for <mark> afterwards (description text is untrusted).
HL_START = "\x02"
HL_STOP = "\x03"
HEADLINE_OPTIONS = (
    f"StartSel={HL_START}, StopSel={HL_STOP}, "
    "MaxWords=35, MinWords=15, MaxFragments=2, FragmentDelimiter=\" … \""
)

MAX_LIMIT = 200

EARTH_RADIUS_KM = 6371.0088  # IUGG mean radius


def bbox_area_km2(minx: float, miny: float, maxx: float, maxy: float) -> float:
    """Area of a lon/lat box on a sphere, R² · Δλ · (sin φ₂ − sin φ₁)."""
    return (EARTH_RADIUS_KM ** 2 * math.radians(maxx - minx)
            * (math.sin(math.radians(maxy)) - math.sin(math.radians(miny))))


def parse_bbox(bbox: str | None, minx: float | None, miny: float | None,
               maxx: float | None, maxy: float | None
               ) -> tuple[float, float, float, float] | None:
    """Return a validated bbox from ``bbox=minx,miny,maxx,maxy`` or the four
    separate params, or None if neither is given. Raises ValueError."""
    parts = (minx, miny, maxx, maxy)
    if bbox:
        if any(p is not None for p in parts):
            raise ValueError("give either bbox= or minx/miny/maxx/maxy, not both")
        try:
            vals = [float(v) for v in bbox.split(",")]
        except ValueError:
            raise ValueError("bbox must be four comma-separated numbers") from None
        if len(vals) != 4:
            raise ValueError("bbox must be four comma-separated numbers")
        parts = tuple(vals)
    elif all(p is None for p in parts):
        return None
    elif any(p is None for p in parts):
        raise ValueError("minx, miny, maxx and maxy must be given together")
    x0, y0, x1, y1 = parts
    if not (-180 <= x0 < x1 <= 180 and -90 <= y0 < y1 <= 90):
        raise ValueError("invalid bbox")
    return (x0, y0, x1, y1)


def _like_escape(s: str) -> str:
    return re.sub(r"([\\%_])", r"\\\1", s)


@dataclass
class UnitSearch:
    q: str
    bbox: tuple[float, float, float, float] | None = None
    geomaterial: str | None = None
    sources: list[str] = field(default_factory=list)  # empty = all
    min_confidence: float | None = None
    fuzzy: bool = False
    limit: int = 50
    offset: int = 0


def build_units_sql(s: UnitSearch) -> tuple[str, dict]:
    """SQL + bind params for GET /units."""
    params: dict = {"q": s.q, "limit": s.limit, "offset": s.offset}
    where = [
        "mu.unit_code_norm IS NOT NULL",
        "d.status = 'ingested'",
        # map_unit_best's order (migration 018): described first, then source.
        # octet_length() reads the stored length without detoasting the text.
        """NOT EXISTS (
                SELECT 1 FROM map_unit b
                 WHERE b.dataset_id = mu.dataset_id
                   AND b.unit_code_norm = mu.unit_code_norm
                   AND (coalesce(octet_length(b.description), 0) = 0,
                        map_unit_source_rank(b.description_source))
                     < (coalesce(octet_length(mu.description), 0) = 0,
                        map_unit_source_rank(mu.description_source)))""",
    ]

    if s.fuzzy:
        # Typo-tolerant formation names ("Morison Fm") via pg_trgm's %
        # operator (GIN-indexed); OR'd so the planner can BitmapOr both indexes.
        where.append("(mu.description_tsv @@ tq.q OR mu.name % :q)")
        score = "ts_rank_cd(mu.description_tsv, tq.q, 32) + similarity(mu.name, :q)"
    else:
        where.append("mu.description_tsv @@ tq.q")
        score = "ts_rank_cd(mu.description_tsv, tq.q, 32)"

    if s.bbox is not None:
        params.update(minx=s.bbox[0], miny=s.bbox[1], maxx=s.bbox[2], maxy=s.bbox[3])
        where += [
            "d.bbox_minx <= :maxx", "d.bbox_maxx >= :minx",
            "d.bbox_miny <= :maxy", "d.bbox_maxy >= :miny",
        ]
    if s.geomaterial:
        params["geomaterial"] = f"%{_like_escape(s.geomaterial)}%"
        where.append("mu.geomaterial ILIKE :geomaterial")
    if s.sources:
        for i, src in enumerate(s.sources):
            params[f"src{i}"] = src
        where.append("mu.description_source IN ("
                     + ", ".join(f":src{i}" for i in range(len(s.sources))) + ")")
    if s.min_confidence is not None:
        params["min_confidence"] = s.min_confidence
        # Curated sources carry no confidence; only machine extraction does.
        where.append("(mu.extraction_confidence IS NULL"
                     " OR mu.extraction_confidence >= :min_confidence)")

    params["hl_opts"] = HEADLINE_OPTIONS
    conditions = "\n       AND ".join(where)
    sql = f"""
WITH tq AS (SELECT websearch_to_tsquery('english', :q) AS q),
hits AS (
    SELECT mu.id, mu.dataset_id, mu.unit_code_raw, mu.unit_code_norm,
           mu.name, mu.full_name, mu.age_text, mu.geomaterial,
           mu.description, mu.description_source, mu.extraction_confidence,
           {score} AS rank
      FROM map_unit mu
      JOIN dataset d ON d.id = mu.dataset_id
     CROSS JOIN tq
     WHERE {conditions}
     ORDER BY rank DESC, mu.dataset_id, mu.unit_code_norm
     LIMIT :limit OFFSET :offset
)
SELECT h.id::text AS id, h.dataset_id::text AS dataset_id,
       h.unit_code_raw, h.unit_code_norm, h.name, h.full_name, h.age_text,
       h.geomaterial, h.description_source, h.extraction_confidence,
       h.rank,
       ts_headline('english', coalesce(h.description, ''), tq.q,
                   :hl_opts) AS snippet,
       d.title, d.authors, d.publisher, d.series, d.publication_date,
       d.map_scale, d.source_url, d.classification,
       (d.s3_feature_key IS NOT NULL AND d.unit_column IS NOT NULL) AS has_features
  FROM hits h
  JOIN dataset d ON d.id = h.dataset_id
 CROSS JOIN tq
 ORDER BY h.rank DESC, h.dataset_id, h.unit_code_norm
"""
    return sql, params


UNIT_LOOKUP_SQL = """
SELECT mu.id::text AS id, mu.dataset_id::text AS dataset_id,
       mu.unit_code_raw, mu.unit_code_norm, mu.name,
       d.s3_feature_key, d.unit_column
  FROM map_unit mu
  JOIN dataset d ON d.id = mu.dataset_id
 WHERE mu.id = CAST(:id AS uuid)
"""


def snippet_html(snippet: str | None) -> str | None:
    """HTML-escape a ts_headline snippet, then turn the sentinels into <mark>."""
    if snippet is None:
        return None
    s = html.escape(snippet, quote=True)
    return s.replace(HL_START, "<mark>").replace(HL_STOP, "</mark>")


def json_path(column: str) -> str:
    """DuckDB JSON path for a top-level key, quoted so names with dots or
    spaces ('MAP UNIT', 'GLG_SYM') work."""
    return '$."' + column.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_features_sql(url: str, unit_column: str | None, code: str,
                       bbox: tuple[float, float, float, float] | None,
                       has_norm_column: bool, limit: int) -> tuple[str, list]:
    """DuckDB SQL + params for one unit's features in one dataset parquet.

    Once the ingester writes a ``unit_code_norm`` parquet column (#7) it is
    used directly; until then the code is read from ``attrs`` under the
    dataset's ``unit_column`` and trimmed, which is exactly what
    ``read_dmu.normalize_unit_code`` does today.
    """
    if has_norm_column:
        code_expr = "unit_code_norm"
        params: list = [url, code]
    else:
        if not unit_column:
            raise ValueError("dataset has no unit_column")
        code_expr = "nullif(trim(json_extract_string(attrs, ?)), '')"
        params = [url, json_path(unit_column), code]
    sql = f"""
SELECT source_layer, attrs, ST_AsGeoJSON(geom) AS geom_json
  FROM read_parquet(?)
 WHERE {code_expr} = ?"""
    if bbox is not None:
        sql += "\n   AND ST_Intersects(geom, ST_MakeEnvelope(?, ?, ?, ?))"
        params.extend(bbox)
    sql += "\n LIMIT ?"
    params.append(limit)
    return sql, params
