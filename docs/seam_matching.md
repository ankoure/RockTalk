# Seam matching (#223)

Where two touching sheets from one publisher meet, `rocktalk/units/seam_match.py` records which map unit on one side faces which unit on the other, and along how much of each unit's edge. That is geometric evidence for grouping (#220) and for borrowing descriptions (#224). Text can't give it: a reused code such as AZGS `Qo` looks the same as a unit that continues onto the next sheet. The method is in the module docstring. Results go to `seam_pair` and `seam_match` (`rocktalk/migrations/028_seam_match.sql`). `seam_match_directed` reads them in both directions.

## Running it

```sh
# Dry run to CSV: matches to the file, pairs to <stem>_pairs.csv
uv run python rocktalk/units/seam_match.py run --dry-run --csv review/seam_match.csv

# Write to the seam tables (028 applied). A rerun only computes new or re-ingested pairs.
uv run python rocktalk/units/seam_match.py run [--publisher '%Utah%'] [--dataset-id <uuid> ...] [--redo]

uv run python rocktalk/units/seam_match.py report     # per publisher
uv run python rocktalk/units/seam_match.py review     # different-code matches to review -> review/seam_review.csv
uv run python rocktalk/units/seam_match.py evaluate   # against #219's text-similarity bands, or --labels (#220)
```

`report`, `review` and `evaluate` also read a dry run's CSVs with `--matches-csv`.

**Cost.**
- A corpus run reads the parquets of the 1,210 sheets that touch a neighbour.
- Run it on the batch runner (`batch_run.py submit -- python rocktalk/units/seam_match.py run`), where S3 reads are free.
- On a workstation whose shared S3 cache already holds the parquets, it costs nothing. On 2026-11-24 the whole corpus took 86 s with 8 threads, and every parquet came from the cache. Even so, run with a low `ROCKTALK_S3_DAILY_GB` as a guard.

**Keeping it current.** After a re-ingest, rerun scoped to the publisher. Pairs whose sheets were ingested after `computed_at` are recomputed. If `tag_unit_columns.py` changes a sheet's unit column, use `--dataset-id <id> --redo`.

## Results, 2026-11-24 (dry run, whole corpus)

