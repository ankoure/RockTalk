# Stratified-sample allocation (cluster 7)

**What we found:** the helper exists, and two hand-checked review samples re-implement it. **Effort:** S. **Payoff:** one allocation rule per policy, plus a fix to an over-allocation bug in `allocate`.

## Why

Several `units/` and `harmonize/` commands draw a stratified sample for hand checking. Each splits the rows into strata, decides how many to take from each (the quota), and draws a seeded sample from each stratum.

`rocktalk/harmonize/evaluate.py` already has the two allocation rules as functions:

- **`allocate`**: "At least one per stratum, the rest proportional (largest remainder)."
- **`allocate_shares`**: fixed shares of n; a stratum too small for its share gives the rest to the others, in proportion to theirs.

`units/borrow_descriptions.py` re-implements `allocate`; its docstring describes the same rule. `units/canonical_units.py` re-implements a variant of `allocate_shares`.

## Where it is

Paths are under `rocktalk/`.

| What | Where | Allocation rule | How it draws |
|---|---|---|---|
| The helpers | `harmonize/evaluate.py:123` `allocate`, `:145` `allocate_shares` | n/a | n/a |
| Its own caller | `harmonize/evaluate.py:170` `stratified_sample` (used by `units/harmonize_units.py:519`) | `allocate` or `allocate_shares` | sort by `map_unit_id`, then `rng.sample` |
| Copy | `units/borrow_descriptions.py:541` `stratified_sample` (used at `:963`) | **The same rule as `allocate`**, hand-rolled | `rng.shuffle` each stratum **in input order**, then slice |
| Variant | `units/canonical_units.py:803` `draw_sample` (used at `:830`) | Fixed shares via `round(n * w)`; leftovers spread **at random** | sort the keys, `rng.shuffle`, then slice |
| Different rule, same draw | `units/group_units.py:479` `stratified_pairs` (used at `:506`) | An equal cap per cell | sort by `p.key`, then `rng.sample` |

## What's the same, what varies

```
same:   bucket the rows by stratum → an integer quota per stratum → a seeded draw per stratum
varies: the quota rule – allocate (borrow) · shares (canonical, ≈ allocate_shares) · equal cap (group)
        the draw       – sort then rng.sample (evaluate, group)
                         rng.shuffle in input order (borrow)
                         sort the keys then shuffle (canonical)
```

## What we checked

Both implementations were run on the same input, strata of sizes {50, 30, 15, 4, 1}:

| n | `allocate` | `borrow_descriptions.stratified_sample` |
|---|---|---|
| 3 | {1, 1, 1, 1, 1}: **returns 5 rows** | {1, 1, 1}: 3 rows (the largest strata first) |
| 10 | {4, 2, 2, 1, 1} | {4, 3, 1, 1, 1} |
| 37 | {17, 11, 6, 2, 1} | {17, 11, 6, 2, 1} |

`allocate_shares({ocr: 2, pdf: 100, structured: 100}, 25, {ocr: .3, pdf: .5, structured: .2})` gives {ocr 2, pdf 17, structured 6}. The leftovers go by share. `canonical_units.draw_sample` would give the same 5 leftover places to random candidates.

## Design

1. **Fix `allocate` first.** When n is smaller than the number of non-empty strata, give one each to the n largest strata (ties broken by key) and stop. This is borrow's behaviour, and the only correct one.
2. **Add the shared draw step** next to the allocators.
3. **borrow** → `allocate` plus `draw`. **canonical** → `allocate_shares` plus `draw`, if the change in its leftovers is accepted (see below). **group** keeps its equal cap, which is one line, and uses `draw` for the sampling.

The mechanism is higher-order: the rule is applied up front as a computed quota, and the sort key is passed in.

```python
def draw(strata: Mapping[K, Sequence[T]], quota: Mapping[K, int], seed: int,
         key: Callable[[T], Any] = str) -> dict[K, list[T]]:
    """quota[k] members of each stratum, drawn with one seeded RNG. Each stratum
    is sorted by `key` first, so the draw doesn't depend on row order."""
    rng = random.Random(seed)
    return {k: rng.sample(sorted(strata[k], key=key), quota.get(k, 0)) for k in sorted(strata)}
```

**Where it goes:** either keep all three in `harmonize/evaluate.py`, or move `allocate`, `allocate_shares` and `draw` to a neutral `rocktalk/sampling.py`, with `harmonize/evaluate.py` re-exporting them. The second avoids `units/` importing from a harmonisation-evaluation module for a sampler. `units/harmonize_units.py` already imports `harmonize.evaluate`, so either works.

## Before / after

`units/borrow_descriptions.py:541–567`:

```python
rng = random.Random(seed)
strata: dict[tuple, list[Mapping]] = defaultdict(list)
for r in rows:
    strata[(r["evidence"], r["publisher"])].append(r)
for rs in strata.values():
    rng.shuffle(rs)
keys = sorted(strata)
take = {k: 0 for k in keys}
left = min(n, len(rows))
for k in sorted(keys, key=lambda k: -len(strata[k])):
    ...                                    # 15 more lines of allocation
return [r for k in keys for r in strata[k][: take[k]]]
```

