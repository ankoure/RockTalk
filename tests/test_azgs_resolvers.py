"""Tests for the DSpace 7 and AZLibrary resolvers (issue #15).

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

from ngmdb.resolvers import azlibrary, dspace7
from ngmdb.resolvers.azlibrary import AZLibraryItemUnavailable, AZLibraryResolver
from ngmdb.resolvers.dspace7 import (
    DSpace7Resolver,
    DSpaceItemUnavailable,
    parse_item_ref,
    select_bitstreams,
)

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

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def install(monkeypatch, module, routes):
    """routes: {url (with ?query): body} where body is a fixture path,
    inline data, or a (status, body) tuple. Unknown URLs return 404."""
    calls = []

    def get(url, params=None, timeout=None, allow_redirects=True):
        key = f"{url}?{urlencode(params)}" if params else url
        calls.append(key)
        entry = routes.get(key, (404, None))
        status, body = entry if isinstance(entry, tuple) else (200, entry)
        if isinstance(body, str):
            body = load(body)
        return FakeResponse(status, body)

    monkeypatch.setattr(module.requests, "get", get)
    return calls


def dspace_routes(**overrides):
    routes = {
        f"{AZ_API}/pid/find?id=hdl%3A10150%2F630944": "dspace/item_630944.json",
        f"{AZ_API}/core/items/{ITEM_UUID}": "dspace/item_630944.json",
        f"{AZ_API}/core/items/{ITEM_UUID}/bundles?size=100": "dspace/bundles_630944.json",
        f"{AZ_API}/core/bundles/{ORIGINAL}/bitstreams?size=100": "dspace/bitstreams_original_630944.json",
        f"{AZ_API}/core/bundles/{TEXT}/bitstreams?size=100": "dspace/bitstreams_text_630944.json",
    }
    routes.update(overrides)
    return routes


# --- DSpace 7 -----------------------------------------------------------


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
        ("http://hdl.handle.net/10150/630944", False),  # followed first, then matched
    ],
)
def test_dspace_matches(url, ok):
    assert DSpace7Resolver().matches(url) is ok


def test_parse_item_ref():
    assert parse_item_ref("https://repository.arizona.edu/handle/10150/630944?show=full") == (
        "handle",
        "10150/630944",
    )
    assert parse_item_ref(f"https://x/entities/publication/{ITEM_UUID.upper()}") == ("uuid", ITEM_UUID)


def test_dspace_handle_yields_original_then_text(monkeypatch):
    calls = install(monkeypatch, dspace7, dspace_routes())
    cands = list(DSpace7Resolver().resolve("https://repository.arizona.edu/handle/10150/630944"))

    assert calls[0] == f"{AZ_API}/pid/find?id=hdl%3A10150%2F630944"
    # THUMBNAIL bundle is never listed.
    assert not any("210fa9a9" in c for c in calls)

    names = {
        b["_links"]["content"]["href"]: b["name"]
        for f in ("bitstreams_original_630944.json", "bitstreams_text_630944.json")
        for b in load(f"dspace/{f}")["_embedded"]["bitstreams"]
    }
    got = [(names[c.url], c.file_type) for c in cands]
    assert got[:6] == [
        ("DGM-21 Plate(PDF) v.3.pdf", "pdf"),
        ("DGM-21 Report(PDF) v.3.pdf", "pdf"),
        ("KMZ.zip", "zip"),
        ("OroValley.zip", "zip"),
        ("simple.zip", "zip"),
        ("ncgmp09.zip", "zip"),
    ]
    assert [n for n, _ in got[6:]] == [
        "oro_valley_layout.pdf.txt",
        "DGM-21_v.3.pdf.txt",
        "DGM-21 Plate(PDF) v.3.pdf.txt",
        "DGM-21 Report(PDF) v.3.pdf.txt",
    ]
    assert {t for _, t in got[6:]} == {"txt"}
    assert all(c.url.endswith("/content") for c in cands)
    assert {c.resolver for c in cands} == {"dspace7"}


def test_dspace_uuid_url(monkeypatch):
    calls = install(monkeypatch, dspace7, dspace_routes())
    cands = list(DSpace7Resolver().resolve(f"https://repository.arizona.edu/items/{ITEM_UUID}"))
    assert calls[0] == f"{AZ_API}/core/items/{ITEM_UUID}"
    assert len(cands) == 10


def test_dspace_follows_bitstream_pagination(monkeypatch):
    page = load("dspace/bitstreams_original_630944.json")
    bitstreams = page["_embedded"]["bitstreams"]
    nxt = f"{AZ_API}/core/bundles/{ORIGINAL}/bitstreams?page=1&size=3"
    first = {"_embedded": {"bitstreams": bitstreams[:3]}, "_links": {"next": {"href": nxt}}}
    second = {"_embedded": {"bitstreams": bitstreams[3:]}, "_links": {}}
    install(
        monkeypatch,
        dspace7,
        dspace_routes(
            **{
                f"{AZ_API}/core/bundles/{ORIGINAL}/bitstreams?size=100": first,
                nxt: second,
                f"{AZ_API}/core/bundles/{TEXT}/bitstreams?size=100": {"_embedded": {"bitstreams": []}},
            }
        ),
    )
    cands = list(DSpace7Resolver().resolve("https://repository.arizona.edu/handle/10150/630944"))
    assert len(cands) == 6


def test_dspace_unknown_handle_raises(monkeypatch):
    install(monkeypatch, dspace7, {})
    with pytest.raises(DSpaceItemUnavailable, match=r"handle 10150/999 not found \(HTTP 404\)"):
        list(DSpace7Resolver().resolve("https://repository.arizona.edu/handle/10150/999"))


def test_dspace_withdrawn_item_raises(monkeypatch):
    item = load("dspace/item_630944.json")
    item["withdrawn"] = True
    install(monkeypatch, dspace7, dspace_routes(**{f"{AZ_API}/pid/find?id=hdl%3A10150%2F630944": item}))
    with pytest.raises(DSpaceItemUnavailable, match="withdrawn"):
        list(DSpace7Resolver().resolve("https://repository.arizona.edu/handle/10150/630944"))


def test_dspace_no_kept_bundles_raises(monkeypatch):
    bundles = load("dspace/bundles_630944.json")
    bundles["_embedded"]["bundles"] = [
        b for b in bundles["_embedded"]["bundles"] if b["name"] == "THUMBNAIL"
    ]
    install(
        monkeypatch,
        dspace7,
        dspace_routes(**{f"{AZ_API}/core/items/{ITEM_UUID}/bundles?size=100": bundles}),
    )
    with pytest.raises(DSpaceItemUnavailable, match="no files in ORIGINAL/TEXT"):
        list(DSpace7Resolver().resolve("https://repository.arizona.edu/handle/10150/630944"))


def test_select_bitstreams_drops_missing_links_and_other_bundles():
    bs = lambda n, href=True: {"name": n, "_links": {"content": {"href": f"u/{n}"}} if href else {}}
    got = select_bitstreams(
        {"TEXT": [bs("a.txt")], "LICENSE": [bs("license.txt")], "ORIGINAL": [bs("b.zip"), bs("c", False)]}
    )
    assert [b["name"] for b in got] == ["b.zip", "a.txt"]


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
    calls = install(monkeypatch, azlibrary, {AZLIB_META: "azlibrary/metadata_ADGM-1726675994158-938.json"})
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


def test_azlibrary_unknown_collection_raises(monkeypatch):
    install(monkeypatch, azlibrary, {})
    with pytest.raises(AZLibraryItemUnavailable, match="not found"):
        list(AZLibraryResolver().resolve("https://library.azgs.arizona.edu/item/ADGM-0000-000"))


def test_azlibrary_private_or_empty_raises(monkeypatch):
    meta = load("azlibrary/metadata_ADGM-1726675994158-938.json")
    meta["data"]["metadata"]["private"] = True
    install(monkeypatch, azlibrary, {AZLIB_META: meta})
    with pytest.raises(AZLibraryItemUnavailable, match="private"):
        list(AZLibraryResolver().resolve(AZLIB_ITEM))

    meta["data"]["metadata"].update(private=False, files=[])
    with pytest.raises(AZLibraryItemUnavailable, match="lists no files"):
        list(AZLibraryResolver().resolve(AZLIB_ITEM))
