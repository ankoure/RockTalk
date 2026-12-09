"""Classify map units into the GeMS GeoMaterial vocabulary (issue #12).

Vocabulary: ``vocab/geomaterial_dict.csv``, the GeoMaterialDict table
shipped with the USGS GeMS tools (``DOI-USGS/gems-tools-pro``,
``Scripts/GeoMaterialDict.csv``): 101 terms with a dotted HierarchyKey.

Order of evidence for one unit:

1. ``source``  GeMS / partial-GeMS units whose ``GeoMaterial`` is already a
   vocabulary term are passed through unchanged. Confidence comes from the
   source ``GeoMaterialConfidence`` (High/Medium/Low).
2. ``rule``    the family's lithology field (NCGMP09 ``GeneralLithology``,
   NPS GRI ``MJ_LITH``, UGS ``Composition; Genesis``, or an out-of-vocabulary
   GeMS value) through ``vocab/geomaterial_crosswalk.csv``, then keyword rules;
   then the unit name; then the start of the description. A later, more
   specific result that falls under the earlier one refines it
   ("Sedimentary rock" + name "Navajo Sandstone" -> Sandstone).
3. ``llm``     optional; for units the rules leave below ``LLM_THRESHOLD``
   (see :mod:`harmonize.llm`).

Keyword rules pick the match that starts earliest in the text (the head noun
of "Sandstone with granite clasts" is sandstone), longer matches breaking
ties, and specific rules beating generic ones ("dikes", "volcanic rocks").
Refiners then push a parent term down to a child when the text is
unambiguous: grain size for alluvial, lacustrine, coastal, marine and
ice-contact sediment; sandy/silty/clayey till; felsic/intermediate/mafic
composition for volcanic and intrusive rock; and sandstone/mudstone/carbonate
mixtures.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable

VOCAB_DIR = Path(__file__).resolve().parent / "vocab"
DICT_CSV = VOCAB_DIR / "geomaterial_dict.csv"
CROSSWALK_CSV = VOCAB_DIR / "geomaterial_crosswalk.csv"

GEMS_FAMILIES = {"gems", "gems_partial", "ak_gems", "wa_surface"}

# Confidence by where the evidence came from.
CONF_SOURCE_DEFAULT = 0.9
CONF_SOURCE = {"high": 0.95, "medium": 0.8, "med": 0.8, "low": 0.6}
_CONF_SUFFIX = re.compile(r"\s*;\s*(high|medium|med|low)\s*$", re.I)
CONF_CROSSWALK = 0.9
CONF_FIELD_RULE = 0.85
CONF_NAME_RULE = 0.7
CONF_DESC_RULE = 0.5
GENERIC_FACTOR = 0.85  # a generic rule ("volcanic rocks") decided it
DISAGREE_FACTOR = 0.9  # field and name point to unrelated terms
LLM_THRESHOLD = 0.7  # rule results below this go to the LLM / review
DESC_WINDOW = 400  # characters of description the rules look at


@dataclass(frozen=True)
class Term:
    name: str
    hkey: str
    definition: str = ""

    @property
    def depth(self) -> int:
        return self.hkey.count(".") + 1

    def is_under(self, other: "Term") -> bool:
        """True if self is a strict descendant of ``other``."""
        return self.hkey.startswith(other.hkey + ".")


@dataclass
class GeoResult:
    term: Term
    method: str  # source | rule | llm | manual
    confidence: float
    evidence: str = ""

    @property
    def name(self) -> str:
        return self.term.name


# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------


def norm_term(s: str) -> str:
    """Lookup key: case, quotes, commas, hyphens and a GeMS IndentedName's
    leading dashes ('----Volcaniclastic (fragmental) material') don't count."""
    s = s.lower().replace('"', "").replace("“", "").replace("”", "")
    s = re.sub(r"[\s_,-]+", " ", s)
    return s.strip(" .;")


