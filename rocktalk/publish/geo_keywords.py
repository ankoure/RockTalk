"""
geo_keywords.py - the keyword vocabulary and parser of the map's unit schema.

docs/tile_schema.md is the schema: what each field means, where it lives
(the tiles, a map's units file, datasets.json) and the rules. This module is
its keyword half: the vocabularies, and the parser that reads a unit's text.

Each field is a list of groups. The FIRST term of a group is the canonical
value; the others are synonyms that resolve to it. A term sits in one field
only (validate() checks within a field; test_geo_keywords checks across
them), so "Landslide" is a genesis and never a landform.

A unit gets two things per field:

* ``primary``: the first value found in the unit's name, then its stated
  age, its stated lithology and the first sentence of its description. That
  is what the unit *is*: one value, which the tiles carry.
* ``mentions``: every value in all of its text, in order. A description
  says what lies under and beside a unit too ("overlies till", "derived
  from bedrock"), so these go in the units file, not on the polygon.

    >>> from geo_keywords import parse_unit
    >>> u = parse_unit(name="Peoria Loess",
    ...                description="Massive calcareous clayey silt. Overlies till. 2-10 m thick.")
    >>> u.primary["genesis"], u.primary["material"], u.mentions["genesis"]
    ('Eolian', 'Clayey Silt', ['Eolian', 'Till'])
    >>> u.thickness[0].as_string(), u.formation
    ('6.6-32.8,19.7', 'Peoria Loess')

Text rules (from the schema notes):

* 20240315: hyphens are removed before matching. Here every dash, colon and
  pipe becomes a space, in the text and in the terms alike, so
  "Semi-consolidated" matches "semi-consolidated" and "semi consolidated",
  and "10-30 ft" becomes "10 30 ft". Accents are stripped and curly quotes
  straightened.
* Stored descriptions: colons and pipes become " - " (clean_description).
* Whole words only, longest phrase first, and each stretch of text is
  claimed by one term per field: "very dense silty clay loam" is Very Dense
  and Silty Clay Loam, not also Dense, Clay or Loam.
* USCS codes (CL, SP-SM, GP/GC) match in capitals only, and only in a text
  that says it uses the Unified Soil Classification (USCS_CONTEXT); without
  that, "SW" is a direction and "SC" a sample number.
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from dataclasses import dataclass, field

SCHEMA_VERSION = 2

# ---------------------------------------------------------------------------
# Vocabularies
# ---------------------------------------------------------------------------

KEYWORDS: dict[str, list[list[str]]] = {
    # How the unit formed: the process or environment that laid it down.
    "genesis": [
        [
            "Alluvium",
            "Alluvial",
            "Alluviated",
            "Fluvium",
            "Fluvial",
            "Fluviatile",
            "Water laid",
            "Water worked",
            "Water deposited",
            "Water sorted",
            "Overbank",
            "Stream deposits",
            "Stream alluvium",
            "Floodplain deposits",
            "Flood plain deposits",
            "Channel deposits",
            "Alluvial fan deposits",
            "River deposits",
            "Stream gravel",
            "Stream gravels",
            "Stream sediments",
            "Deposited by water",
            "Deposited by streams",
            "Deposits in channels",
            "Sheetflood",
            "Sheetflood deposits",
            "Sheet flood",
        ],
        [
            "Artificial",
            "Artificial or Modified",
            "Artificial Fill",
            "Made land",
            "Made ground",
            "Altered Materials",
            "Coal Ash",
            "Cut and Fill",
            "Disturbed Areas",
            "Disturbed Materials",
            "Dredge",
            "Dredged Material",
            "Dredge spoil",
            "Dump",
            "Excavated",
            "Fill Material",
            "Human transported",
            "Man made",
            "Mine Spoil",
            "Mining Spoil",
            "Mine Tailings",
            "Oil Waste",
            "Quarry Waste",
            "Tailing",
            "Tailings",
            "Waste Material",
            "Waste Rock",
            "Landfill",
            "Sanitary landfill",
        ],
        [
            "Coastal",
            "Beach",
            "Beach deposits",
            "Shoreline deposits",
            "Barrier island",
            "Nearshore",
            "Lagoon",
            "Lagoonal",
            "Washover",
        ],
        ["Bedrock", "Exposed Bedrock", "Bedrock Outcrop", "Rock outcrop"],
        ["Colluvium", "Colluvial", "Slopewash", "Slope wash", "Hillslope deposits"],
        ["Glacial", "Drift", "Glacial Drift", "Glacial deposits", "Glacial Deposit"],
        [
            "Till",
            "Glacial Till",
            "Basal Till",
            "Lodgement Till",
            "Lodgment till",
            "Melt out Till",
            "Meltout Till",
            "Subglacial Till",
            "Supraglacial Till",
            "Ablation till",
            "Ablation",
        ],
        [
            "Glaciofluvial",
            "Outwash",
            "Meltwater",
            "Ice Contact",
            "Ice contact deposits",
            "Stratified drift",
            "Valley train",
            "Proglacial",
        ],
        ["Glaciolacustrine", "Glacial lake deposits", "Glacial lake sediment"],
        ["Glaciomarine", "Glaciomarine Deposit"],
        [
            "Eolian",
            "Aeolian",
            "Loess",
            "Loess like",
            "Wind Reworked",
            "Wind deposited",
            "Wind sorted",
            "Wind blown",
            "Windblown",
            "Dune sand",
        ],
        ["Lacustrine", "Lake deposits", "Lake sediment", "Lake sediments", "Lake bed"],
        ["Playa", "Playa deposits"],
        [
            "Landslide",
            "Landslides",
            "Scree",
            "Talus",
            "Avalanche",
            "Debris Flow",
            "Debris Slide",
            "Debris Spread",
            "Debris Topple",
            "Earth Spread",
            "Earthspread",
            "Earth Flow",
            "Earthflow",
            "Mass Movement",
            "Mass wasting",
            "Lateral Spread",
            "Mudflow",
            "Mud Flow",
            "Rock Fall",
            "Rockfall",
            "Rock Spread",
            "Rockspread",
            "Earth Slide",
            "Earthslide",
            "Rotational Earth Slide",
            "Rotational Slide",
            "Slump",
            "Slumps",
            "Sand Flow",
            "Sandflow",
            "Slide Deposits",
            "Topple Deposits",
        ],
        [
            "Marine",
            "Estuarine",
            "Tidal",
            "Fluviomarine",
            "Fluvio Marine",
            "Shallow marine",
        ],
        ["Wetland", "Swamp", "Bog", "Marsh", "Fen", "Swamp deposits", "Marsh deposits"],
        ["Residual", "Residuum", "Saprolite"],
        ["Volcanic", "Pyroclastic", "Cinders", "Tephra"],
        ["Unknown Origin", "Uncertain Origin"],
    ],
    # The unit's shape on the ground. Deposits named for a landform
    # ("terrace deposits") say nothing of genesis here.
    "landform": [
        [
            "Moraine",
            "Moraines",
            "End moraine",
            "Terminal moraine",
            "Recessional moraine",
            "Ground moraine",
        ],
        ["Esker", "Eskers"],
        ["Kame", "Kames", "Kame terrace"],
        ["Drumlin", "Drumlins"],
        ["Kettle", "Kettles", "Kettled", "Kettle hole"],
        ["Crag and Tail"],
        ["Roche Moutonnee", "Roche moutonee"],
        ["Terrace", "Terraces", "Stream terrace"],
        ["Floodplain", "Flood plain", "Floodplains"],
        ["Fan", "Fans", "Alluvial fan", "Alluvial fans"],
        ["Delta", "Deltas"],
        ["Dune", "Dunes", "Sand dune", "Sand dunes"],
        ["Channel", "Channels", "Stream channel"],
        ["Valley", "Valleys", "Buried Valley", "Spillway", "Trough"],
        ["Ridge", "Ridges"],
        ["Bluff", "Bluffs"],
        ["Escarpment"],
        ["Hummocky", "Hummock", "Hummocks"],
        [
            "Plain",
            "Plains",
            "Till Plain",
            "Outwash plain",
            "Alluvial Plain",
            "Lake plain",
            "Flats",
        ],
        ["Gully", "Gullies", "Gullied"],
        ["Karst", "Sinkhole", "Sinkholes"],
        ["Boulder Field"],
        ["Pit", "Pits", "Borrow Pit", "Gravel pit"],
        ["Quarry", "Quarries", "Open Pit Mine"],
    ],
    # Texture or material name. Grain size lives here ("Fine Sand"), not in
    # gradation.
    "material": [
        ["Clay", "Clays", "Clayey"],
        ["Silty Clay"],
        ["Sandy Clay"],
        ["Silty Clay Loam"],
        ["Sandy Clay Loam"],
        ["Clay Loam"],
        ["Silt Loam"],
        ["Sandy Loam"],
        ["Loamy Sand"],
        ["Loam"],
        ["Silt", "Silts", "Silty"],
        ["Clayey Silt"],
        ["Sandy Silt"],
        ["Coarse Silt"],
        ["Medium Silt"],
        ["Fine Silt"],
        ["Very Fine Silt"],
        ["Sand", "Sands", "Sandy"],
        ["Silty Sand"],
        ["Clayey Sand"],
        ["Gravelly Sand"],
        ["Very Coarse Sand"],
        ["Coarse Sand"],
        ["Medium Sand"],
        ["Fine Sand"],
        ["Very Fine Sand"],
        ["Gravel", "Gravels", "Gravelly", "Gravel size", "Rock debris"],
        ["Sandy Gravel"],
        ["Silty Gravel"],
        ["Clayey Gravel"],
        ["Boulders", "Boulder", "Bouldery"],
        ["Cobbles", "Cobble", "Cobbly", "Cobbled"],
        ["Pebbles", "Pebble", "Pebbly"],
        ["Granules", "Granule"],
        ["Diamicton", "Diamict", "Diamiction"],
        ["Mud", "Muds"],
        ["Marl", "Marl like", "Marled"],
        ["Peat", "Peaty"],
        ["Muck"],
        ["Organic", "Organics", "Organic matter", "Organic rich", "Plant Material"],
        ["Ash", "Volcanic ash"],
        ["Caliche"],
    ],
    # Sorting. The engineering terms run opposite to the geology ones, on
    # purpose: Well Graded = poorly sorted, Poorly Graded = well sorted.
    "gradation": [
        ["Well Graded", "Poorly Sorted", "Non sorted", "Nonsorted", "Unsorted"],
        ["Poorly Graded", "Well Sorted"],
        ["Moderately Sorted"],
    ],
    # Bedding and internal structure.
    "structure": [
        [
            "Bedded",
            "Thin bedded",
            "Thick bedded",
            "Thickly Bedded",
            "Thinly bedded",
            "Well bedded",
        ],
        [
            "Cross-bedded",
            "Cross bedded",
            "Crossbedded",
            "Cross stratified",
            "Cross laminated",
        ],
        ["Interbedded", "Interlayered", "Interleaved"],
        ["Laminated", "Laminae", "Lamination", "Laminations"],
        ["Lenticular", "Lenses", "Lens", "Lense"],
        ["Massive", "Monolithic"],
        ["Stratified", "Moderately Stratified", "Well stratified"],
        ["Nonstratified", "Unstratified", "Non stratified"],
        ["Varved", "Varves", "Varve"],
        ["Fractured", "Highly fractured", "Jointed"],
        ["Sheared"],
        ["Platy"],
        ["Nodular", "Nodules"],
    ],
    "consolidation": [
        ["Unconsolidated"],
        [
            "Semi-consolidated",
            "Semiconsolidated",
            "Poorly consolidated",
            "Weakly consolidated",
        ],
        ["Consolidated"],
        ["Cemented", "Strongly Cemented", "Well cemented"],
        ["Indurated", "Lithified"],
        ["Compact", "Compactness"],  # sands only (SAND_ONLY)
        ["Not Compact"],  # sands only
    ],
    # Relative density: sands and gravels only.
    "density": [
        ["Very Loose"],
        ["Loose"],
        ["Medium Dense"],
        ["Dense"],
        ["Very Dense"],
    ],
    # Consistency: clays only.
    "consistency": [
        ["Very Soft"],
        ["Soft"],
        ["Medium Stiff"],
        ["Stiff"],
        ["Very Stiff"],
        ["Hard"],
        ["Very Hard"],
    ],
    # Plasticity: clays only.
    "plasticity": [
        ["Low Plasticity", "Lean"],
        ["High Plasticity", "Fat"],
    ],
    "chemistry": [
        ["Calcareous"],
        ["Noncalcareous", "Non calcareous"],
        ["Calcitic"],
        ["Carbonate"],
        ["Evaporitic", "Evaporite"],
        ["Gypsiferous", "Gypsum bearing"],
        ["Saline", "Salt crust"],
        ["Ferruginous"],
        ["Siliceous", "Siliecous"],
        ["Glauconitic"],
        ["Sodic", "Sodium rich"],
        ["Alkaline", "Alkalinity"],
    ],
    "drainage": [
        ["Excessively Drained"],
        ["Well Drained"],
        ["Moderately Well Drained"],
        ["Somewhat Poorly Drained"],
        ["Poorly Drained", "Greatly retarded", "Perched water", "Does not drain well"],
        ["Very Poorly Drained"],
        ["Not Drained", "Ponding", "Ponded", "Saturated", "Waterlogged"],
    ],
    "topography": [
        ["Flat", "Nearly level", "Level"],
        ["Gentle Slope", "Gentle slopes", "Gently sloping"],
        ["Moderate Slope", "Moderate slopes", "Moderately sloping"],
        ["Steep Slope", "Steep", "Steep slopes", "Steeply sloping", "Steep walled"],
        ["Undulating", "Rolling"],
        ["Subdued Topography", "Subdued"],
    ],
    # Unified Soil Classification: codes only in a text that says it uses
    # USCS (USCS_CONTEXT); the engineering names anywhere. Geologic texture
    # words ("silty clay") say nothing of USCS and aren't here.
    "uscs": [
        ["GW", "Well-Graded Gravel", "Well Graded Gravel"],
        ["GP", "Poorly-Graded Gravel", "Poorly Graded Gravel"],
        ["GM"],
        ["GC"],
        ["GW-GM", "GW/GM", "Well Graded Gravel with Silt"],
        ["GW-GC", "GW/GC", "Well Graded Gravel with Clay"],
        ["GP-GM", "GP/GM", "Poorly Graded Gravel with Silt"],
        ["GP-GC", "GP/GC", "Poorly Graded Gravel with Clay"],
        ["GC-GM", "GC/GM"],
        ["SW", "Well Graded Sand"],
        ["SP", "Poorly Graded Sand"],
        ["SM"],
        ["SC"],
        ["SW-SM", "SW/SM", "Well Graded Sand with Silt"],
        ["SW-SC", "SW/SC", "Well Graded Sand with Clay"],
        ["SP-SM", "SP/SM", "Poorly Graded Sand with Silt"],
        ["SP-SC", "SP/SC", "Poorly Graded Sand with Clay"],
        ["SC-SM", "SC/SM"],
        ["ML", "Low-Plasticity Silt", "Low Plasticity Silt"],
        ["MH", "High-Plasticity Silt", "High Plasticity Silt", "Elastic silt"],
        ["CL", "Lean Clay", "Low Plasticity Clay"],
        ["CH", "Fat Clay", "High Plasticity Clay"],
        ["CL-ML", "CL/ML"],
        ["CH-MH", "CH/MH"],
        ["CL-CH", "CL/CH", "Lean to Fat Clay"],
        ["OL", "Low Plasticity Organic Soils"],
        ["OH", "High Plasticity Organic Soils"],
        ["PT"],
    ],
    # Geologic hazards the text names (#241's HAZARD label).
    "hazard": [
        [
            "Expansive",
            "Shrink swell",
            "Swelling clay",
            "Swelling clays",
            "Swelling soils",
            "Expansive clay",
            "Expansive soils",
        ],
        ["Collapsible", "Collapse prone", "Hydrocompaction", "Hydrocollapse"],
        ["Liquefaction", "Liquefiable", "Liquefaction susceptibility"],
        [
            "Slope Instability",
            "Landslide prone",
            "Slope failure",
            "Slope failures",
            "Unstable slopes",
            "Landsliding",
        ],
        ["Subsidence"],
        ["Flooding", "Subject to flooding", "Flood prone", "Floodprone", "Inundation"],
        ["Erosion", "Erodible", "Highly erodible", "Easily eroded"],
    ],
    "thickness_desc": [
        ["Thin Cover", "Thin veneer", "Veneer"],
        ["Thick Cover"],
        ["Variable Thickness", "Thickness Variable", "Varies in thickness"],
    ],
    # Rock and mineral names the text mentions. Lithology on the map is the
    # unit's GeMS GeoMaterial (``geomaterial_key``); these go in the units
    # file only (MENTION_ONLY).
    "lithology": [
        ["Amphibolite"],
        ["Andesite", "Andesitic"],
        ["Arkose", "Arkosic"],
        ["Basalt", "Basaltic"],
        ["Breccia"],
        ["Calcrete", "Calcret"],
        ["Chalk"],
        ["Chert"],
        ["Claystone"],
        ["Coal"],
        ["Conglomerate"],
        ["Dacite"],
        ["Diabase"],
        ["Diorite"],
        ["Dolostone"],
        ["Dolomite"],
        ["Gabbro"],
        ["Gneiss"],
        ["Granite"],
        ["Granitoid"],
        ["Granodiorite"],
        ["Greensand", "Greensands"],
        ["Gypsum"],
        ["Lava"],
        ["Lignite"],
        ["Limestone"],
        ["Marble"],
        ["Metabasalt"],
        ["Metaconglomerate"],
        ["Metagabbro"],
        ["Mudstone"],
        ["Phyllite"],
        ["Porphyry", "Porphyritic", "Porphory"],
        ["Pumice", "Pumiceous"],
        ["Quartzite"],
        ["Rhyolite", "Rhyolitic"],
        ["Sandstone"],
        ["Scoria"],
        ["Schist"],
        ["Serpentinite", "Serpentine"],
        ["Shale"],
        ["Siltstone"],
        ["Slate"],
        ["Tuff"],
        ["Mica", "Micaceous"],
        ["Muscovite"],
        ["Sericite", "Sericitic", "Sericity"],
        ["Hornblende"],
        ["Olivine"],
        ["Quartz"],
        ["Calcite"],
    ],
    # Rock texture and fossil terms (units file only).
    "rock_descriptor": [
        ["Porcelaneous"],
        ["Aphanitic"],
        ["Recrystallized"],
        ["Rudistid"],
        ["Miliolid"],
        ["Exogyra", "Exgyra"],
        ["Exogyra texana", "Exogyratexana"],
        ["Cherty"],
        ["Oxytropidocerid"],
        ["Fossiliferous"],
        ["Oolitic", "Ooids"],
        ["Argillaceous"],
    ],
}

# Fields with no primary value on the polygon: their values are context.
MENTION_ONLY = {"lithology", "rock_descriptor"}

# Applicability: a value outside its materials is dropped.
CLAY_ONLY = {"consistency", "plasticity"}
SAND_GRAVEL_ONLY = {"density"}
SAND_ONLY = {"consolidation": {"Compact", "Not Compact"}}
CLAY_USCS = {"CL", "CH", "CL-ML", "CH-MH", "CL-CH", "GC", "SC", "GC-GM", "SC-SM"}
SAND_USCS = {"SW", "SP", "SM", "SC", "SW-SM", "SW-SC", "SP-SM", "SP-SC", "SC-SM"}
GRAVEL_USCS = {"GW", "GP", "GM", "GC", "GW-GM", "GW-GC", "GP-GM", "GP-GC", "GC-GM"}

# A text that names the Unified Soil Classification; only then do bare codes count.
USCS_CONTEXT = re.compile(r"unified soil|\buscs\b|\bastm\b|\bunified\b", re.I)

# The unit's own columns, in the order its primary values are looked for.
PRIMARY_COLUMNS = ("name", "full_name", "age_text", "geomaterial")

# ---------------------------------------------------------------------------
# Text normalization
# ---------------------------------------------------------------------------

_DASHES = "‐‑‒–—―−-"
_QUOTES = {"‘": "'", "’": "'", "“": '"', "”": '"'}


def _fold_char(c: str) -> str:
    c = _QUOTES.get(c, c)
    d = unicodedata.normalize("NFKD", c)
    return "".join(x for x in d if not unicodedata.combining(x))


def _fold(text: str) -> tuple[str, list[int]]:
    """``text`` folded (accents stripped, quotes straightened, "ﬁ" -> "fi"),
    and where each folded character came from: ``idx[i]`` is the original
    position of folded character ``i``, with ``len(text)`` at the end, so a
    match ``[a, b)`` in the folded text is ``text[idx[a]:idx[b]]``."""
    if text.isascii():
        return text, list(range(len(text) + 1))
    out, idx = [], []
    for i, c in enumerate(text):
        f = _fold_char(c)
        out.append(f)
        idx.extend([i] * len(f))
    idx.append(len(text))
    return "".join(out), idx


def ascii_fold(text: str) -> str:
    """Accents stripped, curly quotes straightened, ligatures spelt out."""
    return _fold(text)[0]


def _normalize(text: str, keep_case: bool) -> tuple[str, list[int]]:
    folded, idx = _fold(text or "")
    folded = re.sub(f"[{re.escape(_DASHES)}:|]", " ", folded)
    return (folded if keep_case else folded.lower()), idx


def normalize(text: str, keep_case: bool = False) -> str:
    """Text as the matcher reads it: folded, every dash, colon and pipe a space."""
    return _normalize(text, keep_case)[0]


def clean_description(text: str) -> str:
    """Stored form of a description: colons and pipes become ' - '."""
    text = re.sub(r"\s*[:|]\s*", " - ", text or "")
    return re.sub(r"\s+", " ", text).strip()


def merge_fields(fields: dict[str, str]) -> str:
    """Several source fields as one description: 'Name1 | Name2: value1 |
    value2' (the schema's format), then clean_description."""
    names = " | ".join(fields.keys())
    values = " | ".join(str(v) for v in fields.values() if v not in (None, ""))
    return clean_description(f"{names}: {values}")


_SENTENCE_END = re.compile(
    r"(?<![A-Z])(?<!\b[a-z])(?<!\bca)(?<!\bft)(?<!\bin)(?<!\bno)"
    r"(?<!\bvs)(?<!\bsp)(?<!\bpl)(?<!\bp)\.\s+(?=[A-Z(])"
)


def first_sentence(text: str) -> str:
    """The description's first sentence: up to the first full stop that
    isn't an abbreviation or an initial ("ft.", "J.D.")."""
    m = _SENTENCE_END.search(text or "")
    return text[: m.start() + 1] if m else (text or "")


