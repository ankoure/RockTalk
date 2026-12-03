"""Regression tests for the NGMDB fact-page parser (issue #2).

Fixtures are saved copies of live fact pages. Before the fix every field
below came back missing because the parser matched on `.string`, which is
None for tags that hold a <strong> label plus a value.
"""

from pathlib import Path

import pytest

from rocktalk.parsers.ngmdb import extract_ngmdb_metadata

FIXTURES = Path(__file__).parent / "fixtures"


def parse(ngmdb_id):
    return extract_ngmdb_metadata((FIXTURES / f"proddesc_{ngmdb_id}.htm").read_text())


@pytest.mark.parametrize(
    "ngmdb_id, expected",
    [
        (
            117796,
            {
                "title": "Geologic Map of the Jolly Quadrangle, South Dakota",
                "authors": "Luczak, J.N.",
                "publisher": "South Dakota Geological Survey",
                "series": "Geologic Quadrangle Map 38",
                "publication_date": 2024,
                "map_scale": "1:24,000",
                "cross_section": True,
            },
        ),
        (
            32417,
            {
                "title": "Surficial geology of the Allentown 30x60-minute quadrangle",
                "authors": "Braun, D.D.",
                "publisher": "Pennsylvania Geological Survey",
                "series": "Open-File Report 96-48",
                "publication_date": 1996,
                "map_scale": "1:100,000",
                "cross_section": False,
            },
        ),
    ],
)
def test_bibliographic_fields(ngmdb_id, expected):
    record = parse(ngmdb_id)
    for key, value in expected.items():
        assert record.get(key) == value, key


def test_external_links_include_gems_download():
    links = parse(32417)["external_links"]
    assert {
        "label": "GIS data",
        "url": "https://ngmdb.usgs.gov/docs/gems/USGS_DataRel_Allentown_32417.zip",
    } in links


def test_gems_download_button_becomes_a_link():
    # SCGS OFR-269 (#31): the GeMS database is a <button data-aid data-pid>,
    # not an <a>. It used to be dropped, along with the "learn more" link
    # beside it.
    assert parse(117524)["external_links"] == [
        {
            "label": "Publication",
            "url": "https://www.dnr.sc.gov/geology/publications.html",
        },
        {
            "label": "GIS data",
            "url": "https://ngmdb.usgs.gov/ngm-bin/gems_download.pl?id=2864&pid=117524",
        },
    ]


@pytest.mark.parametrize(
    "button",
    [
        '<button class="gems-download-link" data-aid="" data-pid="1">GIS data</button>',
        '<button class="gems-download-link" data-pid="1">GIS data</button>',
        '<button class="other" data-aid="2" data-pid="1">GIS data</button>',
    ],
)
def test_other_buttons_are_not_links(button):
    html = f'<div class="links_data_section"><ul><li>{button}</li></ul></div>'
    assert extract_ngmdb_metadata(html)["external_links"] == []


def test_missing_fields_are_omitted():
    record = extract_ngmdb_metadata("<html><body><p>nothing here</p></body></html>")
    assert record == {"external_links": []}
