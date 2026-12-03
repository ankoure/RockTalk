"""The map's unit schema, written by build_tiles.py (docs/tile_schema.md).

One schema, four places, all static next to the tile archive and public:

- **polygons** (``geology`` layer): what the map draws and filters. One short
  value per field: each tile keeps its own copy of every key and value, so
  long or repeated text costs most here (``POLYGON_FIELDS``);
- **``units/<dataset_id>.json``**: each unit of one map, by the polygons'
  ``unit_code``: its name, description, every value its text mentions,
  thickness and clast-size statements, where a borrowed description is from,
  its unit group (``unit_entry``). The popup fetches it on a click;
- **``datasets.json``**: every map, by ``dataset_id`` (``dataset_entry``);
- **``vocab.json``**: every field, its values and their synonyms, the GeMS
  GeoMaterial names, the schema version (``vocab``).

Text a source's terms don't let us redistribute (``api.catalog.exportable_ids``
says which: the rule exports use) stays out of all four: the description and
the quoted thickness statements. Values the parser read from that text (a
genesis, a thickness in feet) go in, as facts about the unit.

The keyword fields come from geo_keywords.py: a field's primary value (from
the unit's name and first sentence) on the polygon, everything its text
mentions in the units file. Parsing is the slow part (about 3 ms a unit), so
``prime`` runs it on every distinct unit at once, in processes.
"""

from __future__ import annotations

import csv
import os
import re
from collections.abc import Iterable, Mapping
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from publish import geo_keywords as gk

SCHEMA_VERSION = gk.SCHEMA_VERSION
FIELDS_SOURCE = f"rules-v{SCHEMA_VERSION}"  # "hand" once a unit is hand-labelled

POLYGON_KEYWORD_FIELDS: tuple[str, ...] = tuple(
    f for f in gk.KEYWORDS if f not in gk.MENTION_ONLY
)
# Written by build_tiles beside these (unchanged): dataset_id, unit_code,
# classification, geomaterial_key, age_min_ma, age_max_ma, unit_group, minzoom.
POLYGON_FIELDS: tuple[str, ...] = (
    "age",
    "unit_kind",
    *POLYGON_KEYWORD_FIELDS,
    "formation",
    "thickness_min_ft",
    "thickness_max_ft",
    "clast_max_ft",
    "fields_source",
)

FIELD_LABELS = {
    "age": "Age",
    "unit_kind": "Kind",
    "genesis": "Genesis",
    "landform": "Landform",
    "material": "Material",
    "gradation": "Gradation",
    "structure": "Structure",
    "consolidation": "Consolidation",
    "density": "Relative density",
    "consistency": "Consistency",
    "plasticity": "Plasticity",
    "chemistry": "Chemistry",
    "drainage": "Drainage",
    "topography": "Topography",
    "uscs": "USCS",
    "hazard": "Hazard",
    "thickness_desc": "Thickness (described)",
    "lithology": "Rock types",
    "rock_descriptor": "Rock descriptors",
    "formation": "Formation",
    "thickness_min_ft": "Thickness, min (ft)",
    "thickness_max_ft": "Thickness, max (ft)",
    "clast_max_ft": "Largest clast (ft)",
    "fields_source": "Values from",
}
APPLIES_TO = {
    **{f: "clay" for f in gk.CLAY_ONLY},
    **{f: "sand and gravel" for f in gk.SAND_GRAVEL_ONLY},
}

GEOMATERIAL_CSV = (
    Path(__file__).resolve().parents[1] / "harmonize" / "vocab" / "geomaterial_dict.csv"
)

_parsed: dict[tuple, gk.UnitFields] = {}


# ------------------------------------------------------------------- units


def unit_key(u: Mapping) -> tuple:
    """What a unit's fields are parsed from (geo_keywords.parse_unit's
    arguments): two units with the same columns parse alike."""
    return tuple(
        (u.get(c) or "").strip() or None
        for c in ("name", "full_name", "age_text", "geomaterial", "description")
    )


def _parse(key: tuple) -> gk.UnitFields:
    return gk.parse_unit(*key)


