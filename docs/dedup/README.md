# Consolidating duplicated code

Three reviews of duplicated and near-duplicated code. Each file below covers one cluster:

- every copy and what differs between them;
- a proposed shared helper and where it goes;
- the decisions to make before merging the copies;
- the steps, the tests, and when the work is done.

| Review | At commit | Clusters | State |
|---|---|---|---|
| First, December 2026 | `6afcd19` | 1–8 | all implemented |
| Second, December 2026 | `1bee7a4` | 9–22 | see [the second review](#second-review-clusters-922) |
| Third, December 2026 | `cf6f372` | 23–26 | 23 implemented, 24–26 proposed; see [the third review](#third-review-clusters-2326) |

Line numbers are as of each review's commit and will drift, so each one comes with the name of its function.

## First review: clusters 1–8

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

## Second review: clusters 9–22

Done after clusters 1–8 landed, looking for what was left. Six of the fourteen are a helper that exists and isn't used everywhere (11, 13, 14, 16, 18, 19).

| # | Cluster | What we found | Effort | Main payoff | State |
|---|---|---|---|---|---|
| 9 | [Label Studio results](09_label_studio_results.md) | 4 parsers of one `result` list; 2 copies of "which annotation counts" | M | The UTF-16 offset fix reaches model scoring | implemented |
| 10 | [Thickness → metres](10_thickness_parsing.md) | 3 length grammars; 2 parsers that disagree | M | The dataset and the stored record agree on a thickness | implemented |
| 11 | [Unit codes from feature attrs](11_feature_unit_codes.md) | Helper exists; 2 extractors re-implement it | S | csd_units matches the unit column in any case | implemented |
| 12 | [Catalog resolvers' match loop](12_catalog_match_loop.md) | 9 copies of the loop, 3 of a lazy fetch | S–M | About 120 lines (none in the end; the rule is written once) | implemented |
| 13 | [Extension of a URL or name](13_raw_extension.md) | 11 copies beside `direct_file.py` | S | `file_type` capped at its column width everywhere | implemented |
| 14 | [Review CSVs](14_review_csv.md) | ~12 writers, ~10 readers; a private helper pair | S | borrow's `apply-review` reads a file saved by Excel | implemented |
| 15 | [Fake HTTP in tests](15_test_fake_http.md) | `FakeResponse` in 22 test files | M | About 300 lines (155; the route servers stay) | implemented |
| 16 | [A map's citation](16_map_citation.md) | 2 formatters with different output | S | Popup, report and exports cite a map the same way | implemented |
| 17 | [The commit of a run](17_git_commit.md) | 4 copies; 1 knows the batch runner | S | Provenance names a commit on the runner too | implemented |
| 18 | [HEAD probes and redirects](18_http_probes.md) | Helper exists; 2 re-do it; 5 probes | S | One rule for "a 200 that is an error page" | implemented |
| 19 | [The links on a page](19_page_links.md) | ~17 loops; kgs has the generator | S–M | The skip list written once | implemented |
| 20 | [pg_trgm trigrams](20_trigrams.md) | 2 copies | S | One Python stand-in for `pg_trgm` | implemented |
| 21 | [Lookups in `api/unit_groups.py`](21_unit_group_lookups.md) | 3 functions with one body | S | About 20 lines | implemented |
| 22 | [Web: busy/error actions](22_web_actions.md) | 4 copies; the "ignore this error" test 5 ways | S | A new button gets the sign-out rule | implemented |

### Order

Ranked by payoff against effort, as numbered. They are independent, except:

- **12, 13, 18 and 19** all edit resolvers. They touch different functions, but land them one at a time.
- **15** is easier after 18: the probes' tests then share one HEAD fake.
- **9 and 10** both edit `nlp/build_dataset.py`, in different sections.

Clusters 16 and 20 have two copies each. They are here because each tracks one outside definition (what users see; what Postgres computes), not because of their size.

### Considered and rejected (second review)

- **`run_dataset`** in `csd_units.py`, `vgs_legend.py` and `extract_pdf_dmu.py`. The name is shared; the algorithms aren't (the best file for a dataset; the best row per code across sheets).
- **The `x0`/`y0`/`x1`/`y1` properties**, now on five dataclasses (`Row` and `LegendBox` in `extract_pdf_dmu.py`, `Line` in `kgs_legend.py`, `Box` and `Line` in `vgs_legend.py`). A mixin would need a hook for `bbox` against `rect`, to save 60 lines that can't go wrong.
- **The `links/match_*` and `link_nebraska_csd.py` scaffolds.** What they shared (the upserts) went to `pipelines.py` in cluster 4. What is left is `--dry-run`, logging and a different match in each.
- **The three `flush()` closures in `ingest/sidecars.py`.** Each ends a different legend layout's entry.
- **`percentile`** in `ops/bench_report.py` and `ops/bench_unit_search.py`; **`_parse_shard`** in `extract_pdf_dmu.py` and `ingest_features.py`; **`result_key` / `status_key`** in `api/report_job.py` and `ops/report_jobs.py`. Two copies each, two to eight lines; the last pair is commented as a mirror, and `ops/` doesn't import the API.
- **`_int_or_none`** in `links/resolve_links.py` and `links/seed_ngmdb_items.py`. One swallows a bad value, the other raises.
- **`length_bucket`** in `nlp/order.py` and `nlp/score.py`. Different edges for different purposes (ordering a labelling batch; breaking down scores).
- **`nlp/order.is_public` and `nlp/terms.is_public`.** The first reads a task and calls the second.
- **`group_code_units` and `group_feature_codes`** in `api/search.py`. They already share `_codes_by_dataset` and `_units_by_dataset`; each body is one expression.
- **`release_tiles` in `api/main.py`** repeats `_release_id`'s try/except once. Fix it in passing.
- **The engine and session set-up still written by hand** (`simulate_dispatch.py`, `report_outputs.py`, `cost_report.py`, the API). Cluster 2 decided each of these; nothing has changed.
- **Everything the first review rejected** was looked at again. None has gained a third real copy.

## Third review: clusters 23–26

Done after clusters 9–22 landed. Most of what it turned up had been decided by the first two reviews; those are listed under "raised again" below, so the next review doesn't raise them a third time. Four clusters are new. One (25) is a helper that exists and isn't used everywhere.

| # | Cluster | What we found | Effort | Main payoff | State |
|---|---|---|---|---|---|
| 23 | [Joining wrapped lines across a hyphen](23_line_joins.md) | 10 loops, 2 opposite rules | S–M | One stated rule for a hyphen at a line break | implemented: 7 of 10 loops; each extractor kept its rule |
| 24 | [Extractors' JSON result and run log](24_extractor_output.md) | 6 output tails, 3 run logs; 1 extractor outside the egress cap | S | `indiana_aqsys` gets `exit_on_cap` | proposed |
| 25 | [Hand-edited CSVs in `links/`](25_links_csv.md) | Helper exists; 2 readers don't use it | XS | A file saved by Excel loads | proposed |
| 26 | [Web: loading when the page opens](26_web_loads.md) | 4 effects with their own cancel and state | S–M | `AccountPage` gets the sign-out rule | proposed |

### Order

25 first: it is a few lines and uses a helper that exists. Then the `exit_on_cap` line of 24, which stands alone. 23 is done; it kept each extractor's rule, so the question about stored text is still open. The four are independent; 23 and 24 both edit the extractors in `rocktalk/descriptions/`, in different functions.

### Fix in passing

Too small for a file of their own. Each has two copies.

- **`ingest/download_worker.py`**: the publisher and URL-regex scope (`CAST(:publisher AS TEXT) IS NULL OR EXISTS (...)`, about eight lines of SQL) is written in the claim query (`:237`) and in the deferred-files query (`:565`). A module constant keeps the two in step.
- **`tests/`**: `_duck()` in `test_api_features.py:32` and `test_report_outputs.py:30`; `_square()` in `test_api_features.py:42`, `test_report_jobs.py:115` and `test_tiles.py:266`. They can move to `conftest.py`.
- **`web/src/explore/ExplorePage.tsx`**: `askSignIn` (`:268`) and the "box too large" branch of `runReport` (`:292`) both abort the request and reset the same five pieces of state.
- **`ingest/tag_unit_columns.py:668`** and **`publish/build_tiles.py:902`** call `create_engine(connection)` on a value from `connect.require_env`; `connect.engine()` does both.

### Raised again, and still rejected

The third review proposed each of these before reading the earlier decisions. Nothing about them has changed.

- **The "run as a script" shim**, now in 43 scripts (35 at the first review). Still a packaging decision.
- **The `x0`/`y0`/`x1`/`y1` properties** on `Row` and the three `Line`s. Rejected twice.
- **A shared `main()` or parser for the extractors**, and **`_row_json`** (now in kgs, vgs, fgs_county and indiana_aqsys). [Cluster 24](24_extractor_output.md) takes only the part after the modes.
- **The `links/match_*` scaffolds**, including a `link_seed()` wrapper around `upsert_page` + `upsert_link`. The pair is two calls in five places.
- **The `units/*` subcommand layout and dispatch tail**, and shared scope flags (`--publisher` is exact in some, `ILIKE` in seam_match, repeatable only in group_units).
- **`percentile`** and **`result_key` / `status_key`** in `ops/`.
- **The engine and session set-up written by hand**: `simulate_dispatch`, `report_outputs`, `cost_report`, `report_jobs`, `batch_run`'s preflight, the API's three ternaries, and the module-level `load_dotenv()` calls. [Cluster 2](02_env_connections.md) decided each.
- **`csv.DictWriter` in `units/`**: `harmonize_units.write_review`, seam_match's `Writer`, and the stdout writers. [Cluster 14](14_review_csv.md) left them alone on purpose.
- **A shared "delete my rows" for the `map_unit` writers.** [Cluster 5](05_map_unit_writers.md) keeps each DELETE policy in its own function; fgs_county's also takes untagged rows.
- **A `get_ok()` for `session().get(...)` + `raise_for_status()`** in about 25 resolver sites. [Cluster 1](01_resolver_http_session.md) chose not to add an abstraction over the session; it would save one line a site, and the sites that branch on 404 or 403 first couldn't use it.
- **The NGMDB fact-page URL built in SQL.**

### Considered and rejected (third review)

- **The catalog resolvers' `match_record`, `parse_catalog` and `is_catalog_url`** (gsa_alabama, mn_dnr_cga, indiana_dnr, mgs, scgs, ogs, cgs). What they share went to `match_seeds` and `FetchedCatalogResolver` in [cluster 12](12_catalog_match_loop.md); the rest is each site's rules.
- **`needs_ocr`** in `csd_units.py` and `extract_pdf_dmu.py`. Different tests on purpose: a word count for the whole file; the share of pages with few words.
- **`stratified_sample`** in `harmonize/evaluate.py` and `borrow_descriptions.py`. Different strata and quotas; both call `sampling.allocate` and `draw`.
- **`s3_client`** in `api/reports.py` and `connect.py`. The API's signs with SigV4 for presigned URLs.
- **The AWS region default**, `os.getenv("AWS_REGION") or "us-east-1"`, in six places; two also read `AWS_DEFAULT_REGION`. One short expression, split across the API's images and `ops/`.
- **`detect_schema.FAMILIES`** and the Arrow schemas in `api/outputs.py`. They are tables already; rows that look alike are data.
- **The table copies in `publish/publish_release.py`.** Each has its own `LIKE` options and `WHERE`; a helper would take the SQL as arguments.
- **`terraform/`**: the CloudWatch alarms, the three ingress rules, the budget notifications. Each block has its own description and thresholds; `for_each` over a map would be harder to read.
- **`ReportsPage`'s list load and `useReportJob`** (see [cluster 26](26_web_loads.md)): the first keeps a list on error and polls; the second is a hook already.

## How the review was done

**First review.** We searched for repeated shapes in `rocktalk/` and `web/src`: environment and engine set-up, HTTP calls, SQL upserts, subprocess calls, CSV writers, samplers and normalisers. For every candidate we read each copy and listed what differs. The sampling differences in cluster 7 were checked by running both implementations on the same input.

**Second review.** Two scans over `rocktalk/`: functions with the same name in more than one file, and functions whose bodies are the same once names and literals are blanked; then a seven-line sliding window over every file for repeated blocks. Each hit was read in full, with its callers. `web/src` and `tests/` were searched by hand for repeated fetch, error and fake-response code. No tests were run for the review.

**Third review.** The same two scans (same-named functions; a six-line sliding window over lines with literals blanked) over `rocktalk/`, `web/src`, `terraform/` and `tests/`, then a read of each family of parallel scripts: the `descriptions/` extractors, the `units/` commands, the `links/` scripts and the resolvers. It was done without reading this folder first, which is why so much of it repeats earlier decisions. The insides of `extract_pdf_dmu.py` and the tests were only scanned. No tests were run.
