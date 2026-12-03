"""Tests for the Wisconsin GNHS catalog resolver (issue #27).

Fixtures in tests/fixtures/wgnhs are saved CKAN package_show responses
from wgnhs.wisc.edu/catalog (2026-11-17).
"""

import json
from pathlib import Path

import pytest

from rocktalk.resolvers import wgnhs
from rocktalk.resolvers.wgnhs import (
    WgnhsPublicationUnavailable,
    WgnhsResolver,
    package_id,
    select_resources,
)
from rocktalk.triage import Unresolvable, classify_exception

FIXTURES = Path(__file__).parent / "fixtures" / "wgnhs"


class FakeResponse:
    def __init__(self, status_code, body=None, url=None):
        self.status_code = status_code
        self._body = body
        self.url = url

    def json(self):
        return json.loads(self._body)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def close(self):
        pass


def install(monkeypatch, packages, redirects=None):
    """packages: {package id: fixture filename | (status, body) | dict}.
    redirects: {doi url: final url} for HEAD requests."""
    calls = []

    def get(url, params=None, timeout=None, **kw):
        assert url == wgnhs._API
        pkg = params["id"]
        calls.append(pkg)
        entry = packages.get(pkg, (404, {"success": False}))
        status, body = entry if isinstance(entry, tuple) else (200, entry)
        if isinstance(body, str):
            body = (FIXTURES / body).read_text()
        else:
            body = json.dumps(body)
        return FakeResponse(status, body)

    def head(url, allow_redirects=True, timeout=None):
        return FakeResponse(200, url=(redirects or {}).get(url, url))

    class FakeSession:
        pass

    fake = FakeSession()
    fake.get, fake.head = get, head
    monkeypatch.setattr(wgnhs, "session", lambda: fake)
    return calls


def resolve(url, permitted=True):
    return [
        (c.url, c.file_type, c.resolver) for c in WgnhsResolver(permitted).resolve(url)
    ]


def res(url, **kw):
    return {"url": url, **kw}


@pytest.mark.parametrize(
    "url, ok",
    [
        ("https://wgnhs.wisc.edu/catalog/publication/000316", True),
        ("https://wgnhs.wisc.edu/catalog/publication/001019/resource/m513", True),
        ("https://doi.org/10.54915/jpzs9081", True),
        ("http://dx.doi.org/10.54915/jkkg8792", True),
        ("https://doi.org/10.5066/P9XXXX", False),  # USGS DOI: not ours
        ("https://wgnhs.wisc.edu/maps-data/", False),
        (
            "https://data.wgnhs.wisc.edu/pubshare/IC66.pdf",
            True,
        ),  # claimed so direct_file can't fetch it
        ("https://example.com/catalog/publication/000316", False),
    ],
)
def test_matches(url, ok):
    assert WgnhsResolver().matches(url) is ok


def test_package_id():
    assert package_id("https://wgnhs.wisc.edu/catalog/publication/000316") == "000316"
    assert (
        package_id(
            "https://wgnhs.wisc.edu/catalog/publication/001019/resource/m513?x=1"
        )
        == "001019"
    )
    assert package_id("https://wgnhs.wisc.edu/catalog/") is None


def test_juneau_package(monkeypatch):
    calls = install(monkeypatch, {"000316": "package_000316.json"})
    out = resolve("https://wgnhs.wisc.edu/catalog/publication/000316")
    assert calls == ["000316"]
    assert out == [
        ("https://data.wgnhs.wisc.edu/pubshare/IC66.pdf", "pdf", "wgnhs"),
        ("https://data.wgnhs.wisc.edu/pubshare/IC66-dataset01-v2.zip", "zip", "wgnhs"),
        ("https://data.wgnhs.wisc.edu/pubshare/IC66-plate01.pdf", "pdf", "wgnhs"),
        ("https://data.wgnhs.wisc.edu/pubshare/IC66-plate02.pdf", "pdf", "wgnhs"),
    ]


