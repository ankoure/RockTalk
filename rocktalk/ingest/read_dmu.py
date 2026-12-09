"""Read a unit description / lookup table into canonical map_unit rows.

Handles the GeMS / NCGMP09 ``DescriptionOfMapUnits`` (from a geodatabase,
a GeMS "-open" CSV export, or a standalone DBF) and NPS GRI ``<park>unit``.
Column names are mapped through the family's crosswalk in
:mod:`detect_schema`.

Families with no unit table (UGS, MBMG, SDGS, DOGAMI legacy, USGS ARC/INFO)
carry unit text on the polygons; :func:`units_from_attributes` collapses
those to one row per distinct unit code (``description_source='attribute'``).
UGS lookup tables are read by the sidecar search (sidecars.py).

Every source row becomes a map_unit row, including DMU heading rows
(``ParagraphStyle`` = ``Heading...``, no ``MapUnit``), so the row count
matches the source table. Heading rows carry ``unit_code_raw = None``.
Descriptions are never truncated.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path

import pandas as pd
import pyogrio

from ingest.detect_schema import (
    CANONICAL_COLUMNS,
    Family,
    Layer,
    map_id,
    scope_columns,
    snake_columns,
    snake_key,
)
from units.unit_codes import fold_unit_code, normalize_unit_code


# Placeholder values GeMS tools and ArcGIS exports use for "no value".
_NULLS = {"", "<null>", "null", "none", "nan", "-", "n/a"}


# "Name: text", "Name; text", "Name. Text", "NAME - TEXT": a label followed
# by at least two words of description.
_NAME_THEN_TEXT = re.compile(r"(?:[:;]|\.\s|\s-\s)\s*\S+\s+\S+")


def _clean(v):
    if v is None:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    if isinstance(v, bytes):
        v = v.decode("utf-8", errors="replace")
    s = str(v).strip()
    return None if s.lower() in _NULLS else s


def _csv_header_row(path: Path, encoding: str, key_column: str | None) -> int:
    """Index of the header line: the first row with a cell exactly equal to
    ``key_column``. Some exports (PA Allentown) put a banner and a field
    dictionary ('MapUnit: Map unit symbol', ...) above the real header."""
    if not key_column:
        return 0
    import csv

    with open(path, encoding=encoding, newline="") as fh:
        for i, row in enumerate(csv.reader(fh)):
            if i >= 100:
                break
            if key_column.lower() in {c.strip().lower() for c in row}:
                return i
    return 0


def read_table(layer: Layer, key_column: str | None = None) -> pd.DataFrame:
    """Read a non-spatial table as strings, without geometry.

    ``key_column`` (e.g. 'MapUnit') is used to locate the header row of CSVs.
    """
    if layer.path.suffix.lower() == ".csv":
        for enc in ("utf-8-sig", "cp1252"):
            try:
                skip = _csv_header_row(layer.path, enc, key_column)
                return pd.read_csv(
                    layer.path,
                    dtype=str,
                    keep_default_na=False,
                    encoding=enc,
                    skiprows=skip,
                )
            except UnicodeDecodeError:
                continue
        return pd.read_csv(
            layer.path,
            dtype=str,
            keep_default_na=False,
            encoding="utf-8",
            encoding_errors="replace",
        )
    df = pyogrio.read_dataframe(layer.path, layer=layer.layer, read_geometry=False)
    return pd.DataFrame(df)


def _column_lookup(df: pd.DataFrame) -> dict[str, str]:
    return {c.lower(): c for c in df.columns}


def _resolve(cols: dict[str, str], src: str) -> list[str]:
    """Actual column names for crosswalk entry ``src`` (case-insensitive, globs allowed)."""
    key = src.lower()
    if key in cols:
        return [cols[key]]
    if any(ch in key for ch in "*?["):
        return [orig for low, orig in cols.items() if fnmatchcase(low, key)]
    # The same name in snake case (Washington GS: Map_Unit, Full_Name).
    snake = snake_columns(cols.values())
    return [snake[k]] if (k := snake_key(src)) in snake else []


def map_rows(
    df: pd.DataFrame,
    family: Family,
    columns: dict | None = None,
    scope: str | None = None,
) -> list[dict]:
    """Map a source table onto canonical map_unit columns via the crosswalk.

    ``columns`` defaults to the family's unit-table crosswalk. With
    ``scope`` (``Family.map_scope``), each row also gets ``map_id``: the id
    of its map (:func:`detect_schema.map_id`; None when the table has no
    column for it).
    """
    columns = family.columns if columns is None else columns
    cols = _column_lookup(df)
    if not _resolve(cols, columns.get("unit_code", "")):
        raise ValueError(
            f"{family.name} unit table has no {columns.get('unit_code')!r} column; "
            f"columns: {list(df.columns)}"
        )
    resolved = {
        canon: [
            c
            for s in (src if isinstance(src, tuple) else (src,))
            for c in _resolve(cols, s)
        ]
        for canon, src in columns.items()
    }
    scope_cols = scope_columns(family, df.columns) if scope else ()

    rows = []
    for rec in df.to_dict(orient="records"):
        out = {c: None for c in CANONICAL_COLUMNS}
        for canon, srcs in resolved.items():
            # Repeats add nothing: MBMG's MapUnitAgeMin = MapUnitAgeMax for
            # most units ('Late Cretaceous; Late Cretaceous').
            vals = list(
                dict.fromkeys(v for v in (_clean(rec.get(c)) for c in srcs) if v)
            )
            out[canon] = "; ".join(vals) if vals else None
        if all(out[c] is None for c in CANONICAL_COLUMNS):
            continue  # fully blank row
        out["unit_code_raw"] = out.pop("unit_code")
        out["unit_code_norm"] = normalize_unit_code(out["unit_code_raw"])
        out["unit_code_fold"] = fold_unit_code(out["unit_code_norm"])
        if scope:
            out["map_id"] = map_id(family, [_clean(rec.get(c)) for c in scope_cols])
        rows.append(out)
    return rows


def read_units(layer: Layer, family: Family, locator_root: Path) -> list[dict]:
    """Read ``layer`` and return map_unit dicts with a ``source_locator``.

    A family with a ``map_scope`` gives each row its ``map_id``, and names
    the map in the locator too (``{"product_id": ...}``)."""
    key = family.columns.get("unit_code")
    df = read_table(layer, key if isinstance(key, str) else None)
    rows = map_rows(df, family, scope=family.map_scope)
    try:
        container = str(layer.path.relative_to(locator_root))
    except ValueError:
        container = layer.path.name
    table = layer.layer or layer.path.stem
    for i, r in enumerate(rows):
        r["source_locator"] = {"table": table, "container": container, "row": i}
        if r.get("map_id"):
            r["source_locator"][family.map_scope] = r["map_id"]
    return rows


def _pick(values: list[str], longest: bool) -> str | None:
    """Most common value (ties: longest), or simply the longest."""
    if not values:
        return None
    if longest:
        return max(values, key=len)
    counts = Counter(values)
    return max(counts, key=lambda v: (counts[v], len(v)))


def units_from_attributes(
    df: pd.DataFrame, family: Family, layer_name: str, container: str | None = None
) -> list[dict]:
    """One map_unit dict per distinct unit code on a polygon layer.

    Polygons with no unit code are ignored. Where polygons of one unit
    disagree, the most common name/age wins and the longest description
    wins (shapefile exports cut text at ~254 characters, so longer is
    better). Rows carry ``description_source='attribute'``.

    When the family names several possible unit columns, the first one
    the layer has is the unit code. With ``family.label_max_len``, a
    description value that short is a unit name ("alluvium", "lake
    deposits, fine-grained") and becomes the name, unless it reads as a
    name then text ("kame: gravel, sand & boulders", "Moraine. Ridge
    composed of glacial till.", "LAKE SAND - WELL SORTED ..."). Vermont
    layers mix the two in one column (Woodstock, Calais).
    """
    if not family.attribute_columns:
        return []
    columns = dict(family.attribute_columns)
    if not isinstance(family.unit_column, str) and family.unit_columns:
        unit_column = family.unit_column_in(df.columns)
        if unit_column is None:
            raise ValueError(
                f"{family.name} layer has none of the unit columns "
                f"{family.unit_columns}; columns: {list(df.columns)}"
            )
        columns["unit_code"] = unit_column
    per_poly = map_rows(df, family, columns)
    if family.label_max_len:
        for r in per_poly:
            d = r["description"]
            if d and len(d) <= family.label_max_len and not _NAME_THEN_TEXT.search(d):
                r["name"] = r["name"] or d
                r["description"] = None
    by_code: dict[str, list[dict]] = {}
    for r in per_poly:
        if r["unit_code_norm"] is not None:
            by_code.setdefault(r["unit_code_norm"], []).append(r)

    unit_src = columns["unit_code"]
    out = []
    for code, polys in by_code.items():
        row = {
            c: _pick([p[c] for p in polys if p.get(c)], longest=(c == "description"))
            for c in CANONICAL_COLUMNS
            if c != "unit_code"
        }
        row["unit_code_raw"] = _pick([p["unit_code_raw"] for p in polys], longest=False)
        row["unit_code_norm"] = code
        row["description_source"] = "attribute"
        row["source_locator"] = {
            "layer": layer_name,
            **({"container": container} if container else {}),
            "column": unit_src,
            "polygons": len(polys),
        }
        out.append(row)
    return out
