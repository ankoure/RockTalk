"""The bbox report: what the maps in a box hold (GET /report, report jobs).

Each ingested dataset with features in the box: how many, which unit codes
they carry, and the map unit each code belongs to; with ``geometry``, the
features themselves.

1. Postgres: the candidate datasets, whose extent overlaps the box (``catalog``).
2. DuckDB over their parquets: features per unit code in the box
   (``features.build_report_counts_sql``).
3. Postgres again: name the codes that turned up (``db_units``).

Kept free of env, FastAPI and S3 setup, like ``features.py`` and
``search.py``: main.py's /report runs ``build_report`` with the API's engine
and DuckDB connection, and the report worker (``report_job.py``,
``lambda_worker.py``; #186) with its own.
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, get_args

from sqlalchemy import text

from .features import Box, FeatureFile, build_report_counts_sql, build_report_features_sql
from .models import Classification
from .queries import CATALOG_SQL, CLASSIFICATION_CLAUSE, DATASET_CLAUSE
from .search import (
    FEATURE_CODES_SQL, UNIT_CODES_SQL, UNIT_DETAIL_COLUMNS, UNIT_INFO_SQL, bbox_area_km2,
    group_code_units, units_of_code,
)


# Runs a features.py builder over some parquets (features.query_feature_files).
QueryFiles = Callable[[list[FeatureFile], Callable[[list[FeatureFile]], tuple[str, list]]],
                      list[tuple]]
# Names the unit codes of these datasets: (group_code_units, each dataset's
# unit_code_norms, map_unit_best rows by (dataset_id, unit_code_norm)).
UnitLookup = Callable[[list[str]], tuple[dict, dict[str, set[str]], dict[tuple[str, str], Any]]]

CLASSIFICATIONS = get_args(Classification)


class ReportError(ValueError):
    """A report that can't be made as asked: an invalid box, or one over the
    area cap. The caller's mistake, so a job that hits one isn't retried."""


@dataclass(frozen=True)
class ReportParams:
    """GET /report's parameters, as a report job carries them."""

    minx: float
    miny: float
    maxx: float
    maxy: float
    classification: str | None = None
    geometry: bool = False

    @property
    def box(self) -> Box:
        return (self.minx, self.miny, self.maxx, self.maxy)

    @classmethod
    def from_json(cls, d: Any) -> ReportParams:
        """Parse and check a job's ``params`` object; ReportError if it's
        not one GET /report would accept."""
        if not isinstance(d, Mapping):
            raise ReportError("params must be an object")
        unknown = set(d) - set(cls.__dataclass_fields__)
        if unknown:
            raise ReportError(f"unknown parameters: {', '.join(sorted(unknown))}")
        edges = {}
        for k in ("minx", "miny", "maxx", "maxy"):
            v = d.get(k)
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ReportError(f"{k} must be a number")
            edges[k] = float(v)
        classification = d.get("classification")
        if classification is not None and classification not in CLASSIFICATIONS:
            raise ReportError(f"classification must be one of {', '.join(CLASSIFICATIONS)}")
        geometry = d.get("geometry", False)
        if not isinstance(geometry, bool):
            raise ReportError("geometry must be true or false")
        p = cls(**edges, classification=classification, geometry=geometry)
        validate_bbox(*p.box)
        return p

    def to_json(self) -> dict:
        return {"minx": self.minx, "miny": self.miny, "maxx": self.maxx, "maxy": self.maxy,
                "classification": self.classification, "geometry": self.geometry}


def validate_bbox(minx: float, miny: float, maxx: float, maxy: float) -> None:
    if not (-180 <= minx < maxx <= 180 and -90 <= miny < maxy <= 90):
        raise ReportError("invalid bbox")


def check_area(box: Box, geometry: bool, *, max_area_km2: float,
               summary_max_area_km2: float, what: str = "/report") -> None:
    """ReportError if the box is over the cap that applies: ``max_area_km2``
    with geometry, ``summary_max_area_km2`` without. A cap of 0 is none."""
    area = bbox_area_km2(*box)
    cap = max_area_km2 if geometry else summary_max_area_km2
    if cap > 0 and area > cap:
        hint = " with geometry=true" if geometry else ""
        raise ReportError(f"bbox covers {area:,.0f} km²; {what}{hint} accepts up to "
                          f"{cap:,.0f} km². Draw a smaller box.")


# --------------------------------------------------------------- Postgres

