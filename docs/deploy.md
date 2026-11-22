# Deploying the API

The bbox report API (`rocktalk/api`) is served at https://rocktalk.gtfscast.com
from one EC2 instance (t4g.medium, Amazon Linux 2023, arm64) in us-east-1,
behind Caddy. Every data endpoint wants an API key in the `X-API-Key` header
(see [API keys](#api-keys)). Only `/healthz`, the `/map` page and the `/docs`
pages are open, and they serve no data.

| Piece | Where |
|---|---|
| AWS resources: the instance, its Elastic IP and security group, the DNS record, the ECR repository, the instance and deploy roles, and the box's settings | `terraform/`, with local state |
| Build and deploy | `.github/workflows/deploy-api.yml`. On a push to `main`, it builds the arm64 image, pushes it to ECR and runs `deploy/deploy.sh` on the box over SSM |
| Postgres | Crunchy Bridge, AWS us-east-1. The API connects as the read-only `rocktalk_api` role (`deploy/api_role.sql`); Terraform generates its password |
| Feature parquets | The S3 bucket, us-east-1. The API reads it with the instance's IAM role |
| Data releases | What the API serves: a `release_<id>` schema, parquet copies under `features/published/`, and `tiles/<id>/features.pmtiles`, made by `rocktalk/publish_release.py` on the batch runner (see [Data releases](#data-releases)) |
| Map tiles | Each release's own archive, built by `rocktalk/build_tiles.py` (see [Map tiles](#map-tiles)) |
| Batch runner | `terraform/batch_runner.tf`: an instance in us-east-1, stopped while idle, for corpus-wide pipeline passes; `rocktalk/batch_run.py` runs jobs on it (see [Batch runner](#batch-runner)) |
| Cost alerts | `terraform/cost_monitoring.tf`: a monthly budget and anomaly detection on spend tagged `project=rocktalk`, emailed through SNS; `rocktalk/cost_report.py` to look (see [Costs](#costs)) |

The box, Postgres and the bucket are all in us-east-1, so the API's reads
cost nothing in data transfer and never cross the internet. Scripts on a
workstation are another matter: everything they read from the bucket is
internet egress (see [S3 egress](#s3-egress)). There's no SSH: shell access
is through SSM sessions.

## How a deploy works

1. The workflow builds the `linux/arm64` image under QEMU and pushes `rocktalk-api:<short sha>` and `:latest` to ECR. It assumes the deploy role through GitHub's OIDC provider, and the role trusts only workflows on `main`. The match is on this repo's OIDC subject, which is in GitHub's immutable form: `repo:ankoure@50218177/RockTalk@771699367`, with owner and repo IDs, not `repo:ankoure/RockTalk`. Terraform has it as `github_oidc_subject_prefix`.
2. It finds the running instance tagged `Application=rocktalk-api`. Over SSM RunCommand, it sends `compose.yaml`, `deploy/Caddyfile` and `deploy/deploy.sh` from the same commit to `/opt/rocktalk`.
3. `deploy.sh` runs as root on the box:
   - It writes `/opt/rocktalk/.env` from Parameter Store: `/rocktalk-api/settings` and `/rocktalk-api/connection-string`.
   - It pulls the image. The ECR credential helper signs in with the instance role, so there's no `docker login`.
   - It runs `docker compose up --wait` and fails unless the API's health check passes.
   - It deletes older API images.

Each deploy replaces the API container and restarts Caddy, so expect about
15 s of downtime.

## Settings

The API reads the same `.env` as the scripts (`.env.example`), plus these:

| Variable | Default | Notes |
|---|---|---|
| `DUCKDB_MEMORY_LIMIT` | 80% of RAM | Terraform sets `1GB` (`duckdb_memory_limit`) |
| `REPORT_MAX_AREA_KM2` | `1000` | Largest bbox `/report?geometry=true` accepts. `0` turns the cap off |
| `REPORT_SUMMARY_MAX_AREA_KM2` | `250000` | Largest bbox `/report` accepts without geometry (counts and unit codes only). `0` turns the cap off |
| `DATA_RELEASE` | (unset) | Which [data release](#data-releases) to serve. Unset serves the current one; `live` serves the pipeline's own tables, to look at unpublished work in development; a release id serves that release |
| `RELEASE_TTL_S` | `30` | How long the API keeps its answer to "which release is current". A switch reaches every request within this many seconds |
| `TILES_KEY` | `tiles/features.pmtiles` | The PMTiles archive `/tiles/features.pmtiles` serves while no release is current. After that, the current release's archive is served |
| `TILES_PATH` | (unset) | Serve a local archive instead, for development |
| `FEATURES_BASE_URL` | `s3://$BUCKET_NAME` | Read the feature parquets from elsewhere, e.g. a local directory laid out like the bucket, for development |
| `ENABLE_COVERAGE_ENDPOINT` | off | `GET /coverage` costs about a minute of Postgres time, and `rocktalk_api`'s 30 s statement timeout stops it anyway |
| `SITE_ADDRESS` | (required by compose) | The API's domain name (`domain_name` in Terraform); Caddy gets its certificate |
| `API_MEM_LIMIT` | `3g` | The container's memory cap. Over it, Docker kills the API and restarts it |

On the box, `deploy.sh` rewrites `.env` on every deploy, so don't edit it
there. To change a setting, set it in Terraform, apply, and deploy:
`duckdb_memory_limit`, or anything else through `extra_api_env`, e.g.
`extra_api_env = { REPORT_MAX_AREA_KM2 = "500" }`.

Locally, wrap any `.env` value that contains `$` in single quotes; Compose
expands `$` in unquoted values.

## First-time setup

You need Terraform 1.10 or later, the `admin` AWS profile, `psql` and `gh`.
Terraform creates IAM roles, which PowerUserAccess can't.

### 1. Terraform

```sh
aws login --profile admin
cp terraform/terraform.tfvars.example terraform/terraform.tfvars   # fill in data_bucket, db_host from .env, and cost_alert_email
terraform -chdir=terraform init
terraform -chdir=terraform apply
```

AWS then emails `cost_alert_email` to confirm its subscription to the cost
alerts. Click the link, or no alert is delivered (see [Costs](#costs)).

The new box runs its first-boot setup (`terraform/user_data.sh`): Docker, the
compose plugin, the ECR credential helper and 2 GiB of swap. It takes a few
minutes. `deploy.sh` refuses to run until it has finished.

The DNS record goes in the Route 53 zone `route53_zone` (`gtfscast.com`).
Before creating it, plan checks that public DNS really uses that zone's
nameservers. Having a hosted zone isn't enough: `andrewkoure.com` has one, but
Vercel serves its DNS.

### 2. Database roles

Two login roles sit beside the Crunchy Bridge `postgres` superuser, which is
kept for admin work: creating roles and extensions. Its connection string is
in the Crunchy Bridge dashboard.

**`rocktalk_api`**, for the API. From the main checkout, with the admin
connection string in `$ADMIN_CONNECTION_STRING`:

```sh
psql "$ADMIN_CONNECTION_STRING" -f deploy/api_role.sql
psql "$ADMIN_CONNECTION_STRING" -v pw="$(terraform -chdir=terraform output -raw db_password)" <<'SQL'
ALTER ROLE rocktalk_api PASSWORD :'pw';
SQL
```

The role is read-only (`default_transaction_read_only`, SELECT grants only).
It cancels any query that runs past 30 s, and it can read tables that later
migrations create, whether `postgres` or `rocktalk_pipeline` runs them.
The password goes to psql as a variable and is never printed.

**`rocktalk_pipeline`**, for the scripts, batch runner jobs and agent
sessions. It owns the `rocktalk` schema and everything in it, so it reads,
writes and runs migrations there. It may also create schemas: each
[data release](#data-releases) is a schema of its own. It isn't a superuser:
it can't create roles or extensions, change server settings, or alter
anything outside the schemas it owns.
`/rocktalk-batch/connection-string` holds its connection string, and
`rocktalk/pull_env.py` copies it into the shared `.env`.

```sh
psql "$ADMIN_CONNECTION_STRING" -v ON_ERROR_STOP=1 -f deploy/pipeline_role.sql  # after api_role.sql
psql "$ADMIN_CONNECTION_STRING" -c '\password rocktalk_pipeline'   # prompts; sends only a SCRAM hash
```

Then store the connection string (the admin one, with
`rocktalk_pipeline:<password>` as the user) in
`/rocktalk-batch/connection-string`, as in [Batch runner](#batch-runner)
step 3, and run `uv run python rocktalk/pull_env.py pull`. Rotating the
password is the same two steps. The SQL is safe to re-run. Each table's
change of owner takes a brief exclusive lock, so run it while no job is
writing.

Apply `rocktalk/migrations/016_api_key.sql` too if the database predates it;
fresh databases get the `api_key` table from `schema.sql`.

If the Crunchy Bridge cluster only accepts listed IPs, add the box's address
(`terraform -chdir=terraform output -raw public_ip`, as a /32) to its
firewall rules.

### 3. GitHub and the first deploy

```sh
gh variable set AWS_DEPLOY_ROLE_ARN --body "$(terraform -chdir=terraform output -raw deploy_role_arn)"
gh workflow run deploy-api.yml
gh run watch
```

Caddy gets its certificate within a minute of starting. Then:

```sh
curl https://rocktalk.gtfscast.com/healthz
curl -H "X-API-Key: $KEY" 'https://rocktalk.gtfscast.com/report?minx=-111.95&miny=33.40&maxx=-111.85&maxy=33.49'
```

Open https://rocktalk.gtfscast.com/map. It asks for a key the first time
the API turns it down, and keeps it in that browser.

## Day to day

- **Deploying:** merge to `main`. The workflow runs when something in the image or the deploy files changes (see its `paths`). To deploy by hand, run `gh workflow run deploy-api.yml`.
- **Shell on the box:** `aws ssm start-session --target "$(terraform -chdir=terraform output -raw instance_id)"`. This needs the Session Manager plugin for the AWS CLI. For logs: `cd /opt/rocktalk && sudo docker compose logs -f api`.
- **Rolling back:** revert on `main`, or redeploy an older image from a session. ECR keeps the 20 newest:
  ```sh
  sudo bash /opt/rocktalk/deploy/deploy.sh us-east-1 /rocktalk-api <ecr_repository_url>:<short sha>
  ```
- **Changing a setting:** edit the Terraform variable, apply, then deploy.
- **Rotating the DB password:**
  1. Run `terraform -chdir=terraform apply -replace=random_password.db`.
  2. Rerun the `ALTER ROLE` command from step 2.
  3. Deploy.

  The running API fails to connect from step 2 until the deploy finishes.
- **Replacing the box** (a newer AL2023 AMI, or an edited `user_data.sh`):
  1. Run `terraform -chdir=terraform apply -replace=aws_instance.api`.
  2. Wait a few minutes for first-boot setup.
  3. Run the workflow.

  The Elastic IP and DNS record stay. Caddy gets a new certificate.
- **Migrations:** run them from your own machine as the admin role, as before. The API reads the current [data release](#data-releases), not the tables a migration changes, so it keeps answering while one runs. A migration that changes what the API reads reaches it with the next release.
- **Publishing the pipeline's work:** the API serves a [data release](#data-releases). New ingests, extractions and harmonize runs show up only after `publish_release.py publish`.
- **Running the stack locally:** `docker compose up --build`, with `SITE_ADDRESS=:8080` in a local `.env`, builds the image from the repo.

## Map tiles

The map draws geology from one PMTiles archive, not from the API's JSON
(#101). `rocktalk/build_tiles.py` builds it from every ingested dataset's
parquet and map units, with tippecanoe. It needs tippecanoe, a few CPU cores
and tens of GB of scratch disk, so it runs on the batch runner or a
workstation, never on the box. Runtime and size are in `docs/next_steps.md`.

Each [data release](#data-releases) has its own archive,
`tiles/<release>/features.pmtiles`, built from the release's own tables and
parquets (`build_tiles.py --schema release_<id>`). `publish_release.py`
builds and uploads it, and the API serves the current release's. So a
rebuild never replaces the archive an open map is reading.

`build_tiles.py --upload` on its own still writes
`s3://$BUCKET_NAME/tiles/features.pmtiles`. The API serves that archive only
while no release is current (`TILES_KEY`). To look at a build without
publishing it, write it locally and point `TILES_PATH` at it.

```sh
uv run python rocktalk/build_tiles.py --bbox -73.6,41.2,-69.9,42.9 --out ma.pmtiles
TILES_PATH=ma.pmtiles uv run uvicorn rocktalk.api.main:app
```

The parquets come through the shared S3 cache (see [S3 egress](#s3-egress)),
so a rebuild downloads only the datasets whose parquet changed, and none that
`ingest_features.py` wrote from the same machine.

The bucket stays private. `GET /tiles/features.pmtiles` answers the HTTP
range requests MapLibre's pmtiles protocol makes, one S3 range read each,
and wants the API key like every data endpoint; the map page sends it. Caddy
doesn't compress `/tiles/*`: the tiles are already gzipped, and re-encoding
a byte range would break it. When the current release changes, the archive
behind the URL changes with it. Its ETag changes too, so an open map notices
and starts over instead of mixing tiles from two archives. Responses carry
the release in an `X-Data-Release` header.

The instance role reads `tiles/*` as well as `features/*`
(`terraform/iam.tf`). On an existing deployment, `terraform apply` that
change before or with the first deploy that serves tiles; until then the
map says the tiles can't be loaded. Until a build is uploaded, it says they
haven't been built.

## Data releases

The API doesn't read what the pipeline is writing. It reads a **data
release**, a published snapshot that never changes (#192). Ingests, re-ingests,
extraction and harmonize runs, corpus-wide coverage scans and migrations all
work on the `rocktalk` schema and the parquets under `features/dataset_id=*/`.
The API answers from the release meanwhile. It neither slows down nor changes
its answers until the next release is made current.

A release is three things, all made by `rocktalk/publish_release.py`:

| Part | Where | What |
|---|---|---|
| Tables | schema `release_<id>` | Copies of the tables the API reads, from one REPEATABLE READ snapshot: the ingested `dataset` rows, their `map_unit` and `feature_unit_codes` rows, `map_unit_best` as a table, and the `map_unit_source_rank` function, with the same indexes. Also `parquet_manifest`, which lists the release's parquets |
| Parquets | `features/published/dataset_id=<id>/<etag>.parquet` | A copy of each dataset's parquet, made inside S3, so there's no egress. The key is the source's ETag, so a later re-ingest gets a new key and never overwrites a release's copy. A parquet an earlier release already copied is shared, not copied again. The release's `dataset.s3_feature_key` points at its copies |
| Tiles | `tiles/<id>/features.pmtiles` | Built from the release's own tables and parquets |

`rocktalk.data_release` (migration 023) lists the releases: their status
(`building`, `ready`, `failed` or `pruned`), when each was snapshotted and
served, row counts, and the commit that built it. The one with `is_current`
is served. For each transaction, the API puts that release's schema in front
of its `search_path`. `api_key`, `data_release` and pg_trgm's functions
still come from `rocktalk`, because a release doesn't hold them. The API
re-reads the current release every 30 s (`RELEASE_TTL_S`). Each request
resolves it once, so a switch can't land in the middle of a request.

Every JSON response carries the release that answered it (`release`), and
`GET /release` describes the one being served. Before any release has been
published, the API reads the `rocktalk` tables directly, as it did before
#192, and `release` is null. `/coverage` always reads `rocktalk`: it's a tool
for the pipeline.

### Publishing

Run it on the [batch runner](#batch-runner). The tile build reads every
parquet, which is free there and about 6 GB of egress from a workstation.

```sh
uv run python rocktalk/batch_run.py submit --name publish -- python rocktalk/publish_release.py publish
uv run python rocktalk/publish_release.py list
```

`publish` does, in order:

1. It records a `building` row.
2. It snapshots the tables into `release_<id>`.
3. It copies the parquets that changed since the last release.
4. It checks that the pipeline didn't change a released dataset meanwhile.
5. It builds and uploads the tiles.
6. It checks again, then grants `rocktalk_api` read access, marks the release `ready` and makes it current.

Options:

- `--no-switch` publishes without serving.
- `--tiles-from current` reuses the current release's archive instead of building one. That's for a release whose units changed but not their colours, because the colours come from each unit's harmonised lithology.
- `--allow-failures` publishes tiles without the datasets `build_tiles.py` couldn't read.

**When the pipeline is busy.** A dataset re-ingested or retagged while
`publish` runs would pair one version's parquet with another's rows. So the
publish fails and names those datasets:

- its row's status, key, feature count, unit column or `ingested_at` changed after the snapshot;
- or its parquet was written after the snapshot.

The failed release's schema is dropped, and its row says why. Publish again
once that work is done. The parquets already copied are reused, so a retry
costs only the tile build.

### Switching and rolling back

```sh
uv run python rocktalk/publish_release.py switch 20261122-153000
```

`switch` checks that the release has every table the API reads, that
`rocktalk_api` can read them, and that its tiles exist. Then it moves
`is_current`, and the API serves the release within 30 s. Rolling back is
the same command with an older release; `switch` prints the one to go back
to.

### Pruning

Each kept release costs the following:

| What | Cost |
|---|---|
| Postgres | About 250 MB, against the Crunchy Bridge plan's disk. Measured 2026-11-22: the ingested datasets' 68k map units are 91 MB plus 53 MB of indexes, `map_unit_best` as a table 74 MB, and `feature_unit_codes` 13 MB. The whole database was 309 MB |
| Tiles in S3 | About 1.2 GB, $0.03 a month |
| Parquets | Only those that changed since the release before it |

`prune` keeps the current release, the `--keep` newest others (default 2),
and any switched away from in the last hour. That covers an API process
still serving it, and a quick rollback. It drops the other releases'
schemas and tiles, and deletes parquet copies no kept release lists. Their
rows stay, marked `pruned`, because reports record the release that
answered them (#185). It refuses to run while a publish is running. Run it
from a workstation, because the batch runner's role can't delete objects:

```sh
uv run python rocktalk/publish_release.py prune --dry-run
uv run python rocktalk/publish_release.py prune --keep 2
```

### Setting up

Once per database:

1. As `postgres`, run `deploy/pipeline_role.sql` again. It now grants `rocktalk_pipeline` CREATE on the database, for the release schemas:

   ```sh
   psql "$ADMIN_CONNECTION_STRING" -v ON_ERROR_STOP=1 -f deploy/pipeline_role.sql
   ```

2. Apply `rocktalk/migrations/023_data_release.sql`, as `rocktalk_pipeline` or `postgres`.
3. Deploy the API. It keeps serving the `rocktalk` tables until a release is current.
4. Publish the first release. The `publish` command makes it current when it finishes.

The batch runner's role can already copy objects within `features/*` and
`tiles/*`. The API's instance role can already read both, so Terraform
doesn't change.

### Checked

On 2026-11-22, the API was run against a release in a local
`postgis/postgis:16-3.4` copy of the schema, as `rocktalk_api`, with
`publish_release.py` copying to a local folder. Another session held ACCESS
EXCLUSIVE locks on `rocktalk.dataset`, `map_unit` and `feature_unit_codes`,
as a migration would. Under that lock:

- `/release`, `/units` (also fuzzy), `/report`, `/features/at`, `/units/{id}/features` and `/units/{id}/extent` all answered from the release, in 0.06 s together.
- The same `/units` call with `DATA_RELEASE=live` waited until the lock was released.

The same run checked:

- a second publish of unchanged data copies no parquets;
- switching and rolling back;
- a re-ingest committed mid-publish fails the publish, and its schema is dropped;
- `prune` keeps and drops the releases described above.

## API keys

Keys are created on your own machine, with the admin `CONNECTION_STRING`.
Local development and the server share the database, so one key works
against both:

```sh
uv run python rocktalk/api_keys.py create "laptop"    # prints the key, once
uv run python rocktalk/api_keys.py list
uv run python rocktalk/api_keys.py revoke rt_AbC123  # prefix from `list`, or the id
```

- Only a key's SHA-256 hash is stored, so a lost key can't be recovered; revoke it and create another.
- The API caches each key check for 60 s, so a revoked key stops working within a minute.
- A request without a valid key gets a 401.
- The `/map` page keeps its key in the browser's localStorage. The "API key" button replaces the key, and saving an empty field forgets it.
- Interactive docs are at `/docs`. Use "Authorize" there to send a key.
- The OpenAPI spec is at `/openapi.json`. The repo keeps a copy in `docs/openapi.json` for client generation; regenerate it with `uv run python -m rocktalk.api.openapi` when an endpoint changes.

## Costs

Everything Terraform makes carries the tag `project=rocktalk` (its
`default_tags`). The AWS account is shared with other projects, so
`terraform/cost_monitoring.tf` watches the spend under that tag, not the
account's bill:

- **Budget** `rocktalk-monthly`: $50 a month (`monthly_cost_budget_usd`). It alerts when actual spend passes 80% of that, and when AWS forecasts the month going over.
- **Anomaly detection** `rocktalk-cost-anomaly`: it alerts when AWS sees unusual spend with an impact of $5 or more (`cost_anomaly_threshold_usd`), usually within a day.
- **Budget** `rocktalk-s3-egress-daily`: it alerts when the data bucket sends more than 25 GB to the internet in one UTC day (`s3_egress_daily_alert_gb`, about $2.25). That traffic is mostly pipeline scripts on a workstation: every object they read from the bucket is internet egress at $0.09/GB. Re-reads without a cache made it 174 GB on 2026-11-18 and 552 GB on 11-19 (about $60), unseen because the bucket wasn't tagged yet. Budgets refresh a few times a day, so the alert comes hours after the fact.

Both publish to the SNS topic `rocktalk-cost-alerts`, which emails
`cost_alert_email`. Nothing is delivered until the confirmation email AWS
sends after the first apply has been clicked. To check that alerts arrive:

```sh
aws sns publish --profile admin --subject "RockTalk cost alert test" --message test \
  --topic-arn "$(terraform -chdir=terraform output -raw cost_alerts_topic_arn)"
```

To see the spend:

```sh
uv run python rocktalk/cost_report.py              # the last 3 months, 14 days of egress
uv run python rocktalk/cost_report.py --months 12 --egress-days 30
```

It prints the tagged spend per month and this month's by service, S3 data
transfer to the internet per day, the budget's state and its forecast for the
month, and whether the data bucket is tagged. The egress table is split by
the project tag instead of filtered on it, so an untagged bucket's egress
still shows. Each run makes two Cost Explorer calls, which AWS bills at $0.01
each; `--egress-days 0` skips the second.

What the tag counts:

- `project` has to be an active cost-allocation tag, and it is. Activation is account-wide, and rail-archiver's Terraform owns it, so don't add an `aws_ce_cost_allocation_tag` here.
- Cost Explorer shows a tag's spend about a day after the tag is applied, and doesn't count spend from before it.
- The data bucket isn't in Terraform, so it is tagged by hand, once:

  ```sh
  aws s3api put-bucket-tagging --profile admin --bucket "$BUCKET_NAME" \
    --tagging '{"TagSet":[{"Key":"project","Value":"rocktalk"}]}'
  ```

  This replaces the bucket's whole tag set; the bucket had no tags before. If the tag goes missing, `cost_report.py` warns and prints this command with the bucket's other tags kept. Tag anything else made outside Terraform the same way.

Expected AWS spend, at us-east-1 on-demand prices:

| Item | Per month |
|---|---|
| EC2, t4g.medium | $24.50 |
| Public IPv4 address (the Elastic IP) | $3.65 |
| EBS, 30 GB gp3 | $2.40 |
| S3, about 200 GB of downloads, parquets and tiles | about $4.50, plus requests |
| ECR, up to 20 images | under $1 |
| Data out to the internet (map tiles, reports) | $0.09/GB beyond the 100 GB a month the whole account gets free |
| S3 data out to a workstation (scripts reading the bucket; see [S3 egress](#s3-egress)) | $0.09/GB; capped at 25 GB, about $2.25, a day. 726 GB (about $65) on 2026-11-18/19, before the cap |
| [Batch runner](#batch-runner), stopped while idle: 100 GB gp3 and an Elastic IP | $11.65, plus about $0.65 an hour while a job runs |
| **Total** | **about $48**, plus runner hours and workstation egress |

Outside AWS, and not in the budget:

- **Postgres** is a fixed-price Crunchy Bridge plan, billed by Crunchy Data. Check its dashboard.
- **LLM passes** (`harmonize_units.py`, `extract_pdf_dmu.py --llm`) run on the Claude Code login with `--llm-backend claude-code`, so the plan's flat price and usage limits apply. Each run reports what its calls would cost on the API (`llm_api_equivalent_usd` from `harmonize_units.py`, `llm_usd` from `extract_pdf_dmu.py`), and `extract_pdf_dmu.py --llm-max-usd` (default $5) stops a run at that amount.
- **GitHub Actions:** the repo is private, so deploy builds (about 7 minutes each under QEMU) use the account's included minutes. GitHub's default $0 spending limit stops builds, not bills, when the minutes run out. If that limit has been raised, the builds are billed.

## S3 egress

Every object a script on a workstation reads from the bucket is internet
egress, billed at $0.09/GB. The bucket holds about 200 GB, but nothing used
to cache: each run, worktree, retry and dataset sharing an archive downloaded
it again, which came to 726 GB on 2026-11-18 and 11-19, about $65.
`rocktalk/s3_cache.py` is now the read path for every script:

- **One cache for every worktree**, `~/.cache/rocktalk-s3` (`ROCKTALK_S3_CACHE`). Each object is downloaded once, and a script gets a hard link to it in its own temp folder. Raw downloads are named by their sha256, so a cached one needs no request at all. Parquets and tiles change, so they are revalidated with a conditional GET on their ETag: a request, but no bytes, when they haven't changed. `ingest_features.py` and `download_worker.py` put what they upload into the cache as well.
- **Only the PDFs out of a zip.** `extract_pdf_dmu.py` and `vgs_legend.py` look for pamphlets and plates inside a dataset's GIS zips. They now read just the PDF members, with Range requests from the zip's central directory, instead of downloading the whole archive. The 11-19 `--all` run downloaded 58 GB of whole zips this way, some of them 2–4 GB atlas DVDs. For USGS M-265DM, a 700 MB zip with 100 MB of PDFs, a run now costs 201 MB instead of 799 MB, and a second run costs nothing.
- **A size cap** of 40 GB (`ROCKTALK_S3_CACHE_GB`) and a free-disk floor of 20 GB (`ROCKTALK_S3_MIN_FREE_GB`). The least recently used files go first; parquets and tiles are never evicted.
- **A daily egress cap**: 25 GB per UTC day, for all worktrees together (`ROCKTALK_S3_DAILY_GB`). Every byte pulled from S3 is charged to a ledger in the cache folder before it is read; cache hits cost nothing. A download past the cap stops the script with a message saying so. To go past it, set `ROCKTALK_ALLOW_EGRESS=1` on the command line of that one run, never in `.env`. The ledger records it.

```sh
uv run python rocktalk/s3_cache.py stats    # egress per day, today's by worktree and script, the cache's size
uv run python rocktalk/s3_cache.py prune    # evict down to 90% of the cap now
```

An API run on a workstation reads parquets and tiles from S3 too. Mirror
them into the cache first, and point the API at the mirror. `sync` lists the
prefixes once and downloads only what changed. The current
[release](#data-releases) reads its parquet copies under
`features/published/` and its own tiles; with `DATA_RELEASE=live` it reads
the pipeline's parquets, `features/dataset_id=*`, instead:

```sh
uv run python rocktalk/publish_release.py list                     # the current release's id
uv run python rocktalk/s3_cache.py sync features/published/ tiles/<id>/
FEATURES_BASE_URL=~/.cache/rocktalk-s3/objects/$BUCKET_NAME \
TILES_PATH=~/.cache/rocktalk-s3/objects/$BUCKET_NAME/tiles/<id>/features.pmtiles \
  uv run uvicorn rocktalk.api.main:app
```

Corpus-wide passes read far more than the cap: a full re-ingest,
`extract_pdf_dmu.py --all`, `unit_coverage.py --refresh` over everything,
`fgdc_edom_report.py --corpus`. Run them on the [batch runner](#batch-runner),
in us-east-1, where S3 reads are free. AWS alerts as well when the bucket
sends more than 25 GB to the internet in a day (see [Costs](#costs)), which
also catches branches that predate the cache.

The first time, adopt `build_tiles.py`'s old parquet folder by hard link, so
the cache needn't download those 5.7 GB again:

```sh
uv run python rocktalk/s3_cache.py import-parquet-cache ~/.cache/rocktalk-parquet
rm -r ~/.cache/rocktalk-parquet    # the cache keeps its own links
```

## Batch runner

Corpus-wide passes run on an instance in us-east-1
(`terraform/batch_runner.tf`), where reading the bucket costs nothing. It is
stopped while idle. `rocktalk/batch_run.py` does the rest:

1. Starts it.
2. Ships the checkout's code through `s3://$BUCKET_NAME/batch/jobs/<id>/`.
3. Runs the command under systemd as user `rocktalk`.
4. Follows the log.

The box powers itself off 20 minutes after its last job
(`batch_idle_minutes`).

```sh
uv run python rocktalk/batch_run.py submit -- python rocktalk/extract_pdf_dmu.py --all --no-ocr
cd rocktalk && uv run python batch_run.py submit --name utah -- \
    python ingest_features.py --reingest --publisher '%Utah%' --shard 0/4
uv run python rocktalk/batch_run.py list
uv run python rocktalk/batch_run.py logs <id> -f
uv run python rocktalk/batch_run.py fetch <id>    # its review/ outputs, into review/batch/<id>/
uv run python rocktalk/batch_run.py journal <id>  # its systemd journal, if its log never reached S3
uv run python rocktalk/batch_run.py stop          # now, rather than after the idle timer
```

`submit` gives up following a job that hasn't written its `status.json` to
S3 within 15 minutes. That happens when the box can't reach S3 or Parameter
Store; `journal` reads the job's journal over SSM instead.

- **What a job runs.**
  - **The code:** the checkout's tracked files as they are on disk, uncommitted changes included. Untracked `.py` and `.sql` files under `rocktalk/` and `tests/` go along too. Nothing ignored is shipped, and no untracked file that looks like a secret.
  - **Where:** the same folder relative to the checkout as on the workstation, after `uv sync --frozen --group ocr`.
  - **Settings:** a `.env` built from Parameter Store. `/rocktalk-batch/settings` comes from Terraform (`BUCKET_NAME`, `ROCKTALK_IN_AWS=1`, the cache folder); `/rocktalk-batch/connection-string` is the database. S3 is read with the instance role.
- **What stays.**
  - `review/` is one folder on the runner that every job shares, so `extract_pdf_dmu.py --all` resumes from its run log. `fetch` brings a job's new `review/` files back.
  - The S3 cache (40 GB) keeps archives from one job to the next.
  - Job folders are deleted after 7 days.
- **Scoping.** The runner works on the same live database as every session. Scope runs with `--publisher`, `--dataset-id` and `--shard` as you would locally.
- **LLM passes** (`--llm-backend claude-code`) need the workstation's Claude Code login. Run the rules-only pass on the runner, `fetch` its run log, then run the LLM locally with `--llm auto --run-log review/batch/<id>/review/pdf_dmu_runs.jsonl`. Only the datasets that still need it are read, through the cache.
- **Cost.** The `m7g.4xlarge` (16 vCPU, 64 GB) costs about $0.65 an hour while it runs. Stopped, the 100 GB disk and the Elastic IP cost about $11.65 a month. It carries the project tag, so it counts in the budget.

One-time setup, from the main checkout's Terraform state. Creating the role
needs the admin profile.

1. Run `terraform -chdir=terraform apply -var aws_profile=admin`. It adds the instance, its role, security group and Elastic IP, and `/rocktalk-batch/settings`. The first boot takes about a minute; it installs tesseract, tippecanoe, GDAL, AWS CLI v2, uv and Python 3.13. The aws CLI comes from AWS's own package, not the snap, because snaps refuse users whose home is outside `/home`.
2. Allow `terraform -chdir=terraform output -raw batch_public_ip` (/32) in the Crunchy Bridge firewall, as for the API box.
3. Store the pipeline's connection string (`rocktalk_pipeline`'s; see [Database roles](#2-database-roles)) where the runner reads it, without it appearing on a command line:

   ```sh
   (umask 077; sed -n 's/^CONNECTION_STRING=//p' .env | tr -d '\n' > /tmp/rocktalk-cs)
   aws ssm put-parameter --profile admin --name /rocktalk-batch/connection-string \
     --type SecureString --overwrite --value file:///tmp/rocktalk-cs
   rm /tmp/rocktalk-cs
   ```

   Terraform doesn't manage this parameter. If it managed a SecureString, it would copy the value into the local state on every refresh.
4. Check it: `uv run python rocktalk/batch_run.py submit --name check -- python rocktalk/batch_run.py check`. On the runner, `check` reports `ROCKTALK_IN_AWS`, the tools (tippecanoe, tesseract, ogr2ogr, ocrmypdf, aws), a database query, and an S3 read through the cache that charges nothing to the egress ledger. It exits 1 if any of them fails.

Set up on 2026-11-20: instance `i-03662448ab0b6424f`, Elastic IP 54.87.154.3, allowed in the Crunchy Bridge firewall.

## Measured

These were measured on 2026-11-19 with the stack in local Docker, reading S3
and Crunchy Bridge over a home connection, so EC2 should be faster.

| Request | Time | Response |
|---|---|---|
| `/report`, small Phoenix bbox | 1.1 s cold, 0.12 s warm | 2.6 KB |
| `/report`, 182 km² over Boston | 6.0 s cold | 6.1 MB, 2.3 MB gzipped |
| `/report`, 914 km² over Boston (under the cap) | 11.5 s | 71 MB, 8,095 polygons; container peaked at 1.6 GB |
| `/units?q=glacial till` | 0.3 s | 22 KB |

After #101, measured on 2026-11-19 with the API on a workstation, reading
S3 over a home connection, before and after `sort_feature_parquets.py`:

| Request | Unsorted parquets | Sorted parquets | Response |
|---|---|---|---|
| `/report`, 182 km² over Boston, counts only | 6.8 s cold, 1.6 s warm | 2.5 s cold, 0.37 s warm | 5.6 KB |
| `/report`, Massachusetts (-73.5, 41.2, -69.9, 42.9) | | 5.3 s cold | 25 KB, 13 datasets |
| `/report`, 1° × 1° over Phoenix (10,300 km²) | | 10 s cold, 2.7 s warm | 168 KB, 39 datasets |
| `/features/at`, a click | 1.3 s | 0.46 s | 6 KB |
| `/report?geometry=true`, Boston | | 0.5 s (local copy) | 6.1 MB |
| `/units/{id}/extent` | | 0.12 s (local copy) | |

Cold times are mostly S3 reads over the home link; on the box they're
in-region. The deployed API (before #101) answered the Boston box in 2.8 s
on the sorted files, against 6.0 s before, since its reads got smaller too.

`/units`'s query on its own, in Postgres, is what #11's acceptance (p95 under
500 ms on the full corpus) is about. `uv run python
rocktalk/bench_unit_search.py` times it on a fixed set of searches with
EXPLAIN ANALYZE and exits 1 above that. On 2026-11-19, with 28k units in
1,169 ingested datasets and another heavy query running, p95 was 264 ms and
the slowest search (`sand`, 6,000 matches) 381 ms. Broad terms grow with the
corpus, so re-run it after big loads.

The image is 496 MB compressed. It carries every pipeline dependency (the
venv is 1 GB); an `api` dependency group would slim it down and speed up the
QEMU build.

## Not done yet

- **Uptime monitoring.** Nothing watches `/healthz` or the box, and nothing alerts when the API is down. Only costs are watched (see [Costs](#costs)).
- **Per-key usage.** The access log doesn't record which key made a request, and keys have no quotas.
- **Rate limiting.** Stock Caddy has none (it needs the `caddy-ratelimit` plugin and a custom build), so the bbox cap is the only guard on load.
- **Faster builds.** The arm64 image builds under QEMU on an x86 runner, as rail-archiver's does; an arm64 runner would be faster.
- **Publishing is manual.** Nothing publishes a [data release](#data-releases) after an ingest batch or a harmonize run; run `publish_release.py publish` on the batch runner by hand.
- **CDN invalidation.** `switch` doesn't invalidate CloudFront yet (#183). Each release's tiles have their own key, so tiles requested by release need no invalidation; only a fixed URL such as `/tiles/features.pmtiles` would.
