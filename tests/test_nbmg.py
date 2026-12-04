"""Tests for the Nevada BMG store resolver (issue #35).

Fixtures in tests/fixtures/nbmg are store pages saved from
pubs.nbmg.unr.edu (2026-11-17):
  b109z.htm  CDP page for Antler Peak (no free download exists)
  b109.htm   its base product page (no free download either)
  m188.htm   Gordon Creek base page, links the free zip + geospatial PDF
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from rocktalk.resolvers import http, nbmg
from rocktalk.resolvers.nbmg import (
    NbmgPaywalled,
    NbmgResolver,
    parse_product_code,
    scan_store_page,
)
from rocktalk.triage import classify_exception

FIXTURES = Path(__file__).parent / "fixtures" / "nbmg"
FREE = "https://data.nbmg.unr.edu/public/freedownloads/"


class FakeResponse:
    def __init__(self, status_code, text="", url="", content_type="text/html"):
        self.status_code = status_code
        self.text = text
        self.url = url
        self.headers = {"Content-Type": content_type}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


@pytest.fixture
def fake_http(monkeypatch):
    """heads: {url: status}; pages: {url: fixture name}. Records calls."""
    calls = []
    routes = {"heads": {}, "pages": {}}

    def head(url, **kw):
        calls.append(("HEAD", url))
        status = routes["heads"].get(url, 404)
        ctype = "application/x-zip-compressed" if status == 200 else "text/html"
        return FakeResponse(status, url=url, content_type=ctype)

    def get(url, **kw):
        calls.append(("GET", url))
        name = routes["pages"].get(url)
        if name is None:
            return FakeResponse(404, url=url)
        return FakeResponse(200, (FIXTURES / name).read_text(), url=url)

    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get, head=head))
    monkeypatch.setattr(nbmg, "_CRAWL_DELAY", 0)
    return routes, calls


@pytest.mark.parametrize(
    "url, expected",
    [
        (
            "https://pubs.nbmg.unr.edu/CDP-Geol-Yerington-district-p/m077z.htm",
            ("m", "m077", "z"),
        ),
        (
            "https://pubs.nbmg.unr.edu/CDP-Geol-Little-Horse-Canyon-p/fs020z.htm",
            ("fs", "fs020", "z"),
        ),
        (
            "https://pubs.nbmg.unr.edu/ProductDetails.asp?ProductCode=OF1998-07z",
            ("of", "of1998-07", "z"),
        ),
        (
            "https://pubs.nbmg.unr.edu/ProductDetails.asp?ProductCode=M184z",
            ("m", "m184", "z"),
        ),
        (
            "https://pubs.nbmg.unr.edu/Geol-NV-part-Boulder-Canyon-p/of2023-03.htm",
            ("of", "of2023-03", ""),
        ),
        (
            "https://pubs.nbmg.unr.edu/SOFT_Gold_deposits_Carlin_trend_p/b111y.htm",
            ("b", "b111", "y"),
        ),
        ("https://pubs.nbmg.unr.edu/Some-map-p/m150a.htm", ("m", "m150a", "")),
        ("https://pubs.nbmg.unr.edu/category_s/1845.htm", None),
        ("https://pubs.nbmg.unr.edu/", None),
    ],
)
def test_parse_product_code(url, expected):
    assert parse_product_code(url) == expected


@pytest.mark.parametrize(
    "url, ok",
    [
        ("https://pubs.nbmg.unr.edu/CDP-Geol-Yerington-district-p/m077z.htm", True),
        ("https://pubs.nbmg.unr.edu/ProductDetails.asp?ProductCode=M184z", True),
        ("https://pubs.nbmg.unr.edu/category_s/1845.htm", False),
        # Direct freedownloads links are left to DirectFileResolver.
        ("https://data.nbmg.unr.edu/public/freedownloads/m/m077.zip", False),
        ("https://example.com/CDP-x-p/m077z.htm", False),
    ],
)
def test_matches(url, ok):
    assert NbmgResolver().matches(url) is ok


def test_cdp_page_maps_to_free_zip_without_touching_store(fake_http):
    routes, calls = fake_http
    routes["heads"][FREE + "m/m077.zip"] = 200
    cands = list(
        NbmgResolver().resolve(
            "https://pubs.nbmg.unr.edu/CDP-Geol-Yerington-district-p/m077z.htm"
        )
    )
    assert [(c.url, c.file_type, c.resolver) for c in cands] == [
        (FREE + "m/m077.zip", "zip", "nbmg")
    ]
    assert calls == [("HEAD", FREE + "m/m077.zip")]


def test_product_details_url(fake_http):
    routes, _ = fake_http
    routes["heads"][FREE + "of/of1998-07.zip"] = 200
    cands = list(
        NbmgResolver().resolve(
            "https://pubs.nbmg.unr.edu/ProductDetails.asp?ProductCode=OF1998-07z"
        )
    )
    assert [c.url for c in cands] == [FREE + "of/of1998-07.zip"]


def test_falls_back_to_links_on_store_page(fake_http):
    # Pretend the derived path misses; the base page links the real files.
    routes, calls = fake_http
    url = "https://pubs.nbmg.unr.edu/Geol-Gordon-Creek-quad-p/m188.htm"
    routes["pages"][url] = "m188.htm"
    cands = list(NbmgResolver().resolve(url))
    assert [(c.url, c.file_type) for c in cands] == [
        (FREE + "m/m188.zip", "zip"),
        (FREE + "geospatial-pdf/M188_plate.pdf", "pdf"),
    ]
    assert calls == [("HEAD", FREE + "m/m188.zip"), ("GET", url)]


def test_bulletin_without_free_download_is_paywalled(fake_http):
    routes, calls = fake_http
    cdp = "https://pubs.nbmg.unr.edu/CDP_Geol_and_minl_Antler_Peak_p/b109z.htm"
    base = "https://pubs.nbmg.unr.edu/Geol_mineral_Antler_Peak_p/b109.htm"
    routes["pages"][cdp] = "b109z.htm"
    routes["pages"][base] = "b109.htm"
    with pytest.raises(
        NbmgPaywalled, match=r"B109: no free download.*\$30\.00 / \$18\.00"
    ) as exc:
        list(NbmgResolver().resolve(cdp))
    assert calls == [("HEAD", FREE + "b/b109.zip"), ("GET", cdp), ("GET", base)]
    # #9: the page and record get 'paywalled', not 'unreachable'.
    outcome = classify_exception(exc.value, cdp)
    assert (outcome.status, outcome.evidence_url) == ("paywalled", cdp)
    assert outcome.reason.startswith("B109: no free download")


def test_dispatch_records_paywalled(fake_http):
    from links import resolve_links

    routes, _ = fake_http
    cdp = "https://pubs.nbmg.unr.edu/CDP_Geol_and_minl_Antler_Peak_p/b109z.htm"
    routes["pages"][cdp] = "b109z.htm"
    routes["pages"]["https://pubs.nbmg.unr.edu/Geol_mineral_Antler_Peak_p/b109.htm"] = (
        "b109.htm"
    )
    d = resolve_links.dispatch(cdp)
    assert (d.status, d.resolver, d.candidates) == ("paywalled", "nbmg", [])


def test_curated_links_cover_the_no_link_records():
    from links import add_curated_links

    rows = [r for r in add_curated_links.load_rows() if r["source"] == "nevada_bmg.csv"]
    assert {r["ngmdb_id"] for r in rows} == {119037, 26345}
    codes = {r["ngmdb_id"]: parse_product_code(r["url"]) for r in rows}
    assert codes == {119037: ("of", "of2024-01", ""), 26345: ("b", "b092", "")}
    assert all(NbmgResolver().matches(r["url"]) for r in rows)


def test_scan_store_page_finds_base_page_and_price():
    html = (FIXTURES / "b109z.htm").read_text()
    page = scan_store_page(html, "https://pubs.nbmg.unr.edu/CDP_x_p/b109z.htm", "b109")
    assert page["free"] == []
    assert (
        page["base_page"]
        == "https://pubs.nbmg.unr.edu/Geol_mineral_Antler_Peak_p/b109.htm"
    )
    assert page["price"] == "30.00"
    assert "COMPLETE DIGITAL PRODUCT WITH GIS" in page["title"]


def test_head_errors_other_than_missing_propagate(fake_http):
    routes, _ = fake_http
    routes["heads"][FREE + "m/m077.zip"] = 500
    with pytest.raises(RuntimeError, match="HTTP 500"):
        list(
            NbmgResolver().resolve(
                "https://pubs.nbmg.unr.edu/CDP-Geol-Yerington-district-p/m077z.htm"
            )
        )
