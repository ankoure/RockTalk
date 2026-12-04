# Env → DB engine, S3 client and bucket (cluster 2)

**What we found:** 41 copies, including 8 private `_engine()` helpers and one `_connect()` that the modules importing it don't use. **Effort:** M, mostly mechanical. **Payoff:** about 180 lines; one error message; one place to change how credentials are read.

## Why

Nearly every worker script starts the same way:

1. `load_dotenv()`;
2. read `CONNECTION_STRING`, and often `BUCKET_NAME`;
3. exit with a message if they're missing;
4. `create_engine(...)`;
5. build a boto3 session from `AWS_PROFILE` and create an S3 client.

The copies have drifted:

- **Five wordings of the missing-variable message.**
- **`load_dotenv()` is called inside the helper, at module level, or not at all.**
- **Five scripts use `os.environ["CONNECTION_STRING"]`**, so a missing variable gives a `KeyError` traceback instead of a message.

`descriptions/extract_pdf_dmu.py` already has `_connect()`, which returns `(engine, s3, bucket)`. Four modules import other names from `extract_pdf_dmu` and re-inline `_connect()`'s body anyway.

## Where it is

Paths are under `rocktalk/`.

**Private helpers:**

| Helper | Where |
|---|---|
| `_connect()` → `(engine, s3, bucket)` | `descriptions/extract_pdf_dmu.py:6006` |
| `_engine()` | `links/triage_status.py:139` (no `load_dotenv`), `units/borrow_descriptions.py:663`, `units/harmonize_units.py:122`, `units/group_units.py:68`, `units/canonical_units.py:148`, `units/seam_match.py:582`, `publish/source_terms.py:775`, `nlp/extract.py:723` |
| `_s3()` | `publish/source_terms.py:786` |

**`(engine, s3, bucket)` re-inlined** by modules that already import from `extract_pdf_dmu`:

- `descriptions/kgs_legend.py:1389` (`run`)
- `descriptions/vgs_legend.py:1453` (`run`)
- `descriptions/extract_fgs_ofr80.py:355` (`run_db`)
- `descriptions/csd_units.py:1735` (`main`)
- `descriptions/extract_pdf_dmu.py:6538`, inside the module that defines `_connect()`

**getenv + SystemExit + create_engine inline in `main()`:**

- `links/`: `match_fgs_catalog.py:89`, `match_mdeq_catalog.py:87`, `match_usgs_pubs.py:102`, `link_nebraska_csd.py:104`, `add_curated_links.py:70`, `seed_ngmdb_items.py:86`, `simulate_dispatch.py:87`, `resolve_links.py:814`
- `ingest/`: `backfill_datasets.py:103`, `ingest_features.py:2429`, `tag_unit_columns.py:677`, `sort_feature_parquets.py:178`, `fgdc_edom_report.py:148`, `download_worker.py:545`
- Others: `units/unit_coverage.py:369`, `publish/build_tiles.py:885`, `publish/publish_release.py:1199`, `ops/api_keys.py:128`, `ops/report_outputs.py:98`, `run_spiders.py:20`

**`os.environ["CONNECTION_STRING"]`, which raises `KeyError` when the variable is missing:**

`nlp/ls_tasks.py:240`, `nlp/build_dataset.py:1792`, `ops/batch_run.py:515`, `ops/bench_report.py:136`, `ops/bench_unit_search.py:99`

**`boto3.Session(profile_name=p) if p else boto3.Session()`** appears 22 times. Besides the sites above, it's in:

`s3_cache.py:1273`, `units/seam_match.py:839`, `units/unit_coverage.py:260`, `ops/cost_report.py:359`, `api/main.py:356, 388, 417`, `duckdb_s3.py:56`.

The ternary is redundant. `boto3.Session(profile_name=None)` is the same as `boto3.Session()`, and botocore reads `AWS_PROFILE` from the environment itself.

## What's the same, what varies

```
same:   load_dotenv → getenv CONNECTION_STRING [+ BUCKET_NAME] → SystemExit if missing
        → create_engine; boto3 session from AWS_PROFILE → client("s3")
varies: which variables are required
        message wording ("env var is required", "is required", "is required (from .env)", ...)
        load_dotenv inside the helper / at module level / absent
        imports inside the function (so a local-file CLI mode doesn't load boto3) vs at the top
        create_engine / client kwargs (api/main.py: NullPool, connect_timeout, BotoConfig)
```

## Design

Add a new top-level module, `rocktalk/connect.py`, next to `duckdb_s3.py`, which is where the "credentials for a client" helper already lives. It holds plain functions. Kwargs pass straight through, so callers that tune the engine or the client don't need flags. **Imports stay inside the functions**, so scripts with a local-file mode still run without AWS libraries.

```python
"""Database engine, S3 client and bucket from the environment (.env included)."""

import os


def require_env(*names: str) -> tuple[str, ...]:
    """The variables' values, after load_dotenv(). Exits naming every missing one."""
    from dotenv import load_dotenv

    load_dotenv()
    missing = [n for n in names if not os.getenv(n)]
    if missing:
        raise SystemExit(f"{' and '.join(missing)} env var(s) required (see .env.example)")
    return tuple(os.environ[n] for n in names)


def engine(**kwargs):
    from sqlalchemy import create_engine

    (url,) = require_env("CONNECTION_STRING")
    return create_engine(url, **kwargs)


def s3_client(**kwargs):
    import boto3

    profile = os.getenv("AWS_PROFILE") or None
    return boto3.Session(profile_name=profile).client("s3", **kwargs)


def bucket() -> str:
    (name,) = require_env("BUCKET_NAME")
    return name


def engine_s3_bucket():
    """For the workers that need all three; checks both variables up front."""
    require_env("CONNECTION_STRING", "BUCKET_NAME")
    return engine(), s3_client(), bucket()
```

