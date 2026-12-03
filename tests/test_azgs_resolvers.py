"""Tests for the DSpace 7 (AZGS) and AZLibrary resolvers (issue #15).

Fixtures are saved API responses (2026-11-17):
- tests/fixtures/dspace: repository.arizona.edu/server/api for
  handle 10150/630944 (Oro Valley, DGM-21 v.3)
- tests/fixtures/azlibrary: data.azgs.arizona.edu/api/v1/metadata for
  ADGM-1726675994158-938 (Duncan quadrangle) and an unknown id
"""

import json
from pathlib import Path
from urllib.parse import urlencode

import pytest
import requests

from rocktalk.resolvers import azlibrary, dspace7, http
from rocktalk.resolvers.azlibrary import AZLibraryItemUnavailable, AZLibraryResolver
from rocktalk.resolvers.dspace7 import (
    DSpace7Resolver,
    DSpaceItemUnavailable,
    parse_target,
)
from rocktalk.settings import USER_AGENT
from rocktalk.triage import Unresolvable, classify_exception

FIXTURES = Path(__file__).parent / "fixtures"
AZ_API = "https://repository.arizona.edu/server/api"
ITEM_UUID = "c61ed567-4323-4053-bc3e-06d663801c3c"
ORIGINAL = "f71815c7-476a-4b2c-a28b-11f9e3bbca5c"
TEXT = "fa3367fe-4f99-4f1a-a1c2-a60e26154370"


def load(rel):
    return json.loads((FIXTURES / rel).read_text())


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body
        self.headers = {}
        self.content = body if isinstance(body, bytes) else json.dumps(body).encode()

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, params=None, timeout=None, allow_redirects=True, headers=None):
        key = f"{url}?{urlencode(params)}" if params else url
        self.calls.append(key)
        entry = self.routes.get(key, (404, None))
        status, body = entry if isinstance(entry, tuple) else (200, entry)
        if isinstance(body, str):
            body = load(body)
        return FakeResponse(status, body)


def install(monkeypatch, module, routes):
    """Point `module.session()` at a fake that serves `routes`.

    routes: {url (with ?query): body} where body is a fixture path,
    inline data, raw bytes, or a (status, body) tuple. Unknown URLs
    return 404. Returns the list of requested URLs.
    """
    fake = FakeSession(routes)
    monkeypatch.setattr(module, "session", lambda: fake)
    return fake.calls


# Apache's plain 403 page, as repository.arizona.edu serves it to the
# python-requests User-Agent (#113).
APACHE_403 = (
    b'<!DOCTYPE HTML PUBLIC "-//IETF//DTD HTML 2.0//EN">\n<html><head>\n'
    b"<title>403 Forbidden</title>\n</head><body>\n<h1>Forbidden</h1>\n"
    b"<p>You don't have permission to access this resource.</p>\n</body></html>\n"
)


class RecordingAdapter(requests.adapters.BaseAdapter):
    """Transport adapter that serves `routes` and keeps every request sent,
    so a test can check the headers that would go over the wire."""

    def __init__(self, routes):
        super().__init__()
        self.routes = routes
        self.sent = []

    def send(self, request, **kwargs):
        self.sent.append(request)
        entry = self.routes.get(request.url, (404, None))
        status, body = entry if isinstance(entry, tuple) else (200, entry)
        if isinstance(body, str):
            body = load(body)
        resp = requests.Response()
        resp.status_code = status
        resp.url = request.url
        resp.request = request
        if isinstance(body, bytes):
            resp._content = body
            resp.headers["Content-Type"] = "text/html"
        else:
            resp._content = json.dumps(body).encode()
            resp.headers["Content-Type"] = "application/json"
        return resp

    def close(self):
        pass


@pytest.fixture
def real_session(monkeypatch):
    """A fresh `http.session()` (crawler headers and all) whose HTTPS
    traffic goes to a RecordingAdapter. Returns a function that installs
    the routes and returns the adapter."""
    monkeypatch.setattr(http, "_session", None)

    def install_routes(routes):
        adapter = RecordingAdapter(routes)
        http.session().mount("https://", adapter)
        return adapter

    return install_routes


