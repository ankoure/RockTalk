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
    ],
)
def test_pick_basename(url, disposition, expected):
    assert _pick_basename(url, disposition=disposition) == expected
