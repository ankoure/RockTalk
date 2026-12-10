"""Data releases (#192): naming and caching (rocktalk/api/releases.py), the
tiles per release (rocktalk/api/tiles.py), and publish_release.py's logic.

The SQL runs against Postgres, which the suite doesn't have; it was checked
against postgis/postgis:16-3.4 (docs/deploy.md, Data releases).
"""

from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError

from publish import publish_release as pr
from api.releases import (
    LIVE,
    CurrentRelease,
    Release,
    ReleaseMissing,
    check_release_id,
    new_release_id,
    published_parquet_key,
    release_from_row,
    schema_for,
    tiles_key_for,
)
from api.tiles import FileTiles, S3Tiles, Tilesets


UTC = timezone.utc
T0 = datetime(2026, 11, 22, 15, 30, 0, tzinfo=UTC)
DS = "e6a06cc1-9c53-4ae9-be94-f698f0003883"


# ------------------------------------------------------------------ naming


def test_release_names():
    rid = new_release_id(T0)
    assert rid == "20261122-153000"
    assert schema_for(rid) == "release_20261122_153000"
    assert tiles_key_for(rid) == "tiles/20261122-153000/features.pmtiles"


def test_release_id_is_utc():
    est = timezone(timedelta(hours=-5))
    assert (
        new_release_id(datetime(2026, 11, 22, 10, 30, tzinfo=est)) == "20261122-153000"
    )


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "latest",
        "20261122",
        "20261122-1530",
        "x; DROP SCHEMA",
        "20261122-153000 ",
        "../20261122-153000",
    ],
)
def test_release_id_rejects(bad):
    with pytest.raises(ValueError):
        check_release_id(bad)
    with pytest.raises(ValueError):
        schema_for(bad)


def test_published_parquet_key():
    assert (
        published_parquet_key(DS, '"9B6C09F7F8C4282F3FCD5E4A83E9B8D3"')
        == f"features/published/dataset_id={DS}/9b6c09f7f8c4282f3fcd5e4a83e9b8d3.parquet"
    )
    # a multipart upload's ETag
    assert published_parquet_key(DS, '"0f343b0931126a20f133d67c2b018a3b-3"').endswith(
        "/0f343b0931126a20f133d67c2b018a3b-3.parquet"
    )
    with pytest.raises(ValueError):
        published_parquet_key(DS, '"../../tiles/x"')


# ---------------------------------------------------------- current release


def _row(**kw):
    row = {
        "id": "20261122-153000",
        "schema_name": "release_20261122_153000",
        "tiles_key": "tiles/20261122-153000/features.pmtiles",
        "snapshot_at": T0,
        "current_since": T0,
        "stats": {"datasets": 3},
        "schema_exists": True,
    }
    return row | kw


def test_release_from_row():
    r = release_from_row(_row())
    assert (r.id, r.schema, r.tiles_key, r.stats) == (
        "20261122-153000",
        "release_20261122_153000",
        "tiles/20261122-153000/features.pmtiles",
        {"datasets": 3},
    )
    assert release_from_row(_row(stats=None)).stats == {}


def test_release_from_row_without_its_schema():
    """A dropped schema must fail loudly: Postgres would skip it in the
    search_path and read the pipeline's tables instead."""
    with pytest.raises(ReleaseMissing):
        release_from_row(_row(schema_exists=False))


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Lookup:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        return a


A = Release("20261122-153000", "release_20261122_153000", "tiles/a")
B = Release("20261123-090000", "release_20261123_090000", "tiles/b")


def test_current_release_cached_for_ttl():
    clock, lookup = Clock(), Lookup(A, B)
    cur = CurrentRelease(lookup, ttl=30, clock=clock)
    assert cur.get() is A
    clock.t += 29
    assert cur.get() is A
    assert lookup.calls == 1
    clock.t += 2  # a switch shows within the TTL
    assert cur.get() is B
    assert lookup.calls == 2


def test_current_release_keeps_the_last_answer_on_error():
    clock, lookup = Clock(), Lookup(A, RuntimeError("db down"), B)
    cur = CurrentRelease(lookup, ttl=30, clock=clock)
    assert cur.get() is A
    clock.t += 31
    assert cur.get() is A  # the re-read failed
    assert cur.get() is A  # and isn't retried until the TTL is up
    assert lookup.calls == 2
    clock.t += 31
    assert cur.get() is B


def test_current_release_first_error_raises():
    cur = CurrentRelease(Lookup(ReleaseMissing("gone")), clock=Clock())
    with pytest.raises(ReleaseMissing):
        cur.get()


