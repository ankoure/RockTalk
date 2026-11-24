"""Postgres lookups that the endpoints and the report outputs share: the
ingested datasets in a box, and the map unit each feature code belongs to.

Each function takes an open SQLAlchemy connection. Like features.py and
search.py, this module does no env, DB or S3 setup of its own.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from .queries import CATALOG_SQL, CLASSIFICATION_CLAUSE, DATASET_CLAUSE
from .search import (
    FEATURE_CODES_SQL, UNIT_CODES_SQL, UNIT_INFO_SQL, FeatureCode, group_code_units,
    group_feature_codes,
)

Box = tuple[float, float, float, float]

log = logging.getLogger(__name__)

# The citation fields of a dataset, as /report and /features/at return them.
DATASET_INFO_KEYS = ("id", "title", "authors", "publisher", "series",
                     "publication_date", "map_scale", "classification", "source_url")


def catalog(conn, box: Box, classification: str | None = None,
            dataset_ids: list[str] | None = None) -> list:
    """Ingested datasets whose extent overlaps the box."""
    minx, miny, maxx, maxy = box
    params: dict[str, Any] = {"minx": minx, "miny": miny, "maxx": maxx, "maxy": maxy}
    cls_clause = ds_clause = ""
    if classification:
        cls_clause = CLASSIFICATION_CLAUSE
        params["classification"] = classification
    if dataset_ids:
        ds_clause = DATASET_CLAUSE
        params["dataset_ids"] = dataset_ids
    sql = CATALOG_SQL.format(classification_clause=cls_clause, dataset_clause=ds_clause)
    return conn.execute(text(sql), params).mappings().all()


def dataset_info(r) -> dict:
    return {k: r[k] for k in DATASET_INFO_KEYS}


def code_units(conn, dataset_ids: list[str]):
    """search.group_code_units for these datasets, and each one's unit codes."""
    p = {"ids": sorted(set(dataset_ids))}
    feature_rows = conn.execute(text(FEATURE_CODES_SQL), p).mappings().all()
    unit_rows = conn.execute(text(UNIT_CODES_SQL), p).mappings().all()
    norms: dict[str, set[str]] = defaultdict(set)
    for r in unit_rows:
        norms[r["dataset_id"]].add(r["unit_code_norm"])
    return group_code_units(feature_rows, unit_rows), norms


def feature_codes(conn, dataset_ids: list[str]) -> dict[str, dict[str, list[FeatureCode]]]:
    """search.group_feature_codes for these datasets: where each unit's
    polygons are."""
    if not dataset_ids:
        return {}
    p = {"ids": sorted(set(dataset_ids))}
    feature_rows = conn.execute(text(FEATURE_CODES_SQL), p).mappings().all()
    unit_rows = conn.execute(text(UNIT_CODES_SQL), p).mappings().all()
    return group_feature_codes(feature_rows, unit_rows)


def unit_info(conn, dataset_ids: list[str], norms: list[str] | None = None,
              extra: str = "") -> dict[tuple[str, str], Any]:
    """map_unit_best rows of these datasets, by (dataset_id, unit_code_norm).
    ``extra`` adds columns to UNIT_INFO_SQL's: ``", col, col"``, such as
    search.UNIT_DETAIL_COLUMNS."""
    if not dataset_ids:
        return {}
    params: dict[str, Any] = {"ids": sorted(set(dataset_ids))}
    norms_clause = ""
    if norms is not None:
        norms_clause = " AND unit_code_norm = ANY(:norms)"
        params["norms"] = sorted(set(norms))
    sql = UNIT_INFO_SQL.format(extra=extra, norms=norms_clause)
    return {(r["dataset_id"], r["unit_code_norm"]): r
            for r in conn.execute(text(sql), params).mappings()}


# Datasets whose polygons exports may redistribute (#182, docs/data_terms.md):
# public-domain and attribution sources, and restricted ones whose publisher
# has given permission (publisher_terms.decision = 'permitted'). Unknown terms
# are no permission. RockTalk is free and sponsor-funded (#181), but copyright
# reservations apply whether or not anyone pays.
EXPORTABLE_SQL = """
SELECT t.dataset_id::text AS dataset_id
  FROM dataset_terms t
  JOIN dataset d ON d.id = t.dataset_id
  LEFT JOIN publisher_terms p ON p.publisher = d.publisher
 WHERE t.dataset_id = ANY(CAST(:ids AS uuid[]))
   AND (t.terms_class IN ('public_domain', 'attribution')
        OR (t.terms_class = 'restricted' AND p.decision = 'permitted'))
"""


def exportable_ids(conn, dataset_ids: list[str]) -> set[str]:
    """Which of these datasets' polygons exports may include. A catalog
    without the #182 tables (migration 025) allows none: exports fail
    closed. Run it on a connection of its own, since a missing table aborts
    the connection's transaction."""
    if not dataset_ids:
        return set()
    try:
        rows = conn.execute(text(EXPORTABLE_SQL), {"ids": sorted(set(dataset_ids))})
    except ProgrammingError as e:
        log.warning("no source terms in this catalog (#182), so exports carry no "
                    "polygons: %s", e.orig)
        return set()
    return {r[0] for r in rows}


def scale_denominator(map_scale: str | None, title: str | None = None) -> int | None:
    """``1:24,000`` or ``24000`` -> 24000. Falls back to a scale in the
    title ("Surface geology, 1:100,000--GIS data"). None if neither has one."""
    for s in (map_scale, title):
        m = re.search(r"1\s*:\s*(\d[\d,]*)", s or "")
        if m:
            n = int(m.group(1).replace(",", ""))
            if 1_000 <= n <= 50_000_000:
                return n
    m = re.fullmatch(r"\s*(\d[\d,]*)\s*", map_scale or "")
    if m:
        n = int(m.group(1).replace(",", ""))
        if 1_000 <= n <= 50_000_000:
            return n
    return None
