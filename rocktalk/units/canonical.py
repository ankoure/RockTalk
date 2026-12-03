"""Pick one canonical description per text variant of a unit group (#221).

A unit group (#220, ``unit_group`` / ``unit_group_member``) joins one map
unit's occurrences, ``(dataset_id, unit_code_norm)``, across neighboring
sheets. Members whose texts are the same or nearly the same share a
``text_variant``. This module picks, for each variant, the copy that
stands for it. The pick is always an existing ``map_unit`` row, never new
text. In order:

1. a reviewer's choice (``unit_canonical_choice``);
2. source tier (:func:`source_tier`, from ``map_unit_source_rank``):
   structured tables (GeMS DMU, lookup tables, attributes, FGDC domains)
   beat PDF text, which beats OCR;
3. text quality (:func:`assess`): the share of junk words (words that
   PDF extraction ran together, OCR misreads), defects such as broken
   hyphenation or a lost character, a start or end cut mid-sentence, and
   length against the longest copy;
4. the medoid: the copy most similar to the others;
5. the newest publication.

Whatever is still tied after that is the same text, or near enough. The
lowest dataset id wins, so reruns pick the same copy.

A ``same_unit`` group has several variants. Each sheet keeps its own text,
and one variant's canonical row labels the group (:func:`pick_label`).

No DB here. ``canonical_units.py`` loads the rows and writes the picks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

METHOD_VERSION = "canonical-v1"

# How close two scores must be to count as a tie and fall through to the next
# criterion. Copies of one text score almost alike, and a difference this
# small isn't worth overriding the medoid for.
QUALITY_TIE = 0.01
MEDOID_TIE = 0.001

# Quality weights. A copy loses up to 2 x its junk share. It loses 0.03 per
# defect (capped at 10), 0.15 for each end cut mid-sentence, and 0.25 x the
# share of the longest copy's length it lacks.
JUNK_WEIGHT = 2.0
DEFECT_WEIGHT = 0.03
MAX_DEFECTS = 10
TRUNCATED_WEIGHT = 0.15
COMPLETENESS_WEIGHT = 0.25

REASONS = (
    "manual",
    "source_rank",
    "text_quality",
    "medoid",
    "newest",
    "tie",
    "only_copy",
)
LABEL_REASONS = (
    "only_variant",
    "source_rank",
    "members",
    "text_quality",
    "newest",
    "anchor",
)

_WORD = re.compile(r"[A-Za-z]+")
_SOFT_HYPHEN = "\N{SOFT HYPHEN}"
# "sand- stone": a line-break hyphen left in. Not "fine- to medium-grained".
_HYPHEN_SPACE = re.compile(r"[A-Za-z]-\s+(?!(?:to|and|or|nor|through|thru)\b)[a-z]")
_HYPHENATED = re.compile(r"\b([A-Za-z]+)-([A-Za-z]+)\b")
# "...along the Yampa River and. Loess is...": a sentence cut short.
_DANGLING = re.compile(r"\b(?:and|or|of|the|to|with|by|from|for)\.(?=\s|$)", re.I)
_SPACED_PUNCT = re.compile(r"\(\s|\s[,;:)]|\s\.(?=\s|$)")
# Characters OCR and PDF extraction leave behind: the replacement character,
# boxes, guillemets ("plagioclase «5 mm)"), braces ("stream S} and"), pipes,
# negation signs, private-use glyphs, control characters.
_BAD_CHARS = re.compile(
    "[\N{REPLACEMENT CHARACTER}\N{BLACK SQUARE}\N{WHITE SQUARE}\xab\xbb{}|\xac\x00-\x08"
    f"{chr(0xE000)}-{chr(0xF8FF)}]"
)
# UTF-8 read as Latin-1 or cp1252: "mÃ©lange", "â€™".
_MOJIBAKE = re.compile("\xc3[\x80-\xbf]|\xe2\N{EURO SIGN}|\xc2[\xa0-\xbf]")
# A digit misread as a letter: "45 m (i50 ft)", "l5 m", "1O0".
_OCR_DIGIT = re.compile(
    r"(?<![A-Za-z])[iIlO]\d+(?![A-Za-z])|(?<![A-Za-z])\d+[lIO]\d*(?![A-Za-z])"
)
# A character the text lost on the way: "0.640 ? 0.004 Ma" for a plus-minus,
# "(< m thick)" for "(<1 m thick)".
_LOST_CHAR = re.compile(r"\d\s?\?\s?\d|(?<![\w.])[<>]\s?(?:m|cm|mm|km|ft|in|percent)\b")
_LETTER_RUN = re.compile(r"(?:\b[A-Za-z]\s){3,}[A-Za-z]\b")  # "c o m m o n l y"
# "the the"; "alluvial valleys.\nvalleys." (a line repeated).
_DOUBLED = re.compile(r"\b([A-Za-z]{2,})\s+\1\b|\b([A-Za-z]{4,})[.;:]\s+\2\b", re.I)
# A heading's name or age left at the start: "Lower limestone member – Medium-",
# "(lower Pleistocene) – Dark-gray", "Younger alluvial-fan deposits--Poorly",
# "Fine sand (fs) and very fine sand vfs): Fine and".
_NAME_PREFIX = re.compile(
    "^\\s*(?:\\([^)]{1,60}\\)\\s*)?(?:[A-Z][^.;\\n]{0,80}?)?\\s*"
    "(?:--|\N{EM DASH}|\N{EN DASH}|\N{MINUS SIGN}|\\)?:)\\s*\\S"
)
# Ends mid-sentence: on a comma, a dash or an opening bracket, or on a word
# that can't end one.
_TRUNCATED = re.compile(
    "(?:[,;:(\\-\N{EN DASH}\N{EM DASH}]|\\b(?:and|or|of|the|to|with|by|from|for|in|a|an|while|which|"
    "that|is|are|as|at|its|their))\\s*$",
    re.I,
)
# A capitalized word this short is taken for a proper noun (a place, a
# formation, an author) and not scored: the lexicon can't know every one.
# Longer ones are words run together ("Youngeralluvialfandeposits").
PROPER_NOUN_MAX = 15
# An all-caps word this short is an acronym or a code (NRCS, SSURGO, QTs is
# caught as a proper noun). URLs aren't scored either.
ACRONYM_MAX = 6
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_TRGM_WORD = re.compile(r"[^\W_]+")


# ---------------------------------------------------------------------------
# Text similarity (pg_trgm's)
# ---------------------------------------------------------------------------


def normalize(text: str | None, limit: int = 2000) -> str:
    """The text #219 and #220 compare: the first ``limit`` characters,
    lowercased, whitespace collapsed."""
    return " ".join((text or "")[:limit].lower().split())


def trigrams(text: str) -> frozenset[str]:
    """pg_trgm's trigrams: each alphanumeric word, lowercased, padded with two
    spaces in front and one behind."""
    out: set[str] = set()
    for w in _TRGM_WORD.findall(text.lower()):
        p = f"  {w} "
        out.update(p[i : i + 3] for i in range(len(p) - 2))
    return frozenset(out)


def similarity(a: frozenset[str], b: frozenset[str]) -> float:
    """pg_trgm ``similarity()`` on two trigram sets."""
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


# ---------------------------------------------------------------------------
# Text quality
# ---------------------------------------------------------------------------


@dataclass
class Quality:
    score: float
    junk: float  # share of letters in words not in the lexicon
    defects: dict[str, int]  # kind -> count
    cut_start: bool  # starts mid-sentence
    cut_end: bool  # ends mid-sentence
    completeness: float  # length / the longest copy's length

    def summary(self) -> str:
        bits = [f"{self.score:.3f}"]
        if self.junk >= 0.005:
            bits.append(f"junk {self.junk:.0%}")
        bits += [f"{k} {n}" for k, n in sorted(self.defects.items()) if n]
        if self.cut_start:
            bits.append("cut start")
        if self.cut_end:
            bits.append("cut end")
        if self.completeness < 0.995:
            bits.append(f"length {self.completeness:.0%}")
        return ", ".join(bits)


def junk_share(text: str, lexicon: frozenset[str]) -> float:
    """Share of the letters in words of 2+ letters that aren't in ``lexicon``.
    Capitalized words up to :data:`PROPER_NOUN_MAX` letters, all-caps words
    up to :data:`ACRONYM_MAX` and URLs don't count.

    Long run-together words ("andbouldergraveldepositedbystreams") weigh
    by their length. An empty lexicon makes every copy score 0, so the
    criterion falls through.
    """
    if not lexicon:
        return 0.0
    total = junk = 0
    for w in _WORD.findall(_URL.sub(" ", text)):
        if (
            len(w) < 2
            or (w[0].isupper() and w[1:].islower() and len(w) <= PROPER_NOUN_MAX)
            or (w.isupper() and len(w) <= ACRONYM_MAX)
        ):
            continue
        total += len(w)
        if w.lower() not in lexicon:
            junk += len(w)
    return junk / total if total else 0.0


def defects(text: str, lexicon: frozenset[str]) -> dict[str, int]:
    out = {
        "soft_hyphen": text.count(_SOFT_HYPHEN),
        "broken_hyphen": len(_HYPHEN_SPACE.findall(text)),
        "dangling": len(_DANGLING.findall(text)),
        "spaced_punct": len(_SPACED_PUNCT.findall(text)),
        "bad_chars": len(_BAD_CHARS.findall(text)),
        "mojibake": len(_MOJIBAKE.findall(text)),
        "ocr_digit": len(_OCR_DIGIT.findall(text)),
        "lost_char": len(_LOST_CHAR.findall(text)),
        "unbalanced": unbalanced_brackets(text),
        "letter_run": len(_LETTER_RUN.findall(text)),
        "doubled_word": len(_DOUBLED.findall(text)),
        "name_prefix": 1 if _NAME_PREFIX.match(text) else 0,
    }
    if lexicon:  # "heteroge-neous": neither half is a word, the whole is
        out["broken_hyphen"] += sum(
            1
            for a, b in _HYPHENATED.findall(text)
            if a.lower() not in lexicon
            and b.lower() not in lexicon
            and (a + b).lower() in lexicon
        )
    return out


def unbalanced_brackets(text: str) -> int:
    """Closing brackets with no opening one, plus opening ones never closed:
    "very fine sand vfs):" counts 1."""
    n = 0
    for o, c in ("()", "[]"):
        depth = 0
        for ch in text:
            if ch == o:
                depth += 1
            elif ch == c:
                if depth:
                    depth -= 1
                else:
                    n += 1
        n += depth
    return n


def is_cut_end(text: str) -> bool:
    """Ends mid-sentence: "...bar and swale topography, while"."""
    return bool(_TRUNCATED.search(text.rstrip()))


def is_cut_start(text: str) -> bool:
    """Starts mid-sentence, i.e. lowercase: "calcareous loam, silt loam, and
    sandy loam, Nonsorted" where the other copy has "Yellowish-brown, ...
    very calcareous loam". A copy that starts with a code or a number
    doesn't count."""
    m = re.search(r"[A-Za-z0-9]", text)
    return bool(m) and m.group(0).islower()


