# Thickness statements → metres (cluster 10)

**What we found:** three length grammars, two of which turn the same span into metres. **Effort:** M. **Payoff:** one unit table and one list of "at most / at least / about" cues; the dataset and the runtime record agree on a thickness.

## Why

A THICKNESS span ("as much as 5 m thick", "ranges from 53 to 70 m") is found by a regex in `rules.py`, turned into metres for the published dataset by `build_dataset.parse_thickness`, and turned into metres again for the stored record by `record.parse_thickness`. Each has its own number pattern, unit list and cue words. They already disagree on what they accept.

## Where it is

Paths are under `rocktalk/nlp/`.

| What | Where |
|---|---|
| Dataset: `_LEN_FACTOR`, `_LEN_NUM`, `_LEN_UNIT`, `_LEN_RE`, `_QUALIFIERS`, `_QUAL_AFTER`, `parse_thickness` | `build_dataset.py:440–545` |
| Record: `_M_PER`, `_NUM`, `_UNIT`, `_LENGTH`, `_AT_MOST`, `_AT_LEAST`, `_ABOUT`, `Thickness`, `parse_thickness` | `record.py:163–246` |
| Span finder: `_LEN_NUM`, `_LEN_UNIT`, `_LEN`, `_QUAL` | `rules.py:381–399` |

## What's the same, what varies

```
same:   the first number (or range) that has a unit → metres; a cue before it gives
        at most / at least / about; a conversion in brackets after it is ignored
```

| | `build_dataset` | `record` |
|---|---|---|
| Result | dict: `min_m`, `max_m`, `qualifier`, `unit` | `Thickness(min_m, max_m, qualifier)` |
| Qualifier words | `max`, `min`, `approx`, `average`, or None | `at_most`, `at_least`, `about`, `exact`, `range` |
| Rounding | 4 places | 3 places |
| A cue after the number ("5 m or more", "5 m+") | read | not read |
| "no more than", "in excess of" | not read | read |
| "3 or 4 m" as a range | no | yes |
| "averages 5 m" | `average` | `about` |
| "some 30 m" | `approx` | `exact` |
| A range with a cue ("up to 5–10 m") | 5–10, `max` | at most 10 |
| Dashes | `-`, `–`, `—` in the regex | translated to `-` first |
| Number | `\d[\d,]*(\.\d+)?` | grouped thousands, or `.5` |
| Plural units | every form in the table | singular in the table, `s` stripped |

## Design

One parser in `record.py`, which is the module the runtime uses and already has the typed result:

```python
def parse_thickness(quote: str | None) -> Thickness | None
```

- Its grammar is the union: both cue lists, the cue after the number, "or" ranges, both number forms.
- `build_dataset.normalise` maps `Thickness` to its dict with a five-entry table for the qualifier, and reads `unit` from a new `Thickness.unit` field.
- `rules.py` imports the number and unit fragments from `record.py`... except that `record` imports `rules`. So the fragments (`LEN_NUM`, `LEN_UNIT`, `M_PER`) live in `rules.py`, and `record.py` builds its regex from them.

No flags: the function takes a string and returns a value; what differs between the two callers is the shape they store, which an adapter covers.

## Before / after

`build_dataset.normalise`:

```python
res = parse_thickness(r.text)
if res is None: ...
return "thickness_m", res, "nlp.build_dataset.parse_thickness"
```

```python
th = REC.parse_thickness(r.text)
if th is None: ...
res = {"min_m": th.min_m, "max_m": th.max_m, "qualifier": QUALIFIER[th.qualifier], "unit": th.unit}
return "thickness_m", res, "nlp.record.parse_thickness"
```

## Decisions to make first

- **The dataset's qualifier words.** They are in the published schema (`thickness_m.qualifier`). Keep them (`max`, `min`, `approx`, None) through the table, or move the dataset to the record's words in a schema version bump. Keeping them is the smaller change.
- **`average`.** Only the dataset has it. Either `Thickness.qualifier` gains `average`, or the dataset folds it into `approx`. The record's consumers (`summarise`, the API's `record`) would need to accept the new word.
- **A range with a cue.** "up to 5–10 m" is 5–10 in the dataset and "at most 10" in the record. Pick one; the record's reading loses the 5.
- **Rounding.** 3 or 4 places changes stored values in one of the two. Feet convert to four significant places (0.3048), so 4 keeps "1 ft" exact.
- **The union of cues** changes both: the record starts reading "5 m or more", the dataset starts reading "no more than" and "3 or 4 m". Each is a case the other already handles, so I'd take them all.

