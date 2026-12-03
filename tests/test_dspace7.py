"""Tests for the shared DSpace 7 resolver (issue #19, Minnesota GS).

Fixtures in tests/fixtures/dspace7 are saved responses from
conservancy.umn.edu/server/api (2026-11-17):

- 11299/60085: S-1 Quaternary geology (zip + scanned PDF, 1-byte TEXT)
- 11299/256920: C-55 Otter Tail County atlas (6 plates + 1.8 GB DVD zip)
"""

import copy
import json
from pathlib import Path

import pytest

from rocktalk.resolvers import dspace7
from rocktalk.resolvers.dspace7 import (
    DSpace7Resolver,
    DSpaceItemUnavailable,
    file_type_for,
    parse_target,
)

FIXTURES = Path(__file__).parent / "fixtures" / "dspace7"
API = "https://conservancy.umn.edu/server/api"
S1_UUID = "3ea19cd3-7737-4375-832e-2659c57d6587"
C55_UUID = "cb74bca6-926b-490d-8237-0c46c0b76a10"
C55_ORIGINAL = "a22f5b89-f3e0-4f19-a2d5-c6cd9aacd987"


def load(name):
    return json.loads((FIXTURES / name).read_text())


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body
        self.headers = {}
        self.content = json.dumps(body).encode()

    def json(self):
        return copy.deepcopy(self._body)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def bundles_url(uuid):
    return f"{API}/core/items/{uuid}/bundles?embed=bitstreams/accessStatus&size=100"


def default_routes():
    return {
        f"{API}/pid/find?id=hdl:11299/60085": load("umn_item_60085.json"),
        f"{API}/pid/find?id=hdl:11299/256920": load("umn_item_256920.json"),
        f"{API}/core/items/{S1_UUID}": load("umn_item_60085.json"),
        bundles_url(S1_UUID): load("umn_bundles_60085.json"),
        bundles_url(C55_UUID): load("umn_bundles_256920.json"),
    }


def resolve(monkeypatch, url, routes=None):
    routes = default_routes() if routes is None else routes
    calls = []

    class FakeSession:
        def get(self, u, timeout=None, headers=None):
            calls.append(u)
            entry = routes.get(u, (404, None))
            status, body = entry if isinstance(entry, tuple) else (200, entry)
            return FakeResponse(status, body)

    fake = FakeSession()
    monkeypatch.setattr(dspace7, "session", lambda: fake)
    return list(DSpace7Resolver().resolve(url)), calls


def bitstream_ids(candidates):
    return [c.url.split("/bitstreams/")[1].split("/")[0] for c in candidates]


@pytest.mark.parametrize(
    "url, expected",
    [
        (
            "https://conservancy.umn.edu/handle/11299/60085",
            (API, "handle", "11299/60085"),
        ),
        (
            "http://conservancy.umn.edu/handle/11299/60085/",
            (API, "handle", "11299/60085"),
        ),
        ("https://hdl.handle.net/11299/256920", (API, "handle", "11299/256920")),
        (
            "http://hdl.handle.net/11299/256920?locatt=view",
            (API, "handle", "11299/256920"),
        ),
        (f"https://conservancy.umn.edu/items/{S1_UUID}", (API, "item", S1_UUID)),
        (
            f"https://conservancy.umn.edu/entities/publication/{S1_UUID.upper()}",
            (API, "item", S1_UUID),
        ),
        ("https://hdl.handle.net/2027.42/12345", None),  # prefix not registered
        ("https://conservancy.umn.edu/search?query=geology", None),
        ("https://conservancy.umn.edu/server/api/core/bitstreams/x/content", None),
        ("https://example.com/handle/11299/60085", None),
    ],
)
def test_parse_target(url, expected):
    assert parse_target(url) == expected
    assert DSpace7Resolver().matches(url) is (expected is not None)


@pytest.mark.parametrize(
    "name, ext",
    [
        ("S1 Extras.zip", "zip"),
        ("umn22618[1].pdf", "pdf"),
        ("plate_1.pdf.txt", "txt"),
        ("Surficial.GDB.ZIP", "gdb.zip"),
        ("mnsg83.e00", "e00"),
        ("README", None),
        (None, None),
    ],
)
def test_file_type_for(name, ext):
    assert file_type_for(name) == ext