BUNDLES_URL = (
    f"{AZ_API}/core/items/{ITEM_UUID}/bundles?embed=bitstreams/accessStatus&size=100"
)


def bitstreams_url(bundle_uuid):
    return f"{AZ_API}/core/bundles/{bundle_uuid}/bitstreams?embed=accessStatus&size=100"


def dspace_routes(**overrides):
    routes = {
        f"{AZ_API}/pid/find?id=hdl:10150/630944": "dspace/item_630944.json",
        f"{AZ_API}/core/items/{ITEM_UUID}": "dspace/item_630944.json",
        BUNDLES_URL: "dspace/bundles_630944.json",
        bitstreams_url(ORIGINAL): "dspace/bitstreams_original_630944.json",
        bitstreams_url(TEXT): "dspace/bitstreams_text_630944.json",
    }
    routes.update(overrides)
    return routes


def names_by_href():
    return {
        b["_links"]["content"]["href"]: b["name"]
        for f in ("bitstreams_original_630944.json", "bitstreams_text_630944.json")
        for b in load(f"dspace/{f}")["_embedded"]["bitstreams"]
    }


# --- DSpace 7 (AZGS on repository.arizona.edu) --------------------------


@pytest.mark.parametrize(
    "url, ok",
    [
        ("https://repository.arizona.edu/handle/10150/630944", True),
        ("http://repository.arizona.edu/handle/10150/630944/", True),
        (f"https://repository.arizona.edu/items/{ITEM_UUID}", True),
        (f"https://scholarworks.umass.edu/entities/publication/{ITEM_UUID}", True),
        ("https://conservancy.umn.edu/handle/11299/59779", True),
        ("https://repository.arizona.edu/", False),
        ("https://example.edu/handle/10150/630944", False),
        # Known handle prefix: resolved through the API, no redirect.
        ("http://hdl.handle.net/10150/630944", True),
    ],
)
def test_dspace_matches(url, ok):
    assert DSpace7Resolver().matches(url) is ok


def test_parse_target():
    assert parse_target(
        "https://repository.arizona.edu/handle/10150/630944?show=full"
    ) == (
        AZ_API,
        "handle",
        "10150/630944",
    )
    assert parse_target(
        f"https://repository.arizona.edu/entities/publication/{ITEM_UUID.upper()}"
    ) == (
        AZ_API,
        "item",
        ITEM_UUID,
    )


def test_dspace_handle_yields_original_and_text(monkeypatch):
    calls = install(monkeypatch, dspace7, dspace_routes())
    cands = list(
        DSpace7Resolver().resolve("https://repository.arizona.edu/handle/10150/630944")
    )

    assert calls[0] == f"{AZ_API}/pid/find?id=hdl:10150/630944"
    # THUMBNAIL bundle's bitstreams are never listed.
    assert not any("210fa9a9" in c for c in calls)

    names = names_by_href()
    got = {names[c.url]: c.file_type for c in cands}
    assert got == {
        "DGM-21 Plate(PDF) v.3.pdf": "pdf",
        "DGM-21 Report(PDF) v.3.pdf": "pdf",
        "KMZ.zip": "zip",
        "OroValley.zip": "zip",
        "simple.zip": "zip",
        "ncgmp09.zip": "zip",
        "oro_valley_layout.pdf.txt": "txt",
        "DGM-21_v.3.pdf.txt": "txt",
        "DGM-21 Plate(PDF) v.3.pdf.txt": "txt",
        "DGM-21 Report(PDF) v.3.pdf.txt": "txt",
    }
    assert all(c.url.endswith("/content") for c in cands)
    assert {c.resolver for c in cands} == {"dspace7"}


def test_dspace_hdl_handle_net_skips_redirect(monkeypatch):
    calls = install(monkeypatch, dspace7, dspace_routes())
    cands = list(DSpace7Resolver().resolve("http://hdl.handle.net/10150/630944"))
    assert calls[0] == f"{AZ_API}/pid/find?id=hdl:10150/630944"
    assert len(cands) == 10