def test_live_release():
    assert LIVE.id is None and LIVE.schema is None and LIVE.tiles_key is None


# ------------------------------------------------------------------- tiles


def test_tilesets_per_release():
    made = []

    def factory():
        made.append(1)
        return object()

    ts = Tilesets(factory, "bucket", default_key="tiles/features.pmtiles")
    assert made == []  # no client until a read
    a = ts.for_key("tiles/a/features.pmtiles")
    assert isinstance(a, S3Tiles) and a.key == "tiles/a/features.pmtiles"
    assert ts.for_key("tiles/a/features.pmtiles") is a
    assert ts.for_key(None).key == "tiles/features.pmtiles"  # no release
    assert len(made) == 1


def test_tilesets_local_file_wins(tmp_path):
    ts = Tilesets(
        lambda: pytest.fail("no S3 with TILES_PATH"),
        "bucket",
        path=str(tmp_path / "t.pmtiles"),
    )
    assert isinstance(ts.for_key("tiles/a/features.pmtiles"), FileTiles)


# ------------------------------------------------------------ publish logic


def test_function_ddl():
    src = (
        "CREATE OR REPLACE FUNCTION rocktalk.map_unit_source_rank(src text)\n"
        " RETURNS integer\n LANGUAGE sql\n IMMUTABLE PARALLEL SAFE\nAS $function$ ... $function$\n"
    )
    out = pr.function_ddl(src, "rocktalk", "release_20261122_153000")
    assert out.startswith(
        "CREATE FUNCTION release_20261122_153000.map_unit_source_rank(src text)\n"
    )
    assert out.endswith("$function$\n")
    with pytest.raises(pr.PublishError):
        pr.function_ddl(src, "public", "release_20261122_153000")


class _SqlLog:
    """A connection that records SQL and answers to_regclass with ``tables``."""

    def __init__(self, tables):
        self.tables, self.sql = set(tables), []

    def execute(self, stmt, params=None):
        self.sql.append(str(stmt))
        value = (params or {}).get("t", "").split(".")[-1] in self.tables
        return type("R", (), {"scalar": lambda self: value, "rowcount": 7})()


def test_release_builds_its_search_table():
    """unit_search (#201), from the release's own units and groups."""
    conn = _SqlLog(["unit_group_member"])
    assert pr.build_unit_search(conn, "release_x") == {"unit_search": 7}
    sql = "\n".join(conn.sql)
    assert "CREATE TABLE release_x.unit_search AS" in sql
    assert "LEFT JOIN release_x.unit_group_member gm" in sql
    assert "USING gin (description_tsv)" in sql
    # A pipeline without groups: every row ungrouped.
    conn = _SqlLog([])
    pr.build_unit_search(conn, "release_x")
    sql = "\n".join(conn.sql)
    assert "unit_group_member gm" not in sql and "NULL::integer AS group_id" in sql


def _obj(etag, minutes=0, size=10):
    return pr.S3Object(f'"{etag}"', T0 + timedelta(minutes=minutes), size)


def test_plan_parquets_reuses_copies():
    d1, d2, d3 = (f"0000000{i}-0000-0000-0000-000000000000" for i in (1, 2, 3))
    src = {d: f"features/dataset_id={d}/part.parquet" for d in (d1, d2, d3)}
    listing = {
        src[d1]: _obj("aa"),
        src[d2]: _obj("bb"),
        published_parquet_key(d1, "aa"): _obj("aa"),  # an earlier release's copy
        published_parquet_key(d2, "b0"): _obj("b0"),  # an older version of d2
    }
    plan, missing = pr.plan_parquets(src, listing)
    assert missing == [d3]
    by_id = {p.dataset_id: (p, needed) for p, needed in plan}
    assert by_id[d1][1] is False and by_id[d1][0].copied is False
    assert by_id[d2][1] is True and by_id[d2][0].key == published_parquet_key(d2, "bb")
    assert by_id[d2][0].source_etag == '"bb"'


class CopyS3:
    def __init__(self, stale=()):
        self.stale = set(stale)
        self.calls = []

    def copy_object(self, **kw):
        self.calls.append(kw)
        if kw["CopySource"]["Key"] in self.stale:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "CopyObject")
        return {}


