"""Florida Geological Survey catalog match and landing-page resolver (#25).

Offline: directory listings from publicfiles.dep.state.fl.us are saved in
tests/fixtures/fgs/, and ngmdb_records.json holds the 69 FGS records
(id, series, title, linked URL) from the NGMDB catalog.
"""

import json
from pathlib import Path

import pytest

from rocktalk.resolvers.fgs import (
    PUBLICFILES,
    FgsCatalog,
    FgsPageUnavailable,
    FgsResolver,
    SeriesId,
    companion_series,
    match_record,
    parse_listing,
    parse_series,
)

FIXTURES = Path(__file__).parent / "fixtures" / "fgs"

LISTINGS = {
    "OFMS/": "listing_ofms.html",
    "OFMS/lr/": "listing_ofms_lr.html",
    "MS/": "listing_ms.html",
    "MS/MS146_StateGeologicMap/": "listing_ms146_dir.html",
    "OFR/": "listing_ofr.html",
    "RI/": "listing_ri.html",
    "RI/RI123/": "listing_ri123_dir.html",
}


def _fetch(url):
    folder = url[len(PUBLICFILES):]
    if folder not in LISTINGS:
        raise AssertionError(f"unexpected listing fetch: {url}")
    return (FIXTURES / LISTINGS[folder]).read_text()


@pytest.fixture
def catalog():
    return FgsCatalog(fetch=_fetch)


@pytest.fixture(scope="module")
def records():
    return json.loads((FIXTURES / "ngmdb_records.json").read_text())


def _rel(urls):
    return [u[len(PUBLICFILES):] if u.startswith(PUBLICFILES) else u for u in urls]


@pytest.mark.parametrize("series,expected", [
    ("Open-File Map Series 58", SeriesId("OFMS", 58)),
    ("Open-File Map Series 3", SeriesId("OFMS", 3)),
    ("Open-File Map Series 66/02", SeriesId("OFMS", 66, 2)),
    ("Map Series 146", SeriesId("MS", 146)),
    ("Report of Investigations 123", SeriesId("RI", 123)),
    ("Open-File Report 80", SeriesId("OFR", 80)),
    ("Geologic Quadrangle 12", None),
    ("", None),
    (None, None),
])
def test_parse_series(series, expected):
    assert parse_series(series) == expected


def test_series_str():
    assert str(SeriesId("OFMS", 66, 1)) == "OFMS 66/01"
    assert str(SeriesId("MS", 146)) == "MS 146"


def test_companion_series():
    title = "Geologic map of the State of Florida (revised 2006) [See report at Open-File Report 80.]"
    assert companion_series(title) == SeriesId("OFR", 80)
    assert companion_series("Geologic map of Alachua County, Florida") is None


def test_parse_listing_skips_parent():
    url = PUBLICFILES + "RI/RI123/"
    entries = parse_listing(_fetch(url), url)
    assert [e.name for e in entries] == [
        "RI123.pdf", "RI123_Plate1.pdf", "RI123_Plate2.pdf", "RI123_Plate3.pdf",
    ]
    assert not any(e.is_dir for e in entries)
    assert entries[0].url == url + "RI123.pdf"


def test_parse_listing_marks_dirs():
    url = PUBLICFILES + "OFMS/"
    entries = {e.name: e for e in parse_listing(_fetch(url), url)}
    assert entries["lr"].is_dir
    assert not entries["OFMS58_DesotoCo.tif"].is_dir


def test_all_records_match(catalog, records):
    assert len(records) == 69
    unmatched = [r["ngmdb_id"] for r in records
                 if not match_record(catalog, r["ngmdb_id"], r["series"], r["title"]).urls]
    assert unmatched == []


def test_every_county_map_gets_its_scan(catalog, records):
    for r in records:
        sid = parse_series(r["series"])
        if sid.code != "OFMS":
            continue
        urls = _rel(match_record(catalog, r["ngmdb_id"], r["series"], r["title"]).urls)
        assert f"OFMS/lr/OFMS{sid.number:02d}.pdf" in urls, r


