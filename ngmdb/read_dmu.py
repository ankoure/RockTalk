"""Read a unit description / lookup table into canonical map_unit rows.

Handles the GeMS / NCGMP09 ``DescriptionOfMapUnits`` (from a geodatabase,
a GeMS "-open" CSV export, or a standalone DBF), NPS GRI ``<park>unit`` and
UGS ``*_GeoUnitsAttributes.csv``. Column names are mapped through the
family's crosswalk in :mod:`detect_schema`.

Every source row becomes a map_unit row, including DMU heading rows
(``ParagraphStyle`` = ``Heading...``, no ``MapUnit``), so the row count
matches the source table. Heading rows carry ``unit_code_raw = None``.
Descriptions are never truncated.
"""

from __future__ import annotations

import math
from pathlib import Path

import pandas as pd
import pyogrio

from detect_schema import CANONICAL_COLUMNS, Family, Layer


# Placeholder values GeMS tools and ArcGIS exports use for "no value".
_NULLS = {"", "<null>", "null", "none", "nan", "-"}


def normalize_unit_code(raw: str | None) -> str | None:
    """Stand-in for the #7 unit-code normaliser: trim only.

    Kept deliberately conservative (``Qal?`` and ``Qal`` stay distinct)
    until #7 defines the real rules.
    """
    if raw is None:
        return None
    s = str(raw).strip()
    return s or None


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
                return pd.read_csv(layer.path, dtype=str, keep_default_na=False,
                                   encoding=enc, skiprows=skip)
            except UnicodeDecodeError:
                continue
        return pd.read_csv(layer.path, dtype=str, keep_default_na=False,
                           encoding="utf-8", encoding_errors="replace")
    df = pyogrio.read_dataframe(layer.path, layer=layer.layer, read_geometry=False)
    return pd.DataFrame(df)


def _column_lookup(df: pd.DataFrame) -> dict[str, str]:
    return {c.lower(): c for c in df.columns}


def map_rows(df: pd.DataFrame, family: Family) -> list[dict]:
    """Map a source table onto canonical map_unit columns via the crosswalk."""
    cols = _column_lookup(df)
    if family.columns.get("unit_code", "").lower() not in cols:
        raise ValueError(
            f"{family.name} unit table has no {family.columns.get('unit_code')!r} column; "
            f"columns: {list(df.columns)}"
        )

    rows = []
    for rec in df.to_dict(orient="records"):
        out = {c: None for c in CANONICAL_COLUMNS}
        for canon, src in family.columns.items():
            srcs = src if isinstance(src, tuple) else (src,)
            vals = [_clean(rec.get(cols[s.lower()])) for s in srcs if s.lower() in cols]
            vals = [v for v in vals if v]
            out[canon] = "; ".join(vals) if vals else None
        if all(out[c] is None for c in CANONICAL_COLUMNS):
            continue  # fully blank row
        out["unit_code_raw"] = out.pop("unit_code")
        out["unit_code_norm"] = normalize_unit_code(out["unit_code_raw"])
        rows.append(out)
    return rows


def read_units(layer: Layer, family: Family, locator_root: Path) -> list[dict]:
    """Read ``layer`` and return map_unit dicts with a ``source_locator``."""
    key = family.columns.get("unit_code")
    df = read_table(layer, key if isinstance(key, str) else None)
    rows = map_rows(df, family)
    try:
        container = str(layer.path.relative_to(locator_root))
    except ValueError:
        container = layer.path.name
    table = layer.layer or layer.path.stem
    for i, r in enumerate(rows):
        r["source_locator"] = {"table": table, "container": container, "row": i}
    return rows
