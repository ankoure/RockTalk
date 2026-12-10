# Joining wrapped lines across a hyphen (cluster 23)

**What we found:** ten loops that join the lines of a paragraph, with two opposite rules for a line that ends in a hyphen. **Effort:** S–M. **Payoff:** about 50 lines; one stated rule for a hyphen at a line break, where today the extractor decides.

## Why

A description is printed over several lines, and a line can end in a hyphen for two reasons: the printer broke a word (`fossil-` / `iferous`), or a compound word fell at the line end (`low-` / `water`). The text alone doesn't say which.

Seven places keep the hyphen and three drop it. So the same printed break gives `fossil-iferous` from one extractor and `finegrained` from another, and both go into `map_unit.description`.

## Where it is

Paths are under `rocktalk/`.

**Keep the hyphen** (`low-` + `water` → `low-water`)

| Where | Input | Also |
|---|---|---|
| `descriptions/extract_pdf_dmu.py:562` `_join_lines` | strings | a line ending in `/` also joins without a space; spacing inside a line is kept on purpose |
| `descriptions/pdf_dmu_llm.py:201` `_join` | objects with `.text` | collapses whitespace |
| `descriptions/csd_units.py:960`, in the paragraph loop | strings | not after ` -` (a dash, not a hyphen); collapses whitespace |
| `descriptions/extract_fgs_ofr80.py:153` `_append` | two strings | needs a letter before the hyphen; any next character |
| `descriptions/indiana_aqsys.py:149` `_join` | two strings | needs a word character before the hyphen; any next character |
| `ingest/sidecars.py:768`, in the legend loop | strings | |
| `ingest/sidecars.py:936` | word tuples | |

**Drop the hyphen** (`fossil-` + `iferous` → `fossiliferous`)

| Where | Input | Also |
|---|---|---|
| `descriptions/kgs_legend.py:612` `_join` | `Line`s | collapses whitespace |
| `descriptions/vgs_legend.py:1136` `_join` | `Line`s | collapses whitespace; then `lce` → `Ice` |
| `descriptions/fgs_county.py:628` `_join` | strings | needs `[a-z]` before the hyphen and `[a-z]` after (ASCII only) |

## What's the same, what varies

```
same:   walk the lines; a line ending in "-" followed by a lower-case start joins
        without a space; every other line joins with one space
varies: the hyphen       – kept (7) | dropped (3)
        what counts      – any "-" | a letter before it | not " -" | next char lower-case or anything
        whitespace       – collapsed | kept (extract_pdf_dmu, for _CODE_THEN_NAME_RE)
        extras           – "/" continuation (extract_pdf_dmu) · lce → Ice (vgs)
        input            – strings | objects with .text | two strings at a time
```

## Design

One function, with the hyphen rule as a parameter. One boolean is acceptable here for the same reason as `keep_title` in [cluster 4](04_link_upserts.md): it picks between two outputs of one step, not between two code paths.

It goes in a small top-level module beside `csvio.py` and `sampling.py`, because both `descriptions/` and `ingest/sidecars.py` use it and neither imports the other at module level.

```python
# rocktalk/textlines.py
def join_lines(texts: Iterable[str], *, keep_hyphen: bool, collapse: bool = True) -> str:
    """The lines of one paragraph as running text. A line that ends in a
    hyphen after a letter, followed by a line that starts lower-case, joins
    without a space: with the hyphen ("low-water") or without it
    ("fossiliferous"). ``collapse`` squeezes runs of whitespace."""
```

Callers with `Line`s pass `(ln.text for ln in lines)`. vgs applies its `Ice` fix to the result.

## Before / after

`descriptions/kgs_legend.py:612`:

```python
def _join(lines: list[Line]) -> str:
    """Paragraph text with end-of-line hyphenation undone."""
    text = ""
    for ln in lines:
        t = ln.text.strip()
        if text.endswith("-") and t[:1].islower():
            text = text[:-1] + t
        else:
            text = f"{text} {t}" if text else t
    return re.sub(r"\s+", " ", text).strip()
```

```python
def _join(lines: list[Line]) -> str:
    return join_lines((ln.text for ln in lines), keep_hyphen=False)
```

## Decisions to make first

- **Which rule is right for the three that drop.** Dropping is right for a broken word and wrong for a compound; keeping is the reverse. kgs, vgs and fgs_county read OCR of narrow legend columns, where broken words are common, so dropping may be deliberate there. If so, keep `keep_hyphen=False` for them and say why in the docstring. If not, this is a data fix: their stored descriptions change on the next run. **Don't let either group change rule by accident.**
- **"A letter before the hyphen".** Four sites join after any `-`; three need a letter or word character. Requiring a letter is the safer common rule (`5-` / `foot` is rare, and a line ending in a dash is not a broken word). Check that it changes nothing in the fixtures.
- **The next line's first character.** `extract_fgs_ofr80._append` and `indiana_aqsys._join` join whatever follows (`Mollusk-` / `Bearing`). The shared rule needs lower-case. Leave these two out unless their fixtures pass.
- **`extract_pdf_dmu._join_lines` may stay.** It keeps inner spacing and has the `/` rule. With `collapse=False` it fits, but the `/` rule would need its own flag. One caller doesn't justify the flag.
- **csd's ` -` test** is covered by "a letter before the hyphen".

