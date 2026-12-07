"""Map labels for Minnesota Geological Survey layers that carry only MGSCODE.

MGS coverages of the 1990s key each polygon on a six-digit MGSCODE
('44wxyz': 3 = surficial, then the project) and usually also give the label
printed on the map (MAP_LABEL / MAPLABEL / UNIT_CODE). Two regional
hydrogeologic assessments leave every label blank: RHA-2 (southwestern
Minnesota, codes 4435xx) and RHA-3 (southern Red River Valley, 4434xx). Their
plates describe the units under the labels, so without them nothing joins.

``mgs_codes.csv`` is MGS's own list for those two projects: section 3 of
MGSCODE.TXT (T.E. Wahl, Feb. 1995), shipped inside RHA-3's rrv.exe. The
labels were checked against both plates' legends (tbd, thd, tsd ...; Hro,
Qro, Qls ...). The list's general codes (443001 'o', 443002 'a') are left
out: each map prints its own label for those (RHA-2 has 'oh' for 443001).

:func:`add_labels` adds the label as the column ``MGS_LABEL``. The name says
it is derived; MGSCODE stays as it is.
"""

from __future__ import annotations

import csv
from functools import cache
from pathlib import Path

import pandas as pd

from ingest import sidecars

LABEL_COLUMN = "MGS_LABEL"
CODES_CSV = Path(__file__).with_name("mgs_codes.csv")
# Columns that hold the map label when MGS filled it in.
OWN_LABEL_COLUMNS = {"MAP_LABEL", "MAPLABEL", "UNIT_CODE", "LABEL"}
# At least this many of the layer's project codes, and this share of them,
# must be in the list.
MIN_CODES = 3
MIN_SHARE = 0.5


@cache
def code_list() -> dict[str, tuple[str, str]]:
    """{mgscode: (label, name)}."""
    with CODES_CSV.open(newline="") as f:
        return {r["mgscode"]: (r["label"], r["name"]) for r in csv.DictReader(f)}


def _code(v) -> str | None:
    try:
        return str(int(float(v)))
    except (TypeError, ValueError):
        return None


def _filled(col: pd.Series) -> bool:
    return bool(col.dropna().astype(str).str.strip().ne("").any())


def add_labels(df: pd.DataFrame) -> pd.DataFrame:
    """``df`` with ``MGS_LABEL`` from its MGSCODE column, when the layer
    gives no label of its own and its surficial codes are mostly in the list.
    Codes outside the list (lakes, bedrock, general codes) get no label."""
    code_col = next((c for c in df.columns if str(c).upper() == "MGSCODE"), None)
    if code_col is None or LABEL_COLUMN in df.columns:
        return df
    if any(str(c).upper() in OWN_LABEL_COLUMNS and _filled(df[c]) for c in df.columns):
        return df
    codes = df[code_col].map(_code)
    listed = code_list()
    surficial = {c for c in codes.dropna().unique() if c.startswith("443")}
    known = surficial & listed.keys()
    if len(known) < MIN_CODES or len(known) < MIN_SHARE * len(surficial):
        return df
    out = df.copy()
    out[LABEL_COLUMN] = pd.Series(
        [listed[c][0] if c in listed else None for c in codes],
        index=df.index,
        dtype=object,
    )
    return out


def name_units(df: pd.DataFrame) -> sidecars.SidecarUnits | None:
    """The list's name for each label :func:`add_labels` gave, as name-only
    lookup rows. Two codes can share a label (Qls: sand/silt and sand/gravel
    shorelines); the first name is kept."""
    if LABEL_COLUMN not in df.columns:
        return None
    by_label: dict[str, tuple[str, str]] = {}
    for code, (label, name) in code_list().items():
        by_label.setdefault(label, (code, name))
    labels = sorted(set(df[LABEL_COLUMN].dropna()))
    units = [
        sidecars._unit(
            label,
            name=by_label[label][1] or None,
            locator={"table": CODES_CSV.name, "mgscode": by_label[label][0]},
        )
        for label in labels
    ]
    return sidecars.SidecarUnits(
        description_source="lookup_table",
        path=CODES_CSV.name,
        kind="table",
        unit_column=LABEL_COLUMN,
        coverage=0.0,  # names only: nothing is described
        units=units,
    )
