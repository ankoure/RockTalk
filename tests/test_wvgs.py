"""West Virginia GES: match NGMDB records to WVGES's table of published GIS
datasets and give each a status.

tests/fixtures/wvgs/publication_information.json is a saved response from
ims.wvgs.wvnet.edu/server/rest/services/Statemap/Published_Geologic_Datasets/
MapServer/2/query?where=1=1&outFields=*&f=json (2026-12-14): 88 rows, 84
published and 4 in progress. The series and titles below are those of NGMDB
records that link the WVGES catalog page.
"""

import json
from pathlib import Path

import pytest

from fakes import use_session
from rocktalk.resolvers import wvgs
from rocktalk.resolvers.catalog import SeedRecord
from rocktalk.resolvers.wvgs import (
    DATASETS_URL,
    WvgsCatalogResolver,
    WvgsTableUnavailable,
    match_seed,
    parse_datasets,
    publication_keys,
    seed_publication_key,
)
from rocktalk.triage import STATUSES

FIXTURE = Path(__file__).parent / "fixtures" / "wvgs" / "publication_information.json"
FAQS = "https://www.wvgs.wvnet.edu/wvges2/publications/pubcat_faqs.aspx"


def payload():
    return json.loads(FIXTURE.read_text())


@pytest.fixture(scope="module")
def datasets():
    return parse_datasets(payload())


def seed(series, title="", year=None, page="s1"):
    return SeedRecord(page, title, series, year)


# --- the table ----------------------------------------------------------


def test_parses_published_rows_and_drops_pending(datasets):
    assert len(datasets) == 84
    assert all(d.file_name.lower() != "pending" for d in datasets)
    edray = next(d for d in datasets if d.publication_id == "OF-1802")
    assert edray.keys == ("OF-1802",)
    assert edray.area_name == "Edray"
    assert edray.file_name == "OF_1802_Edray_GeMS_Lvl3.zip"


def test_rows_with_two_ids_carry_both(datasets):
    by_id = {d.publication_id: d for d in datasets}
    assert by_id["MAP-X10(GM-1)"].keys == ("MAP-X10", "GM-1")
    assert by_id["MAP-WV38&39"].keys == ("MAP-WV38", "MAP-WV39")


def test_id_outside_the_series_is_kept_as_written(datasets):
    elkins = next(d for d in datasets if d.publication_id == "EM_Elkins_100K")
    assert elkins.keys == ("EM_ELKINS_100K",)


def test_letter_range_comes_from_the_file_name(datasets):
    by_id = {d.publication_id: d for d in datasets}
    assert by_id["OF-801"].letter_range == ("A", "G")
    assert by_id["OF-8504"].letter_range is None
    assert by_id["OF-1802"].letter_range is None


def test_arcgis_error_body_is_not_an_empty_table():
    with pytest.raises(WvgsTableUnavailable):
        parse_datasets({"error": {"code": 500, "message": "Error performing query"}})


# --- publication ids ----------------------------------------------------


@pytest.mark.parametrize(
    "series, key",
    [
        ("Geologic Quadrangle Maps of West Virginia OF-0402", "OF-0402"),
        ("Geologic Quadrangle Maps of West Virginia OF 0804", "OF-0804"),
        ("Geologic Quadrangle Maps of West Virginia OF0704", "OF-0704"),
        ("Open File Report OF8504O", "OF-8504O"),
        ("Open File Report OF801Q", "OF-801Q"),
        ("Geologic Quadrangle Maps of West Virginia OF-1503A", "OF-1503A"),
        ("Digital Data Series DDS-8A", "DDS-8A"),
        ("County Geologic Report CGR-24", "CGR-24"),
        ("Geologic Quadrangle Maps of West Virginia GM-1", "GM-1"),
        ("Map-WV 39", "MAP-WV39"),
        ("Map WV38", "MAP-WV38"),
        ("Geologic Quadrangle Maps of West Virginia MAP-WV42", "MAP-WV42"),
        ("Map 25A", "MAP-25A"),
        ("Volumes V-25", None),
        ("", None),
        (None, None),
    ],
)
def test_seed_publication_key(series, key):
    assert seed_publication_key(series) == key


