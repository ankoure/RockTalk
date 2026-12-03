# Bbox range check (cluster 8)

**What we found:** two copies. **Effort:** XS. **Payoff:** one definition of a valid box for the whole API.

## Why

Two copies normally don't justify a helper. This one does because it's the API's definition of what a box is: `/report` and `/units` must accept the same boxes. If boxes that cross the antimeridian are ever allowed, or the latitude limits change, both endpoints have to change together.

## Where it is

| Where | Code |
|---|---|
| `rocktalk/api/bbox_report.py:129` `validate_bbox` | `if not (-180 <= minx < maxx <= 180 and -90 <= miny < maxy <= 90): raise ReportError("invalid bbox")` |
| `rocktalk/api/search.py:166`, inside `parse_bbox` | `if not (-180 <= x0 < x1 <= 180 and -90 <= y0 < y1 <= 90): raise ValueError("invalid bbox")` |

## What's the same, what varies

```
same:   the range expression and the message "invalid bbox"
varies: the exception type — ReportError vs ValueError (ReportError subclasses ValueError)
```

## Design

`parse_bbox` calls `validate_bbox`. Nothing else changes.

- **`ReportError` subclasses `ValueError`** (`bbox_report.py:71`). `_bbox_or_400` (`api/main.py:934`) catches `ValueError` from `parse_bbox`, so it still turns the error into a 400 with the same message.
- **`search.py` must import from `bbox_report`.** Check that this doesn't create an import cycle. `api/main.py` already imports both.

## Before / after

`rocktalk/api/search.py`, end of `parse_bbox`:

```python
x0, y0, x1, y1 = parts
if not (-180 <= x0 < x1 <= 180 and -90 <= y0 < y1 <= 90):
    raise ValueError("invalid bbox")
return (x0, y0, x1, y1)
```

```python
validate_bbox(*parts)
return tuple(parts)
```

## Decisions to make first

None. The status code and message are the same before and after.

## Steps

- [ ] `search.py`: import `validate_bbox` from `rocktalk.api.bbox_report`, and use it in `parse_bbox`.

## Tests

`tests/test_unit_search.py` covers `parse_bbox`, and `tests/test_api_reports.py` covers `/report`. Both should pass unchanged.

## Done when

`grep -rn '\-180 <=' rocktalk/api` finds only `bbox_report.py`.
