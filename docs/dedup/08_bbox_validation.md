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

- [x] The range check is `search.is_valid_bbox`; `parse_bbox` and `bbox_report.validate_bbox` both call it, each raising its own error with the same "invalid bbox".

### What changed from the design

- **The check lives in `search.py`, not `bbox_report.py`.** `bbox_report` already imports from `search` (`bbox_area_km2`, `units_of_code`), so `search` importing `validate_bbox` from `bbox_report` would be an import cycle: whichever module loaded first would fail. The range check is now `search.is_valid_bbox`, next to `bbox_area_km2`. `validate_bbox` keeps its name and its `ReportError`, so its callers (`main.py`, `ReportParams`, the tests) don't change.
- **The message is still written twice**, once per exception type, but the definition of a valid box is in one place.
- `main._validate_bbox` only turns `validate_bbox`'s `ReportError` into a 400, so it isn't a copy. `ingest_features`' ±180.5/±90.5 check tests raw dataset extents with a tolerance; it's a different rule and stays.

## Tests

`tests/test_unit_search.py` covers `parse_bbox`, and `tests/test_api_reports.py` covers `/report`. Both should pass unchanged.

Done: both pass unchanged. `test_units_and_report_accept_the_same_boxes` in `tests/test_unit_search.py` runs six boxes (the whole globe, a normal box, one across the antimeridian, zero width, out of range in longitude and in latitude) through `is_valid_bbox`, `parse_bbox` and `validate_bbox`, and checks they agree. The modules import in either order.

## Done when

`grep -rn '\-180 <=' rocktalk/api` finds only `search.py`'s `is_valid_bbox`. ✓
