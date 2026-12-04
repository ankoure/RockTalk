# Consolidating duplicated code

This is a review of duplicated and near-duplicated code, done in December 2026 at commit `6afcd19`. Each file below covers one cluster:

- every copy and what differs between them;
- a proposed shared helper and where it goes;
- the decisions to make before merging the copies;
- the steps, the tests, and when the work is done.

Nothing here is implemented yet. Line numbers are as of `6afcd19` and will drift, so each one comes with the name of its function.

## Clusters

| # | Cluster | What we found | Effort | Main payoff |
|---|---|---|---|---|
| 1 | [Resolver HTTP session](01_resolver_http_session.md) | Helper exists; #113 adopted it halfway | M | 13 resolvers and `arcgis_export.py` still send python-requests' User-Agent |
| 2 | [Env → engine, S3 client, bucket](02_env_connections.md) | 41 copies, 8 private `_engine()`s | M | About 180 lines; one error message; one place to change credentials |
| 3 | [Claude backends](03_claude_backends.md) | Two near-verbatim pairs, already drifting | S–M | About 150 lines; failure handling kept in one place |
| 4 | [Link scripts' page and link upserts](04_link_upserts.md) | Helper exists, used by 2 of 5 scripts | S | About 60 lines; the fact-page URL in one place |
| 5 | [map_unit writers in `descriptions/`](05_map_unit_writers.md) | 3 upserts, 2 review-queue writers | S–M | The NUL-byte fix reaches vgs and csd |
| 6 | [Tesseract and its TSV output](06_tesseract_ocr.md) | 4 runners, 2 TSV parsers | M | kgs and vgs OCR get a timeout |
| 7 | [Stratified-sample allocation](07_stratified_sampling.md) | Helper exists; borrow and canonical re-implement it | S | Fixes an over-allocation bug in `allocate` |
| 8 | [Bbox range check](08_bbox_validation.md) | 2 copies | XS | One definition of a valid box |

### Order

Clusters 1, 4 and 7 extend helpers that already exist, so start with them. Cluster 7 also fixes a bug.

The clusters are independent, except that some touch the same functions:

- **2, 5 and 6** all edit the extractors in `rocktalk/descriptions/` (kgs_legend, vgs_legend, csd_units, extract_fgs_ofr80). Land 2 first: it only touches their `run()` set-up, and 5 and 6 touch their bodies.
- **1 and 4** both touch `match_usgs_pubs.py`, but in different functions.

## Considered and rejected

These look duplicated but shouldn't be merged.

- **The "run as a script" shim** (`if __package__ in (None, ""): sys.path.insert(...)`) in 35 scripts. It has to run before any project import, so a helper can't hold it. The real fix is `python -m` or an installed package, which is a packaging decision.
- **Site-specific title and name normalisers**: `parsers/ogs.py` `normalize_text`, `parsers/mgs.py` and `parsers/cgs.py` `normalize_name`, `resolvers/vermont.py` `normalize_title`, `resolvers/scgs.py` `_normalize`, `resolvers/nebraska_csd.py` `normalize_name`. They share "lower-case, non-alphanumerics to spaces", but each adds its own site's rules: abbreviations, compass words, dropping "and", `7½` → `7.5`. A shared core would save one line per site.
- **`_squash` ×3** (`harmonize/llm.py`, `descriptions/pdf_dmu_llm.py`, `descriptions/extract_pdf_dmu.py`). These are one-liners that do different things: `lower` vs `casefold`, `\s` vs `\W`.
- **`_merge_baselines`** in `kgs_legend.py` and `csd_units.py`. Each heuristic is tuned to its layout. kgs uses a font-aware reach and joins with spaces; csd uses band overlap and joins with tabs.
- **`Line` dataclasses** in `kgs_legend.py`, `vgs_legend.py` and `extract_fgs_ofr80.py`. Two are near-copies of trivial bbox properties, and fgs's differs.
- **`_row_json`** in `kgs_legend.py` and `vgs_legend.py`. Each is four lines and adds its own extra attributes.
- **The extractors' `main()` CLIs**: kgs, vgs, fgs, csd and extract_pdf_dmu. The flags look alike, but the modes differ (`--key`, `--gis`, `--codes`, `--run-log`, `--cache`), so a shared parser builder would need a flag per mode.
- **Publisher scoping**: `group_units.resolve_publishers`, `borrow_descriptions.publishers_for` and `canonical_units.scope`. They mean three different things: a union of publishers; publishers filtered to ingested datasets; a SQL scope over unit groups.
- **The `units/*` dispatch tail**, `print(json.dumps(args.func(args), ...))`. It's two lines.
- **The claim loops in `download_worker.py` and `ingest_features.py`.** They run on different tables with different status machines, and `ingest_features.py`'s docstring says it copies the shape on purpose. With only two copies, the rule of three isn't met.
- **Inline `range(0, len(x), n)` batching** (10 places). These are readable two-liners. If they're touched, use `itertools.batched` (Python 3.12+) rather than a new helper.
- **`REVIEW_THRESHOLD` in `harmonize/__init__.py`.** It applies to the harmonisation score, not to extraction confidence, and the comment pointing at `extract_pdf_dmu` is enough to link them.
- **The NGMDB fact-page URL built in SQL**, `'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'`, in about 10 queries. A single definition would need a SQL function or a generated column, which means a migration. The URL doesn't change, so it isn't worth it. The Python copies are covered in [cluster 4](04_link_upserts.md).
- **ArcGIS "HTTP 200 with an error body" checks** in `arcgis_export._get_json` and `nebraska_csd.fetch_catalog`. They handle the error differently on purpose: a classified `Unresolvable` in one, a `RuntimeError` in the other.
- **`web/`.** The two `format.ts` files hold different helpers, and every API call already goes through `api/client.ts`. `bboxAreaKm2` mirrors Python's `bbox_area_km2` across a language boundary, and each points at the other.

## How the review was done

We searched for repeated shapes in `rocktalk/` and `web/src`: environment and engine set-up, HTTP calls, SQL upserts, subprocess calls, CSV writers, samplers and normalisers. For every candidate we read each copy and listed what differs. The sampling differences in cluster 7 were checked by running both implementations on the same input.
