"""SCGS publications catalog: parse the shared page and match NGMDB records (issue #31).

The fixture is a saved copy of
https://www.dnr.sc.gov/geology/publications.html (2026-11-17).
SEEDS are the 34 NGMDB records (catalog search API) that link that page.
"""

from pathlib import Path

import pytest

from rocktalk.parsers.scgs import parse_publications_catalog, series_key
from rocktalk.resolvers.catalog import SeedRecord
from rocktalk.resolvers.scgs import (
    SCGSPublicationsCatalogResolver,
    match_seed,
    seed_series_key,
    title_quad,
)

BASE = "https://www.dnr.sc.gov/geology/publications.html"
FIXTURE = Path(__file__).parent / "fixtures" / "scgs_publications.html"

# (ngmdb_id, title, series, year, expected catalog product or None)
SEEDS = [
    (
        94282,
        "Geologic and geomorphic elements of the lower Congaree River floodplain, central South Carolina",
        "Map Series MS-27",
        2007,
        "MS-27",
    ),
    (
        43074,
        "Geologic Map of the Fripps Inlet Quadrangle, Beaufort County, South Carolina",
        "Open-File Report OFR-126",
        2000,
        "OFR-126",
    ),
    (
        77448,
        "Geologic map of the Fort Pulaski quadrangle, Beaufort and Jasper Counties, South Carolina",
        "Geologic Quadrangle Map GQM-5",
        2002,
        "GQM-5",
    ),
    (
        77445,
        "Geologic map of the Hilton Head quadrangle, Beaufort County, South Carolina",
        "Geologic Quadrangle Map GQM-2",
        2002,
        "GQM-2",
    ),
    (
        77444,
        "Geologic map of the Pritchardville quadrangle, Beaufort and Jasper Counties, South Carolina",
        "Geologic Quadrangle Map GQM-1",
        2002,
        "GQM-1",
    ),
    (
        77446,
        "Geologic map of the Savannah quadrangle, Jasper County, South Carolina",
        "Geologic Quadrangle Map GQM-3",
        2002,
        "GQM-3",
    ),
    (
        77447,
        "Geologic map of the Tybee Island North quadrangle, Beaufort County, South Carolina",
        "Geologic Quadrangle Map GQM-4",
        2002,
        "GQM-4",
    ),
    (
        77465,
        "Geologic map of the Beaufort quadrangle, Beaufort County, South Carolina",
        "Geologic Quadrangle Map GQM-22",
        2003,
        "GQM-22",
    ),
    (
        77462,
        "Geologic map of the Bennetts Point quadrangle, Charleston and Colleton Counties, South Carolina",
        "Geologic Quadrangle Map GQM-19",
        2003,
        "GQM-19",
    ),
    (
        77460,
        "Geologic map of the Dale quadrangle, Beaufort and Colleton Counties, south Carolina",
        "Geologic Quadrangle Map GQM-17",
        2003,
        "GQM-17",
    ),
    (
        77464,
        "Geologic map of the Edisto Beach quadrangle, Charleston and Colleton Counties, South Carolina",
        "Geologic Quadrangle Map GQM-21",
        2003,
        "GQM-21",
    ),
    (
        77463,
        "Geologic map of the Edisto Island quadrangle, Charleston and Colleton Counties, South Carolina",
        "Geologic Quadrangle Map GQM-20",
        2003,
        "GQM-20",
    ),
    (
        77467,
        "Geologic map of the Frogmore quadrangle, Beaufort County, South Carolina",
        "Geologic Quadrangle Map GQM-24",
        2003,
        "GQM-24",
    ),
    (
        77466,
        "Geologic map of the St. Helena Sound quadrangle, Beaufort and Colleton Counties, South Carolina",
        "Geologic Quadrangle Map GQM-23",
        2003,
        "GQM-23",
    ),
    (
        77461,
        "Geologic map of the Wiggins quadrangle, Beaufort and colleton Counties, South Carolina",
        "Geologic Quadrangle Map GQM-18",
        2003,
        "GQM-18",
    ),
    (
        42995,
        "Geologic map of Oakwood quadrangle",
        "Open-File Report OFR-30",
        1983,
        "OFR-30",
    ),
    (
        49484,
        "Geologic map of the Woodford 15-minute quadrangle 1:62500 (Pond Branch; Swansea; Harleys Millpond; North 7.5-minute quadrangles)",
        "Open-File Report OFR-40",
        1984,
        "OFR-40",
    ),
    (
        43029,
        "Cretaceous and Tertiary stratigraphy map of the Hollow Creek quadrangle, western Aiken County, South Carolina",
        "Open-File Report OFR-73",
        1993,
        "OFR-73",
    ),
    (
        43059,
        "Geologic map of the New Ellenton SE quadrangle, Aiken and Barnwell Counties, South Carolina",
        "Open-File Report OFR-105",
        1997,
        "OFR-105",
    ),
    (
        43060,
        "Geologic map of the New Ellenton SW quadrangle, Aiken and Barnwell Counties, South Carolina",
        "Open-File Report OFR-106",
        1997,
        "OFR-106",
    ),
    (
        49485,
        "Geologic maps of the Girard NW and Shell Bluff Landing 7.5-minute quadrangles, Barnwell and Aiken Counties, South Carolina",
        "Open-File Report OFR-107",
        1998,
        "OFR-107",
    ),
    (
        43069,
        "Geologic map of the Jackson quadrangle, Aiken County, South Carolina and Richmond County, Georgia",
        "Open-File Report OFR-120",
        1999,
        "OFR-120",
    ),
    (
        43080,
        "Geologic map of the Mechanic Hill quadrangle, Aiken County, South Carolina",
        "Open-File Report OFR-132",
        2001,
        "OFR-132",
    ),
    (
        42996,
        "Geologic map of the Graniteville quadrangle",
        "Open-File Report OFR-31",
        1983,
        "OFR-31",
    ),
    (
        42999,
        "Geologic map of the Aiken NW quadrangle, Aiken and Edgefield Counties, South Carolina",
        "Open-File Report OFR-39",
        1984,
        "OFR-39",
    ),
    (
        43002,
        "Geology of the Trenton quadrangle. Map and cross section",
        "Open-File Report OFR-43",
        1985,
        "OFR-43",
    ),
    (
        94268,
        "Geologic map of the North Augusta quadrangle, Aiken and Edgefield counties, South Carolina",
        "Geologic Quadrangle Map GQM-43",
        2008,
        "GQM-43",
    ),
    (
        43031,
        "Surface and near-surface stratigraphy map of the Williston 7.5-minute quadrangle, Barnwell County, South Carolina",
        "Open-File Report OFR-75",
        1995,
        "OFR-75",
    ),
    (
        43045,
        "Upper Paleocene to Quaternary, surface and near-surface stratigraphy of the Windsor 7.5-minute quadrangle, Aiken County, South Carolina",
        "Open-File Report OFR-90",
        1997,
        "OFR-90",
    ),
    (
        95424,
        "Geology of the ACE Basin, Beaufort, Charleston, and Colleton Counties, South Carolina",
        "Open-File Poster OFP-02-04",
        2004,
        "OFP-02-04",
    ),
    # Newer than the catalog, whose highest OFR is 266.
    (
        117524,
        "Geologic Map of the Cordova Quadrangle, Orangeburg County, South Carolina",
        "Open-File Report OFR-269",
        2024,
        None,
    ),
    (
        117527,
        "Geologic Map of the Harleys Millpond Quadrangle, Aiken and Orangeburg Counties, South Carolina",
        "Open-File Report OFR-268",
        2024,
        None,
    ),
    (
        117525,
        "Geologic Map of the Orangeburg South Quadrangle, Orangeburg County, South Carolina",
        "Open-File Report OFR-270",
        2024,
        None,
    ),
    (
        117526,
        "Geologic Map of the Pond Branch Quadrangle, Aiken, Lexington, and Orangeburg Counties, South Carolina",
        "Open-File Report OFR-267",
        2024,
        None,
    ),
]


