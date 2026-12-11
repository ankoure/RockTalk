"""The bbox report: what the maps in a box hold (GET /report, report jobs).

Each ingested dataset with features in the box: how many, which unit codes
they carry, and the map unit each code belongs to; with ``geometry``, the
features themselves.

1. Postgres: the candidate datasets, whose extent overlaps the box (``catalog``).
2. DuckDB over their parquets: features per unit code in the box
   (``features.build_report_counts_sql``).
3. Postgres again: name the codes that turned up (``db_units``), and find
   the units among them that are mapped on several maps (``db_groups``,
   #222). ``unit_groups`` lists each such unit once, its features summed
   over the maps in the box; the per-dataset lists keep them split by map.

The Postgres helpers are catalog.py's, shared with /features/at and the
report outputs. Each takes a connection, so the caller decides which tables
it reads: /report passes connections into the current data release (#192).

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
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any, get_args

from sqlalchemy import Connection

from .catalog import (
    NO_BORROWED,
    borrowed_descriptions,
    code_units,
    dataset_info,
    unit_info,
    with_borrowed,
)
from .features import (
    Box,
    FeatureFile,
    build_report_counts_sql,
    build_report_features_sql,
)
from .models import Classification, OutputFormat
from .search import bbox_area_km2, is_valid_bbox, units_of_code
from .unit_groups import Key, UnitGroups, lookup_groups


# Runs a features.py builder over some parquets (features.query_feature_files).
QueryFiles = Callable[
    [list[FeatureFile], Callable[[list[FeatureFile]], tuple[str, list]]], list[tuple]
]
# Names the unit codes of these datasets: (group_code_units, each dataset's
# unit_code_norms, map_unit_best rows by (dataset_id, unit_code_norm)), and
# optionally a fourth item, the codes' borrowed descriptions (catalog.Borrowed,
# #224).
UnitLookup = Callable[[list[str]], tuple]
# The unit groups of some (dataset_id, unit_code_norm) occurrences.
GroupLookup = Callable[[set[Key]], UnitGroups]

CLASSIFICATIONS = get_args(Classification)
OUTPUT_FORMATS = get_args(OutputFormat)


class ReportError(ValueError):
    """A report that can't be made as asked: an invalid box, or one over the
    area cap. The caller's mistake, so a job that hits one isn't retried."""


@dataclass(frozen=True)
class ReportParams:
    """GET /report's parameters, as a report job carries them, plus the
    files a job makes besides its JSON (``formats``, #187: outputs.py)."""

    minx: float
    miny: float
    maxx: float
    maxy: float
    classification: str | None = None
    geometry: bool = False
    formats: tuple[str, ...] = ()  # in OUTPUT_FORMATS order, each once

    @property
    def box(self) -> Box:
        return (self.minx, self.miny, self.maxx, self.maxy)

    @property
    def polygons(self) -> bool:
        """Whether the job reads every polygon in the box, which puts it
        under the geometry cap: the GeoJSON in the result, or any file
        (the summary cuts and measures the polygons too)."""
        return self.geometry or bool(self.formats)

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
            raise ReportError(
                f"classification must be one of {', '.join(CLASSIFICATIONS)}"
            )
        geometry = d.get("geometry", False)
        if not isinstance(geometry, bool):
            raise ReportError("geometry must be true or false")
        formats = d.get("formats") or []
        if not isinstance(formats, list) or not all(
            f in OUTPUT_FORMATS for f in formats
        ):
            raise ReportError(f"formats must be a list of {', '.join(OUTPUT_FORMATS)}")
        p = cls(
            **edges,
            classification=classification,
            geometry=geometry,
            formats=tuple(f for f in OUTPUT_FORMATS if f in formats),
        )
        validate_bbox(*p.box)
        return p

    def to_json(self) -> dict:
        """As POST /reports stores and queues them. ``formats`` only when
        there are any, so a report without files keeps the parameters (and
        the params_hash) it had before they existed, and a worker from
        before them can still run it."""
        d = {
            "minx": self.minx,
            "miny": self.miny,
            "maxx": self.maxx,
            "maxy": self.maxy,
            "classification": self.classification,
            "geometry": self.geometry,
        }
        if self.formats:
            d["formats"] = list(self.formats)
        return d


def validate_bbox(minx: float, miny: float, maxx: float, maxy: float) -> None:
    if not is_valid_bbox(minx, miny, maxx, maxy):
        raise ReportError("invalid bbox")


def check_area(
    box: Box,
    geometry: bool,
    *,
    max_area_km2: float,
    summary_max_area_km2: float,
    what: str = "/report",
    hint: str = " with geometry=true",
) -> None:
    """ReportError if the box is over the cap that applies: ``max_area_km2``
    with geometry, ``summary_max_area_km2`` without. A cap of 0 is none.
    ``hint`` names what put the box under the geometry cap, in the error."""
    area = bbox_area_km2(*box)
    cap = max_area_km2 if geometry else summary_max_area_km2
    if cap > 0 and area > cap:
        hint = hint if geometry else ""
        raise ReportError(
            f"bbox covers {area:,.0f} km²; {what}{hint} accepts up to "
            f"{cap:,.0f} km². Draw a smaller box."
        )


# --------------------------------------------------------------- Postgres


def db_units(connect: Callable[[], AbstractContextManager[Connection]]) -> UnitLookup:
    """The UnitLookup build_report names codes with, from the database.
    ``connect()`` opens the connection: ``engine.connect``, or main.py's
    ``_db(release)``."""

    def lookup(dataset_ids: list[str]):
        with connect() as conn:
            units, norms = code_units(conn, dataset_ids)
            return (
                units,
                norms,
                unit_info(conn, dataset_ids),
                borrowed_descriptions(conn, dataset_ids),
            )

    return lookup


def db_groups(connect: Callable[[], AbstractContextManager[Connection]]) -> GroupLookup:
    """The GroupLookup build_report finds unit groups with, from the
    database; none for data that has no groups (``unit_groups.group_tables``)."""

    def lookup(keys: set[Key]) -> UnitGroups:
        with connect() as conn:
            return lookup_groups(conn, keys)

    return lookup


# ----------------------------------------------------------------- the report


def parse_attrs(attrs) -> dict:
    try:
        return json.loads(attrs) if isinstance(attrs, str) else (attrs or {})
    except Exception:
        return {"_raw": attrs}


@dataclass
class ReportStats:
    """What a report read, for a job's metrics."""

    files: int = 0  # candidate parquets
    datasets: int = 0  # of them, with features in the box
    features: int = 0  # features in the box
    seconds: dict[str, float] = field(default_factory=dict)


def build_report(
    box: Box,
    *,
    classification: str | None,
    geometry: bool,
    catalog: Callable[[Box, str | None], list],
    query_files: QueryFiles,
    feature_url: Callable[[str], str],
    units: UnitLookup,
    groups: GroupLookup | None = None,
    release: str | None = None,
    stats: ReportStats | None = None,
    clock: Callable[[], float] | None = None,
) -> dict:
    """The report GET /report returns, as a dict for models.Report. No area
    cap here; the caller checks it (``check_area``).

    ``catalog(box, classification)`` gives the candidate dataset rows
    (``CATALOG_SQL``'s columns), ``query_files`` runs DuckDB over their
    parquets, ``feature_url`` turns an ``s3_feature_key`` into what DuckDB
    reads, ``units`` names the codes, and ``groups``, if given, finds the
    units mapped on several maps. ``release`` is the data release those read
    (models.Report's ``release``), None for the pipeline's tables."""
    clock = clock or time.perf_counter
    stats = stats if stats is not None else ReportStats()
    t0 = clock()

    out: dict[str, Any] = {
        "bbox": list(box),
        "geometry": geometry,
        "datasets": [],
        "unit_groups": [],
        "release": release,
    }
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
            hit, lambda fs: build_report_features_sql(fs, box)
        ):
            features[url].append((layer, parse_attrs(attrs), geom_json))
    stats.seconds["duckdb"] = round(clock() - t, 3)
    stats.datasets = len(counts)
    stats.features = sum(n for by_code in counts.values() for n in by_code.values())

    t = clock()
    hit_ids = [by_url[u]["id"] for u in counts]
    looked = units(hit_ids) if hit_ids else ({}, {}, {})
    code_units_, norms, info = looked[:3]
    borrowed = looked[3] if len(looked) > 3 else NO_BORROWED
    unit_of = {
        (url, code): units_of_code(
            code_units_, by_url[url]["id"], code, norms.get(by_url[url]["id"], set())
        )
        for url, by_code in counts.items()
        for code in by_code
        if code is not None
    }
    named = {(by_url[url]["id"], us[0]) for (url, _), us in unit_of.items() if us}
    unit_groups = groups(named) if groups is not None and named else UnitGroups()
    stats.seconds["units"] = round(clock() - t, 3)

    for url, by_code in counts.items():
        r = by_url[url]
        unit_rows = []
        for code, n in sorted(
            ((c, n) for c, n in by_code.items() if c is not None),
            key=lambda cn: (-cn[1], cn[0]),
        ):
            us = unit_of[(url, code)]
            own = info.get((r["id"], us[0])) if us else None
            # A code with no description here may borrow the same unit's
            # from a neighboring map (#224); the id stays this map's.
            u = with_borrowed(own, borrowed.for_code(r["id"], code))
            row = {
                "unit_code": code,
                "feature_count": n,
                "unit_id": own["id"] if own else None,
                "unit_code_norm": us[0] if us else None,
                "name": u["name"] if u else None,
                "group_id": unit_groups.group_of.get((r["id"], us[0])) if us else None,
            }
            if u and u["description_from"]:
                row["description_from"] = u["description_from"]
            unit_rows.append(row)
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
            d["features"] = [
                {
                    "unit_label": attrs.get(unit_col) if unit_col else None,
                    "source_layer": layer,
                    "attrs": attrs,
                    "geometry": json.loads(geom_json) if geom_json else None,
                }
                for layer, attrs, geom_json in features[url]
            ]
        out["datasets"].append(d)
    out["datasets"].sort(key=lambda d: (-d["feature_count_in_bbox"], d["title"] or ""))
    out["unit_groups"] = report_groups(out["datasets"], unit_groups)
    stats.seconds["total"] = round(clock() - t0, 3)
    return out


