"""The hand-edited CSVs of links/: a file saved by a spreadsheet, with a
byte-order mark, loads (csvio.read_rows, or utf-8-sig), and index.csv is
written as UTF-8 (csvio.write_rows)."""

from types import SimpleNamespace

import pytest

from links import add_curated_links, hand_download_folders, triage_status

BOM = "﻿"
HEADER = "ngmdb_id,url,anchor_text,evidence\n"


def _curated(tmp_path, text, name="a.csv"):
    (tmp_path / name).write_text(text, encoding="utf-8")
    return list(add_curated_links.load_rows(tmp_path))


def test_curated_links_load_with_a_byte_order_mark(tmp_path):
    body = HEADER + "101,https://example.org/a.zip, GIS data ,publisher's page\n"
    want = [
        {
            "source": "a.csv",
            "ngmdb_id": 101,
            "url": "https://example.org/a.zip",
            "anchor_text": "GIS data",
        }
    ]
    assert _curated(tmp_path, body) == want
    assert _curated(tmp_path, BOM + body) == want  # it was refused: "header must be"


def test_curated_links_header_is_still_checked(tmp_path):
    with pytest.raises(ValueError, match="a.csv: header must be ngmdb_id,url"):
        _curated(tmp_path, BOM + "ngmdb_id,url,evidence\n101,https://example.org,x\n")
    with pytest.raises(ValueError, match="a.csv: header must be"):
        _curated(tmp_path, "")


def test_curated_links_header_and_no_rows_is_nothing_to_do(tmp_path):
    assert _curated(tmp_path, BOM + HEADER) == []


def test_curated_links_line_numbers_in_errors(tmp_path):
    body = (
        BOM + HEADER + "101,https://example.org,a,seen\n102,ftp://example.org,a,seen\n"
    )
    with pytest.raises(ValueError, match=r"a.csv:3: bad url 'ftp://example.org'"):
        _curated(tmp_path, body)


def test_curated_links_names_pick_files(tmp_path):
    (tmp_path / "a.csv").write_text(HEADER + "101,https://example.org/a,a,seen\n")
    (tmp_path / "b.csv").write_text(HEADER + "102,https://example.org/b,b,seen\n")
    pick = add_curated_links.load_rows
    assert [r["ngmdb_id"] for r in pick(tmp_path)] == [101, 102]
    assert [r["ngmdb_id"] for r in pick(tmp_path, ["b.csv"])] == [102]
    with pytest.raises(ValueError, match="no such curated link file: c.csv"):
        list(pick(tmp_path, ["b.csv", "c.csv"]))


class _Conn:
    def __init__(self, known):
        self.known, self.params = known, []

    def execute(self, sql, params=None):
        if params is None:
            return [(i,) for i in self.known]
        self.params.append(params)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _load_manual(monkeypatch, path, known=(101, 102)):
    conn = _Conn(known)
    engine = SimpleNamespace(begin=lambda: conn)
    monkeypatch.setattr(triage_status.connect, "engine", lambda: engine)
    triage_status.cmd_load_manual(SimpleNamespace(csv=str(path)))
    return conn.params


MANUAL = (
    "ngmdb_id,status,reason,evidence_url\n"
    "101,blocked,robots.txt disallows,https://example.org/robots.txt\n"
    "102,no_link,nothing on the fact page,\n"
    "999,no_link,not a record of ours,\n"
)


@pytest.mark.parametrize("mark", ["", BOM])
def test_load_manual_reads_a_spreadsheets_csv(monkeypatch, tmp_path, mark):
    # With the mark, the first column was named "﻿ngmdb_id": a KeyError.
    path = tmp_path / "triage_manual.csv"
    path.write_text(mark + MANUAL, encoding="utf-8")
    assert _load_manual(monkeypatch, path) == [
        {
            "ngmdb_id": 101,
            "status": "blocked",
            "reason": "robots.txt disallows",
            "evidence_url": "https://example.org/robots.txt",
        },
        {
            "ngmdb_id": 102,
            "status": "no_link",
            "reason": "nothing on the fact page",
            "evidence_url": None,
        },
    ]  # 999 is not in ngmdb_item: skipped


def test_load_manual_refuses_an_unknown_status(monkeypatch, tmp_path):
    path = tmp_path / "triage_manual.csv"
    path.write_text(BOM + "ngmdb_id,status,reason\n101,gone,why\n", encoding="utf-8")
    with pytest.raises(SystemExit, match=r"unknown status in .*: \['gone'\]"):
        _load_manual(monkeypatch, path)


def test_hand_download_index_is_utf8(monkeypatch, tmp_path):
    record = {
        "ngmdb_id": 101,
        "publisher": "Bureau de Géologie",
        "title": "Carte géologique, 7½′ quadrangle",
        "status": "blocked",
        "reason": "robots.txt",
        "links": "https://example.org/a | https://example.org/b",
    }
    result = SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: [record]))

    class Conn:
        execute = staticmethod(lambda *a, **kw: result)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    engine = SimpleNamespace(connect=Conn)
    monkeypatch.setattr(hand_download_folders.connect, "engine", lambda: engine)
    monkeypatch.setattr(hand_download_folders, "DOWNLOADS", tmp_path / "downloads")
    monkeypatch.setattr(
        "sys.argv", ["hand_download_folders.py", "geo", "--ngmdb-id", "101"]
    )
    hand_download_folders.main()

    index = tmp_path / "downloads" / "geo" / "index.csv"
    text = index.read_bytes().decode("utf-8")
    header, row = text.splitlines()
    assert header == "ngmdb_id,publisher,title,status,reason,fact_page,links,folder"
    assert "Bureau de Géologie" in row and "7½′ quadrangle" in row
    [folder] = (tmp_path / "downloads" / "geo").rglob("101_*")
    assert folder.is_dir()
    assert row.endswith(str(folder.relative_to(tmp_path)))