@pytest.fixture(scope="module")
def entries():
    return parse_publications_catalog(
        FIXTURE.read_text(encoding="utf-8", errors="replace"), BASE
    )


def seed(row):
    ngmdb_id, title, series, year = row[:4]
    return SeedRecord(seed_page_id=str(ngmdb_id), title=title, series=series, year=year)


def test_parses_every_row(entries):
    assert len(entries) == 421
    oakwood = next(e for e in entries if e.key == "OFR-30")
    assert oakwood.product == "OFR-30"
    assert oakwood.year == 1983
    assert oakwood.price == "2.50"
    assert oakwood.title.startswith("Geologic map of Oakwood quadrangle")
    assert oakwood.files == []  # preview thumbnails are not files


def test_pdf_rows_carry_absolute_quoted_urls(entries):
    by_key = {e.key: e for e in entries}
    assert by_key["GGMS-1"].files == [
        ("pdf", "https://www.dnr.sc.gov/geology/pdfs/Publications/GGMS/GGMS1.pdf"),
    ]
    # GGMS-5 also links geologic-hazards.html, which is not a file.
    assert [t for t, _ in by_key["GGMS-5"].files] == ["pdf"]
    assert by_key["B-1"].files == [
        (
            "pdf",
            "https://www.dnr.sc.gov/geology/pdfs/Publications/Bulletins/Bulletin%20No1.pdf",
        ),
    ]
    assert sum(1 for e in entries if e.files) == 21


