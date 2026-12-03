"""Tests for the Indiana DNR aquifer-systems catalog matcher (issue #21).

Fixtures in tests/fixtures/indiana_dnr (2026-11-17):
- aquifer-systems-mapping-148000.html: the shared county catalog page
- ngmdb_records.json: the 90 NGMDB records published by Indiana DNR
  (id + title, from ngm_search_json.pl)
"""

import json
from pathlib import Path

import pytest

from rocktalk.resolvers.catalog import SeedRecord
from rocktalk.resolvers.indiana_dnr import (
    IndianaDnrCatalogResolver,
    county_from_title,
    county_from_url,
    county_key,
    match_record,
    parse_catalog,
)

FIXTURES = Path(__file__).parent / "fixtures" / "indiana_dnr"
BASE = "https://www.in.gov/dnr/water/ground-water-wells/assessment-maps-and-publications/aquifer-systems-mapping-148000/"


@pytest.fixture(scope="module")
def catalog():
    return parse_catalog((FIXTURES / "aquifer-systems-mapping-148000.html").read_text())


@pytest.fixture(scope="module")
def records():
    return json.loads((FIXTURES / "ngmdb_records.json").read_text())


@pytest.mark.parametrize(
    "url, ok",
    [
        (BASE, True),
        (BASE + "wabash-county/", True),
        (BASE.rstrip("/"), True),
        (
            "http://in.gov/dnr/water/ground-water-wells/assessment-maps-and-publications/aquifer-systems-mapping-1/",
            True,
        ),
        ("https://www.in.gov/dnr/water/ground-water-wells/", False),
        (
            "https://www.in.gov/dA/f49cfb8198/53_Adams_County_AQSYS_shapefiles.zip",
            False,
        ),
        (
            "https://example.com/dnr/water/ground-water-wells/assessment-maps-and-publications/aquifer-systems-mapping-148000/",
            False,
        ),
    ],
)
def test_matches(url, ok):
    assert IndianaDnrCatalogResolver().matches(url) is ok


def test_registered_as_catalog_resolver():
    from links import resolve_links

    assert any(
        isinstance(c, IndianaDnrCatalogResolver)
        for c in resolve_links.CATALOG_RESOLVERS
    )


@pytest.mark.parametrize(
    "name, key",
    [
        ("St. Joseph", "stjoseph"),
        ("St_Joseph", "stjoseph"),
        ("st-joseph-county", "stjoseph"),
        ("LaGrange", "lagrange"),
        ("De Kalb", "dekalb"),
        ("", None),
    ],
)
def test_county_key(name, key):
    assert county_key(name) == key


def test_county_from_title_and_url():
    assert county_from_title(
        "Unconsolidated aquifer systems of St. Joseph County, Indiana"
    ) == ("unconsolidated", "stjoseph")
    assert county_from_title(
        "Bedrock Aquifer Systems of\xa0Fulton County, Indiana"
    ) == ("bedrock", "fulton")
    assert county_from_title("Geologic map of somewhere") == (None, None)
    assert county_from_url(BASE + "wabash-county/") == "wabash"
    assert county_from_url(BASE) is None


def test_parse_catalog_lists_every_county(catalog):
    assert len(catalog) == 92
    for entry in catalog.values():
        for kind in ("unconsolidated", "bedrock"):
            assert [c.url.rsplit(".", 1)[-1] for c in entry.candidates(kind)] == [
                "zip",
                "pdf",
                "pdf",
            ], entry.key


def test_parse_catalog_adams(catalog):
    e = catalog["adams"]
    assert e.name == "Adams"
    assert [(c.url, c.file_type, c.resolver) for c in e.candidates()] == [
        (
            "https://www.in.gov/dA/f49cfb8198/53_Adams_County_AQSYS_shapefiles.zip",
            "zip",
            "indiana_dnr_aqsys",
        ),
        (
            "https://www.in.gov/dA/85d9a7b35a/53_Adams_County_UNC_AQSYS_map.pdf",
            "pdf",
            "indiana_dnr_aqsys",
        ),
        (
            "https://www.in.gov/dA/bd254b005a/53_Adams_County_UNC_AQSYS_text.pdf",
            "pdf",
            "indiana_dnr_aqsys",
        ),
    ]
    assert {c.catalog_key for c in e.candidates()} == {"adams:unconsolidated"}
    assert e.files["bedrock"]["map_pdf"].endswith("53_Adams_County_BED_AQSYS_map.pdf")


