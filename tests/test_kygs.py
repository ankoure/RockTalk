"""Tests for the Kentucky GS publication resolver.

tests/fixtures/kygs/publication_5362.json is a saved (trimmed) response
from kgs.uky.edu/dpub/items/publications/5362 (2026-12-12).
"""

import json
from pathlib import Path

import pytest

from fakes import FakeResponse
from rocktalk.resolvers import kygs
from rocktalk.resolvers.base import FollowUrl
from rocktalk.resolvers.kygs import (
    KygsPublicationUnavailable,
    KygsResolver,
    publication_id,
    select_files,
)
from rocktalk.triage import Unresolvable, classify_exception

FIXTURES = Path(__file__).parent / "fixtures" / "kygs"
MOREINFO = "https://kgs.uky.edu/kygeode/services/pubs/moreinfo.asp?id=5183"
PUB = "https://kgs.uky.edu/kygeode/services/pubs/pub.htm?id=5362"
ZIP = "https://kgs.uky.edu/kgsweb/download/dvgqdata/dvgqs/allensville.zip"


def fixture():
    return json.loads((FIXTURES / "publication_5362.json").read_text())


def install(monkeypatch, publications, redirects=None):
    """publications: {id: API body | (status, body)}. redirects:
    {moreinfo url: final url | status}. Returns the list of URLs fetched."""
    calls = []
    redirects = redirects or {}

    def get(url, params=None, **kw):
        calls.append(url)
        if url.startswith(kygs._API):
            assert params == {"fields[]": ["*", "pockets.*"]}
            entry = publications.get(url[len(kygs._API) :], (404, {}))
            status, body = entry if isinstance(entry, tuple) else (200, entry)
            return FakeResponse(url, status_code=status, payload=body)
        final = redirects.get(url, 404)
        if isinstance(final, int):
            return FakeResponse(url, status_code=final)
        return FakeResponse(final, "<html></html>")

    class Session:
        pass

    s = Session()
    s.get = get
    monkeypatch.setattr(kygs, "session", lambda: s)
    monkeypatch.setattr(kygs, "_CRAWL_DELAY", 0)
    return calls


def resolve(url):
    return [
        (c.url, c.file_type, c.resolver)
        for c in KygsResolver(permitted=True).resolve(url)
    ]


@pytest.mark.parametrize(
    "url, claimed",
    [
        (MOREINFO, True),
        (PUB, True),
        ("http://kgs.uky.edu/kygeode/services/pubs/moreinfo.asp?id=1", True),
        (ZIP, True),
        ("https://kgs.uky.edu/kygeode/download/x.zip", True),
        # Kansas, and Kentucky pages that are not publications.
        ("https://www.kgs.ku.edu/Publications/OFR/2020/x.pdf", False),
        ("https://kgs.uky.edu/kgsmap/KGSGeoServer/viewer.asp?wkid=4269", False),
        ("https://kgs.uky.edu/kgsweb/main.asp", False),
        ("https://uknowledge.uky.edu/kgs_mc/12", False),
    ],
)
def test_matches(url, claimed):
    assert KygsResolver().matches(url) is claimed


@pytest.mark.parametrize("url", [MOREINFO, PUB, ZIP])
def test_refuses_without_permission(monkeypatch, url):
    def no_network():
        raise AssertionError("must not fetch while robots.txt disallows it")

    monkeypatch.setattr(kygs, "session", no_network)
    monkeypatch.delenv("KYGS_CRAWL_PERMITTED", raising=False)
    with pytest.raises(Unresolvable) as exc:
        list(KygsResolver().resolve(url))
    outcome = classify_exception(exc.value, url)
    assert outcome.status == "blocked"
    assert "robots.txt" in outcome.reason
    assert outcome.evidence_url == "https://kgs.uky.edu/robots.txt"


@pytest.mark.parametrize(
    "value, ok", [("1", True), ("true", True), ("", False), ("0", False)]
)
def test_permission_env_var(monkeypatch, value, ok):
    monkeypatch.setenv("KYGS_CRAWL_PERMITTED", value)
    assert KygsResolver().permitted is ok


def test_publication_id():
    assert publication_id(PUB) == "5362"
    # moreinfo.asp carries an older id: the redirect has to be followed.
    assert publication_id(MOREINFO) is None
    assert publication_id("https://kgs.uky.edu/kygeode/services/pubs/pub.htm") is None


def test_moreinfo_follows_redirect_then_reads_api(monkeypatch):
    calls = install(monkeypatch, {"5362": fixture()}, {MOREINFO: PUB})
    assert resolve(MOREINFO) == [(ZIP, "zip", "kygs")]
    assert calls == [MOREINFO, kygs._API + "5362"]


def test_pub_page_skips_the_redirect(monkeypatch):
    calls = install(monkeypatch, {"5362": fixture()})
    assert resolve(PUB) == [(ZIP, "zip", "kygs")]
    assert calls == [kygs._API + "5362"]


def test_direct_file_when_permitted(monkeypatch):
    calls = install(monkeypatch, {})
    assert resolve(ZIP) == [(ZIP, "zip", "kygs")]
    assert calls == []


def test_select_files_adds_pockets_and_drops_duplicates():
    pub = {
        "url_download": "http://kgs.uky.edu/kgsweb/download/a.zip",
        "pockets": [
            {"url_download": "https://kgs.uky.edu/kgsweb/download/plate1.pdf"},
            {"url_download": "https://kgs.uky.edu/kgsweb/download/a.zip"},
            {"url_download": None},
            17,  # an unexpanded relation
        ],
    }
    assert select_files(pub) == [
        ("https://kgs.uky.edu/kgsweb/download/a.zip", "zip"),
        ("https://kgs.uky.edu/kgsweb/download/plate1.pdf", "pdf"),
    ]


def test_webpage_only_record_is_followed(monkeypatch):
    body = fixture()
    body["data"]["url_download"] = None
    body["data"]["url_webpage"] = "https://uknowledge.uky.edu/kgs_mc/12"
    install(monkeypatch, {"5362": body})
    with pytest.raises(FollowUrl) as exc:
        resolve(PUB)
    assert exc.value.url == "https://uknowledge.uky.edu/kgs_mc/12"
    assert exc.value.step == "kygs_webpage"


def test_record_without_download_is_no_files(monkeypatch):
    body = fixture()
    body["data"]["url_download"] = None
    install(monkeypatch, {"5362": body})
    with pytest.raises(KygsPublicationUnavailable, match="lists no download") as exc:
        resolve(PUB)
    assert classify_exception(exc.value, PUB).status == "no_files"


def test_missing_publication_is_no_files(monkeypatch):
    install(monkeypatch, {})
    with pytest.raises(KygsPublicationUnavailable, match="HTTP 404"):
        resolve(PUB)


def test_redirect_elsewhere_is_no_files(monkeypatch):
    install(monkeypatch, {}, {MOREINFO: "https://kgs.uky.edu/kygeode/services/pubs/"})
    with pytest.raises(KygsPublicationUnavailable, match="not a publication page"):
        resolve(MOREINFO)