# ---------------------------------------------------------------------------
# Matcher
# ---------------------------------------------------------------------------

_CODE_RE = re.compile(r"^[A-Z]{1,2}([-/][A-Z]{1,2})?$")
_TOKEN = re.compile(r"[A-Za-z0-9]+")


def is_code_term(term: str) -> bool:
    """USCS-style codes (CL, GP-GC, SC/SM) are matched in capitals only."""
    return bool(_CODE_RE.match(term))


def _term_pattern(term: str, keep_case: bool) -> str:
    words = normalize(term, keep_case=keep_case).split()
    body = r"\s+".join(re.escape(w) for w in words)
    return rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])"


@dataclass(frozen=True)
class _Term:
    attribute: str
    canonical: str
    synonym: str
    regex: re.Pattern
    case_sensitive: bool
    length: int
    tokens: frozenset  # every word the text must have for this term to match


def _build_index() -> dict[str, list[_Term]]:
    index: dict[str, list[_Term]] = {}
    for attr, groups in KEYWORDS.items():
        seen: dict[str, str] = {}
        terms: list[_Term] = []
        for group in groups:
            canonical = group[0]
            for syn in group:
                cs = is_code_term(syn)
                key = " ".join(normalize(syn, keep_case=cs).split())
                if key in seen:
                    continue  # first group wins; validate() reports these
                seen[key] = canonical
                flags = 0 if cs else re.IGNORECASE
                terms.append(
                    _Term(
                        attr,
                        canonical,
                        syn,
                        re.compile(_term_pattern(syn, cs), flags),
                        cs,
                        len(key),
                        frozenset(_TOKEN.findall(key)),
                    )
                )
        # Longest phrases first so "Very Dense" wins over "Dense".
        terms.sort(key=lambda t: -t.length)
        index[attr] = terms
    return index