`extract_pdf_dmu._connect()` can then be deleted, with its callers moved to `connect.engine_s3_bucket()`.

## Before / after

`descriptions/kgs_legend.py`, in `run`:

```python
import boto3
from dotenv import load_dotenv
from sqlalchemy import create_engine

load_dotenv()
connection, bucket = os.getenv("CONNECTION_STRING"), os.getenv("BUCKET_NAME")
if not (connection and bucket):
    raise SystemExit("CONNECTION_STRING and BUCKET_NAME env vars are required")
profile = os.getenv("AWS_PROFILE")
s3 = (boto3.Session(profile_name=profile) if profile else boto3.Session()).client(
    "s3"
)
engine = create_engine(connection)
```

```python
engine, s3, bucket = connect.engine_s3_bucket()
```

Every `_engine()` in `units/` becomes `connect.engine()`.

## Decisions to make first

- **`ops/batch_run.py:515` stays as it is.** It sits inside the preflight's `try` and reports failures. `SystemExit` is a `BaseException`, so `connect.engine()` would end the preflight instead of reporting the failure.
- **The API is out of scope.** `api/main.py:263` reads its configuration once at module level, with pool and timeout settings, and `api/lambda_worker.py` has Lambda-specific tuning. Only the API's three session ternaries can move, to `connect.s3_client(region_name=..., config=...)`.
- **The message wording changes.** If any test or runbook matches the old text, update it. A grep of `tests/` for `env var is required` finds none.
- **The four `os.environ[...]` sites in `nlp/` and `ops/bench_*`** change from a `KeyError` traceback to a message. That's intended.

## Steps

- [x] Add `rocktalk/connect.py` and `tests/test_connect.py`.
- [x] `units/`, `publish/source_terms.py`, `nlp/extract.py`, `links/triage_status.py`: `_engine()` → `connect.engine()`, and delete the helpers. source_terms' `_s3()` too.
- [x] `descriptions/`: kgs, vgs, fgs and csd → `connect.engine_s3_bucket()`. `extract_pdf_dmu._connect()` is deleted and its four callers updated; test_extract_pdf_dmu now patches `X.connect.engine_s3_bucket`.
- [x] The inline sites in `links/`, `ingest/`, `publish/`, `ops/`, `nlp/` and `run_spiders.py`. `seed_ngmdb_items.py` and `backfill_datasets.py` gained the `sys.path` block their neighbours have, so `import connect` works when they run as scripts.
- [x] The S3-only sites: `s3_cache.py`, `seam_match.py`, `unit_coverage.py --refresh`, `tag_unit_columns._local_parquet`, `nlp/artifacts.py`, `nlp/build_dataset.publish_s3`.
- [x] Remove the `load_dotenv`, `boto3` and `os` imports that are no longer needed. Module-level `load_dotenv()` calls stay: those modules read other variables.

### What changed from the design

- **`connect.aws_session(**kwargs)` was added.** build_tiles (CloudFront), batch_run (`_session`, returned to callers) and others need a session rather than only an S3 client. `s3_client()` is built on it.
- **`engine()` takes no kwargs.** No pipeline site passes engine options. `engine_s3_bucket(**kwargs)` passes kwargs to the S3 client, for the three sites that set `max_pool_connections`.
- **The messages keep the most common existing wording**: "X env var is required" / "X and Y env vars are required". unit_coverage loses its "for --refresh" suffix. The "(from .env)" variants are gone.
- **The API is untouched, including the three ternaries.** Its images (`Dockerfile`, `Dockerfile.worker`) copy only `rocktalk/duckdb_s3.py` and `rocktalk/api/`, and `deploy-api.yml` triggers on those paths. Moving the ternaries would need all three changed, a deploy-path risk for three one-liners.
- **Left as they are:**
  - `simulate_dispatch` and `report_outputs`. The variable is optional there, and their messages name the alternative (`--urls`, `--features-base-url`).
  - `cost_report` and `report_jobs`. They build one session for several services (ce, sts, budgets; sqs) with a region. Neither has path setup, so converting would add a 6-line block to save a 2-line ternary.
  - The optional bucket reads in `run_spiders`, `nlp/extract` and `cost_report`.
- **`nlp/ls_tasks` and `nlp/build_dataset` keep `load_dotenv(find_dotenv(usecwd=True))`.** They search for `.env` from the working directory; `connect` searches from its own folder. Only their `create_engine(os.environ[...])` moved.
- **`ops/api_keys.py` now loads `.env`** through `connect.engine()`; it didn't before. A shell value still wins, since `override=False`.

## Tests

Most `main()`s have no tests, so the safety net is `test_connect.py` plus running a dry run of each kind of script once. For example: `links/match_usgs_pubs.py --dry-run`, `units/harmonize_units.py report`, and `descriptions/kgs_legend.py --dataset-id <id> --dry-run`.

## Done when

- `grep -rn 'getenv("CONNECTION_STRING")\|environ\["CONNECTION_STRING"\]' rocktalk` finds only `simulate_dispatch.py`, `report_outputs.py`, `ops/batch_run.py` (the preflight), `api/main.py` and `api/lambda_worker.py`. ✓
- `grep -rn 'boto3.Session(profile_name=' rocktalk` finds only `connect.py`, `duckdb_s3.py` and `pull_env.py` (explicit profile arguments), `cost_report.py` and `api/main.py` (see above). ✓
- Every changed script imports when run as `python rocktalk/<dir>/<script>.py`. With the variables unset, each stops with the new message. ✓
