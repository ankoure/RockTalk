"""Rule pre-annotations for hand-labelling unit descriptions (#245).

Regexes suggest spans for the draft annotation scheme (#241). The labeller
accepts, fixes or deletes them in Label Studio (#244). Nothing here is a
label: it only saves clicks. A wrong suggestion costs a delete and a missing
one an add, so the rules favour precision. A cue they aren't sure of is left
for the labeller.

Every suggestion is a :class:`Span` of the exact text given, with character
offsets, the label, its per-span choices (keyed by the Label Studio control
name) and the rule that made it.

Labels:

* ``AGE``: an age statement: interval names with their modifiers
  ("early Holocene to latest Pleistocene", "Lower Cretaceous") and numeric
  ages ("about 12–30 ka", "8,500 yr B.P."). Interval names come from
  ``harmonize/vocab/geologic_time.csv`` and must be capitalised ("Recent",
  "Historical" are ordinary words in prose).
* ``THICKNESS``: a length with a thickness cue ("as much as 5 m thick",
  "ranges from 53 to 70 m" after "Total thickness"). Bed, clast and
  layer sizes, heights above streams and elevations are skipped.
* ``DEPOSITION``: environment keywords ("fluvial", "loess", "outwash",
  "nonmarine"), mapped to the environment list :data:`ENVIRONMENTS`;
  coordinated keywords form one span ("Fluvial, deltaic, and marginal
  marine").
* ``LITHOLOGY``: a sediment or rock noun with its grain-size and
  composition modifiers ("sandy cobble conglomerate", "silty sand").
* ``CLAST``: what clasts are made of ("clasts derived from Tertiary volcanic
  and granitic rocks ..."). Age, deposition and lithology suggestions inside
  a clast span are dropped: they describe the source rocks, not the unit.
* ``CONSOLIDATION``: "unconsolidated", "well-indurated", "friable" ...
* ``HAZARD``: a stated susceptibility ("susceptible to periodic flooding",
  "collapsible soils", "liquefaction").
* ``PART``: a named member or part ("Lytle Sandstone" after "includes",
  "upper part").
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from harmonize import age as A

# The pre-annotator's name: a prediction's ``model_version`` in Label Studio.
# Bump it when the spans the rules suggest change, so acceptance rates are
# counted per version. v2: hyphenated and plural environment keywords
# ("shallow-marine", "melt-water", "glacial-lake"), thicknesses written
# "12-m-thick" or in words ("several meters thick"), and the keywords
# nlp/mine_keywords.py found in the descriptions the rules left unmarked.
# v3 (2026-12-22, from mine_keywords.py's n-gram run,
# review/keywords-ngrams/shortlist.txt): ages carried by correlation keep
# their span (method named) instead of being dropped; "more than 23 m
# Flood-plain alluvium" is no longer eaten by the than-relation hand; age
# suffixes "cal. yr B.P.", "14C yr" and bare "m.y."; the inverted thickness
# "as thick as 25 m"; bare "proglacial"; size-modifier compounds before a
# rock noun ("fine sandy", "coarse gravelly"); clasts "eroded from"; HAZARD
# "stream/sheet flooding" and "lateral erosion"; PART "Sandstone member".
VERSION = "rules-v3"

LABELS = (
    "AGE",
    "THICKNESS",
    "DEPOSITION",
    "LITHOLOGY",
    "CLAST",
    "CONSOLIDATION",
    "HAZARD",
    "PART",
)

# Per-span choice lists (Label Studio control name -> values). The labelling
# config (nlp.labelstudio) is built from these, so a suggestion can't use a
# value the config doesn't offer.
AGE_CERTAINTY = ("stated", "queried", "inferred")
AGE_METHODS = (
    "radiocarbon",
    "K-Ar",
    "Ar-Ar",
    "U-Pb",
    "U-series",
    "luminescence",
    "cosmogenic",
    "tephra",
    "soil development",
    "correlation",
    "unstated",
)
THICKNESS_KINDS = ("total", "typical", "local", "exposed", "maximum")
LITHOLOGY_ROLES = ("dominant", "subordinate", "interbedded", "lens", "matrix")
DEPOSITION_BASIS = ("stated", "inferred")
HAZARD_TYPES = (
    "flooding",
    "collapse",
    "swelling",
    "landslide",
    "liquefaction",
    "subsidence",
    "other",
)

# Environment list for DEPOSITION, in display order, each with the patterns
# that suggest it. Draft for #241: to be reconciled with the CGI / GeoSciML
# EventEnvironment terms and UGS Genesis values before the scheme is frozen.
# Patterns are matched case-insensitively unless the entry says otherwise.
ENVIRONMENTS: tuple[tuple[str, str], ...] = (
    (
        "fluvial",
        r"fluvial|fluviatile|alluvium|alluvial|stream[- ](?:channel|deposits?|alluvium"
        r"|gravels?|sediments?)|channel deposits|deposited by (?:streams?|rivers?)"
        r"|river (?:deposits|alluvium|gravels?)|flood[- ]?plains?|over-?bank|point[- ]bars?"
        r"|(?:stream|river)[- ]terraces?(?: (?:deposits?|alluvium|gravels?))?"
        # a kame, lake or marine terrace is another environment's
        r"|(?<!kame )(?<!lake )(?<!marine )(?<!cut )terrace[- ](?:deposits?|alluvium"
        r"|gravels?|sediments?)|braided[- ](?:streams?|rivers?|channels?)"
        r"|(?:stream|river)[- ]channels?|oxbows?(?: lakes?)?|natural levees?|backswamps?"
        r"|meander[- ](?:scrolls?|belts?)",
    ),
    (
        "alluvial fan",
        r"alluvial[- ]fans?|fan (?:deposits|alluvium|gravels?|sediments?)"
        r"|fan[- ]deltas?|piedmont(?:[- ]slope)? (?:alluvium|deposits)|bajadas?"
        r"|debris[- ]fans?|fan[- ]heads?|sheet[- ]?floods?"
        r"|pediment(?:-mantle)? (?:deposits?|gravels?|alluvium)",
    ),
    (
        "debris flow",
        r"debris[- ]flows?|mud[- ]?flows?|hyperconcentrated(?:[- ]flows?)?"
        r"|debris[- ](?:floods?|torrents?)",
    ),
    (
        "lacustrine",
        r"lacustrine|lake (?:deposits|sediments?|beds|clays?|silts?|marls?)"
        r"|lake[- ]bottom|lake[- ]terraces?(?: deposits?)?|lacustral|ponded water"
        r"|deposited in (?:an? )?(?:\w+ )?lakes?|pluvial lakes?|Lake (?:Bonneville|Lahontan"
        r"|Missoula|Agassiz|Chicago|Algonquin|Iroquois|Maumee|Whittlesey|Provo)",
    ),
    ("playa", r"playas?|dry lakes?"),
    (
        "paludal",
        r"paludal|palustrine|marsh(?:es|y)?|salt-?marsh(?:es)?|freshwater-marsh(?:es)?"
        r"|swamps?|swampy|bogs?|peat ?lands?|wetlands?|sphagnum",
    ),
    (
        "spring",
        r"springs? deposits?|spring[- ]mounds?|tufa|travertine|ground[- ]?water discharge"
        r"|spring[- ]fed|sinter",
    ),
    (
        "eolian",
        r"eolian|aeolian|wind[- ]?(?:blown|deposited|laid|transported|worked)|loess\w*"
        r"|dunes?|sand sheets?|cover sand|blowouts?|interdun(?:e|al)s?|lunettes?|eolium"
        r"|(?:deposited|reworked|transported|winnowed|carried) by (?:the )?wind",
    ),
    ("glacial: till", r"till|ground moraine|lodgement|lodgment|ablation till"),
    (
        "glacial: ice-contact",
        r"ice[- ]contact|kame (?:terraces?|deltas?|moraines?|plains?|fields?)|kames?|eskers?|moraines?|drumlins?|ice[- ]marginal"
        r"|ice[- ]stagnation|stagnant[- ]ice|ice[- ]margins?|ice-(?:walled|channel"
        r"|disintegration)|tunnel[- ]valleys?|interlobate|knob-and-kettle|drumlinized",
    ),
    (
        "glacial: outwash",
        r"glacio-?fluvial|outwash|inwash|melt-?waters?|valley[- ]trains?",
    ),
    (
        "glacial: glaciolacustrine",
        r"glacio-?lacustrine|glacial[- ]lakes?|pro-?glacial lakes?|ice-dammed lakes?"
        r"|ice-walled[- ]lakes?|varved",
    ),
    ("glacial: glaciomarine", r"glacio-?marine"),
    (
        "glacial",
        r"glacial(?![- ]lakes?)|glacially|glacier[- ]deposited|drift"
        r"|glaciers|subglacial|supraglacial|englacial|pro-?glacial(?![- ]lakes?)",
    ),
    (
        "colluvial",
        r"colluvi(?:al|um)|slope[- ]?wash|sheet[- ]?wash|talus|scree"
        r"|hill-?slope (?:deposits?|sediments?|processes)|(?:soil|slope|frost)[- ]creep"
        r"|rock[- ]glaciers?|pro-?talus(?: ramparts?)?",
    ),
    (
        "mass wasting",
        r"landslides?|land[- ]slides?|slumps?|earth[- ]?flows?|rock[- ]?(?:falls?|slides?"
        r"|avalanches?)|mass[- ]?(?:wasting|movement)|solifluction|gelifluction"
        r"|debris[- ]avalanches?|snow avalanches?|topples?|gravity[- ]slides?"
        r"|toreva(?: blocks?)?|(?:rotational|translational)"
        r"(?: (?:and|or|to) (?:rotational|translational))?"
        r" (?:slides?|slumps?|landslides?|movement)",
    ),
    (
        "residual",
        r"residuum|residual (?:soils?|deposits?|material|clay)|saprolit\w*"
        r"|weathered in (?:place|situ)|weathering in place|in[- ]situ weathering"
        r"|gruss?y?|grusy|regolith|decomposed (?:granit\w+|bedrock|rocks?)",
    ),
    ("deltaic", r"deltaic|prodelta|paleodelta|topsets?|bottomsets?"),
    ("estuarine", r"estuar\w+"),
    (
        "shoreline",
        r"beach(?:es)?|shorelines?|shoreface|littoral|strand ?lines?|barrier[- ](?:islands?"
        r"|beach(?:es)?|bars?)|lagoon(?:al|s)?|wave[- ]cut|spits?|tombolos?|back-?barrier"
        r"|backshore|foreshore|back-beach|shore-?zone|washover",
    ),
    (
        "tidal",
        r"tidal(?:[- ]flats?)?|tidally|intertidal|supratidal|subtidal|peritidal|sabkhas?",
    ),
    ("marginal marine", r"marginal[- ]marine|paralic|near-?shore|brackish(?:-water)?"),
    # A keyword doesn't start after a hyphen ("non-marine" isn't marine), so
    # the hyphenated compounds that are marine are listed.
    (
        "marine",
        r"(?:(?:shallow|deep)(?:er)?|open|normal|restricted|basinal|coastal)-marine"
        r"|marine(?:[- ]terraces?(?: deposits?)?)?|off-?shore|turbidit\w*|continental shelf"
        r"|(?:(?:inner|middle|outer|open)[- ])?shelf(?:al)?|submarine|seaway|open[- ]ocean"
        r"|(?:hemi)?pelagic|bathyal|abyssal|neritic",
    ),
    ("nonmarine", r"non-?marine|terrestrial|continental(?! shelf)|subaerial"),
    (
        "volcanic",
        r"lava flows?|volcanic vents?|pyroclastic|ash[- ]?(?:falls?|flows?)|tephra|lahars?"
        r"|cinder cones?|eruptive|erupted|eruptions?|lavas?|vents?|laharic|spatter"
        r"|phreatomagmatic|hydromagmatic|hydrovolcanic|(?:base|pyroclastic)[- ]surges?"
        r"|surge deposits?",
    ),
    (
        "anthropogenic",
        r"artificial fill|made land|(?:hu)?man-?made|anthropogenic|mine (?:tailings"
        r"|dumps?|waste|spoil)|tailings|dredged? (?:spoil|fill)|landfills?"
        r"|engineered fill|disturbed (?:ground|land|areas?)|spoil piles?|embankment fill"
        r"|(?:road|railroad|railway|highway|canal|dam)[- ]?embankments?"
        r"|(?:quarry|dredge)[- ]spoils?|waste rock|refuse|earthen dams?"
        r"|(?:road|railroad|railway|highway)[- ]?(?:fills?|beds|grades?)"
        r"|(?:artificial|flood-control) levees?"
        r"|human[- ](?:activit(?:y|ies)|induced|derived|deposited|modified)",
    ),
)
# Case-sensitive extras (a capitalised "Delta" is usually a place name).
# So is "Glacier" (Glacier Peak); the plural isn't.
_ENV_CASED: tuple[tuple[str, str], ...] = (
    ("deltaic", r"deltas?"),
    ("glacial", r"glacier"),
)


@dataclass
class Span:
    label: str
    start: int
    end: int
    text: str
    choices: dict[str, list[str]] = field(default_factory=dict)
    rule: str = ""
    score: float | None = None  # a model's confidence in the span (rules leave it None)


@dataclass
class Suggestions:
    spans: list[Span]
    relations: list[tuple[int, int]]  # (from, to) indexes into spans: THICKNESS -> PART


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_INFER_CUE = re.compile(
    r"\b(?:suggests?|suggesting|probabl[ey]|likely|presumabl[ey]|interpret\w*"
    r"|inferred|thought to|possibl[ey]|may (?:be|represent|have)|appears? to"
    r"|consistent with|perhaps|indicat\w+)\b",
    re.I,
)


_NEGATED = re.compile(
    r"\b(?:lack(?:s|ing)? (?:of|any)|absence of|absent|no|not|without|neither|nor"
    r"|non)\s+(?:[\w-]+\s+){0,1}$",
    re.I,
)


def _negated(text: str, start: int) -> bool:
    return bool(_NEGATED.search(text[max(0, start - 30) : start]))


def _sentence(text: str, start: int, end: int) -> tuple[int, int]:
    """Bounds of the sentence or clause (split at '. ' and '; ') around a span."""
    s = max(text.rfind(". ", 0, start), text.rfind("; ", 0, start))
    s = 0 if s < 0 else s + 2
    ends = [i for i in (text.find(". ", end), text.find("; ", end)) if i >= 0]
    return s, (min(ends) + 1 if ends else len(text))


def _within(a: Span | tuple[int, int], b: Span) -> bool:
    s, e = (a.start, a.end) if isinstance(a, Span) else a
    return b.start <= s and e <= b.end


def _overlaps(a: Span, b: Span) -> bool:
    return a.start < b.end and b.start < a.end


def _trim(text: str, s: int, e: int) -> tuple[int, int]:
    while s < e and text[s] in " ,;:(":
        s += 1
    while e > s and text[e - 1] in " ,;:.)":
        # keep a closing parenthesis that has its opener inside the span,
        # and the last period of an abbreviation ("B.P.")
        if text[e - 1] == ")" and "(" in text[s : e - 1]:
            break
        if text[e - 1] == "." and re.search(r"(?:\b[A-Za-z]\.){2,}$", text[s:e]):
            break
        e -= 1
    return s, e


def _span(
    label: str, text: str, s: int, e: int, rule: str, **choices: list[str]
) -> Span:
    s, e = _trim(text, s, e)
    return Span(label, s, e, text[s:e], {k: v for k, v in choices.items() if v}, rule)


# ---------------------------------------------------------------------------
# AGE
# ---------------------------------------------------------------------------

_MODS = r"(?:earliest|early|lower|middle|mid|latest|late|upper)"
_CONN = r"(?:\s*,\s*(?:and\s+|or\s+)?|\s+(?:to|and|or|through|into)\s+|\s*[-–—/]\s*)"


@lru_cache(maxsize=1)
def _interval_names() -> tuple[str, re.Pattern]:
    """Alternation of interval names (as regex over raw text) and a finder for them."""
    pats = []
    for key in A.lexicon():
        tokens = key.split(" ")
        if tokens[0] in ("early", "middle", "late") or len(key.replace(" ", "")) < 4:
            continue
        pat, after_dash = "", True
        for t in tokens:
            if t == "-":
                pat += r"\s*[-–—]\s*"
                after_dash = True
            else:
                pat += ("" if after_dash else r"\s+") + re.escape(t)
                after_dash = False
        pats.append(pat)
    pats.sort(key=len, reverse=True)
    alt = "|".join(pats)
    return alt, re.compile(rf"(?<![\w-])(?:{alt})(?![\w])", re.I)


@lru_cache(maxsize=1)
def _age_re() -> re.Pattern:
    alt, _ = _interval_names()
    term = rf"(?:{_MODS}(?:(?:{_CONN}|\s+){_MODS})*\??\s+)?(?:{alt})(?:\s*\?)?"
    return re.compile(rf"(?<![\w-]){term}(?:{_CONN}{term})*(?![\w])", re.I)


_NUM = r"\d[\d,]*(?:\.\d+)?"
_AGE_NUM_RE = re.compile(
    rf"(?<![\w.])(?:(?:about|approximately|approx\.|ca\.|circa|~)\s*)?{_NUM}"
    rf"(?:\s*(?:-|–|—|to|and)\s*{_NUM})?(?:\s*(?:±|\+/-)\s*{_NUM})?\s*{A._UNIT}(?![a-z])"
    r"(?!\s*\d+(?:\.\d+)?(?:\s*[-–]\s*\d+(?:\.\d+)?)?\s*/)",
    re.I,
)
_AMBIGUOUS = {"present", "modern", "recent", "historical", "historic"}
_YEAR_QUAL = re.compile(r"b\.?\s?p\.?|ago|old|cal|14c|radiocarbon", re.I)

# v3: absolute-age suffix spellings the first grammar missed, each with its
# number: "13.5 to 7 cal. yr B.P.", "570 ± 70 14C yr B.P.",
# "dated at about 18-19 m.y."
_AGE_SUFFIX_RE = re.compile(
    rf"(?<![\w.])(?:{_NUM})(?:\s*(?:-|–|—|to|and)\s*{_NUM})?(?:\s*(?:±|\+/-)\s*{_NUM})?\s*"
    rf"(?:cal\.?\s*|radiocarbon\s*|calendar\s*)?(?:14C\s*)?(?:yr|yrs?|years?)\.?\s*B\.?P\.?(?![\w])",
    re.I,
)
_AGE_CYR_RE = re.compile(r"(?<![\w.])(?:14)?[Cc]\s*yr(?![\w])", re.I)
_AGE_MY_RE = re.compile(
    rf"(?<![\w.])(?:{_NUM})(?:\s*(?:-|–|—|to|and)\s*{_NUM})?\s*m\.?y\.?", re.I
)

_AGE_METHOD_CUES: tuple[tuple[str, str], ...] = (
    ("radiocarbon", r"radiocarbon|\b14\s?C\b|carbon-14|\bAMS\b"),
    ("Ar-Ar", r"40Ar/39Ar|\bAr-Ar\b|\bAr/Ar\b|argon"),
    ("K-Ar", r"\bK-Ar\b|\bK/Ar\b|potassium-argon"),
    ("U-Pb", r"\bU-Pb\b|\bU/Pb\b|zircon"),
    ("U-series", r"U-series|uranium-series|\bU-Th\b|\bU/Th\b|thorium"),
    ("luminescence", r"\bOSL\b|\bIRSL\b|\bTL\b|luminescence"),
    ("cosmogenic", r"cosmogenic|\b10Be\b|\b36Cl\b|exposure age"),
    (
        "tephra",
        r"tephra|\bash\b|Mazama|Bishop Tuff|Lava Creek|Huckleberry Ridge|Glacier Peak",
    ),
    (
        "soil development",
        r"soil|carbonate morphology|stage (?:I|II|III|IV)\b|calcic horizon",
    ),
    ("correlation", r"correlat\w+|equivalent to|same age as"),
)


def _age_spans(text: str) -> list[Span]:
    _, names = _interval_names()
    out = []
    for m in _age_re().finditer(text):
        # Interval names are proper nouns: every one in the phrase must be
        # capitalised (or all caps), so "recent alluvium" isn't an age.
        found = [n.group() for n in names.finditer(m.group())]
        if any(not n[0].isupper() for n in found):
            continue
        # Interval aliases that are ordinary words: never "Present"/"Modern";
        # "Recent"/"Historical" only mid-sentence or in parentheses.
        if all(n.lower() in _AMBIGUOUS for n in found):
            if any(n.lower() in ("present", "modern") for n in found):
                continue
            if re.search(r"(?:^|[.!?:]\s+|\n)$", text[: m.start()]):
                continue
        out.append((m.start(), m.end(), "age-name"))
    for m in _AGE_NUM_RE.finditer(text):
        unit = m.group("unit").lower()
        if unit.startswith("y") and not _YEAR_QUAL.search(unit):
            nums = [float(x.replace(",", "")) for x in re.findall(_NUM, m.group())]
            if max(nums) < 1000:  # "every 5 years"
                continue
        out.append((m.start(), m.end(), "age-number"))
    for m in _AGE_SUFFIX_RE.finditer(text):
        out.append((m.start(), m.end(), "age-number"))
    for m in _AGE_CYR_RE.finditer(text):
        out.append((m.start(), m.end(), "age-number"))
    for m in _AGE_MY_RE.finditer(text):
        out.append((m.start(), m.end(), "age-number"))

    spans = []
    for s, e, rule in sorted(out):
        if spans and s < spans[-1].end:  # name and number overlapping: keep the first
            continue
        ss, se = _sentence(text, s, e)
        relation = _RELATION_BEFORE.search(text[max(ss, s - 40) : s])
        method = []
        if relation is not None:
            # An age carried by correlating this unit with another's is still
            # this unit's age ("correlated with Pleistocene strata"): kept,
            # with the method named. Every other stratigraphic relation
            # ("overlies the Pleistocene deposits") is the other side's.
            if not re.search(r"correlat\w+", relation.group(), re.I):
                continue
            method = ["correlation"]
        before = text[max(ss, s - 50) : s]
        certainty = (
            "queried"
            if "?" in text[s : e + 1]
            else "inferred"
            if _INFER_CUE.search(before)
            else "stated"
        )
        if rule == "age-number" and not method:
            window = text[max(ss, s - 80) : min(se, e + 40)]
            method = [
                next(
                    (name for name, cue in _AGE_METHOD_CUES if re.search(cue, window)),
                    "unstated",
                )
            ]
        spans.append(
            _span("AGE", text, s, e, rule, age_certainty=[certainty], age_method=method)
        )
    return spans


# ---------------------------------------------------------------------------
# THICKNESS
# ---------------------------------------------------------------------------

# The length grammar. nlp.record reads a span's metres with the same units
# and cues (``read_length``), so a cue the span finder takes into a span is
# one the reader knows.
LEN_UNIT = (
    r"(?:m|meters?|metres?|ft|feet|foot|cm|centimeters?|centimetres?|km|kilometers?"
    r"|kilometres?|mm|in\.|inch(?:es)?)"
)
# What the words just before a length say about it: (cue, phrases). The
# phrases are regex fragments; a space in one is any whitespace.
LEN_CUES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "max",
        (
            "as much as",
            "up to",
            "as thick as",
            "at most",
            "not more than",
            "no more than",
            "a maximum of",
            "maximum of",
            "maximum",
            r"max\.",
            "less than",
            "under",
            "<",
            "≤",
        ),
    ),
    (
        "min",
        (
            "more than",
            "greater than",
            "at least",
            "in excess of",
            "a minimum of",
            "minimum of",
            "minimum",
            "over",
            "exceeds?",
            ">",
            "≥",
        ),
    ),
    ("average", ("an average of", "average of", "averages? of", "averages?", "mean")),
    (
        "approx",
        (
            "about",
            "approximately",
            r"approx\.",
            "roughly",
            "nearly",
            "almost",
            "around",
            "some",
            "~",
            r"ca\.",
        ),
    ),
)


def cue_pattern(*cues: str) -> str:
    """An alternation of the phrases of these LEN_CUES (all of them, if none
    is named), longest first."""
    phrases = [p for cue, ps in LEN_CUES if not cues or cue in cues for p in ps]
    return "|".join(
        p.replace(" ", r"\s+") for p in sorted(phrases, key=len, reverse=True)
    )


# Between a number and its unit: nothing, spaces, or the hyphen of a compound
# ("12-m-thick"). Between the numbers of a range: "1 to 2", "1-2", "1- to 2".
LEN_GAP = r"(?:\s*|-)"
LEN_TO = r"(?:-\s*to|-|–|—|to|and)"
_LEN_NUM = r"\d+(?:[.,]\d+)?"
_LEN = (
    rf"{_LEN_NUM}(?:\s*{LEN_UNIT})?(?:\s*{LEN_TO}\s*{_LEN_NUM})?{LEN_GAP}{LEN_UNIT}"
    r"(?![a-z])"
)
# Words a thickness span starts with: the cues, and the lead-in of a range.
_QUAL = rf"(?:{cue_pattern()}|from|between|ranges?(?:\s+from)?|ranging(?:\s+from)?)"
_MAX_CUE = re.compile(rf"(?<!\w)(?:{cue_pattern('max')})(?![a-z])", re.I)
_THICK_RE = re.compile(
    rf"(?<![\w.]){_QUAL}?(?:\s*{_QUAL})*\s*{_LEN}"
    rf"(?:\s*\(\s*(?:{_QUAL}\s*)*{_LEN}\s*\))?"
    rf"(?:\s+thick\b|-thick\b(?:\s*\(\s*(?:{_QUAL}\s*)*{_LEN}\s*\))?)?",
    re.I,
)
# A thickness with a word for its number: "several meters thick", "a few
# tens of feet thick". It has no value to read, so it must say "thick".
_NUM_WORD = (
    r"(?:(?:a\s+)?few|several|many|one|two|three|four|five|six|seven|eight|nine|ten"
    r"|(?:(?:(?:a\s+)?few|several|many)\s+)?(?:tens|hundreds|thousands)\s+of"
    r"|(?:(?:a\s+)?few|several)\s+(?:hundred|thousand))"
)
_THICK_WORDS_RE = re.compile(
    rf"(?<![\w.-])(?:{_QUAL}\s+)*(?:{_NUM_WORD}\s+{LEN_UNIT}\s+(?:to|or)\s+)?"
    rf"{_NUM_WORD}(?:\s+(?:to|or)\s+{_NUM_WORD})?\s+{LEN_UNIT}"
    r"(?:\s+thick\b|\s+in\s+thickness\b)",
    re.I,
)
_THICK_CUE_BEFORE = re.compile(r"\bthick(?:ness(?:es)?|ens|ening)?\b", re.I)
_THICK_CUE_AFTER = re.compile(r"^\s*(?:thick\b|in thickness|of thickness)", re.I)
_NOT_THICK_AFTER = re.compile(
    r"^[\s-]*(?:above|below|high|higher|wide|width|long|length|in diameter"
    r"|diameter|across|deep|in depth|depth|in elevation|elevation|of relief"
    r"|relief|offset|displacement|apart|per\b|/)",
    re.I,
)
_NOT_THICK_BEFORE = re.compile(
    r"\b(?:elevations?|altitudes?|depths?|diameters?|widths?|lengths?"
    r"|heights?|relief|offset|displacement|spacing)\b[^.;]{0,25}$",
    re.I,
)
_BED_BEFORE = re.compile(
    r"\b(?:beds?|bedded|layers?|laminae|laminations?|lenses|lens|interbeds"
    r"|strata|stringers|flows?|clasts?|boulders?|blocks?|cobbles?|pebbles?"
    r"|crystals?|grains?|nodules?|concretions?)\b[^()]{0,20}$",
    re.I,
)
# "10-cm-thick sandstone beds", "a 2- to 10-ft thick bed": after a compound,
# the bed comes last.
_COMPOUND = re.compile(rf"-(?:{LEN_UNIT}(?![a-z])|thick\b)", re.I)
_BED_AFTER = re.compile(
    r"^\s*(?:\([^()]*\)\s*)?(?:[\w-]+,?\s+){0,3}(?:beds?|layers?|laminae|laminations?"
    r"|lenses|lens|interbeds|stringers|flows?|blocks?|bands?|seams?|partings?"
    r"|intervals?|sets?|dikes?|sills?|veins?|zones?|horizons?)\b",
    re.I,
)


# v3: the inverted form, "some beds are as thick as 100 cm".
_THICK_AS_RE = re.compile(rf"(?<![\w])(?:as\s+)?thick[- ]as\s*{_LEN}", re.I)


def _thickness_spans(text: str) -> list[Span]:
    spans: list[Span] = []
    found = [(m, False) for m in _THICK_RE.finditer(text)]
    found += [(m, True) for m in _THICK_WORDS_RE.finditer(text)]
    found += [(m, False) for m in _THICK_AS_RE.finditer(text)]
    for m, worded in found:
        s, e = m.start(), m.end()
        if any(s < x.end and x.start < e for x in spans):
            continue
        ss, _ = _sentence(text, s, e)
        before = text[max(ss, s - 60) : s]
        after = text[e : e + 30]
        body = m.group()
        cue = (
            "thick" in body.lower()
            or _THICK_CUE_AFTER.search(after)
            or _THICK_CUE_BEFORE.search(before)
        )
        if not cue or _NOT_THICK_AFTER.search(after):
            continue
        if _NOT_THICK_BEFORE.search(before[-40:]):
            continue
        total = re.search(r"\btotal\b|\baggregate\b", before, re.I)
        if _BED_BEFORE.search(before[-25:]) and not total:
            continue
        if _COMPOUND.search(body) and not total and _BED_AFTER.search(text[e : e + 60]):
            continue
        ctx = (before[-40:] + body).lower()
        kind = (
            "maximum"
            if re.search(r"thick[- ]as\b", body, re.I)
            else "total"
            if total
            else "exposed"
            if re.search(r"expos|visible|penetrated", ctx)
            else "local"
            if re.search(r"\blocal(?:ly)?\b", ctx)
            else "maximum"
            if _MAX_CUE.search(ctx)
            else "typical"
            if re.search(r"generally|typically|commonly|usually|average", ctx)
            else None
        )
        spans.append(
            _span(
                "THICKNESS",
                text,
                s,
                e,
                "thickness-words" if worded else "thickness",
                thickness_kind=[kind] if kind else [],
            )
        )
    spans.sort(key=lambda x: x.start)
    return spans


# ---------------------------------------------------------------------------
# DEPOSITION
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _env_res() -> list[tuple[str, re.Pattern]]:
    out = [
        (env, re.compile(rf"(?<![\w-])(?:{pat})(?![\w])", re.I))
        for env, pat in ENVIRONMENTS
    ]
    out += [
        (env, re.compile(rf"(?<![\w-])(?:{pat})(?![\w])")) for env, pat in _ENV_CASED
    ]
    return out


_ENV_JOIN = re.compile(
    r"^(?:\s*,\s*(?:and\s+|or\s+)?|\s+(?:and|or|to|and/or)\s+|\s*/\s*|\s*-\s*)$", re.I
)
_RELATION_BEFORE = re.compile(
    r"(?:overl(?:ie|ies|ying|ain by)|underl(?:ie|ies|ying|ain by)|derived from|reworked from"
    r"|eroded from|grades?(?: laterally)? into|interfingers? with|intertongues? with"
    r"|correlat\w+ with|similar to|unlike|than\s+(?!\d)|adjacent to|bordering|cuts?|cut by|truncat\w+"
    r"|intrud\w+|capped by|caps|mantled by|mantles|covered by|buried by|beneath|above|below"
    r"|inset into|graded? to|grades? to|upon|rests? on|resting on)\s+(?:the\s+|an?\s+)?(?:[\w-]+\s+){0,3}$",
    re.I,
)


def _deposition_spans(text: str) -> list[Span]:
    hits: list[tuple[int, int, str]] = []
    for env, rx in _env_res():
        hits += [(m.start(), m.end(), env) for m in rx.finditer(text)]
    # Longest first, then leftmost: "alluvial fan" beats "alluvial".
    hits.sort(key=lambda h: (-(h[1] - h[0]), h[0]))
    kept: list[tuple[int, int, str]] = []
    for h in hits:
        if all(h[1] <= k[0] or k[1] <= h[0] for k in kept):
            kept.append(h)
    kept.sort()
    # A generic "glacial" next to a specific glacial term adds nothing.
    # Merge coordinated keywords ("Fluvial, deltaic, and marginal marine").
    groups: list[list[tuple[int, int, str]]] = []
    for h in kept:
        if groups and _ENV_JOIN.match(text[groups[-1][-1][1] : h[0]]):
            groups[-1].append(h)
        else:
            groups.append([h])
    spans = []
    for g in groups:
        s, e = g[0][0], g[-1][1]
        ss, _ = _sentence(text, s, e)
        if _RELATION_BEFORE.search(text[max(ss, s - 40) : s]) or _negated(text, s):
            continue
        envs = list(dict.fromkeys(env for _, _, env in g))
        if "glacial" in envs and any(x.startswith("glacial:") for x in envs):
            envs.remove("glacial")
        basis = "inferred" if _INFER_CUE.search(text[ss : e + 40]) else "stated"
        spans.append(
            _span(
                "DEPOSITION", text, s, e, "deposition", environment=envs, basis=[basis]
            )
        )
    return spans


# ---------------------------------------------------------------------------
# LITHOLOGY, CLAST, PART
# ---------------------------------------------------------------------------

_SEDIMENT = (
    r"gravels?|sands?|silts?|clays?|muds?|loams?|cobbles?|boulders?|pebbles?|granules?"
    r"|diamictons?|diamictites?|peat|muck|marls?|caliche|calcrete|ooze|rubble|debris"
)
_ROCK = (
    r"conglomerates?|sandstones?|siltstones?|mudstones?|claystones?|shales?|argillites?"
    r"|limestones?|dolomites?|dolostones?|cherts?|coals?|lignite|breccias?|evaporites?|gypsum"
    r"|anhydrite|tuffs?|basalts?|basaltic andesites?|andesites?|dacites?|rhyolites?|trachytes?"
    r"|latites?|obsidian|pumice|scoria|cinders|ignimbrites?|agglomerates?|granites?"
    r"|granodiorites?|diorites?|gabbros?|monzonites?|quartz monzonites?|syenites?|tonalites?"
    r"|pegmatites?|aplites?|diabase|dolerite|porphyry|gneiss(?:es)?|schists?|phyllites?"
    r"|slates?|quartzites?|marbles?|amphibolites?|serpentinites?|greenstones?|hornfels"
    r"|migmatites?|travertine|tufa|volcanic rocks?|sedimentary rocks?|metasedimentary rocks?"
    r"|metavolcanic rocks?|plutonic rocks?|intrusive rocks?"
    # sedimentary
    r"|(?:quartz[- ]?|lith|sublith)?arenites?|arkoses?|subarkoses?|gr[ae]ywackes?|wackes?"
    r"|wackestones?|packstones?|grainstones?|boundstones?|rudstones?|floatstones?"
    r"|micrites?|calcarenites?|marlstones?|chalks?|coquinas?|diatomites?|porcell?anites?"
    r"|phosphorites?|ironstones?|mudrocks?|clayshales?|gritstones?|tillites?|bentonites?"
    r"|anthracite"
    # volcanic
    r"|rhyodacites?|trachyandesites?|trachydacites?|trachybasalts?|basanites?"
    r"|shoshonites?|phonolites?|hawaiites?|mugearites?|picrites?|tholeiites?|felsites?"
    r"|vitrophyres?|perlite|hyaloclastites?|lapilli[- ]tuffs?|lapillistones?|lapilli"
    r"|volcanics"
    # plutonic
    r"|(?:monzo|syeno|leuco|plagio)granites?|granitoids?|alaskites?|adamellites?"
    r"|trondhjemites?|leucotonalites?|(?:quartz )?monzodiorites?|microdiorites?"
    r"|quartz (?:diorites?|latites?|syenites?)|gabbronorites?|norites?|troctolites?"
    r"|anorthosites?|(?:clino|ortho)?pyroxenites?|hornblendites?|peridotites?|dunites?"
    r"|harzburgites?|wehrlites?|lherzolites?|carbonatites?|lamprophyres?"
    # metamorphic
    r"|(?:ortho|para)gneiss(?:es)?|(?:ultra|proto)?mylonites?|cataclasites?|tectonites?"
    r"|phyllonites?|granulites?(?![- ]facies)|eclogites?(?![- ]facies)|granofels|skarns?"
    r"|orthoquartzites?|siltites?|pelites?|psammites?|taconite"
    r"|meta-?[a-z]{3,}(?:ite|stone|gabbro|basalt|chert|tuff|wacke|conglomerate)s?"
)
_LITH_NOUN = rf"(?:{_ROCK}|{_SEDIMENT})"
_GRAIN = r"(?:very\s+)?(?:fine|medium|coarse)(?:-|\s)?"
_LITH_MOD = (
    rf"(?:{_GRAIN}(?:\s*(?:to|and)\s*{_GRAIN})*(?:grained|\s)"
    r"|(?:fine|coarse|medium)[ -](?:sandy|silty|clayey|gravelly|pebbly|cobbly"
    r"|bouldery)\s+"
    r"|(?:sandy|silty|clayey|gravelly|pebbly|cobbly|bouldery|muddy|calcareous|arkosic"
    r"|lithic|quartzose|micaceous|tuffaceous|carbonaceous|conglomeratic|cherty|dolomitic"
    r"|shaly|marly|gypsiferous|organic(?:-rich)?|feldspathic|volcaniclastic"
    r"|[a-z]+-(?:pebble|cobble|boulder|clast|grain|matrix)(?:-supported)?)\s+)"
)
_SIZE_MOD = (
    rf"(?:(?:pebble|cobble|boulder|granule|sand|silt|clay|gravel|mud)"
    rf"(?:\s*(?:to|-)\s*(?:pebble|cobble|boulder|granule|sand|silt|clay|gravel|mud))?"
    rf"\s+(?=(?:{_LITH_MOD}\s*)*(?:{_LITH_NOUN})(?![\w-])))"
)
_LITH_RE = re.compile(
    rf"(?<![\w-])(?:(?:{_LITH_MOD}|{_SIZE_MOD})\s*){{0,4}}(?:{_LITH_NOUN})(?![\w-])",
    re.I,
)
_ROLE_CUES: tuple[tuple[str, str], ...] = (
    ("interbedded", r"interbed\w*|intercalat\w*|alternating"),
    ("lens", r"lens(?:es)?\b|lenticular|pods? of|stringers"),
    ("matrix", r"matrix"),
    (
        "subordinate",
        r"\bminor\b|subordinate|\bsome\b|\brare\b|\blocal(?:ly)?\b|\bscattered\b"
        r"|lesser|\bfew\b|small amounts?",
    ),
)

_CLAST_HEAD = (
    r"(?:clasts?|pebbles?|cobbles?|boulders?|granules?|(?:rock |lithic )?fragments?"
    r"|debris)"
)
_CLAST_VERB = (
    r"(?:of|include|includes|including|consist(?:s|ing)?\s+(?:\w+\s+)?of"
    r"|(?:are\s+|is\s+)?composed\s+(?:\w+\s+)?of|(?:are\s+|is\s+)?derived\s+(?:\w+\s+)?from"
    r"|(?:are\s+|is\s+)?eroded\s+(?:\w+\s+)?from"
    r"|(?:are\s+|is\s+)?made\s+up\s+of"
    r"|(?:are|is)\s+(?:mostly|mainly|chiefly|predominantly|largely|dominantly))"
)
_CLAST_AFTER = re.compile(rf"(?<![\w-]){_CLAST_HEAD}\s+{_CLAST_VERB}\s+", re.I)
_CLAST_BEFORE = re.compile(
    rf"(?<![\w-])((?:{_ROCK}|chert|quartz|feldspar|granitic|volcanic|basaltic|andesitic|rhyolitic"
    rf"|metamorphic|sedimentary|carbonate)(?:\s*(?:,|and|or|and/or)\s*(?:{_ROCK}|chert|quartz"
    rf"|granitic|volcanic|basaltic|andesitic|rhyolitic|metamorphic|sedimentary|carbonate))*)"
    rf"\s+(?=(?:clasts?|pebbles?|cobbles?|boulders?|fragments?)\b)",
    re.I,
)
_CLAUSE_END = re.compile(
    r"[.;]\s|[.;]$|,?\s+(?:supported by|set in|in an? (?:\w+\s+)?matrix)"
    r"|,\s+(?:and\s+)?(?:with|which|where|but|forming|overl|underl|locally"
    r"|commonly|generally|typically|in a\b)",
    re.I,
)

_PART_NAMED = re.compile(
    r"\b(?:[A-Z][a-z]+\s+){1,4}(?:[Mm]embers?|Tongue|Lentil|Beds?)\b"
)
_PART_FORMAL = re.compile(
    r"\b(?:[A-Z][a-z]+\s+){1,4}(?:Formation|Sandstone|Shale|Limestone"
    r"|Conglomerate|Siltstone|Mudstone|Tuff|Basalt|Quartzite|Dolomite"
    r"|Group|Gravel|Gravels|Alluvium|Till|Loess|Clay)\b"
)
_PART_GENERIC = re.compile(
    r"\b(?:upper|lower|middle|basal|uppermost|lowermost|top|bottom)\s+"
    r"(?:part|member|unit|portion|section|half|third|sequence)\b",
    re.I,
)
_INCLUDES = re.compile(
    r"\b(?:includes?|including|consists? of|comprises?|composed of"
    r"|(?:sub)?divided into)\b",
    re.I,
)


def _clast_spans(text: str) -> list[Span]:
    spans = []
    for m in _CLAST_AFTER.finditer(text):
        s = m.end()
        end = _CLAUSE_END.search(text, s)
        e = end.start() if end else len(text)
        close = text.find(")", s, e)
        if (
            close >= 0 and "(" not in text[s:close]
        ):  # the clause sits inside parentheses
            e = close
        e = min(e, s + 200)
        if e - s >= 3:
            spans.append(_span("CLAST", text, s, e, "clast-after"))
    for m in _CLAST_BEFORE.finditer(text):
        if not any(_within((m.start(1), m.end(1)), x) for x in spans):
            spans.append(_span("CLAST", text, m.start(1), m.end(1), "clast-before"))
    return spans


def _part_spans(text: str) -> list[Span]:
    spans = []
    for m in _PART_NAMED.finditer(text):
        spans.append(_span("PART", text, m.start(), m.end(), "part-member"))
    for m in _PART_FORMAL.finditer(text):
        ss, _ = _sentence(text, m.start(), m.end())
        if _INCLUDES.search(text[ss : m.start()]) and not any(
            _overlaps(Span("", m.start(), m.end(), ""), x) for x in spans
        ):
            spans.append(_span("PART", text, m.start(), m.end(), "part-included"))
    for m in _PART_GENERIC.finditer(text):
        spans.append(_span("PART", text, m.start(), m.end(), "part-generic"))
    return spans


def _lithology_spans(text: str, first_sentence_end: int) -> list[Span]:
    spans = []
    for m in _LITH_RE.finditer(text):
        s, e = m.start(), m.end()
        noun = re.search(rf"(?:{_LITH_NOUN})$", m.group(), re.I)
        # A capitalised noun after a capitalised word is a unit name
        # ("Lytle Sandstone", "Columbia River Basalt"), not a lithology.
        if (
            noun
            and noun.group()[0].isupper()
            and (
                re.search(r"\b[A-Z][a-z]+\s+$", text[max(0, s - 30) : s])
                or re.match(r"\s+[A-Z][a-z]+", text[e : e + 20])
            )
        ):
            continue
        # "Cobble and pebble clasts": sizes of clasts, not the unit's lithology.
        if re.match(
            r"(?:\s*(?:,|and|or|to)\s*[\w-]+)*\s+(?:clasts?|fragments?)\b",
            text[e : e + 40],
            re.I,
        ):
            continue
        ss, _ = _sentence(text, s, e)
        if _RELATION_BEFORE.search(text[max(ss, s - 40) : s]):
            continue
        before = text[max(0, s - 40) : s]
        role = next(
            (
                r
                for r, cue in _ROLE_CUES
                if re.search(rf"(?:{cue})[^.;]{{0,25}}$", before, re.I)
            ),
            None,
        )
        if role is None and s < first_sentence_end and not spans:
            role = "dominant"
        spans.append(
            _span("LITHOLOGY", text, s, e, "lithology", role=[role] if role else [])
        )
    return spans


# ---------------------------------------------------------------------------
# CONSOLIDATION, HAZARD
# ---------------------------------------------------------------------------

_CONSOL_RE = re.compile(
    r"(?<![\w-])(?:(?:very|weakly|poorly|moderately|well|strongly|slightly|partly|partially|semi"
    r"|non|un|firmly|highly|locally|densely|incipiently)[- ]?)?(?:consolidated|indurated|cemented"
    r"|lithified|welded|compact(?:ed)?)(?![\w-])"
    r"|(?<![\w-])[a-z]+-cemented(?![\w-])|\bsemiconsolidated\b|\bunconsolidated\b|\bfriable\b"
    r"|(?<![\w-])(?:non-?)?cohesive(?![\w-])|\bcohesionless\b|\bcrumbly\b|\bstiff\b|\bfirm\b"
    r"|\buncemented\b|\bloose\b(?!\s+(?:blocks?|boulders?|rocks?))",
    re.I,
)

HAZARD_PATTERNS: tuple[tuple[str, str], ...] = (
    (
        "flooding",
        r"(?:periodic|seasonal|occasional|frequent|annual|subject to|susceptible to|prone to"
        r"|potential for)\s+(?:[\w-]+,?\s+){0,4}flood(?:ing|s|ed)?|flood[- ](?:prone|hazards?"
        r"|potential)|flash flood(?:s|ing)?|inundat\w+"
        # v3: "sheet flooding", "stream flooding", "lateral erosion"
        r"|(?:stream|sheet) flooding|lateral erosion",
    ),
    (
        "collapse",
        r"collapsible (?:soils?|deposits?|sediments?|materials?)|collapsible"
        r"|hydro-?compact(?:ion|ive)"
        r"|hydro-?consolidation|(?:susceptible|prone|subject) to collapse"
        r"|collapse (?:potential|hazards?)",
    ),
    (
        "swelling",
        r"expansive (?:soils?|clays?|materials?)|shrink[- ]swell|swelling (?:clays?|soils?"
        r"|potential)|(?:high|moderate|low) swell(?:ing)? potential|expansive"
        r"|swelling-soil(?: hazards?)?|shrinks? (?:and|or) swells?|shrink[- ]and[- ]swell"
        r"|(?:swells?|expands?) when wet(?:ted)?",
    ),
    (
        "landslide",
        r"(?:susceptible|prone|subject|vulnerable) to (?:\w+\s+){0,2}(?:landslid\w*|sliding"
        r"|slope failures?|mass movement|slumping|debris flows?|(?:renewed |continued "
        r"|future )?movement|reactivation|failure)|slope instability"
        r"|unstable slopes?|landslide (?:hazards?|potential|susceptibility)|landslide-prone"
        # not "renewed movement on the fault"
        r"|(?:future|continued|renewed) movement(?!\s+(?:on|along|of)\b)"
        r"|slope[- ]stability (?:problems?|hazards?|concerns?)"
        r"|(?:potentially|inherently|highly) unstable|debris[- ]flow hazards?",
    ),
    ("liquefaction", r"liquef(?:action|iable|y)"),
    (
        "subsidence",
        r"subsidence|sinkholes?|settlement|thaw[- ](?:unstable|settlement)"
        r"|karst (?:hazards?|collapse)",
    ),
    (
        "other",
        r"(?:susceptible|prone|subject|vulnerable) to (?:\w+\s+){0,2}(?:erosion|piping"
        r"|gullying|rockfalls?)|radon|rock-?fall hazards?|frost[- ]heav(?:e|ing)"
        r"|(?:lateral )?bank erosion|bank failure|(?:ground|earthquake|seismic) shaking",
    ),
)


def _consolidation_spans(text: str) -> list[Span]:
    return [
        _span("CONSOLIDATION", text, m.start(), m.end(), "consolidation")
        for m in _CONSOL_RE.finditer(text)
    ]


@lru_cache(maxsize=1)
def _hazard_res() -> list[tuple[str, re.Pattern]]:
    return [
        (t, re.compile(rf"(?<![\w-])(?:{p})(?![\w])", re.I)) for t, p in HAZARD_PATTERNS
    ]


def _hazard_spans(text: str) -> list[Span]:
    spans: list[Span] = []
    for t, rx in _hazard_res():
        for m in rx.finditer(text):
            sp = _span("HAZARD", text, m.start(), m.end(), "hazard", hazard_type=[t])
            if _negated(text, m.start()):
                continue
            if not any(_overlaps(sp, x) for x in spans):
                spans.append(sp)
    return spans


# ---------------------------------------------------------------------------
# All together
# ---------------------------------------------------------------------------


def suggest(text: str) -> Suggestions:
    """Rule suggestions for one description, sorted by position."""
    if not text:
        return Suggestions([], [])
    first_end = _sentence(text, 0, 0)[1]
    clasts = _clast_spans(text)
    parts = [p for p in _part_spans(text) if not any(_overlaps(p, c) for c in clasts)]
    spans: list[Span] = clasts + parts
    for sp in (
        _age_spans(text) + _deposition_spans(text) + _lithology_spans(text, first_end)
    ):
        # What's inside a clast span describes the source rocks, and a
        # lithology word inside a part's name is part of the name.
        if any(_overlaps(sp, c) for c in clasts):
            continue
        if sp.label == "LITHOLOGY" and any(_overlaps(sp, p) for p in parts):
            continue
        spans.append(sp)
    spans += _thickness_spans(text) + _consolidation_spans(text) + _hazard_spans(text)
    # The first lithology outside clast and part spans is the dominant one,
    # unless a role cue said otherwise.
    liths = [s for s in spans if s.label == "LITHOLOGY"]
    if liths and not any(s.choices.get("role") == ["dominant"] for s in liths):
        first = min(liths, key=lambda s: s.start)
        if first.start < first_end and "role" not in first.choices:
            first.choices["role"] = ["dominant"]
    spans = [s for s in spans if s.end > s.start]
    spans.sort(key=lambda s: (s.start, -s.end))

    return Suggestions(spans, relations(text, spans))


def relations(text: str, spans: list[Span]) -> list[tuple[int, int]]:
    """THICKNESS -> PART links among ``spans`` (sorted by position), as index pairs.

    A THICKNESS in parentheses right after a named part applies to that part:
    "the Lytle Sandstone, a white ... sandstone ... (approximately 11 m thick)".
    The model in the loop (:mod:`nlp.encoder`) links its own spans with this too.
    """
    out = []
    for i, sp in enumerate(spans):
        in_parens = text[: sp.start].rstrip().endswith("(")
        if sp.label != "THICKNESS" or not in_parens:
            continue
        ss, _ = _sentence(text, sp.start, sp.end)
        cands = [
            j
            for j, p in enumerate(spans)
            if p.label == "PART"
            and ss <= p.start < sp.start
            and sp.start - p.end < 160
            and not any(
                q.label == "THICKNESS" and p.end <= q.start < sp.start for q in spans
            )
        ]
        if cands:
            out.append((i, cands[-1]))
    return out