def catalog(engine, box: Box, classification: str | None = None,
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
    with engine.connect() as conn:
        return conn.execute(text(sql), params).mappings().all()


def code_units(conn, dataset_ids: list[str]):
    """search.group_code_units for these datasets, and each one's unit codes."""
    p = {"ids": sorted(set(dataset_ids))}
    feature_rows = conn.execute(text(FEATURE_CODES_SQL), p).mappings().all()
    unit_rows = conn.execute(text(UNIT_CODES_SQL), p).mappings().all()
    norms: dict[str, set[str]] = defaultdict(set)
    for r in unit_rows:
        norms[r["dataset_id"]].add(r["unit_code_norm"])
    return group_code_units(feature_rows, unit_rows), norms


def unit_info(conn, dataset_ids: list[str], norms: list[str] | None = None,
              detail: bool = False) -> dict[tuple[str, str], Any]:
    """map_unit_best rows of these datasets, by (dataset_id, unit_code_norm)."""
    if not dataset_ids:
        return {}
    params: dict[str, Any] = {"ids": sorted(set(dataset_ids))}
    norms_clause = ""
    if norms is not None:
        norms_clause = " AND unit_code_norm = ANY(:norms)"
        params["norms"] = sorted(set(norms))
    sql = UNIT_INFO_SQL.format(extra=UNIT_DETAIL_COLUMNS if detail else "", norms=norms_clause)
    return {(r["dataset_id"], r["unit_code_norm"]): r
            for r in conn.execute(text(sql), params).mappings()}


def db_units(engine) -> UnitLookup:
    """The UnitLookup build_report names codes with, from the database."""
    def lookup(dataset_ids: list[str]):
        with engine.connect() as conn:
            units, norms = code_units(conn, dataset_ids)
            return units, norms, unit_info(conn, dataset_ids)
    return lookup


# ----------------------------------------------------------------- the report

def dataset_info(r) -> dict:
    return {k: r[k] for k in ("id", "title", "authors", "publisher", "series",
                              "publication_date", "map_scale", "classification", "source_url")}


def parse_attrs(attrs) -> dict:
    try:
        return json.loads(attrs) if isinstance(attrs, str) else (attrs or {})
    except Exception:
        return {"_raw": attrs}


@dataclass
class ReportStats:
    """What a report read, for a job's metrics."""

    files: int = 0          # candidate parquets
    datasets: int = 0       # of them, with features in the box
    features: int = 0       # features in the box
    seconds: dict[str, float] = field(default_factory=dict)


def build_report(box: Box, *, classification: str | None, geometry: bool,
                 catalog: Callable[[Box, str | None], list], query_files: QueryFiles,
                 feature_url: Callable[[str], str], units: UnitLookup,
                 stats: ReportStats | None = None,
                 clock: Callable[[], float] | None = None) -> dict:
    """The report GET /report returns, as a dict for models.Report. No area
    cap here; the caller checks it (``check_area``).

    ``catalog(box, classification)`` gives the candidate dataset rows
    (``CATALOG_SQL``'s columns), ``query_files`` runs DuckDB over their
    parquets, ``feature_url`` turns an ``s3_feature_key`` into what DuckDB
    reads, and ``units`` names the codes."""
    clock = clock or time.perf_counter
    stats = stats if stats is not None else ReportStats()
    t0 = clock()

    out: dict[str, Any] = {"bbox": list(box), "geometry": geometry, "datasets": []}
    rows = catalog(box, classification)
    stats.seconds["catalog"] = round(clock() - t0, 3)
    if not rows:
        return out
    by_url = {feature_url(r["s3_feature_key"]): r for r in rows}
    files = [FeatureFile(url, r["unit_column"]) for url, r in by_url.items()]
    stats.files = len(files)

    t = clock()
    counts: dict[str, dict[str | None, int]] = defaultdict(dict)
    for url, code, n in query_files(files, lambda fs: build_report_counts_sql(fs, box)):
        counts[url][code] = counts[url].get(code, 0) + n
    features: dict[str, list] = defaultdict(list)
    if geometry:
        hit = [f for f in files if counts.get(f.url)]
        for url, layer, attrs, geom_json in query_files(
                hit, lambda fs: build_report_features_sql(fs, box)):
            features[url].append((layer, parse_attrs(attrs), geom_json))
    stats.seconds["duckdb"] = round(clock() - t, 3)
    stats.datasets = len(counts)
    stats.features = sum(n for by_code in counts.values() for n in by_code.values())

    t = clock()
    hit_ids = [by_url[u]["id"] for u in counts]
    code_units_, norms, info = units(hit_ids) if hit_ids else ({}, {}, {})
    stats.seconds["units"] = round(clock() - t, 3)

    for url, by_code in counts.items():
        r = by_url[url]
        unit_rows = []
        for code, n in sorted(((c, n) for c, n in by_code.items() if c is not None),
                              key=lambda cn: (-cn[1], cn[0])):
            us = units_of_code(code_units_, r["id"], code, norms.get(r["id"], set()))
            u = info.get((r["id"], us[0])) if us else None
            unit_rows.append({"unit_code": code, "feature_count": n,
                              "unit_id": u["id"] if u else None,
                              "unit_code_norm": us[0] if us else None,
                              "name": u["name"] if u else None})
        d = {
            **dataset_info(r),
            "unit_column": r["unit_column"],
            "extent": [r["bbox_minx"], r["bbox_miny"], r["bbox_maxx"], r["bbox_maxy"]],
            "feature_count": r["feature_count"],
            "feature_count_in_bbox": sum(by_code.values()),
            "units": unit_rows,
        }
        if geometry:
            unit_col = r["unit_column"]
            d["features"] = [{
                "unit_label": attrs.get(unit_col) if unit_col else None,
                "source_layer": layer,
                "attrs": attrs,
                "geometry": json.loads(geom_json) if geom_json else None,
            } for layer, attrs, geom_json in features[url]]
        out["datasets"].append(d)
    out["datasets"].sort(key=lambda d: (-d["feature_count_in_bbox"], d["title"] or ""))
    stats.seconds["total"] = round(clock() - t0, 3)
    return out
