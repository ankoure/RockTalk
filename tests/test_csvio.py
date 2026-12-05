"""csvio: the CSVs people review in a spreadsheet."""

import csvio


def test_write_rows_makes_the_folder_and_leaves_out_extra_keys(tmp_path):
    path = tmp_path / "review" / "new" / "pairs.csv"
    rows = ({"a": i, "b": None, "extra": "x"} for i in range(2))  # any iterable
    csvio.write_rows(path, rows, ["a", "b", "c"])
    assert path.read_text(encoding="utf-8") == "a,b,c\n0,,\n1,,\n"


def test_write_rows_without_columns_takes_every_key_in_first_seen_order(tmp_path):
    path = tmp_path / "scored.csv"
    csvio.write_rows(path, [{"id": 1, "x": "é"}, {"id": 2, "y": "b"}])
    assert csvio.read_rows(path) == [
        {"id": "1", "x": "é", "y": ""},
        {"id": "2", "x": "", "y": "b"},
    ]


def test_read_rows_reads_a_file_a_spreadsheet_saved(tmp_path):
    # Excel's "CSV UTF-8": a byte-order mark, then CRLF lines.
    path = tmp_path / "reviewed.csv"
    path.write_bytes(
        b'\xef\xbb\xbfdataset_id,note\r\nd1,"two\r\nlines"\r\nd2,caf\xc3\xa9\r\n'
    )
    assert csvio.read_rows(path) == [
        {"dataset_id": "d1", "note": "two\r\nlines"},
        {"dataset_id": "d2", "note": "café"},
    ]