@pytest.mark.parametrize(
    "prefix, number, key",
    [
        ("OFR", "30", "OFR-30"),
        ("OFP", "02-04", "OFP-2-4"),
        ("MC", "01", "MC-1"),
        ("B", "16A", "B-16A"),
        ("OFR", "", None),
        ("OFR", "A", None),
    ],
)
def test_series_key(prefix, number, key):
    assert series_key(prefix, number) == key


@pytest.mark.parametrize(
    "series, key",
    [
        ("Open-File Report OFR-126", "OFR-126"),
        ("Open-File Report 257", "OFR-257"),
        ("Geologic Quadrangle Map GQM-5", "GQM-5"),
        ("General Geologic Map Series GGMS-1", "GGMS-1"),
        ("Map Series MS-27", "MS-27"),
        ("Open-File Poster OFP-02-04", "OFP-2-4"),
        ("Map Compilation 02", "MC-2"),
        ("OFR-30", "OFR-30"),
        ("Geologic map", None),
        (None, None),
    ],
)
def test_seed_series_key(series, key):
    assert seed_series_key(series) == key


def test_title_quad():
    assert title_quad("Geologic map of Oakwood quadrangle") == "oakwood"
    assert (
        title_quad("Geologic map of the New Ellenton SE quadrangle, Aiken")
        == "new ellenton southeast"
    )
    assert title_quad("Geology of the ACE Basin, Beaufort County") is None


@pytest.mark.parametrize("row", SEEDS, ids=[str(r[0]) for r in SEEDS])
def test_every_record_finds_its_row(entries, row):
    entry, method, reason = match_seed(seed(row), entries)
    if row[4] is None:
        assert entry is None
        assert reason.startswith("no_files: series number OFR-2")
        assert reason.endswith(
            "is newer than the catalog, whose highest OFR is OFR-266"
        )
    else:
        assert reason is None
        assert (entry.product, method) == (row[4], "series_number")


def test_wrong_series_number_is_caught_by_quad_name(entries):
    # OFR-30 is Oakwood; a Graniteville record claiming OFR-30 must not match.
    s = SeedRecord(
        "x",
        "Geologic map of the Graniteville quadrangle",
        "Open-File Report OFR-30",
        1983,
    )
    entry, _, reason = match_seed(s, entries)
    assert entry is None
    assert "graniteville" in reason


def test_duplicate_catalog_number_is_ambiguous(entries):
    s = SeedRecord("x", None, "Open-File Report OFR-243", None)
    entry, _, reason = match_seed(s, entries)
    assert entry is None
    assert reason.startswith("ambiguous")