_INDEX = _build_index()


@dataclass
class Match:
    attribute: str
    canonical: str
    matched_text: str
    start: int
    end: int


def _mask(text: str, spans: list[tuple[int, int]]) -> str:
    chars = list(text)
    for s, e in spans:
        chars[s:e] = " " * (e - s)
    return "".join(chars)


def match_attribute(attr: str, text: str, codes: bool = True) -> list[Match]:
    """Every value of one field in ``text``, longest phrase first, in text
    order; ``start``/``end`` are positions in ``text``. Each stretch of text
    is claimed by one term only. ``codes=False`` skips the capital-letter
    codes (a text that doesn't say it uses USCS)."""
    cs_text, idx = _normalize(text, keep_case=True)
    words = set(_TOKEN.findall(cs_text))
    lower = {w.lower() for w in words}
    found: list[Match] = []
    for term in _INDEX[attr]:
        if term.case_sensitive:
            if not codes or not term.tokens <= words:
                continue
        elif not term.tokens <= lower:
            continue
        for m in term.regex.finditer(cs_text):
            a, b = idx[m.start()], idx[m.end()]
            found.append(Match(attr, term.canonical, text[a:b], a, b))
            cs_text = _mask(cs_text, [(m.start(), m.end())])
    found.sort(key=lambda m: m.start)
    return found