def test_single_digit_series_does_not_match_tens(catalog):
    # OFMS 3 is OFMS03.pdf, not OFMS30..OFMS39.
    urls = _rel(match_record(catalog, 27272, "Open-File Map Series 3", "Nassau County").urls)
    assert urls == ["OFMS/lr/OFMS03.pdf"]


def test_two_sheets_share_one_scan(catalog):
    a = match_record(catalog, 27389, "Open-File Map Series 66/01", "Monroe [northern part]")
    b = match_record(catalog, 27390, "Open-File Map Series 66/02", "Monroe [southern part]")
    assert _rel(a.urls) == _rel(b.urls) == ["OFMS/lr/OFMS66.pdf"]


def test_high_res_tif_is_included(catalog):
    urls = _rel(match_record(catalog, 27393, "Open-File Map Series 58", "DeSoto County").urls)
    assert urls == ["OFMS/OFMS58_DesotoCo.tif", "OFMS/lr/OFMS58.pdf"]


def test_state_map_gets_pdfs_gis_layer_and_report(catalog):
    title = "Geologic map of the State of Florida (revised 2006) [See report at Open-File Report 80.]"
    urls = _rel(match_record(catalog, 54101, "Map Series 146", title).urls)
    assert "MS/MS146.pdf" in urls
    assert "MS/MS146_StateGeologicMap/MS146.PDF" in urls
    assert "OFR/OFR80.pdf" in urls
    assert "https://ca.dep.state.fl.us/arcgis/rest/services/OpenData/FGS_PUBLIC/MapServer/6" in urls
    # Same folder, but another publication / not a document.
    assert not any("ofms49" in u.lower() or u.lower().endswith(".jpg") for u in urls)
    assert not any("state_geologic_map" in u for u in urls)


def test_report_folder(catalog):
    urls = _rel(match_record(catalog, 119383, "Report of Investigations 123", "Trail Ridge").urls)
    assert urls == [
        "RI/RI123/RI123.pdf", "RI/RI123/RI123_Plate1.pdf",
        "RI/RI123/RI123_Plate2.pdf", "RI/RI123/RI123_Plate3.pdf",
    ]


def test_unmatched_records_carry_a_reason(catalog):
    m = match_record(catalog, 1, "Geologic Quadrangle 12", "x")
    assert m.urls == [] and "unrecognised series" in m.reason
    m = match_record(catalog, 2, "Open-File Map Series 999", "x")
    assert m.urls == [] and "OFMS 999 not found" in m.reason


@pytest.mark.parametrize("url,matches", [
    ("https://floridadep.gov/user/login?destination=node/4192", True),
    ("https://floridadep.gov/fgs", True),
    ("https://doi.org/10.35256/RI123", True),
    ("https://doi.org/10.3133/sim3000", False),
    ("https://publicfiles.dep.state.fl.us/FGS/FGS_Publications/OFMS/lr/OFMS58.pdf", False),
    ("https://ca.dep.state.fl.us/arcgis/rest/services/OpenData/FGS_PUBLIC/MapServer/6", False),
])
def test_resolver_matches(url, matches):
    assert FgsResolver().matches(url) is matches


@pytest.mark.parametrize("url,reason", [
    ("https://floridadep.gov/user/login?destination=node/4192", "login wall"),
    ("https://floridadep.gov/fgs", "landing page"),
    ("https://doi.org/10.35256/RI123", "Qlik"),
])
def test_resolver_emits_nothing_and_says_why(url, reason):
    with pytest.raises(FgsPageUnavailable, match=reason):
        list(FgsResolver().resolve(url))


def test_resolver_chain_claims_fgs_pages_before_generic_html():
    pytest.importorskip("dotenv")
    from resolve_links import RESOLVERS

    def first(url):
        return next(r.name for r in RESOLVERS if r.matches(url))

    assert first("https://floridadep.gov/user/login?destination=node/4192") == "fgs"
    assert first("https://floridadep.gov/fgs") == "fgs"
    assert first("https://publicfiles.dep.state.fl.us/FGS/FGS_Publications/OFMS/lr/OFMS58.pdf") == "direct_file"
    assert first("https://ca.dep.state.fl.us/arcgis/rest/services/OpenData/FGS_PUBLIC/MapServer/6") == "arcgis_rest"
