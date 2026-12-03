"""S3 credentials for DuckDB, resolved from AWS_PROFILE like the boto3 workers.

DuckDB's httpfs reads AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY from the
environment but not AWS_PROFILE, so with a profile-only .env every
read_parquet('s3://...') returns HTTP 403 (#91). configure_s3() creates an
S3 secret on the connection instead:

1. The `aws` extension's credential_chain provider with the profile. DuckDB
   refreshes these credentials when they expire (REFRESH auto), which matters
   for SSO / assume-role profiles in the long-running API.
2. If that fails (the extension can't be installed, or the AWS C++ SDK can't
   resolve this profile type), boto3's credentials, frozen at connect time.
"""

from __future__ import annotations

import logging

import boto3
import duckdb


log = logging.getLogger(__name__)

SECRET_NAME = "rocktalk_s3"


def _lit(value: str) -> str:
    """Quote a value as a SQL string literal."""
    return "'" + value.replace("'", "''") + "'"


def configure_s3(
    con: duckdb.DuckDBPyConnection,
    *,
    profile: str | None = None,
    region: str | None = None,
) -> str | None:
    """Give `con` S3 credentials. Returns the provider used, or None if none found."""
    con.execute("INSTALL httpfs; LOAD httpfs;")
    region_opt = f", REGION {_lit(region)}" if region else ""

    profile_opt = f", PROFILE {_lit(profile)}" if profile else ""
    try:
        con.execute("INSTALL aws; LOAD aws;")
        con.execute(
            f"CREATE OR REPLACE SECRET {SECRET_NAME} (TYPE s3, PROVIDER credential_chain"
            f"{profile_opt}{region_opt}, REFRESH auto)"
        )
        log.info("duckdb s3: credential_chain (profile=%s)", profile or "default")
        return "credential_chain"
    except duckdb.Error as e:
        reason = str(e).splitlines()[0] if str(e) else type(e).__name__
        log.info("duckdb s3: credential_chain unavailable (%s); trying boto3", reason)

    session = boto3.Session(profile_name=profile) if profile else boto3.Session()
    creds = session.get_credentials()
    if creds is None:
        log.warning(
            "duckdb s3: no AWS credentials found (profile=%s); S3 reads will fail",
            profile or "default",
        )
        return None
    frozen = creds.get_frozen_credentials()
    token_opt = f", SESSION_TOKEN {_lit(frozen.token)}" if frozen.token else ""
    con.execute(
        f"CREATE OR REPLACE SECRET {SECRET_NAME} (TYPE s3, KEY_ID {_lit(frozen.access_key)}, "
        f"SECRET {_lit(frozen.secret_key)}{token_opt}{region_opt})"
    )
    log.info("duckdb s3: boto3 credentials (profile=%s)", profile or "default")
    return "boto3"