**Pairs.** 2,110 touching pairs over 1,210 sheets (#219's 2,159, minus 49 where a sheet has no unit column).
- 1,441 meet along an edge.
  - Where they do, the measured seam is the bboxes' shared edge to within a few percent (median ratio 1.01 on Colorado GS).
  - 70 have outlines running more than 20 m apart, which points at a sheet drawn in the wrong place. Examples:
    - AZGS Chief Butte / Ninetysix Hills SE: 185 m;
    - CGS OF-22-12D / Castor Gulch: 112 m;
    - CGS Cheyenne Mountain / Fountain: 48 m. Cheyenne Mountain is in an unnamed polyconic CRS, likely a datum problem.
- 669 don't meet:
  - 591 touch at a corner only (shared bbox edge under 1 km);
  - the other 78 have outlines more than 200 m apart, or a footprint that stops short of its bbox (CGS OF-23-07).

**Rows.** 23,694 `(code_a, code_b)` rows; 6,530 have the same code on both sides.

**Same-code neighbour pairs.** 16,708 occurrence pairs (same publisher, same code, both described, touching sheets), by #219's text-similarity band. For each pair, `SeamIndex.classify` gives one of:
- `continues`: both units reach the seam and face each other along at least half of either one's edge;
- `breaks`: both reach the seam for at least 10 tolerances and face each other along under 20% of both edges;
- `weak`: both reach the seam, in between;
- `one_side`: only one reaches it;
- `off_seam`: neither does;
- `no_seam`: the sheets don't meet.

| text similarity | continues | weak | breaks | one_side | off_seam | no_seam | continues, of pairs reaching the seam | breaks, of pairs reaching |
|---|---|---|---|---|---|---|---|---|
| identical | 1,129 | 27 | 4 | 125 | 1,020 | 580 | 97.3% | 0.3% |
| ≥ 0.8 | 912 | 29 | 6 | 116 | 574 | 484 | 96.3% | 0.6% |
| 0.5–0.8 | 1,258 | 46 | 5 | 134 | 903 | 896 | 96.1% | 0.4% |
| 0.3–0.5 | 1,027 | 72 | 22 | 287 | 1,127 | 1,337 | 91.6% | 2.0% |
| < 0.3 | 770 | 102 | 13 | 400 | 1,868 | 1,435 | 87.0% | 1.5% |
| same name | 2,977 | 89 | 11 | 371 | 2,597 | 2,358 | 96.8% | 0.4% |
| different name | 2,119 | 187 | 39 | 691 | 2,895 | 2,374 | 90.4% | 1.7% |

What the table shows:
- **Coverage.** About a third of same-code pairs (5,422) have the unit on both sides of the seam. For the rest, geometry says nothing: the sheets don't meet, or the unit stays away from the edge.
- **`continues`.** Where the seam does speak, a shared code continues 97% of the time when the text is identical. Since identical text is the same unit, that is the recall to expect from `continues`. It still continues 87% of the time below 0.3 similarity: the same unit described separately by each author (UGS `Zi`).
- **`breaks`.** These are mostly piedmont units numbered map by map, which text can't catch:
  - AZGS `Qi2` (0.96 similarity) faces `Qi3` on one side and `Qi1` on the other;
  - `Qy2` on DGM-114 Kingman NW faces `Qy1` on DGM-130 Secret Pass along 7 km (89% / 80%), and `Qy2` only 2% / 13%;
  - LGS deltaic sequence numbers; Nebraska terrace numbers.

  The rest are edge-matching mismatches, typically alluvium that stops at a quad edge. So `breaks` is a reason to review a pair, not proof of a different unit.
- **AZGS `Qo`** (DGM-138 Clarkdale / DGM-139 Page Springs) doesn't reach their shared edge, so the seam has no evidence on it either way.

**On #220's labelled sample** (`rocktalk/units/unit_group_labels.csv` from PR #227: 231 pairs, 14 of them different units; #220's predictions from `group_units.py evaluate --scored-out`):

| decision | precision | recall |
|---|---|---|
| #220's rules alone | 1.000 | 0.811 |
| rules, or the seam says `continues` | 0.995 | 0.853 |
| rules, unless the seam says `breaks` | 1.000 | 0.811 |
| `continues` alone | 0.981 | 0.240 |

How the seam classes fall in the sample:
- 67 pairs are overlapping sheets, never computed.
- Another 104 don't meet, or the unit stays off the seam.

What the seam adds:
- **Nine more one-unit pairs.** The rules can't link them because a name is missing on one side: AZGS `Qy2` on Rattlesnake Hill / Hualapai Spring, UGS `Tld` and `Cdh`, USGS `zsh` and `Tca`, OGS `Qcs`. This is the no-name case #224 needs.
- **One false positive.** Indiana county aquifer-system maps, code `0`, Washington / Lawrence: the polygons continue for 4.7 km at share 1.0 both ways, but the label calls them different systems.
- **One confirmed different unit.** `breaks` flags 1 of the 14 different-unit pairs (USGS Quaternary atlas `Lake`, mis-parsed). The rules already kept it apart, so "unless breaks" changes nothing here.

To reproduce:

```sh
uv run python rocktalk/units/group_units.py evaluate --scored-out review/group_scored.csv
uv run python rocktalk/units/seam_match.py evaluate --labels rocktalk/units/unit_group_labels.csv --scored review/group_scored.csv
```

**Different-code candidates.** 1,950 rows where different codes face each other along at least half of both edges, by publisher: `docs/seam_review.csv`, regenerated by `seam_match.py review`. Fill in `verdict` and `note`.
- 103 carry the same unit name on both sides: the same unit under another code.
  - AZGS Tortolita Granite `Ttg` ↔ `Tgt`;
  - AZGS Peach Spring Tuff `Np3` ↔ `Tp3`;
  - AZGS Turney Ranch Formation `Kq` ↔ `Kt`.
- 564 are between sheets at different scales, where codes are expected to differ.
- Others are the cross-sheet mappings #219 predicted:
  - CGS loess `Qel` (La Salle) ↔ `Qe` (Greeley);
  - CGS Dawson Formation `Tda` ↔ `TKda5`;
  - CGS `Qls` ↔ `Qlsu`, and `Qe` ↔ `Qes`.
- 49 expose code normalisation gaps:
  - **stale `feature_unit_codes`:** CGS `Qa<sub>3</sub>` ↔ `Qa3`. The current normaliser strips the markup, so 7 datasets need `unit_coverage.py --refresh`.
  - **GeoAge font glyphs** that aren't decoded on CGS quads that have no schema family: `$tc` ↔ `Ttc`, `*me` ↔ `Pme`, `&m` ↔ `*mu`.

## The Colorado GS `Qel` example

`Qel` (loess) is described in the DMU of all four OF-22 compilations (12D, 15D, 17D, 18D), but no polygon in our parquets carries it. The compilations map loess in `GM_MapUnitOverlayPolys`, and the ingester reads only `GM_MapUnitPolys`.
- **Ingested data.** Each of the four shared edges matches cleanly:
  - 12D/15D: `TXu`, `Qa`, `Qaf`, `Qgo` at 97–100% both ways;
  - 18D/17D: `Qgd`, `Qls`, `Qgo`.
- **Overlay layer.** Read straight from the CGS zips with Range reads, the overlay `Qel` meets `Qel` along 9.2 km of the 40.5° N edge between 12D and 15D, share 1.0 on both sides. It doesn't reach the other three edges.

Seeing it in the corpus run needs the overlay polygons ingested (GeMS `MapUnitOverlayPolys`). That is a separate change: overlays sit on top of the map-unit polygons, so tiles, reports and exports must not add their area twice.

## Applying to the live DB

1. Apply `rocktalk/migrations/028_seam_match.sql` (new tables and a view; nothing existing changes).
2. Run `uv run python rocktalk/units/seam_match.py run` on the batch runner, or on a workstation with a warm cache.
3. Check with `seam_match.py report`. It should match the totals above, give or take sheets ingested since.