def test_s1_emits_original_and_drops_empty_text(monkeypatch):
    out, calls = resolve(monkeypatch, "https://conservancy.umn.edu/handle/11299/60085")

    assert [(c.file_type, c.resolver) for c in out] == [
        ("zip", "dspace7"),
        ("pdf", "dspace7"),
    ]
    assert bitstream_ids(out) == [
        "4b7e0e84-933b-4f1b-b212-a827954e6797",  # S1 Extras.zip
        "13e88427-9938-4375-9aaf-b55c97ec2cb9",  # umn22618[1].pdf
    ]
    assert all(c.url.endswith("/content") for c in out)
    # 1-byte TEXT (scanned PDF), LICENSE and THUMBNAIL are not emitted.
    assert "445a453c-9d22-4fb6-911c-7207a84d0ae3" not in bitstream_ids(out)
    assert calls == [f"{API}/pid/find?id=hdl:11299/60085", bundles_url(S1_UUID)]


def test_c55_via_handle_net_emits_plates_zip_and_text(monkeypatch):
    out, _ = resolve(monkeypatch, "https://hdl.handle.net/11299/256920")

    types = [c.file_type for c in out]
    assert types.count("pdf") == 6
    assert types.count("zip") == 1  # c55_dvd.zip, 1.8 GB
    assert types.count("txt") == 6  # text layer of each plate
    assert len(set(c.url for c in out)) == len(out) == 13


def test_item_uuid_url_skips_pid_lookup(monkeypatch):
    out, calls = resolve(monkeypatch, f"https://conservancy.umn.edu/items/{S1_UUID}")
    assert len(out) == 2
    assert calls[0] == f"{API}/core/items/{S1_UUID}"


def test_paged_bitstreams_are_fetched(monkeypatch):
    routes = default_routes()
    bundles = load("umn_bundles_256920.json")
    original = next(
        b for b in bundles["_embedded"]["bundles"] if b["name"] == "ORIGINAL"
    )
    embedded = original["_embedded"]["bitstreams"]
    page0 = embedded["_embedded"]["bitstreams"][:5]
    embedded["_embedded"]["bitstreams"] = page0
    embedded["page"].update(size=5, totalPages=2)
    routes[bundles_url(C55_UUID)] = bundles

    base = f"{API}/core/bundles/{C55_ORIGINAL}/bitstreams"
    page1 = load("umn_bitstreams_256920_page1.json")
    page1["_links"]["next"] = {"href": f"{base}?page=2"}
    page0_body = {
        "_embedded": {"bitstreams": page0},
        "_links": {"next": {"href": f"{base}?embed=accessStatus&page=1&size=5"}},
    }
    routes[f"{base}?embed=accessStatus&size=100"] = page0_body
    routes[f"{base}?embed=accessStatus&page=1&size=5"] = page1
    routes[f"{base}?page=2"] = {"_embedded": {"bitstreams": []}, "_links": {}}

    out, calls = resolve(monkeypatch, "https://hdl.handle.net/11299/256920", routes)

    assert [c.file_type for c in out].count("zip") == 1  # c55_dvd.zip is on page 1
    assert [c.file_type for c in out].count("pdf") == 6
    assert f"{base}?page=2" in calls


def test_restricted_bitstreams_are_skipped_with_reason(monkeypatch):
    routes = default_routes()
    bundles = load("umn_bundles_60085.json")
    for b in bundles["_embedded"]["bundles"]:
        for bs in b["_embedded"]["bitstreams"]["_embedded"]["bitstreams"]:
            bs["_embedded"]["accessStatus"]["status"] = "embargo"
    routes[bundles_url(S1_UUID)] = bundles

    with pytest.raises(DSpaceItemUnavailable, match=r"S1 Extras\.zip \(embargo\)"):
        resolve(monkeypatch, "https://conservancy.umn.edu/handle/11299/60085", routes)


def test_unknown_handle_raises(monkeypatch):
    with pytest.raises(DSpaceItemUnavailable, match="HTTP 404"):
        resolve(monkeypatch, "https://conservancy.umn.edu/handle/11299/99999999")


def test_non_item_handle_raises(monkeypatch):
    routes = default_routes()
    routes[f"{API}/pid/find?id=hdl:11299/1"] = {"type": "collection", "uuid": "x"}
    with pytest.raises(DSpaceItemUnavailable, match="collection"):
        resolve(monkeypatch, "https://conservancy.umn.edu/handle/11299/1", routes)


def test_resolve_links_routes_handle_without_redirect(monkeypatch):
    from links import resolve_links

    assert (
        resolve_links.RESOLVERS.index(resolve_links.DSPACE7)
        < len(resolve_links.RESOLVERS) - 2
    )
    url = "https://hdl.handle.net/11299/256920"
    # Claimed, so canonicalize() does not follow it to the (403) UI page.
    assert resolve_links.claims_identifier(url)
    assert resolve_links.canonicalize(url) == (url, [])
    first = next(r for r in resolve_links.RESOLVERS if r.matches(url))
    assert first is resolve_links.DSPACE7