def test_publication_keys_in_a_table_cell():
    assert publication_keys("MAP-X10(GM-1)") == ["MAP-X10", "GM-1"]
    assert publication_keys("MAP-WV38&39") == ["MAP-WV38", "MAP-WV39"]
    assert publication_keys("OF-0903") == ["OF-0903"]
    assert publication_keys("EM_Elkins_100K") == []


# --- matching -----------------------------------------------------------


@pytest.mark.parametrize(
    "series, title, publication_id, method",
    [
        (
            "Geologic Quadrangle Maps of West Virginia OF-1802",
            "Bedrock Geologic Map of the Edray 7.5' Quadrangle, West Virginia",
            "OF-1802",
            "publication_id",
        ),
        (
            "Geologic Quadrangle Maps of West Virginia OF 0804",
            "Preliminary Bedrock Geologic Map of the West Virginia Portion of the "
            "Hightown 7.5' Quadrangle",
            "OF-0804",
            "publication_id",
        ),
        (
            "Geologic Quadrangle Maps of West Virginia GM-1",
            "Geology of the Keyser Quadrangle, West Virginia-Maryland",
            "MAP-X10(GM-1)",
            "publication_id",
        ),
        (
            "Map-WV 39",
            "Surficial Geologic Map of the Moorefield 7.5' Quadrangle, West Virginia",
            "MAP-WV38&39",
            "publication_id",
        ),
        (
            "Digital Data Series DDS-8A",
            "Digital Compilation of the Geology of the West Virginia Portions of ...",
            "DDS-8A",
            "publication_id",
        ),
        # A sheet inside the compilation file's letter range.
        (
            "Open File Report OF801B",
            "Surficial Geology of the Little Hocking 7.5' Quadrangle, Wood County",
            "OF-801",
            "compilation_sheet",
        ),
        # A lettered sheet with a row of its own goes to that row.
        (
            "Open File Report OF801L",
            "Geologic Map of the Fairmont West 7.5' Quadrangle, Marion County",
            "OF-801L",
            "publication_id",
        ),
        # NGMDB drops the letter; the title names the row's whole area.
        (
            "Geologic Quadrangle Maps of West Virginia OF-9902",
            "Bedrock Geology of Canaan Valley, West Virginia",
            "OF-9902A",
            "publication_id_suffix",
        ),
    ],
)
def test_record_finds_its_dataset(datasets, series, title, publication_id, method):
    dataset, how, reason = match_seed(seed(series, title), datasets)
    assert reason is None
    assert dataset.publication_id == publication_id
    assert how == method


def test_sheet_outside_the_letter_range_has_no_dataset(datasets):
    # OF_801A_G_WoodCoArea covers sheets A-G; Q is the Wheeling quadrangle.
    dataset, _, reason = match_seed(
        seed("Open File Report OF801Q", "Geologic Map of the Wheeling 7.5' Quadrangle"),
        datasets,
    )
    assert dataset is None
    assert reason.startswith("no_files: ")
    assert "OF-801Q" in reason


def test_sheet_of_a_compilation_without_a_range_is_left_for_a_person(datasets):
    dataset, _, reason = match_seed(
        seed("Open File Report OF8504O", "Pomeroy Quadrangle"), datasets
    )
    assert dataset is None
    assert reason.partition(":")[0] not in STATUSES
    assert "OF-8504" in reason and "Mason County" in reason


def test_superseded_single_quad_does_not_take_the_two_quad_dataset(datasets):
    # OF-1503 (Alvon) was replaced by OF-1503A (Alvon and Rucker Gap).
    dataset, _, reason = match_seed(
        seed(
            "Open File Report OF-1503",
            "Bedrock geologic map of the Alvon 7.5' quadrangle, West Virginia",
        ),
        datasets,
    )
    assert dataset is None
    assert reason.partition(":")[0] not in STATUSES
    assert "OF-1503A" in reason