def unit_fields(u: Mapping) -> gk.UnitFields:
    key = unit_key(u)
    got = _parsed.get(key)
    if got is None:
        got = _parsed[key] = _parse(key)
    return got


def prime(units: Iterable[Mapping], jobs: int | None = None) -> int:
    """Parse every unit not parsed yet, ``jobs`` processes at once, so
    ``unit_fields`` later only looks them up. Returns how many were parsed."""
    todo = sorted(
        {k for k in map(unit_key, units) if any(k) and k not in _parsed},
        key=lambda k: tuple(x or "" for x in k),
    )
    jobs = jobs or os.cpu_count() or 1
    if jobs <= 1 or len(todo) < 200:
        for k in todo:
            _parsed[k] = _parse(k)
        return len(todo)
    with ProcessPoolExecutor(jobs) as pool:
        for k, got in zip(todo, pool.map(_parse, todo, chunksize=64)):
            _parsed[k] = got
    return len(todo)


def age_label(max_name: str | None, min_name: str | None) -> str | None:
    """The harmonised age interval by name, oldest first: "Pleistocene",
    "Illinoian to Holocene"."""
    if max_name and min_name and max_name != min_name:
        return f"{max_name} to {min_name}"
    return max_name or min_name


def unit_kind(hkey: str | None, classification: str | None = None) -> str | None:
    """Surficial, bedrock or mixed, from the unit's GeMS GeoMaterial: 01.01
    sediment and 06.03 made land are surficial; sedimentary (01.02),
    igneous (03), igneous and metamorphic (04), metamorphic (05) rock and
    06.02 rock are bedrock; 02 and 06.01 mix them. A unit without one takes
    its map's classification, if that is surficial or bedrock."""
    if hkey:
        if hkey.startswith(("01.01", "06.03")):
            return "surficial"
        if hkey.startswith(("01.02", "03", "04", "05", "06.02")):
            return "bedrock"
        if hkey.startswith(("02", "06.01")):
            return "mixed"
    return classification if classification in ("surficial", "bedrock") else None


def polygon_properties(
    f: gk.UnitFields | None, age: str | None = None, kind: str | None = None
) -> dict:
    """A unit's POLYGON_FIELDS that have a value. ``age`` and ``kind`` come
    from its harmonised values (age_label, unit_kind)."""
    out: dict = {"age": age, "unit_kind": kind}
    if f is not None:
        out.update(f.primary)
        lo, hi = f.thickness_range()
        out.update(
            formation=f.formation,
            thickness_min_ft=lo,
            thickness_max_ft=hi,
            clast_max_ft=f.clast_max_ft(),
            fields_source=FIELDS_SOURCE,
        )
    return {k: out[k] for k in POLYGON_FIELDS if out.get(k) is not None}


def unit_entry(
    u: Mapping, f: gk.UnitFields, text_public: bool, group: Mapping | None = None
) -> dict:
    """A unit in its map's units file. ``u`` is the unit as
    ``api.catalog.with_borrowed`` gives it; ``group`` is ``{"id": ...,
    "datasets": [...]}`` for a unit mapped on several sheets (#222)."""
    out: dict = {
        "name": (u.get("name") or "").strip() or None,
        "full_name": (u.get("full_name") or "").strip() or None,
        "age_text": (u.get("age_text") or "").strip() or None,
        "lithology_text": (u.get("geomaterial") or "").strip() or None,
        "geomaterial": u.get("geomaterial_std"),
        "description_source": u.get("description_source")
        if u.get("description")
        else None,
        "mentions": f.mentions or None,
        "thickness": [_measure(d, text_public) for d in f.thickness] or None,
        "clasts": [_measure(d, text_public) for d in f.clasts] or None,
        "fields_source": FIELDS_SOURCE,
        "group": dict(group) if group else None,
    }
    if text_public and u.get("description"):
        out["description"] = gk.clean_description(u["description"])
    b = u.get("description_from")
    if b:
        out["description_from"] = {
            "dataset_id": b["dataset"]["id"],
            "label": b["label"],
            "unit_code_norm": b["unit_code_norm"],
        }
    return {k: v for k, v in out.items() if v is not None}


