"""A deferred zip stored without its bulk (#19): UMN's C-51 atlas DVD is
8.4 GB, 15 GB of it sand-model grids in one geodatabase."""

from __future__ import annotations

import zipfile
from types import SimpleNamespace

import remote_zip
from ingest import download_worker as dw
from remote_zip import RemoteMember


def _m(path, size):
    return RemoteMember(path, size, size // 2, "gdb" if ".gdb/" in path else "other")


MEMBERS = [
    _m("dvd/spatial/surficial_geology.gdb/a00000001.gdbtable", 40),
    _m("dvd/spatial/surficial_geology.gdb/a00000001.gdbtablx", 10),
    _m("dvd/spatial/sandmodel_rasters.gdb/a00000001.gdbtable", 600),
    _m("dvd/spatial/sandmodel_rasters.gdb/a00000002.gdbtable", 600),
    _m("dvd/plate_pdfs/plate_3.pdf", 90),
    _m("dvd/readme.txt", 5),
]


def test_a_geodatabase_over_the_limit_is_left_out_whole():
    kept, left_out = remote_zip.without_bulk(MEMBERS, 1000)
    assert left_out == {"dvd/spatial/sandmodel_rasters.gdb": 1200}
    assert [m.path for m in kept] == [
        m.path for m in MEMBERS if "sandmodel" not in m.path
    ]


def test_each_file_of_a_big_geodatabase_can_be_under_the_limit():
    # 600 + 600: neither file is over 1000, the geodatabase is.
    kept, _ = remote_zip.without_bulk(MEMBERS, 1000)
    assert not any("sandmodel" in m.path for m in kept)


def test_nothing_over_the_limit_keeps_everything():
    kept, left_out = remote_zip.without_bulk(MEMBERS, 10_000)
    assert kept == MEMBERS and left_out == {}


def _zip(path, files):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path


def test_repack_keeps_names_and_bytes(tmp_path):
    src = _zip(
        tmp_path / "dvd.zip",
        {
            "dvd/spatial/surficial_geology.gdb/gdb": b"vector" * 100,
            "dvd/spatial/sandmodel_rasters.gdb/gdb": b"raster" * 100,
            "dvd/readme.txt": b"read me",
        },
    )
    keep = {"dvd/spatial/surficial_geology.gdb/gdb", "dvd/readme.txt"}
    with open(src, "rb") as f:  # any seekable file, as a RangeFile is
        assert remote_zip.repack_members(f, keep, tmp_path / "part.zip") == 2
    with zipfile.ZipFile(tmp_path / "part.zip") as zf:
        assert set(zf.namelist()) == keep
        assert zf.read("dvd/readme.txt") == b"read me"
        assert zf.read("dvd/spatial/surficial_geology.gdb/gdb") == b"vector" * 100


def test_partial_name():
    assert dw._partial_name("c51_dvd.zip") == "c51_dvd.partial.zip"
    assert dw._partial_name("content") == "content.partial.zip"


class _Engine:
    """engine.begin() as a context manager that records the SQL it is given."""

    def __init__(self):
        self.calls = []

    def begin(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params))


def _patch(monkeypatch, tmp_path, members, src):
    uploads = []
    monkeypatch.setattr(dw.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(dw, "session", lambda: None)
    monkeypatch.setattr(
        dw, "_disposition", lambda url: 'attachment; filename="c51_dvd.zip"'
    )
    monkeypatch.setattr(dw.remote_zip, "list_members", lambda url, sess: members)
    monkeypatch.setattr(dw.remote_zip, "RangeFile", lambda url, sess: open(src, "rb"))
    monkeypatch.setattr(
        dw, "_upload", lambda s3, bucket, key, path: uploads.append(key)
    )
    monkeypatch.setattr(dw.s3_cache, "put_file", lambda *a, **k: None)
    return uploads


ROW = SimpleNamespace(
    id="fr-1",
    url="https://conservancy.umn.edu/server/api/core/bitstreams/775d/content",
    source_page_id="page-1",
    file_type="zip",
)


def test_fetch_partial_stores_the_rest_and_says_what_was_left_out(
    monkeypatch, tmp_path
):
    src = _zip(tmp_path / "src.zip", {m.path: b"x" * m.size for m in MEMBERS})
    uploads = _patch(monkeypatch, tmp_path, MEMBERS, src)
    monkeypatch.setattr(dw, "PARTIAL_GROUP_BYTES", 1000)
    engine = _Engine()

    assert dw.fetch_partial(engine, None, "bucket", ROW) is True

    (key,) = uploads
    assert key.startswith("rocktalk/page-1/") and key.endswith("/c51_dvd.partial.zip")
    marked, noted = engine.calls
    assert "status = 'downloaded'" in marked[0] and marked[1]["storage_key"] == key
    note = noted[1]["note"]
    assert note.startswith(
        "partial: 4 of 6 members; left out dvd/spatial/sandmodel_rasters.gdb"
    )


def test_fetch_partial_leaves_a_zip_with_no_bulk_deferred(monkeypatch, tmp_path):
    src = _zip(tmp_path / "src.zip", {m.path: b"x" for m in MEMBERS})
    uploads = _patch(monkeypatch, tmp_path, MEMBERS, src)
    monkeypatch.setattr(dw, "PARTIAL_GROUP_BYTES", 10_000)
    engine = _Engine()
    assert dw.fetch_partial(engine, None, "bucket", ROW) is False
    assert uploads == [] and engine.calls == []


def test_fetch_partial_leaves_a_remainder_over_the_cap_deferred(monkeypatch, tmp_path):
    src = _zip(tmp_path / "src.zip", {m.path: b"x" for m in MEMBERS})
    uploads = _patch(monkeypatch, tmp_path, MEMBERS, src)
    monkeypatch.setattr(dw, "PARTIAL_GROUP_BYTES", 1000)
    monkeypatch.setattr(dw, "MAX_DOWNLOAD_BYTES", 50)  # the rest packs to 72
    engine = _Engine()
    assert dw.fetch_partial(engine, None, "bucket", ROW) is False
    assert uploads == [] and engine.calls == []
