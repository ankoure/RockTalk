"""Match NGMDB records to catalog entries.

Tried in order; the first step that gives exactly one entry wins:
  1. series   exact series number (OGQ-34, PGM-11-04, ACCID_McHEN2019.1.0)
  2. place    same set of normalised quadrangle/county names
              (falling back to: the record's names are a subset of one entry's)
  3. title    rapidfuzz token_set_ratio >= TITLE_THRESHOLD, clearly ahead of
              the runner-up, on titles stripped of generic map vocabulary
              (token_set_ratio scores any subset 100, so "Geologic map of
              California" would otherwise match every California sheet)

Steps 2 and 3 also have to pass `extractor.compatible()` (scale, aquifer
kind, ...). Anything else is 'unmatched' or 'ambiguous' and goes on the
manual list.
"""

from collections import defaultdict
from dataclasses import dataclass

from rapidfuzz import fuzz

from catalog_match.base import CatalogEntry, CatalogExtractor, Record
from catalog_match.normalize import US_STATES, norm_text


TITLE_THRESHOLD = 90
TITLE_MARGIN = 3

GENERIC_TITLE_WORDS = frozenset(
    """
    a an and the of for in by on to with from
    geologic geology geological map maps mapping surficial bedrock preliminary revised
    digital database compilation open file report quadrangle quadrangles quad
    county counties parish minute x 7 5 15 30 60 scale sheet portion portions part
    north south east west northern southern eastern western half
    """.split()
) | frozenset(US_STATES)


def distinctive(title: str | None) -> str:
    """Title words minus generic map vocabulary and state names."""
    return " ".join(w for w in norm_text(title).split() if w not in GENERIC_TITLE_WORDS)



@dataclass
class Match:
    record: Record
    entry: CatalogEntry | None
    method: str  # series | place | title | unmatched | ambiguous
    score: float | None = None
    note: str | None = None


def _one(record, candidates, method, score=100.0):
    if len(candidates) == 1:
        return Match(record, candidates[0], method, score)
    return None


def match_records(
    extractor: CatalogExtractor, records: list[Record], entries: list[CatalogEntry]
) -> list[Match]:
    by_series = defaultdict(list)
    by_places = defaultdict(list)
    for e in entries:
        if e.series:
            by_series[e.series].append(e)
        if e.places:
            by_places[frozenset(e.places)].append(e)
    titles = [(e, distinctive(e.title)) for e in entries]

    out = []
    for rec in records:
        out.append(_match_one(extractor, rec, by_series, by_places, titles))
    return out


def _match_one(extractor, rec, by_series, by_places, titles) -> Match:
    series = extractor.record_series(rec)
    if series:
        m = _one(rec, by_series.get(series, []), "series")
        if m:
            return m

    places = frozenset(extractor.record_places(rec))
    ambiguous_note = None
    if places:
        exact = [e for e in by_places.get(places, []) if extractor.compatible(rec, e)]
        m = _one(rec, exact, "place")
        if m:
            return m
        if len(exact) > 1:
            ambiguous_note = f"{len(exact)} entries share place {sorted(places)}"
        else:
            superset = [
                e
                for key, es in by_places.items()
                if places < key
                for e in es
                if extractor.compatible(rec, e)
            ]
            m = _one(rec, superset, "place", 95.0)
            if m:
                return m

    title = distinctive(rec.title)
    if title:
        scored = sorted(
            (
                (fuzz.token_set_ratio(title, t), e)
                for e, t in titles
                if t and extractor.compatible(rec, e)
            ),
            key=lambda x: x[0],
            reverse=True,
        )
        if scored and scored[0][0] >= TITLE_THRESHOLD:
            best, runner_up = scored[0][0], (scored[1][0] if len(scored) > 1 else 0)
            if best - runner_up >= TITLE_MARGIN:
                return Match(rec, scored[0][1], "title", round(best, 1))
            ambiguous_note = ambiguous_note or (
                f"title ties: {scored[0][1].key} {best:.0f} vs {scored[1][1].key} {runner_up:.0f}"
            )

    if ambiguous_note:
        return Match(rec, None, "ambiguous", note=ambiguous_note)
    note = f"series={series}" if series else None
    return Match(rec, None, "unmatched", note=note)


def summarize(matches: list[Match]) -> dict:
    counts = defaultdict(int)
    for m in matches:
        counts[m.method] += 1
    total = len(matches)
    matched = sum(counts[k] for k in ("series", "place", "title"))
    return {
        "records": total,
        "matched": matched,
        "match_rate": round(matched / total, 3) if total else None,
        **{k: counts[k] for k in ("series", "place", "title", "ambiguous", "unmatched")},
    }
