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

- [ ] Move the number and unit fragments and the metres table to `rules.py`; `record.py` and the span finder build on them.
- [ ] `record.parse_thickness`: the union grammar, `Thickness.unit`.
- [ ] `build_dataset.normalise` → `REC.parse_thickness` + the qualifier table; delete its `_LEN_*`, `_QUALIFIERS`, `_QUAL_AFTER`, `_num`, `parse_thickness`.
- [ ] Bump the dataset's rule version string if rows change.

## Tests

`tests/test_nlp_dataset.py::test_parse_thickness` and `tests/test_nlp_record.py::test_parse_thickness` are both parametrised. Run each list through the merged parser first: every case where the two expect different numbers is one of the decisions above.

## Done when

- `grep -n 'ft\b.*0.3048' rocktalk/nlp` finds one table.
- Both test lists pass against one function.