def test_copy_parquets_copies_exactly_the_listed_version():
    p1 = pr.Parquet(
        "d1", "features/dataset_id=d1/part.parquet", '"aa"', T0, 10, "k1", True
    )
    p2 = pr.Parquet(
        "d2", "features/dataset_id=d2/part.parquet", '"bb"', T0, 10, "k2", True
    )
    p3 = pr.Parquet(
        "d3", "features/dataset_id=d3/part.parquet", '"cc"', T0, 10, "k3", False
    )
    s3 = CopyS3(stale={p2.source_key})
    changed = pr.copy_parquets(
        s3, "b", [(p1, True), (p2, True), (p3, False)], workers=2
    )
    assert changed == ["d2"]  # re-ingested between listing and copy
    assert {c["Key"] for c in s3.calls} == {"k1", "k2"}  # k3 is reused, not copied
    c1 = next(c for c in s3.calls if c["Key"] == "k1")
    assert c1["CopySourceIfMatch"] == '"aa"'
    assert c1["CopySource"] == {"Bucket": "b", "Key": p1.source_key}


FP = {
    "status": "ingested",
    "s3_feature_key": "features/dataset_id=d1/part.parquet",
    "feature_count": 10,
    "unit_column": "MapUnit",
    "ingested_at": T0 - timedelta(days=1),
}


def _parquet(did, minutes):
    return pr.Parquet(
        did,
        f"features/dataset_id={did}/part.parquet",
        '"aa"',
        T0 + timedelta(minutes=minutes),
        10,
        "k",
        False,
    )


def test_changed_datasets_none():
    assert (
        pr.changed_datasets({"d1": FP}, {"d1": dict(FP)}, [_parquet("d1", -60)], T0)
        == {}
    )


def test_changed_datasets_row_changed():
    reingested = FP | {"ingested_at": T0 + timedelta(minutes=5), "feature_count": 12}
    out = pr.changed_datasets({"d1": FP, "d2": FP}, {"d1": reingested}, [], T0)
    assert set(out) == {"d1", "d2"}
    assert "feature_count 10 -> 12" in out["d1"] and "ingested_at" in out["d1"]
    assert out["d2"] == "dataset row deleted"


def test_changed_datasets_retagged():
    out = pr.changed_datasets({"d1": FP}, {"d1": FP | {"unit_column": None}}, [], T0)
    assert out["d1"] == "row changed: unit_column 'MapUnit' -> None"


def test_changed_datasets_parquet_after_snapshot():
    """A parquet written after the snapshot belongs to an ingest whose rows
    the release doesn't have, even if the rows haven't committed yet."""
    out = pr.changed_datasets({"d1": FP}, {"d1": dict(FP)}, [_parquet("d1", 3)], T0)
    assert "after the snapshot" in out["d1"]


def _release(rid, status="ready", current=False, retired=None, created=None):
    return {
        "id": rid,
        "status": status,
        "is_current": current,
        "retired_at": retired,
        "created_at": created or T0 - timedelta(days=3),
    }


def test_prune_plan():
    rows = [
        _release("20261101-000000"),
        _release("20261105-000000", current=True),  # rolled back to
        _release("20261110-000000", retired=T0 - timedelta(days=2)),
        _release(
            "20261115-000000", retired=T0 - timedelta(minutes=5)
        ),  # just switched away
        _release("20261116-000000", status="failed"),
        _release("20261117-000000", status="pruned"),
        _release(
            "20261118-000000", status="building", created=T0 - timedelta(days=2)
        ),  # died
    ]
    kept, dropped = pr.prune_plan(rows, keep=1, now=T0)
    assert [r["id"] for r in kept] == ["20261115-000000", "20261105-000000"]
    assert {r["id"] for r in dropped} == {
        "20261101-000000",
        "20261110-000000",
        "20261116-000000",
        "20261118-000000",
    }
    kept, _ = pr.prune_plan(rows, keep=0, now=T0 + timedelta(hours=2))
    assert [r["id"] for r in kept] == ["20261105-000000"]


def test_prune_plan_waits_for_a_running_publish():
    rows = [
        _release("20261105-000000", current=True),
        _release(
            "20261122-150000", status="building", created=T0 - timedelta(minutes=20)
        ),
    ]
    with pytest.raises(pr.PublishError, match="running"):
        pr.prune_plan(rows, keep=2, now=T0)


def test_static_files_sit_beside_their_archive():
    from api.releases import files_key

    k = tiles_key_for("20261122-153000")
    assert files_key(k, "datasets.json") == "tiles/20261122-153000/datasets.json"
    assert files_key(k, "units/d1.json") == "tiles/20261122-153000/units/d1.json"
    assert files_key("tiles/features.pmtiles", "vocab.json") == "tiles/vocab.json"