# ---------------------------------------------------------------------------
# Thickness and clast size
# ---------------------------------------------------------------------------

_UNIT_WORDS = (
    r"meters?|metres?|m|feet|foot|ft|inches|inch|in|centimeters?|cm|millimeters?|mm"
)
# parse_depths drops "m" read from "m.y." (millions of years) and "in" that
# is the preposition ("2 in places").
_UNIT = rf"(?P<unit>{_UNIT_WORDS})\.?(?![A-Za-z])"
_UNIT_NC = rf"(?:{_UNIT_WORDS})\.?(?![A-Za-z])"
_NUM = r"\d+(?:,\d{3})*(?:\.\d+)?"

_TO_FT = {
    "m": 3.28084,
    "meter": 3.28084,
    "meters": 3.28084,
    "metre": 3.28084,
    "metres": 3.28084,
    "ft": 1.0,
    "foot": 1.0,
    "feet": 1.0,
    "in": 1 / 12,
    "inch": 1 / 12,
    "inches": 1 / 12,
    "cm": 0.0328084,
    "centimeter": 0.0328084,
    "centimeters": 0.0328084,
    "mm": 0.00328084,
    "millimeter": 0.00328084,
    "millimeters": 0.00328084,
}

# (name, pattern, kind), tried in this order; each claims its text.
_DEPTH_PATTERNS = [
    (
        "from_to_more",
        rf"(?P<a>{_NUM})\s*(?:{_UNIT_NC})?\s+to\s+(?:more|greater)\s+than\s+(?P<b>{_NUM})\s*{_UNIT}",
        "range",
    ),
    ("up_to_or", rf"up\s+to\s+(?P<a>{_NUM})\s+or\s+(?P<b>{_NUM})\s*{_UNIT}", "range"),
    (
        "range_to",
        rf"(?P<a>{_NUM})\s*(?:{_UNIT_NC})?\s+(?:to|and)\s+(?P<b>{_NUM})\s*{_UNIT}",
        "range",
    ),
    ("range_space", rf"(?P<a>{_NUM})\s+(?P<b>{_NUM})\s*{_UNIT}", "range"),
    ("less_than", rf"(?:less\s+than|under|<)\s*(?P<b>{_NUM})\s*{_UNIT}", "max_only"),
    (
        "more_than",
        rf"(?:(?:more|greater)\s+than\s+|>\s*)(?P<a>{_NUM})\s*{_UNIT}",
        "min_only",
    ),
    ("to_n", rf"(?<![0-9]\s)\bto\s+(?P<b>{_NUM})\s*{_UNIT}", "max_only"),
    ("single", rf"(?P<a>{_NUM})\s*{_UNIT}", "single"),
]
_DEPTH_RES = [(n, re.compile(p, re.IGNORECASE), k) for n, p, k in _DEPTH_PATTERNS]