def test_publication_without_a_dataset_is_no_files(datasets):
    dataset, _, reason = match_seed(
        seed(
            "Geologic Quadrangle Maps of West Virginia OF-9504",
            "Geology of the Stotlers Crossroads Quadrangle, Berkeley and Morgan "
            "Counties, West Virginia",
        ),
        datasets,
    )
    assert dataset is None
    assert reason == (
        "no_files: WVGES's table of published GIS datasets has no row for OF-9504"
    )


def test_series_without_an_id_is_left_for_a_person(datasets):
    dataset, _, reason = match_seed(
        seed("Volumes V-25", "The Atlas of Major Appalachian Gas Plays"), datasets
    )
    assert dataset is None
    assert reason == "series 'Volumes V-25' has no WVGES publication id"


def test_two_rows_with_one_id_are_ambiguous(datasets):
    twice = datasets + [d for d in datasets if d.publication_id == "OF-1802"]
    dataset, _, reason = match_seed(
        seed("Geologic Quadrangle Maps of West Virginia OF-1802"), twice
    )
    assert dataset is None
    assert reason.startswith("ambiguous: 2 ")


# --- the resolver -------------------------------------------------------


@pytest.mark.parametrize(
    "url, ok",
    [
        (FAQS, True),
        ("https://www.wvgs.wvnet.edu/publications/PubCat_FAQs", True),
        ("https://www.wvgs.wvnet.edu/", True),
        ("https://www.wvgs.wvnet.edu", True),
        ("https://www.wvgs.wvnet.edu/publications/PubCat_Details?PubCatID=OF-1", False),
        ("https://www.wvgs.wvnet.edu/www/statemap/statemap.htm", False),
        ("https://www.wvgs.wvnet.edu/www/maps/geomap.htm", False),
        ("https://downloads.wvgs.wvnet.edu/pubcat/docs/PriceListFinal.pdf", False),
        (
            "https://experience.arcgis.com/experience/9cbdcc9d316d462cbc6c8c6714c8570d",
            False,
        ),
    ],
)
def test_matches_only_the_shared_pages(url, ok):
    assert WvgsCatalogResolver().matches(url) is ok


def test_no_record_gets_a_file_and_each_gets_a_status(datasets):
    seeds = [
        seed("Geologic Quadrangle Maps of West Virginia OF-1802", "Edray", page="a"),
        seed("Geologic Quadrangle Maps of West Virginia OF-9504", "Stotlers", page="b"),
        seed("Volumes V-25", "Atlas", page="c"),
    ]
    result = WvgsCatalogResolver().match_datasets(datasets, seeds)

    assert result.candidates == []
    assert [m.seed_page_id for m in result.matches] == ["a", "b", "c"]
    assert all(m.status == "unmatched" for m in result.matches)
    gated, none, bare = (m.reason for m in result.matches)
    assert gated.startswith("login_required: ")
    assert "OF_1802_Edray_GeMS_Lvl3.zip" in gated
    assert wvgs.REQUEST_FORM_URL in gated
    assert none.startswith("no_files: ")
    assert bare.partition(":")[0] not in STATUSES


def test_one_request_serves_every_page_of_a_run(monkeypatch):
    fake = use_session(monkeypatch, {DATASETS_URL: payload()})
    resolver = WvgsCatalogResolver()

    first = resolver.resolve_catalog(
        FAQS, [seed("Geologic Quadrangle Maps of West Virginia OF-1802")]
    )
    second = resolver.resolve_catalog(
        "https://www.wvgs.wvnet.edu/", [seed("Map-WV 40", "Palo Alto")]
    )

    assert first.matches[0].reason.startswith("login_required: ")
    assert "MAP_WV40_PaloAlto.gdb.zip" in second.matches[0].reason
    assert [(method, url) for method, url, _ in fake.calls] == [("GET", DATASETS_URL)]
    assert fake.calls[0][2]["params"] == {"where": "1=1", "outFields": "*", "f": "json"}
