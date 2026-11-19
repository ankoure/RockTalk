"""Tests for the Colorado Geological Survey resolver (issue #20).

Fixtures in tests/fixtures/colorado_gs are the <main> of real publication pages
(scripts/svg stripped), fetched 2026-11-17.
"""

import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocktalk.resolvers import http
from rocktalk.resolvers.colorado_gs import CgsPublicationUnavailable, CgsResolver, extract_downloads

FIXTURES = Path(__file__).parent / "fixtures" / "colorado_gs"
BASE = "https://coloradogeologicalsurvey.org/publications"

WINDSOR = f"{BASE}/geologic-map-windsor-quadrangle-larimer-weld-colorado/"
DIVIDE = f"{BASE}/geologic-map-divide-quadrangle-teller-colorado/"
MANITOU = f"{BASE}/geologic-map-manitou-springs-quadrangle-el-paso-teller-colorado/"
MONTEZUMA = f"{BASE}/geologic-map-montezuma-quadrangle-summit-clear-creek-park-colorado/"


def page(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "url, ok",
    [
        (WINDSOR, True),
        ("http://www.coloradogeologicalsurvey.org/publications/foo/", True),
        ("https://doi.org/10.58783/cgs.of2208.lfhf7370", True),
        ("https://dx.doi.org/10.58783/cgs.of2309/jjry6780", True),
        ("https://doi.org/10.3133/ofr20221234", False),
        ("https://coloradogeologicalsurvey.org/wp-content/uploads/2025/04/OF-22-08.zip", False),
        ("https://coloradogeologicalsurvey.org/energy/", False),
        ("https://notcoloradogeologicalsurvey.org/publications/foo/", False),
    ],
)
def test_matches(url, ok):
    assert CgsResolver().matches(url) is ok


@pytest.mark.parametrize(
    "fixture, url, expected",
    [
        # Recent upload, GeMS zip (the issue's probe sample).
        ("windsor_of2208.html", WINDSOR,
         ("https://coloradogeologicalsurvey.org/wp-content/uploads/2025/04/OF-22-08.zip", "zip")),
        # Legacy /Docs/Pubs/ location: not under wp-content/uploads.
        ("divide_of0902.html", DIVIDE,
         ("https://coloradogeologicalsurvey.org/Docs/Pubs/OF-09-02.zip", "zip")),
        # PDF-only publication.
        ("manitou_of0319.html", MANITOU,
         ("https://coloradogeologicalsurvey.org/wp-content/uploads/woocommerce_uploads/OF-03-19.pdf", "pdf")),
    ],
)
def test_extract_download_button_only(fixture, url, expected):
    # The pages also link cover images, favicons and other publications;
    # only the download button should come back.
    assert extract_downloads(page(fixture), url) == [expected]


def test_no_button_is_unavailable_with_title():
    with pytest.raises(CgsPublicationUnavailable, match="OF-23-09 Geologic Map of the Montezuma"):
        extract_downloads(page("montezuma_of2309.html"), MONTEZUMA)


def test_relative_href_is_absolutized():
    html = '<a id="download-publication" href="/Docs/Pubs/OF-12-04.zip">Download</a>'
    assert extract_downloads(html, DIVIDE) == [
        ("https://coloradogeologicalsurvey.org/Docs/Pubs/OF-12-04.zip", "zip")
    ]


class FakeResponse:
    def __init__(self, url, body, status_code=200):
        self.url = url
        self.status_code = status_code
        self.encoding = "utf-8"
        self.raw = io.BytesIO(body.encode("utf-8"))
        self.raw.read = lambda n, decode_content=False, _r=self.raw.read: _r(n)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def close(self):
        pass


def fake_get(final_url, body, status_code=200):
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        return FakeResponse(final_url, body, status_code)

    return get, calls


def test_resolve_follows_doi_to_publication_page(monkeypatch):
    doi = "https://doi.org/10.58783/cgs.of2208.lfhf7370"
    get, calls = fake_get(WINDSOR, page("windsor_of2208.html"))
    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))

    out = list(CgsResolver().resolve(doi))

    assert calls == [doi]
    assert [(c.url, c.file_type, c.resolver) for c in out] == [
        ("https://coloradogeologicalsurvey.org/wp-content/uploads/2025/04/OF-22-08.zip", "zip", "colorado_gs")
    ]


def test_resolve_doi_to_unexpected_page_raises(monkeypatch):
    get, _ = fake_get("https://coloradogeologicalsurvey.org/maps/", page("windsor_of2208.html"))
    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    with pytest.raises(CgsPublicationUnavailable, match="non-publication page"):
        list(CgsResolver().resolve("https://doi.org/10.58783/cgs.xyz"))


def test_resolve_http_error_propagates(monkeypatch):
    get, _ = fake_get(WINDSOR, "", status_code=404)
    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    with pytest.raises(RuntimeError, match="404"):
        list(CgsResolver().resolve(WINDSOR))


def test_registered_before_generic_html():
    from resolve_links import RESOLVERS

    names = [r.name for r in RESOLVERS]
    assert names.index("colorado_gs") < names.index("generic_html")
    assert names.index("colorado_gs") < names.index("direct_file")
