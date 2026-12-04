"""Engine, S3 client and bucket from the environment (rocktalk/connect.py)."""

import boto3
import pytest

import connect

VARS = ("CONNECTION_STRING", "BUCKET_NAME", "AWS_PROFILE")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """No .env and none of the variables, unless a test sets them."""
    monkeypatch.setattr(connect, "load_dotenv", lambda: None)
    for name in VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def sessions(monkeypatch):
    """Fake boto3.Session; records (profile_name, kwargs) and client() calls."""
    calls = []

    class Session:
        def __init__(self, profile_name=None, **kwargs):
            calls.append(("session", profile_name, kwargs))

        def client(self, service, **kwargs):
            calls.append(("client", service, kwargs))
            return f"{service} client"

    monkeypatch.setattr(boto3, "Session", Session)
    return calls


def test_one_missing_variable():
    with pytest.raises(SystemExit, match="^BUCKET_NAME env var is required$"):
        connect.bucket()


def test_names_every_missing_variable(monkeypatch, sessions):
    with pytest.raises(
        SystemExit, match="^CONNECTION_STRING and BUCKET_NAME env vars are required$"
    ):
        connect.engine_s3_bucket()
    monkeypatch.setenv("CONNECTION_STRING", "sqlite://")
    with pytest.raises(SystemExit, match="^BUCKET_NAME env var is required$"):
        connect.engine_s3_bucket()
    assert sessions == []  # nothing built before the check


def test_blank_counts_as_missing(monkeypatch):
    monkeypatch.setenv("CONNECTION_STRING", "")
    with pytest.raises(SystemExit, match="CONNECTION_STRING"):
        connect.engine()


def test_loads_dotenv_before_reading(monkeypatch):
    monkeypatch.setattr(
        connect, "load_dotenv", lambda: monkeypatch.setenv("BUCKET_NAME", "from-dotenv")
    )
    assert connect.bucket() == "from-dotenv"


def test_engine_bucket_and_s3(monkeypatch, sessions):
    monkeypatch.setenv("CONNECTION_STRING", "sqlite://")
    monkeypatch.setenv("BUCKET_NAME", "bkt")
    engine, s3, bucket = connect.engine_s3_bucket(config="cfg")
    assert (str(engine.url), s3, bucket) == ("sqlite://", "s3 client", "bkt")
    assert sessions[-1] == ("client", "s3", {"config": "cfg"})


@pytest.mark.parametrize("profile, expected", [("p", "p"), ("", None), (None, None)])
def test_aws_profile(monkeypatch, sessions, profile, expected):
    if profile is not None:
        monkeypatch.setenv("AWS_PROFILE", profile)
    connect.aws_session(region_name="us-east-1")
    assert sessions == [("session", expected, {"region_name": "us-east-1"})]


def test_s3_client_passes_kwargs(monkeypatch, sessions):
    monkeypatch.setenv("AWS_PROFILE", "p")
    assert connect.s3_client(config="cfg") == "s3 client"
    assert sessions == [("session", "p", {}), ("client", "s3", {"config": "cfg"})]