def assess(text: str | None, lexicon: frozenset[str], longest: int) -> Quality:
    """Quality of one copy, 0-1. ``longest``: the longest copy's normalized
    length in its variant."""
    text = text or ""
    j = junk_share(text, lexicon)
    d = defects(text, lexicon)
    cs, ce = is_cut_start(text), is_cut_end(text)
    n = len(normalize(text, limit=10**9))
    c = min(1.0, n / longest) if longest else 1.0
    s = (
        1.0
        - JUNK_WEIGHT * j
        - DEFECT_WEIGHT * min(sum(d.values()), MAX_DEFECTS)
        - TRUNCATED_WEIGHT * (cs + ce)
        - COMPLETENESS_WEIGHT * (1.0 - c)
    )
    return Quality(
        score=round(max(0.0, s), 4),
        junk=j,
        defects=d,
        cut_start=cs,
        cut_end=ce,
        completeness=c,
    )


def numbers(text: str | None) -> frozenset[str]:
    """Numbers stated in a text ("0 to 60 feet (0-18 m)" -> {0, 60, 18})."""
    return frozenset(n.replace(",", "") for n in _NUMBER.findall(text or ""))


# ---------------------------------------------------------------------------
# Picks
# ---------------------------------------------------------------------------

# map_unit_source_rank() of the structured sources: gems_dmu 0, lookup_table
# 1, attribute 2, fgdc_metadata 3. map_unit_best prefers them in that order
# within one dataset. Between copies on different sheets they are one tier,
# and text quality decides: a lookup table with words run together ("andTRt")
# shouldn't beat a clean attribute copy.
STRUCTURED_MAX_RANK = 3