def test_dspace_uuid_url(monkeypatch):
    calls = install(monkeypatch, dspace7, dspace_routes())
    cands = list(
        DSpace7Resolver().resolve(f"https://repository.arizona.edu/items/{ITEM_UUID}")
    )
    assert calls[0] == f"{AZ_API}/core/items/{ITEM_UUID}"
    assert len(cands) == 10


def test_dspace_follows_bitstream_pagination(monkeypatch):
    page = load("dspace/bitstreams_original_630944.json")
    bitstreams = page["_embedded"]["bitstreams"]
    nxt = f"{AZ_API}/core/bundles/{ORIGINAL}/bitstreams?page=1&size=3"
    first = {
        "_embedded": {"bitstreams": bitstreams[:3]},
        "_links": {"next": {"href": nxt}},
    }
    second = {"_embedded": {"bitstreams": bitstreams[3:]}, "_links": {}}
    install(
        monkeypatch,
        dspace7,
        dspace_routes(
            **{
                bitstreams_url(ORIGINAL): first,
                nxt: second,
                bitstreams_url(TEXT): {"_embedded": {"bitstreams": []}},
            }
        ),
    )
    cands = list(
        DSpace7Resolver().resolve("https://repository.arizona.edu/handle/10150/630944")
    )
    assert len(cands) == 6


def test_dspace_unknown_handle_raises(monkeypatch):
    install(monkeypatch, dspace7, {})
    with pytest.raises(
        DSpaceItemUnavailable, match=r"handle 10150/999: item lookup HTTP 404"
    ):
        list(
            DSpace7Resolver().resolve("https://repository.arizona.edu/handle/10150/999")
        )


def test_dspace_withdrawn_item_raises(monkeypatch):
    item = load("dspace/item_630944.json")
    item["withdrawn"] = True
    install(
        monkeypatch,
        dspace7,
        dspace_routes(**{f"{AZ_API}/pid/find?id=hdl:10150/630944": item}),
    )
    with pytest.raises(DSpaceItemUnavailable, match="withdrawn"):
        list(
            DSpace7Resolver().resolve(
                "https://repository.arizona.edu/handle/10150/630944"
            )
        )


def test_dspace_no_kept_bundles_raises(monkeypatch):
    bundles = load("dspace/bundles_630944.json")
    bundles["_embedded"]["bundles"] = [
        b for b in bundles["_embedded"]["bundles"] if b["name"] == "THUMBNAIL"
    ]
    install(monkeypatch, dspace7, dspace_routes(**{BUNDLES_URL: bundles}))
    with pytest.raises(DSpaceItemUnavailable, match="no open ORIGINAL bitstreams"):
        list(
            DSpace7Resolver().resolve(
                "https://repository.arizona.edu/handle/10150/630944"
            )
        )


# --- #113: User-Agent and refusals ----------------------------------------


def test_dspace_requests_carry_crawler_user_agent(real_session):
    adapter = real_session(dspace_routes())
    cands = list(DSpace7Resolver().resolve("http://hdl.handle.net/10150/630944"))
    assert len(cands) == 10  # 6 ORIGINAL + 4 TEXT
    assert len(adapter.sent) == 4  # pid/find, bundles, ORIGINAL and TEXT pages
    for req in adapter.sent:
        assert req.headers["User-Agent"] == USER_AGENT
        assert not req.headers["User-Agent"].startswith("python-requests")
        assert req.headers["Accept"] == "application/json"


@pytest.mark.parametrize(
    "route, what",
    [
        (f"{AZ_API}/pid/find?id=hdl:10150/630944", "handle 10150/630944: item lookup"),
        (BUNDLES_URL, "list bundles"),
    ],
)
def test_dspace_403_is_blocked_not_no_files(real_session, route, what):
    real_session(dspace_routes(**{route: (403, APACHE_403)}))
    url = "https://repository.arizona.edu/handle/10150/630944"
    with pytest.raises(Unresolvable) as excinfo:
        list(DSpace7Resolver().resolve(url))

    outcome = classify_exception(excinfo.value, url)
    assert outcome.status == "blocked"
    assert outcome.http_status == 403
    assert outcome.reason == f"{what}: HTTP 403 Forbidden"
    assert outcome.evidence_url == route


