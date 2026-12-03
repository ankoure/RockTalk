"""MGS quadrangle catalog: parse the shared page and match NGMDB records (issue #40).

The fixture is a saved copy of
https://www.mgs.md.gov/publications/data_pages/quadrangle_geo.html (2026-11-17).
SEEDS are the 20 NGMDB records (catalog search API) that link that page.
"""

from pathlib import Path

import pytest

from rocktalk.parsers.mgs import parse_quadrangle_catalog, split_quads
from rocktalk.resolvers.catalog import SeedRecord
from rocktalk.resolvers.mgs import (
    MGSQuadrangleCatalogResolver,
    match_seed,
    series_version_code,
)

BASE = "https://www.mgs.md.gov/publications/data_pages/quadrangle_geo.html"
FIXTURE = Path(__file__).parent / "fixtures" / "mgs_quadrangle_geo.html"

# (ngmdb_id, title, series, year, expected catalog key, expected method)
SEEDS = [
    (
        87560,
        "Geologic map of the Keedysville and parts of Shepherdstown, Harpers Ferry and Charles Town quadrangles, Washington and Frederick Counties, Maryland",
        "Quadrangle Geologic Map ",
        2009,
        "K_SHCGEO2009.1",
        "quad_name_year",
    ),
    (
        100878,
        "Geologic and Karst Features Map of the Hagerstown Quadrangle, Washington County, Maryland",
        "Quadrangle Geologic Map HAGER2013.1",
        2013,
        "HAGER2013.1",
        "version_code",
    ),
    (
        100877,
        "Geologic and Karst Features Map of the Mason and Dixon Quadrangle, Washington County, Maryland",
        "Quadrangle Geologic Map MASON2013.1",
        2013,
        "MASON2013.1",
        "version_code",
    ),
    (
        100874,
        "Geologic and Karst Features Map of the Williamsport Quadrangle, Washington County, Maryland",
        "Quadrangle Geologic Map WILLI2014.1",
        2014,
        "WILLI_2014_1",
        "version_code",
    ),
    (
        111979,
        "Geologic Map of the Accident and McHenry Quadrangles, Garrett County, Maryland",
        "Quadrangle Geologic Map ACCID_McHEN2019.1.0",
        2019,
        "ACCID_McHEN2019.1.0",
        "version_code",
    ),
    (
        119126,
        "Geologic Map of the Maryland Portion of the Littlestown Quadrangle, Carroll County, Maryland",
        "Quadrangle Geologic Map LITTL2025.1",
        2025,
        "LITTL2025.1",
        "version_code",
    ),
    (
        100879,
        "Geologic Map of the Funkstown Quadrangle, Washington County, Maryland",
        "Quadrangle Geologic Map FUNKSGEO2009.1",
        2009,
        "FUNKSGEO2009.1",
        "version_code",
    ),
    # The karst map has no row of its own: the Funkstown row says geology
    # and karst ship together on one CD, so both records share it.
    (
        100880,
        "Karst Features of the Funkstown Quadrangle, Washington County, Maryland",
        "Quadrangle Geologic Map FUNKSKST2009.1",
        2009,
        "FUNKSGEO2009.1",
        "quad_name_year",
    ),
    (
        117215,
        "Revised Geologic Map of the Union Bridge Quadrangle, Frederick and Carroll Counties, Maryland",
        "Quadrangle Geologic Map UNION2024.1",
        2024,
        "UNION2024.1",
        "version_code",
    ),
    (
        78123,
        "Geologic map of the Middletown quadrangle, Frederick and Washington Counties, Maryland",
        "Quadrangle Geologic Map ",
        2005,
        "MIDDLGEO2005.1",
        "quad_name_year",
    ),
    (
        87564,
        "Geologic map of the Myersville quadrangle and Maryland portion of the Smithsburg quadrangle, Washington and Frederick Counties, Maryland",
        "Quadrangle Geologic Map ",
        2009,
        "MY_SMGEO2009.1",
        "quad_name_year",
    ),
    (
        100873,
        "Geologic and Karst Features Map of the Maryland Portions of the Clear Spring and Hedgesville Quadrangles, Washington County, Maryland",
        "Quadrangle Geologic Map CL_HE2014.1",
        2014,
        "CL_HE2014",
        "quad_name_year",
    ),
    (
        119121,
        "Geologic Map of the Maryland Portion of the Oakland Quadrangle, Garrett County, Maryland",
        "Quadrangle Geologic Map OAKLA2025.1",
        2025,
        "OAKLA2025.1",
        "version_code",
    ),
    (
        117214,
        "Revised Geologic Map of the New Windsor Quadrangle, Carroll and Frederick Counties, Maryland",
        "Quadrangle Geologic Map NEWWI2024.1",
        2024,
        "NEWWI2024.1",
        "version_code",
    ),
    (
        119124,
        "Geologic Map of the Damascus Quadrangle, Carroll, Frederick, Howard, and Montgomery Counties, Maryland",
        "Quadrangle Geologic Map DAMAS2025.1",
        2025,
        "DAMAS2025.1",
        "version_code",
    ),
    (
        119123,
        "Geologic Map of the Germantown Quadrangle, Montgomery County, Maryland",
        "Quadrangle Geologic Map GERMA2025.1",
        2025,
        "GERMA2025.1",
        "version_code",
    ),
    (
        119119,
        "Geologic Map of the Maryland Portion of the Sang Run Quadrangle, Garrett County, Maryland",
        "Quadrangle Geologic Map SANGR2025.1",
        2025,
        "SANGR2025.1",
        "version_code",
    ),
    (
        119125,
        "Geologic Map of the Sykesville Quadrangle, Howard, Carroll, and Baltimore Counties, Maryland",
        "Quadrangle Geologic Map SYKES2025.1",
        2025,
        "SYKES2025.1",
        "version_code",
    ),
    (
        119120,
        "Geologic Map of the Maryland Portion of the Friendsville Quadrangle, Garrett County, Maryland",
        "Quadrangle Geologic Map FRIEN2025.1",
        2025,
        "FRIEN2025.1",
        "version_code",
    ),
    (
        115717,
        "Open-File Geologic Map of the Maryland Portion of the Cecilton Quadrangle, Cecil and Kent Counties, Maryland",
        "Quadrangle Open File Geologic Map CECIL2023.OF",
        2023,
        "CECIL2023.OF",
        "version_code",
    ),
]