def source_tier(rank: int) -> int:
    """0 for the structured sources; otherwise map_unit_source_rank (PDF and
    doc text 4, LLM-extracted 5, OCR 6, anything else 7)."""
    return 0 if rank <= STRUCTURED_MAX_RANK else rank


@dataclass
class Copy:
    """One member occurrence of a text variant and its map_unit_best row."""

    dataset_id: str
    unit_code_norm: str
    map_unit_id: str
    description_source: str
    source_rank: int
    description: str | None
    name: str | None = None
    publication_year: int | None = None
    manual_at: datetime | None = None  # unit_canonical_choice.updated_at, if any
    joined_by: str | None = None

    @property
    def key(self) -> tuple[str, str]:
        return (str(self.dataset_id), self.unit_code_norm)


@dataclass
class Pick:
    canonical: Copy
    reason: str
    detail: str
    quality: dict[tuple[str, str], Quality] = field(default_factory=dict)
    medoid: dict[tuple[str, str], float] = field(default_factory=dict)
    numbers_differ: bool = False

    @property
    def canonical_quality(self) -> Quality | None:
        return self.quality.get(self.canonical.key)


def publication_year(publication_date: str | None) -> int | None:
    m = re.search(r"\b(1[6-9]\d\d|20\d\d)\b", publication_date or "")
    return int(m.group(1)) if m else None


