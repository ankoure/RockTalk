"""Postgres lookups that the endpoints and the report outputs share: the
ingested datasets in a box, and the map unit each feature code belongs to.

Each function takes an open SQLAlchemy connection. Like features.py and
search.py, this module does no env, DB or S3 setup of its own.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from .queries import CATALOG_SQL, CLASSIFICATION_CLAUSE, DATASET_CLAUSE
from .search import (
    FEATURE_CODES_SQL,
    UNIT_CODES_SQL,
    UNIT_INFO_SQL,
    FeatureCode,
    group_code_units,
    group_feature_codes,
)

Box = tuple[float, float, float, float]

log = logging.getLogger(__name__)

# The citation fields of a dataset, as /report and /features/at return them.
DATASET_INFO_KEYS = (
    "id",
    "title",
    "authors",
    "publisher",
    "series",
    "publication_date",
    "map_scale",
    "classification",
    "source_url",
)


def publication_year(publication_date: str | None) -> int | None:
    """The year in a publication date as sources give it: '2019-05',
    'May 2008', 'circa 1998'. None when it has none."""
    m = re.search(r"\b(1[6-9]\d\d|20\d\d)\b", publication_date or "")
    return int(m.group(1)) if m else None


def scale_text(map_scale: str | None) -> str | None:
    """``24000`` or ``1:24000`` -> ``1:24,000``; anything else as it is."""
    if not map_scale or not map_scale.strip():
        return None
    n = scale_denominator(map_scale)
    return f"1:{n:,}" if n else map_scale.strip()


def citation(m, *, url: bool = True) -> str:
    """A map's reference in the USGS style: "Authors, Year, Title:
    Publisher, Series, scale 1:24,000, URL." Parts it doesn't have are left
    out, and a map with no title is "Untitled map".

    ``m`` has the citation fields (``DATASET_INFO_KEYS``) as keys or as
    attributes. ``url=False`` leaves the URL out, for a reader that links the
    source beside the reference.
    """
    get = m.get if isinstance(m, Mapping) else lambda k: getattr(m, k, None)

    def part(key: str) -> str:
        return re.sub(r"\s+", " ", str(get(key) or "")).strip(" ,;")

    date = part("publication_date")
    year = publication_year(date)
    head = (part("authors"), str(year) if year else date, part("title").rstrip("."))
    tail = [p for p in (part("publisher"), part("series")) if p]
    if scale := scale_text(part("map_scale")):
        tail.append(f"scale {scale}")
    if url and part("source_url"):
        tail.append(part("source_url"))
    text = ", ".join(p for p in head if p) or "Untitled map"
    if tail:
        text += ": " + ", ".join(tail)
    return text.rstrip(".") + "."


def catalog(
    conn,
    box: Box,
    classification: str | None = None,
    dataset_ids: list[str] | None = None,
) -> list:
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


def feature_codes(
    conn, dataset_ids: list[str]
) -> dict[str, dict[str, list[FeatureCode]]]:
    """search.group_feature_codes for these datasets: where each unit's
    polygons are."""
    if not dataset_ids:
        return {}
    p = {"ids": sorted(set(dataset_ids))}
    feature_rows = conn.execute(text(FEATURE_CODES_SQL), p).mappings().all()
    unit_rows = conn.execute(text(UNIT_CODES_SQL), p).mappings().all()
    return group_feature_codes(feature_rows, unit_rows)


def unit_info(
    conn, dataset_ids: list[str], norms: list[str] | None = None, extra: str = ""
) -> dict[tuple[str, str], Any]:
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
    return {
        (r["dataset_id"], r["unit_code_norm"]): r
        for r in conn.execute(text(sql), params).mappings()
    }


# ------------------------------------------------- borrowed descriptions

# A code with no description of its own on its sheet can borrow the same
# unit's from a neighboring sheet by the same publisher (#224, migration
# 030): unit_description_borrow points it at the lending map_unit row. Keyed
# like feature_unit_codes, so the join gives every raw code of the norm.
# Lenders without text (a re-extraction emptied one) lend nothing.
BORROWED_SQL = """
SELECT b.dataset_id::text AS dataset_id, b.unit_code_norm, f.unit_code_raw, b.evidence,
       mu.id::text AS unit_id, mu.unit_code_norm AS lender_unit_code_norm,
       mu.name, mu.full_name, mu.age_text, mu.age_min_ma, mu.age_max_ma,
       mu.geomaterial, mu.geomaterial_std, mu.geomaterial_std_hkey,
       mu.description, mu.description_source,
       d.id::text AS lender_dataset_id, d.title, d.authors, d.publisher, d.series,
       d.publication_date, d.map_scale, d.classification, d.source_url
  FROM unit_description_borrow b
  JOIN map_unit mu ON mu.id = b.map_unit_id
  JOIN dataset d ON d.id = mu.dataset_id AND d.status = 'ingested'
  LEFT JOIN feature_unit_codes f
         ON f.dataset_id = b.dataset_id AND f.unit_code_norm = b.unit_code_norm
 WHERE b.dataset_id = ANY(CAST(:ids AS uuid[]))
   AND coalesce(octet_length(mu.description), 0) > 0
