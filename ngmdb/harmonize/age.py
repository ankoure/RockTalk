"""Parse free-text map-unit ages into a numeric interval (issue #12).

Every result is an interval in Ma: ``max_ma`` is the oldest bound and
``min_ma`` the youngest, plus the names of the intervals that set each bound.

Grammar, in short:

* interval names and aliases from ``vocab/geologic_time.csv`` (ICS 2023/09
  chart, legacy terms such as Tertiary, USGS Precambrian W/X/Y/Z and North
  American glacial stages such as Wisconsinan), case-insensitive;
* optional modifiers before a name: early/lower/earliest, middle/mid,
  late/upper/latest, chained with to/and/or/-/,  ("early to middle Miocene");
* any number of such terms joined by to/and/or/through/-/, ; the result is the
  envelope of every term ("late Pleistocene to Holocene", "Holocene, Historical");
* numeric ages with units (Ma, m.y., ka, ky, Ga, yr B.P.);
* a ``?`` anywhere marks the age as uncertain and lowers the confidence.

A modifier without its own chart entry ("late Quaternary") splits the parent
into thirds and lowers the confidence. ``pre-``/``post-`` open intervals are
not resolved.

The unit-code prefix (``Q*`` -> Quaternary, ``Kg`` -> Cretaceous, ``QTg`` ->
Tertiary to Quaternary) is a weak prior used only when the text gives nothing.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

VOCAB = Path(__file__).resolve().parent / "vocab" / "geologic_time.csv"

# Confidence levels (0-1).
CONF_EXACT = 0.9          # every term found in the chart
CONF_SPLIT = 0.75         # a modifier had to be computed by splitting the parent
CONF_NUMERIC = 0.9
UNCERTAIN_FACTOR = 0.8    # '?' in the text
NAME_FACTOR = 0.8         # age read from the unit name, not an age field
CONF_CODE_PRIOR = 0.3     # age from the unit-code prefix only
CONFLICT_FACTOR = 0.7     # text interval does not overlap the code prior


@dataclass(frozen=True)
class Interval:
    name: str
    max_ma: float   # older bound
    min_ma: float   # younger bound
    rank: str = ""
    status: str = "ics"


@dataclass
class AgeResult:
    max_ma: float
    min_ma: float
    max_name: str
    min_name: str
    confidence: float
    method: str = "rule"
    evidence: str = ""

    def overlaps(self, other_max: float, other_min: float) -> bool:
        return intervals_overlap(self.max_ma, self.min_ma, other_max, other_min)


def intervals_overlap(a_max: float, a_min: float, b_max: float, b_min: float) -> bool:
    """Overlap of positive length; a point age counts if it lies inside the
    other interval. Intervals that only share a boundary (Triassic and Early
    Jurassic at 201.4 Ma) do not overlap."""
    if a_max == a_min or b_max == b_min:
        return a_min <= b_max and b_min <= a_max
    return min(a_max, b_max) > max(a_min, b_min)


# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

_MOD_CANON = {
    "early": "early", "lower": "early", "earliest": "early",
    "middle": "middle", "mid": "middle",
    "late": "late", "upper": "late", "latest": "late",
}
_MOD_WORDS = "|".join(sorted(_MOD_CANON, key=len, reverse=True))


def _norm(s: str) -> str:
    """Lowercase, unify dashes, space out hyphens, canonical modifiers."""
    s = s.lower().replace("ř", "r").replace("í", "i")
    s = re.sub(r"[‐-―−]", "-", s)
    s = re.sub(r"\s*-\s*", " - ", s)
    s = re.sub(rf"\b({_MOD_WORDS})\b", lambda m: _MOD_CANON[m.group(1)], s)
    return re.sub(r"\s+", " ", s).strip()


@lru_cache(maxsize=1)
def lexicon() -> dict[str, Interval]:
    """Normalised name/alias -> Interval."""
    out: dict[str, Interval] = {}
    with open(VOCAB, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            iv = Interval(r["name"], float(r["max_ma"]), float(r["min_ma"]),
                          r["rank"], r["status"])
            for key in [r["name"], *filter(None, (r["aliases"] or "").split(";"))]:
                out.setdefault(_norm(key.strip()), iv)
    return out


@lru_cache(maxsize=1)
def _term_re() -> re.Pattern:
    # Bare interval names (without leading modifiers; those are captured
    # separately so "early to middle Miocene" works). Longest first.
    names = sorted({k for k in lexicon() if k.split(" ")[0] not in _MOD_CANON.values()},
                   key=len, reverse=True)
    alt = "|".join(re.escape(n) for n in names)
    mods = rf"(?:(?:early|middle|late)\s*(?:(?:to|and|or|through|-|/|,)\s*)?)*"
    return re.compile(rf"(?<![\w-])(?P<pre>pre - |post - )?(?P<mods>{mods})(?P<name>{alt})(?![\w])")


def lookup(name: str) -> Interval | None:
    return lexicon().get(_norm(name))


def _sub(iv: Interval, mod: str) -> tuple[Interval, bool]:
    """Early/middle/late part of ``iv``; second value is True if computed."""
    hit = lexicon().get(f"{mod} {_norm(iv.name)}")
    if hit:
        return hit, False
    span = (iv.max_ma - iv.min_ma) / 3
    i = {"early": 0, "middle": 1, "late": 2}[mod]
    hi = iv.max_ma - i * span
    return Interval(f"{mod.capitalize()} {iv.name}", round(hi, 6), round(hi - span, 6),
                    "computed", "computed"), True


# ---------------------------------------------------------------------------
# Numeric ages
# ---------------------------------------------------------------------------

_NUM = r"\d[\d,]*(?:\.\d+)?"
_UNIT = (r"(?P<unit>ga|ma|m\.?\s?y\.?(?:r\.?)?|myr|ka|k\.?\s?y\.?(?:r\.?)?|kyr|"
         r"(?:14c\s+|radiocarbon\s+|cal(?:ibrated)?\s+)?(?:yr|years?|yrs)\s*(?:b\.?\s?p\.?|ago|old)?)")
_NUM_RE = re.compile(rf"(?<![\w.])(?P<a>{_NUM})(?:\s*(?:-|to|and)\s*(?P<b>{_NUM}))?\s*{_UNIT}(?![a-z])",
                     re.I)
_UNIT_MA = {"g": 1000.0, "m": 1.0, "k": 0.001, "y": 1e-6}


def _unit_scale(unit: str) -> float:
    u = re.sub(r"^(?:14c|radiocarbon|calibrated|cal)\s+", "", unit.lower().strip())
    return _UNIT_MA.get(u[:1], 1.0)


def _numeric(text: str) -> list[float]:
    vals = []
    for m in _NUM_RE.finditer(text):
        scale = _unit_scale(m.group("unit"))
        for g in ("a", "b"):
            if m.group(g):
                vals.append(float(m.group(g).replace(",", "")) * scale)
    return vals


# ---------------------------------------------------------------------------
# Text parser
# ---------------------------------------------------------------------------

def parse_age(text: str | None) -> AgeResult | None:
    """Parse an age expression; None if nothing recognisable is in it."""
    if not text or not text.strip():
        return None
    uncertain = "?" in text
    s = _norm(text.replace("?", " "))

    terms: list[Interval] = []
    computed = False
    for m in _term_re().finditer(s):
        base = lexicon()[m.group("name")]
        if m.group("pre"):
            whole = lexicon().get(m.group("pre") + m.group("name"))  # 'pre - illinoian'
            if whole is None:
                continue  # open-ended pre-/post- interval: not resolved
            base = whole
        mods = re.findall(r"early|middle|late", m.group("mods"))
        if not mods:
            terms.append(base)
            continue
        for mod in mods:
            iv, comp = _sub(base, mod)
            terms.append(iv)
            computed |= comp

    nums = _numeric(text)
    if not terms and not nums:
        return None

    if terms:
        # Ties go to the narrower interval: "Holocene, Historical" ends in Historical.
        oldest = max(terms, key=lambda t: (t.max_ma, t.min_ma - t.max_ma))
        youngest = min(terms, key=lambda t: (t.min_ma, t.max_ma - t.min_ma))
        max_ma, min_ma = oldest.max_ma, youngest.min_ma
        max_name, min_name = oldest.name, youngest.name
        conf = CONF_SPLIT if computed else CONF_EXACT
    else:
        max_ma, min_ma = max(nums), min(nums)
        max_name = min_name = ""
        conf = CONF_NUMERIC
    if terms and nums:
        # Numeric ages narrow nothing here; they only widen the envelope.
        if max(nums) > max_ma:
            max_ma, max_name = max(nums), ""
        if min(nums) < min_ma:
            min_ma, min_name = min(nums), ""
    if uncertain:
        conf *= UNCERTAIN_FACTOR
    return AgeResult(max_ma=max_ma, min_ma=min_ma, max_name=max_name, min_name=min_name,
                     confidence=round(conf, 3), evidence=text.strip())


# ---------------------------------------------------------------------------
# Unit-code prior
# ---------------------------------------------------------------------------

# Leading period/era symbols of USGS-style unit codes. Longest first so 'TR'
# beats 'T' and 'Pz' beats 'P'.
_CODE_SYMBOLS: tuple[tuple[str, str], ...] = (
    ("pC", "Precambrian"), ("p-C", "Precambrian"), ("PC", "Precambrian"),
    ("Cz", "Cenozoic"), ("Mz", "Mesozoic"), ("Pz", "Paleozoic"),
    # 'Tr' is left out: Triassic in UT/AZ ('Trc' Chinle) but often
    # "Tertiary rhyolite" elsewhere, so it falls through to T = Tertiary.
    ("TR", "Triassic"), ("Pg", "Paleogene"), ("Ng", "Neogene"),
    ("IP", "Pennsylvanian"), ("PP", "Pennsylvanian"),
    ("Q", "Quaternary"), ("T", "Tertiary"), ("N", "Neogene"), ("K", "Cretaceous"),
    ("J", "Jurassic"), ("P", "Permian"), ("M", "Mississippian"), ("D", "Devonian"),
    ("S", "Silurian"), ("O", "Ordovician"), ("C", "Cambrian"),
    ("Z", "Neoproterozoic"), ("Y", "Mesoproterozoic"), ("X", "Paleoproterozoic"),
    ("W", "Archean"),
)


def code_prior(code: str | None) -> AgeResult | None:
    """Weak age prior from the leading symbols of a unit code ('QTg', 'Kgr').

    The symbol run must be followed by a lowercase letter, digit, '?' or the
    end of the code, so 'QTg' -> Tertiary-Quaternary but 'QUAT' and 'af'
    give nothing.
    """
    if not code:
        return None
    s = code.strip()
    found: list[Interval] = []
    i = 0
    while i < len(s):
        for sym, name in _CODE_SYMBOLS:
            if s.startswith(sym, i):
                found.append(lookup(name))
                i += len(sym)
                break
        else:
            break
    if not found or len(found) > 3:
        return None
    if i < len(s) and not (s[i].islower() or s[i].isdigit() or s[i] in "?_-'"):
        return None
    oldest = max(found, key=lambda t: t.max_ma)
    youngest = min(found, key=lambda t: t.min_ma)
    return AgeResult(oldest.max_ma, youngest.min_ma, oldest.name, youngest.name,
                     CONF_CODE_PRIOR, method="rule", evidence=f"unit code {s!r}")


# ---------------------------------------------------------------------------
# Per-unit entry point
# ---------------------------------------------------------------------------

def harmonize_age(age_text: str | None, name: str | None = None,
                  unit_code: str | None = None) -> AgeResult | None:
    """Best age for a unit: age field, else unit name, else unit-code prior."""
    res = parse_age(age_text)
    if res is None and name:
        res = parse_age(name)
        if res is not None:
            res.confidence = round(res.confidence * NAME_FACTOR, 3)
            res.evidence = f"name: {res.evidence}"
    prior = code_prior(unit_code)
    if res is None:
        return prior
    if prior is not None and not res.overlaps(prior.max_ma, prior.min_ma):
        res.confidence = round(res.confidence * CONFLICT_FACTOR, 3)
        res.evidence += f" (conflicts with {prior.evidence} -> {prior.max_name})"
    return res
