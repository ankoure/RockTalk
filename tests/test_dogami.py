"""Tests for the Oregon DOGAMI resolver (issue #33).

Fixtures in tests/fixtures/dogami are pages saved from pubs.oregon.gov and
www.oregon.gov on 2026-11-17.
"""

import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocktalk.resolvers import http
from rocktalk.resolvers.dogami import (
    DogamiResolver,
    DogamiUnavailable,
    case_variants,
    harvest_links,
    select_files,
)

FIXTURES = Path(__file__).parent / "fixtures" / "dogami"
PUBS = "https://pubs.oregon.gov/dogami"


class FakeResponse:
    def __init__(self, url, status_code, body=b"", content_type="text/html"):
        self.url = url
        self.status_code = status_code
        self.headers = {"Content-Type": content_type}
        self.raw = io.BytesIO(body)
        self.raw.read = lambda n=-1, decode_content=False, _r=self.raw.read: _r(n)

    def close(self):
        pass

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def fake_http(monkeypatch, routes):
    """routes: {url: fixture name | status int | (final_url, fixture name)}.

    Unlisted URLs get S3's 403 AccessDenied, like the real bucket.
    """
    calls = []

    def respond(method):
        def handler(url, timeout=None, allow_redirects=True, stream=False):
            calls.append((method, url))
            entry = routes.get(url, 403)
            if isinstance(entry, int):
                body = (
                    (FIXTURES / "access_denied_403.xml").read_bytes()
                    if entry == 403
                    else b""
                )
                return FakeResponse(url, entry, body, "application/xml")
            final, name = entry if isinstance(entry, tuple) else (url, entry)
            return FakeResponse(final, 200, (FIXTURES / name).read_bytes())

        return handler

    monkeypatch.setattr(
        http, "_session", SimpleNamespace(get=respond("get"), head=respond("head"))
    )
    return calls


def resolve(monkeypatch, url, routes):
    calls = fake_http(monkeypatch, routes)
    return [(c.file_type, c.url) for c in DogamiResolver().resolve(url)], calls


@pytest.mark.parametrize(
    "url, ok",
    [
        (f"{PUBS}/gms/GMS-112.zip", True),
        (f"{PUBS}/B/B108/p-B-108.htm", True),
        ("https://www.oregon.gov/dogami/pubs/Pages/gms/p-GMS-130.aspx", True),
        ("https://www.oregongeology.org/slido/", True),
        ("https://pubs.oregon.gov/odot/report.pdf", False),
        ("https://www.oregon.gov/odf/Pages/index.aspx", False),
        ("https://ngmdb.usgs.gov/Prodesc/proddesc_77327.htm", False),
    ],
)
def test_matches(url, ok):
    assert DogamiResolver().matches(url) is ok


@pytest.mark.parametrize(
    "url, fixed",
    [
        (f"{PUBS}/gms/gms-122/gms-122.htm", f"{PUBS}/gms/GMS-122/GMS-122.htm"),
        (f"{PUBS}/gms/p-gms-120.htm", f"{PUBS}/gms/p-GMS-120.htm"),
        (f"{PUBS}/gms/gms-112.ZIP", f"{PUBS}/gms/GMS-112.zip"),
        (f"{PUBS}/ofr/o-80-03.zip", f"{PUBS}/ofr/O-80-03.zip"),
        # Already canonical: no second attempt.
        (f"{PUBS}/B/B108/p-B-108.htm", None),
        (f"{PUBS}/gms/GMS-112.zip", None),
        # Only pubs.oregon.gov is case-sensitive.
        ("https://www.oregon.gov/dogami/pubs/Pages/gms/p-gms-130.aspx", None),
    ],
)
def test_case_variants(url, fixed):
    assert case_variants(url) == ([url, fixed] if fixed else [url])


def test_harvest_links_skips_site_chrome_and_decodes_entities():
    html = (FIXTURES / "p-GMS-130.aspx").read_bytes()
    links = harvest_links(
        html, "https://www.oregon.gov/dogami/pubs/Pages/gms/p-GMS-130.aspx"
    )
    # hrefs are written "https&#58;//pubs.oregon.gov/..."
    assert f"{PUBS}/gms/GMS-130/Geodatabase-Only.zip" in links
    assert all(u.startswith(f"{PUBS}/gms/GMS-130/") for u in links)


