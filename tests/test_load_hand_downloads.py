from pathlib import Path

import pytest

from ingest.load_hand_downloads import (
    FRAGMENT,
    HandFile,
    PlanError,
    folder_files,
    hand_file,
    plan_record,
    record_folders,
)

GEMS_URL = "https://ngmdb.usgs.gov/ngm-bin/gems_download.pl?id=1106&pid=107950"
GEMS_REASON = "blocked: NGMDB GeMS download sits behind a Cloudflare Turnstile form"


def _file(name, checksum="aa"):
    return HandFile(Path("/x") / name, checksum, 10)


def _row(id_, url, status="skipped", checksum=None, last_error=None):
    return {
        "id": id_,
        "url": url,
        "status": status,
        "checksum": checksum,
        "last_error": last_error,
    }


def _page(id_, url, rows=(), resolve_status="resolved"):
    return {"id": id_, "url": url, "resolve_status": resolve_status, "rows": list(rows)}


def _gems_pages():
    return [
        _page(
            "pub",
            "https://isgs.example/keyesport",
            [
                _row(
                    "r-pdf",
                    "https://isgs.example/keyesport-sg.pdf",
                    "downloaded",
                    "pdfsum",
                ),
            ],
        ),
        _page("gems", GEMS_URL, [_row("r-gems", GEMS_URL, last_error=GEMS_REASON)]),
    ]


def test_gems_zip_goes_into_the_blocked_row():
    (a,) = plan_record([_file("Keyesport_GeMS.zip")], _gems_pages())
    assert (a.kind, a.row_id, a.page_id, a.url) == (
        "update",
        "r-gems",
        "gems",
        GEMS_URL,
    )


def test_file_the_record_already_has_is_skipped():
    (a,) = plan_record([_file("keyesport-sg.pdf", "pdfsum")], _gems_pages())
    assert a.kind == "skip"


def test_two_data_files_become_new_rows_on_the_blocked_page():
    actions = plan_record([_file("a.zip", "1"), _file("b.zip", "2")], _gems_pages())
    assert [(a.kind, a.page_id) for a in actions] == [("insert", "gems")] * 2
    assert actions[0].url == GEMS_URL + FRAGMENT + "a.zip"


def test_a_pdf_never_takes_the_blocked_row():
    actions = plan_record(
        [_file("plate 1.pdf", "1"), _file("db.zip", "2")], _gems_pages()
    )
    by_name = {a.file.name: a for a in actions}
    assert by_name["db.zip"].row_id == "r-gems"
    assert by_name["plate 1.pdf"].kind == "insert"
    assert by_name["plate 1.pdf"].url == GEMS_URL + FRAGMENT + "plate%201.pdf"


def test_row_that_names_the_file_wins():
    pages = [
        _page(
            "cat",
            "https://cgs.example/rgm-5",
            [
                _row(
                    "r1",
                    "https://cgs.example/files/RGM_005_GIS.zip",
                    last_error="login_required: x",
                ),
                _row(
                    "r2",
                    "https://cgs.example/files/RGM_005_Pamphlet.zip",
                    last_error="login_required: x",
                ),
            ],
        ),
    ]
    actions = plan_record(
        [_file("rgm_005_gis.zip", "1"), _file("RGM_005_Pamphlet.zip", "2")], pages
    )
    assert [(a.kind, a.row_id) for a in actions] == [("update", "r1"), ("update", "r2")]


def test_wgnhs_record_with_no_rows_gets_new_rows_on_its_blocked_page():
    pages = [
        _page(
            "cat",
            "https://wgnhs.wisc.edu/catalog/publication/000316",
            resolve_status="blocked",
        )
    ]
    actions = plan_record(
        [_file("IC66-dataset01-v2.zip", "1"), _file("IC66.pdf", "2")], pages
    )
    assert {a.kind for a in actions} == {"insert"}
    assert {a.page_id for a in actions} == {"cat"}


def test_rerun_after_a_new_version_updates_the_hand_row():
    url = "https://wgnhs.wisc.edu/catalog/publication/000316" + FRAGMENT + "IC66.zip"
    pages = [
        _page(
            "cat",
            "https://wgnhs.wisc.edu/catalog/publication/000316",
            [
                _row("r1", url, "downloaded", "old"),
            ],
            resolve_status="blocked",
        ),
    ]
    (a,) = plan_record([_file("IC66.zip", "new")], pages)
    assert (a.kind, a.row_id) == ("update", "r1")


def test_ambiguous_page_needs_page_url():
    pages = [
        _page("a", "https://a.example/x", resolve_status="blocked"),
        _page("b", "https://b.example/y", resolve_status="blocked"),
    ]
    with pytest.raises(PlanError, match="--page-url"):
        plan_record([_file("d.zip")], pages)
    (a,) = plan_record([_file("d.zip")], pages, page_url="https://b.example/y")
    assert a.page_id == "b"
    with pytest.raises(PlanError, match="not one of"):
        plan_record([_file("d.zip")], pages, page_url="https://c.example/z")


