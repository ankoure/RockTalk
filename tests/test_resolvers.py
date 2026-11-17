"""Offline tests for URL canonicalisation and the resolver chain (#8).

HTTP is replaced by FakeSession; nothing here touches the network.
"""

import pytest

import resolve_links
from ngmdb.resolvers import doi, dspace7, handle, http, sniff
from ngmdb.resolvers.base import FileCandidate, Resolver
from ngmdb.resolvers.direct_file import DirectFileResolver, file_type_for
from ngmdb.resolvers.wrappers import is_webmap_only, unwrap_ngmdb_wrapper


class FakeResponse:
    def __init__(self, url, status=200, headers=None, json_data=None, history=None):
        self.url = url
        self.status_code = status
        self.headers = headers or {}
        self._json = json_data
        self.history = history or []

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def close(self):
        pass


class FakeSession:
    """Routes (method, url-prefix) → FakeResponse; records calls."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def _route(self, method, url, params=None):
        self.calls.append((method, url, params))
        for (m, prefix), resp in self.routes.items():
            if m == method and url.startswith(prefix):
                return resp(url, params) if callable(resp) else resp
        return FakeResponse(url, status=404)

    def get(self, url, params=None, **kw):
        return self._route("GET", url, params)

    def head(self, url, **kw):
        return self._route("HEAD", url)


@pytest.fixture
def fake_http(monkeypatch):
    def install(routes):
        s = FakeSession(routes)
        monkeypatch.setattr(http, "_session", s)
        return s

    return install


def handle_api(url_value):
    return FakeResponse(
        "", json_data={"responseCode": 1, "values": [{"index": 1, "type": "URL", "data": {"value": url_value}}]}
    )


# --- wrappers ---------------------------------------------------------------

KGS_WRAPPER = (
    "https://ngmdb.usgs.gov/ngm-bin/count_pub_refs.pl?publisher=KGS"
    "&url=https%3A%2F%2Fkgs.uky.edu%2Fkgsmap%2FKGSGeoServer%2Fviewer.asp%3FstartLeft%3D-85"
    "&refer=http%3A%2F%2F&ref_type=o"
)


def test_unwrap_ngmdb_wrapper():
    assert unwrap_ngmdb_wrapper(KGS_WRAPPER) == "https://kgs.uky.edu/kgsmap/KGSGeoServer/viewer.asp?startLeft=-85"
    assert (
        unwrap_ngmdb_wrapper("https://ngmdb.usgs.gov/ngm-bin/count_pub_refs.pl?url=https%3A%2F%2Fpubs.usgs.gov%2Fimap%2Fi-1420%2Fnj-17%2F")
        == "https://pubs.usgs.gov/imap/i-1420/nj-17/"
    )
    assert unwrap_ngmdb_wrapper("https://ngmdb.usgs.gov/Prodesc/proddesc_1.htm") is None
    assert unwrap_ngmdb_wrapper("https://example.com/count_pub_refs.pl?url=x") is None


def test_kgs_viewer_is_webmap_only(fake_http):
    s = fake_http({})
    out = resolve_links.resolve_page(KGS_WRAPPER, 1)
    assert out.status == "webmap_only"
    assert out.resolved_url.startswith("https://kgs.uky.edu/kgsmap/")
    assert out.chain == [{"step": "unwrap", "url": out.resolved_url}]
    assert out.candidates == [] and out.error is None
    assert s.calls == []  # no network for wrappers or web maps
    assert not is_webmap_only("https://kgs.uky.edu/kgsweb/pubs/foo.pdf")


# --- DOIs and handles ---------------------------------------------------------


def test_doi_from_url():
    assert doi.doi_from_url("https://doi.org/10.14509/29718") == "10.14509/29718"
    assert doi.doi_from_url("http://dx.doi.org/10.3133%2Fi819") == "10.3133/i819"
    assert doi.is_doi("https://doi.org/10.1/x") and not doi.is_doi("https://example.org/10.1/x")
    with pytest.raises(handle.IdentifierError):
        doi.doi_from_url("https://doi.org/")


def test_follow_doi_uses_api_then_redirects(fake_http):
    registered = "http://www.dggs.alaska.gov/pubs/id/29718"
    fake_http({
        ("GET", "https://doi.org/api/handles/10.14509/29718"): handle_api(registered),
        ("HEAD", "http://www.dggs.alaska.gov/"): FakeResponse(
            "https://dggs.alaska.gov/pubs/id/29718",
            history=[
                FakeResponse(registered, status=301),
                FakeResponse("https://www.dggs.alaska.gov/pubs/id/29718", status=301),
            ],
        ),
    })
    chain = []
    assert doi.follow_doi("https://doi.org/10.14509/29718", chain) == "https://dggs.alaska.gov/pubs/id/29718"
    assert chain == [
        {"step": "doi", "url": registered},
        {"step": "redirect", "url": "https://www.dggs.alaska.gov/pubs/id/29718", "status": 301},
        {"step": "redirect", "url": "https://dggs.alaska.gov/pubs/id/29718", "status": 200},
    ]


def test_follow_handle_keeps_registered_url_when_landing_errors(fake_http):
    # repository.arizona.edu /handle/… redirects to an Angular page that 500s.
    fake_http({
        ("GET", "https://hdl.handle.net/api/handles/10150/630944"): handle_api(
            "https://repository.arizona.edu/handle/10150/630944"
        ),
        ("HEAD", "https://repository.arizona.edu/"): FakeResponse("https://repository.arizona.edu/items/x", status=500),
        ("GET", "https://repository.arizona.edu/"): FakeResponse("https://repository.arizona.edu/items/x", status=500),
    })
    chain = []
    registered = "https://repository.arizona.edu/handle/10150/630944"
    assert handle.follow_handle("http://hdl.handle.net/10150/630944", chain) == registered
    # The failed landing is kept in the chain even though the URL isn't used.
    assert chain == [
        {"step": "handle", "url": registered},
        {"step": "redirect", "url": "https://repository.arizona.edu/items/x", "status": 500},
    ]


def test_redirect_network_error_is_recorded(fake_http, monkeypatch):
    fake_http({})

    def boom(*a, **kw):
        raise ConnectionError("Name or service not known")

    monkeypatch.setattr(http._session, "head", boom)
    chain = []
    assert handle.follow_redirects("http://www.geo.umass.edu/x", chain) == "http://www.geo.umass.edu/x"
    assert chain == [{"step": "redirect", "url": "http://www.geo.umass.edu/x", "error": "Name or service not known"}]


def test_wrapped_doi_chain_and_error_keeps_partial_chain(fake_http):
    wrapped = "https://ngmdb.usgs.gov/ngm-bin/count_pub_refs.pl?url=https%3A%2F%2Fdoi.org%2F10.9999%2Fnope"
    fake_http({("GET", "https://doi.org/api/handles/"): FakeResponse("", json_data={"responseCode": 100})})
    out = resolve_links.resolve_page(wrapped, 1)
    assert out.status == "error"
    assert out.chain == [{"step": "unwrap", "url": "https://doi.org/10.9999/nope"}]


def test_unregistered_doi_records_error(fake_http):
    fake_http({("GET", "https://doi.org/api/handles/"): FakeResponse("", json_data={"responseCode": 100})})
    out = resolve_links.resolve_page("https://doi.org/10.9999/nope", 1)
    assert out.status == "error" and out.resolved_url is None
    assert "responseCode=100" in out.error


# --- direct files ------------------------------------------------------------


def test_file_types():
    assert file_type_for("http://x/scan.JPG") == "image"
    assert file_type_for("http://x/scan.png") == "image"
    assert file_type_for("http://x/dem.tif") == "tif"
    assert file_type_for("https://ngmdb.usgs.gov/docs/gis/118545_metadata.zip") == "metadata"
    assert file_type_for("http://x/a.gdb.zip") == "gdb.zip"
    assert file_type_for("http://x/landing") is None
    assert DirectFileResolver().matches("http://snr.unl.edu/maps/scan.jpg")


# --- sniffer -------------------------------------------------------------------


def test_filename_from_disposition():
    f = sniff.filename_from_disposition
    assert f('inline;filename="KMZ.zip"') == "KMZ.zip"
    assert f("attachment; filename=MBMG450_Belt.zip") == "MBMG450_Belt.zip"
    assert f("attachment; filename*=UTF-8''Plate%20v.3.pdf") == "Plate v.3.pdf"
    assert f('attachment; filename="../../etc/passwd"') == "passwd"
    assert f(None) is None and f("inline") is None


def test_classify_response():
    c = sniff.classify_response
    assert c({"Content-Type": "text/html; charset=utf-8"}, "u") == (False, None, None)
    assert c({"Content-Type": "application/zip;charset=UTF-8", "Content-Disposition": 'inline;filename="KMZ.zip"'}, "u") == (True, "zip", "KMZ.zip")
    assert c({"Content-Type": "application/pdf"}, "u") == (True, "pdf", None)
    assert c({"Content-Type": "application/octet-stream"}, "http://x/a.kmz") == (True, "kmz", None)
    assert c({"Content-Type": "application/json"}, "u") == (False, None, None)


@pytest.mark.parametrize("url", [
    "https://www.mbmg.mtech.edu/mbmgcat/public/FileDirector.asp?fn=3848&",
    "https://repository.arizona.edu/server/api/core/bitstreams/7670521c-da56-4bb5-9c1d-cf26a121ebfe/content",
    "https://irma.nps.gov/DataStore/DownloadFile/700406",
    "https://uknowledge.uky.edu/cgi/viewcontent.cgi?article=1008&context=kgs_cr",
    "https://lsu.box.com/s/abc123def",
    "https://www.arcgis.com/sharing/rest/content/items/9cbdcc9d316d462cbc6c8c6714c8570d/data",
    "https://filerequest.conservation.ca.gov/?q=Bakersfield_100k_map.pdf",
])
def test_looks_like_download(url):
    assert sniff.looks_like_download(url)


def test_looks_like_download_rejects_landing_pages():
    assert not sniff.looks_like_download("https://www.mbmg.mtech.edu/mbmgcat/public/ListCitation.asp?pub_id=1")
    assert not sniff.looks_like_download("https://coloradogeologicalsurvey.org/publications/foo/")


def test_sniffer_emits_file_and_falls_back_to_ranged_get(fake_http):
    url = "https://www.mbmg.mtech.edu/mbmgcat/public/FileDirector.asp?fn=3848&"
    s = fake_http({
        ("HEAD", url): FakeResponse(url, status=405),
        ("GET", url): FakeResponse(url, status=206, headers={
            "Content-Type": "application/x-zip-compressed",
            "Content-Disposition": "attachment; filename=MBMG450_Belt.zip",
        }),
    })
    status, name, candidates, _ = resolve_links.dispatch(url)
    assert (status, name) == ("resolved", "sniff")
    assert candidates == [FileCandidate(url=url, file_type="zip", resolver="sniff")]
    assert [c[0] for c in s.calls] == ["HEAD", "GET"]


def test_sniffer_falls_through_to_generic_html_for_html(fake_http, monkeypatch):
    url = "https://coloradogeologicalsurvey.org/publications/of-21-01/"
    fake_http({("HEAD", url): FakeResponse(url, headers={"Content-Type": "text/html"})})
    seen = []

    def fake_generic(self, u):
        seen.append(u)
        yield FileCandidate(url=u + "OF-21-01.zip", file_type="zip", resolver="generic_html")

    monkeypatch.setattr(resolve_links.GenericHtmlResolver, "resolve", fake_generic)
    status, name, candidates, _ = resolve_links.dispatch(url, n_records=1)
    assert (status, name) == ("resolved", "generic_html") and seen == [url]


def test_generic_html_skipped_on_shared_pages(fake_http, monkeypatch):
    url = "https://www.ou.edu/ogs/maps/ogq"
    fake_http({("HEAD", url): FakeResponse(url, headers={"Content-Type": "text/html"})})
    monkeypatch.setattr(resolve_links.GenericHtmlResolver, "resolve", lambda self, u: pytest.fail("ran"))
    status, name, candidates, error = resolve_links.dispatch(url, n_records=21)
    assert (status, name, candidates) == ("shared_page", "generic_html", [])
    assert "21 records" in error


def test_exclusive_resolver_with_no_files_stops_chain(monkeypatch):
    class Empty(Resolver):
        name = "empty"

        def matches(self, url):
            return True

        def resolve(self, url):
            return iter(())

    monkeypatch.setattr(resolve_links, "RESOLVERS", [Empty(), resolve_links.GenericHtmlResolver()])
    assert resolve_links.dispatch("https://x/") == ("no_files", "empty", [], None)


def test_resolver_exception_is_recorded(monkeypatch):
    class Boom(Resolver):
        name = "boom"

        def matches(self, url):
            return True

        def resolve(self, url):
            raise RuntimeError("HTTP 403")
            yield

    monkeypatch.setattr(resolve_links, "RESOLVERS", [Boom()])
    assert resolve_links.dispatch("https://x/") == ("error", "boom", [], "boom: HTTP 403")


# --- DSpace 7 ------------------------------------------------------------------

API = "https://repository.arizona.edu/server/api"
ITEM = "c61ed567-4323-4053-bc3e-06d663801c3c"


def bitstream(uuid, name):
    return {"uuid": uuid, "name": name, "_links": {"content": {"href": f"{API}/core/bitstreams/{uuid}/content"}}}


def bundle(name, bitstreams):
    return {
        "name": name,
        "_links": {"bitstreams": {"href": f"{API}/core/bundles/{name}/bitstreams"}},
        "_embedded": {"bitstreams": {"page": {"totalPages": 1}, "_embedded": {"bitstreams": bitstreams}}},
    }


BUNDLES = {"_embedded": {"bundles": [
    bundle("TEXT", [bitstream("t1", "DGM-21_v.3.pdf.txt")]),
    bundle("THUMBNAIL", [bitstream("th1", "DGM-21_v.3.pdf.jpg")]),
    bundle("ORIGINAL", [
        bitstream("o1", "ncgmp09.zip"),
        bitstream("o2", "DGM-21 Report(PDF) v.3.pdf"),
        bitstream("o3", "README"),
    ]),
]}}


def test_dspace7_matches_hosts():
    r = dspace7.DSpace7Resolver()
    assert r.matches("https://repository.arizona.edu/handle/10150/630944")
    assert r.matches("https://conservancy.umn.edu/items/abc")
    assert r.matches("https://scholarworks.umass.edu/entities/publication/42e70d2d-c2ec-4f88-ba8f-9e3affdf4f0e")
    assert not r.matches("https://arizona.edu/")


def test_dspace7_resolves_handle_to_bitstreams(fake_http):
    s = fake_http({
        ("GET", f"{API}/pid/find"): FakeResponse("", json_data={"uuid": ITEM}),
        ("GET", f"{API}/core/items/{ITEM}/bundles"): FakeResponse("", json_data=BUNDLES),
    })
    got = list(dspace7.DSpace7Resolver().resolve("https://repository.arizona.edu/handle/10150/630944"))
    assert [(c.url.split("/")[-2], c.file_type) for c in got] == [
        ("t1", "text"), ("o1", "zip"), ("o2", "pdf"), ("o3", None),
    ]
    assert s.calls[0] == ("GET", f"{API}/pid/find", {"id": "hdl:10150/630944"})


def test_dspace7_entity_url_and_bitstream_pagination(fake_http):
    item = "42e70d2d-c2ec-4f88-ba8f-9e3affdf4f0e"
    api = "https://scholarworks.umass.edu/server/api"
    b = bundle("ORIGINAL", [bitstream("p0", "a.zip")])
    b["_embedded"]["bitstreams"]["page"]["totalPages"] = 2
    fake_http({
        ("GET", f"{api}/core/items/{item}/bundles"): FakeResponse("", json_data={"_embedded": {"bundles": [b]}}),
        ("GET", f"{api}/core/items/{item}"): FakeResponse("", json_data={"uuid": item}),
        ("GET", f"{API}/core/bundles/ORIGINAL/bitstreams"): FakeResponse(
            "", json_data={"_embedded": {"bitstreams": [bitstream("p1", "b.pdf")]}}
        ),
    })
    got = list(dspace7.DSpace7Resolver().resolve(f"https://scholarworks.umass.edu/entities/publication/{item}"))
    assert [c.file_type for c in got] == ["zip", "pdf"]


def test_dspace7_bitstream_url_passes_through(fake_http):
    s = fake_http({})
    got = list(dspace7.DSpace7Resolver().resolve(
        "https://conservancy.umn.edu/bitstreams/7670521c-da56-4bb5-9c1d-cf26a121ebfe/download"
    ))
    assert got[0].url == "https://conservancy.umn.edu/server/api/core/bitstreams/7670521c-da56-4bb5-9c1d-cf26a121ebfe/content"
    assert s.calls == []


def test_handle_into_dspace7_end_to_end(fake_http):
    fake_http({
        ("GET", "https://hdl.handle.net/api/handles/10150/630944"): handle_api(
            "https://repository.arizona.edu/handle/10150/630944"
        ),
        ("GET", f"{API}/pid/find"): FakeResponse("", json_data={"uuid": ITEM}),
        ("GET", f"{API}/core/items/{ITEM}/bundles"): FakeResponse("", json_data=BUNDLES),
    })
    out = resolve_links.resolve_page("http://hdl.handle.net/10150/630944", 1)
    assert out.status == "resolved"
    assert out.resolved_url == "https://repository.arizona.edu/handle/10150/630944"
    assert out.chain[0] == {"step": "handle", "url": out.resolved_url}
    assert {c.resolver for c in out.candidates} == {"dspace7"}


# --- download size cap -----------------------------------------------------------


class StreamResponse(FakeResponse):
    def __init__(self, url, headers, chunks):
        super().__init__(url, headers=headers)
        self._chunks = chunks

    def iter_content(self, chunk_size):
        yield from self._chunks

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_download_cap_from_content_length(fake_http, monkeypatch):
    import download_worker as dw

    monkeypatch.setattr(dw, "MAX_DOWNLOAD_BYTES", 10)
    url = "https://ngmdb.usgs.gov/docs/gis/USGS_DR-1210_full-db_V2.zip"
    fake_http({("GET", url): StreamResponse(url, {"Content-Length": "11487984640"}, [])})
    with pytest.raises(dw.TooLarge) as e:
        dw._stream_to_temp(url)
    assert e.value.known and e.value.size == 11487984640


def test_download_cap_while_streaming_and_disposition_name(fake_http, monkeypatch):
    import download_worker as dw

    monkeypatch.setattr(dw, "MAX_DOWNLOAD_BYTES", 10)
    url = f"{API}/core/bitstreams/o1/content"
    fake_http({("GET", url): StreamResponse(url, {}, [b"123456", b"789012"])})
    with pytest.raises(dw.TooLarge) as e:
        dw._stream_to_temp(url)
    assert not e.value.known

    fake_http({("GET", url): StreamResponse(url, {"Content-Disposition": 'inline;filename="ncgmp09.zip"'}, [b"1234"])})
    path, _, size, filename = dw._stream_to_temp(url)
    import os
    os.unlink(path)
    assert (size, filename) == (4, "ncgmp09.zip")
    assert dw._pick_basename(url, filename) == "ncgmp09.zip"


def test_no_redirects_stops_at_registered_url(fake_http):
    registered = "http://www.dggs.alaska.gov/pubs/id/29718"
    s = fake_http({("GET", "https://doi.org/api/handles/10.14509/29718"): handle_api(registered)})
    url, chain = resolve_links.canonicalize("https://doi.org/10.14509/29718", redirects=False)
    assert url == registered
    assert chain == [{"step": "doi", "url": registered}]
    assert [c[1] for c in s.calls] == ["https://doi.org/api/handles/10.14509/29718"]  # publisher never contacted