# What a measurement measures, from the words around it.
_THICK_CUE = re.compile(r"thick|thin(?:s|ning|ner)?\b|depth|deep\b", re.I)
_CLAST_CUE = re.compile(
    r"diameter|across|in\s+size|clasts?\b|boulders?\b|cobbles?\b|pebbles?\b"
    r"|blocks?\b|fragments?\b|phenocrysts?|crystals?|grains?\b|nodules?",
    re.I,
)
_OTHER_CUE = re.compile(
    r"\babove\b|\bbelow\b|altitude|elevation|\bhigh\b|higher|\blower\b"
    r"|relief|\blevel\b|\blong\b|\bwide\b|\bwidth|\blength|\bfrom\s+the\b"
    r"|\bdistance|\baway\b|\bscarps?\b|\bsea\b",
    re.I,
)
_IN_PREPOSITION = re.compile(
    r"\s+(?:places?|the|a|an|this|that|some|most|many|parts?|areas?|sec"
    r"|section|which|order|general|addition|age|turn|height|thickness"
    r"|diameter|length|width)\b",
    re.I,
)
_MY = re.compile(r"\.?\s*(?:y|yr|yrs|years?|ka|ma)\b", re.I)
_CLAUSE = re.compile(r"[.;]\s+|\n")


def _num(s: str) -> float:
    return float(s.replace(",", ""))