def test_tilesets_static_files(tmp_path):
    ts = Tilesets(lambda: object(), "bucket", default_key="tiles/features.pmtiles")
    assert (
        ts.static_file("tiles/a/features.pmtiles", "units/d1.json").key
        == "tiles/a/units/d1.json"
    )
    assert ts.static_file(None, "datasets.json").key == "tiles/datasets.json"
    local = Tilesets(
        lambda: pytest.fail("no S3 with TILES_PATH"),
        "bucket",
        path=str(tmp_path / "features.pmtiles"),
    )
    f = local.static_file("tiles/a/features.pmtiles", "vocab.json")
    assert f.path == tmp_path / "features.files" / "vocab.json"


class _CopyS3:
    def __init__(self, keys):
        self.keys, self.copies = set(keys), []

    def head_object(self, Bucket, Key):
        from botocore.exceptions import ClientError

        if Key not in self.keys:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {"ContentLength": 1}

    def get_paginator(self, name):
        keys = self.keys

        class P:
            def paginate(self, Bucket, Prefix):
                yield {
                    "Contents": [
                        {"Key": k, "ETag": '"e"', "LastModified": T0, "Size": 1}
                        for k in sorted(keys)
                        if k.startswith(Prefix)
                    ]
                }

        return P()

    def copy(self, src, bucket, key, ExtraArgs=None):
        self.copies.append(
            (src["Key"], key, (ExtraArgs or {}).get("ContentType", "as is"))
        )


def test_copy_tiles_brings_the_static_files(caplog):
    s3 = _CopyS3(
        {
            "tiles/a/features.pmtiles",
            "tiles/a/datasets.json",
            "tiles/a/vocab.json",
            "tiles/a/units/d1.json",
            "tiles/a/units/d2.json",
            "tiles/ab/units/x.json",
        }
    )
    pr.copy_tiles(s3, "b", "tiles/a/features.pmtiles", "tiles/b/features.pmtiles")
    assert s3.copies == [
        (
            "tiles/a/features.pmtiles",
            "tiles/b/features.pmtiles",
            "application/vnd.pmtiles",
        ),
        # gzipped JSON: copied with its headers as they are
        ("tiles/a/datasets.json", "tiles/b/datasets.json", "as is"),
        ("tiles/a/vocab.json", "tiles/b/vocab.json", "as is"),
        ("tiles/a/units/d1.json", "tiles/b/units/d1.json", "as is"),
        ("tiles/a/units/d2.json", "tiles/b/units/d2.json", "as is"),
    ]
    old = _CopyS3({"tiles/a/features.pmtiles"})  # built before the static files
    pr.copy_tiles(old, "b", "tiles/a/features.pmtiles", "tiles/b/features.pmtiles")
    assert len(old.copies) == 1 and "older than them" in caplog.text


def test_build_tiles_passes_places(monkeypatch, tmp_path):
    import argparse

    cmds = []

    class Done:
        returncode = 0

    monkeypatch.setattr(pr.subprocess, "run", lambda cmd: cmds.append(cmd) or Done())
    args = argparse.Namespace(jobs=None, allow_failures=False, places=None)
    pr.build_tiles("release_x", "tiles/x/features.pmtiles", tmp_path, args)
    args.places = tmp_path / "places.json"
    pr.build_tiles("release_x", "tiles/x/features.pmtiles", tmp_path, args)
    assert "--places" not in cmds[0]
    assert cmds[1][-2:] == ["--places", str(tmp_path / "places.json")]


def test_put_places_sits_beside_the_archive(tmp_path):
    import gzip

    puts = []

    class S3:
        def put_object(self, **kw):
            puts.append(kw)

    places = tmp_path / "p.json"
    places.write_text('{"states": []}')
    key = pr.put_places(S3(), "b", places, "tiles/x/features.pmtiles")
    assert key == "tiles/x/places.json" == puts[0]["Key"]
    assert gzip.decompress(puts[0]["Body"]) == b'{"states": []}'
    assert puts[0]["ContentEncoding"] == "gzip"
    assert puts[0]["ContentType"] == "application/json"


def test_check_places(tmp_path):
    pr.check_places(None)
    good = tmp_path / "places.json"
    good.write_text("{}")
    pr.check_places(good)
    with pytest.raises(SystemExit, match="can't read"):
        pr.check_places(tmp_path / "missing.json")
    good.write_text("not json")
    with pytest.raises(SystemExit, match="isn't JSON"):
        pr.check_places(good)
