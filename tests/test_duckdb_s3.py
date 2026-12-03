"""DuckDB S3 credentials from AWS_PROFILE (#91): duckdb_s3.configure_s3 (the
API's), and tag_unit_columns' exit status when every parquet read fails."""

from types import SimpleNamespace

import duckdb
import pytest
from sqlalchemy import create_engine, text

import duckdb_s3
from ingest import tag_unit_columns


class _FakeCon:
    """Records SQL; raises duckdb.Error on credential_chain if told to."""

    def __init__(self, chain_fails=False):
        self.chain_fails = chain_fails
        self.sql = []

    def execute(self, sql, params=None):
        if self.chain_fails and "credential_chain" in sql:
            raise duckdb.InvalidInputException("Secret Validation Failure: no profile")
        self.sql.append(sql)
        return self


def _fake_session(monkeypatch, frozen):
    calls = []

    class Session:
        def __init__(self, profile_name=None):
            calls.append(profile_name)

        def get_credentials(self):
            if frozen is None:
                return None
            return SimpleNamespace(get_frozen_credentials=lambda: frozen)

    monkeypatch.setattr(duckdb_s3.boto3, "Session", Session)
    return calls


def test_credential_chain_uses_profile_and_refreshes(monkeypatch):
    calls = _fake_session(monkeypatch, None)
    con = _FakeCon()
    assert (
        duckdb_s3.configure_s3(con, profile="KourePowerUser", region="us-east-1")
        == "credential_chain"
    )
    secret = con.sql[-1]
    assert "PROVIDER credential_chain" in secret
    assert "PROFILE 'KourePowerUser'" in secret
    assert "REGION 'us-east-1'" in secret
    assert "REFRESH auto" in secret
    assert calls == []  # boto3 not needed


def test_falls_back_to_boto3_credentials(monkeypatch):
    calls = _fake_session(
        monkeypatch,
        SimpleNamespace(access_key="AKIA", secret_key="s'cret", token="tok"),
    )
    con = _FakeCon(chain_fails=True)
    assert duckdb_s3.configure_s3(con, profile="p", region="us-east-1") == "boto3"
    assert calls == ["p"]
    secret = con.sql[-1]
    assert "KEY_ID 'AKIA'" in secret
    assert "SECRET 's''cret'" in secret  # quote escaped
    assert "SESSION_TOKEN 'tok'" in secret
    assert "REGION 'us-east-1'" in secret


def test_no_credentials_returns_none(monkeypatch):
    _fake_session(monkeypatch, None)
    con = _FakeCon(chain_fails=True)
    assert duckdb_s3.configure_s3(con) is None
    assert not any("CREATE" in s for s in con.sql)


@pytest.fixture
def tag_env(tmp_path, monkeypatch):
    """Run tag_unit_columns.main() on a sqlite catalog with two ingested datasets."""
    url = f"sqlite:///{tmp_path / 'cat.db'}"
    with create_engine(url).begin() as c:
        c.execute(
            text(
                "CREATE TABLE dataset (id TEXT, s3_feature_key TEXT, title TEXT,"
                " publisher TEXT, status TEXT, unit_column TEXT)"
            )
        )
        c.execute(
            text(
                "INSERT INTO dataset VALUES ('a', 'features/a.parquet', 'A', 'P', 'ingested', NULL),"
                " ('b', 'features/b.parquet', 'B', 'P', 'ingested', NULL)"
            )
        )
        c.execute(
            text(
                "CREATE TABLE map_unit (dataset_id TEXT, unit_code_norm TEXT, unit_code_fold TEXT,"
                " description_source TEXT)"
            )
        )
    monkeypatch.setenv("CONNECTION_STRING", url)
    monkeypatch.setenv("BUCKET_NAME", "bucket")
    monkeypatch.setattr("sys.argv", ["tag_unit_columns.py"])
    # No S3: the parquet's "local copy" is its key; _column_stats is faked too.
    monkeypatch.setattr(
        tag_unit_columns, "_local_parquet", lambda bucket, key, workdir: key
    )


def test_tag_exits_nonzero_when_every_read_fails(tag_env, monkeypatch):
    def forbidden(con, url):
        raise duckdb.HTTPException("HTTP 403 Forbidden")

    monkeypatch.setattr(tag_unit_columns, "_column_stats", forbidden)
    with pytest.raises(SystemExit) as exc:
        tag_unit_columns.main()
    assert exc.value.code not in (None, 0)


def test_tag_tolerates_some_read_failures(tag_env, monkeypatch):
    def one_fails(con, url):
        if url.endswith("a.parquet"):
            raise duckdb.HTTPException("HTTP 404")
        return tag_unit_columns.column_stats(
            [{"OBJECTID": 1}]
        )  # readable, no unit column

    monkeypatch.setattr(tag_unit_columns, "_column_stats", one_fails)
    tag_unit_columns.main()