def _measure(d: gk.Depth, text_public: bool) -> dict:
    m = d.as_dict()
    if not text_public:
        del m["text"]  # a quote from the source
    return {k: v for k, v in m.items() if v is not None}


# ---------------------------------------------------------------- datasets


def scale_label(denominator: int | None) -> str | None:
    """24000 -> "1:24K", the schema's form; 62500 -> "1:62.5K";
    1000000 -> "1:1M"."""
    if not denominator:
        return None
    if denominator >= 1_000_000:
        return f"1:{denominator / 1_000_000:g}M"
    return f"1:{denominator / 1000:g}K"


US_STATES = (
    "Alabama",
    "Alaska",
    "Arizona",
    "Arkansas",
    "California",
    "Colorado",
    "Connecticut",
    "Delaware",
    "Florida",
    "Georgia",
    "Hawaii",
    "Idaho",
    "Illinois",
    "Indiana",
    "Iowa",
    "Kansas",
    "Kentucky",
    "Louisiana",
    "Maine",
    "Maryland",
    "Massachusetts",
    "Michigan",
    "Minnesota",
    "Mississippi",
    "Missouri",
    "Montana",
    "Nebraska",
    "Nevada",
    "New Hampshire",
    "New Jersey",
    "New Mexico",
    "New York",
    "North Carolina",
    "North Dakota",
    "Ohio",
    "Oklahoma",
    "Oregon",
    "Pennsylvania",
    "Rhode Island",
    "South Carolina",
    "South Dakota",
    "Tennessee",
    "Texas",
    "Utah",
    "Vermont",
    "Virginia",
    "Washington",
    "West Virginia",
    "Wisconsin",
    "Wyoming",
    "Puerto Rico",
)
# Longest first, so "West Virginia" is found before "Virginia".
_STATE_RE = re.compile(
    r"\b(" + "|".join(sorted(map(re.escape, US_STATES), key=len, reverse=True)) + r")\b"
)
_QUAD_RE = re.compile(r"\bquadrangles?\b", re.I)
# One piece of a quadrangle's size: 7.5, 30', 60-minute, 1°, 4 degrees,
# 1:100,000, [15-minute], x, by. A number after a letter and a hyphen is
# part of the name (Alaska's "Big Delta D-4").
_SIZE = (
    r"(?:1\s*:\s*[\d,]+|\[[^\]]*\]"
    r"|(?<![\w.-])\d+(?:\.\d+)?\s*(?:['’′\"°]+|-?\s*(?:minutes?|degrees?)\b|-)?"
    r"|(?<!\w)(?:x|×|by|minutes?|degrees?)(?!\w)|-)"
)
_SIZE_TAIL = re.compile(_SIZE + r"\s*$", re.I)
_SIZE_HEAD = re.compile(r"^(?:\s*" + _SIZE + r")+\s*", re.I)
_LEAD = re.compile(r".*\b(?:of|in|for|from|including)\s+(?:the\s+)?", re.I | re.S)
# "the Middle Gila River Area, Grayback 7.5' Quadrangle": the quadrangle
# is what follows the area.
_AREA = re.compile(r".*\bareas?,\s*", re.I | re.S)


def quad_name(title: str | None) -> str | None:
    """The quadrangle a map's title names, with the first state it gives
    after it: "Surficial Geology of the Kearney 7.5 Minute Quadrangle,
    Nebraska" -> "Kearney, Nebraska". None when it names no quadrangle."""
    m = _QUAD_RE.search(title or "")
    if not m:
        return None
    head = title[: m.start()].rstrip()
    head = re.split(r":\s", head)[-1]  # not the colon of a scale, 1:100,000
    while (t := _SIZE_TAIL.search(head)) and t.start() < len(head):
        head = head[: t.start()].rstrip()
    head = _AREA.sub("", head)
    head = _LEAD.sub("", head)
    head = _SIZE_HEAD.sub("", head).strip(" ,.-")
    if not re.search(r"[A-Z]", head) or len(head) > 80:
        return None
    states = _STATE_RE.findall(title[m.end() :])
    return f"{head}, {states[0]}" if states else head


