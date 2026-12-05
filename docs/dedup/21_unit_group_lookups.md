# Lookups by (dataset, unit code) in `api/unit_groups.py` (cluster 21)

**What we found:** three functions with one body. **Effort:** S. **Payoff:** about 20 lines, in one file.

## Where it is

`rocktalk/api/unit_groups.py`:

| Function | SQL | Value | Keeps a row when |
|---|---|---|---|
| `groups_of` `:205` | `GROUP_OF_SQL` | `group_id` | its key was asked for |
| `canonical_units` `:258` | `CANONICAL_SQL` (with `differ`) | `canonical_unit_id` | its key was asked for, and the value isn't null |
| `canonical_descriptions` `:278` | `CANONICAL_TEXT_SQL` (with `differ`) | `description` | its key was asked for |

## What's the same, what varies

```
same:   keys → a set; none → {}
        query with ids = the datasets and norms = the codes, each sorted
        (the SQL matches ANY of each, so it returns the cross product)
        keep the rows whose (dataset_id, unit_code_norm) was asked for
varies: the SQL, the value column, whether a null value is kept
```

## Design

A private function in the same file:

```python
def _by_key(conn, sql: str, keys: Iterable[Key], column: str, *, nulls: bool = True) -> dict[Key, Any]:
```

The three keep their names, signatures and docstrings, and become one call each.

`MEMBERS_SQL`'s loader (`:334`) also builds `ids` from keys but then groups rows; it is not a copy.

## Before / after

```python
def groups_of(conn, keys):
    keys = set(keys)
    if not keys:
        return {}
    rows = conn.execute(text(GROUP_OF_SQL), {"ids": sorted({k[0] for k in keys}),
                                             "norms": sorted({k[1] for k in keys})}).mappings()
    return {(r["dataset_id"], r["unit_code_norm"]): r["group_id"]
            for r in rows if (r["dataset_id"], r["unit_code_norm"]) in keys}
```

```python
def groups_of(conn, keys):
    return _by_key(conn, GROUP_OF_SQL, keys, "group_id")
```

## Decisions to make first

None. One boolean (`nulls`) is the only switch.

## Steps

- [x] `_by_key`; the three functions call it.

### What changed from the design

Nothing. `_by_key(conn, sql, keys, column, *, nulls=True)` is as designed, and the three keep their names, signatures and docstrings. Nothing behaves differently. Twelve lines shorter.

## Tests

`tests/test_unit_groups.py` and `tests/test_borrowed_api.py` pass unchanged; the whole suite passes (3667 passed, 58 skipped). No test called the three directly (`tests/test_report_outputs.py` replaces `canonical_descriptions`), so one is added to `tests/test_unit_groups.py`: `test_lookups_by_occurrence_keep_only_the_pairs_asked_for` (a row for a pair that wasn't asked for is left out; a null canonical row is no answer and a null text is one; the parameters are the sorted datasets and codes; `numbers_differ` adds its clause; no keys means no query).

## Done when

`grep -c 'k\[0\] for k in keys' rocktalk/api/unit_groups.py` is 2 (`_by_key` and the members loader). ✓
