"""Schema-v1 records: from a record to what RockTalk stores and serves (#236).

A record is one description's structured reading: its age, thickness,
deposition, lithology, clasts, consolidation, hazards and named parts, each
value with the words it came from. Hand labels (#243) and models (#239) both
produce them. #241 owns the format; until it's frozen, this module reads the
draft below, and it's the one place to change when the format does.

Draft schema v1. Every list item quotes the text (``quote``) and may give
its character offsets (``start``, ``end``):

* ``geomaterial``: the dominant GeMS GeoMaterial term (document level).
* ``age``: ``certainty`` (stated / queried / inferred), ``method``.
* ``thickness``: ``kind`` (total, typical, local, exposed, maximum) and
  ``part``, the quote of the named part it applies to, if it isn't the
  whole unit's. The numbers come from the quote, by code, not from the
  model.
* ``deposition``: ``environment`` (a list, from the environment
  vocabulary), ``basis`` (stated / inferred).
* ``lithology``: ``role`` (dominant, subordinate, ...), ``geomaterial``.
* ``clast``, ``consolidation``, ``part``: the quote.
* ``hazard``: ``type`` (flooding, collapse, ...).
* ``flags``, ``note``.

:func:`summarise` checks each value against the text it was made from, and
keeps only the ones that pass (``verified``):

* its quote occurs in the text, after case, whitespace, dashes and
  line-break hyphens are normalised;
* its vocabulary terms exist: GeoMaterial terms in
  ``vocab/geomaterial_dict.csv``, environments and hazard types in the lists
  the labelling config uses (:mod:`nlp.rules`);
* an age or a thickness can be read from its quote (``harmonize.age`` gives
  ages in Ma; :func:`parse_thickness` gives metres);
* the dominant GeoMaterial needs a lithology quote that passed.

The :class:`Summary` it returns is what the API serves (it becomes
``map_unit_extraction.summary``) and what write-back reads: each value with
its quote and the sentence around it.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field
from typing import Any

from harmonize.age import parse_age
from harmonize.geomaterial import Term, classify_text, find_term
from nlp import ls_export as X
from nlp import rules as R

SCHEME_VERSION = "1"

ENVIRONMENTS = frozenset(e for e, _ in R.ENVIRONMENTS)
HAZARD_TYPES = frozenset(R.HAZARD_TYPES)
SENTENCE_MAX = 400  # characters of context served around a quote

FIELDS = (
    "age",
    "thickness",
    "deposition",
    "lithology",
    "clast",
    "consolidation",
    "hazard",
    "part",
)


# ---------------------------------------------------------------------------
# Finding a quote in the text
# ---------------------------------------------------------------------------

_DASHES = dict.fromkeys(map(ord, "‐‑‒–—−"), "-")
_QUOTES = {ord("‘"): "'", ord("’"): "'", ord("“"): '"', ord("”"): '"'}


def _normalised(s: str) -> tuple[str, list[int]]:
    """``s`` case-folded, with runs of whitespace as one space, every dash
    as '-', and a hyphen and the whitespace after it dropped ("aggra-
    dation", "fine-grained" and "fine- grained" all lose theirs), so that a
    quote matches the text however either was wrapped. Also, for each
    character kept, its index in ``s``."""
    out: list[str] = []
    where: list[int] = []
    i, n = 0, len(s)
    while i < n:
        c = s[i].translate(_DASHES).translate(_QUOTES)
        if c == "-":
            i += 1
            while i < n and s[i].isspace():
                i += 1
            continue
        if c.isspace():
            j = i
            while j < n and s[j].isspace():
                j += 1
            if out and out[-1] != " " and j < n:
                out.append(" ")
                where.append(i)
            i = j
            continue
        for ch in c.casefold():
            out.append(ch)
            where.append(i)
        i += 1
    return "".join(out), where


def locate(
    quote: str, text: str, start: int | None = None, end: int | None = None
) -> tuple[int, int] | None:
    """Where ``quote`` is in ``text``, as (start, end) offsets of ``text``,
    or None. Given offsets are used when they hold the quote exactly;
    otherwise the first normalised match counts."""
    if not quote or not quote.strip() or not text:
        return None
    if (
        isinstance(start, int)
        and isinstance(end, int)
        and 0 <= start < end <= len(text)
        and text[start:end] == quote
    ):
        return start, end
    nt, where = _normalised(text)
    nq, _ = _normalised(quote.strip())
    if not nq:
        return None
    i = nt.find(nq)
    if i < 0:
        return None
    return where[i], where[i + len(nq) - 1] + 1


_SENT_END = re.compile(r";(?=\s)|[.!?](?=\s+[\"'(]?[A-Z0-9])|\n\s*\n")
# Abbreviations whose period doesn't end a sentence.
_ABBREV = re.compile(
    r"(?:\b(?:ca|approx|cf|e\.g|i\.e|Fm|Mbr|Gp|Mtn|Mt|St|no|Fig|fig|pl|vs|et al"
    r"|U\.S|B\.P|[A-Z])\.)$"
)


def sentence(text: str, s: int, e: int) -> str:
    """The sentence (or clause, at ';') of ``text`` around offsets s:e,
    cut to SENTENCE_MAX characters around them."""
    bounds = [
        m.end() for m in _SENT_END.finditer(text) if not _ABBREV.search(text[: m.end()])
    ]
    k = bisect.bisect_right(bounds, s)
    a = bounds[k - 1] if k else 0
    b = next((x for x in bounds[k:] if x >= e), len(text))
    a = max(a, s - SENTENCE_MAX // 2)
    b = min(b, e + SENTENCE_MAX // 2)
    out = re.sub(r"\s+", " ", text[a:b]).strip()
    return ("… " if a > 0 and text[a - 1] not in ".!?;\n " else "") + out


# ---------------------------------------------------------------------------
# Thickness in metres
# ---------------------------------------------------------------------------

_M_PER = {
    "m": 1.0,
    "meter": 1.0,
    "metre": 1.0,
    "ft": 0.3048,
    "feet": 0.3048,
    "foot": 0.3048,
    "cm": 0.01,
    "centimeter": 0.01,
    "centimetre": 0.01,
    "km": 1000.0,
    "kilometer": 1000.0,
    "kilometre": 1000.0,
    "mm": 0.001,
    "in": 0.0254,
    "inch": 0.0254,
    "inches": 0.0254,
}
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+"
_UNIT = R.LEN_UNIT + "(?![a-z])"
# A number starts at its first digit: "10,5 m" is not read as 5 m. The
# second number of a range may carry its own "about" ("0 to about 180 m").
_LENGTH = re.compile(
    rf"(?<!\d)(?<!\d[.,])(?P<a>{_NUM})\s*(?P<ua>{_UNIT})?"
    rf"(?:\s*(?:-\s*to|-|to|and|or)\s*(?:(?:{R.cue_pattern('approx')})\s*)?"
    rf"(?P<b>{_NUM}))?{R.LEN_GAP}(?P<u>{_UNIT})",
    re.I,
)
# A cue just before the length, the first that matches: "no more than"
# before "more than".
_CUE_BEFORE = tuple(
    (cue, re.compile(rf"(?:^|\W)(?:{R.cue_pattern(cue)})\s*$", re.I))
    for cue, _ in R.LEN_CUES
)
# ... or just after it: "5 m or more".
_CUE_AFTER = (
    ("min", re.compile(r"\s*(?:or more|\+|plus)(?!\w)", re.I)),
    ("max", re.compile(r"\s*or less(?!\w)", re.I)),
)


@dataclass(frozen=True)
class Length:
    """The first length in a quote, as written: metres, not rounded."""

    lo: float
    hi: float  # lo again, unless it's a range
    ranged: bool
    cue: str | None  # max | min | average | approx (rules.LEN_CUES)
    unit: str  # the unit as written, lower-cased: "ft"


@dataclass(frozen=True)
class Thickness:
    min_m: float | None
    max_m: float | None
    qualifier: str  # range | about | at_most | at_least | exact


def _metres(num: str, unit: str) -> float:
    u = unit.lower().rstrip(".")
    u = u[:-1] if u.endswith("s") and u[:-1] in _M_PER else u
    return float(num.replace(",", "")) * _M_PER[u]


def read_length(quote: str | None) -> Length | None:
    """The first number, or range, in ``quote`` that has a unit, with the cue
    beside it. A conversion in brackets after it ("30 ft (9 m)") isn't read.
    A cue after the length ("or more") counts when none comes before a
    single value. None when no number has a unit.

    Every reader of a thickness in metres starts here: :func:`parse_thickness`
    for a record, ``nlp.build_dataset.parse_thickness`` for a dataset row."""
    if not quote:
        return None
    m = _LENGTH.search(quote.translate(_DASHES))
    if m is None:
        return None
    unit = m.group("u")
    a = _metres(m.group("a"), m.group("ua") or unit)
    b = _metres(m.group("b"), unit) if m.group("b") else a
    before, after = quote[: m.start()], quote[m.end() :]
    cue = next((c for c, rx in _CUE_BEFORE if rx.search(before)), None)
    ranged = m.group("b") is not None
    if cue is None and not ranged:
        cue = next((c for c, rx in _CUE_AFTER if rx.match(after)), None)
    return Length(min(a, b), max(a, b), ranged, cue, unit.lower().rstrip("."))


def parse_thickness(quote: str | None) -> Thickness | None:
    """The first length in a thickness statement, in metres. "ranges from
    53 to 70 m" -> 53-70; "as much as 5 m" -> at most 5; "at least 30 ft"
    -> at least 9.144. A parenthetical conversion after it ("30 ft (9 m)")
    is ignored. None when there's no length with a unit."""
    n = read_length(quote)
    if n is None:
        return None
    lo, hi = round(n.lo, 3), round(n.hi, 3)
    if n.cue == "max":
        return Thickness(None, hi, "at_most")
    if n.ranged:
        return Thickness(lo, hi, "range")
    if n.cue == "min":
        return Thickness(lo, None, "at_least")
    return Thickness(lo, hi, "about" if n.cue else "exact")


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def _round_ma(v: float | None) -> float | None:
    return None if v is None else round(v, 6)


@dataclass
class Summary:
    """The values of a record that passed the checks, as the API serves
    them. ``dropped`` lists the ones that didn't, and why."""

    geomaterial: dict | None = None
    age: dict | None = None
    thickness: dict | None = None
    deposition: list[dict] = field(default_factory=list)
    hazards: list[dict] = field(default_factory=list)
    kept: int = 0
    dropped: list[dict] = field(default_factory=list)

    @property
    def environments(self) -> list[str]:
        return sorted({e for d in self.deposition for e in d["environments"]})

    @property
    def hazard_types(self) -> list[str]:
        return sorted({h["type"] for h in self.hazards})

    @property
    def thickness_min_m(self) -> float | None:
        return self.thickness["min_m"] if self.thickness else None

    @property
    def thickness_max_m(self) -> float | None:
        return self.thickness["max_m"] if self.thickness else None

    @property
    def term(self) -> Term | None:
        return find_term(self.geomaterial["term"]) if self.geomaterial else None

    def as_json(self) -> dict[str, Any]:
        return {
            "geomaterial": self.geomaterial,
            "age": self.age,
            "thickness": self.thickness,
            "deposition": self.deposition,
            "hazards": self.hazards,
        }


def _items(record: dict, key: str) -> list[dict]:
    v = record.get(key)
    if isinstance(v, dict):
        v = [v]
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _choice(item: dict, key: str) -> str | None:
    v = item.get(key)
    if isinstance(v, list):
        v = v[0] if v else None
    return v if isinstance(v, str) and v else None


def _choices(item: dict, key: str) -> list[str]:
    v = item.get(key)
    if isinstance(v, str):
        v = [v]
    return [x for x in v if isinstance(x, str) and x] if isinstance(v, list) else []


def summarise(record: dict, text: str) -> Summary:
    """Check a record against the text it was read from (``text``: the
    description, as the labeller or the model saw it) and keep what passes."""
    out = Summary()

    def grounded(fld: str, item: dict) -> tuple[int, int] | None:
        q = item.get("quote")
        at = (
            locate(q, text, item.get("start"), item.get("end"))
            if isinstance(q, str)
            else None
        )
        if at is None:
            out.dropped.append({"field": fld, "quote": q, "why": "quote not in text"})
        return at

    def quoted(at: tuple[int, int]) -> dict:
        return {"quote": text[at[0] : at[1]], "sentence": sentence(text, *at)}

    # Lithology first: the dominant GeoMaterial needs one of these.
    liths = []
    for it in _items(record, "lithology"):
        at = grounded("lithology", it)
        if at is not None:
            out.kept += 1
            liths.append((it, at))

    term_name = record.get("geomaterial")
    if isinstance(term_name, dict):
        term_name = term_name.get("term")
    if not term_name:  # the dominant part's term
        term_name = next(
            (
                _choice(it, "geomaterial")
                for it, _ in liths
                if _choice(it, "role") == "dominant" and _choice(it, "geomaterial")
            ),
            None,
        )
    if term_name:
        t = find_term(term_name)
        if t is None:
            out.dropped.append(
                {
                    "field": "geomaterial",
                    "quote": term_name,
                    "why": "not a GeoMaterial term",
                }
            )
        elif not liths:
            out.dropped.append(
                {
                    "field": "geomaterial",
                    "quote": term_name,
                    "why": "no lithology quote in the text",
                }
            )
        else:
            it, at = next(
                ((i, a) for i, a in liths if _choice(i, "role") == "dominant"), liths[0]
            )
            out.geomaterial = {"term": t.name, "hkey": t.hkey, **quoted(at)}
            out.kept += 1

    ages = []
    for it in _items(record, "age"):
        at = grounded("age", it)
        if at is None:
            continue
        res = parse_age(text[at[0] : at[1]])
        if res is None:
            out.dropped.append(
                {
                    "field": "age",
                    "quote": text[at[0] : at[1]],
                    "why": "no age read from the quote",
                }
            )
            continue
        out.kept += 1
        ages.append(
            (
                res,
                {
                    **quoted(at),
                    "certainty": _choice(it, "certainty"),
                    "method": _choice(it, "method"),
                    "max_ma": _round_ma(res.max_ma),
                    "min_ma": _round_ma(res.min_ma),
                },
            )
        )
    if ages:
        # Every age the unit is given, together: the oldest bound of any and
        # the youngest of any. Never more precise than what's stated.
        old = max(ages, key=lambda a: a[0].max_ma)[0]
        young = min(ages, key=lambda a: a[0].min_ma)[0]
        out.age = {
            "max_ma": _round_ma(old.max_ma),
            "min_ma": _round_ma(young.min_ma),
            "max_name": old.max_name or None,
            "min_name": young.min_name or None,
            "values": [v for _, v in ages],
        }

    thick = []
    for it in _items(record, "thickness"):
        at = grounded("thickness", it)
        if at is None:
            continue
        th = parse_thickness(text[at[0] : at[1]])
        if th is None:
            out.dropped.append(
                {
                    "field": "thickness",
                    "quote": text[at[0] : at[1]],
                    "why": "no length read from the quote",
                }
            )
            continue
        out.kept += 1
        part = (
            it.get("part")
            if isinstance(it.get("part"), str) and it.get("part")
            else None
        )
        thick.append(
            {
                **quoted(at),
                "kind": _choice(it, "kind"),
                "part": part,
                "min_m": th.min_m,
                "max_m": th.max_m,
                "qualifier": th.qualifier,
            }
        )
    whole = [v for v in thick if v["part"] is None]
    if thick:
        lows = [v["min_m"] for v in whole if v["min_m"] is not None]
        highs = [v["max_m"] for v in whole if v["max_m"] is not None]
        out.thickness = {
            "min_m": min(lows) if lows else None,
            "max_m": max(highs) if highs else None,
            "values": thick,
        }
        if (
            out.thickness["min_m"] is not None
            and out.thickness["max_m"] is not None
            and out.thickness["min_m"] > out.thickness["max_m"]
        ):
            # "at least 30 m" with "as much as 20 m": the statements disagree.
            out.thickness["min_m"] = None

    for it in _items(record, "deposition"):
        at = grounded("deposition", it)
        if at is None:
            continue
        envs = _choices(it, "environment")
        good = sorted({e for e in envs if e in ENVIRONMENTS})
        if not good:
            out.dropped.append(
                {
                    "field": "deposition",
                    "quote": text[at[0] : at[1]],
                    "why": f"no environment in the vocabulary: {envs}",
                }
            )
            continue
        out.kept += 1
        out.deposition.append(
            {**quoted(at), "environments": good, "basis": _choice(it, "basis")}
        )

    for it in _items(record, "hazard"):
        at = grounded("hazard", it)
        if at is None:
            continue
        t = _choice(it, "type")
        if t not in HAZARD_TYPES:
            out.dropped.append(
                {
                    "field": "hazard",
                    "quote": text[at[0] : at[1]],
                    "why": f"not a hazard type: {t!r}",
                }
            )
            continue
        out.kept += 1
        out.hazards.append({**quoted(at), "type": t})

    for fld in ("clast", "consolidation", "part"):
        for it in _items(record, fld):
            if grounded(fld, it) is not None:
                out.kept += 1
    return out


# ---------------------------------------------------------------------------
# Label Studio results as a record
# ---------------------------------------------------------------------------

# Label Studio control name (nlp.labelstudio) -> the record's key, per label.
_LS_CHOICES = {
    "age_certainty": "certainty",
    "age_method": "method",
    "thickness_kind": "kind",
    "environment": "environment",
    "basis": "basis",
    "role": "role",
    "hazard_type": "type",
}
_LIST_CHOICES = {"environment"}


def record_from_ls(text: str, result: list[dict]) -> dict:
    """A draft schema-v1 record from a Label Studio annotation's or
    prediction's ``result`` items (nlp.labelstudio's config): the rules'
    pre-annotations, the encoder's predictions (#239) and, until #241's
    ls_to_record.py, hand labels.

    Spans become list items with their quote, offsets and per-span choices,
    and a region's ``score`` when it has one. A THICKNESS -> PART relation
    names the part. Each LITHOLOGY span gets the GeoMaterial term the
    keyword rules give its own words, so the clasts or a part's name can't
    decide it. The document-level GeoMaterial is the taxonomy choice, else
    the dominant span's term."""
    rec: dict[str, Any] = {"scheme_version": SCHEME_VERSION, **{f: [] for f in FIELDS}}
    labels = X.fold_result(result)
    items: dict[str, dict] = {}
    field_of: dict[str, str] = {}
    for r in labels.regions:
        fld = r.label.lower()
        if fld not in FIELDS:
            continue
        item = {
            "quote": r.text or text[r.start or 0 : r.end or 0],
            "start": r.start,
            "end": r.end,
        }
        if isinstance(r.score, (int, float)):
            item["score"] = float(r.score)
        for name, values in r.choices.items():
            if key := _LS_CHOICES.get(name):
                item[key] = (
                    list(values)
                    if name in _LIST_CHOICES
                    else (values[0] if values else None)
                )
        items[r.id], field_of[r.id] = item, fld
        rec[fld].append(item)
    for a, b in labels.relations:
        if field_of.get(a) == "thickness" and field_of.get(b) == "part":
            items[a]["part"] = items[b]["quote"]
    geomaterial = labels.geomaterial[-1] if labels.geomaterial else None
    flags, note = list(labels.flags), labels.note
    for item in rec["lithology"]:
        hit = classify_text(item["quote"])
        item["geomaterial"] = hit[0].name if hit else None
    if geomaterial is None:
        geomaterial = next(
            (
                x["geomaterial"]
                for x in rec["lithology"]
                if x.get("role") == "dominant" and x.get("geomaterial")
            ),
            None,
        )
    rec["geomaterial"], rec["flags"], rec["note"] = geomaterial, flags, note
    return rec


def record_from_rules(text: str) -> dict:
    """The rule pre-annotator's suggestions (nlp.rules) as a record: the
    floor baseline, ``rules.VERSION`` (#239)."""
    from nlp.labelstudio import prediction

    return record_from_ls(text, prediction(R.suggest(text), R.VERSION)["result"])


def score_of(summary: Summary, record: dict) -> float | None:
    """The model's own confidence in the dominant GeoMaterial: the score of
    the LITHOLOGY span it was read from, when the model gives one."""
    if summary.geomaterial is None:
        return None
    for it in _items(record, "lithology"):
        if it.get("quote") == summary.geomaterial["quote"] and isinstance(
            it.get("score"), (int, float)
        ):
            return max(0.0, min(1.0, float(it["score"])))
    return None
