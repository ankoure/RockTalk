"""Tests for the Illinois State Geological Survey resolver (issue #23).

Fixtures in tests/fixtures/isgs are saved resources.isgs.illinois.edu
pages (2026-11-17), fetched via the isgs.illinois.edu URLs NGMDB links.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from rocktalk.resolvers import http
from rocktalk.resolvers.isgs import IsgsPageUnavailable, IsgsResolver, guess_stems

FIXTURES = Path(__file__).parent / "fixtures" / "isgs"
CHF = "https://chf.isgs.illinois.edu/maps/quad/"


class FakeResponse:
    def __init__(self, status_code, url, text=""):
        self.status_code = status_code
        self.url = url
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def close(self):
        pass


def fake_http(monkeypatch, pages=None, existing=()):
    """pages: {request url: (final url, fixture name) or 404}.
    existing: chf URLs that answer HEAD with 200."""
    pages = pages or {}
    heads = []

    def get(url, timeout=None, allow_redirects=True, stream=False):
        entry = pages.get(url, 404)
        if entry == 404:
            return FakeResponse(404, url)
        final, fixture = entry
        return FakeResponse(200, final, (FIXTURES / fixture).read_text())

    def head(url, timeout=None, allow_redirects=True):
        heads.append(url)
        return FakeResponse(200 if url in existing else 404, url)

    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get, head=head))
    return heads


def resolve(url):
    return [
        (c.url.removeprefix(CHF), c.file_type, c.resolver)
        for c in IsgsResolver().resolve(url)
    ]


@pytest.mark.parametrize(
    "url, ok",
    [
        (
            "https://isgs.illinois.edu/maps/isgs-quads/surficial-geology/metropolis",
            True,
        ),
        (
            "https://www.isgs.illinois.edu/maps/isgs-quads/surficial-geology-1939/dyer-steger",
            True,
        ),
        (
            "https://resources.isgs.illinois.edu/maps/surficial-geology-collinsville-quadrangle",
            True,
        ),
        ("https://isgs.illinois.edu/maps/county-maps/bedrock-geology/jackson", True),
        ("https://chf.isgs.illinois.edu/maps/quad/metropolis-sg-1.pdf", False),
        ("https://www.ideals.illinois.edu/items/137914", False),
        ("https://isgs.illinois.edu/publications", False),
    ],
)
def test_matches(url, ok):
    assert IsgsResolver().matches(url) is ok


def test_pdf_only_page(monkeypatch):
    url = "https://isgs.illinois.edu/maps/isgs-quads/surficial-geology/metropolis"
    fake_http(
        monkeypatch,
        {url: ("https://resources.isgs.illinois.edu/maps/x", "metropolis.html")},
    )
    assert resolve(url) == [
        ("metropolis-sg-1.pdf", "pdf", "isgs"),
        ("metropolis-sg-2.pdf", "pdf", "isgs"),
    ]


def test_gems_wins_over_gmdm(monkeypatch):
    url = "https://isgs.illinois.edu/maps/isgs-quads/geology/statemap/reevesville"
    fake_http(
        monkeypatch,
        {url: ("https://resources.isgs.illinois.edu/maps/x", "reevesville.html")},
    )
    assert resolve(url) == [
        ("reevesville-g-gems.zip", "zip", "isgs"),
        ("reevesville-g.pdf", "pdf", "isgs"),
    ]


def test_gmdm_kept_without_gems_and_report_pdf(monkeypatch):
    url = "https://isgs.illinois.edu/maps/isgs-quads/surficial-geology/statemap/elgin"
    fake_http(
        monkeypatch, {url: ("https://resources.isgs.illinois.edu/maps/x", "elgin.html")}
    )
    assert resolve(url) == [
        ("elgin-sg.zip", "zip", "isgs"),
        ("elgin-sg.pdf", "pdf", "isgs"),
        ("elgin-sg-report.pdf", "pdf", "isgs"),
    ]


def test_fallback_to_any_chf_link(monkeypatch):
    # A page without the known Drupal fields: take chf file links only,
    # and still drop the legacy zip next to a GeMS one.
    page = (
        '<html><body><a href="https://chf.isgs.illinois.edu/maps/quad/foo-sg-gems.zip">g</a>'
        '<a href="https://chf.isgs.illinois.edu/maps/quad/foo-sg.zip">z</a>'
        '<a href="https://chf.isgs.illinois.edu/maps/quad/foo-sg.pdf">p</a>'
        '<a href="https://example.com/other.pdf">x</a></body></html>'
    )
    url = "https://resources.isgs.illinois.edu/maps/foo"
    monkeypatch.setattr(
        http,
        "_session",
        SimpleNamespace(get=lambda u, **kw: FakeResponse(200, u, page)),
    )
    assert resolve(url) == [
        ("foo-sg-gems.zip", "zip", "isgs"),
        ("foo-sg.pdf", "pdf", "isgs"),
    ]


@pytest.mark.parametrize(
    "url, stems",
    [
        (
            "https://isgs.illinois.edu/maps/isgs-quads/bedrock-geology/statemap/paducah-northeast",
            ["paducah-northeast-bg", "paducah-ne-bg"],
        ),
        (
            "https://isgs.illinois.edu/maps/isgs-quads/surficial-geology/statemap/french-village",
            ["french-village-sg"],
        ),
        (
            "https://isgs.illinois.edu/maps/isgs-quads/geology/wolf-lake",
            ["wolf-lake-g"],
        ),
        ("https://isgs.illinois.edu/maps/county-maps/bedrock-geology/jackson", []),
        (
            "https://isgs.illinois.edu/maps/isgs-quads/surficial-geology-1939/dyer-steger",
            [],
        ),
    ],
)
def test_guess_stems(url, stems):
    assert guess_stems(url) == stems


def test_dead_page_falls_back_to_chf_guess(monkeypatch):
    # Live state on 2026-11-17: the landing page 404s but chf still serves
    # paducah-ne-bg.pdf and paducah-ne-bg.zip.
    url = "https://isgs.illinois.edu/maps/isgs-quads/bedrock-geology/statemap/paducah-northeast"
    heads = fake_http(
        monkeypatch, existing={CHF + "paducah-ne-bg.pdf", CHF + "paducah-ne-bg.zip"}
    )
    assert resolve(url) == [
        ("paducah-ne-bg.zip", "zip", "isgs_chf_guess"),
        ("paducah-ne-bg.pdf", "pdf", "isgs_chf_guess"),
    ]
    assert heads[0] == CHF + "paducah-northeast-bg-gems.zip"


def test_dead_page_guess_prefers_gems(monkeypatch):
    url = "https://isgs.illinois.edu/maps/isgs-quads/bedrock-geology/statemap/rockwood"
    fake_http(
        monkeypatch,
        existing={
            CHF + "rockwood-bg-gems.zip",
            CHF + "rockwood-bg.zip",
            CHF + "rockwood-bg.pdf",
        },
    )
    assert resolve(url) == [
        ("rockwood-bg-gems.zip", "zip", "isgs_chf_guess"),
        ("rockwood-bg.pdf", "pdf", "isgs_chf_guess"),
    ]


def test_dead_page_without_files_raises(monkeypatch):
    url = "https://www.isgs.illinois.edu/maps/isgs-quads/surficial-geology-1939/dyer-steger"
    fake_http(monkeypatch)
    with pytest.raises(IsgsPageUnavailable, match="page 404"):
        resolve(url)
