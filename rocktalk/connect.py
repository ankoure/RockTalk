"""Database engine, S3 client and bucket from the environment (.env included).

Pipeline scripts need some of CONNECTION_STRING, BUCKET_NAME and
AWS_PROFILE. These helpers load .env, exit with one message naming every
missing variable, and pass keyword arguments through to boto3.
SQLAlchemy and boto3 are imported inside the functions, so a script's
local-file mode doesn't load them.

The API (api/main.py, api/lambda_worker.py) reads its own configuration:
its images ship only api/ and duckdb_s3.py.
"""

import os

from dotenv import load_dotenv


def require_env(*names: str) -> tuple[str, ...]:
    """The variables' values, after loading .env. Exits naming every missing one."""
    load_dotenv()
    missing = [n for n in names if not os.getenv(n)]
    if len(missing) == 1:
        raise SystemExit(f"{missing[0]} env var is required")
    if missing:
        raise SystemExit(f"{' and '.join(missing)} env vars are required")
    return tuple(os.environ[n] for n in names)


def engine():
    """SQLAlchemy engine for CONNECTION_STRING."""
    from sqlalchemy import create_engine

    (url,) = require_env("CONNECTION_STRING")
    return create_engine(url)


def bucket() -> str:
    (name,) = require_env("BUCKET_NAME")
    return name


def aws_session(**kwargs):
    """boto3 session for AWS_PROFILE; the default credential chain when it's blank."""
    import boto3

    load_dotenv()
    return boto3.Session(profile_name=os.getenv("AWS_PROFILE") or None, **kwargs)


def s3_client(**kwargs):
    """S3 client from aws_session(); kwargs go to Session.client."""
    return aws_session().client("s3", **kwargs)


def engine_s3_bucket(**kwargs):
    """(engine, S3 client, bucket), checking both variables before building anything.
    kwargs go to the S3 client, as in s3_client()."""
    require_env("CONNECTION_STRING", "BUCKET_NAME")
    return engine(), s3_client(**kwargs), bucket()
