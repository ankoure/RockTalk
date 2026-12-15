# Deploying the API

https://rocktalk.gtfscast.com is one CloudFront distribution (see
[CloudFront](#cloudfront)):
- the web app (`web/`), from its own S3 bucket (see [Web app](#web-app));
- the map's tiles, from the data bucket;
- the bbox report API (`rocktalk/api`) under `/api`, from one EC2 instance
  (t4g.small, Amazon Linux 2023, arm64) in us-east-1, behind Caddy.

People use the web app with an account they make there (see [Login](#login)),
and never handle a key. Every data endpoint wants either a login token
(`Authorization: Bearer`) or an API key in the `X-API-Key` header, for scripts
(see [API keys](#api-keys)). Only `/api/healthz`, `/api/readyz`, the
`/api/docs` pages and the tiles are open. The tiles hold each polygon's unit
code, classification, GeoMaterial key and age; the attributes and
descriptions stay behind the login. The API's old paths without `/api`
(#191) still answer on the box, outside the spec, but CloudFront doesn't send
them there: they get the web app's "No such page".

| Piece | Where |
|---|---|
| AWS resources: the CloudFront distribution and its certificate, the instance, its Elastic IP and security group, the DNS records, the ECR repository, the instance and deploy roles, and the box's settings | `terraform/`, with local state |
| CDN | `terraform/cdn.tf`: a CloudFront distribution for rocktalk.gtfscast.com. `/api/*` goes to the box at origin.rocktalk.gtfscast.com, uncached; `/tiles/*` comes from the data bucket, cached; everything else is the web app, cached (see [CloudFront](#cloudfront)) |
| Web app | `web/`, built and uploaded to its bucket (`terraform/web.tf`) by `web/deploy.sh`, which `.github/workflows/web.yml` runs on pushes to `main` (see [Web app](#web-app)) |
| Build and deploy | `.github/workflows/deploy-api.yml`. On a push to `main`, it builds the arm64 image, pushes it to ECR and runs `deploy/deploy.sh` on the box over SSM |
| Postgres | Crunchy Bridge, AWS us-east-1, peered with the default VPC (see [Database network](#database-network)). The API connects as the read-only `rocktalk_api` role (`deploy/api_role.sql`); Terraform generates its password |
| Login | `terraform/auth.tf`: an Amazon Cognito user pool with its managed login pages and one app client. The API checks the pool's tokens (see [Login](#login)) |
| Feature parquets | The S3 bucket, us-east-1. The API reads it with the instance's IAM role |
| Data releases | What the API serves: a `release_<id>` schema, parquet copies under `features/published/`, and `tiles/<id>/features.pmtiles`, made by `rocktalk/publish/publish_release.py` on the batch runner (see [Data releases](#data-releases)) |
| Map tiles | Each release's own archive, built by `rocktalk/publish/build_tiles.py` and served by CloudFront (see [Map tiles](#map-tiles)) |
| Report jobs | `POST /api/reports` records a job in the `report` table and queues it for the Lambda worker, which writes its result to `reports/` in the bucket (see [Report jobs](#report-jobs) and [Report worker](#report-worker)) |
| Batch runner | `terraform/batch_runner.tf`: a launch template for an instance in us-east-1, launched for corpus-wide pipeline passes and terminated once idle; `rocktalk/ops/batch_run.py` runs jobs on it (see [Batch runner](#batch-runner)) |
| Alerts | `terraform/monitoring.tf`: a Route 53 health check on `/api/readyz`, and alarms on it, on report jobs and on CloudFront's 5xx rate, emailed through SNS (see [Monitoring](#monitoring)) |
| Cost alerts | `terraform/cost_monitoring.tf`: a monthly budget and anomaly detection on spend tagged `project=rocktalk`, emailed through SNS; `rocktalk/ops/cost_report.py` to look (see [Costs](#costs)) |
| Report worker | `terraform/report_worker.tf`: a Lambda function, fed by an SQS queue, that runs report jobs too big to answer inline (#186). It reaches Postgres over the Crunchy Bridge VPC peering (see [Report worker](#report-worker)) |

The box, Postgres and the bucket are all in us-east-1. The API's bucket
reads cost nothing in data transfer, and it reaches Postgres over a VPC
peering, not the internet (see [Database network](#database-network)). Scripts on a
workstation are another matter: everything they read from the bucket is
internet egress (see [S3 egress](#s3-egress)). There's no SSH: shell access
is through SSM sessions.

## How a deploy works

1. The workflow builds the `linux/arm64` image under QEMU and pushes `rocktalk-api:<short sha>` and `:latest` to ECR. It assumes the deploy role through GitHub's OIDC provider, and the role trusts only workflows on `main`. The match is on this repo's OIDC subject, which is in GitHub's immutable form: `repo:ankoure@50218177/RockTalk@771699367`, with owner and repo IDs, not `repo:ankoure/RockTalk`. Terraform has it as `github_oidc_subject_prefix`.
2. It finds the running instance tagged `Application=rocktalk-api`. Over SSM RunCommand, it sends `compose.yaml`, `deploy/Caddyfile` and `deploy/deploy.sh` from the same commit to `/opt/rocktalk`.
3. `deploy.sh` runs as root on the box:
   - It writes `/opt/rocktalk/.env` from Parameter Store: `/rocktalk-api/settings`, `/rocktalk-api/connection-string` and `/rocktalk-api/origin-verify`, plus `/rocktalk-api/tiles-signing-key` when the tiles need a login ([Tiles behind a login](#tiles-behind-a-login)). A missing parameter stops the deploy.
   - It pulls the image. The ECR credential helper signs in with the instance role, so there's no `docker login`.
   - It runs `docker compose up --wait` and fails unless the API's health check passes.
   - It deletes older API images.
4. Once the repo variable `REPORT_WORKER_FUNCTION` is set, a second job builds the [report worker](#report-worker)'s image (`Dockerfile.worker`), pushes it to its own repository and points the Lambda function at it.

Each deploy replaces the API container and restarts Caddy, so expect about
15 s of downtime.

## Settings

The API reads the same `.env` as the scripts (`.env.example`), plus these:

| Variable | Default | Notes |
|---|---|---|
| `AUTH_ISSUER` | (unset) | The Cognito user pool's issuer URL, which Terraform sets (`auth.tf`). Unset: the API refuses login tokens and takes only API keys |
| `AUTH_AUDIENCE` | (unset) | The app client id(s) a login token must be for, comma-separated. Terraform sets the `rocktalk-web` client's |
| `DUCKDB_MEMORY_LIMIT` | 80% of RAM | Terraform sets `512MB` (`duckdb_memory_limit`) |
| `REPORT_MAX_AREA_KM2` | `1000` | Largest bbox `/report?geometry=true` accepts. `0` turns the cap off. Terraform sets `500` (`report_max_area_km2`) to fit the 2 GB box |
| `REPORT_SUMMARY_MAX_AREA_KM2` | `250000` | Largest bbox `/report` accepts without geometry (counts and unit codes only). `0` turns the cap off |
| `REPORT_QUEUE_URL` | (unset) | The report queue `POST /api/reports` sends jobs to; Terraform sets it (`report_worker.tf`). Unset: `POST /api/reports` answers 503. See [Report jobs](#report-jobs) |
| `REPORT_REUSE_HOURS` | `24` | How long a done report that names no data release is handed to an identical new one instead of running it again. One that names a release is reused at any age. `0` turns the first kind off |
| `REPORT_URL_EXPIRES_S` | `900` | Lifetime of a done report's presigned download link |
| `REPORT_JOB_GIVE_UP_S` | `3600` | A job still queued or running this long after it was submitted is shown as failed: the worker was killed every time it tried |
| `REPORT_JOB_MAX_AREA_KM2`, `REPORT_JOB_SUMMARY_MAX_AREA_KM2` | `10000`, `0` | The largest boxes a report job takes, with and without geometry; `0` is no cap. The worker enforces them, and the API turns away the same boxes with a 400. Keep them the same in both (`extra_report_worker_env`, `extra_api_env`) |
| `DATA_RELEASE` | (unset) | Which [data release](#data-releases) to serve. Unset serves the current one; `live` serves the pipeline's own tables, to look at unpublished work in development; a release id serves that release |
| `RELEASE_TTL_S` | `30` | How long the API keeps its answer to "which release is current". A switch reaches every request within this many seconds |
| `TILES_KEY` | `tiles/features.pmtiles` | The archive of the pipeline's own tables, which `GET /api/release` points the map at while no release is current, and the API's `/tiles/features.pmtiles` serves in development. In production CloudFront serves `/tiles/*` |
| `TILES_PATH` | (unset) | Serve a local archive instead, for development |
| `TILES_KEY_PAIR_ID` | (unset) | The CloudFront public key's ID. With `TILES_SIGNING_KEY` and `TILES_COOKIE_RESOURCE`, `POST /session/tiles` signs cookies for the tiles ([Tiles behind a login](#tiles-behind-a-login)). Terraform sets all three when `tiles_require_login` is on. Setting only some of them stops the API at startup |
| `TILES_SIGNING_KEY` | (unset) | The key's RSA private key, as base64 of the PEM |
| `TILES_COOKIE_RESOURCE` | (unset) | The URLs the cookies open: `https://<domain_name>/tiles/*` |
| `TILES_COOKIE_TTL_S` | `43200` | How long the cookies last: 12 hours |
| `FEATURES_BASE_URL` | `s3://$BUCKET_NAME` | Read the feature parquets from elsewhere, e.g. a local directory laid out like the bucket, for development |
| `ENABLE_COVERAGE_ENDPOINT` | off | `GET /coverage` costs about a minute of Postgres time, and `rocktalk_api`'s 30 s statement timeout stops it anyway |
| `SITE_ADDRESS` | (required by compose) | The box's own name, origin.rocktalk.gtfscast.com (`origin.<domain_name>` in Terraform); Caddy gets its certificate for it. `:8080` for a local stack |
| `ORIGIN_VERIFY` | (empty) | The secret CloudFront sends as `X-Origin-Verify`. Caddy answers 403 to requests without it. Empty turns the check off, for a local stack |
| `API_MEM_LIMIT` | `1536m` | The container's memory cap. Over it, Docker kills the API and restarts it |

On the box, `deploy.sh` rewrites `.env` on every deploy, so don't edit it
there. To change a setting, set it in Terraform, apply, and deploy:
`duckdb_memory_limit`, `report_max_area_km2`, or anything else through
`extra_api_env`, e.g. `extra_api_env = { REPORT_SUMMARY_MAX_AREA_KM2 = "100000" }`.

Locally, wrap any `.env` value that contains `$` in single quotes; Compose
expands `$` in unquoted values.

## First-time setup

You need Terraform 1.10 or later, the `admin` AWS profile, `psql` and `gh`.
Terraform creates IAM roles, which PowerUserAccess can't.

### 1. Terraform

```sh
aws login --profile admin
cp terraform/terraform.tfvars.example terraform/terraform.tfvars   # fill in data_bucket, db_host (the i. host), and cost_alert_email
terraform -chdir=terraform init
terraform -chdir=terraform apply
```

AWS then emails `cost_alert_email` twice, to confirm its subscriptions to the
cost alerts and to the uptime alerts (or `ops_alert_email`, if set, for the
second). Click both links, or no alert is delivered (see [Monitoring](#monitoring)
and [Costs](#costs)).

The new box runs its first-boot setup (`terraform/user_data.sh`): Docker, the
compose plugin, the ECR credential helper and 2 GiB of swap. It takes a few
minutes. `deploy.sh` refuses to run until it has finished.

Terraform also makes the CloudFront distribution and its ACM certificate,
which is validated by DNS. Creating the distribution takes 5 to 10 minutes.
The DNS records go in the Route 53 zone `route53_zone` (`gtfscast.com`):
- `rocktalk.gtfscast.com`: A and AAAA alias records to the distribution;
- `origin.rocktalk.gtfscast.com`: an A record to the Elastic IP;
- the certificate's validation record.

Before creating them, plan checks that public DNS really uses that zone's
nameservers. Having a hosted zone isn't enough: `andrewkoure.com` has one, but
Vercel serves its DNS.

### 2. Database roles

Two login roles and a group for read-only logins sit beside the Crunchy Bridge `postgres` superuser, which is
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

The role is read-only (`default_transaction_read_only`, SELECT grants), with
two exceptions: it may insert a new user's `app_user` row (migration 022),
and it inserts and updates `report` rows for report jobs (migration 024), in
transactions it opens as READ WRITE for that. The report worker on Lambda
connects as this role too. It cancels any query that runs past 30 s, and it
can read tables that later migrations create, whether `postgres` or
`rocktalk_pipeline` runs them.
The password goes to psql as a variable and is never printed.

**`rocktalk_pipeline`**, for the scripts, batch runner jobs and agent
sessions. It owns the `rocktalk` schema and everything in it, so it reads,
writes and runs migrations there. It may also create schemas: each
[data release](#data-releases) is a schema of its own. It isn't a superuser:
it can't create roles or extensions, change server settings, or alter
anything outside the schemas it owns.
`/rocktalk-batch/connection-string` holds its connection string, and
`rocktalk/ops/pull_env.py` copies it into the shared `.env`.

```sh
psql "$ADMIN_CONNECTION_STRING" -v ON_ERROR_STOP=1 -f deploy/pipeline_role.sql  # after api_role.sql
psql "$ADMIN_CONNECTION_STRING" -c '\password rocktalk_pipeline'   # prompts; sends only a SCRAM hash
```

Then store the connection string (the admin one, with
`rocktalk_pipeline:<password>` as the user) in
`/rocktalk-batch/connection-string`, as in [Batch runner](#batch-runner)
step 3, and run `uv run python rocktalk/ops/pull_env.py pull`. Rotating the
password is the same two steps. The SQL is safe to re-run. Each table's
change of owner takes a brief exclusive lock, so run it while no job is
writing.

**`rocktalk_reader`**, for people outside the project. It is a group role
that can't log in: each person gets a login of their own that belongs to it
(`daven_quinn` is the first, made 2026-12-14).

```sh
psql "$ADMIN_CONNECTION_STRING" -v ON_ERROR_STOP=1 -v login=some_name -f deploy/reader_role.sql
psql "$ADMIN_CONNECTION_STRING" -c '\password some_name'   # prompts; sends only a SCRAM hash
```

A member reads the `rocktalk` schema and every data release, but not
`api_key`, `app_user` or `report`. Its transactions are read-only, a query is
cancelled after 5 minutes, and it may hold 5 connections. Publishing grants
the group each new release. A table that a later migration adds to `rocktalk`
isn't readable until the script is re-run. The person connects by the public
`p.` host, so their address has to be on the Crunchy Bridge firewall
([Database network](#database-network)). `DROP ROLE some_name` takes the
login away.

The AWS side is `terraform/readers.tf`: each name in `reader_users` gets an
IAM user, `rocktalk-reader-<name>`, that lists and reads the whole data
bucket, `reports/`, `batch/` and `nlp/` included, and nothing else in the
account.
Apply with the admin profile, then make the person's access key by hand, so
the secret stays out of the state file:
`aws iam create-access-key --profile admin --user-name rocktalk-reader-<name>`.

Set a password with `\password`, not `ALTER ROLE ... PASSWORD '<plain text>'`:
the server logs DDL statements (`log_statement = ddl`), plain text included.

If the database predates them, apply `rocktalk/migrations/016_api_key.sql`
and `022_app_user.sql` too. Fresh databases get `api_key` and `app_user`
from `schema.sql`.

The Crunchy Bridge firewall has to let the box in. With `db_host` set to the
internal `i.` host, the box connects over the peering from its private
address, which the firewall's `172.31.0.0/16` entry covers. With the public
`p.` host, add the box's Elastic IP instead
(`terraform -chdir=terraform output -raw public_ip`, as a /32). See
[Database network](#database-network).

### 3. GitHub and the first deploy

```sh
gh variable set AWS_DEPLOY_ROLE_ARN --body "$(terraform -chdir=terraform output -raw deploy_role_arn)"
gh workflow run deploy-api.yml
gh run watch
```

Caddy gets its certificate for origin.rocktalk.gtfscast.com within a minute
of starting. Then:

```sh
curl https://rocktalk.gtfscast.com/api/healthz
curl -H "X-API-Key: $KEY" 'https://rocktalk.gtfscast.com/api/report?minx=-111.95&miny=33.40&maxx=-111.85&maxy=33.49'
curl -s -o /dev/null -w '%{http_code}\n' https://origin.rocktalk.gtfscast.com/healthz   # 403: not through CloudFront
```

Then deploy the web app (see [Web app](#web-app)), open
https://rocktalk.gtfscast.com and create an account.

## Day to day

- **Deploying:** merge to `main`. The workflow runs when something in the image or the deploy files changes (see its `paths`). To deploy by hand, run `gh workflow run deploy-api.yml`.
- **Shell on the box:** `aws ssm start-session --target "$(terraform -chdir=terraform output -raw instance_id)"`. This needs the Session Manager plugin for the AWS CLI. For logs: `cd /opt/rocktalk && sudo docker compose logs -f api` (or `worker`).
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

  The Elastic IP and DNS records stay. Caddy gets a new certificate.
- **Rotating the origin secret** (`X-Origin-Verify`): run `terraform -chdir=terraform apply -replace=random_password.origin_verify`, then deploy. CloudFront sends the new value as soon as the apply finishes, so the site answers 403 until the deploy has restarted Caddy.
- **Resizing the box:** change `instance_type` and apply. Terraform stops the instance, changes its type and starts it again, so the API is down for a minute or two. The Elastic IP, disk and certificates stay, and Docker restarts the stack at boot. Then run the workflow, so `.env` picks up any settings the apply changed.
- **Migrations:** run them from your own machine as the admin role, as before. The API reads the current [data release](#data-releases), not the tables a migration changes, so it keeps answering while one runs. A migration that changes what the API reads reaches it with the next release.
- **Publishing the pipeline's work:** the API serves a [data release](#data-releases). New ingests, extractions and harmonize runs show up only after `publish_release.py publish`.
- **Running the stack locally:** `docker compose up --build`, with `SITE_ADDRESS=:8080` in a local `.env`, builds the image from the repo.

## Database network

Crunchy Bridge's network for the cluster is peered with the default VPC, where
the API box and the batch runner run. Clients inside the VPC reach Postgres
over the peering, by a private address. Clients outside it, like a
workstation, go over the internet through the Crunchy Bridge firewall.

| | |
|---|---|
| Peering | `pcx-098af527123f52318`, Name tag `CrunchyBridge`, active. Crunchy Bridge's dashboard lists it under Team Settings → Networks |
| Crunchy's side | VPC `vpc-0830f3d0cb2dbacc7`, 172.18.0.0/20, in Crunchy Data's AWS account (454431949291) |
| Our side | The default VPC `vpc-0d474a04a17e62760`, 172.31.0.0/16. It accepted the peering |
| Routes | 172.18.0.0/20 → the peering in both of the VPC's route tables: the main one, `rtb-0d83bae648edd7cd0`, which the default subnets (and so the box and the runner) use; and `rtb-02064b41163e59483` (`RDS-Pvt-rt`), for the six private `RDS-Pvt-subnet-*` subnets, which have no internet route |
| DNS option | Off on our side (`AllowDnsResolutionFromRemoteVpc`). Not needed: public DNS already resolves the internal host to its private address |

Both were made by hand, before Terraform. `terraform/db_network.tf` doesn't
own them, because the VPC and its route tables are shared with other
projects, and a `terraform destroy` here mustn't remove them. Instead, two
`check` blocks read them, and every plan and apply warns if the peering stops
being active or the box's subnet loses its route to it.

**Hostnames.** The cluster has two:

| Host | Resolves to | Use from |
|---|---|---|
| `i.<cluster>.db.postgresbridge.com` (internal) | 172.18.0.4 | The VPC: the API box (`db_host` in Terraform), the batch runner (`DB_HOST`, derived from `db_host`) and the report worker. Postgres sees the client's private 172.31.x address |
| `p.<cluster>.db.postgresbridge.com` (public) | A public 52.73.x address | Anywhere else: workstations, and the `CONNECTION_STRING` in `.env`. Postgres sees the client's public address |

**Firewall.** The Crunchy Bridge firewall applies to peered traffic too. On
2026-11-22 it allowed:
- **`172.31.0.0/16`:** the whole default VPC. That includes gtfs-rt-rater and rail-archiver-poller, which share the VPC. Narrowing it means listing every RockTalk client's subnet: 172.31.32.0/20, the default subnet in us-east-1a, where the box (`172.31.34.7`) runs and every runner launches with a new address; and the report worker's 172.31.112.0/24 and 172.31.113.0/24.
- **The two Elastic IPs:** 34.196.161.51 (the box) and 54.87.154.3 (the runner), for connections by the `p.` host. Neither client uses them for Postgres any more (see Status below), so both can go:
  - 54.87.154.3 was released when the standing runner went (#200). AWS can hand a released address to anyone's instance, so it shouldn't stay on the list.
  - 34.196.161.51 still belongs to the box, which serves the site from it. Once it's off the list, rolling the API back to the `p.` host means adding it again first.
- **Residential /32s, for workstations:** these stay, since a workstation isn't in the VPC.
- **Three broad entries nobody has identified yet:** `3.239.230.0/24` (AWS), `35.223.83.0/24` (Google Cloud) and `172.26.9.0/24`, which falls in the second peering's range (below).

**TLS.** The connection strings have no `sslmode`, so libpq's default,
`prefer`, applies: the connection is encrypted, but the server's certificate
isn't verified. That holds over the peering too. Before setting
`sslmode=verify-full`, check that the certificate names the `i.` host.

**Docker on the box.** Docker's default address pool hands out /16s from
172.17.0.0 up. Unpinned, the compose network got 172.18.0.0/16, which
overlaps Crunchy's 172.18.0.0/20. The host then routed the database's
address into the Docker bridge, and connections by the `i.` host failed with
"No route to host". `compose.yaml` pins the network to 10.89.0.0/24 (#197).
Pin any other Docker network on the box clear of 172.18.0.0/20 and the
VPC's 172.31.0.0/16 the same way. To check, run this on the box:
`ip route get 172.18.0.4` must name `ens5`, not a `br-…` interface.

**Status, 2026-12-07.**
- **The API box** connects by the `i.` host since 2026-12-07 (`db_host` in the main checkout's tfvars). Checked on the box, over SSM:
  - Before the switch:
    - `ip route get 172.18.0.4` went out `ens5`, and `rocktalk_default` was 10.89.0.0/24.
    - A connection from inside the API container by the `i.` host arrived as `rocktalk_api` from 172.31.34.7, with TLS. By the `p.` host it came from 34.196.161.51.
  - After the switch, the API container's only Postgres socket ran from 10.89.0.2 to 172.18.0.4:5432, and `/api/readyz` answered 200.
- **The batch runner** uses the `i.` host too: `/rocktalk-batch/settings` has `DB_HOST`, and `run-job.sh` puts it into each job's connection string (#200). A test job on 2026-11-22 connected that way as client 172.31.42.13. `/rocktalk-batch/connection-string` stays on the `p.` host, because `rocktalk/ops/pull_env.py` copies it to workstations. No runner has launched since #200, because `batch_launch_users` isn't set yet (see [Batch runner](#batch-runner), one-time setup step 1). Once it is, `check` should report `over the VPC peering`.
- **The report worker** has used the `i.` host since it went live (see [Report worker](#report-worker)).
- **Still to do:**
  - Remove both Elastic IPs from the Crunchy Bridge firewall (see Firewall above).
  - Confirm the API's address as the admin role, which can see other roles' `client_addr`: `SELECT usename, client_addr FROM pg_stat_activity WHERE usename = 'rocktalk_api'` should give 172.31.34.7.

**Switching `db_host`**, either way:
1. Set `db_host` in the main checkout's `terraform/terraform.tfvars`.
2. Apply. Only `/rocktalk-api/connection-string` changes: the runner's `DB_HOST` and the worker's host are both `i.` whichever form `db_host` takes. A full plan reads IAM, which needs the admin profile. A targeted one doesn't, so `KourePowerUser` can apply it: `terraform -chdir=terraform apply -target=aws_ssm_parameter.connection_string -var aws_profile=KourePowerUser`.
3. Reload the box's `.env`. Send `cd /opt/rocktalk && bash deploy/deploy.sh us-east-1 /rocktalk-api "$(sed -n 's/^API_IMAGE=//p' .env)"` over SSM RunCommand. It takes about 40 s, and the API container restarts once.

Going back to `p.` also needs the box's Elastic IP on the Crunchy Bridge firewall.

**Cost.** The peering itself is free. Traffic over it is free within one
Availability Zone and costs $0.01/GB each way between zones. The box is in
us-east-1a, and Crunchy's zone isn't shown. The database traffic is small,
so the savings come from what the peering lets go: the runner's Elastic IP
($3.65 a month, #195). It also lets a Lambda reach Postgres from inside the
VPC (#186) without a NAT for a fixed, allowlisted address.

**The second peering.** The main route table also routes 172.26.0.0/16 to
`pcx-0403798d667e8687e`. Its requester is VPC `vpc-0f4b6d999de563394` in AWS
account 744404320565, which isn't one of ours. It has no Name tag, and our
side lets that VPC resolve our instances' public DNS names to private
addresses. CloudTrail's 90 days show no events for
it, so it is older than that. RockTalk doesn't use it. Its owner isn't known
yet.

## Map tiles

The map draws geology from one PMTiles archive, not from the API's JSON
(#101). `rocktalk/publish/build_tiles.py` builds it from every ingested dataset's
parquet and map units, with tippecanoe. It needs tippecanoe, a few CPU cores
and tens of GB of scratch disk, so it runs on the batch runner or a
workstation, never on the box. Runtime and size are in `docs/next_steps.md`.

Each [data release](#data-releases) has its own archive,
`tiles/<release>/features.pmtiles`, built from the release's own tables and
parquets (`build_tiles.py --schema release_<id>`). `publish_release.py`
builds and uploads it, and `GET /api/release` points the map at the current
release's as `tiles_url`. So a rebuild never replaces the archive an open
map is reading.

`build_tiles.py --upload` on its own still writes
`s3://$BUCKET_NAME/tiles/features.pmtiles`, then invalidates CloudFront's
cached copy. The map reads that archive only while no release is current
(`TILES_KEY`). To look at a build without publishing it, write it locally
and point `TILES_PATH` at it.

```sh
uv run python rocktalk/publish/build_tiles.py --bbox=-73.6,41.2,-69.9,42.9 --out ma.pmtiles
TILES_PATH=ma.pmtiles uv run uvicorn rocktalk.api.main:app
```

The parquets come through the shared S3 cache (see [S3 egress](#s3-egress)),
so a rebuild downloads only the datasets whose parquet changed, and none that
`ingest_features.py` wrote from the same machine.

How the map gets the tiles:
- **From CloudFront, without credentials.** The map asks `GET /api/release` for the current release's `tiles_url`, `/tiles/<release>/features.pmtiles`, and reads it on its own origin with HTTP range requests. A path under `/tiles/` is the bucket key of the same name. CloudFront's `/tiles/*` behavior reads the bucket through origin access control, and the bucket policy lets only this distribution read `tiles/*` (`terraform/cdn.tf`). The bucket stays private. CloudFront answers range requests from its cached copy, so a repeat request shows `X-Cache: Hit from cloudfront`.
- **No compression.** The cache policy, `Managed-CachingOptimizedForUncompressedObjects`, caches without compressing: the archive's tiles are gzipped already, and re-encoding a byte range would break it.
- **How long it's cached.** Archives are uploaded with `Cache-Control: public, max-age=300, s-maxage=86400` (`CACHE_CONTROL` in `rocktalk/api/tiles.py`), by `build_tiles.py` and by `publish_release.py --tiles-from`. CloudFront keeps one a day, browsers five minutes.
- **After a release is published or switched.** The new release's archive has a new path, so nothing needs invalidating. A map that's open keeps reading the release it started with, until it's reloaded. `publish_release.py prune` deletes old releases' archives; a map still open on one of those then fails, and a reload fixes it.
- **After `build_tiles.py --upload`.** It overwrites `tiles/features.pmtiles`, so it invalidates that path in the distribution that `TILES_DISTRIBUTION_ID` names. The batch runner's settings have it (`/rocktalk-batch/settings`), and `uv run python rocktalk/ops/pull_env.py pull` copies it to a workstation. The edge drops the old copy within a few minutes, and browsers check again after five. The first 1,000 invalidation paths a month are free, and each upload uses one. Without `TILES_DISTRIBUTION_ID`, `build_tiles.py` warns, and CloudFront keeps serving the old archive for up to a day. If the invalidation fails, it prints the `aws cloudfront create-invalidation` command and exits 1. The pmtiles client notices the new ETag and starts over, rather than mixing old and new tiles.
- **Before an archive is uploaded,** the bucket answers 403, not 404 (CloudFront may read `tiles/*` but not list it). The map says the tiles haven't been built.

The API's own `GET /tiles/<release>/features.pmtiles` and `/tiles/features.pmtiles` are for development:
- They answer the same paths and range requests from a local archive (`TILES_PATH`) or from the bucket, and want no credentials either.
- In production CloudFront never sends them a tiles request. The instance role still reads `tiles/*`, because `/readyz` checks S3 by reading the archive's metadata (`terraform/iam.tf`).
- Caddy doesn't compress `/tiles/*`, for the same reason as above.

## CloudFront

`terraform/cdn.tf` puts rocktalk.gtfscast.com on a CloudFront distribution
(price class 100: North America and Europe edges). Its parts:
- **Certificate:** from ACM, in us-east-1, validated by DNS in the `gtfscast.com` zone.
- **DNS:** A and AAAA alias records for rocktalk.gtfscast.com point at the distribution (`terraform/network.tf`). Until #183 the A record pointed at the Elastic IP.
- **`/api/*`:** the box, uncached.
  - Every method is allowed, including POST for report jobs (#185).
  - Every viewer header except Host goes to the box (`Managed-AllViewerExceptHostHeader`), so `X-API-Key` arrives. So do every query string and cookie.
  - CloudFront waits up to 60 s for an answer, its maximum without a quota increase. That's enough for a state-sized `/report`.
  - JSON compression stays with Caddy. CloudFront doesn't compress with caching off, and it passes Caddy's `Content-Encoding` through.
- **`/tiles/*`:** the data bucket, cached (see [Map tiles](#map-tiles)).
- **`/rocktalk/*` and `/ngmdb/*`:** the data bucket's raw downloads, for workstation scripts only. A request needs a signed URL; anything else gets 403 (see [Raw downloads through CloudFront](#raw-downloads-through-cloudfront)).
- **Everything else:** the web app's bucket, cached as each file's `Cache-Control` says, with a CloudFront Function giving every page's path `index.html` (see [Web app](#web-app)).
  - `Managed-SecurityHeadersPolicy` adds HSTS, `X-Content-Type-Options`, `X-Frame-Options: SAMEORIGIN` and a referrer policy.
  - So `/healthz`, `/readyz`, `/docs` and the other old API paths without `/api` are app pages now. Route 53 watches `/api/readyz`.

**The box as an origin:**
- **Its own name.** The box is origin.rocktalk.gtfscast.com, an A record to the Elastic IP. That name is `SITE_ADDRESS`, so Caddy keeps getting its certificate over HTTP-01. CloudFront connects to it over HTTPS and sends `Host: origin.rocktalk.gtfscast.com`.
- **The secret header.** CloudFront adds `X-Origin-Verify` to every request it forwards. The value is a random password in Terraform, kept in `/rocktalk-api/origin-verify`. `deploy.sh` writes it to `ORIGIN_VERIFY`, and the Caddyfile answers 403 to any request without it, so nobody can go around the CDN. Rotating it is under [Day to day](#day-to-day).
- **The security group stays open to the internet.** Restricting it to CloudFront's origin-facing prefix list would also block Let's Encrypt's HTTP-01 check, so the header is the guard instead. Caddy answers ACME challenges on port 80, before the check.
- **Finding the box.** `deploy-api.yml` finds it by its `Application` tag, so the CDN doesn't change deploys.

### CloudFront pricing

On pay-as-you-go, CloudFront's always-free tier covers 1 TB out and 10M
requests a month. Today's traffic, one user, is far below that, so the
distribution costs nothing. Transfer from S3 and EC2 to CloudFront is free.
S3 bills the edge's fetches as ordinary GETs, which comes to a few cents at
most.

The distribution can also go on CloudFront's **flat-rate Free plan**: $0 a
month, 1M requests and 100 GB included. Past those it never bills: AWS may
serve the traffic from fewer edges instead. What was checked on 2026-11-22:
- **This account can use it.** It isn't on the AWS Free Tier account plan, which the plans exclude, and it has no flat-rate subscriptions yet. An account gets 3 Free plans.
- **The plan needs a WAF web ACL on the distribution.** The plan includes it; off the plan, a web ACL costs about $5 a month.
- **The configuration fits what the docs allow:** origin access control, two origins, 4 of the 5 cache behaviors the Free plan allows (2 until the raw downloads got theirs), and only managed cache and origin request policies (the Free plan has no custom ones). The docs don't say whether a plan accepts price class 100, a custom origin header, or a subdomain: each plan covers "up to one apex domain".
- **Signed URLs**, which #184 might need, are available on the Free plan.

To try it, set `cloudfront_free_plan = true` in `terraform.tfvars` and apply.
That adds an empty web ACL (`aws_wafv2_web_acl.site`) and the subscription
(`aws_pricingplanmanager_subscription.site`). If AWS refuses the
subscription, set it back to `false` and apply again, which deletes the web
ACL. Cancelling a Free plan takes effect immediately.

The plan's no-overage rule matters because the tiles are now public. Anyone
can fetch the whole 1.73 GB archive from CloudFront, and on pay-as-you-go,
transfer past 1 TB a month costs $0.085/GB. The $5 anomaly alert (see
[Costs](#costs)) catches a sustained pull within about a day. The plan's
included WAF rules could also rate-limit it (#189).

## Login

Users log in through Amazon Cognito (#188). `terraform/auth.tf` makes three things:
- the user pool `rocktalk-users`;
- its managed login pages, at `https://<auth_domain_prefix>.auth.us-east-1.amazoncognito.com`;
- one public app client, `rocktalk-web`.

The pages handle sign-up with email verification, login, password reset and,
once it's set up, Google sign-in. RockTalk never sees or stores a password.

The client logs in with the OAuth authorization code flow and PKCE, so it
has no secret. Its access tokens are JWTs that last an hour. The API
(`rocktalk/api/auth.py`) checks each one:
- the signature, against the pool's published signing keys, cached for an hour and refetched when the pool rotates them;
- the issuer;
- the app client;
- the expiry.

It refuses ID tokens.

Terraform gives the API `AUTH_ISSUER` and `AUTH_AUDIENCE`. Without
`AUTH_ISSUER`, the API answers tokens with a 401 and takes only API keys.

A user's first request with a token creates their `app_user` row. The row is
keyed by the token's issuer and subject, and the email comes from the pool's
userinfo endpoint. `GET /api/me` says who a token or key belongs to.

**Why Cognito.** At 0–10,000 monthly active users, Cognito, Clerk, Auth0 and
WorkOS all cost nothing. All four have hosted login pages, Google sign-in,
and JWTs with a JWKS endpoint. Cognito won because it's already in this AWS
account and in the Terraform this repo runs. That means no other vendor
account, contract or bill, and the existing `project=rocktalk` cost alerts
cover it.

Past 10,000 MAU, the Essentials tier costs $0.015 per MAU. Lite costs
$0.0055 but has only the classic hosted UI, and the tier can be changed in
place.

The lock-in is that Cognito can't export password hashes, so leaving it
means a password reset for everyone who doesn't sign in with Google. The API
side is plain OIDC: another provider is two settings. Revisit WorkOS if #181
settles on organizations with SSO.

### Setting it up

1. Apply Terraform. It creates the pool, its client, login domain and
   branding, and adds `AUTH_ISSUER` and `AUTH_AUDIENCE` to
   `/rocktalk-api/settings`. If the domain prefix is taken, set
   `auth_domain_prefix` in `terraform.tfvars`.
   ```sh
   terraform -chdir=terraform apply
   ```
2. Apply the migration as `rocktalk_pipeline` **before** deploying code that
   needs it. The API's key check joins `app_user`.
   ```sh
   psql "$CONNECTION_STRING" -v ON_ERROR_STOP=1 -f rocktalk/migrations/022_app_user.sql
   ```
3. Deploy. The box picks up the new settings and starts accepting tokens.
4. For Google sign-in:
   1. Create an OAuth client in Google Cloud: APIs & Services → Credentials → OAuth client ID → Web application.
   2. Under authorized JavaScript origins, add `https://<auth_domain_prefix>.auth.us-east-1.amazoncognito.com`.
   3. Under authorized redirect URIs, add the `google_redirect_uri` output.
   4. Put the client's id and secret in `terraform.tfvars` as `google_client_id` and `google_client_secret`.
   5. Apply again. The login page then offers Google.

### Logging in from a terminal

People sign up and log in on the site (see [Web app](#web-app)). For a
token in a terminal, use `rocktalk/ops/login.py`. It opens the login page, catches
the redirect on `http://localhost:8765/callback`, and prints an access token:

```sh
export AUTH_ISSUER="$(terraform -chdir=terraform output -raw auth_issuer)"
export AUTH_CLIENT_ID="$(terraform -chdir=terraform output -raw auth_client_id)"
TOKEN=$(uv run python rocktalk/ops/login.py)
curl -H "Authorization: Bearer $TOKEN" https://rocktalk.gtfscast.com/api/me
```

The client allows the site's own `/callback` and `/` always (`auth.tf`).
`auth_callback_urls` and `auth_logout_urls` add login.py's and the web app's
dev server's (`http://localhost:5173`).

### Known gaps

- Signing up with a password and then with Google under the same email
  makes two Cognito users, and so two `app_user` rows. Linking them takes a
  pre-sign-up Lambda trigger.
- Cognito's own sender allows 50 emails a day: sign-up codes and password
  resets. Past that, switch `email_configuration` to SES.
- `app_user.email` is captured when the row is made. Changing it in Cognito
  doesn't update it.
- A token stays valid until it expires, so a session revoked in Cognito can
  keep working against the API for up to an hour.

## Web app

`web/` (see `web/README.md`) is the site:
- a landing page to create an account or sign in;
- the map, at `/explore`;
- the account page.

It's a static build in its own bucket (`terraform/web.tf`), which CloudFront
serves for every path but `/api/*` and `/tiles/*`. A CloudFront Function
(`terraform/web_pages.js`) gives every path without a file extension
`index.html`, and the app's router picks the page. It's a function rather
than the distribution's custom error responses, which would also turn the
API's own 404s and 403s into `index.html`.

**Accounts.** Nobody pastes a key or a token into the browser.
- "Create a free account" sends the browser to Cognito's `/signup` page with
  an authorization request, PKCE included. Cognito emails a code, and once
  it's entered, sends the browser back to `/callback` with an authorization
  code. The app exchanges it for tokens.
- "Sign in" works the same way through `/oauth2/authorize`. Password resets
  happen on Cognito's pages.
- The tokens stay in the browser's localStorage. The access token lasts an
  hour and is renewed with the refresh token, which lasts 30 days.
- The API makes the user's `app_user` row on their first request (see
  [Login](#login)).
- The app has no API-key sign-in, and it deletes the key the old `/map` page
  left in the browser's storage.

**Deploying.**
- `.github/workflows/ci.yml` checks the app (`web-check.yml`) on every pull
  request that touches it. On a push to `main`, `web.yml` checks it again
  and then runs `web/deploy.sh` with the deploy role.
- `web/deploy.sh` reads `/rocktalk-api/web-settings` from Parameter Store.
  Terraform writes it: the bucket's name, and the `VITE_AUTH_*` login
  settings the build bakes in.
- It then builds the app and uploads it:
  - the hashed files under `assets/` first, cached for a year. Old ones are
    kept, so an open tab can still load the build it started with;
  - the rest with `no-cache`, `index.html` last.
- By hand: `gh workflow run web.yml`, or `AWS_PROFILE=admin web/deploy.sh`.
- `vite build` refuses to make a production build without
  `VITE_AUTH_AUTHORITY` and `VITE_AUTH_CLIENT_ID`, so a deploy can't ship a
  site nobody can sign in to.

**On Vercel** (rocktalk.andrewkoure.com). `web/vercel.json` makes the same
build deployable to Vercel. Vercel passes `/api/*` and `/tiles/*` through to
this distribution, so the app sees one origin there too.
- Terraform's `web_other_origins` adds that host's `/callback` and `/` to the
  Cognito client.
- `web/README.md`, "On Vercel", has the setup and its limits.

**Cutover** (the first time, #191). The CloudFront change and the app's first
upload go together:
1. Apply Terraform from the branch. It does six things:
   - makes the bucket, the function and the settings parameter;
   - switches the distribution's default to the bucket, and adds `/api/*`
     for the box;
   - adds `https://rocktalk.gtfscast.com/callback` and `/` to the Cognito
     client;
   - moves the health check to `/api/readyz`;
   - lets the deploy role upload.

   The read-only plan on 2026-11-22 showed 6 to add, 6 to change and 0 to
   destroy.
2. Right away, run `AWS_PROFILE=admin web/deploy.sh`. Until it has run, the
   bucket is empty and the site's pages answer 404; `/api` keeps working.
3. Merge. The web workflow deploys again, and deploy-api drops the old `/map`
   page from the box. CloudFront had already stopped sending `/map` there.
4. Check:
   - https://rocktalk.gtfscast.com shows the landing page;
   - "Create a free account" opens Cognito's sign-up page;
   - after you confirm the code, `/explore` draws the geology and
     `/account` shows your email;
   - `https://rocktalk.gtfscast.com/api/readyz` answers 200.

**Costs.**
- The bucket holds a few MB.
- The app's files are cached at the edge.
- The function runs on each request for the app. CloudFront Functions cost
  $0.10 per million invocations after the free tier's 2 million a month.

**Known gaps.**
- Old hashed files pile up in the bucket, a few MB per deploy.
- The sign-up and sign-in pages have Cognito's default look
  (`aws_cognito_managed_login_branding`).
- Sign-up codes count against Cognito's 50 emails a day (see
  [Login](#login), Known gaps).
- There are no privacy policy or terms pages yet. Google sign-in needs a
  privacy policy URL.
- Users can't make their own API keys yet (#189).

## Tiles behind a login

Off: the tiles are public. RockTalk is funded by sponsors and keeps the
tiles open (decided 2026-11-22); the attributes and descriptions stay behind
the login. The switch below stays, for if that changes (#184). It works only
through CloudFront (#183).

How it works:

- CloudFront's `/tiles/*` behavior trusts a key group (`terraform/tile_signing.tf`). It answers 403 to any tile request without valid signed cookies, at the edge, so no tile traffic reaches the API.
- `POST /api/session/tiles` needs an API key, like every data endpoint. It sets three cookies for path `/tiles/` on the site's domain: `CloudFront-Policy`, `CloudFront-Signature` and `CloudFront-Key-Pair-Id`. The policy allows `https://<domain_name>/tiles/*` for 12 hours (`TILES_COOKIE_TTL_S`). The cookies are `Secure`, `HttpOnly` and `SameSite=Strict`.
- The browser sends them with every range request the map makes, because the tiles are on the same domain. That needs no CORS.
- The map asks for cookies when it loads, and again when a quarter of their life is left.
- If CloudFront refuses a tile anyway, the map gets new cookies and asks once more, without a page reload. That happens after a laptop sleeps past the expiry, or after a key rotation.
- A cookie can't be revoked. After an API key is revoked, its cookies keep opening the tiles until they expire, up to 12 hours later.
- Other clients can use a cookie jar, or the `cookies` in the JSON answer:

  ```sh
  cookie=$(curl -s -X POST -H "X-API-Key: $KEY" https://rocktalk.gtfscast.com/api/session/tiles \
    | jq -r '.cookies | to_entries | map("\(.key)=\(.value)") | join("; ")')
  curl -s -H "Cookie: $cookie" -H "Range: bytes=0-16383" -o header.bin \
    https://rocktalk.gtfscast.com/tiles/features.pmtiles
  ```

To turn it on:

1. Set `tiles_require_login = true` in `terraform.tfvars` and apply. That makes:
   - the key pair;
   - the CloudFront public key and key group;
   - `/rocktalk-api/tiles-signing-key`.

   It also adds `TILES_KEY_PAIR_ID` and `TILES_COOKIE_RESOURCE` to the settings.
2. Deploy right away. `deploy.sh` adds `TILES_SIGNING_KEY` to `.env`, as base64 of the PEM, when the settings have `TILES_KEY_PAIR_ID`. Until the deploy, the API answers `POST /api/session/tiles` with 204, so the map can't get cookies and its tiles fail.
3. Check that a request without cookies is refused, and that the map still draws:

   ```sh
   curl -s -o /dev/null -w '%{http_code}\n' -H "Range: bytes=0-0" \
     https://rocktalk.gtfscast.com/tiles/features.pmtiles   # 403
   ```

To turn it off, set it back to `false`, apply, and deploy. The map then gets
a 204 and loads the tiles without cookies.

To rotate the key, run `terraform -chdir=terraform apply -replace='tls_private_key.tiles[0]'`
and deploy right after. Until the deploy, the API signs with the old key,
which is no longer in the key group, so tiles fail. Open maps recover by
themselves after the deploy.

The private key is in the Terraform state, as the database password is, and
in Parameter Store. The instance role reads it with the rest of
`/rocktalk-api/*`. Public keys and key groups cost nothing, the parameter is
a free standard one, and signing a set of cookies takes about a millisecond.

Locally, signing stays off unless the three settings are set. With no
CloudFront in front, nothing checks the cookies anyway.

## Data releases

The API doesn't read what the pipeline is writing. It reads a **data
release**, a published snapshot that never changes (#192). Ingests, re-ingests,
extraction and harmonize runs, corpus-wide coverage scans and migrations all
work on the `rocktalk` schema and the parquets under `features/dataset_id=*/`.
The API answers from the release meanwhile. It neither slows down nor changes
its answers until the next release is made current.

A release is three things, all made by `rocktalk/publish/publish_release.py`:

| Part | Where | What |
|---|---|---|
| Tables | schema `release_<id>` | Copies of the tables the API reads, from one REPEATABLE READ snapshot: the ingested `dataset` rows, their `map_unit` and `feature_unit_codes` rows, `map_unit_best` as a table, and the `map_unit_source_rank` function, with the same indexes. Unit groups when the pipeline has them (#220, #221): `unit_group_member` for the released datasets, the `unit_group`s left with two or more members (`member_count` recounted), and `map_unit_canonical` as a table. Model records when the pipeline has them (#236): `map_unit_extraction` for the released units and the `model_run` rows they cite. `unit_search`, built from the release's own units and groups: the rows and columns `/units` searches (#201). Also `parquet_manifest`, which lists the release's parquets |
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

A release published before the unit group migrations (026, 027) has no group
tables. It's still served, without groups: one `/units` hit per map, no
`unit_groups` in reports, no `unit_group` in its tiles. The API checks which
group tables sit in the same schema as `map_unit` (`api/unit_groups.py`),
because Postgres would otherwise find the pipeline's next on the
`search_path` and pair them with the old release's units. Publish a new
release after a `group_units.py` run to serve its groups; group ids hold
within one release.

Model records (#236, migration 033) work the same way: a release copies
`map_unit_extraction` for its units and the `model_run` rows they cite, and
one published before 033 is served without records (`record` is null, and
the record filters on `/units` match nothing). See `docs/nlp/models.md`.

Every JSON response carries the release that answered it (`release`), and
`GET /release` describes the one being served. Before any release has been
published, the API reads the `rocktalk` tables directly, as it did before
#192, and `release` is null. `/coverage` always reads `rocktalk`: it's a tool
for the pipeline.

### Publishing

Run it on the [batch runner](#batch-runner). The tile build reads every
parquet, which is free there and about 6 GB of egress from a workstation.

```sh
uv run python rocktalk/ops/batch_run.py submit --name publish -- python rocktalk/publish/publish_release.py publish
uv run python rocktalk/publish/publish_release.py list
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
- `--places FILE` puts a `places.json` from `build_places.py` beside the release's tiles, for the map's "Go to a place" field. A build passes it to `build_tiles.py --places`; with `--tiles-from` it replaces the copied one. Without it a built release has no `places.json`. The batch runner gets only the checkout's tracked files, so build the file in the same job there.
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
uv run python rocktalk/publish/publish_release.py switch 20261122-153000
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
| Postgres | About 250 MB, against the Crunchy Bridge plan's disk. Measured 2026-11-22: the ingested datasets' 68k map units are 91 MB plus 53 MB of indexes, `map_unit_best` as a table 74 MB, and `feature_unit_codes` 13 MB. The whole database was 309 MB. On 2026-12-09 a release of 82,635 units was 298 MB, and `unit_search` adds about 65 MB to the ones published after it (46 MB plus 18 MB of indexes on a local copy) |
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
uv run python rocktalk/publish/publish_release.py prune --dry-run
uv run python rocktalk/publish/publish_release.py prune --keep 2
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

Keys are for programs: scripts, notebooks, other services. People log in
(see [Login](#login)).

Keys are created on your own machine, with the pipeline `CONNECTION_STRING`.
Local development and the server share the database, so one key works
against both:

```sh
uv run python rocktalk/ops/api_keys.py create "laptop"    # prints the key, once
uv run python rocktalk/ops/api_keys.py create "ada's notebook" --user ada@example.org
uv run python rocktalk/ops/api_keys.py list
uv run python rocktalk/ops/api_keys.py revoke rt_AbC123  # prefix from `list`, or the id
```

- `--user` gives the key an owner, by email or `app_user` id, and requests with it count as that user's. The user must have logged in once. A key without an owner belongs to no one. Users will make their own keys in the web app (#189); until then keys are for scripts, made by hand, and the web app never asks for one.
- Only a key's SHA-256 hash is stored, so a lost key can't be recovered; revoke it and create another.
- The API caches each key check for 60 s, so a revoked key stops working within a minute.
- A request without a valid token or key gets a 401. If it sends both, only the token is checked.
- Interactive docs are at `/api/docs`. Use "Authorize" there to send a token or a key. `/docs` redirects there.
- The OpenAPI spec is at `/api/openapi.json`. The repo keeps a copy in `docs/openapi.json` for client generation; regenerate it with `uv run python -m rocktalk.api.openapi` when an endpoint changes.

## Monitoring

`terraform/monitoring.tf` has six alarms (#194). They all email the SNS
topic `rocktalk-ops-alerts`:

| Alarm | Fires when | Email |
|---|---|---|
| `rocktalk-api-down` | Route 53's health check on `/api/readyz` fails: the box, the API, Postgres or S3 ([Uptime](#uptime)) | in about 3–4 minutes, and again on recovery |
| `rocktalk-cloudfront-5xx` | more than 5% of the site's requests get a 5xx, for two 5-minute periods in a row ([CloudFront errors](#cloudfront-errors)) | about 10 minutes in, and again on recovery |
| `rocktalk-report-jobs-failed` | a report job ends failed ([Report job alarms](#report-job-alarms)) | within about 2 minutes, for each failure |
| `rocktalk-report-worker-errors` | the report worker crashes outside a job's own error handling: while starting up, out of memory, or at Lambda's time limit | within about 2 minutes |
| `rocktalk-report-jobs-dead-letters` | the dead-letter queue `rocktalk-report-jobs-dlq` holds a message | within 5–10 minutes. It stays in alarm until the queue is empty, so later dead letters don't email |
| `rocktalk-report-worker-slow` | a job ran more than 75% of the worker's 15-minute time limit | within 5 minutes |

Only the first two email again on recovery. The others go back to OK
without an email.

Some problems trip more than one alarm. An outage trips `api-down` and
`cloudfront-5xx`. A job that fails the same unexpected way on every attempt
trips `jobs-failed` and `dead-letters`.

**Who gets them.** The topic emails `ops_alert_email`, or `cost_alert_email`
if that isn't set. As with the cost alerts, nothing is delivered until AWS's
confirmation email has been clicked.

To see every alarm's state, or to check that an alarm's email arrives
without breaking anything:

```sh
aws cloudwatch describe-alarms --region us-east-1 --alarm-name-prefix rocktalk- \
  --query 'MetricAlarms[].[AlarmName,StateValue]' --output text
aws cloudwatch set-alarm-state --region us-east-1 --alarm-name rocktalk-report-jobs-failed \
  --state-value ALARM --state-reason "test"    # emails; back to OK by itself a minute later
aws sns publish --region us-east-1 --subject "RockTalk ops alert test" --message test \
  --topic-arn "$(terraform -chdir=terraform output -raw ops_alerts_topic_arn)"
```

### Uptime

`rocktalk-api-down` watches the API from outside, as a customer would reach it:

- **Health check.** Route 53 fetches `https://rocktalk.gtfscast.com/api/readyz` every 30 s from three regions (us-east-1, us-west-2 and eu-west-1). A checker calls the API unhealthy after three failures in a row. A failure is no connection within 4 s, no response within 2 s after that, or any status other than 2xx or 3xx.
- **Alarm** `rocktalk-api-down`. It fires on the first minute the check is unhealthy, and emails again when the check recovers. An outage reaches the inbox in about 3–4 minutes. A deploy's ~15 s restart is too short to trip it.

The check resolves the domain name, so it goes through CloudFront (#183),
on the uncached `/api/*` behavior. It must stay under `/api`: since the web
app took the rest of the site, `/readyz` is an app page that always answers
200, and a 3xx would pass too. The API sends `/readyz` with
`Cache-Control: no-store`.

The API has two health endpoints, and neither needs a key:

| Endpoint | What it checks | Used by |
|---|---|---|
| `/healthz` | That the process is up. It touches nothing else | Docker's health check, which `deploy.sh`'s `up --wait` and Caddy's start wait on. A database outage doesn't restart the container or fail a deploy |
| `/readyz` | **postgres:** a new connection logs in as `rocktalk_api` and runs the API key and login token lookups every authenticated request starts with (`READINESS_PROBES` in `rocktalk/api/auth.py`), with values that match nothing. So it also fails when the code needs a migration that hasn't been applied: on 2026-11-22 the key lookup joined `app_user` before migration 022 was live, and every API key got a 500 while a check that read only `api_key` passed. **s3:** the instance role reads the tile archive's metadata (`HeadObject` on `TILES_KEY`) | Route 53. It answers 503 if either check fails, and the body names it: `{"ok": false, "checks": {"postgres": false, "s3": true}}` |

`/readyz` (`rocktalk/api/ready.py`) reuses its result for 10 s however many
checkers ask, so Postgres and S3 see one probe every 10 s. Each check gets
1.5 s, since Route 53 waits about 2 s for an answer. A check that runs over
counts as failed, and isn't started again while the first one still hangs.
The API logs why a check failed: `sudo docker compose logs api | grep readyz`.
The role has no `s3:ListBucket`, so a missing tile archive answers 403 like a
credentials problem and fails the `s3` check too. The map would be broken
anyway.

When `rocktalk-api-down` fires:

| What's wrong | What you see |
|---|---|
| The box is down or unreachable | `curl` times out. Check `aws ec2 describe-instance-status` |
| The API container stopped or keeps crashing | Caddy answers 502. In a session: `cd /opt/rocktalk && sudo docker compose ps`, then `logs api` |
| Postgres is down, or `rocktalk_api`'s password or grants changed | `"postgres": false` |
| S3, the instance role, or the tile archive | `"s3": false` |

To check the whole path (#194's acceptance test), stop the API container in a
session and wait for the email:

```sh
cd /opt/rocktalk && sudo docker compose stop api   # ALARM email within about 5 minutes
sudo docker compose start api                      # OK email a few minutes later
```

To look at the check and the alarm:

```sh
aws route53 get-health-check-status --output text \
  --health-check-id "$(terraform -chdir=terraform output -raw health_check_id)" \
  --query 'HealthCheckObservations[].[Region,StatusReport.Status]'
aws cloudwatch describe-alarms --region us-east-1 --alarm-names rocktalk-api-down \
  --query 'MetricAlarms[].[StateValue,StateReason]' --output text
```

### Report job alarms

A [report job](#report-jobs) can go wrong in three ways. Each has its own
alarm:

- **It ends failed, and the failure is recorded.** The causes are:
  - bad parameters;
  - running out of time (the worker stops it 20 s before Lambda's limit);
  - its data release has been pruned;
  - an unexpected error on its last attempt.

  The worker logs one line for each such job, at WARNING:
  `report job failed: <id>: <error>` (`FAILED_LOG` in
  `rocktalk/api/lambda_worker.py`). The metric filter
  `rocktalk-report-jobs-failed` counts those lines as `RockTalk/ReportJobsFailed`,
  and `rocktalk-report-jobs-failed` emails on any. An attempt that SQS will
  retry doesn't log the line.
- **The function crashes, and nothing is recorded.** It failed while starting
  up, ran out of memory or hit Lambda's time limit. `rocktalk-report-worker-errors`
  watches Lambda's `Errors` metric. A job error the handler catches doesn't
  count there: it's reported to SQS as a batch item failure, not as a function
  error. SQS retries the message, so a crash on the first attempt can still
  end in a finished job.
- **The job is dead-lettered.** Every attempt failed, so SQS moved the message
  to `rocktalk-report-jobs-dlq` (14 days' retention).
  `rocktalk-report-jobs-dead-letters` emails once and stays in alarm until the
  queue is empty. It also catches what the first two miss: a message with no
  valid job id, or a crash on every attempt.

`rocktalk-report-worker-slow` is a warning. It fires when a job runs longer
than 75% of `report_worker_timeout_s`, before jobs start failing on the limit.
To give them room, raise `report_worker_timeout_s` or `report_worker_memory_mb`,
or lower the jobs' area caps.

One failure doesn't alarm here: `POST /api/reports` failing to queue a job.
The API marks that row failed and answers 503, which counts toward
`rocktalk-cloudfront-5xx`.

When one fires:

```sh
# Failed jobs: the id and error of each, and the report rows
aws logs filter-log-events --region us-east-1 --log-group-name /aws/lambda/rocktalk-report-worker \
  --start-time $(( ($(date +%s) - 3600) * 1000 )) --filter-pattern '"report job failed"' \
  --query 'events[].message' --output text
psql "$CONNECTION_STRING" -c "SELECT id, attempts, error, finished_at FROM rocktalk.report
  WHERE status = 'failed' ORDER BY finished_at DESC LIMIT 10"
# Crashes: Lambda's own lines say which kind
aws logs filter-log-events --region us-east-1 --log-group-name /aws/lambda/rocktalk-report-worker \
  --start-time $(( ($(date +%s) - 3600) * 1000 )) \
  --filter-pattern '?"Task timed out" ?"Runtime exited" ?Traceback' --query 'events[].message' --output text
# Dead letters: read them, then send them back to the queue, or drop them
DLQ=$(aws sqs get-queue-url --region us-east-1 --queue-name rocktalk-report-jobs-dlq --query QueueUrl --output text)
aws sqs receive-message --region us-east-1 --queue-url "$DLQ" --max-number-of-messages 10 \
  --visibility-timeout 0 --attribute-names All
aws sqs start-message-move-task --region us-east-1 \
  --source-arn "$(aws sqs get-queue-attributes --region us-east-1 --queue-url "$DLQ" \
    --attribute-names QueueArn --query Attributes.QueueArn --output text)"
aws sqs purge-queue --region us-east-1 --queue-url "$DLQ"
```

A dead-lettered job's `status.json` says why it failed, unless the run never
got that far (see [Report worker](#report-worker)). A redriven job runs again
and updates its row: running, then done or failed.

To check the failed-job path end to end (#194's acceptance test), run a job
the worker rejects. Invoke the function directly, since `POST /api/reports`
refuses the box with a 400. Do it only while no jobs are running (see
[Report worker](#report-worker), concurrency):

```sh
aws lambda invoke --region us-east-1 --function-name rocktalk-report-worker \
  --cli-binary-format raw-in-base64-out --payload "{\"id\": \"$(uuidgen)\", \"kind\": \"report\",
  \"params\": {\"minx\": -125, \"miny\": 25, \"maxx\": -66, \"maxy\": 49, \"geometry\": true}}" \
  /dev/stdout    # "status": "failed", "error": "... 10,000 km² ..."; ALARM email within about 2 minutes
```

It writes only `reports/<id>/status.json`.

### CloudFront errors

`rocktalk-cloudfront-5xx` catches the errors the health check doesn't see:
- an endpoint answering 500;
- the origin timing out (504);
- the tiles' S3 origin failing;
- `POST /api/reports` answering 503.

It watches CloudFront's `5xxErrorRate`, which is free and published only in
us-east-1 (dimensions `DistributionId` and `Region = Global`).

Every request through the distribution counts toward the rate: the web app's
calls proxied through Vercel, and Route 53's checks. The checks are most of
the traffic, about 11 requests a minute of about 12 in early December 2026.
So a few failed requests is a few percent. A deploy's ~15 s restart makes a
5-minute average of 2–4%, which is why it takes more than 5% for two periods
in a row.

CloudFront's standard logs aren't on. For the API, uvicorn's access log on
the box shows which requests failed:
`cd /opt/rocktalk && sudo docker compose logs --since 1h api | grep '" 5[0-9][0-9]'`.

### Not watched yet

- **The box's memory and disk**: see [Not done yet](#not-done-yet).

### What it costs

- **The health check:** $1.00 a month for HTTPS. The basic check is one of the 50 Route 53 gives free for AWS endpoints, or $0.50 past them.
- **The alarms:** $0.10 a month each past CloudWatch's 10 free alarms, which the whole account shares. On 2026-12-07 these six plus four others made exactly 10.
- **The failed-jobs metric:** $0.30 a month, prorated by the hour. It's billed only for the hours a job fails in, so it comes to nearly nothing.

## Report jobs

`POST /api/reports` takes `/report`'s parameters as JSON and runs the same
report as a job (#185): for a box too big to wait for, or a report to keep.

```sh
curl -s -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"minx": -114.05, "miny": 37.0, "maxx": -109.04, "maxy": 42.0}' \
  https://rocktalk.gtfscast.com/api/reports                 # 202 {"id": ..., "status": "queued", ...}
curl -s -H "X-API-Key: $KEY" https://rocktalk.gtfscast.com/api/reports/<id>    # poll until done or failed
curl -s --compressed -o utah.json '<download_url>'          # presigned; no key
```

`GET /api/reports` lists your reports, newest first. A report belongs to the
user, for a login token or an API key a user owns, and otherwise to the API
key. Anyone else gets a 404 for it.

How a job runs:
1. `POST /api/reports` writes a `report` row (migration 024,
   `rocktalk/api/report_store.py`) with the [data release](#data-releases)
   being served, and sends the job to the report queue (`REPORT_QUEUE_URL`).
2. The [report worker](#report-worker) on Lambda runs it on that release,
   whatever is current by then. It writes the JSON, gzipped, to
   `s3://$BUCKET_NAME/reports/<id>/result.json.gz`. A job with `formats`
   (#187) also writes the polygons in the box as `geology.gpkg`,
   `geology.geojson` or `geology_shp.zip`, and the summary page
   (`summary.html`, `summary.json`), beside it (`docs/report_outputs.md`).
3. The worker marks the row running, then done or failed, with files read,
   features counted and peak memory, and the files it made (`outputs`,
   migration 034). A job SQS will retry goes back to `queued`, with the
   error.
4. `GET /api/reports/{id}` reads the row, and signs a download link once
   it's done, and one for each file (`files`). `GET /api/reports/{id}/result`
   sends the JSON through the API, for the web app.

- **Identical reports:** resubmitting a report you have queued or running
  returns that job. A done report, from anyone, is reused: the new row points
  at the same file. One that names a data release is reused at any age,
  since a release never changes. One run on the pipeline's tables, before any
  release is published, is reused for `REPORT_REUSE_HOURS` (24). A failed
  report runs again.
- **Jobs that never finish:** SQS retries a job that failed unexpectedly, then
  dead-letters it. A job the worker was killed on every time stays queued or
  running in its row. After `REPORT_JOB_GIVE_UP_S` (1 h), reading it marks it
  failed.
- **If the queue can't be reached,** `POST` marks the new row failed and
  answers 503, so submitting again tries again. Without `REPORT_QUEUE_URL`
  (development), `POST` answers 503 and writes nothing.
- **Area caps** are the worker's (`REPORT_JOB_MAX_AREA_KM2`, 10,000 km² with
  geometry or any `formats`; `REPORT_JOB_SUMMARY_MAX_AREA_KM2`, none
  without). The API checks them too, so a box over them is a 400, not a
  failed job.
- **Files** (`formats`: `gpkg`, `geojson`, `shp`, `summary`) are part of a
  report's parameters, so a reused report has the same files and its row
  points at the original's. The polygon files leave out maps whose publishers
  haven't allowed redistribution (#182); `withheld_datasets` lists them. Each
  file's link is signed like the result's, as an attachment named
  `rocktalk-report-<id>-<name>`, except `summary.html`, which a browser shows.
  The web app links to them; the API doesn't relay them.
- **Results are kept.** There is no lifecycle rule on `reports/` (the bucket
  had none on 2026-11-22). A report is something its owner downloads again,
  and a summary is a few KB gzipped. Results with geometry are bigger: the
  914 km² Boston box is 71 MB of JSON. So are files: every format of a
  183 km² Boston box comes to about 10 MB. Revisit with quotas (#189). The
  bucket isn't in Terraform, and `aws s3api
  put-bucket-lifecycle-configuration` replaces a bucket's whole lifecycle
  configuration, so add any rule there with care.
- **Download links** are presigned with the instance role and last
  `REPORT_URL_EXPIRES_S` (15 min), or less if the role's credentials expire
  first. `GET /api/reports/{id}` signs a fresh one each time. The file is
  served with `Content-Encoding: gzip`: browsers and HTTP libraries unpack
  it, and `curl` needs `--compressed`. The link asks S3 to send it as an
  attachment named `rocktalk-report-<id>.json`, so a browser saves it.
- **The web app** shows a report's result by reading
  `GET /api/reports/{id}/result`, which streams the same gzipped bytes from
  S3. It can't fetch the presigned link: that's on S3's origin, and the
  bucket has no CORS rule. The app only does this for results up to 5 MB
  gzipped; bigger ones are downloaded instead.
- **Permissions:** the instance role reads `reports/*` (`ReportResults` in
  `terraform/iam.tf`), to sign the links, and sends to the queue
  (`QueueReportJobs`). `rocktalk_api`, which the API and the worker both use,
  inserts and updates `report` (migration 024). Migration 034 adds its
  `outputs` column; apply it before deploying code that reads it, since the
  API selects every column of `report`.
- **`/report` itself** still answers inline, up to its area caps.
  `rocktalk/ops/bench_report.py` times it against the number of candidate
  parquets (numbers under [Measured](#measured)), for when it should send
  big boxes to jobs instead.

To turn it on for the first time, after the [report worker](#report-worker)
exists:
1. Apply `rocktalk/migrations/024_report.sql` as `rocktalk_pipeline`. It also
   grants `rocktalk_api` its writes. The worker updates rows here, so apply it
   before the worker image with this code is deployed.
2. Run `terraform -chdir=terraform apply -var aws_profile=admin`. It adds
   `ReportResults` and `QueueReportJobs` to the instance role, and
   `REPORT_QUEUE_URL` to the API's settings.
3. Deploy, which writes the new setting into the box's `.env`.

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
uv run python rocktalk/ops/cost_report.py              # the last 3 months, 14 days of egress
uv run python rocktalk/ops/cost_report.py --months 12 --egress-days 30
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
| EC2, t4g.small | $12.26 |
| Public IPv4 address (the Elastic IP) | $3.65 |
| EBS, 30 GB gp3 | $2.40 |
| S3, about 200 GB of downloads, parquets and tiles | about $4.50, plus requests |
| ECR, up to 20 images | under $1 |
| CloudFront: everything visitors get (map tiles, reports) | $0 within the always-free tier's 1 TB and 10M requests a month, then $0.085/GB; or $0 flat on the Free plan (see [CloudFront pricing](#cloudfront-pricing)) |
| Route 53 alias records, the ACM certificate, the first 1,000 invalidation paths | $0 |
| Cognito user pool (Essentials) | $0 up to 10,000 monthly active users, then $0.015 each |
| S3 data out to a workstation (scripts reading the bucket; see [S3 egress](#s3-egress)) | $0.09/GB; capped at 25 GB, about $2.25, a day. 726 GB (about $65) on 2026-11-18/19, before the cap |
| [Batch runner](#batch-runner) | $0 while idle; about $0.67 an hour while a box is up (instance, disk and public IPv4). Until 2026-11-22 a stopped instance with a 100 GB disk and an Elastic IP: $11.65 a month idle |
| [Report worker](#report-worker): Lambda, SQS, its subnets and S3 gateway endpoint | nothing while idle, plus ECR storage (cents); a job costs about $0.0005 per 10 s at 4 GB |
| [Monitoring](#monitoring): HTTPS on the Route 53 health check, six alarms and the failed-jobs metric | $1.00, plus $0.10 an alarm past the account's 10 free (see [What it costs](#what-it-costs)) |
| **Total** | **about $25**, plus runner hours and workstation egress |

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

### Raw downloads through CloudFront

A raw download that isn't in the cache needn't be S3 egress. The site's
distribution also serves `/rocktalk/*` and `/ngmdb/*` from the bucket
(`terraform/archives_cdn.tf`), and what CloudFront delivers is free within
its 1 TB a month; S3 doesn't charge for what it sends CloudFront.

- **Signed URLs only.** Both paths trust one key group. `rocktalk/cdn.py` signs a URL for each request with its private key, and a request without one gets 403. The publishers' files are not ours to hand out, so the paths are for the pipeline's own scripts, not for visitors.
- **Only the raw downloads.** `s3_cache.py` sends a content-addressed key through CloudFront. Parquets, tiles and everything else are read from S3 as before, and so is everything on the batch runner (`ROCKTALK_IN_AWS`).
- **Not counted against the daily cap.** The ledger records these bytes in a table of their own, and `stats` shows them per day and for the month.
- **A monthly cap** of 500 GB (`ROCKTALK_CDN_MONTHLY_GB`), half of the free 1 TB, which the site's visitors share. Past it, reads go to S3 again, under the daily cap.
- **S3 is the fallback.** If CloudFront answers with anything but the object (a 403 for a bad key, a 5xx), the script logs it and reads the key from S3, charged as usual. A stream CloudFront breaks is resumed with a Range request.

Setting it up, once:

```sh
terraform -chdir=terraform apply                          # the key pair, key group, two behaviors, bucket policy
uv run python rocktalk/ops/pull_env.py --profile <profile>   # ROCKTALK_CDN_* into ~/.config/rocktalk/env
uv run python rocktalk/s3_cache.py stats                  # shows "Through CloudFront this month"
```

To rotate the key: `terraform apply -replace=tls_private_key.archives`, then
`pull_env.py` again on each workstation. Until then a workstation's old key
gets 403 and its reads fall back to S3.

Not checked against the live distribution yet: nothing has been applied.

An API run on a workstation reads parquets and tiles from S3 too. Mirror
them into the cache first, and point the API at the mirror. `sync` lists the
prefixes once and downloads only what changed. The current
[release](#data-releases) reads its parquet copies under
`features/published/` and its own tiles; with `DATA_RELEASE=live` it reads
the pipeline's parquets, `features/dataset_id=*`, instead:

```sh
uv run python rocktalk/publish/publish_release.py list                     # the current release's id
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

Corpus-wide passes run on an instance in us-east-1, where reading the bucket
costs nothing. No instance stands by: `terraform/batch_runner.tf` keeps a
launch template, and `rocktalk/ops/batch_run.py` does the rest:

1. Launches a box from the template, unless one is already running.
2. Ships the checkout's code through `s3://$BUCKET_NAME/batch/jobs/<id>/`.
3. Runs the command under systemd as user `rocktalk`.
4. Follows the log.

The box powers itself off 20 minutes after its last job
(`batch_idle_minutes`), and powering off terminates it, disk and all. Jobs
submitted within those 20 minutes reuse it; the next one after that waits a
few minutes for a new box's first boot.

```sh
uv run python rocktalk/ops/batch_run.py submit -- python rocktalk/descriptions/extract_pdf_dmu.py --all --no-ocr
cd rocktalk && uv run python ops/batch_run.py submit --name utah -- \
    python ingest/ingest_features.py --reingest --publisher '%Utah%' --shard 0/4
uv run python rocktalk/ops/batch_run.py list
uv run python rocktalk/ops/batch_run.py status        # the box, if one is up, and the latest jobs
uv run python rocktalk/ops/batch_run.py logs <id> -f
uv run python rocktalk/ops/batch_run.py fetch <id>    # its review/ outputs, into review/batch/<id>/
uv run python rocktalk/ops/batch_run.py journal <id>  # its systemd journal, if its log never reached S3
uv run python rocktalk/ops/batch_run.py stop          # terminate the box now, not after the idle timer
```

`submit` gives up following a job that hasn't written its `status.json` to
S3 within 15 minutes. That happens when the box can't reach S3 or Parameter
Store; `journal` reads the job's journal over SSM instead, while the box is
still up.

- **What a job runs.**
  - **The code:** the checkout's tracked files as they are on disk, uncommitted changes included. Untracked `.py` and `.sql` files under `rocktalk/` and `tests/` go along too. Nothing ignored is shipped, and no untracked file that looks like a secret.
  - **Where:** the same folder relative to the checkout as on the workstation, after `uv sync --frozen --group ocr`.
  - **Settings:** a `.env` built from Parameter Store. `/rocktalk-batch/settings` comes from Terraform (`BUCKET_NAME`, `ROCKTALK_IN_AWS=1`, the cache folder, `DB_HOST`); `/rocktalk-batch/connection-string` is the database. S3 is read with the instance role.
- **The database, over the VPC peering.** Each box gets a new public address, used only for downloads (PyPI, apt), so the Crunchy Bridge firewall can't list it. The runner reaches Postgres privately instead, through the default VPC's peering with Crunchy Bridge, which the firewall allows as 172.31.0.0/16:
  - `run-job.sh` puts `DB_HOST` in place of the connection string's host. That's Crunchy's internal name for the cluster, the public `p.` host with `i.` instead, which Terraform derives from `db_host`.
  - `/rocktalk-batch/connection-string` itself keeps the public host, because `rocktalk/ops/pull_env.py` writes every workstation's `.env` from it.
  - A checkout from before this change has a `run-job.sh` that would connect to the public host from an address the firewall doesn't allow. `submit` refuses such a checkout; merge main into it.
- **What stays.**
  - `review/` is one folder that every job shares, so `extract_pdf_dmu.py --all` resumes from its run log. Between boxes it lives in `s3://$BUCKET_NAME/batch/state/review/`. A box copies it down at boot, before any job starts, and back up after each job and as it shuts down. Nothing there is ever deleted. `fetch` brings a job's new `review/` files back.
  - Nothing else outlives a box. The S3 cache (40 GB) keeps archives from one job to the next on the same box; a new box reads them again, which costs nothing in us-east-1.
- **Every box is new.** Each one runs the current first-boot script (`terraform/batch_user_data.sh`) and Canonical's current Ubuntu 24.04 image, looked up at launch. An edit to either reaches the next box after `terraform apply`; no box needs fixing by hand.
- **Scoping.** The runner works on the same live database as every session. Scope runs with `--publisher`, `--dataset-id` and `--shard` as you would locally.
- **Two boxes.** Two submits at the same moment can each launch a box. Each runs its own job and terminates when idle. Later submits use the oldest running one. Both write `review/` to S3, and the later copy of a file wins.
- **LLM passes** (`--llm-backend claude-code`) need the workstation's Claude Code login. Run the rules-only pass on the runner, `fetch` its run log, then run the LLM locally with `--llm auto --run-log review/batch/<id>/review/pdf_dmu_runs.jsonl`. Only the datasets that still need it are read, through the cache.
- **Cost.** Nothing while idle: no instance, disk or address exists between batches. While a box is up, about $0.67 an hour: $0.65 for the `m7g.4xlarge` (16 vCPU, 64 GB), and about $0.01 for its 100 GB disk and $0.005 for its public IPv4 address, both of which go when the box does. Boxes, disks and network interfaces carry the project tag (the template's `tag_specifications`), so they count in the budget.

One-time setup, from the main checkout's Terraform state. Creating the role
and the launch policy needs the admin profile.

1. Add the IAM users who run `batch_run.py` to `batch_launch_users` in `terraform.tfvars`, e.g. `["KourePowerUser"]`. Launching passes the runner's role to EC2 (`iam:PassRole`), which PowerUserAccess doesn't allow; these users get the `rocktalk-batch-launch` policy for it.
2. Run `terraform -chdir=terraform apply -var aws_profile=admin`. It adds the launch template, the runner's role and security group, the launch policy, and `/rocktalk-batch/settings`. A box's first boot takes a few minutes; it installs tesseract, tippecanoe, GDAL, AWS CLI v2, uv and Python 3.13. The aws CLI comes from AWS's own package, not the snap, because snaps refuse users whose home is outside `/home`.
3. Store the pipeline's connection string (`rocktalk_pipeline`'s; see [Database roles](#2-database-roles)), with its public host, where the runner reads it, without it appearing on a command line:

   ```sh
   (umask 077; sed -n 's/^CONNECTION_STRING=//p' .env | tr -d '\n' > /tmp/rocktalk-cs)
   aws ssm put-parameter --profile admin --name /rocktalk-batch/connection-string \
     --type SecureString --overwrite --value file:///tmp/rocktalk-cs
   rm /tmp/rocktalk-cs
   ```

   Terraform doesn't manage this parameter. If it managed a SecureString, it would copy the value into the local state on every refresh.
4. Check it: `uv run python rocktalk/ops/batch_run.py submit --name check -- python rocktalk/ops/batch_run.py check`. On the runner, `check` reports `ROCKTALK_IN_AWS`, the tools (tippecanoe, tesseract, ogr2ogr, ocrmypdf, aws), a database query with the address it came from (`over the VPC peering` for a 172.31.x address), and an S3 read through the cache that charges nothing to the egress ledger. It exits 1 if any of them fails.

History. The runner was set up on 2026-11-20 as a standing instance
(`i-03662448ab0b6424f`), stopped while idle, with Elastic IP 54.87.154.3 in
the Crunchy Bridge firewall. Stopped, it still billed $11.65 a month: $8 for
its 100 GB disk and $3.65 for the address. Measured on 2026-11-22 (#195): in
its first two days it had run for about an hour, for three test jobs. Its
disk held 4.0 GB (the OS and tools about 3 GB, job folders 1.1 GB), its S3
cache 80 KB, and `review/` nothing. The same day it reached Postgres over the
peering from 172.31.42.13 through the `i.` host, with TLS. That made the
address unnecessary, so the runner became a launch template.

## Report worker

Reports too big to answer inline run as jobs (#185, #186). A job is a
message on the SQS queue `rocktalk-report-jobs`. The Lambda function
`rocktalk-report-worker` takes one message at a time and runs the same code
as `GET /report` (`rocktalk/api/bbox_report.py`). It writes two objects:

- `s3://$BUCKET_NAME/reports/<id>/result.json.gz`: the document `/report` would return, gzipped;
- `reports/<id>/status.json`: `running`, then `done` or `failed`, with timings, the error, what the report read (files, datasets, features, peak memory) and which worker ran it.

`POST /api/reports` submits them, with a `report` row the worker keeps up to
date (see [Report jobs](#report-jobs)). Each message names the data release
to read (`release`), and the worker puts that release's schema first in the
search_path, as the API does. `rocktalk/ops/report_jobs.py` puts jobs on the queue
directly, with no row, for testing:

```sh
uv run python rocktalk/ops/report_jobs.py submit --bbox=-73.5,41.2,-69.9,42.9   # waits, prints the status
uv run python rocktalk/ops/report_jobs.py status <id>
uv run python rocktalk/ops/report_jobs.py fetch <id> -o report.json
uv run python rocktalk/ops/report_jobs.py compare     # the fixed test boxes, as jobs and through /report
```

`compare` runs each test box both as a job and through the deployed API's
`/report`, on the release `/report` answered from, then checks the two
documents are the same. `submit --release <id>` reads a release; without it, a
job reads the pipeline's tables. The test boxes are
small, small with geometry, county (1° over Phoenix) and state
(Massachusetts). It deletes its jobs' objects afterwards.

How it's put together (`terraform/report_worker.tf`, `Dockerfile.worker`,
`rocktalk/api/lambda_worker.py`):

- **Image:** a container image, arm64, from AWS's Lambda Python 3.13 base. DuckDB and its spatial, httpfs and aws extensions are over the 250 MB limit for zip packages. The image installs only `pyproject.toml`'s `worker` dependency group. The extensions are installed at build time into `/opt/duckdb/extensions`, and DuckDB's home and spill directories are under `/tmp`, the only writable path on Lambda. Autoinstall is off, so a missing extension fails at once.
- **Network:** two private subnets of its own in the default VPC (172.31.112.0/24 and 172.31.113.0/24). Their route table sends Crunchy Bridge's 172.18.0.0/20 over the peering `pcx-098af527123f52318` (#196) and S3 through a gateway endpoint, and has no internet route. So the function reaches Postgres and the bucket and nothing else, and needs no NAT. The default subnets' routes are unchanged. The Docker network clash that keeps the API box off the peering (#196) doesn't affect Lambda.
- **Database:** the `rocktalk_api` role, read-only except for updating `report` rows, through Crunchy's internal host: `i.` in place of `p.`. It resolves only inside the VPC (to 172.18.0.4), and the Crunchy firewall already allows 172.31.0.0/16. The connection string is in the function's environment, encrypted at rest with the `aws/lambda` key. Reading it from Parameter Store would need an SSM interface endpoint (about $7.30 a month per subnet).
- **S3:** the function's role reads `features/*` and reads and writes `reports/*`, nothing else. Its credentials are the ones Lambda puts in the environment, which `configure_s3`'s `credential_chain` picks up; each status records which provider was used.
- **Queue:** batch size 1. A job that fails twice goes to `rocktalk-report-jobs-dlq` (`report_worker_max_attempts`), and the retry comes after the visibility timeout, the function's timeout plus 60 s. Bad parameters aren't retried, and neither is a job that runs out of time: the worker stops DuckDB 20 s before Lambda's limit and marks the job failed. Delivery is at least once, so a job can run twice; the second run writes the same result over the first.
- **Concurrency:** reserved concurrency and the queue's maximum concurrency are both `report_worker_concurrency` (2). That caps cost and Postgres connections, and keeps SQS from being throttled: a throttled receive counts toward the dead-letter queue. So don't invoke the function directly while jobs are running.
- **Settings:** 4 GB of memory (`report_worker_memory_mb`), of which DuckDB gets 70%. The timeout is 15 minutes (`report_worker_timeout_s`). 2 GB of `/tmp` (`report_worker_tmp_mb`), for DuckDB's spill and a job's files (#187), which are uploaded and deleted one at a time. Jobs have their own area caps: none for summaries, and 10,000 km² with geometry or files (`REPORT_JOB_SUMMARY_MAX_AREA_KM2`, `REPORT_JOB_MAX_AREA_KM2`). Set these, or `DUCKDB_THREADS`, through `extra_report_worker_env`.
- **Logs:** `/aws/lambda/rocktalk-report-worker`, kept 30 days. Each job logs one `job {...}` line with its status, seconds and metrics, and a job that ends failed also logs a `report job failed: <id>: <error>` line, which an alarm counts (see [Report job alarms](#report-job-alarms)). Lambda's `REPORT` lines have the billed duration, the peak memory and, on a cold start, the init duration.

### First-time setup

Terraform needs the admin profile for the roles. The function is created
from the `:latest` image, so the image has to be pushed first:

1. Create the repository and the deploy role's new permissions:
   ```sh
   terraform -chdir=terraform apply -var aws_profile=admin \
     -target=aws_ecr_repository.worker -target=aws_iam_role_policy.deploy
   ```
2. Turn on the workflow's worker job, and run it. It pushes the image, and says the function doesn't exist yet:
   ```sh
   gh variable set REPORT_WORKER_FUNCTION --body rocktalk-report-worker
   gh workflow run deploy-api.yml && gh run watch
   ```
3. Create the rest: the subnets, route table, S3 endpoint, security group, queues, role and function:
   ```sh
   terraform -chdir=terraform apply -var aws_profile=admin
   ```
4. Check it: `uv run python rocktalk/ops/report_jobs.py compare`. Every box should say `same`.

From then on, a merge to `main` that changes the image deploys it. To
roll back, point the function at an older tag:
`aws lambda update-function-code --function-name rocktalk-report-worker --image-uri <report_worker_repository_url>:<short sha>`.

Jobs that land in the dead-letter queue stay 14 days, and the alarm
`rocktalk-report-jobs-dead-letters` emails about them (see [Report job alarms](#report-job-alarms)).
Each one's `status.json` says `failed`, with the error, unless the run never
got that far. The function's logs have the traceback.

### Running it locally

The image runs on a workstation under the Lambda runtime interface emulator
that's in AWS's base image. Give it the database's public (`p.`) host and AWS
credentials in the environment, as Lambda would:

```sh
docker build -f Dockerfile.worker -t rocktalk-report-worker .
docker run --rm --read-only --tmpfs /tmp --memory 4g -p 127.0.0.1:9000:8080 \
  --env-file worker.env -e AWS_LAMBDA_FUNCTION_MEMORY_SIZE=4096 -e AWS_LAMBDA_FUNCTION_TIMEOUT=900 \
  rocktalk-report-worker
uv run python rocktalk/ops/report_jobs.py compare --boxes small,county \
  --invoke-url http://127.0.0.1:9000/2015-03-31/functions/function/invocations
```

`worker.env` holds `CONNECTION_STRING`, `BUCKET_NAME`, `AWS_REGION`,
`DUCKDB_MEMORY_LIMIT`, and `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` (`aws
configure export-credentials --format env-no-export`). Write it outside the
repo, mode 600, without quotes around values: `--env-file` keeps them. The
parquets then come over the internet, so it counts as egress (see
[S3 egress](#s3-egress)): the county box reads tens of MB.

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

`/report` time against the number of candidate parquets (#185), measured on
2026-11-22 against the deployed API with `rocktalk/ops/bench_report.py` (55
boxes from 0.05° to 5°, centred on ingested datasets, one request each, in
order of size; 1,518 ingested datasets):

| Candidate parquets | Boxes | Median | p90 | Max |
|---|---|---|---|---|
| 3–10 | 26 | 0.6 s | 1.0 s | 1.1 s |
| 12–28 | 14 | 2.1 s | 3.4 s | 3.7 s |
| 35–50 | 3 | 3.7 s | 5.0 s | 5.0 s |
| 51–75 | 7 | 7.0 s | 8.6 s | 9.7 s |
| 81–162 | 5 | 10.2 s | 11.7 s | 16.0 s |

Time grows with the count, at about 0.1 s per parquet, while area alone
says little: a 165,000 km² box over 162 parquets took 7.4 s, and one over
143 took 16 s. So a limit on what `/report` answers inline should count
parquets, not area: 75 would keep p90 under 10 s. `/report` doesn't enforce
one yet, because the web app has no job flow to send big boxes to (#191).

`/units`'s query on its own, in Postgres, is what #11's acceptance (p95 under
500 ms on the full corpus) is about. `uv run python
rocktalk/ops/bench_unit_search.py` times it on a fixed set of searches with
EXPLAIN ANALYZE and exits 1 above that. It times the current data release's
tables, as the API reads them (`--pipeline` for the pipeline's). It also
prints the pages each search read from outside shared buffers, and how long
it waited for them. On
2026-11-19, with 28k units in 1,169 ingested datasets and another heavy
query running, p95 was 264 ms and the slowest search (`sand`, 6,000
matches) 381 ms. Broad terms grow with the corpus, so re-run it after big
loads. For what it found at 72k units, see [`/units` on broad
terms](#units-on-broad-terms-2026-11-24-201), and at 83k, [the search
table](#units-on-broad-terms-the-search-table-2026-12-09-201).

### Interactive endpoints and memory, 2026-11-22 (#193)

What sizes the box. The latencies were measured from a workstation against
the live t4g.medium, over a warm connection; they include the 20 ms round
trip. The script built its sample through the API: 25 searches, then 40
units with features (one per dataset), each unit's extent, a click at the
extent's centre with the map's zoom-12 tolerance, and a 6 × 6 km `/report`
around it. Each request ran twice. "First" is the box's first read of that
parquet; "repeat" comes from DuckDB's cache.

| Endpoint | n | First p50 / p95 | Repeat p50 / p95 |
|---|---|---|---|
| `/features/at` with `dataset_id`, as the map sends it | 40 | 63 / 160 ms | 60 / 78 ms |
| `/features/at`, every dataset at the point | 40 | 342 / 739 ms | 196 / 261 ms |
| `/units/{id}/extent` | 40 | 168 / 341 ms | 49 / 77 ms |
| `/report`, 6 × 6 km | 40 | 209 / 340 ms | 198 / 268 ms |
| `/units` | 25 | 828 / 2,646 ms | 287 / 2,677 ms |

`/units` is slow in Postgres, not on the box: `bench_unit_search.py` the same
day gave p50 790 ms and p95 3.4 s (`sand` 3.0 s, `sand or gravel` 3.3 s,
`alluvium` 2.5 s), against 264 ms on 2026-11-19. Broad terms had outgrown
#11's 500 ms target, and no choice of host changes that. #201 fixed it in
Postgres: see [`/units` on broad terms](#units-on-broad-terms-2026-11-24-201).

CPU doesn't size the box: from 2026-11-19 to 11-21 it averaged 1%, and the
CPU credit balance sat at its 576 maximum. A t4g.small has the same 2 vCPU,
20% baseline and 24 credits an hour as a t4g.medium. Memory does. Peak RSS
of the API process, run locally against S3 and Crunchy Bridge with
`DUCKDB_MEMORY_LIMIT=512MB`:

| After | Peak RSS |
|---|---|
| Startup | 224 MB |
| The first click | 568 MB |
| The interactive requests above (20 units) | 759 MB |
| `/report` over Massachusetts, counts only (34 KB) | 942 MB |
| `/report?geometry=true` over Boston: 97, 219 and 456 km² (6, 10 and 56 MB) | 571, 690 and 858 MB |
| `/report?geometry=true` over Boston, 975 km² (90 MB, 11,109 features) | 1,248 MB |

So a 2 GB t4g.small holds the API under a 1536m container cap, with
`report_max_area_km2` at 500. (The 1.6 GB peak in the first table was the
whole Docker container's usage, not the process's RSS, so the two aren't
directly comparable.)

Cold start, for the Lambda option: importing the app takes 0.4 s, and DuckDB
with spatial 0.1 s. Spawned locally, uvicorn answered `/healthz` after 1.8 s.
The first click then took another 4.0 s over the home link (the first
Postgres TLS connection alone is 0.4 to 0.7 s), and the second took 0.5 s.
A real Lambda cold start needs the VPC set up first (#196).

The API image was 496 MB compressed when it carried every pipeline
dependency (a 1 GB venv). Since #186 it installs only `pyproject.toml`'s
`api` group: the venv is 186 MB and the image about 190 MB compressed. The
report worker's image is about 315 MB compressed, about half of it AWS's
Lambda base image, which Lambda caches. The rest is the `worker` group (154 MB on disk) and DuckDB's
extensions (197 MB).

### `/units` on broad terms, 2026-11-24 (#201)

The database's plan has 27 MB of shared buffers for a 327 MB database, so a
search that touches many pages reads most of them from disk. Pages read in
physical order cost about 0.01 ms each, and random ones about 0.4 ms.
`sand` matches 16,600 rows, and EXPLAIN (ANALYZE, BUFFERS) put 2.7 s of its
3.0 s in reads:

- **The planner couldn't see the query.** The tsquery came from
  `ts_rewrite`, which is volatile, in a CTE, so the planner assumed 361
  matches. It chose nested loops: one index probe per match into `dataset`,
  `unit_group_member` and `map_unit`.
- **The better-row check read the table.** To keep only the row
  `map_unit_best` would pick, the search checks whether the same unit has a
  better row. That needs each sibling's description length, so it read
  3,800 pages at random: 2.0 s.
- **Ranking read TOAST.** `ts_rank_cd` needs each match's tsvector, and a
  long description's was stored out of line: 1.4 s.

What changed:

- `/units` resolves the tsquery first, in a statement of its own
  (`search.build_tsquery_sql`), and binds the result as a value. The
  planner then estimates the matches from `description_tsv`'s statistics
  (16,765 for `sand`) and uses hash joins and parallel workers. The same
  statement sets `plan_cache_mode = force_custom_plan` for the transaction,
  because psycopg prepares a statement it has run five times and Postgres
  may then plan it once for every value.
- Migration 031 stores `no_description`, `map_unit_best`'s first sort key,
  in `map_unit`, and indexes it with the source (`idx_map_unit_best`). The
  check then reads only that index. It also keeps `description_tsv` in the
  row (`STORAGE MAIN`). The API checks for the column, so it reads data
  without it the old way.
- `publish_release.py` vacuums and analyses a release's tables before
  switching to it. A release then has its statistics, and the visibility map
  that lets the check skip the table, from the start.

`bench_unit_search.py` against the live database. Each search is the fastest
of 3 runs; p50 and p95 are over all 69 runs:

| | p50 | p95 | `sand` | `sand or gravel` | `sand` over the Platte |
|---|---|---|---|---|---|
| Before, 2026-11-22 | 790 ms | 3,393 ms | 3,033 ms | 3,327 ms | 457 ms |
| Before, 2026-11-24 | 337 ms | 1,849 ms | 1,582 ms | 1,793 ms | 432 ms |
| tsquery as a value, without 031 | 177 ms | 708 ms | 662 ms | 675 ms | 24 ms |

The two "before" runs differ by a factor of two, most likely in how much of
the table the OS cache held at the time.

Migration 031 went onto the live database on 2026-12-03, followed by
`VACUUM (ANALYZE) map_unit`. The same benchmark that day gave p50 420 ms and
p95 1,503 ms before it, and p50 80 ms and p95 561 ms after: `sand` 427 ms,
and `sand` with `fuzzy` 646 ms, the only search whose fastest run was over
500 ms. Before that, on a local copy of the live
tables, with the same 27 MB of shared buffers, it cut `sand`'s random reads
from about 6,000 (3,800 for the check, about 2,300 for TOAST) to about 120.
Its remaining 8,300 pages are one bitmap heap scan, in physical order. The
local machine's cache holds the whole table, so its times show only the
CPU: `sand` took 162 ms before and 120 ms after. A comparison of 32
searches returned the same rows, ranks, groups and snippets before and
after, from the old code and the new.

### `/units` on broad terms, the search table, 2026-12-09 (#201)

Six days after migration 031 the benchmark failed again: p95 1,070 ms. Two
things were behind that.

- **It timed the wrong tables.** The benchmark read the pipeline's
  `map_unit`, which the API stopped reading when data releases came (#192).
  The pipeline's table is written all day: 15,304 pages against the
  release's 12,469, and its better-row index cost 270 ms to read where
  the release's freshly built one cost 6. On the release the API was
  serving, the same run gave p95 643 ms. The benchmark now times the
  current release.
- **The corpus grew.** The release had 82,635 units. `sand` matched 20,072
  rows and read 7,800 of `map_unit`'s 12,469 pages, because ranking needs
  each match's tsvector, and each row carries its description and thirty
  other columns beside it. Shared buffers hold 3,400 pages, so nearly all
  of those are read again on every search: 320 ms of `sand`'s 560.

A release now holds `unit_search` (`search.unit_search_table_sql`, built by
`publish_release.py`): one row for each row the search could return, which
is one whose unit has no better row, with the columns the search filters
and ranks on, and the row's group. `/units` finds its hits there and reads
`map_unit` only for the rows it returns. It no longer checks each match for
a better row, or joins `unit_group_member`. The API checks for the table
(`unit_groups.group_tables`), so it serves a release without one, and the
pipeline's tables, the old way.

`bench_unit_search.py` on the live database, 2026-12-09, 69 runs each:

| | p50 | p95 | max | `sand` | `sand` with `fuzzy` | `sand`, pages read |
|---|---|---|---|---|---|---|
| The pipeline's tables | 246 ms | 1,070 ms | 1,669 ms | 988 ms | 1,636 ms | 10,985 |
| Release 20261209-164703, no search table | 177 ms | 643 ms | 940 ms | 563 ms | 844 ms | 8,919 |
| The same release, `unit_search` as a temporary table | 34 ms | 213 ms | 355 ms | 125 ms | 300 ms | about 4,000 |

The last row is a trial, not a published release: the table was built in
the benchmark's own session from the release's rows, and the old query
rewritten to read it. All 23 searches returned the same rows either way. A
temporary table isn't in shared buffers and had just been written, so its
pages came from the OS cache and the times flatter it. The pages are the
firmer number: about half. Run the benchmark again after the next publish
for the real figures.

On a local copy of the pipeline's tables (2026-12-09), `publish_release.py`'s
table step took 10 s with `unit_search` in it: 54,342 rows, the same count
as `map_unit_best`, in 5,842 pages against `map_unit`'s 12,465.
With 27 MB of shared buffers, `sand` read 4,477 pages where it had read
8,867, and `sand or gravel` 4,658 where it had read 13,641. 35 searches,
the benchmark's and 12 more over `collapse=false`, the source, confidence
and lithology filters, and deeper pages, returned the same rows, ranks,
groups and snippets from the old query and the new. The record filters
matched nothing either way, because the copy has no records.

What's left for a broad term is the tsvectors themselves, 17 MB for
`sand`'s matches. If the corpus doubles again, the next step is more
shared buffers (a bigger database plan), not another table.

### Report worker

Measured on 2026-11-22 with the worker image on a workstation, under the
Lambda emulator with 4 GB and a read-only filesystem, reading S3 and Crunchy
Bridge over a home connection. Every job's document was the same as the
deployed API's `/report` for the same box (`report_jobs.py compare`).

| Box | Job | Read | Peak memory | Result | Deployed `/report` |
|---|---|---|---|---|---|
| small, Phoenix (93 km²) | 2.6 s, cold (setup 0.3 s) | 3 files, 8 features | 364 MB | 1.2 KB | 0.25 s |
| small, with geometry | 2.2 s | 3 files, 8 features | 575 MB | 2.4 MB | 1.0 s |
| county, 1° over Phoenix | 7.1 s | 40 files, 25,150 features | 824 MB | 44 KB | 1.0 s |
| state, Massachusetts | 6.4 s | 14 files, 170,705 features | 1.7 GB | 10 KB | 2.7 s |

On Lambda itself (4 GB, arm64), measured on 2026-11-22 with
`report_jobs.py compare` right after the first-time setup. All four
documents were the same as the deployed `/report`'s. Job times and peak
memory come from the jobs' statuses. Billed time and the function's memory
come from its `REPORT` log lines. Cost is $0.0000133334 per GB-second plus
$0.20 per million requests:

| Box | Job | Billed | Peak memory (job / function) | Cost | Deployed `/report` |
|---|---|---|---|---|---|
| small, cold | 1.9 s, after 5.2 s init and 29.3 s setup | 42.1 s | 362 MB / 568 MB | $0.0022 | 0.70 s |
| small, with geometry | 1.6 s | 1.7 s | 492 MB / 698 MB | $0.00009 | 0.90 s |
| county, 1° over Phoenix | 4.7 s | 4.8 s | 528 MB / 735 MB | $0.00025 | 2.4 s |
| state, Massachusetts | 4.0 s | 4.0 s | 918 MB / 1,128 MB | $0.00021 | 2.1 s |

Cold starts are slow, and not just the first one after a deploy. A second
cold start 22 minutes later took 5.0 s of init and 24.9 s of setup, and
billed 36.4 s ($0.0019). Those setup times left out the imports `connect()`
starts with (boto3 and DuckDB), another 5.6 s: the log has 35.0 s from
`START` to `report worker ready` on the first cold start, against 29.3 s of
setup. So a job after the worker has been idle starts 35 to 40 s late and
costs about $0.002 more, and the jobs after it, on the same worker, don't.

The same steps take under a second in the image on a workstation, with a
read-only filesystem and no network. Setup isn't waiting on the network.
Traced with `strace` on 2026-12-07, init and setup made no `connect()`
calls and never read `/etc/resolv.conf`, so nothing could hang in the VPC.
They opened 1,239 files totalling 367 MB. That includes DuckDB's three
extensions (spatial 104 MB, aws 69 MB, httpfs 26 MB), which DuckDB reads in
full to check their signatures, and DuckDB's own 65 MB library. Read in
40 s, that's about 9 MB/s. So the likely cause is that Lambda fetches an
image's files from storage the first time they're read, but that isn't
confirmed yet.

Each cold start now logs how long each step of setup took, and the job's
status has the same under `worker.setup_steps`. In the image on a
workstation:

```
report worker ready in 0.37 s (imports 0.10, engine 0.04, duckdb 0.03, spatial 0.05, httpfs 0.01, aws 0.04, s3_secret 0.00, s3_client 0.08; duckdb s3 credentials: credential_chain)
```

On Lambda, if `spatial`, `aws` and `httpfs` take most of the time, the
cause is reading the extensions, and the fix is to read fewer bytes from the
image, for example by copying the extensions from S3 into `/tmp`. A slow
`s3_secret` would point at the credential chain instead.

## Not done yet

- **The box's memory and disk.** Nothing publishes them (it would take the CloudWatch agent), so a full disk or an OOM loop shows only once it breaks `/readyz`.
- **Per-user usage.** The access log doesn't record which user or key made a request, and there are no quotas (#189).
- **Rate limiting.** Stock Caddy has none (it needs the `caddy-ratelimit` plugin and a custom build), so the bbox cap is the only guard on load. A WAF rate-based rule on the distribution would do it at the edge, for the API and the tiles. It's included on the flat-rate Free plan, and costs extra off it (see [CloudFront pricing](#cloudfront-pricing), #189).
- **Faster builds.** The arm64 image builds under QEMU on an x86 runner, as rail-archiver's does; an arm64 runner would be faster.
- **Report jobs from the web app.** The web app doesn't submit or list report jobs yet; downloading a result in a browser needs CORS on the bucket for the presigned link (#191).
- **Publishing is manual.** Nothing publishes a [data release](#data-releases) after an ingest batch or a harmonize run; run `publish_release.py publish` on the batch runner by hand.
