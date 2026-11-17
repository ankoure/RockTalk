import pytest

from download_worker import _pick_basename


@pytest.mark.parametrize(
    "url, disposition, expected",
    [
        ("https://ngmdb.usgs.gov/docs/gems/data.zip", None, "data.zip"),
        # URL basename has an extension: keep it even if the header disagrees.
        ("https://ngmdb.usgs.gov/docs/gems/data.zip", 'attachment; filename="other.zip"', "data.zip"),
        # irma.nps.gov really does misspell "attachment".
        (
            "https://irma.nps.gov/DataStore/DownloadFile/673468",
            'atttachment; filename="flfo_geology_gdb.zip"',
            "flfo_geology_gdb.zip",
        ),
        ("https://x/DownloadFile/1", "attachment; filename*=UTF-8''a%20b.pdf", "a b.pdf"),
        ("https://x/DownloadFile/1", 'attachment; filename="../../etc/passwd"', "passwd"),
        ("https://x/DownloadFile/1", None, "1"),
        ("https://x/", None, "download.bin"),
        # Box serves every shared file from index.php; use the real name.
        (
            "https://lsu.app.box.com/index.php?rm=box_download_shared_file&shared_name=x&file_id=f_1",
            "attachment;filename=\"3109237_ball_surface_geology.zip\";filename*=UTF-8''3109237_ball_surface_geology.zip",
            "3109237_ball_surface_geology.zip",
        ),
        ("https://x/index.php?a=1", None, "index.php"),
    ],
)
def test_pick_basename(url, disposition, expected):
    assert _pick_basename(url, disposition=disposition) == expected


class _FakeStream:
    def __init__(self, headers, chunks):
        self.headers = headers
        self.chunks = chunks

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        yield from self.chunks


def _patch_get(monkeypatch, headers, chunks):
    import download_worker

    class _Session:
        def get(self, *a, **k):
            return _FakeStream(headers, chunks)

    monkeypatch.setattr(download_worker, "session", lambda: _Session())


def test_stream_rejects_declared_size_over_cap(monkeypatch, tmp_path):
    import download_worker

    monkeypatch.setattr(download_worker.tempfile, "tempdir", str(tmp_path))
    _patch_get(monkeypatch, {"Content-Length": str(10_700_000_000)}, [b"x"])
    with pytest.raises(download_worker.TooLarge) as e:
        download_worker._stream_to_temp("https://x/USGS_DR-1210_full-db_V2.zip", max_bytes=100)
    assert e.value.exact and e.value.size == 10_700_000_000
    assert list(tmp_path.iterdir()) == []  # temp file removed


def test_stream_cuts_off_undeclared_size_at_cap(monkeypatch, tmp_path):
    import download_worker

    monkeypatch.setattr(download_worker.tempfile, "tempdir", str(tmp_path))
    _patch_get(monkeypatch, {}, [b"x" * 60, b"x" * 60])
    with pytest.raises(download_worker.TooLarge) as e:
        download_worker._stream_to_temp("https://x/big.zip", max_bytes=100)
    assert not e.value.exact
    assert list(tmp_path.iterdir()) == []


def test_stream_under_cap_ok(monkeypatch):
    import os

    import download_worker

    # Gzip transfer: Content-Length is the encoded size, so it's ignored.
    _patch_get(monkeypatch, {"Content-Length": "999", "Content-Encoding": "gzip"}, [b"abc"])
    path, checksum, size, _ = download_worker._stream_to_temp("https://x/a.zip", max_bytes=100)
    os.unlink(path)
    assert size == 3
