"""Tests for the Nebraska CSD STATEMAP resolver and record linker (#29).

Fixtures in tests/fixtures/nebraska (fetched 2026-11-17):
- statemap_quads.json: StatemapQuads catalog rows that list a product.
- ngmdb_records.json: the 57 Nebraska NGMDB records with their fact-page links.
HEAD responses are faked from file lists probed on the same day.
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from fakes import FakeResponse
from rocktalk.resolvers import doi, http, nebraska_csd
from rocktalk.resolvers.nebraska_csd import (
    CLEANED_TREE,
    NebraskaCsdNotFound,
    NebraskaCsdResolver,
    build_index,
    match_record,
    parse_url,
    quad_phrase,
)
from rocktalk.triage import classify_exception

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rocktalk"))
from links.link_nebraska_csd import plan_link  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "nebraska"
ROWS = json.loads((FIXTURES / "statemap_quads.json").read_text())["rows"]
RECORDS = json.loads((FIXTURES / "ngmdb_records.json").read_text())["records"]
OLD_TREE = "http://snr.unl.edu/csd-esic/download/geologysoils/digitalgeologicmaps/"


@pytest.fixture(scope="module")
def index():
    return build_index(ROWS)


def fake_site(monkeypatch, live, html_200=()):
    """Serve HEAD 200 for `live` paths (relative to the cleaned tree)."""
    calls = []

    def head(url, allow_redirects=True, timeout=None):
        calls.append(url)
        rel = url.removeprefix(CLEANED_TREE)
        if rel in live:
            return FakeResponse(url, content_type="application/octet-stream")
        if rel in html_200:
            return FakeResponse(url, content_type="text/html")
        return FakeResponse(url, status_code=404, content_type="text/html")

    monkeypatch.setattr(http, "_session", SimpleNamespace(head=head))
    return calls


def urls(candidates):
    return [c.url.removeprefix(CLEANED_TREE) for c in candidates]


# --- URL parsing ---------------------------------------------------------


@pytest.mark.parametrize(
    "url, expected",
    [
        (
            OLD_TREE + "Coleridge_Files/Coleridge_Quad.pdf",
            ("Coleridge", "Coleridge_Quad.pdf"),
        ),
        (OLD_TREE + "Wynot_files/Wynot_Quad.pdf", ("Wynot", "Wynot_Quad.pdf")),
        (CLEANED_TREE + "Roca/Roc_Quad.jpg", ("Roca", "Roc_Quad.jpg")),
        (CLEANED_TREE + "Ashland_East_Stk/", ("Ashland_East_Stk", "")),
        (
            "https://www.snr.unl.edu/csd-esic/download/geologysoils/DigitalGeologicMapsCleaned/Mead/Mead_Quad.pdf",
            ("Mead", "Mead_Quad.pdf"),
        ),
    ],
)
def test_parse_url(url, expected):
    assert parse_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "http://snr.unl.edu/data/geologysoils/STATEMAP/quadsearch.aspx",
        "http://snr.unl.edu/data/geologysoils/STATEMAP/index.aspx",
        "https://digitalcommons.unl.edu/cgi/viewcontent.cgi?article=1306&context=natrespapers",
        "https://example.org/csd-esic/download/geologysoils/digitalgeologicmapscleaned/Mead/Mead_Quad.pdf",
        CLEANED_TREE,
    ],
)
def test_does_not_match(url):
    assert not NebraskaCsdResolver(catalog_rows=ROWS).matches(url)


# --- Catalog index -------------------------------------------------------


def test_index_names_folder_after_matching_row(index):
    # The Whiteclay SW row's MapUnits points into Whiteclay_SE/.
    assert index["whiteclay_se"].quadname == "Whiteclay SE"
    assert index["whiteclay_sw"].quadname == "Whiteclay SW"


def test_index_stack_folders(index):
    assert index["arlington_stk"].stack
    assert not index["arlington"].stack
    assert [f for f, _ in index["arlington_stk"].products] == [
        "Stack_Quad",
        "Stack_Sha",
        "Stack_Unit",
    ]


# --- Resolver --------------------------------------------------------------


def test_old_tree_pdf_expands_to_folder_products(monkeypatch):
    fake_site(
        monkeypatch,
        {
            "Coleridge/Coleridge_Shapefile.zip",
            "Coleridge/Coleridge_Quad.pdf",
        },
    )
    got = list(
        NebraskaCsdResolver(catalog_rows=ROWS).resolve(
            OLD_TREE + "Coleridge_Files/Coleridge_Quad.pdf"
        )
    )
    assert urls(got) == [
        "Coleridge/Coleridge_Quad.pdf",
        "Coleridge/Coleridge_Shapefile.zip",
    ]
    assert [c.file_type for c in got] == ["pdf", "zip"]
    assert {c.resolver for c in got} == {"nebraska_csd"}


def test_scan_quad_gets_shapefile_and_units(monkeypatch):
    fake_site(
        monkeypatch,
        {
            "Columbus_SW/Columbus_SW_Quad.jpg",
            "Columbus_SW/Columbus_SW_Shapefile.zip",
            "Columbus_SW/Columbus_SW_Geologic_Units.pdf",
        },
    )
    got = list(
        NebraskaCsdResolver(catalog_rows=ROWS).resolve(
            CLEANED_TREE + "Columbus_SW/Columbus_SW_Quad.jpg"
        )
    )
    assert urls(got) == [
        "Columbus_SW/Columbus_SW_Quad.jpg",
        "Columbus_SW/Columbus_SW_Shapefile.zip",
        "Columbus_SW/Columbus_SW_Geologic_Units.pdf",
    ]
    assert got[0].file_type == "jpg"


def test_repairs_wrong_quad_prefix(monkeypatch):
    # NGMDB and the catalog both say Roca/Roc_Quad.jpg (404).
    fake_site(
        monkeypatch,
        {
            "Roca/Roca_Quad.jpg",
            "Roca/Roca_Shapefile.zip",
            "Roca/Roca_Geologic_Units.pdf",
        },
    )
    got = urls(
        NebraskaCsdResolver(catalog_rows=ROWS).resolve(
            CLEANED_TREE + "Roca/Roc_Quad.jpg"
        )
    )
    assert got == [
        "Roca/Roca_Quad.jpg",
        "Roca/Roca_Shapefile.zip",
        "Roca/Roca_Geologic_Units.pdf",
    ]


def test_repairs_shapfile_spelling_only_when_needed(monkeypatch):
    fake_site(
        monkeypatch,
        {
            "Valley_Stk/Valley_Stk_Quad.jpg",
            "Valley_Stk/Valley_Stk_Shapefile.zip",  # catalog says Shapfile (404)
            "Valley_Stk/Valley_Stk_Geologic_Units.pdf",
            "Valley/Valley_Shapfile.zip",  # here the misspelling is the real name
        },
    )
    r = NebraskaCsdResolver(catalog_rows=ROWS)
    assert "Valley_Stk/Valley_Stk_Shapefile.zip" in urls(
        r.resolve(CLEANED_TREE + "Valley_Stk/Valley_Stk_Quad.jpg")
    )
    assert "Valley/Valley_Shapfile.zip" in urls(
        r.resolve(CLEANED_TREE + "Valley/Valley_Quad.jpg")
    )


def test_uncatalogued_folder_probes_conventional_names(monkeypatch):
    fake_site(
        monkeypatch,
        {
            "Ashland_East_Stk/Ashland_East_Stk_Quad.jpg",
            "Ashland_East_Stk/Ashland_East_Stk_Shapefile.zip",
            "Ashland_East_Stk/Ashland_East_Stk_Geologic_Units.pdf",
        },
    )
    got = urls(
        NebraskaCsdResolver(catalog_rows=ROWS).resolve(
            CLEANED_TREE + "Ashland_East_Stk/"
        )
    )
    assert got == [
        "Ashland_East_Stk/Ashland_East_Stk_Quad.jpg",
        "Ashland_East_Stk/Ashland_East_Stk_Shapefile.zip",
        "Ashland_East_Stk/Ashland_East_Stk_Geologic_Units.pdf",
    ]


def test_html_200_is_not_a_file(monkeypatch):
    fake_site(monkeypatch, {"Mead/Mead_Quad.pdf"}, html_200={"Mead/Mead_Units.pdf"})
    got = urls(NebraskaCsdResolver(catalog_rows=ROWS).resolve(CLEANED_TREE + "Mead/"))
    assert got == ["Mead/Mead_Quad.pdf"]


def test_dead_folder_raises_dead_link(monkeypatch):
    # Marty's NGMDB link: old tree, folder is Marty_SD now.
    fake_site(monkeypatch, set())
    url = OLD_TREE + "Marty_Files/Marty_Quad.pdf"
    with pytest.raises(NebraskaCsdNotFound, match="^dead_link: .*'Marty'") as exc:
        list(NebraskaCsdResolver(catalog_rows=ROWS).resolve(url))
    # The page is recorded as dead_link, not the catch-all 'unreachable'.
    outcome = classify_exception(exc.value, url)
    assert (outcome.status, outcome.evidence_url) == ("dead_link", url)
    assert outcome.reason == "no CSD file found in quad folder 'Marty'"


def test_catalog_fetched_once(monkeypatch):
    fetches = []
    monkeypatch.setattr(
        nebraska_csd, "fetch_catalog", lambda: fetches.append(1) or ROWS
    )
    fake_site(monkeypatch, {"Mead/Mead_Quad.pdf"})
    r = NebraskaCsdResolver()
    list(r.resolve(CLEANED_TREE + "Mead/"))
    list(r.resolve(CLEANED_TREE + "Mead/"))
    assert fetches == [1]


# --- Record matching / linker plan -----------------------------------------


@pytest.mark.parametrize(
    "title, phrase",
    [
        (
            "Surficial geology of the Hire Southwest 7.5’ Quadrangle, Nebraska",
            "hire sw",
        ),
        (
            "Surficial Geologic Map of the Hartington, Nebraska 7.5-Minute Quadrangle",
            "hartington",
        ),
        ("Surficial Geologic Map of the Verdel Quadrangle, Nebraska Portion", "verdel"),
        (
            "Surficial Geology and Geological Cross-Section of the North Platte West 7.5 Minute Quadrangle",
            "n platte w",
        ),
        ("Surficial Geology of the Ogallala Quadrangle", "ogallala"),
    ],
)
def test_quad_phrase(title, phrase):
    assert quad_phrase(title) == phrase


EXPECTED_ADDED = {
    # no link
    115956: "Hire_SW",
    115955: "Central_City_West",
    115954: "Belgrade_SE",
    82788: "Spoon_Butte",
    82791: "Clinton_SW",
    82794: "Hay_Springs_NE",
    82793: "Hay_Springs_SE",
    82790: "Rushville",
    82789: "Rushville_SE",
    82792: "Whiteclay_SE",
    82785: "Ashland_East_Stk",
    100738: "Crete_North",
    # dead STATEMAP search / index page
    114599: "Leshara",
    114209: "Springview",
    114601: "Meadville",
    114602: "Richland",
    114600: "Mead",
    114210: "Wilber",
    112739: "Fremont_West",
    # dead link into a renamed folder
    98754: "Marty_SD",
}


def test_every_quad_record_matches_a_catalog_folder(index):
    for rec in RECORDS:
        m = match_record(rec["title"], index)
        if rec["ngmdb_id"] == 108044:  # O'Neill 1x2 degree sheet: not a STATEMAP quad
            assert m.folder is None and m.method == "no_match"
        else:
            assert m.folder, (rec["ngmdb_id"], rec["title"], m)


def test_link_plan(index):
    added = {}
    for rec in RECORDS:
        target, _ = plan_link(rec["title"], rec["links"], index)
        if target:
            added[rec["ngmdb_id"]] = target
    assert added == {i: CLEANED_TREE + f + "/" for i, f in EXPECTED_ADDED.items()}


def test_stack_records_get_stack_folders(index):
    by_id = {r["ngmdb_id"]: r for r in RECORDS}
    assert match_record(by_id[82784]["title"], index).folder == "Arlington_Stk"
    assert match_record(by_id[82783]["title"], index).folder == "Arlington"
    m = match_record(by_id[82785]["title"], index)
    assert (m.folder, m.method) == ("Ashland_East_Stk", "stack_convention")


# --- DOI follow ------------------------------------------------------------


@pytest.mark.parametrize(
    "url, followed",
    [
        # USGS data release DOIs land on ScienceBase, so they are followed.
        ("https://doi.org/10.5066/P9B9F0GL", True),
        ("http://dx.doi.org/10.5066/P9B9F0GL", True),
        # USGS Pubs DOIs are claimed by UsgsPubsResolver and not followed.
        ("https://doi.org/10.3133/i819", False),
    ],
)
def test_doi_followed_unless_claimed(url, followed):
    from links import resolve_links

    assert doi.is_doi(url)
    assert resolve_links.claims_identifier(url) is not followed