def _fmt(x: float) -> str:
    x = round(x, 1)
    return str(int(x)) if x == int(x) else f"{x:.1f}"


@dataclass
class Depth:
    min_ft: float | None
    max_ft: float | None
    source_text: str
    pattern: str
    kind: str = "thickness"  # thickness | clast | other
    start: int = 0

    def as_string(self) -> str:
        """'75' for one value, '50-100,75' for a range, '>50' for a minimum."""
        lo, hi = self.min_ft, self.max_ft
        if lo is not None and hi is not None and lo != hi:
            return f"{_fmt(lo)}-{_fmt(hi)},{_fmt((lo + hi) / 2)}"
        if lo is not None and hi is None:
            return f">{_fmt(lo)}"
        return _fmt(hi if hi is not None else lo)

    def as_dict(self) -> dict:
        return {
            "text": self.source_text,
            "min_ft": _round(self.min_ft),
            "max_ft": _round(self.max_ft),
        }


def _round(x: float | None) -> float | None:
    return None if x is None else round(x, 1)


def _clause(work: str, start: int, end: int) -> tuple[str, str, str]:
    """The clause around a match: (before it, the match, after it)."""
    lo = max((m.end() for m in _CLAUSE.finditer(work, 0, start)), default=0)
    nxt = _CLAUSE.search(work, end)
    hi = nxt.start() if nxt else len(work)
    return work[lo:start], work[start:end], work[end:hi]


def _kind(work: str, start: int, end: int) -> str:
    before, _, after = _clause(work, start, end)
    near_after, near_before = after[:40], before[-50:]
    if _CLAST_CUE.search(near_after) or _CLAST_CUE.search(near_before[-30:]):
        return "clast"
    if _OTHER_CUE.search(near_after[:30]) or re.search(
        r"(altitude|elevation)\D{0,25}$", near_before
    ):
        return "other"
    if _THICK_CUE.search(before + after):
        return "thickness"
    return "other"