@lru_cache(maxsize=1)
def vocabulary() -> dict[str, Term]:
    """GeoMaterial name -> Term, in HierarchyKey order."""
    with open(DICT_CSV, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    return {
        r["GeoMaterial"]: Term(r["GeoMaterial"], r["HierarchyKey"], r["Definition"])
        for r in rows
    }


@lru_cache(maxsize=1)
def _by_norm() -> dict[str, Term]:
    return {norm_term(k): t for k, t in vocabulary().items()}


@lru_cache(maxsize=1)
def _by_hkey() -> dict[str, Term]:
    return {t.hkey: t for t in vocabulary().values()}


def term(name: str) -> Term:
    """Exact (normalised) vocabulary lookup; KeyError if not a GeoMaterial."""
    return _by_norm()[norm_term(name)]


def find_term(name: str | None) -> Term | None:
    return _by_norm().get(norm_term(name)) if name else None


def parent(t: Term) -> Term | None:
    return _by_hkey().get(t.hkey.rsplit(".", 1)[0]) if "." in t.hkey else None


@lru_cache(maxsize=1)
def crosswalk() -> dict[str, Term]:
    out = {}
    with open(CROSSWALK_CSV, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            out[norm_term(r["source_term"])] = term(r["geomaterial"])
    return out


# ---------------------------------------------------------------------------
# Keyword rules
# ---------------------------------------------------------------------------

MADE = '"Made" or human-engineered land'

# (regex, GeoMaterial, generic?) - regexes run on lowercased text.
_RULES_SRC: tuple[tuple[str, str, bool], ...] = (
    # Human-made, water, unmapped
    (
        r"artificial fill|made land|engineered fill|\bfill\b|disturbed (?:ground|land|areas?)"
        r"|mine (?:tailings|dumps?|waste|spoil)|tailings|\bspoil|landfill|dredged? (?:spoil|fill|material)"
        r"|urban land|anthropogenic|(?:hu)?man-?made|human-engineered|levee fill",
        MADE,
        False,
    ),
    (
        r"open water|lakes? and ponds|reservoirs?|glaciers?|perennial snow|snow ?fields?|ice ?fields?"
        r"|ice ?caps?|water or ice",
        "Water or ice",
        False,
    ),
    (
        r"\bwater\b(?![- ](?:laid|lain|table|saturated|bearing|worked))",
        "Water or ice",
        True,
    ),
    (r"unmapped|not mapped|unsurveyed", "Unmapped area", False),
    # Mixed classes
    (
        r"(?:volcanic|igneous) and sedimentary|sedimentary and (?:volcanic|extrusive)"
        r"|volcano-?sedimentary",
        "Sedimentary and extrusive igneous material",
        False,
    ),
    (
        r"igneous and metamorphic|metamorphic and (?:igneous|plutonic|intrusive)"
        r"|plutonic and metamorphic",
        "Igneous and metamorphic rock",
        False,
    ),
    # Volcanic
    (
        r"lahars?|volcanic (?:mud ?flows?|debris[- ]flows?|debris[- ]avalanche)|debris[- ]avalanche",
        "Volcanic mass flow",
        False,
    ),
    (
        r"(?:(?:rhyolit|dacit|andesit|basalt|trachyt|latit)\w*\s+)?(?:ash[- ]flow\s+)?tuffs?\b"
        r"|ignimbrit\w*|ash[- ]flows?|pyroclastic[- ]flows?|welded",
        "Pyroclastic flows",
        False,
    ),
    (
        r"tephra|air[- ]?fall|ash[- ]?fall|pumice|cinders?|scoria\w*|volcanic ash|ash beds?",
        "Air-fall tephra",
        False,
    ),
    (
        r"volcaniclastic|volcanic breccia|agglomerate|lapilli|hyaloclastit\w*|pyroclastic",
        "Volcaniclastic (fragmental) material",
        False,
    ),
    (r"basaltic andesite", "Intermediate-composition lava flows", False),
    (
        r"(?:rhyolit|dacit|andesit)\w*\s+(?:dikes?|porphyry|sills?|plugs?)",
        "Fine-grained intrusive igneous rock",
        False,
    ),
    (
        r"(?:basalt\w*|mafic)\s+(?:dikes?|sills?)|diabase|dolerite",
        "Fine-grained, mafic-composition intrusive igneous rock",
        False,
    ),
    (
        r"\b(?:rhyolit|rhyodacit|dacit)\w*|obsidian",
        "Felsic-composition lava flows",
        False,
    ),
    (
        r"\b(?:andesit|trachyt|latit|trachyandesit)\w*",
        "Intermediate-composition lava flows",
        False,
    ),
    (
        r"\b(?:basalt|basanit|tholeiit|hawaiit|picrit)\w*",
        "Mafic-composition lava flows",
        False,
    ),
    (r"lava flows?|lavas?\b|volcanic flows?", "Lava flows", False),
    (
        r"volcanic rocks?|volcanics|extrusive|volcanic",
        "Extrusive igneous material",
        True,
    ),
    # Intrusive
    (
        r"lamprophyr\w*|kimberlit\w*|carbonatit\w*|lamproit\w*",
        "Exotic-composition intrusive igneous rock",
        False,
    ),
    (
        r"aplit\w*|felsite|granite porphyry|felsic (?:dikes?|sills?)",
        "Fine-grained, felsic-composition intrusive igneous rock",
        False,
    ),
    (
        r"\b(?:granit|granodiorit|monzogranit|syenogranit|leucogranit|alaskit|adamellit)\w*"
        r"|quartz monzonit\w*|pegmatit\w*",
        "Coarse-grained, felsic-composition intrusive igneous rock",
        False,
    ),
    (
        r"\b(?:tonalit|diorit|monzonit|monzodiorit|syenit)\w*|quartz diorit\w*",
        "Coarse-grained, intermediate-composition intrusive igneous rock",
        False,
    ),
    (
        r"\b(?:gabbr|norit|troctolit|anorthosit)\w*",
        "Coarse-grained, mafic-composition intrusive igneous rock",
        False,
    ),
    (
        r"\b(?:peridotit|dunit|pyroxenit|harzburgit|lherzolit|hornblendit|wehrlit)\w*",
        "Ultramafic intrusive igneous rock",
        False,
    ),
    (
        r"\bdikes?\b|\bsills?\b|porphyr\w*|hypabyssal",
        "Fine-grained intrusive igneous rock",
        True,
    ),
    (
        r"plutons?\b|plutonic|batholith\w*|intrusive|intrusions?",
        "Intrusive igneous rock",
        True,
    ),
    (r"igneous rocks?", "Igneous rock", True),
    # Metamorphic
    (
        r"serpentinit\w*|metaperidotit\w*|soapstone|talc schist|metadunit\w*|metapyroxenit\w*",
        "Meta-ultramafic rock",
        False,
    ),
    (
        r"amphibolit\w*|greenstone|metabasalt\w*|metagabbro\w*|greenschist|metabasit\w*"
        r"|metadiabase|mafic (?:gneiss|schist)",
        "Meta-mafic rock",
        False,
    ),
    (
        r"metarhyolit\w*|metadacit\w*|meta-?andesit\w*|metagranit\w*|orthogneiss"
        r"|(?:granit\w*|granodiorit\w*|tonalit\w*|felsic) gneiss|augen gneiss|metatonalit\w*",
        "Meta-felsic and intermediate rock",
        False,
    ),
    (r"metatuff|metavolcaniclastic|metavolcanic\w*", "Meta-volcaniclastic rock", False),
    (
        r"marble|metalimestone|metadolomit\w*|calc-?silicate",
        "Meta-carbonate rock",
        False,
    ),
    (r"quartzite", "Quartzite", False),
    (r"\bslate|phyllit\w*", "Slate and phyllite, of sedimentary-rock origin", False),
    (
        r"paragneiss|metapelit\w*|pelitic (?:schist|gneiss)|mica schist|metasandstone|metagraywacke"
        r"|metasiltstone|metaconglomerat\w*|metaargillit\w*",
        "Schist and gneiss, of sedimentary-rock origin",
        False,
    ),
    (
        r"hornfels|skarn|tactite|contact[- ]metamorph\w*",
        "Contact-metamorphic rock",
        False,
    ),
    (
        r"\w*mylonit\w*|cataclasit\w*|phyllonit\w*|fault breccia|fault gouge",
        "Deformation-related metamorphic rock",
        False,
    ),
    (
        r"migmatit\w*|\bgneiss\w*|\bschist\w*|granulit\w*|eclogit\w*",
        "Medium and high-grade regional metamorphic rock, of unspecified origin",
        False,
    ),
    (r"metasediment\w*", "Metasedimentary rock", True),
    (r"metamorphic rocks?|metamorphic", "Metamorphic rock", True),
    # Sedimentary rock
    (r"\bcoal\b|lignite|anthracite", "Coal and lignite", False),
    (
        r"iron[- ]formation|banded iron|ironstone|taconite|jaspilite",
        "Iron-rich sedimentary rock",
        False,
    ),
    (r"gypsum|anhydrite|halite|rock salt|evaporit\w*|potash", "Evaporitic rock", False),
    (r"\bchert|novaculite|diatomite|porcellanite", "Chert", False),
    (r"\bdolomit\w*|dolostone", "Dolomite", False),
    (
        r"limestone|\bchalk|travertine|\btufa\b|calcarenite|coquina|micrite",
        "Limestone",
        False,
    ),
    (r"carbonate rocks?", "Carbonate rock", False),
    (
        r"conglomerat\w*|fanglomerat\w*|sedimentary breccia|diamictite|tillite",
        "Conglomerate",
        False,
    ),
    (
        r"sandstone|\barkose|\b(?:gr[ae]ywacke)|arenite|litharenite|subarkose",
        "Sandstone",
        False,
    ),
    (r"\bshale|mudstone|siltstone|claystone|argillite|mudrock", "Mudstone", False),
    (r"clastic sedimentary rocks?", "Clastic sedimentary rock", True),
    (r"sedimentary rocks?", "Sedimentary rock", True),
    # Surficial
    (r"\bloess", "Loess", False),
    (
        r"dune sand|sand dunes?|\bdunes?\b|eolian sand|parabolic dunes?",
        "Dune sand",
        False,
    ),
    (r"\b(?:a?eolian)|wind[- ]?blown|sand sheets?", "Eolian sediment", False),
    (
        r"glaciolacustrine|glacial lake (?:deposits|sediments?|clay|silt)\b"
        r"|lake (?:deposits|sediments?|beds|clay|silt)\b|lacustrine|lake-?bed|pond deposits",
        "Lacustrine sediment",
        False,
    ),
    (r"playas?|alkali flats?|dry lakes?", "Playa sediment", False),
    (
        r"outwash|\bkames?\b|eskers?|ice-?contact|ice-?marginal|glacio-?fluvial|stratified drift"
        r"|proglacial|valley trains?",
        "Ice-contact and ice-marginal sediment",
        False,
    ),
    (
        r"\btill\b|ground moraine|end moraines?|moraines?|lodgement|diamicton",
        "Glacial till",
        False,
    ),
    (r"glacial (?:deposits|drift)|\bdrift\b", "Glacial till", True),
    (
        r"beach\w*|shoreline|coastal|barrier (?:islands?|beach)|estuar\w*|tidal (?:flats?|marsh\w*)"
        r"|lagoon\w*|back-?barrier|nearshore|deltaic|delta deposits",
        "Coastal zone sediment",
        False,
    ),
    (
        r"marine (?:sediments?|deposits?|clay|silt|sand|gravel|mud)\b|offshore (?:sediments?|deposits?)",
        "Marine sediment",
        False,
    ),
    (
        r"landslides?|debris[- ]flows?|rock ?falls?|rockslides?|slumps?|earth ?flows?|rock avalanches?"
        r"|mud ?flows?|debris fans?",
        "Debris flows, landslides, and other localized mass-movement sediment",
        False,
    ),
    (
        r"colluvi\w*|talus|scree|slope ?wash|sheet ?wash|solifluction|hillslope deposits"
        r"|block fields?",
        "Colluvium and other widespread mass-movement sediment",
        False,
    ),
    (r"mass[- ]wasting|mass[- ]movement", "Mass movement sediment", True),
    (
        r"residuum|residual|saprolit\w*|regolith|laterit\w*|terra rossa",
        "Residual material",
        False,
    ),
    (
        r"\bpeat|\bmuck|\bbogs?\b|swamp deposits|marsh deposits|organic (?:deposits|sediments?|silt|clay)"
        r"|\bfens?\b|wetland deposits",
        "Peat and muck",
        False,
    ),
    (
        r"\bmarl|carbonate (?:sediments?|mud|sand)|calcareous ooze",
        "Carbonate sediment",
        False,
    ),
    (
        r"alluvi\w*|fluvial|stream (?:deposits|sediments?|alluvium|channel)|flood ?plains?"
        r"|terrace (?:deposits|gravels?|alluvium)|\bfans?\b|valley[- ]fill|channel (?:deposits|alluvium)"
        r"|overbank|point bars?|wash deposits|arroyo",
        "Alluvial sediment",
        False,
    ),
    (
        r"sand and gravel|gravel and sand|\bgravels?\b|\bsands?\b|boulders?|cobbles?",
        "Sand and gravel of unspecified origin",
        True,
    ),
    (
        r"silt and clay|clay and silt|\bsilts?\b|\bclays?\b|\bmud\b",
        "Silt and clay of unspecified origin",
        True,
    ),
    (r"unconsolidated|surficial (?:deposits|sediments?)", "Sediment", True),
)


@dataclass(frozen=True)
class _Rule:
    rx: re.Pattern
    term: Term
    generic: bool


@lru_cache(maxsize=1)
def rules() -> tuple[_Rule, ...]:
    return tuple(_Rule(re.compile(rx), term(t), g) for rx, t, g in _RULES_SRC)


# --- refiners --------------------------------------------------------------

_COARSE = re.compile(
    r"\b(?:gravel\w*|sand\w*|boulder\w*|cobble\w*|pebble\w*|coarse\w*"
    r"|outwash|kames?|eskers?|fans?|channel)\b"
)
_FINE = re.compile(
    r"\b(?:silt\w*|clay\w*|mud\w*|fine-grained|loam\w*|overbank|flood ?plains?)\b"
)
_GRAIN_PARENTS = {
    "Alluvial sediment": (
        "Alluvial sediment, mostly coarse-grained",
        "Alluvial sediment, mostly fine-grained",
    ),
    "Ice-contact and ice-marginal sediment": (
        "Ice-contact and ice-marginal sediment, mostly coarse-grained",
        "Ice-contact and ice-marginal sediment, mostly fine-grained",
    ),
    "Lacustrine sediment": (
        "Lacustrine sediment, mostly coarse-grained",
        "Lacustrine sediment, mostly fine-grained",
    ),
    "Coastal zone sediment": (
        "Coastal zone sediment, mostly coarse-grained",
        "Coastal zone sediment, mostly fine-grained",
    ),
    "Marine sediment": (
        "Marine sediment, mostly coarse-grained",
        "Marine sediment, mostly fine-grained",
    ),
}

_TILL = {
    "Glacial till, mostly sandy": re.compile(r"\bsandy\b|sand-rich"),
    "Glacial till, mostly silty": re.compile(r"\bsilty\b|\bloamy\b|silt-rich"),
    "Glacial till, mostly clayey": re.compile(r"\bclayey\b|clay-rich"),
}

_COMPOSITION = {
    "felsic": re.compile(
        r"\b(?:rhyolit|rhyodacit|dacit|granit|granodiorit|monzogranit|felsic"
        r"|silicic|obsidian|leucogranit|alaskit)\w*"
    ),
    "intermediate": re.compile(
        r"\b(?:andesit|trachyt|latit|diorit|monzonit|tonalit|syenit"
        r"|intermediate)\w*"
    ),
    "mafic": re.compile(
        r"\b(?:basalt|basanit|gabbr|diabas|dolerit|norit|mafic|tholeiit|picrit)\w*"
    ),
}
_COMP_PARENTS = {
    "Pyroclastic flows": "{C}-composition pyroclastic flows",
    "Air-fall tephra": "{C}-composition air-fall tephra",
    "Lava flows": "{C}-composition lava flows",
    "Coarse-grained intrusive igneous rock": "Coarse-grained, {c}-composition intrusive igneous rock",
    "Fine-grained intrusive igneous rock": "Fine-grained, {c}-composition intrusive igneous rock",
}

_SANDSTONE = re.compile(r"sandstone|\barkose|gr[ae]ywacke|arenite")
_MUDSTONE = re.compile(r"\bshale|mudstone|siltstone|claystone|argillite")
_CARBONATE = re.compile(r"limestone|\bdolomit\w*|dolostone|\bchalk")
_CLASTIC = re.compile(r"sandstone|\bshale|mudstone|siltstone|claystone|conglomerat")
_MINOR = (
    r"(?:minor|subordinate|rare|thin|few|scattered|lesser|some|local)\s+(?:\w+\s+){0,2}"
)
_MOSTLY = (
    r"(?:mostly|predominantly|chiefly|mainly|dominantly|largely)\s+(?:\w+\s+){0,1}"
)


def _refine(t: Term, text: str) -> Term:
    name = t.name
    if name in _GRAIN_PARENTS:
        coarse, fine = bool(_COARSE.search(text)), bool(_FINE.search(text))
        if coarse != fine:
            return term(_GRAIN_PARENTS[name][0 if coarse else 1])
    if name == "Glacial till":
        hits = [k for k, rx in _TILL.items() if rx.search(text)]
        if len(hits) == 1:
            return term(hits[0])
    if name in _COMP_PARENTS:
        hits = [c for c, rx in _COMPOSITION.items() if rx.search(text)]
        if len(hits) == 1:
            return term(_COMP_PARENTS[name].format(C=hits[0].capitalize(), c=hits[0]))
    if name in ("Sandstone", "Mudstone"):
        other = _MUDSTONE if name == "Sandstone" else _SANDSTONE
        if other.search(text):
            if re.search(_MINOR + other.pattern, text) or re.search(
                _MOSTLY + name.lower(), text
            ):
                return term(f"Mostly {name.lower()}")
            return term("Sandstone and mudstone")
    if name in ("Limestone", "Dolomite"):
        if (
            name == "Limestone"
            and re.search(r"\bdolomit|dolostone", text)
            or name == "Dolomite"
            and "limestone" in text
        ):
            return term("Carbonate rock")
        if _CLASTIC.search(text):
            return term("Mostly carbonate rock")
    return t


def classify_text(text: str | None) -> tuple[Term, str, bool] | None:
    """Keyword-classify free text. Returns (term, matched span, generic?)."""
    if not text:
        return None
    s = re.sub(r"\s+", " ", text.lower())
    best = None
    for r in rules():
        for m in r.rx.finditer(s):
            key = (r.generic, m.start(), -(m.end() - m.start()))
            if best is None or key < best[0]:
                best = (key, r, m.group(0))
            break  # first occurrence per rule is enough
    if best is None:
        return None
    _, r, span = best
    return _refine(r.term, s), span, r.generic


# ---------------------------------------------------------------------------
# Per-unit entry point
# ---------------------------------------------------------------------------


def _rule_result(text, conf, label) -> GeoResult | None:
    hit = classify_text(text)
    if hit is None:
        return None
    t, span, generic = hit
    return GeoResult(
        t,
        "rule",
        round(conf * (GENERIC_FACTOR if generic else 1), 3),
        f"{label}: {span!r}",
    )


def from_field(
    raw: str | None, family: str | None, source_confidence: str | None = None
) -> GeoResult | None:
    """Classify the family's own lithology field value."""
    if not raw or not raw.strip():
        return None
    # 'Alluvial sediment; High': GeoMaterial and GeoMaterialConfidence joined
    # into one field (lookup tables ingested before the sidecars.py fix).
    m = _CONF_SUFFIX.search(raw)
    if m and m.start() > 0:
        raw, source_confidence = raw[: m.start()], source_confidence or m.group(1)
    t = find_term(raw)
    if t is not None and family in GEMS_FAMILIES:
        conf = CONF_SOURCE.get(
            (source_confidence or "").strip().lower(), CONF_SOURCE_DEFAULT
        )
        return GeoResult(t, "source", conf, f"GeoMaterial: {raw.strip()!r}")
    if t is not None:
        return GeoResult(
            t, "rule", CONF_CROSSWALK, f"lithology field is a GeoMaterial term: {raw!r}"
        )
    x = crosswalk().get(norm_term(raw))
    if x is not None:
        return GeoResult(x, "rule", CONF_CROSSWALK, f"crosswalk: {raw.strip()!r}")
    return _rule_result(raw, CONF_FIELD_RULE, "lithology field")


def _combine(best: GeoResult | None, cand: GeoResult | None) -> GeoResult | None:
    if cand is None:
        return best
    if best is None:
        return cand
    if cand.term.is_under(best.term):
        return GeoResult(
            cand.term,
            best.method,
            round(max(cand.confidence, best.confidence - 0.05), 3),
            f"{best.evidence}; refined by {cand.evidence}",
        )
    if best.term.is_under(cand.term) or best.term == cand.term:
        return best
    best.confidence = round(best.confidence * DISAGREE_FACTOR, 3)
    best.evidence += f" (disagrees with {cand.evidence} -> {cand.term.name})"
    return best


LLMClassifier = Callable[[dict], "GeoResult | None"]


def harmonize_geomaterial(
    unit: dict, llm: LLMClassifier | None = None
) -> GeoResult | None:
    """Best GeoMaterial for one map_unit row (dict with the map_unit columns)."""
    family = unit.get("schema_family")
    res = from_field(
        unit.get("geomaterial"), family, unit.get("geomaterial_confidence")
    )
    if res is not None and res.method == "source":
        return res  # GeMS GeoMaterial is carried through unchanged

    # Name only refines or backs up a lithology field; the description only
    # backs up both (it mentions clast and host-rock lithologies too freely).
    name_text = " ".join(filter(None, (unit.get("name"), unit.get("full_name"))))
    res = _combine(res, _rule_result(name_text, CONF_NAME_RULE, "name"))
    if res is None:
        desc = (unit.get("description") or "")[:DESC_WINDOW]
        res = _rule_result(desc, CONF_DESC_RULE, "description")

    if (
        llm is not None
        and (res is None or res.confidence < LLM_THRESHOLD)
        and (unit.get("description") or unit.get("name"))
    ):
        got = llm(unit)
        if got is not None and (res is None or got.confidence > res.confidence):
            res = got
    return res