@pytest.fixture(scope="module")
def entries():
    return parse_quadrangle_catalog(
        FIXTURE.read_text(encoding="utf-8", errors="replace"), BASE
    )


def seed(row):
    ngmdb_id, title, series, year = row[:4]
    return SeedRecord(seed_page_id=str(ngmdb_id), title=title, series=series, year=year)


def test_parses_every_row(entries):
    assert len(entries) == 78
    by_key = {e.version: e for e in entries}
    bened = by_key["BENED2002.1"]
    assert bened.name == "Benedict"
    assert bened.year == 1999  # author year; the 2002 version is a re-release
    assert bened.files == [
        ("pdf", "https://www.mgs.md.gov/output/maps/quadgeo/BENEDGEO2002_1.pdf"),
        ("gis", "https://www.mgs.md.gov/output/maps/quadgeo/GISdata/BENED_2002_1.zip"),
    ]


def test_note_span_is_not_part_of_the_name(entries):
    hager = next(e for e in entries if e.version == "HAGER2013.1")
    assert hager.name == "Hagerstown"
    assert hager.quads == ["hagerstown"]


def test_doubled_slash_in_href_is_collapsed(entries):
    union = next(e for e in entries if e.version == "UNION2024.1")
    assert ("gis", "https://www.mgs.md.gov/maps/UNION2024.1_ArcPro.zip") in union.files