def citation(d: Mapping) -> str | None:
    """A map's reference: "Authors, Year, Title: Publisher, Series, scale
    1:24,000." Parts it doesn't have are left out."""

    def clean(s, keep_period: bool = False) -> str:
        s = re.sub(r"\s+", " ", str(s or "")).strip(" ,;")
        return s if keep_period else s.rstrip(".")

    title = clean(d.get("title"))
    if not title:
        return None
    authors = clean(d.get("authors"), keep_period=True)  # "Joeckel, R.M."
    head = ", ".join(p for p in (authors, clean(d.get("publication_date")), title) if p)
    tail = ", ".join(
        p for p in (clean(d.get("publisher")), clean(d.get("series"))) if p
    )
    scale = clean(d.get("map_scale"))
    if scale:
        tail = f"{tail}, scale {scale}" if tail else f"scale {scale}"
    return f"{head}: {tail}." if tail else f"{head}."


DATASET_FIELDS: tuple[str, ...] = ("map_scale", "quadname", "website_url", "citation")
# What datasets.json gives for each map besides its schema fields: what a
# popup shows of it, and where it is drawn. ``source_map_scale`` is the scale
# as the source states it.
ENTRY_COLUMNS = (
    "title",
    "authors",
    "publisher",
    "series",
    "publication_date",
    "classification",
    "minzoom",
    "feature_count",
)


def dataset_properties(d: Mapping, denominator: int | None) -> dict[str, str]:
    """A map's schema fields (DATASET_FIELDS that have a value)."""
    out = {
        "map_scale": scale_label(denominator),
        "quadname": quad_name(d.get("title")),
        "website_url": (d.get("source_url") or "").strip() or None,
        "citation": citation(d),
    }
    return {k: v for k, v in out.items() if v}


def dataset_entry(d: Mapping, denominator: int | None, text_public: bool) -> dict:
    """A map's entry in datasets.json. ``text_public`` says whether its
    units file carries descriptions: where it doesn't (its terms don't let
    us redistribute them), only the API gives them, to a signed-in user."""
    out = {k: d.get(k) for k in ENTRY_COLUMNS if d.get(k) is not None}
    if d.get("map_scale"):
        out["source_map_scale"] = d["map_scale"]
    if denominator:
        out["scale_denominator"] = denominator
    return out | dataset_properties(d, denominator) | {"text_public": text_public}


# ------------------------------------------------------------------- vocab


def geomaterial_names() -> dict[str, str]:
    """GeMS GeoMaterialDict: hierarchy key -> term."""
    with open(GEOMATERIAL_CSV, encoding="utf-8-sig", newline="") as f:
        return {r["HierarchyKey"]: r["GeoMaterial"] for r in csv.DictReader(f)}


def vocab() -> dict:
    """vocab.json: every field of the schema, where it lives, and its
    values with their synonyms."""
    fields: dict[str, dict] = {}
    for name in POLYGON_FIELDS:
        fields[name] = {"label": FIELD_LABELS[name], "where": "polygon"}
    for name in sorted(gk.MENTION_ONLY):
        fields[name] = {"label": FIELD_LABELS[name], "where": "units"}
    for name, groups in gk.KEYWORDS.items():
        fields[name]["values"] = {g[0]: g[1:] for g in groups}
        if name in APPLIES_TO:
            fields[name]["applies_to"] = APPLIES_TO[name]
    fields["unit_kind"]["values"] = {k: [] for k in ("surficial", "bedrock", "mixed")}
    fields["age"]["note"] = (
        "harmonised interval (age_max_ma..age_min_ma) by name, oldest first"
    )
    fields["formation"]["note"] = "the stratigraphic name in the unit's name"
    for k in ("thickness_min_ft", "thickness_max_ft"):
        fields[k]["note"] = "the first thickness statement in the description, in feet"
    return {
        "schema_version": SCHEMA_VERSION,
        "fields_source": FIELDS_SOURCE,
        "fields": fields,
        "geomaterial": geomaterial_names(),
    }