def test_dspace_401_is_login_required(monkeypatch):
    install(
        monkeypatch, dspace7, {f"{AZ_API}/pid/find?id=hdl:10150/630944": (401, b"")}
    )
    with pytest.raises(Unresolvable) as excinfo:
        list(
            DSpace7Resolver().resolve(
                "https://repository.arizona.edu/handle/10150/630944"
            )
        )
    assert excinfo.value.outcome.status == "login_required"


def test_dspace_404_is_still_no_files(monkeypatch):
    install(monkeypatch, dspace7, {})
    url = "https://repository.arizona.edu/handle/10150/999"
    with pytest.raises(DSpaceItemUnavailable) as excinfo:
        list(DSpace7Resolver().resolve(url))
    assert classify_exception(excinfo.value, url).status == "no_files"


# --- AZLibrary ----------------------------------------------------------

AZLIB_ITEM = "https://library.azgs.arizona.edu/item/ADGM-1726675994158-938"
AZLIB_META = f"{azlibrary.API}/metadata/ADGM-1726675994158-938"


@pytest.mark.parametrize(
    "url, ok",
    [
        (AZLIB_ITEM, True),
        (AZLIB_ITEM + "/", True),
        ("https://library.azgs.arizona.edu/", False),
        ("https://azgs.arizona.edu/publications/geologic-map-index", False),
    ],
)
def test_azlibrary_matches(url, ok):
    assert AZLibraryResolver().matches(url) is ok


def test_azlibrary_yields_per_file_urls_gis_first(monkeypatch):
    calls = install(
        monkeypatch,
        azlibrary,
        {AZLIB_META: "azlibrary/metadata_ADGM-1726675994158-938.json"},
    )
    cands = list(AZLibraryResolver().resolve(AZLIB_ITEM))
    assert calls == [AZLIB_META]
    base = f"{azlibrary.API}/collections/ADGM-1726675994158-938/"
    assert [(c.url.removeprefix(base), c.file_type) for c in cands] == [
        ("Duncan.gdb.zip", "zip"),
        ("Duncan.kmz", "kmz"),
        ("Duncan%20Hot%20Well%20Strat%20Sections%20Plate.pdf", "pdf"),
        ("Duncan-pamphlet.pdf", "pdf"),
        ("Duncan.pdf", "pdf"),
        ("Duncan-metadata.xml", "xml"),
    ]
    assert {c.resolver for c in cands} == {"azlibrary"}


def test_azlibrary_requests_carry_crawler_user_agent(real_session):
    adapter = real_session(
        {AZLIB_META: "azlibrary/metadata_ADGM-1726675994158-938.json"}
    )
    assert list(AZLibraryResolver().resolve(AZLIB_ITEM))
    assert [r.headers["User-Agent"] for r in adapter.sent] == [USER_AGENT]


def test_azlibrary_unknown_collection_raises(monkeypatch):
    install(monkeypatch, azlibrary, {})
    with pytest.raises(AZLibraryItemUnavailable, match="not found"):
        list(
            AZLibraryResolver().resolve(
                "https://library.azgs.arizona.edu/item/ADGM-0000-000"
            )
        )


def test_azlibrary_private_or_empty_raises(monkeypatch):
    meta = load("azlibrary/metadata_ADGM-1726675994158-938.json")
    meta["data"]["metadata"]["private"] = True
    install(monkeypatch, azlibrary, {AZLIB_META: meta})
    with pytest.raises(AZLibraryItemUnavailable, match="private"):
        list(AZLibraryResolver().resolve(AZLIB_ITEM))

    meta["data"]["metadata"].update(private=False, files=[])
    with pytest.raises(AZLibraryItemUnavailable, match="lists no files"):
        list(AZLibraryResolver().resolve(AZLIB_ITEM))
