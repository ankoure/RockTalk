# RockTalk

RockTalk gathers the geologic maps catalogued in the USGS
[National Geologic Map Database](https://ngmdb.usgs.gov/) (NGMDB) into one
queryable corpus. It crawls NGMDB's publication fact pages, follows each
record's links to the USGS and state geological survey sites that host the
data, downloads the GIS files, and reads every map's units and their
descriptions. An API then answers "what do the maps say about this area?"
for any bounding box, with each source reported in its own vocabulary.

The site is live at **https://rocktalk.andrewkoure.com**: anyone can explore the
map and click a polygon for its unit; a free account adds a box's report,
saved reports to download, and search across unit descriptions. The API is at
**https://rocktalk.andrewkoure.com/api**; its `/api/docs` pages and `/api/release`
are open, and data endpoints need a login token (`rocktalk/ops/login.py`) or an
API key.

## Support RockTalk

RockTalk is free to use, and nothing in it is sold. The maps belong to the
USGS and the state surveys that published them, and every result cites its
source map. Hosting (the API server, the map tiles and the data store) is
paid for by sponsors: if RockTalk is useful to you, please consider
[sponsoring it on GitHub](https://github.com/sponsors/ankoure). Limits on
the heavier features (large reports and exports) grow as sponsorship does.

## How it works

Two stores divide the work:

- **Postgres** (schema `rocktalk`) is the catalog: NGMDB records, crawled
  pages and links, file references, datasets with their bounding boxes, and
  map units with their descriptions.
- **S3** holds the bytes: original downloads under `raw/<sha256>/`, and one
  GeoParquet file per dataset under `features/dataset_id=<id>/`.

The API narrows a bbox to candidate datasets in Postgres, then reads only
those datasets' features from S3 with DuckDB.

The pipeline is a chain of scripts in `rocktalk/`, in one folder per group of
stages (see [Repository layout](#repository-layout)). Each reads from and
writes to Postgres, and the workers claim rows by status, so any stage can be
stopped and rerun.

| # | Stage | Script(s) | Result |
|---|---|---|---|
| 1 | Seed | `links/seed_ngmdb_items.py` | `ngmdb_item`: NGMDB catalog entries with GIS data |
| 2 | Crawl | `run_spiders.py` (Scrapy) | `page`, `metadata`, `link` from each fact page |
| 3 | Match | `links/match_fgs_catalog.py`, `match_mdeq_catalog.py`, `match_usgs_pubs.py`, `link_nebraska_csd.py`, `add_curated_links.py` | Links for records whose NGMDB link is missing, shared or dead |
| 4 | Resolve | `links/resolve_links.py` | `filereference` rows to download, or a `page.resolve_status` saying why there are none |
| 5 | Download | `ingest/download_worker.py` | Archives in S3, deduplicated by SHA-256 |
| 6 | Catalog | `ingest/backfill_datasets.py` | One `dataset` row per record |
| 7 | Ingest | `ingest/ingest_features.py` | GeoParquet per dataset; bbox and feature count; `map_unit` rows from description tables and sidecar files |
| 8 | Units | `ingest/tag_unit_columns.py`; `descriptions/extract_pdf_dmu.py`, `kgs_legend.py`, `vgs_legend.py`, `csd_units.py`, `indiana_aqsys.py`, `extract_fgs_ofr80.py` | Unit columns for unrecognised layouts; unit descriptions from PDFs, scans and Word documents |
| 9 | Harmonise | `units/harmonize_units.py` | GeMS GeoMaterial lithology and ICS age (Ma) per unit |
| | Unit groups | `units/group_units.py` | One publisher's occurrences of the same unit across neighboring sheets, grouped (#220): `unit_group`, `unit_group_member` |
| | Canonical text | `units/canonical_units.py` | One canonical description per text variant of a unit group (#221): `unit_text_variant`, `map_unit_canonical` |
| 10 | Triage | `links/triage_status.py` | `record_triage`: every record ends with a download or a reason it has none |
| | Terms | `publish/source_terms.py` | `dataset_terms`: each dataset's use terms (public domain, attribution, restricted, unknown) from its metadata and its publisher's website; see `docs/data_terms.md` |
| 11 | Tiles | `publish/build_tiles.py` | `tiles/features.pmtiles` in S3: the vector tiles the web app's map draws |
| | Serve | `api/`, `web/` | `GET /api/report`, `GET /api/units`; the web app |

Resolving (stage 4) is where most source-specific code lives: an ordered
chain of 37 resolvers in `rocktalk/rocktalk/resolvers/`, one per host or
repository type (ArcGIS, DSpace, ScienceBase, the USGS Pubs Warehouse, state
survey sites, ...), ending in a direct-file check, a content-type sniffer and
a generic HTML scraper. The ingester (stage 7) expands zip, tar and 7-zip
archives, recognises schema families (GeMS, NCGMP09, NPS GRI and several
publisher-specific layouts) in `ingest/detect_schema.py`, and picks the geologic
polygon layer. A database that holds many maps with one shared unit table
(Alaska DGGS DDS 24) is split into one dataset per map, so each map's codes
join only its own units. A package that names both a surficial and a bedrock
map of one area (a Minnesota County Atlas Part A) gets a dataset for each.

`units/unit_coverage.py` reports the project's acceptance metric: how many of a
dataset's feature unit codes join to a `map_unit` row, and how many of those
have a description.

## Repository layout

```
rocktalk/                 pipeline code (see the table above)
  links/                  seed, match and resolve records' links; triage (stages 1-4, 10)
    curated_links/        hand-researched links, one CSV per publisher
  ingest/                 download, catalog, ingest; schema detection, sidecars (5-7)
  descriptions/           unit descriptions from PDFs, scans, legends, Word documents (8)
  units/                  unit-code joins and coverage, harmonising, unit groups,
                          canonical text, seam matching, borrowed descriptions (9)
  publish/                use terms, map tiles and their schema, data releases (11)
  ops/                    workstation and AWS tools: .env, login, API keys, batch
                          runner, cost report, benchmarks, report jobs
  nlp/                    labelling loop and span models on unit descriptions
  rocktalk/               Scrapy project and shared library code
    spiders/              the NGMDB fact-page spider
    parsers/              HTML parsers for fact pages and publisher catalogs
    resolvers/            link resolvers, one module per host or repository type
  api/                    FastAPI app: bbox report, unit search
  harmonize/              lithology and age vocabularies and rules
  s3_cache.py, remote_zip.py, duckdb_s3.py   S3 access every stage shares
  run_spiders.py          the crawl (stage 2); run it from rocktalk/, beside scrapy.cfg
  migrations/             numbered SQL migrations for existing databases
  schema.sql              full schema for a fresh database
web/                      the web app: the public map, and login for reports and search (web/README.md)
tests/                    pytest suite; fixtures/ holds saved pages and sample tables
docs/                     design plan, runbook, deployment, per-source notes
Dockerfile, compose.yaml  API image and its Caddy front end
deploy/, terraform/       API deployment (see docs/deploy.md); deploy/labelstudio/ is the
                          hand-labelling stack (docs/nlp/labelstudio.md)
```

Run scripts by path from the repo root (`uv run python
rocktalk/ingest/ingest_features.py ...`). `rocktalk/` is the import root: code
imports `from ingest import detect_schema`, `import s3_cache`, and a script run
by path puts `rocktalk/` on `sys.path` first (`if __package__ in (None, "")`
at the top of its imports). pytest does the same through `pythonpath` in
`pyproject.toml`.

## Setup

You need:

- Python 3.13 (3.12 or later works) and [uv](https://docs.astral.sh/uv/)
- PostgreSQL, with the `uuid-ossp` and `pg_trgm` extensions available
- An S3 bucket, and AWS credentials that can read and write it
- Optional: `tesseract` to OCR scanned map sheets
- Optional: [tippecanoe](https://github.com/felt/tippecanoe) to build the map
  tiles (`apt install tippecanoe` on Ubuntu 24.04+)

```sh
uv sync
cp .env.example .env     # fill in CONNECTION_STRING, BUCKET_NAME, AWS_PROFILE, ...
set -a; . ./.env; set +a

psql "$CONNECTION_STRING" -c 'CREATE SCHEMA IF NOT EXISTS rocktalk'
psql "$CONNECTION_STRING" -f rocktalk/schema.sql
```

`.env.example` documents every setting. The scripts load `.env` themselves;
the `set -a` line is only so `psql` sees `CONNECTION_STRING`. `schema.sql`
already includes every migration. To upgrade an existing database, apply the
files in `rocktalk/migrations/` that it doesn't have yet, in order.

For the existing deployment, skip the copy. The settings are already in
Parameter Store (the batch runner reads them there), and
`rocktalk/ops/pull_env.py` writes them to one shared file for every checkout and
worktree:

```sh
uv run python rocktalk/ops/pull_env.py --profile <aws-profile>  # ~/.config/rocktalk/env, mode 600; links .env to it
uv run python rocktalk/ops/pull_env.py hook   # once: `git worktree add` links each new worktree's .env
uv run python rocktalk/ops/pull_env.py link   # an existing worktree, with no AWS call
```

It takes `CONNECTION_STRING`, `BUCKET_NAME` and `AWS_REGION` from
`/rocktalk-batch/*`, and nothing runner-only like `ROCKTALK_IN_AWS`. Lines
you add to the shared file yourself are kept on the next pull. A checkout
with its own `.env` file keeps it. The S3 cache is already shared:
`~/.cache/rocktalk-s3` by default, with one egress ledger for every checkout.

## Running the pipeline

Run the scripts from the repo root, except the spider, which needs
`rocktalk/scrapy.cfg` in its working directory:

```sh
uv run python rocktalk/links/seed_ngmdb_items.py
(cd rocktalk && uv run python run_spiders.py)

uv run python rocktalk/links/match_mdeq_catalog.py      # catalog matchers run before resolving
uv run python rocktalk/links/match_fgs_catalog.py
uv run python rocktalk/links/match_usgs_pubs.py
uv run python rocktalk/links/link_nebraska_csd.py
uv run python rocktalk/links/add_curated_links.py

uv run python rocktalk/links/resolve_links.py
uv run python rocktalk/ingest/download_worker.py
uv run python rocktalk/ingest/backfill_datasets.py
uv run python rocktalk/ingest/ingest_features.py
uv run python rocktalk/ingest/tag_unit_columns.py
uv run --group ocr python rocktalk/descriptions/extract_pdf_dmu.py --all
uv run python rocktalk/units/harmonize_units.py run
uv run python rocktalk/nlp/extract.py run --backend records:<model dir> --all   # docs/nlp/models.md
uv run python rocktalk/units/group_units.py run --all
uv run python rocktalk/units/canonical_units.py run --all

uv run python rocktalk/links/triage_status.py rollup
uv run python rocktalk/links/triage_status.py report
uv run python rocktalk/units/unit_coverage.py

uv run python rocktalk/ops/batch_run.py submit --name publish -- python rocktalk/publish/publish_release.py publish
```

The API doesn't read the tables and parquets these scripts write. It serves
a published data release (#192, docs/deploy.md "Data releases"), so their
work reaches the API and the map only when `publish_release.py publish`
runs. That command:

- snapshots the tables the API reads into a `release_<id>` schema;
- copies the parquets to keys nothing overwrites;
- builds that release's tiles with `build_tiles.py --schema`, at
  `tiles/<id>/features.pmtiles`, which CloudFront serves to the map;
- makes the release current.

`publish_release.py switch <id>` serves another release, or rolls back.
Nothing runs `publish` automatically: run it after an ingest batch or a
`harmonize_units.py` run (the map's colours come from the harmonised units).
The tile build needs tippecanoe, a few CPU cores and tens of GB of scratch
disk, and reads every parquet, so run it on the batch runner. To try a small
area without publishing, build tiles to a local file and point the API at
it:

```sh
uv run python rocktalk/publish/build_tiles.py --bbox=-73.6,41.2,-69.9,42.9 --out ma.pmtiles
TILES_PATH=ma.pmtiles uv run uvicorn rocktalk.api.main:app
```

Every script has `--help`. The workers take flags to scope a run to one
source, which matters when several people or sessions share a database:
`--publisher` and `--ngmdb-id` (download and ingest), `--url-regex`
(resolve and download), `--rerun-resolver NAME` (resolve), and
`--dataset-id`, `--reingest` and `--shard K/N` (ingest).

[`docs/next_steps.md`](docs/next_steps.md) is the full checklist, with the
acceptance checks for each stage. [`docs/sources/`](docs/sources/) has a
runbook and findings for each publisher that needed special handling.

### Diagnostics

| Command | What it does |
|---|---|
| `ingest_features.py --local archive.zip` | Dry-runs the ingester on a local archive: schema family, chosen layer, unit rows, bbox. No database or S3 |
| `triage_status.py probe <url>` | Classifies one URL the way the resolver chain would, without the database |
| `simulate_dispatch.py [--urls FILE]` | Counts links per resolver without running any of them |
| `bench_unit_search.py` | Times the `/units` search query on the current data release, in the database in `CONNECTION_STRING` |
| `fgdc_edom_report.py` | Reports how many FGDC metadata files enumerate their unit codes |

### LLM-assisted steps

`extract_pdf_dmu.py --llm auto` and `harmonize_units.py run --llm` can ask
Claude about the documents and units their rules can't read. Choose the
backend with `--llm-backend`:

- `api` calls the Messages API with `ANTHROPIC_API_KEY`, billed per token.
- `claude-code` runs headless Claude Code (`claude -p`) under your Claude
  Code login.

`extract_pdf_dmu.py` stops calling the model once `--llm-max-usd` is spent.

## API

Every endpoint is under `/api`; the web app (#191) takes the rest of the site,
and CloudFront sends only `/api/*` to the API. The API still answers its old
paths without `/api` on the box, for its own health check, but they don't
reach it through the site any more.

| Endpoint | Returns |
|---|---|
| `GET /api/report?minx=&miny=&maxx=&maxy=` | Every dataset that intersects the bbox, with feature counts per unit code; `&geometry=true` adds the features themselves, for boxes up to `REPORT_MAX_AREA_KM2` (1,000 km² by default) |
| `POST /api/reports`, `GET /api/reports/{id}`, `GET /api/reports`, `GET /api/reports/{id}/result` | Report jobs: the same report, run by the Lambda worker on the data release being served, and downloaded from S3 through a presigned link, or read through the API (`/result`, for the web app) (docs/deploy.md, "Report jobs") |
| `GET /api/units?q=` | Full-text search over unit descriptions, filtered by bbox, GeoMaterial or source |
| `GET /api/units/{id}/features` | One unit's polygons as GeoJSON |
| `GET /api/coverage` | Unit-code join coverage per dataset. Served only with `ENABLE_COVERAGE_ENDPOINT=1` |
| `GET /api/me` | Who the request's login token or API key belongs to |
| `GET /tiles/<release>/features.pmtiles` | The map's vector tiles, answered as HTTP range requests, with no credentials (built by `build_tiles.py`). Each data release has its own; `GET /api/release` gives the current one's as `tiles_url`. At the root, not under `/api`. In production CloudFront serves them from S3; the API's routes are for development |
| `POST /api/session/tiles` | Where the tiles need a login, the signed CloudFront cookies that tile requests need (docs/deploy.md, "Tiles behind a login"); otherwise 204. Off: the tiles are public |
| `GET /api/healthz`, `/api/readyz` | Liveness (the process is up), and readiness (Postgres and S3 answer; 503 if not). Route 53 watches `/api/readyz` and emails when it fails |
| `GET /api/docs`, `/api/redoc`, `/api/openapi.json` | The OpenAPI spec |

Data endpoints need either a login token, as `Authorization: Bearer <token>`
(users log in through Amazon Cognito; `rocktalk/ops/login.py` prints a token),
or an API key in the `X-API-Key` header. A user's first request with a token
creates their account. To run the API locally:

```sh
uv run python rocktalk/ops/api_keys.py create "laptop"    # prints the key once
uv run uvicorn rocktalk.api.main:app --reload
curl -H "X-API-Key: $KEY" 'http://localhost:8000/api/report?minx=-111.95&miny=33.40&maxx=-111.85&maxy=33.49'
```

`api_keys.py list` and `api_keys.py revoke` manage existing keys. After
changing an endpoint, regenerate the committed spec with
`uv run python -m rocktalk.api.openapi`; `tests/test_openapi.py` fails until
you do.

A push to `main` builds the API image and deploys it to EC2 behind Caddy.
[`docs/deploy.md`](docs/deploy.md) covers the infrastructure, settings,
first-time setup, login and API keys.

## Tests

```sh
uv run pytest
```

The suite runs offline against saved pages and sample tables in
`tests/fixtures/`, with no database, S3 or credentials. A few tests read
large sample files and are skipped unless you point them at a local copy:
`DMU_TEST_PDF_DIR` for PDF map sheets, `GEMS_SAMPLES_DIR` for GeMS archives.

## Development notes

- **New source:** add a resolver in `rocktalk/rocktalk/resolvers/` and
  register it in `RESOLVERS` in `resolve_links.py`. Order matters there:
  the first exclusive resolver that matches a URL ends the chain. Add tests
  with saved fixture pages and write up the source in `docs/sources/`.
- **Schema changes:** add `rocktalk/migrations/NNN_<name>.sql` for existing
  databases, and make the same change in `schema.sql` for fresh ones.
- **Dependencies:** `uv.lock` is written by uv 0.13.1, the version the
  Dockerfile pins. Older uv versions rewrite the lockfile format.
- **Crawling etiquette:** the crawler names itself in its User-Agent, with
  a contact address from `CRAWLER_CONTACT_EMAIL`. It obeys robots.txt and
  throttles per host. Sources behind CAPTCHAs, WAF blocks, login walls or
  robots.txt exclusions are recorded with that triage status, never worked
  around.

## Documentation

- [`docs/bbox_report_app_plan.md`](docs/bbox_report_app_plan.md): architecture and design decisions
- [`docs/next_steps.md`](docs/next_steps.md): setup checklist and pipeline runbook
- [`docs/deploy.md`](docs/deploy.md): deploying and operating the API
- [`docs/report_outputs.md`](docs/report_outputs.md): report exports (GeoPackage, GeoJSON, shapefile) and the summary page
- [`docs/nlp/schema.md`](docs/nlp/schema.md): the labelling scheme: the labels, their choices, the relation and the hard cases
- [`docs/nlp/labelstudio.md`](docs/nlp/labelstudio.md): the Label Studio project for hand labels: setup, daily use, backups and restore
- [`docs/nlp/models.md`](docs/nlp/models.md): trained models' files, the model pipeline step, write-back and serving records; [`docs/nlp/results.md`](docs/nlp/results.md) logs the runs
- [`docs/sources/`](docs/sources/): per-publisher notes and runbooks
- [`docs/openapi.json`](docs/openapi.json): the API's OpenAPI spec
- [`docs/prompts/file_dataset_issues.md`](docs/prompts/file_dataset_issues.md): the prompt used to file per-source triage issues

## License

The code is licensed under the [Apache License 2.0](LICENSE). `NOTICE`
holds the attribution that copies of the code carry forward. The licence
covers the code only:

- **Map data and unit descriptions** belong to the USGS and the state
  surveys that published them, under each publisher's own terms
  ([`docs/data_terms.md`](docs/data_terms.md)). RockTalk's licence doesn't
  change them.
- **Hand labels** (the spans, choices, relations and records in the
  training dataset) are licensed CC BY 4.0. Each row's text keeps its
  source's terms, and rows from CC BY-SA records keep that licence, labels
  included ([`docs/data_terms.md`](docs/data_terms.md), "The labels'
  licence").
- **Test fixtures** in `tests/fixtures/` are pages and sample files saved
  from publishers' sites for the tests. They remain their owners'.
- **PyMuPDF**, which the PDF readers in `rocktalk/descriptions/` and
  `rocktalk/ingest/sidecars.py` import, is licensed AGPL-3.0 or under a
  commercial licence from Artifex. Distributing RockTalk together with
  it brings that licence's terms.
