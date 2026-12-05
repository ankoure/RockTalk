# pg_trgm trigrams in Python (cluster 20)

**What we found:** two copies of `trigrams` and `similarity`; they disagree on two empty texts. **Effort:** S. **Payoff:** small; the Python stand-in for `pg_trgm` is one function.

## Why

Two copies normally don't justify a helper. These two exist to reproduce one external definition, PostgreSQL's `pg_trgm`, so that Python decisions match SQL ones. If one copy drifted from Postgres, grouping (#220) and canonical picks (#221) would compare text differently.

## Where it is

Paths are under `rocktalk/units/`.

| What | `canonical.py` | `unit_grouping.py` |
|---|---|---|
| `trigrams(text)` | `:135`, words by `_TRGM_WORD = [^\W_]+` | `:106`, words by `_WORD = [^\W_]+` |
| `similarity(a, b)` | `:145`: both empty → **1.0** | `:116`: both empty → **0.0** |

The `trigrams` bodies are the same line for line.

A related pair, left alone: `_edit1` ("one edit apart") in `unit_grouping.py:367` and `descriptions/extract_pdf_dmu.py:3760`. Eight lines, two copies, no external definition to track.

## Design

`unit_grouping` imports `trigrams` from `canonical`. `canonical.py` imports nothing from the project; `unit_grouping.py` imports `api.catalog` and `api.search`, so the import can only go this way.

`similarity` stays two functions unless the empty case is decided.

## Decisions to make first

- **Two empty texts.** Neither value is there to match Postgres (check what `similarity('', '')` gives before relying on it). In `canonical.pick`, two variants with no words are the same text, and 1.0 keeps them from looking like outliers. In `unit_grouping`, two occurrences with no text must not be linked on similarity, and 0.0 does that (`unit_grouping.py:514` already short-circuits identical text to 1.0). Both are right for their caller. Either keep both, or share one function and have each caller state its empty case.

## Steps

- [ ] `unit_grouping.trigrams` → `from units.canonical import trigrams`; drop its copy. Keep `U.trigrams` importable, since `tests/test_group_units.py` and `seam_match.py` may use it.

## Tests

`tests/test_canonical.py`, `tests/test_group_units.py`, `tests/test_unit_groups.py`.

## Done when

`grep -rn 'def trigrams' rocktalk` finds one.