```python
strata: dict[tuple, list[Mapping]] = defaultdict(list)
for r in rows:
    strata[(r["evidence"], r["publisher"])].append(r)
quota = allocate({k: len(v) for k, v in strata.items()}, n)
picked = draw(strata, quota, seed, key=lambda r: (r["dataset_id"], r["unit_code_norm"]))
return [r for k in sorted(picked) for r in picked[k]]
```

## Decisions to make first

- **Reproducing earlier samples.** Moving borrow and canonical onto the shared code changes which rows a seed draws, because both the rounding and the draw differ. If an existing review CSV must be reproducible from its seed, note the commit that drew it, or bump the default seed so old and new samples can't be confused.
- **canonical's leftovers.** Today they go to random candidates; with `allocate_shares` they go by share. The weights (`SAMPLE_WEIGHTS = {"ocr": 0.3, "pdf": 0.5, "structured": 0.2}`) were chosen to over-sample OCR and PDF copies (#221), and spreading leftovers by share keeps that bias where random spreading dilutes it. I'd take `allocate_shares`, but it's your call.
- **borrow's sort key.** Its rows are `REVIEW_COLUMNS` dicts, one per gap, and they can also be read back from a CSV (`--from-csv`). They have no `map_unit_id`, so sort on the gap's key, `(dataset_id, unit_code_norm)`, which is unique per row.
- **The `allocate` fix** changes `harmonize_units sample --by family` only when n is smaller than the number of families, which shouldn't happen at the default n = 100.

## Steps

- [x] Fix `allocate` for n smaller than the number of strata: one each to the largest (ties by key), so it never sums to more than n.
- [x] Add `draw`. It lives with the allocators in a new `rocktalk/sampling.py`; `harmonize/evaluate.py` imports all three from there, so `ev.allocate` and `ev.allocate_shares` still work.
- [x] `borrow_descriptions.stratified_sample` → `allocate` + `draw`, sorted on `(dataset_id, unit_code_norm)`.
- [x] `canonical_units.draw_sample` → `allocate_shares` + `draw`.
- [x] `group_units.stratified_pairs`: quota `{k: min(per_cell, len(v))}` + `draw(key=lambda p: p.key)`.
- [x] `evaluate.stratified_sample` → `draw`, which keeps its current sort.

### What changed from the design

- **`rocktalk/sampling.py`, not `harmonize/evaluate.py`.** Three of the four callers are in `units/` and none of them evaluates harmonisation. The repo already keeps shared helpers as top-level modules (`connect.py`, `llm_backends.py`, `s3_cache.py`).
- **`draw`'s `key` defaults to None** (natural order, as `sorted` does) rather than `str`. canonical's variant keys are `(group_id, text_variant)` integer pairs, which sort as they are; evaluate passes its `str(map_unit_id)` key explicitly.
- **The decisions above, as taken:**
  - canonical's leftovers go by share (`allocate_shares`), as recommended. In `test_draw_sample_weights_and_backfill` (3 OCR variants, 30 pdf, 40 structured, n = 20), the quota is now ocr 3, pdf 13, structured 4: the 3 places OCR can't use all go to pdf, the larger share. Before, they went to random pdf and structured candidates.
  - No seeds were bumped. `review/` is gitignored and holds no sample in this checkout, so nothing in the repo depends on the old draws. From this commit on, borrow and canonical draw different rows for the same seed. evaluate's and group's draws are unchanged: compared with the previous code on 575 random inputs, they were identical. evaluate's by-family sample changes only when n is smaller than the number of families.
  - borrow's sort key is `(dataset_id, unit_code_norm)`, the primary key of `unit_description_borrow`. A `run --csv` file (read back with `--from`) has both columns.
- **Output order.** canonical's sample is grouped by stratum (ocr, pdf, structured); before, the spare places came last, shuffled. Its CSV already has a `stratum` column.

## Tests

| Code | Tests now |
|---|---|
| `allocate`, `allocate_shares`, `stratified_sample` | `tests/test_harmonize.py` (14 references) |
| `borrow_descriptions.stratified_sample` | `tests/test_borrow_descriptions.py` (4) |
| `canonical_units.draw_sample` | `tests/test_canonical.py` (3) |
| `group_units.stratified_pairs` | `tests/test_group_units.py` (3) |

Tests that assert exact rows for a seed will need new expected values. Tests that assert counts per stratum should pass, except borrow's at small n where the rounding differs.

Done: no test asserted exact rows, so none needed new values. borrow's test rows gained the gap key (`dataset_id`, `unit_code_norm`), and the test checks that the same seed draws the same rows whatever the row order, and that n = 2 over 3 strata gives one row each from the 2 largest. New `tests/test_sampling.py`: `allocate` never exceeds n or a stratum (n = 0 to 109), the doc's {50, 30, 15, 4, 1} cases, ties, `allocate_shares`' 25-place case, and `draw`'s quota, order independence and key.

## Done when

- `grep -rn 'random.Random(seed)' rocktalk/units rocktalk/harmonize` finds nothing; the one left is `draw`, in `rocktalk/sampling.py`. (`group_units.cmd_sample`'s `random.Random(args.seed + 1)` shuffles the output order; it doesn't sample.) ✓
- `allocate(sizes, n)` never sums to more than n. ✓
