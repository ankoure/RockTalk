"""Tests for the New Mexico BGMR resolver (issue #28).

Fixtures in tests/fixtures/nmbgmr are saved geoinfo.nmt.edu landing pages
(2026-11-17).
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from rocktalk.resolvers import http
from rocktalk.resolvers.nmbgmr import (
    NmbgmrNoDownloads,
    NmbgmrResolver,
    extract_downloads,
    file_type,
)

FIXTURES = Path(__file__).parent / "fixtures" / "nmbgmr"
PUB = "https://geoinfo.nmt.edu/publications/"


def rel(urls):
    return [u.removeprefix(PUB) for u in urls]


def page(name):
    return (FIXTURES / name).read_text()


@pytest.mark.parametrize(
    "url, ok",
    [
        (PUB + "maps/geologic/ofgm/details.cfml?volume=268", True),
        (PUB + "maps/geologic/ofgm/details.cfml?Volume=281", True),
        (PUB + "maps/geologic/gm/36/", True),
        (PUB + "openfile/details.cfml?volume=52", True),
        (PUB + "monographs/bulletins/100/", True),
        # A direct file link is left to DirectFileResolver.
        (PUB + "maps/geologic/gm/downloads/36/GM-36.pdf", False),
        ("https://geoinfo.nmt.edu/about/home.cfml", False),
        ("https://example.com/publications/maps/geologic/gm/36/", False),
    ],
)
def test_matches(url, ok):
    assert NmbgmrResolver().matches(url) is ok


def test_ofgm_map_report_and_mpk_skips_font_zip():
    base = PUB + "maps/geologic/ofgm/details.cfml?volume=268"
    assert rel(extract_downloads(page("ofgm_268.html"), base)) == [
        "maps/geologic/ofgm/downloads/268/OFGM-268_TierraAmarilla.pdf",
        "maps/geologic/ofgm/downloads/268/OFGM-268_TierraAmarillaReport.pdf",
        "maps/geologic/ofgm/downloads/268/GISdata/OFGM-268_TierraAmarilla.mpk",
    ]


def test_ofgm_281_has_files():
    # The issue's probe saw no hrefs here; the page does list them.
    base = PUB + "maps/geologic/ofgm/details.cfml?Volume=281"
    assert rel(extract_downloads(page("ofgm_281.html"), base)) == [
        "maps/geologic/ofgm/downloads/281/OFGM-281_CanoncitoSchool_GeoPDF.pdf",
        "maps/geologic/ofgm/downloads/281/OFGM-281_CanoncitoSchool_Report.pdf",
        "maps/geologic/ofgm/downloads/281/GIS_Data/OFGM-281_CanoncitoSchool.mpk",
    ]


def test_gm_skips_gems_readme_txt():
    got = rel(extract_downloads(page("gm_36.html"), PUB + "maps/geologic/gm/36/"))
    assert got == [
        "maps/geologic/gm/downloads/36/GM-36_RoughAndReadyHills-SleepingLadyHills.pdf",
        "maps/geologic/gm/downloads/36/GISdata/RoughandReadyHills_GM-36.mpk",
        "maps/geologic/gm/downloads/36/GISdata/SleepingLadyHills_GM-36.mpk",
    ]


def test_open_file_report_bucketed_folder():
    got = rel(
        extract_downloads(page("ofr_52.html"), PUB + "openfile/details.cfml?volume=52")
    )
    assert got == [
        "openfile/downloads/0-99/52/ofr_52.pdf",
        "openfile/downloads/0-99/52/GISdata/OFR52.mpk",
    ]


def test_bulletin():
    got = rel(
        extract_downloads(page("bulletin_100.html"), PUB + "monographs/bulletins/100/")
    )
    assert got == [
        "monographs/bulletins/downloads/100/B100.pdf",
        "monographs/bulletins/downloads/100/GISdata/SouseSprings.mpk",
    ]


def test_fallback_without_dirtable():
    html = """
      <a href="/publications/maps/geologic/gm/downloads/9/GM-9.pdf">map</a>
      <a href="/publications/maps/geologic/ofgm/downloads/FGDCFonts/F.zip">font</a>
      <a href="downloads/9/Thumbnails/MapImage.gif">thumb</a>
      <a href="https://other.example/downloads/x.pdf">offsite</a>
    """
    got = rel(extract_downloads(html, PUB + "maps/geologic/gm/9/"))
    assert got == ["maps/geologic/gm/downloads/9/GM-9.pdf"]


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://h/a/GISdata/x.mpk", "mpk"),
        ("https://h/a/x.MPKX", "mpkx"),
        ("https://h/a/x.pdf", "pdf"),
        ("https://h/a/x_complete.zip", "zip"),
        ("https://h/a/TIFF/x.tif", "tif"),
        ("https://h/a/GeMSVariationReadMe.txt", None),
    ],
)
def test_file_type(url, expected):
    assert file_type(url) == expected


class FakeResponse:
    def __init__(self, url, text):
        self.url = url
        self.text = text
        self.status_code = 200

    def raise_for_status(self):
        pass


def test_resolve_yields_candidates(monkeypatch):
    url = PUB + "maps/geologic/ofgm/details.cfml?volume=268"
    monkeypatch.setattr(
        http,
        "_session",
        SimpleNamespace(
            get=lambda u, timeout=None, allow_redirects=True: FakeResponse(
                u, page("ofgm_268.html")
            )
        ),
    )
    got = list(NmbgmrResolver().resolve(url))
    assert [c.file_type for c in got] == ["pdf", "pdf", "mpk"]
    assert {c.resolver for c in got} == {"nmbgmr"}


def test_resolve_raises_when_no_downloads(monkeypatch):
    url = PUB + "openfile/details.cfml?volume=480"
    monkeypatch.setattr(
        http,
        "_session",
        SimpleNamespace(
            get=lambda u, timeout=None, allow_redirects=True: FakeResponse(
                u, page("ofr_480_missing.html")
            )
        ),
    )
    with pytest.raises(NmbgmrNoDownloads, match="no downloads listed"):
        list(NmbgmrResolver().resolve(url))


def test_registered_before_generic_html():
    from links import resolve_links

    names = [r.name for r in resolve_links.RESOLVERS]
    assert names.index("nmbgmr") < names.index("generic_html")
