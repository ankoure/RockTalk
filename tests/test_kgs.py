"""Tests for the Kansas Geological Survey resolver (issue #32).

Fixtures in tests/fixtures/kgs are pages saved from www.kgs.ku.edu
(2026-11-17).
"""

import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocktalk.resolvers import http
from rocktalk.resolvers.kgs import KgsResolver, KgsUnavailable, select_files

FIXTURES = Path(__file__).parent / "fixtures" / "kgs"
GEO = "https://www.kgs.ku.edu/General/Geology/"


class FakeResponse:
    def __init__(self, url, status_code, body=b""):
        self.url = url
        self.status_code = status_code
        self.raw = io.BytesIO(body)
        self.raw.read = lambda n=-1, decode_content=True, _r=self.raw.read: _r(n)

    def close(self):
        pass

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def resolve(monkeypatch, url, routes):
    """routes: {url: fixture filename | int status}. Unknown URLs 404."""
    calls = []

    def get(u, timeout=None, allow_redirects=True, stream=False):
        calls.append(u)
        entry = routes.get(u, 404)
        if isinstance(entry, int):
            return FakeResponse(u, entry)
        return FakeResponse(u, 200, (FIXTURES / entry).read_bytes())

    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    return [c.url for c in KgsResolver().resolve(url)], calls


@pytest.mark.parametrize(
    "url, ok",
    [
        (GEO + "County/nop/phillips.html", True),
        ("http://www.kgs.ku.edu/Publications/Bulletins/37/index.html", True),
        (
            "https://kgs.ku.edu/Publications/OFR/2023/KsGS_OFR_2023-23_BellePlaine.pdf",
            True,
        ),
        ("https://www.kansasgis.org/", False),
        ("https://ngmdb.usgs.gov/Prodesc/proddesc_40502.htm", False),
    ],
)
def test_matches(url, ok):
    assert KgsResolver().matches(url) is ok


def test_ofr_pdf_passes_through(monkeypatch):
    url = (
        "https://www.kgs.ku.edu/Publications/OFR/2023/KsGS_OFR_2023-23_BellePlaine.pdf"
    )
    files, _ = resolve(monkeypatch, url, {url: 200})
    assert files == [url]


def test_county_page_keeps_own_map_not_other_publications(monkeypatch):
    # phillips.html links the M-29 PDF, a GIF page, DASC, and a Bulletin.
    url = GEO + "County/nop/phillips.html"
    files, _ = resolve(monkeypatch, url, {url: "county_nop_phillips.html"})
    assert files == [GEO + "County/nop/pl/gifs/M29_PhillipsGeology_1993.pdf"]


def test_county_page_drops_ofr_quads_and_jpg_previews(monkeypatch):
    # lincoln.html (M-127): 2 JPGs + 1 PDF of the map, plus ~20 OFR quads.
    url = GEO + "County/klm/lincoln.html"
    files, _ = resolve(monkeypatch, url, {url: "county_klm_lincoln.html"})
    assert files == [GEO + "County/klm/lc/KsGS_M-127_LincolnCo_150dpi.pdf"]


def test_statewide_map_prefers_pdf_over_jpg(monkeypatch):
    url = GEO + "map118.html"
    files, _ = resolve(monkeypatch, url, {url: "map118.html"})
    assert files == [GEO + "gifs/M118_StatewideGeology_2008_300dpi.pdf"]


def test_bulletin_follows_plates_page_and_drops_half_size(monkeypatch):
    # Sumner index has no PDF itself; plates page has plate1..4 + _sm copies.
    url = GEO + "Sumner/index.html"
    files, _ = resolve(
        monkeypatch,
        url,
        {
            url: "sumner_index.html",
            GEO + "Sumner/10_plates.html": "sumner_10_plates.html",
        },
    )
    assert files == [GEO + f"Sumner/gifs/plate{i}.pdf" for i in (1, 2, 3, 4)]


def test_bulletin_keeps_report_pdf_and_plates(monkeypatch):
    # Thomas: Bull59.pdf on the index; plates use the `plate1sm.pdf` form.
    url = GEO + "Thomas/index.html"
    files, _ = resolve(
        monkeypatch,
        url,
        {
            url: "thomas_index.html",
            GEO + "Thomas/10_plates.html": "thomas_10_plates.html",
        },
    )
    assert files == [
        GEO + "Thomas/Bull59.pdf",
        GEO + "Thomas/gifs/plate1.pdf",
        GEO + "Thomas/gifs/plate2.pdf",
    ]


def test_moved_pdf_found_on_county_page(monkeypatch):
    # NGMDB links M-126_Miami_2022.pdf (404); miami.html links M-126-Miami_2022.pdf.
    url = GEO + "County/klm/M-126_Miami_2022.pdf"
    files, calls = resolve(
        monkeypatch, url, {GEO + "County/klm/miami.html": "county_klm_miami.html"}
    )
    assert files == [GEO + "County/klm/M-126-Miami_2022.pdf"]
    assert GEO + "County/klm/miami.html" in calls


def test_missing_pdf_without_county_page_is_unavailable(monkeypatch):
    url = GEO + "County/klm/M-999_Nowhere_2030.pdf"
    with pytest.raises(KgsUnavailable, match="404"):
        resolve(monkeypatch, url, {})


def test_http_upgraded_and_index_404_retries_directory(monkeypatch):
    # Bulletin 37: index.html 404s, the directory is an empty Apache listing.
    url = "http://www.kgs.ku.edu/Publications/Bulletins/37/index.html"
    dir_url = "https://www.kgs.ku.edu/Publications/Bulletins/37/"
    with pytest.raises(KgsUnavailable, match="empty directory listing"):
        resolve(monkeypatch, url, {dir_url: "bulletins_37_dir.html"})


def test_select_files_rules():
    base = GEO + "X/gifs/"
    assert select_files(
        [
            base + "plate1.pdf",
            base + "plate1_sm.pdf",
            base + "plate2sm.pdf",
            base + "map.jpg",
        ]
    ) == [base + "plate1.pdf", base + "plate2sm.pdf"]
    # JPG survives when it's the only file.
    assert select_files([base + "map.jpg"]) == [base + "map.jpg"]