def parse_depths(text: str, kinds: tuple[str, ...] = ("thickness",)) -> list[Depth]:
    """Measurements in feet, of the kinds asked for: ``thickness`` (a
    thickness word in the same clause), ``clast`` (a clast or size word next
    to it), ``other`` (heights, altitudes, lengths, anything else). A
    conversion in parentheses right after a measurement ("3 m (10 ft)") is
    the same measurement and is dropped."""
    work, idx = _normalize(text, keep_case=False)
    out: list[Depth] = []
    for name, rx, kind in _DEPTH_RES:
        for m in rx.finditer(work):
            unit = m.group("unit").lower()
            tail = work[m.end() : m.end() + 6]
            if unit in ("m", "meter", "meters", "metre", "metres") and _MY.match(tail):
                continue
            if unit == "in" and (
                _IN_PREPOSITION.match(work[m.end() :])
                or tail[:1] not in (".", ",", ";", " ", ")", "")
            ):
                continue
            f = _TO_FT[unit]
            g = m.groupdict()
            a_raw = g.get("a")
            a = _num(a_raw) * f if a_raw else None
            b = _num(g["b"]) * f if g.get("b") else None
            if kind == "range":
                lo, hi = min(a, b), max(a, b)
            elif kind == "max_only":
                lo, hi = 0.0, b
            elif kind == "min_only":
                lo, hi = a, None
            else:
                lo = hi = a
            out.append(
                Depth(
                    lo,
                    hi,
                    text[idx[m.start()] : idx[m.end()]],
                    name,
                    _kind(work, m.start(), m.end()),
                    idx[m.start()],
                )
            )
            work = _mask(work, [(m.start(), m.end())])
    out.sort(key=lambda d: d.start)
    kept: list[Depth] = []
    for d in out:
        prev = kept[-1] if kept else None
        if prev is not None:
            between = text[prev.start + len(prev.source_text) : d.start]
            if re.fullmatch(
                r"\s*\(\s*(?:about|approx\.?|approximately|~|ca\.?)?\s*", between
            ):
                continue  # "3 m (10 ft)": the same measurement again
        kept.append(d)
    return [d for d in kept if d.kind in kinds]


# ---------------------------------------------------------------------------
# Formation names
# ---------------------------------------------------------------------------

_RANKS = (
    "Formation",
    "Member",
    "Group",
    "Supergroup",
    "Complex",
    "Suite",
    "Loess",
    "Till",
    "Drift",
    "Alluvium",
    "Gravel",
    "Gravels",
    "Sand",
    "Clay",
    "Sandstone",
    "Limestone",
    "Shale",
    "Dolomite",
    "Dolostone",
    "Conglomerate",
    "Quartzite",
    "Siltstone",
    "Mudstone",
    "Claystone",
    "Marl",
    "Chalk",
    "Granite",
    "Granodiorite",
    "Diorite",
    "Gabbro",
    "Basalt",
    "Rhyolite",
    "Andesite",
    "Dacite",
    "Tuff",
    "Schist",
    "Gneiss",
    "Monzonite",
    "Batholith",
    "Pluton",
    "Volcanics",
    "Beds",
)
_FORMATION = re.compile(r"\b((?:[A-Z][a-z][\w'.]*\s+)+(?:" + "|".join(_RANKS) + r"))\b")
_NOT_NAMES = {
    "Holocene",
    "Pleistocene",
    "Quaternary",
    "Tertiary",
    "Late",
    "Early",
    "Middle",
    "Upper",
    "Lower",
    "Glacial",
    "Older",
    "Younger",
    "Young",
    "Old",
    "Undivided",
    "Undifferentiated",
    "Unnamed",
    "Modern",
    "Recent",
    "Basal",
    "Alluvial",
    "Eolian",
    "Lacustrine",
    "Marine",
    "Fluvial",
    "Terrace",
    "Fan",
    "Stream",
    "Valley",
    "Outwash",
    "Ice",
    "The",
    "Coarse",
    "Fine",
    "Silty",
    "Sandy",
    "Clayey",
    "Gravelly",
    "Mixed",
    "Wisconsinan",
    "Illinoian",
    "Pre",
    "Mesozoic",
    "Paleozoic",
    "Cenozoic",
}


def formation_name(name: str | None) -> str | None:
    """The stratigraphic name a unit's name gives: "Peoria Loess (late
    Pleistocene)" -> "Peoria Loess"; "Kaibab Formation, upper member" ->
    "Kaibab Formation". None for a descriptive name ("Alluvium", "Glacial
    till, sandy")."""
    s = re.sub(r"\([^)]*\)", " ", name or "")
    for m in _FORMATION.finditer(s):
        words = m.group(1).split()
        while words and words[0].strip(".") in _NOT_NAMES:
            words = words[1:]
        if len(words) >= 2:
            return " ".join(words)
    return None


# ---------------------------------------------------------------------------
# Top level
# ---------------------------------------------------------------------------


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for i in items:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def _applies(values: dict[str, list[str]]) -> tuple[bool, bool, bool]:
    mat = [m.lower() for m in values.get("material", [])]
    uscs = set(values.get("uscs", []))
    clay = any("clay" in m for m in mat) or bool(uscs & CLAY_USCS)
    sand = any("sand" in m for m in mat) or bool(uscs & SAND_USCS)
    gravel = any(
        w in m for m in mat for w in ("gravel", "cobble", "boulder", "pebble")
    ) or bool(uscs & GRAVEL_USCS)
    return clay, sand, gravel


