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

- [x] `unit_grouping.trigrams` is `canonical.trigrams`: imported, its copy dropped. `U.trigrams` still works (`tests/test_group_units.py` and the module itself use it).
- [x] `unit_grouping.similarity` calls `canonical.similarity` and states its own empty case.

### What changed from the design

- **`similarity` shares its formula too.** The design left it as two functions unless the empty case was decided. It doesn't need deciding to share the rest: `unit_grouping.similarity(a, b)` is `canonical.similarity(a, b) if a or b else 0.0`, so the ratio is written once and each module still says what two wordless texts are.
- **The decision above, as taken:** both empty-case values are kept. I did not run `similarity('', '')` in Postgres; neither value is there to match it, as the doc says.

Nothing behaves differently: the two `trigrams` bodies were the same line for line, their word patterns the same regex, and the two `similarity` functions agree on every input but the one kept apart.

### Left as they are

The `_edit1` pair, as above.

## Tests

`tests/test_canonical.py`, `tests/test_group_units.py` and `tests/test_unit_groups.py` pass unchanged; the whole suite passes (3666 passed, 58 skipped). Added to `tests/test_group_units.py`: `test_grouping_and_canonical_picks_compare_text_the_same_way` (one `trigrams`; the two `similarity` functions agree on two texts and on one empty side, and give 0 and 1 for two empty ones).

## Done when

`grep -rn 'def trigrams' rocktalk` finds one. ✓