def test_print_only_rows_get_a_status_and_no_files(entries):
    resolver = SCGSPublicationsCatalogResolver()
    result = resolver.match_entries(entries, [seed(r) for r in SEEDS])

    by_seed = {m.seed_page_id: m for m in result.matches}
    assert len(by_seed) == 34
    # Every linking record is in the catalog only as a print product (or
    # not at all), so nothing is matched and nothing is emitted.
    assert all(m.status == "unmatched" and m.reason for m in result.matches)
    assert result.candidates == []
    # Each reason leads with the #9 status triage_status.py gives the record.
    statuses = {m.reason.split(":", 1)[0] for m in result.matches}
    assert statuses == {"paywalled", "no_files"}
    assert sum(m.reason.startswith("paywalled:") for m in result.matches) == 30
    assert by_seed["42995"].reason == (
        "paywalled: catalog row OFR-30 is sold in print only ($2.50), no download"
    )
    assert by_seed["117524"].reason == (
        "no_files: series number OFR-269 is newer than the catalog, whose highest OFR is OFR-266"
    )


def test_out_of_print_row_points_to_its_replacement(entries):
    # OFP-02-04 has no price; its description says "Out-of-Print, please see
    # OFR-150", the same ACE Basin compilation, sold in print for $30.
    resolver = SCGSPublicationsCatalogResolver()
    [m] = resolver.match_entries(
        entries, [seed(r) for r in SEEDS if r[0] == 95424]
    ).matches
    assert m.reason == (
        "paywalled: catalog row OFP-02-04 is out of print; SCGS points to OFR-150, "
        "sold in print only ($30.00), no download"
    )


def test_number_the_catalog_skips_still_needs_a_match(entries):
    # The catalog lists OFR-247 and OFR-249 but no OFR-248: not "newer than
    # the catalog", so the record is left for a person to look at.
    s = SeedRecord("x", None, "Open-File Report OFR-248", None)
    entry, _, reason = match_seed(s, entries)
    assert entry is None
    assert reason == "series number OFR-248 is not in the catalog"


def test_row_with_a_pdf_is_matched_and_emitted(entries):
    resolver = SCGSPublicationsCatalogResolver()
    seeds = [
        SeedRecord(
            "ggms1",
            "Generalized geological map of South Carolina",
            "General Geologic Map Series GGMS-1",
            2005,
        ),
        SeedRecord(
            "ggms1-dup",
            "Generalized geological map of South Carolina",
            "General Geologic Map Series GGMS-1",
            2005,
        ),
    ]
    result = resolver.match_entries(entries, seeds)
    assert [m.status for m in result.matches] == ["matched", "matched"]
    assert {m.catalog_key for m in result.matches} == {"GGMS-1"}
    assert len(result.candidates) == 1  # shared row emitted once
    c = result.candidates[0]
    assert (c.url, c.file_type, c.catalog_key, c.resolver) == (
        "https://www.dnr.sc.gov/geology/pdfs/Publications/GGMS/GGMS1.pdf",
        "pdf",
        "GGMS-1",
        "scgs_publications",
    )


@pytest.mark.parametrize(
    "url, ok",
    [
        ("https://www.dnr.sc.gov/geology/publications.html", True),
        ("http://dnr.sc.gov/geology/publications.html#table-pub", True),
        ("https://www.dnr.sc.gov/geology/pdfs/Publications/GGMS/GGMS1.pdf", False),
        ("https://www.dnr.sc.gov/geology/digital-data.html", False),
        ("https://example.com/geology/publications.html", False),
    ],
)
def test_matches_only_the_catalog_page(url, ok):
    assert SCGSPublicationsCatalogResolver().matches(url) is ok


def test_curated_link_gives_ggms1_its_statewide_layer():
    # GGMS-1 (42956) is the one record with vector data: SCGS's own
    # "SC Geologic Map" feature layer, which NGMDB does not link.
    pytest.importorskip("dotenv")
    from links import add_curated_links
    from links.resolve_links import RESOLVERS

    rows = [
        r
        for r in add_curated_links.load_rows()
        if r["source"] == "south_carolina_gs.csv"
    ]
    assert [(r["ngmdb_id"], r["url"]) for r in rows] == [
        (
            42956,
            "https://services.arcgis.com/acgZYxoN5Oj8pDLa/arcgis/rest/services/"
            "GeologicRegionsAGOL/FeatureServer/0",
        )
    ]
    assert next(r.name for r in RESOLVERS if r.matches(rows[0]["url"])) == "arcgis_rest"
