# Deploying the API

The bbox report API (`ngmdb/api`) runs as a Docker container on one EC2
instance in us-east-1, behind Caddy. Every data endpoint wants an API key in
the `X-API-Key` header (see [API keys](#api-keys)). Only `/healthz`, the `/map`
page and the `/docs` pages are open, and they serve no data.

| Piece | Where |
|---|---|
| API + Caddy | `compose.yaml` on an EC2 instance, us-east-1 |
| Postgres | Crunchy Bridge, AWS us-east-1. The API connects as the read-only `ngmdb_api` role (`deploy/api_role.sql`) |
| Feature parquets | The S3 bucket, us-east-1. The API reads it with the instance's IAM role |

Everything is in the same region, so reading the parquets costs nothing in
data transfer and never crosses the internet.

## Settings

The API reads the same `.env` as the scripts (`.env.example`), plus these:

| Variable | Default | Notes |
|---|---|---|
| `DUCKDB_MEMORY_LIMIT` | 80% of RAM | Use `1GB` on a 4 GB instance |
| `REPORT_MAX_AREA_KM2` | `1000` | Largest bbox `/report` accepts. `0` turns the cap off |
| `ENABLE_COVERAGE_ENDPOINT` | off | `GET /coverage` costs about a minute of Postgres time, and `ngmdb_api`'s 30 s statement timeout stops it anyway |
| `SITE_ADDRESS` | (required by compose) | The API's domain name; Caddy gets its certificate |
| `API_MEM_LIMIT` | `3g` | The container's memory cap. Over it, Docker kills the API and restarts it |

On the server, leave `AWS_PROFILE` blank so S3 reads use the instance role.
Wrap any value that contains `$` in single quotes; Compose expands `$` in
unquoted values.

## One-time setup

### 1. Database role

From a machine that already has the admin `CONNECTION_STRING`:

```sh
psql "$CONNECTION_STRING" -f deploy/api_role.sql
psql "$CONNECTION_STRING" -c '\password ngmdb_api'
```

The role is read-only (`default_transaction_read_only`, SELECT grants only),
cancels any query that runs past 30 s, and sees new tables that later
migrations create, as long as you run the migrations as the same admin role.

In the Crunchy Bridge dashboard, add the instance's Elastic IP (step 3) to the
cluster's firewall rules.

Then apply `ngmdb/migrations/016_api_key.sql` if the database predates it
(fresh databases get the `api_key` table from `schema.sql`).

### 2. IAM role

Create an EC2 role with this inline policy, using the bucket name from `.env`:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": "s3:GetObject",
    "Resource": "arn:aws:s3:::BUCKET_NAME/features/*"
  }]
}
```

### 3. EC2 instance

- **Instance:** t4g.medium (4 GB, arm64) or t3.medium (x86), running Ubuntu 24.04 LTS with a 30 GB gp3 volume and the role from step 2.
- **Security group:** port 22 from your IP only; ports 80 and 443 from anywhere. Caddy needs port 80 to get its certificate.
- **Elastic IP:** allocate one and attach it.
- **Metadata hop limit:** containers sit one network hop further from the instance metadata service than the host. With a hop limit of 1, the API gets no role credentials, and every S3 read fails with 403. Set it to 2:
  ```sh
  aws ec2 modify-instance-metadata-options --instance-id i-... \
      --http-tokens required --http-put-response-hop-limit 2
  ```
- **Docker:** `curl -fsSL https://get.docker.com | sh` installs Docker and the compose plugin. Then run `sudo usermod -aG docker ubuntu` and log in again.

### 4. DNS

Point an A record for the API's hostname at the Elastic IP. Do this before
the first `docker compose up`; until the name resolves, Caddy can't get its
certificate.

### 5. First deploy

The repo is private, so give the instance a read-only deploy key:

```sh
# on the instance
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519 -N ''
cat ~/.ssh/id_ed25519.pub
# on your machine: paste it as a deploy key
gh repo deploy-key add key.pub --title ec2-api   # or repo Settings → Deploy keys
# on the instance
git clone git@github.com:ankoure/RockTalk.git && cd RockTalk
```

Write `.env` (`chmod 600 .env`), then start the stack:

```sh
CONNECTION_STRING=postgresql://ngmdb_api:PASSWORD@HOST:5432/surficialgeology?options=-csearch_path%3Dngmdb,public
BUCKET_NAME=...
AWS_REGION=us-east-1
AWS_PROFILE=
DUCKDB_MEMORY_LIMIT=1GB
SITE_ADDRESS=api.example.org
```

```sh
docker compose up -d --build
docker compose logs -f caddy        # watch it get the certificate
curl https://api.example.org/healthz
curl -H "X-API-Key: $KEY" 'https://api.example.org/report?minx=-111.95&miny=33.40&maxx=-111.85&maxy=33.49'
```

Then open `https://api.example.org/map`. It asks for a key the first time
the API turns it down, and keeps it in that browser.

## API keys

Keys are created on your own machine, with the admin `CONNECTION_STRING`.
Local development and the server share the database, so one key works
against both:

```sh
uv run python ngmdb/api_keys.py create "laptop"    # prints the key, once
uv run python ngmdb/api_keys.py list
uv run python ngmdb/api_keys.py revoke ngm_AbC123  # prefix from `list`, or the id
```

- Only a key's SHA-256 hash is stored, so a lost key can't be recovered; revoke it and create another.
- The API caches each key check for 60 s, so a revoked key stops working within a minute.
- A request without a valid key gets a 401.
- The `/map` page keeps its key in the browser's localStorage. The "API key" button replaces the key, and saving an empty field forgets it.
- Interactive docs are at `/docs`. Use "Authorize" there to send a key.
- The OpenAPI spec is at `/openapi.json`. The repo keeps a copy in `docs/openapi.json` for client generation; regenerate it with `uv run python -m ngmdb.api.openapi` when an endpoint changes.

## Updating

```sh
git pull && docker compose up -d --build
```

Keep running migrations from your own machine as the admin role, as before.

## Measured

These were measured on 2026-11-19 with the stack in local Docker, reading S3
and Crunchy Bridge over a home connection, so EC2 should be faster.

| Request | Time | Response |
|---|---|---|
| `/report`, small Phoenix bbox | 1.1 s cold, 0.12 s warm | 2.6 KB |
| `/report`, 182 km² over Boston | 6.0 s cold | 6.1 MB, 2.3 MB gzipped |
| `/report`, 914 km² over Boston (under the cap) | 11.5 s | 71 MB, 8,095 polygons; container peaked at 1.6 GB |
| `/units?q=glacial till` | 0.3 s | 22 KB |

The image is 496 MB compressed. It carries every pipeline dependency (the
venv is 1 GB); an `api` dependency group would slim it down.

## Not done yet

- **Per-key usage.** The access log doesn't record which key made a request, and keys have no quotas.
- **Rate limiting.** Stock Caddy has none (it needs the `caddy-ratelimit` plugin and a custom build), so the bbox cap is the only guard on load.
- **CI.** Nothing builds or deploys the image automatically yet.
- **#101.** Once the map draws from PMTiles and `/report` stops returning geometry, the area cap can go up.