def test_record_without_links_cannot_be_placed():
    with pytest.raises(PlanError, match="no links"):
        plan_record([_file("d.zip")], [])


def test_folders_and_files(tmp_path):
    rec = tmp_path / "some_survey" / "49369_juneau_county"
    rec.mkdir(parents=True)
    (tmp_path / "index.csv").write_text("x")
    (tmp_path / "some_survey" / "notes").mkdir()
    (rec / "IC66.zip").write_bytes(b"abc")
    (rec / "IC66.zip.crdownload").write_bytes(b"ab")
    (rec / ".DS_Store").write_bytes(b"x")
    (rec / "empty.zip").write_bytes(b"")
    (rec / "unzipped").mkdir()
    assert record_folders(tmp_path) == {49369: rec}
    assert record_folders(tmp_path, [1]) == {}
    assert [p.name for p in folder_files(rec)] == ["IC66.zip"]
    f = hand_file(rec / "IC66.zip")
    assert f.size == 3 and f.ext == "zip" and not f.is_document
    assert (
        f.checksum == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def test_one_record_in_two_folders_is_an_error(tmp_path):
    (tmp_path / "a" / "5_x").mkdir(parents=True)
    (tmp_path / "b" / "5_y").mkdir(parents=True)
    with pytest.raises(PlanError, match="two folders"):
        record_folders(tmp_path)


def test_two_blocked_pages_are_never_guessed_between():
    wgnhs = "https://wgnhs.wisc.edu/catalog/publication/000316"
    gems_url = "https://ngmdb.usgs.gov/ngm-bin/gems_download.pl?id=2664&pid=49369"
    pages = [
        _page("gems", gems_url, [_row("r-gems", gems_url, last_error=GEMS_REASON)]),
        _page("cat", wgnhs, resolve_status="blocked"),
    ]
    with pytest.raises(PlanError, match="--page-url"):
        plan_record([_file("IC66-dataset01-v2.zip")], pages)
    (a,) = plan_record([_file("IC66-dataset01-v2.zip")], pages, page_url=wgnhs)
    assert (a.kind, a.page_id) == ("insert", "cat")
    (a,) = plan_record([_file("Juneau_GeMS.zip")], pages, page_url=gems_url)
    assert (a.kind, a.row_id) == ("update", "r-gems")


def test_gems_id_in_the_file_name_picks_the_row_and_catches_a_wrong_folder():
    wgnhs = "https://wgnhs.wisc.edu/catalog/publication/000316"
    gems_url = "https://ngmdb.usgs.gov/ngm-bin/gems_download.pl?id=2664&pid=49369"
    pages = [
        _page("gems", gems_url, [_row("r-gems", gems_url, last_error=GEMS_REASON)]),
        _page("cat", wgnhs, resolve_status="blocked"),
    ]
    (a,) = plan_record([_file("WIGS_IC66_GeMS.2664.zip")], pages)
    assert (a.kind, a.row_id) == ("update", "r-gems")
    (a,) = plan_record([_file("WIGS_IC66_GeMS.2664 (1).zip")], pages)
    assert a.row_id == "r-gems"
    # Charlotte's database (1653) saved in Sulphur Rock's folder (2287).
    url = "https://ngmdb.usgs.gov/ngm-bin/gems_download.pl?id=2287&pid=113405"
    pages = [_page("gems", url, [_row("r", url, last_error=GEMS_REASON)])]
    with pytest.raises(PlanError, match="wrong folder"):
        plan_record([_file("ARGS_DGM-AR-00151_GeMS.1653.zip")], pages)


def test_files_left_after_the_gems_zip_go_to_the_other_blocked_page():
    wgnhs = "https://wgnhs.wisc.edu/catalog/publication/000311"
    gems_url = "https://ngmdb.usgs.gov/ngm-bin/gems_download.pl?id=3527&pid=49425"
    pages = [
        _page("gems", gems_url, [_row("r-gems", gems_url, last_error=GEMS_REASON)]),
        _page("cat", wgnhs, resolve_status="blocked"),
    ]
    actions = plan_record(
        [_file("WIGNHS_61_GeMS.3527.zip", "1"), _file("IC61.pdf", "2")], pages
    )
    by_name = {a.file.name: a for a in actions}
    assert by_name["WIGNHS_61_GeMS.3527.zip"].row_id == "r-gems"
    assert (by_name["IC61.pdf"].kind, by_name["IC61.pdf"].page_id) == ("insert", "cat")