def test_split_quads():
    assert split_quads(
        "Keedysville & parts of Shepherdstown, Harpers Ferry & Charles Town"
    ) == [
        "keedysville",
        "shepherdstown",
        "harpers ferry",
        "charles town",
    ]
    assert split_quads("Accident & McHenry") == ["accident", "mchenry"]


@pytest.mark.parametrize(
    "series, code",
    [
        ("Quadrangle Geologic Map HAGER2013.1", "HAGER2013.1"),
        ("Quadrangle Geologic Map ACCID_McHEN2019.1.0", "ACCID_McHEN2019.1.0"),
        ("Quadrangle Open File Geologic Map CECIL2023.OF", "CECIL2023.OF"),
        ("Quadrangle Geologic Map ", None),
        (None, None),
    ],
)
def test_series_version_code(series, code):
    assert series_version_code(series) == code


@pytest.mark.parametrize("row", SEEDS, ids=[str(r[0]) for r in SEEDS])
def test_every_record_matches_its_row(entries, row):
    entry, method, reason = match_seed(seed(row), entries)
    assert reason is None
    assert entry is not None
    assert (entry.version, method) == (row[4], row[5])
    assert any(role == "gis" for role, _ in entry.files), (
        "matched row should carry GIS data"
    )


def test_older_edition_does_not_match_by_name(entries):
    # Same quads as the 2019 map, but a year with no catalog row.
    s = SeedRecord(
        "x", "Geologic Map of the Accident and McHenry Quadrangles", "", 2001
    )
    entry, _, reason = match_seed(s, entries)
    assert entry is None
    assert "2019" in reason


def test_single_quad_row_loses_to_the_record_naming_both(entries):
    # Accident (2015, OF) alone vs. Accident & McHenry (2019): year decides.
    s = SeedRecord("x", "Geologic Map of the Accident Quadrangle", "", 2015)
    entry, method, _ = match_seed(s, entries)
    assert (entry.version, method) == ("ACCID2015.OF", "quad_name_year")


def test_non_quadrangle_title_is_unmatched(entries):
    s = SeedRecord(
        "x",
        "Geologic map of Garrett and Allegany Counties",
        "County Geologic Map GAAL2025.1.1",
        2025,
    )
    entry, _, reason = match_seed(s, entries)
    assert entry is None
    assert reason == "title names no quadrangle"


def test_resolver_emits_files_only_for_matched_rows(entries):
    resolver = MGSQuadrangleCatalogResolver()
    seeds = [seed(r) for r in SEEDS] + [
        SeedRecord("orphan", "Geologic map of somewhere", "Map X", 2000),
    ]
    result = resolver.match_entries(entries, seeds)

    statuses = {m.seed_page_id: m for m in result.matches}
    assert len(statuses) == 21
    assert statuses["orphan"].status == "unmatched"
    assert sum(m.status == "matched" for m in result.matches) == 20

    # 19 distinct rows (both Funkstown records share one), each with a PDF
    # and a GIS zip; no files from the other ~59 quads leak through.
    keys = {c.catalog_key for c in result.candidates}
    assert len(keys) == 19
    assert len(result.candidates) == 38
    assert all(c.resolver == "mgs_quadrangle" for c in result.candidates)
    assert {c.file_type for c in result.candidates} == {"pdf", "zip"}
    assert len({c.url for c in result.candidates}) == len(result.candidates)


@pytest.mark.parametrize(
    "url, ok",
    [
        ("http://www.mgs.md.gov/publications/data_pages/quadrangle_geo.html", True),
        (
            "https://www.mgs.md.gov/publications/data_pages/quadrangle_geo.html#middl",
            True,
        ),
        (
            "http://www.mgs.md.gov/publications/map_pages/garrett_allegany_washington_geo_map.html",
            False,
        ),
        ("https://example.com/publications/data_pages/quadrangle_geo.html", False),
    ],
)
def test_matches_only_the_catalog_page(url, ok):
    assert MGSQuadrangleCatalogResolver().matches(url) is ok