def _filter(
    values: dict[str, list[str]], clay: bool, sand: bool, gravel: bool
) -> dict[str, list[str]]:
    out = dict(values)
    for f in CLAY_ONLY:
        if not clay:
            out.pop(f, None)
    for f in SAND_GRAVEL_ONLY:
        if not (sand or gravel):
            out.pop(f, None)
    for f, terms in SAND_ONLY.items():
        if not sand and f in out:
            out[f] = [v for v in out[f] if v not in terms]
            if not out[f]:
                del out[f]
    return out


def _values(text: str, uscs_codes: bool) -> dict[str, list[str]]:
    out = {}
    for attr in KEYWORDS:
        ms = match_attribute(attr, text, codes=uscs_codes or attr != "uscs")
        if ms:
            out[attr] = _dedupe([m.canonical for m in ms])
    return out


def parse_description(text: str) -> dict[str, list[str]]:
    """Every value of every field in one text, de-duplicated in text order,
    with the applicability rules applied; and ``thickness`` statements as
    database strings ('10-30,20')."""
    values = _values(text, bool(USCS_CONTEXT.search(text or "")))
    values = _filter(values, *_applies(values))
    depths = parse_depths(text)
    if depths:
        values["thickness"] = _dedupe([d.as_string() for d in depths])
    return values


@dataclass
class UnitFields:
    """One unit's schema fields: see the module docstring."""

    primary: dict[str, str] = field(default_factory=dict)
    mentions: dict[str, list[str]] = field(default_factory=dict)
    thickness: list[Depth] = field(default_factory=list)
    clasts: list[Depth] = field(default_factory=list)
    formation: str | None = None

    def thickness_range(self) -> tuple[float | None, float | None]:
        """The first thickness statement's (min_ft, max_ft)."""
        if not self.thickness:
            return None, None
        d = self.thickness[0]
        return _round(d.min_ft), _round(d.max_ft)

    def clast_max_ft(self) -> float | None:
        sizes = [d.max_ft if d.max_ft is not None else d.min_ft for d in self.clasts]
        sizes = [s for s in sizes if s is not None]
        return _round(max(sizes)) if sizes else None


def parse_unit(
    name: str | None = None,
    full_name: str | None = None,
    age_text: str | None = None,
    geomaterial: str | None = None,
    description: str | None = None,
) -> UnitFields:
    """A unit's fields from its columns. Primary values come from the name,
    full name, stated age and stated lithology, then the description's first
    sentence; mentions from all of it."""
    head = [
        s.strip() for s in (name, full_name, age_text, geomaterial) if s and s.strip()
    ]
    desc = (description or "").strip()
    whole = ". ".join([*head, desc]) if desc else ". ".join(head)
    uscs_codes = bool(USCS_CONTEXT.search(whole))

    mentions = _values(whole, uscs_codes)
    clay, sand, gravel = _applies(mentions)
    mentions = _filter(mentions, clay, sand, gravel)

    primary_text = ". ".join([*head, first_sentence(desc)]) if desc else ". ".join(head)
    first = _filter(_values(primary_text, uscs_codes), clay, sand, gravel)
    primary = {f: v[0] for f, v in first.items() if f not in MENTION_ONLY}

    depths = parse_depths(desc, kinds=("thickness", "clast"))
    return UnitFields(
        primary=primary,
        mentions=mentions,
        thickness=[d for d in depths if d.kind == "thickness"],
        clasts=[d for d in depths if d.kind == "clast"],
        formation=formation_name(name) or formation_name(full_name),
    )


def validate() -> list[str]:
    """Terms that sit in two groups of one field (ambiguous: the parser
    keeps the first group's value)."""
    problems = []
    for attr, groups in KEYWORDS.items():
        seen: dict[str, str] = {}
        for group in groups:
            for syn in group:
                key = " ".join(normalize(syn, keep_case=is_code_term(syn)).split())
                if key in seen and seen[key] != group[0]:
                    problems.append(
                        f"{attr}: '{syn}' is in both '{seen[key]}' and '{group[0]}'"
                    )
                seen.setdefault(key, group[0])
    return problems


def cross_field_terms() -> list[str]:
    """Terms that sit in two fields: each term belongs to one."""
    where: dict[str, set[str]] = {}
    for attr, groups in KEYWORDS.items():
        for group in groups:
            for syn in group:
                key = " ".join(normalize(syn, keep_case=is_code_term(syn)).split())
                where.setdefault(key, set()).add(attr)
    return sorted(f"'{k}' is in {sorted(v)}" for k, v in where.items() if len(v) > 1)


def master_keyword_list(attribute: str) -> list[list[str]]:
    """A field's groups in the original master_keyword_list format."""
    return [list(g) for g in KEYWORDS[attribute]]


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--validate":
        issues = validate() + cross_field_terms()
        print("\n".join(issues) if issues else "No conflicting terms.")
    else:
        text = " ".join(sys.argv[1:]) or sys.stdin.read()
        u = parse_unit(description=text)
        print(
            json.dumps(
                {
                    "primary": u.primary,
                    "mentions": u.mentions,
                    "thickness": [d.as_dict() for d in u.thickness],
                    "clasts": [d.as_dict() for d in u.clasts],
                },
                indent=2,
            )
        )