def _narrow(cands: list[Copy], key, tie: float) -> list[Copy]:
    """The candidates whose ``key`` is within ``tie`` of the best (highest)."""
    best = max(key(c) for c in cands)
    return [c for c in cands if key(c) >= best - tie - 1e-12]


def pick(copies: list[Copy], lexicon: frozenset[str]) -> Pick:
    """The canonical copy of one text variant, the criterion that decided
    it (:data:`REASONS`), and a short trace of every narrowing step."""
    if not copies:
        raise ValueError("a text variant needs at least one copy")
    # A copy with no text only stands for the variant when none has text.
    described = [c for c in copies if (c.description or "").strip()]
    pool = described or list(copies)
    longest = max(len(normalize(c.description, limit=10**9)) for c in pool)
    quality = {c.key: assess(c.description, lexicon, longest) for c in pool}
    nums = {numbers(c.description) for c in pool}
    medoid: dict[tuple[str, str], float] = {}  # filled when the medoid step runs

    def out(c: Copy, reason: str, trace: list[str]) -> Pick:
        return Pick(
            canonical=c,
            reason=reason,
            detail="; ".join(trace),
            quality=quality,
            medoid=medoid,
            numbers_differ=len(nums) > 1,
        )

    if len(pool) == 1:
        return out(
            pool[0],
            "only_copy",
            [f"1 of {len(copies)} copies has text"] if len(copies) > 1 else [],
        )

    manual = [c for c in pool if c.manual_at is not None]
    if manual:
        c = max(manual, key=lambda m: (m.manual_at, m.key))
        trace = ["reviewer's choice"]
        if len(manual) > 1:
            trace.append(f"newest of {len(manual)} choices")
        return out(c, "manual", trace)

    trace: list[str] = []
    cands = pool
    tier = min(source_tier(c.source_rank) for c in cands)
    kept = [c for c in cands if source_tier(c.source_rank) == tier]
    if len(kept) < len(cands):
        dropped = sorted({c.description_source for c in cands if c not in kept})
        won = sorted({c.description_source for c in kept})
        trace.append(
            f"source: {', '.join(won)} over {', '.join(dropped)} "
            f"({len(kept)} of {len(cands)} kept)"
        )
        cands = kept
        if len(cands) == 1:
            return out(cands[0], "source_rank", trace)

    kept = _narrow(cands, lambda c: quality[c.key].score, QUALITY_TIE)
    if len(kept) < len(cands):
        best = max(kept, key=lambda c: quality[c.key].score)
        worst = min(
            (c for c in cands if c not in kept), key=lambda c: quality[c.key].score
        )
        trace.append(
            f"quality {quality[best.key].summary()} vs {quality[worst.key].summary()} "
            f"({len(kept)} of {len(cands)} kept)"
        )
        cands = kept
        if len(cands) == 1:
            return out(cands[0], "text_quality", trace)

    grams = {c.key: trigrams(normalize(c.description)) for c in pool}
    for c in pool:
        others = [
            similarity(grams[c.key], grams[o.key]) for o in pool if o.key != c.key
        ]
        medoid[c.key] = round(sum(others) / len(others), 4)
    kept = _narrow(cands, lambda c: medoid[c.key], MEDOID_TIE)
    if len(kept) < len(cands):
        trace.append(
            f"medoid: mean similarity {max(medoid[c.key] for c in kept):.3f} vs "
            f"{max(medoid[c.key] for c in cands if c not in kept):.3f}"
        )
        cands = kept
        if len(cands) == 1:
            return out(cands[0], "medoid", trace)

    def year(c: Copy) -> int:
        return c.publication_year or 0

    kept = [c for c in cands if year(c) == max(year(c) for c in cands)]
    if len(kept) < len(cands):
        trace.append(f"newest: {year(kept[0])}")
        cands = kept
        if len(cands) == 1:
            return out(cands[0], "newest", trace)

    # Still tied: the higher quality score, inside the tie band, then the
    # lowest dataset id.
    texts = {normalize(c.description) for c in cands}
    top = max(quality[c.key].score for c in cands)
    best = [c for c in cands if quality[c.key].score == top]
    how = "lowest dataset id" if len(best) > 1 else "highest quality score"
    trace.append(
        f"{len(cands)} tied ({'same text' if len(texts) == 1 else 'near-same text'}); {how}"
    )
    return out(min(best, key=lambda c: c.key), "tie", trace)