def report_groups(datasets: list[dict], unit_groups: UnitGroups) -> list[dict]:
    """models.ReportUnitGroup for each unit group among the report's units:
    the group once, with its features on every map in the box summed."""
    by_group: dict[int, dict] = {}
    for d in datasets:
        for u in d["units"]:
            gid = u.get("group_id")
            if gid is None:
                continue
            maps = by_group.setdefault(gid, {})
            m = maps.setdefault(
                d["id"],
                {
                    "dataset_id": d["id"],
                    "title": d["title"],
                    "unit_id": u["unit_id"],
                    "unit_code_norm": u["unit_code_norm"],
                    "unit_codes": [],
                    "feature_count": 0,
                    "name": u["name"],
                },
            )
            m["unit_codes"].append(u["unit_code"])
            m["feature_count"] += u["feature_count"]
    out = []
    for gid, maps in by_group.items():
        g = unit_groups.groups[gid]
        ordered = sorted(
            maps.values(), key=lambda m: (-m["feature_count"], m["title"] or "")
        )
        top = ordered[0]
        label = (
            (g.label_unit_id, g.label_code_norm, g.label_name)
            if g.label_unit_id
            else (top["unit_id"], top["unit_code_norm"], top["name"])
        )
        out.append(
            {
                "group_id": gid,
                "kind": g.kind,
                "unit_id": label[0],
                "unit_code_norm": label[1],
                "name": label[2],
                "member_count": len(g.members),
                "feature_count": sum(m["feature_count"] for m in ordered),
                "maps": [{k: v for k, v in m.items() if k != "name"} for m in ordered],
            }
        )
    out.sort(key=lambda g: (-g["feature_count"], g["unit_code_norm"] or ""))
    return out