def test_doi_follows_redirect_to_package(monkeypatch):
    doi = "https://doi.org/10.54915/jpzs9081"
    calls = install(
        monkeypatch,
        {
            "001019": {
                "success": True,
                "result": {
                    "resources": [
                        res("https://data.wgnhs.wisc.edu/pubshare/M513.pdf"),
                        res("https://data.wgnhs.wisc.edu/pubshare/M513-dataset01.zip"),
                    ]
                },
            }
        },
        redirects={
            doi: "https://wgnhs.wisc.edu/catalog/publication/001019/resource/m513"
        },
    )
    out = resolve(doi)
    assert calls == ["001019"]
    assert [u for u, _, _ in out] == [
        "https://data.wgnhs.wisc.edu/pubshare/M513.pdf",
        "https://data.wgnhs.wisc.edu/pubshare/M513-dataset01.zip",
    ]


def test_select_keeps_newest_dataset_version():
    base = "https://data.wgnhs.wisc.edu/pubshare/"
    out = select_resources(
        [
            res(base + "IC66-dataset01.zip"),
            res(base + "IC66-dataset01-v2.zip"),
            res(base + "IC66-dataset02.zip"),
            res(base + "IC66.pdf"),
            res(base + "IC66.pdf"),  # duplicate
            res("https://wgnhs.wisc.edu/catalog/publication/000316"),  # no extension
            res(""),
            {"url": None},
        ]
    )
    assert [u.rsplit("/", 1)[-1] for u, _ in out] == [
        "IC66-dataset01-v2.zip",
        "IC66-dataset02.zip",
        "IC66.pdf",
    ]


def test_missing_package_raises(monkeypatch):
    install(monkeypatch, {})
    with pytest.raises(WgnhsPublicationUnavailable, match="not found"):
        resolve("https://wgnhs.wisc.edu/catalog/publication/999999")


def test_package_without_files_raises(monkeypatch):
    install(
        monkeypatch,
        {
            "000001": {
                "success": True,
                "result": {
                    "resources": [
                        res("https://wgnhs.wisc.edu/some/landing/page"),
                    ]
                },
            }
        },
    )
    with pytest.raises(WgnhsPublicationUnavailable, match="none downloadable"):
        resolve("https://wgnhs.wisc.edu/catalog/publication/000001")


def test_doi_landing_elsewhere_raises(monkeypatch):
    doi = "https://doi.org/10.54915/abcd1234"
    install(monkeypatch, {}, redirects={doi: "https://wgnhs.wisc.edu/maps-data/"})
    with pytest.raises(WgnhsPublicationUnavailable, match="not a catalog publication"):
        resolve(doi)


@pytest.mark.parametrize(
    "url, robots",
    [
        (
            "https://wgnhs.wisc.edu/catalog/publication/000316",
            "https://wgnhs.wisc.edu/robots.txt",
        ),
        ("https://doi.org/10.54915/jpzs9081", "https://wgnhs.wisc.edu/robots.txt"),
        (
            "https://data.wgnhs.wisc.edu/pubshare/IC66-dataset01-v2.zip",
            "https://data.wgnhs.wisc.edu/robots.txt",
        ),
    ],
)
def test_refuses_without_permission(monkeypatch, url, robots):
    def no_network():
        raise AssertionError("must not fetch while robots.txt disallows it")

    monkeypatch.setattr(wgnhs, "session", no_network)
    monkeypatch.delenv("WGNHS_CRAWL_PERMITTED", raising=False)
    with pytest.raises(Unresolvable) as exc:
        list(WgnhsResolver().resolve(url))
    # Triage (#9) reports it as blocked, with robots.txt as the evidence.
    outcome = classify_exception(exc.value, url)
    assert outcome.status == "blocked"
    assert "robots.txt" in outcome.reason
    assert outcome.evidence_url == robots


def test_unavailable_package_is_no_files():
    outcome = classify_exception(
        WgnhsPublicationUnavailable("package 1 lists 0 resource(s)"), "u"
    )
    assert outcome.status == "no_files"


@pytest.mark.parametrize(
    "value, ok", [("1", True), ("true", True), ("", False), ("0", False)]
)
def test_permission_env_var(monkeypatch, value, ok):
    monkeypatch.setenv("WGNHS_CRAWL_PERMITTED", value)
    assert WgnhsResolver().permitted is ok


def test_direct_pubshare_file_when_permitted():
    url = "https://data.wgnhs.wisc.edu/pubshare/IC66-dataset01-v2.zip"
    assert resolve(url) == [(url, "zip", "wgnhs")]