The dataset rows and `nlp_extraction` rows built before this change keep their old values until rebuilt.

## Steps

- [x] The units and the cue words are `LEN_UNIT` and `LEN_CUES` in `rules.py`; the span finder's `_QUAL` and its "maximum" kind are built from them.
- [x] `record.read_length` reads the first length and its cue; `record.parse_thickness` shapes it for a record.
- [x] `build_dataset.parse_thickness` shapes the same reading for a row; its `_LEN_*`, `_QUALIFIERS`, `_QUAL_AFTER` and `_num` are gone.

### What changed from the design

**The grammar is shared; the two shapes are kept.** The design had one `parse_thickness` and a table from the record's qualifier words to the dataset's. That needed four of the decisions above taken first. Instead `record.read_length` returns what was written (`Length`: both ends in metres, not rounded; whether it is a range; the cue; the unit), and each caller shapes it as it did before:

| Decision | As taken |
|---|---|
| The dataset's qualifier words | Kept: `max`, `min`, `average`, `approx`, None. The API's `Thickness.qualifier` literal is unchanged too. |
| `average` | Kept in a row; a record reads it as `about`, as it did. |
| A range with a cue | Kept apart: a row has both ends and `max`; a record has "at most" the upper end. |
| Rounding | Kept: 4 places in a row, 3 in a record. |
| The union of cues | Taken. See below. |

So nothing changes for a phrase both read before. What changes is where one reader knew something the other didn't.

**The span finder shares the cues too.** `rules._QUAL`, the words a THICKNESS span may start with, was a third list. It had "more than" but not "no more than", so "no more than 5 m thick" gave the span "more than 5 m thick", which both readers then read as a minimum. It is now built from `LEN_CUES` (plus the lead-ins of a range: from, between, ranges from).

**What reads differently now.** Old and new were run on 6,552 phrases (39 lead-ins × 28 lengths × 6 endings) and on the same phrases in a sentence. Every difference is one of these:

| Case | Row (dataset) | Record | Span (rules) |
|---|---|---|---|
| "no more than 5 m", "not more than" | min → **max** | (span fixed) | starts at "no"; kind `maximum` |
| "in excess of 30 m" | no cue → `min` | as before | in the span |
| "some", "around", "mean", "ca." before a length | as before, plus "around" | exact → `about` | in the span |
| "5 m or more", "5 m+", "5 m or less" | as before | exact → at least / at most | not in the span |
| "3 or 4 m" | 4 → 3–4 | as before | as before |
| "10−30 m" (a minus sign) | 30 → 10–30 | as before | as before |
| ".5 m" | 5 → 0.5 | as before | as before |
| "1 inch" | as before | as before | now a span |
| "thunder 5 m" ("under" inside a word) | as before | at most → exact | kind `maximum` → none |
| "<5 m", "≤ 5 m" | as before | as before | kind `maximum` |
| "10,5 m" | 105 → **not read** | 5 → **not read** | as before |
| "5 m to 10" (a unit on the first number only) | 5–10 → **5** | as before | as before |

The last two are the ones to know about. A number is no longer read from the middle of another, so "10,5 m" gives no value where it gave a wrong one. And a row no longer reads "5 m to 10" as a range: the shared pattern is the record's, which wants a unit after the last number. Rule spans always end in a unit, so only a hand-labelled span could have this form.

**`rules-v1` spans change** for the cases in the last column. Pre-annotations made before this commit and after it differ there; `nlp/extract.py` stamps its version with the commit, so stored extractions can be told apart.

**No version string was bumped.** A row's provenance is still `nlp.build_dataset.parse_thickness`.

## Tests

Both parametrised lists pass unchanged, and the whole suite passes (3612 passed, 58 skipped). Added:

- `tests/test_nlp_record.py`: ten cases for the shared cues and forms; `test_read_length_keeps_what_was_written`; "10,5 m" reads as nothing.
- `tests/test_nlp_dataset.py`: seven cases, and `test_a_row_and_a_record_read_the_same_metres` (ten phrases through both shapes).
- `tests/test_nlp_rules.py`: three span cases, and `test_a_thickness_span_reads_as_its_cue_says`, which puts every phrase of `LEN_CUES` before a length and checks the span takes it in and the reader gives its cue.

## Done when

- `grep -rn '0.3048' rocktalk/nlp` finds one table (`record._M_PER`). ✓
- `grep -n '"as much as"\|as much as|' rocktalk/nlp/*.py` finds one list (`rules.LEN_CUES`). ✓
