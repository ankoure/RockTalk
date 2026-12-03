# Borrowed descriptions: the same unit on a neighboring sheet (#224)

Part of #219. A feature code with no description on its own sheet can show the description of the same unit on a neighboring sheet from the same publisher. Borrowed text is labelled everywhere and counted apart from native coverage.

## Why not just match the code

About 13,600 feature codes have no description on their own sheet. For 1,822 of them, a neighboring sheet from the same publisher describes a unit with the same code. (Live, 2026-11-24; #219 counted 14,022 and 1,939 with exact matches only, under migration 012.)

The code alone doesn't make it the same unit:
- AZGS reuses `Qo` and `Qy2` for different units on neighboring 1:24k quads.
- UGS `Kc` is the Castlegate Sandstone on one 1:100k sheet and the Cedar Mountain Formation on the next.
- UGS `Qt` is till on one sheet and stream terrace deposits on another.

In a sample of name-only gaps, only about 20% of the names agreed exactly with the neighbor's.

## The evidence

`rocktalk/units/borrow_descriptions.py` decides. A code borrows only on one of two kinds of evidence:

| Evidence | When | What it borrows |
|---|---|---|
| `group` | The sheet has a row for the code with a name but no text, and #220 put that row in a unit group. #220 joins an undescribed row only through agreeing names (`unit_grouping.names_agree`), so the group is the name evidence. | The group's canonical row (#221), if it has text. Otherwise the member the row joined through (`unit_group_member.via_dataset_id`). Otherwise the nearest described member: same scale first, then the closest sheet, then the most trusted source. |
| `seam` | The code has no name on its sheet: no row at all, or a name that is blank or only the code. Its polygons continue across the shared edge into the same code on the touching sheet (#223 `seam_match_directed`), and both sides' shares of the seam edge are at least 0.5 (`--min-share`). The shared length must be at least 100 m (`--min-length-m`). | That occurrence's group canonical, if it has text. Otherwise that occurrence's own row. |

Rules that hold either way:
- **A named code outside any group borrows nothing.** Either its name disagreed with every neighbor's, or #220 hasn't run for the publisher. A seam can't override a name that disagrees.
- **Group evidence goes first**, then the seam with the largest shares.
- **A reviewer's wrong verdict is never borrowed again.** Verdicts are stored per (code, lender) pair.

On live today, 11,571 of the 13,568 gaps have no name, so seam evidence will carry most of the borrowing. The Washington, Colorado and Minnesota surveys are almost entirely unnamed gaps. UGS and AZGS gaps are mostly named, so #220 carries those.

## Nothing is copied

Migration 030 adds:

- **`unit_description_borrow`:** one row per borrowing code, keyed like `feature_unit_codes` on `(dataset_id, unit_code_norm)`.
  - `map_unit_id` is the lending row, whose text is served. When that row is deleted (a re-ingest of the lending sheet), the borrow row goes with it.
  - `donor_dataset_id` / `donor_unit_code_norm` record the occurrence that links them: the group member or the seam neighbor.
  - Also `evidence`, `score` (seam: the smaller share) and `group_id`.
- **`unit_description_borrow_verdict`:** reviewers' `right` / `wrong` calls.
- **Two columns at the end of `feature_unit_match`:** `borrowed_map_unit_id` and `borrowed_via`. They are set only for a code with no description of its own, and only while the lender still has text. The view's other columns are unchanged.
  - When a re-ingest gives the sheet its own text, `has_description` turns true and the borrowed columns go NULL, with no rerun needed.
- **Two columns at the end of `unit_join_coverage`:**
  - `codes_described_via_group`: codes with no description of their own that borrow one.
  - `description_rate_with_groups`: `(codes_with_description + codes_described_via_group) / codes_in_features`.
  - `description_rate` stays native.

`map_unit` never changes.

## How the API labels it

Wherever a code has no description of its own and borrows one, the response carries `description_from`. It holds the lending unit's id and code, the lending map (`DatasetInfo`), `via` (`group` or `seam`) and a `label`, e.g. "Description from Open-File Report 22-15D, a neighboring map".

- **`GET /features/at`:**
  - The unit's text and source are the lender's.
  - Name, age and lithology stay the sheet's own where it has them.
  - A code with no row at all gets a unit with `id: null`, taken from the lender.
- **`GET /report`:** unit rows get `description_from`, and the lender's name when the sheet names nothing. `unit_id` stays this map's.
- **`GET /units`:** a hit found by its name, with no text of its own, gets the start of the lender's text as `snippet_html`, the lender's `description_source`, and `description_from`.
- **Exports** (gpkg, geojson, shp): a `description_from` column (`descr_from` in the shapefile) names the lending map.
- **`summary.html`:** "Borrowed from <map>, a neighboring map by the same publisher".
- **The web app** shows the label under the text in the map popup and the search results, and a † on the report's unit name, with the label as its tooltip.

**Releases.** `publish_release.py` copies `unit_description_borrow` into each release, only rows whose lending row is also in the release. The API borrows only when the schema it reads holds the table (`to_regclass(current_schema() || '.unit_description_borrow')`). So a release published before migration 030 borrows nothing, instead of falling through the search path to the pipeline's live rows.

## Running it

Rerun it, scoped to the publisher, after any of: `group_units.py` (#220), the seam match (#223), #221's canonical picks, a re-ingest, new PDF rows, or a harmonize pass. A run replaces the scope's rows. Without #220's or #223's tables, that evidence is off and the run logs a warning.

```sh
uv run python rocktalk/units/borrow_descriptions.py run --publisher 'Colorado Geological Survey' --dry-run --csv /tmp/borrow.csv
uv run python rocktalk/units/borrow_descriptions.py run --publisher 'Colorado Geological Survey'
uv run python rocktalk/units/borrow_descriptions.py run --all
uv run python rocktalk/units/borrow_descriptions.py report                     # per publisher, from the tables
uv run python rocktalk/units/borrow_descriptions.py sample --n 100 --out review/borrow_sample.csv   # or --from /tmp/borrow.csv
uv run python rocktalk/units/borrow_descriptions.py evaluate review/borrow_sample.csv
uv run python rocktalk/units/borrow_descriptions.py apply-review review/borrow_sample.csv
```

`sample` stratifies by evidence × publisher: one row from each stratum first, then the rest in proportion to size. A reviewer sets `verdict` to `right` (the text describes the sheet's unit) or `wrong`. #224's acceptance is ≥95% right over 100. A wrong `group` borrow usually means a wrong group, so split it in #220's review (`group_units.py apply-review`) too.

## Applying to the live DB

1. **Migration 021 first.** Live still has migration 012's `feature_unit_match` (checked 2026-11-24: no `described DESC` in the view). Migration 030 restates the whole view with 021's rules, so applying 030 alone would move native coverage too: +206 UGS composite codes, and others.
   - Apply `021_feature_unit_match_described.sql` on its own.
   - Record `unit_join_coverage` (or `borrow_descriptions.py report`, which follows 021's rules) as the native baseline.
2. Apply `030_unit_description_borrow.sql` as `rocktalk_pipeline`. It uses `lock_timeout = 10s`. If it times out behind a coverage scan, rerun it.
3. After #220 (migration 026 and `group_units.py run --all`), #223 (028 and its seam run) and #221 (027) have run, run `borrow_descriptions.py run --all`.
4. Check that native coverage didn't move: `codes_with_description` and `description_rate` per dataset match step 1's baseline.
5. `sample --n 100`, review, `evaluate`, `apply-review`, and rerun if anything was wrong.
6. Publish a release (`publish_release.py publish`) so the API serves the borrowed text. Deploy the API code before or with that release. Older API code ignores the new table.

## Measured

**Cost of the view** (live, read-only, 2026-11-24): `count(*)` over `feature_unit_match` for UGS's 130 datasets (7,930 codes). The borrow table was a stand-in of 754 rows, as a CTE.

| View | Seconds |
|---|---|
| 012 (live today) | 108.8 |
| 021 alone | 112.7 |
| 030 (021 + the borrow lookup) | 113.8, 115.1 |

The borrow lookup adds about 1–2%, within run-to-run noise. The real table has a primary key, which the CTE stand-in didn't. Almost all the time is in `map_unit_best`.

**Baseline per publisher** (live, `report` under 021's rules, before #220/#223 have run, so nothing is borrowed yet). The top 12 publishers by gaps with neighbor text:

| Publisher | Codes | Described | Gaps | With neighbor text | Unnamed gaps |
|---|---|---|---|---|---|
| U.S. Geological Survey | 10,632 | 57.2% | 4,552 | 523 | 3,712 |
| Colorado Geological Survey | 2,229 | 28.8% | 1,588 | 256 | 1,585 |
| Utah Geological Survey | 7,297 | 92.3% | 559 | 226 | 37 |
| Minnesota Geological Survey | 1,568 | 48.1% | 814 | 222 | 810 |
| Oregon DOGAMI | 4,145 | 93.2% | 283 | 209 | 280 |
| Washington DGER | 2,376 | 23.3% | 1,823 | 101 | 1,823 |
| Montana BMG | 1,861 | 87.8% | 228 | 79 | 145 |
| Arizona Geological Survey | 7,546 | 96.8% | 243 | 75 | 30 |
| Vermont Geological Survey | 686 | 85.6% | 99 | 23 | 58 |
| California Geological Survey | 909 | 90.3% | 88 | 22 | 37 |
| New Mexico BGMR | 2,232 | 94.6% | 120 | 22 | 107 |
| South Dakota Geological Survey | 949 | 95.0% | 47 | 17 | 11 |
| **All 38 publishers** | **52,929** | **74.4%** | **13,568** | **1,822** | **11,571** |

"With neighbor text" is the ceiling for borrowing: same publisher, same code, bboxes within 0.01°, described there. Borrowing will land below it, by design.