@dataclass
class VariantPick:
    text_variant: int
    members: int
    pick: Pick


def pick_label(variants: list[VariantPick]) -> tuple[int, str]:
    """Which variant's canonical row labels the group (name, code, age in
    summaries), and why (:data:`LABEL_REASONS`).

    Order: source tier, then the most sheets, then text quality, then the
    newest publication, then the lowest variant number (variant 1 holds
    #220's group anchor). The reason is the first criterion that separates
    the winner from the runner-up.
    """
    if not variants:
        raise ValueError("a group needs at least one variant")
    if len(variants) == 1:
        return variants[0].text_variant, "only_variant"

    def q(v: VariantPick) -> float:
        cq = v.pick.canonical_quality
        return cq.score if cq else 0.0

    criteria = [
        ("source_rank", lambda v: -source_tier(v.pick.canonical.source_rank), 0.0),
        ("members", lambda v: v.members, 0.0),
        ("text_quality", q, QUALITY_TIE),
        ("newest", lambda v: v.pick.canonical.publication_year or 0, 0.0),
    ]
    cands = list(variants)
    for name, key, tie in criteria:
        kept = _narrow(cands, key, tie)
        if len(kept) == 1:
            return kept[0].text_variant, name
        cands = kept
    return min(v.text_variant for v in cands), "anchor"