"""
# Whether the schema being read holds the table. current_schema() is the
# first schema of the search_path that exists: the release's (#192), else
# the pipeline's. A release published before migration 030 has no table of
# its own, and an unqualified name would fall through to the pipeline's
# rows, so it must borrow nothing rather than mix in live data.
BORROW_TABLE_SQL = "SELECT to_regclass(quote_ident(current_schema()) || '.unit_description_borrow') IS NOT NULL"


@dataclass(frozen=True)
class Borrowed:
    """Borrowed descriptions of some datasets, by (dataset_id, raw feature
    code) and by (dataset_id, unit_code_norm): BORROWED_SQL rows."""

    by_code: Mapping[tuple[str, str], Mapping] = field(default_factory=dict)
    by_norm: Mapping[tuple[str, str], Mapping] = field(default_factory=dict)

    def for_code(self, dataset_id: str, raw: str | None) -> Mapping | None:
        return self.by_code.get((dataset_id, raw)) if raw is not None else None


NO_BORROWED = Borrowed()


def borrowed_descriptions(conn, dataset_ids: list[str]) -> Borrowed:
    """The borrowed descriptions of these datasets' codes (#224). Callers
    use one only where the code's own unit has no description: the table
    holds codes that had none when borrow_descriptions.py ran, and a later
    re-ingest may have given the sheet its own."""
    if not dataset_ids or not conn.execute(text(BORROW_TABLE_SQL)).scalar():
        return NO_BORROWED
    by_code: dict[tuple[str, str], Mapping] = {}
    by_norm: dict[tuple[str, str], Mapping] = {}
    for r in conn.execute(
        text(BORROWED_SQL), {"ids": sorted(set(dataset_ids))}
    ).mappings():
        by_norm[(r["dataset_id"], r["unit_code_norm"])] = r
        if r["unit_code_raw"] is not None:
            by_code[(r["dataset_id"], r["unit_code_raw"])] = r
    return Borrowed(by_code, by_norm)


def sheet_label(series: str | None, title: str | None) -> str:
    """How a borrowed description names the sheet it's from: the series and
    number ('Open-File Report 22-15D') when there is one, else the title. A
    bracketed page count ('Open-File Report 669DM [43 p., 2 pl]') is
    dropped."""
    s = (series or "").split("[")[0].strip()
    return s or (title or "").strip() or "an untitled map"


def description_from(b: Mapping) -> dict:
    """models.DescriptionFrom for a BORROWED_SQL row."""
    return {
        "unit_id": b["unit_id"],
        "unit_code_norm": b["lender_unit_code_norm"],
        "via": b["evidence"],
        "dataset": {
            k: b["lender_dataset_id" if k == "id" else k] for k in DATASET_INFO_KEYS
        },
        "label": f"Description from {sheet_label(b['series'], b['title'])}, a neighboring map",
    }


def is_described(u: Mapping | None) -> bool:
    """Whether a UNIT_INFO_SQL row has a description of its own."""
    return bool(u and u.get("described"))


def with_borrowed(own: Mapping | None, b: Mapping | None) -> dict | None:
    """A code's unit as UNIT_INFO_SQL names its columns (``age_text``, not
    ``age``), with a borrowed description when its own row has none.

    The text, its source and ``description_from`` are the lender's. Name,
    age and lithology stay the sheet's own where it has them, and are the
    lender's where it doesn't (a code with no row at all takes all of
    them, and has no ``id``). None when there's neither a row nor a borrow."""
    if b is None or is_described(own):
        if own is None:
            return None
        return {**own, "description_from": None}
    own = own or {}
    out = {
        k: own.get(k) or b[k]
        for k in (
            "name",
            "full_name",
            "age_text",
            "age_min_ma",
            "age_max_ma",
            "geomaterial",
            "geomaterial_std",
            "geomaterial_std_hkey",
        )
    }
    return {
        **own,
        **out,
        "id": own.get("id"),
        "unit_code_norm": own.get("unit_code_norm") or b["unit_code_norm"],
        "description": b["description"],
        "description_source": b["description_source"],
        "description_from": description_from(b),
    }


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
        log.warning(
            "no source terms in this catalog (#182), so exports carry no polygons: %s",
            e.orig,
        )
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