## Steps

- [x] `rocktalk/textlines.py` with `join_lines`, and `tests/test_textlines.py`.
- [x] kgs_legend, vgs_legend, fgs_county: `_join` calls it with `keep_hyphen=False`.
- [x] pdf_dmu_llm `_join`, csd_units' paragraph loop, both `ingest/sidecars.py` loops: `keep_hyphen=True`.
- [x] extract_fgs_ofr80 and indiana_aqsys: left out, each with a note (third decision).
- [x] Note in `extract_pdf_dmu._join_lines` why it stays.

### The decisions, as taken

- **Neither group changed rule.** kgs, vgs and fgs_county still drop; the other four still keep. Nobody has checked the stored descriptions to see whether dropping is right for those three: the docstrings give the reason (narrow OCR columns), which is the doc's guess, not a measurement. Changing them is a data fix for another day.
- **A letter *or a digit* before the hyphen**, not a letter only. Under "keep", `5-` / `foot` must stay `5-foot`, and four sites did that already. Under "drop", a hyphen after a digit is kept as well: a digit is never half of a broken word.
- **extract_fgs_ofr80 and indiana_aqsys stay.** ofr80's fixture breaks `Georgia-` / `Florida` and `Tertiary-` / `Quaternary`, which the lower-case rule would space apart. indiana_aqsys's fixture has no such break, but it reads the same kind of text layer, so it keeps its rule too.
- **`extract_pdf_dmu._join_lines` stays**, for the `/` rule.

### What behaves differently

No expected text changed in the tests as they stood. These cases were outside them, or inside them and not asserted; each now has a test (see Tests):

| Sites | Line break | Before | Now |
|---|---|---|---|
| kgs, vgs | `Alluvium -` / `stream flood plains` (in `test_vgs_legend.py`'s Londonderry lines) | `Alluvium stream flood plains`: the dash was deleted | `Alluvium - stream flood plains` |
| kgs, vgs | `5-` / `foot` | `5foot` | `5-foot` |
| fgs_county | `5-` / `foot` | `5- foot` | `5-foot` |
| fgs_county | `SAND-` / `stone` (a capital before the hyphen) | `SAND- stone` | `SANDstone` |
| pdf_dmu_llm, both sidecars loops | `Alluvium -` / `stream` | `Alluvium -stream` | `Alluvium - stream` |
| all seven | `(?)-` / `aged`: punctuation before the hyphen | joined | joined with a space, hyphen kept |
| both sidecars loops | a line with spaces at its ends | kept | stripped |

So `map_unit.description` can change for kgs and vgs legends on their next run, where a line ends in a spaced dash or a number and a hyphen. Each change is a repair.

### Size

The seven sites lose 72 lines and gain 38; `textlines.py` is 41 and its test 69. Not the 50 lines saved that the summary expected: two sites stayed out, and three of the seven were three-line expressions.

## Tests

`test_kgs_legend.py`, `test_vgs_legend.py`, `test_fgs_county.py`, `test_csd_units.py`, `test_indiana_aqsys.py` and `test_sidecars.py` run the extractors on fixtures, so a changed join shows up there. `test_vgs_legend.py:47` `test_lost_hyphen_is_cheap` is about this break. None tests a join function directly.

New in `tests/test_textlines.py` (13 tests): a broken word and a compound under each rule; a line ending in ` -`; a digit before the hyphen; an upper-case continuation; a lone hyphen; empty lines; three lines chained; whitespace squeezed; a generator as input; `collapse=False` keeping two spaces.

Each converted extractor also has the line breaks of the table above in its own test file, through its own join, so its rule is written down where the extractor is tested: `test_kgs_legend.py`, `test_vgs_legend.py` (with `lce` → `Ice`) and `test_fgs_county.py` for the three that drop; `test_csd_units.py` (`Entry.text_paragraphs`, and no join across a paragraph break), `test_extract_pdf_dmu.py` (`pdf_dmu_llm._join`) and `test_sidecars.py` (`parse_pdf_units` and `_cell_text`) for the four that keep. The lines are written by hand, not read from a plate.

The full suite passes: 3999 tests, 3951 before.

## Done when

- `grep -rn 'endswith("-")' rocktalk` finds only `textlines.py` and `extract_pdf_dmu._join_lines`; `grep -rn -- '-\$"' rocktalk/descriptions` adds the two regex sites, `extract_fgs_ofr80._append` and `indiana_aqsys._join`. Each of the three has a comment. ✓
- The extractor fixture tests pass with no expected text changed. ✓