@pytest.mark.parametrize(
    "fixture, base, expected",
    [
        (
            "p-B-108.htm",
            f"{PUBS}/B/B108/p-B-108.htm",
            ["B/B108/Geodatabase.zip", "B/B108/Bulletin-108_pamphlet.pdf"],
        ),
        (
            "GMS-122.htm",
            f"{PUBS}/gms/GMS-122/GMS-122.htm",
            [
                "gms/GMS-122/Geodatabase.zip",
                "gms/GMS-122/Pamphlet/GMS-122_pamphlet.pdf",
            ],
        ),
        (
            "p-GMS-120.htm",
            f"{PUBS}/gms/p-GMS-120.htm",
            # .gdb.zip beats the GIS bundle; the low-res pamphlet is dropped.
            [
                "gms/GMS-120/DRS2018_NCGMP09_v10.1.gdb.zip",
                "gms/GMS-120/GMS-120_pamphlet.pdf",
            ],
        ),
        (
            "p-GMS-130.aspx",
            "https://www.oregon.gov/dogami/pubs/Pages/gms/p-GMS-130.aspx",
            # No pamphlet on this page, only plates.
            ["gms/GMS-130/Geodatabase-Only.zip"],
        ),
        (
            "p-O-20-04.htm",
            f"{PUBS}/ofr/p-O-20-04.htm",
            ["ofr/O-20-04/O-20-04_GIS-bundle.zip", "ofr/O-20-04/O-20-04_report.pdf"],
        ),
    ],
)
def test_select_files_from_saved_pages(fixture, base, expected):
    links = harvest_links((FIXTURES / fixture).read_bytes(), base)
    assert select_files(links) == [f"{PUBS}/{p}" for p in expected]


@pytest.mark.parametrize(
    "names, expected",
    [
        (["Metadata.zip", "Spreadsheets.zip", "Shapefiles.zip"], ["Shapefiles.zip"]),
        (["B108.zip", "Metadata.zip"], ["B108.zip"]),
        (["Pub_Bundle.zip", "GIS_Bundle.zip"], ["GIS_Bundle.zip"]),
        (["map_plate1.pdf"], ["map_plate1.pdf"]),  # nothing recognised: keep all
    ],
)
def test_select_files_ranking(names, expected):
    urls = [f"{PUBS}/x/{n}" for n in names]
    assert select_files(urls) == [f"{PUBS}/x/{n}" for n in expected]


def test_resolve_direct_zip(monkeypatch):
    url = f"{PUBS}/gms/GMS-112.zip"
    out, calls = resolve(monkeypatch, url, {url: 200})
    assert out == [("zip", url)]
    assert calls == [("head", url)]


def test_resolve_direct_zip_recovers_case(monkeypatch):
    fixed = f"{PUBS}/gms/GMS-112.zip"
    out, calls = resolve(monkeypatch, f"{PUBS}/gms/gms-112.zip", {fixed: 200})
    assert out == [("zip", fixed)]
    assert len(calls) == 2


def test_resolve_lowercased_page_recovers_case(monkeypatch):
    """NGMDB 111914 links gms/gms-122/gms-122.htm, which S3 answers with 403."""
    fixed = f"{PUBS}/gms/GMS-122/GMS-122.htm"
    out, _ = resolve(
        monkeypatch, f"{PUBS}/gms/gms-122/gms-122.htm", {fixed: "GMS-122.htm"}
    )
    assert out == [
        ("zip", f"{PUBS}/gms/GMS-122/Geodatabase.zip"),
        ("pdf", f"{PUBS}/gms/GMS-122/Pamphlet/GMS-122_pamphlet.pdf"),
    ]


def test_resolve_dead_link(monkeypatch):
    with pytest.raises(
        DogamiUnavailable, match=r"^dead_link: .*p-O-80-03\.htm -> HTTP 403"
    ):
        resolve(monkeypatch, f"{PUBS}/ofr/p-O-80-03.htm", {})


def test_resolve_slido_redirect_has_no_files(monkeypatch):
    url = "https://www.oregongeology.org/slido/"
    home = "https://www.oregon.gov/dogami/pages/default.aspx/slido"
    with pytest.raises(
        DogamiUnavailable, match=r"^no_files: .*redirected to .*default\.aspx/slido"
    ):
        resolve(monkeypatch, url, {url: (home, "slido_redirect.aspx")})