def test_parse_catalog_laporte_headings_without_strong(catalog):
    # LaPorte's headings are bare <p>, and its intro paragraph also reads
    # "Unconsolidated and Bedrock Aquifer Systems of LaPorte County".
    e = catalog["laporte"]
    assert e.files["unconsolidated"]["map_pdf"].endswith(
        "LaPorte_County_UNC_AQSYS_map.pdf"
    )
    assert e.files["bedrock"]["map_pdf"].endswith("LaPorte_County_BED_AQSYS_map.pdf")


def test_parse_catalog_legacy_static_zip_upgraded_to_https(catalog):
    assert catalog["brown"].files["unconsolidated"]["shapefiles"] == (
        "https://www.in.gov/dnr/static/water/aquifer/brown_shapefiles.zip"
    )
    assert (
        catalog["brown"]
        .files["unconsolidated"]["map_pdf"]
        .endswith("brown_unconsolidated.pdf")
    )


def test_all_ngmdb_records_match(catalog, records):
    assert len(records) == 90
    urls = []
    for r in records:
        m = match_record(r["title"], [BASE], catalog)
        assert m.status == "matched", (r, m.reason)
        assert (m.kind, m.method, m.reason) == ("unconsolidated", "title", None)
        urls += [c.url for c in m.entry.candidates(m.kind)]
    # 3 files per record; FileReference.url is unique, so no two records may share one.
    assert len(urls) == len(set(urls)) == 270


def test_match_per_county_url_and_disagreement(catalog):
    title = "Unconsolidated aquifer systems of Wabash County, Indiana"
    m = match_record(title, [BASE + "wabash-county/"], catalog)
    assert (m.status, m.entry.key, m.reason) == ("matched", "wabash", None)

    m = match_record(title, [BASE + "tipton-county/"], catalog)
    assert m.entry.key == "wabash"
    assert "disagrees" in m.reason

    m = match_record(None, [BASE + "st-joseph-county/"], catalog)
    assert (m.status, m.entry.key, m.method) == ("matched", "stjoseph", "url_slug")


def test_unmatched_has_reason(catalog):
    m = match_record(
        "Unconsolidated aquifer systems of Atlantis County, Indiana", [BASE], catalog
    )
    assert m.status == "unmatched" and "atlantis" in m.reason
    m = match_record("Some other map", [BASE], catalog)
    assert m.status == "unmatched" and "no county" in m.reason


def test_resolve_catalog_matches_each_seed(catalog):
    calls = []

    def fetch():
        calls.append(1)
        return catalog

    resolver = IndianaDnrCatalogResolver(fetch=fetch)
    seeds = [
        SeedRecord(
            "a", "Unconsolidated aquifer systems of Adams County, Indiana", None, None
        ),
        SeedRecord(
            "a2", "Unconsolidated Aquifer Systems of Adams County, Indiana", None, None
        ),
        SeedRecord(
            "b", "Unconsolidated aquifer systems of Nowhere County, Indiana", None, None
        ),
    ]
    out = resolver.resolve_catalog(BASE, seeds)
    assert [
        (m.seed_page_id, m.status, m.catalog_key, m.method) for m in out.matches
    ] == [
        ("a", "matched", "adams:unconsolidated", "title"),
        ("a2", "matched", "adams:unconsolidated", "title"),
        ("b", "unmatched", None, None),
    ]
    assert "nowhere" in out.matches[2].reason
    # Two seeds on one county: its 3 files are emitted once.
    assert len(out.candidates) == 3
    assert {c.catalog_key for c in out.candidates} == {"adams:unconsolidated"}

    # A dead per-county page with an untitled record falls back to the slug,
    # and the catalog is fetched only once per run.
    out = resolver.resolve_catalog(
        BASE + "wabash-county/", [SeedRecord("c", None, None, None)]
    )
    assert [(m.catalog_key, m.method) for m in out.matches] == [
        ("wabash:unconsolidated", "url_slug")
    ]
    assert len(calls) == 1
