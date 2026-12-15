"""Offline tests for URL canonicalisation and the resolver chain (#8).

HTTP is replaced by FakeSession; nothing here touches the network.
"""

import io
from types import SimpleNamespace

import pytest
import requests

from links import resolve_links
from fakes import FakeResponse
from rocktalk import arcgis_export
from rocktalk.resolvers import (
    arcgis_item,
    azlibrary,
    beg_store,
    cgs,
    colorado_gs,
    dggs,
    dogami,
    doi,
    dspace7,
    esploro,
    fgs,
    gsa_alabama,
    handle,
    http,
    igs,
    indiana_dnr,
    isgs,
    kgs,
    mbmg,
    mdeq,
    mgs,
    mn_dnr_cga,
    nbmg,
    nebraska_csd,
    nmbgmr,
    nps_datastore,
    ogs,
    ojs,
    pa_dcnr,
    scgs,
    sciencebase,
    sdgs,
    sniff,
    ugs,
    usgs_pubs,
    va_energy_store,
    vermont,
    wgnhs,
    wsgs,
)
from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import DirectFileResolver, file_type_for
from rocktalk.resolvers.wrappers import is_webmap_only, unwrap_ngmdb_wrapper
from rocktalk.settings import USER_AGENT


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
        return FakeResponse(url, status_code=404)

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
        "",
        payload={
            "responseCode": 1,
            "values": [{"index": 1, "type": "URL", "data": {"value": url_value}}],
        },
    )


# --- wrappers ---------------------------------------------------------------

KGS_WRAPPER = (
    "https://ngmdb.usgs.gov/ngm-bin/count_pub_refs.pl?publisher=KGS"
    "&url=https%3A%2F%2Fkgs.uky.edu%2Fkgsmap%2FKGSGeoServer%2Fviewer.asp%3FstartLeft%3D-85"
    "&refer=http%3A%2F%2F&ref_type=o"
)


def test_unwrap_ngmdb_wrapper():
    assert (
        unwrap_ngmdb_wrapper(KGS_WRAPPER)
        == "https://kgs.uky.edu/kgsmap/KGSGeoServer/viewer.asp?startLeft=-85"
    )
    assert (
        unwrap_ngmdb_wrapper(
            "https://ngmdb.usgs.gov/ngm-bin/count_pub_refs.pl?url=https%3A%2F%2Fpubs.usgs.gov%2Fimap%2Fi-1420%2Fnj-17%2F"
        )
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
    assert out.candidates == [] and "map viewer" in out.error
    assert s.calls == []  # no network for wrappers or web maps
    assert not is_webmap_only("https://kgs.uky.edu/kgsweb/pubs/foo.pdf")


# --- DOIs and handles ---------------------------------------------------------


def test_doi_from_url():
    assert doi.doi_from_url("https://doi.org/10.14509/29718") == "10.14509/29718"
    assert doi.doi_from_url("http://dx.doi.org/10.3133%2Fi819") == "10.3133/i819"
    assert doi.is_doi("https://doi.org/10.1/x") and not doi.is_doi(
        "https://example.org/10.1/x"
    )
    with pytest.raises(handle.IdentifierError):
        doi.doi_from_url("https://doi.org/")


def test_follow_doi_uses_api_then_redirects(fake_http):
    registered = "http://www.dggs.alaska.gov/pubs/id/29718"
    fake_http(
        {
            ("GET", "https://doi.org/api/handles/10.14509/29718"): handle_api(
                registered
            ),
            ("HEAD", "http://www.dggs.alaska.gov/"): FakeResponse(
                "https://dggs.alaska.gov/pubs/id/29718",
                history=[
                    FakeResponse(registered, status_code=301),
                    FakeResponse(
                        "https://www.dggs.alaska.gov/pubs/id/29718", status_code=301
                    ),
                ],
            ),
        }
    )
    chain = []
    assert (
        doi.follow_doi("https://doi.org/10.14509/29718", chain)
        == "https://dggs.alaska.gov/pubs/id/29718"
    )
    assert chain == [
        {"step": "doi", "url": registered},
        {
            "step": "redirect",
            "url": "https://www.dggs.alaska.gov/pubs/id/29718",
            "status": 301,
        },
        {
            "step": "redirect",
            "url": "https://dggs.alaska.gov/pubs/id/29718",
            "status": 200,
        },
    ]


def test_follow_handle_keeps_registered_url_when_landing_errors(fake_http):
    # repository.arizona.edu /handle/… redirects to an Angular page that 500s.
    fake_http(
        {
            ("GET", "https://hdl.handle.net/api/handles/10150/630944"): handle_api(
                "https://repository.arizona.edu/handle/10150/630944"
            ),
            ("HEAD", "https://repository.arizona.edu/"): FakeResponse(
                "https://repository.arizona.edu/items/x", status_code=500
            ),
            ("GET", "https://repository.arizona.edu/"): FakeResponse(
                "https://repository.arizona.edu/items/x", status_code=500
            ),
        }
    )
    chain = []
    registered = "https://repository.arizona.edu/handle/10150/630944"
    assert (
        handle.follow_handle("http://hdl.handle.net/10150/630944", chain) == registered
    )
    # The failed landing is kept in the chain even though the URL isn't used.
    assert chain == [
        {"step": "handle", "url": registered},
        {
            "step": "redirect",
            "url": "https://repository.arizona.edu/items/x",
            "status": 500,
        },
    ]


def test_redirect_network_error_is_recorded(fake_http, monkeypatch):
    fake_http({})

    def boom(*a, **kw):
        raise ConnectionError("Name or service not known")

    monkeypatch.setattr(http._session, "head", boom)
    chain = []
    assert (
        handle.follow_redirects("http://www.geo.umass.edu/x", chain)
        == "http://www.geo.umass.edu/x"
    )
    assert chain == [
        {
            "step": "redirect",
            "url": "http://www.geo.umass.edu/x",
            "error": "Name or service not known",
        }
    ]


def test_wrapped_doi_chain_and_error_keeps_partial_chain(fake_http):
    wrapped = "https://ngmdb.usgs.gov/ngm-bin/count_pub_refs.pl?url=https%3A%2F%2Fdoi.org%2F10.9999%2Fnope"
    fake_http(
        {
            ("GET", "https://doi.org/api/handles/"): FakeResponse(
                "", payload={"responseCode": 100}
            )
        }
    )
    out = resolve_links.resolve_page(wrapped, 1)
    assert out.status == "dead_link"  # unregistered DOI
    assert out.chain == [{"step": "unwrap", "url": "https://doi.org/10.9999/nope"}]


def test_unregistered_doi_is_dead_link(fake_http):
    fake_http(
        {
            ("GET", "https://doi.org/api/handles/"): FakeResponse(
                "", payload={"responseCode": 100}
            )
        }
    )
    out = resolve_links.resolve_page("https://doi.org/10.9999/nope", 1)
    assert out.status == "dead_link" and out.resolved_url is None
    assert "responseCode=100" in out.error


# --- direct files ------------------------------------------------------------


def test_file_types():
    assert file_type_for("http://x/scan.JPG") == "image"
    assert file_type_for("http://x/scan.png") == "image"
    assert file_type_for("http://x/dem.tif") == "tif"
    assert (
        file_type_for("https://ngmdb.usgs.gov/docs/gis/118545_metadata.zip")
        == "metadata"
    )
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
    assert c(
        {
            "Content-Type": "application/zip;charset=UTF-8",
            "Content-Disposition": 'inline;filename="KMZ.zip"',
        },
        "u",
    ) == (True, "zip", "KMZ.zip")
    assert c({"Content-Type": "application/pdf"}, "u") == (True, "pdf", None)
    assert c({"Content-Type": "application/octet-stream"}, "http://x/a.kmz") == (
        True,
        "kmz",
        None,
    )
    assert c({"Content-Type": "application/json"}, "u") == (False, None, None)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.mbmg.mtech.edu/mbmgcat/public/FileDirector.asp?fn=3848&",
        "https://repository.arizona.edu/server/api/core/bitstreams/7670521c-da56-4bb5-9c1d-cf26a121ebfe/content",
        "https://irma.nps.gov/DataStore/DownloadFile/700406",
        "https://uknowledge.uky.edu/cgi/viewcontent.cgi?article=1008&context=kgs_cr",
        "https://lsu.box.com/s/abc123def",
        "https://www.arcgis.com/sharing/rest/content/items/9cbdcc9d316d462cbc6c8c6714c8570d/data",
    ],
)
def test_looks_like_download(url):
    assert sniff.looks_like_download(url)


def test_cgs_file_request_is_email_only_not_a_download():
    url = "https://filerequest.conservation.ca.gov/?q=Bakersfield_100k_map.pdf"
    assert not sniff.looks_like_download(url)
    assert sniff.email_only_reason(url).startswith("login_required: ")
    assert sniff.email_only_reason("https://www.conservation.ca.gov/cgs/x.pdf") is None


def test_generic_html_records_email_only_links_as_skipped(fake_http):
    """SR 217's page: the downloader stored the file-request form page as
    each 'file' (#18). Such links are now skipped with a login_required reason."""
    page = "https://www.conservation.ca.gov/cgs/publications/sr217"
    body = (
        b'<a href="/cgs/documents/publications/special-reports/sr_217/layer_files.zip">GIS</a>'
        b'<a href="https&#58;//filerequest.conservation.ca.gov/?q=SR_217-REVISED.pdf">Report</a>'
    )

    class Page(FakeResponse):
        def __init__(self):
            super().__init__(page, headers={"Content-Type": "text/html; charset=utf-8"})
            self.raw = io.BytesIO(body)
            self.raw.read = lambda n, decode_content=False, _r=self.raw.read: _r(n)

    fake_http({("GET", page): Page()})
    zip_c, req_c = list(resolve_links.GenericHtmlResolver().resolve(page))
    assert (zip_c.file_type, zip_c.status) == ("zip", "pending")
    assert req_c.url == "https://filerequest.conservation.ca.gov/?q=SR_217-REVISED.pdf"
    assert req_c.status == "skipped" and req_c.reason.startswith("login_required: ")


def test_looks_like_download_rejects_landing_pages():
    assert not sniff.looks_like_download(
        "https://www.mbmg.mtech.edu/mbmgcat/public/ListCitation.asp?pub_id=1"
    )
    assert not sniff.looks_like_download(
        "https://coloradogeologicalsurvey.org/publications/foo/"
    )


def test_sniffer_emits_file_and_falls_back_to_ranged_get(fake_http):
    url = "https://www.mbmg.mtech.edu/mbmgcat/public/FileDirector.asp?fn=3848&"
    s = fake_http(
        {
            ("HEAD", url): FakeResponse(url, status_code=405),
            ("GET", url): FakeResponse(
                url,
                status_code=206,
                headers={
                    "Content-Type": "application/x-zip-compressed",
                    "Content-Disposition": "attachment; filename=MBMG450_Belt.zip",
                },
            ),
        }
    )
    d = resolve_links.dispatch(url)
    assert (d.status, d.resolver) == ("resolved", "sniff")
    assert d.candidates == [FileCandidate(url=url, file_type="zip", resolver="sniff")]
    assert [c[0] for c in s.calls] == ["HEAD", "GET"]


def test_sniffer_falls_through_to_generic_html_for_html(fake_http, monkeypatch):
    url = "https://geology.example.org/publications/of-21-01/"
    fake_http({("HEAD", url): FakeResponse(url, headers={"Content-Type": "text/html"})})
    seen = []

    def fake_generic(self, u):
        seen.append(u)
        yield FileCandidate(
            url=u + "OF-21-01.zip", file_type="zip", resolver="generic_html"
        )

    monkeypatch.setattr(resolve_links.GenericHtmlResolver, "resolve", fake_generic)
    d = resolve_links.dispatch(url, n_records=1)
    assert (d.status, d.resolver) == ("resolved", "generic_html") and seen == [url]


def test_generic_html_files_dropped_on_shared_pages(fake_http, monkeypatch):
    # The page is fetched to diagnose it, but its files are not attached to
    # the 21 records that share it.
    url = "https://geology.example.org/maps/"
    fake_http({("HEAD", url): FakeResponse(url, headers={"Content-Type": "text/html"})})

    def fake_generic(self, u):
        yield FileCandidate(url=u + "a.zip", file_type="zip", resolver="generic_html")

    monkeypatch.setattr(resolve_links.GenericHtmlResolver, "resolve", fake_generic)
    d = resolve_links.dispatch(url, n_records=21)
    assert (d.status, d.resolver, d.candidates) == (
        "needs_catalog_match",
        "generic_html",
        [],
    )
    assert d.error == (
        "shared page linked by 21 record(s); page lists 1 file link(s); "
        "no catalog resolver yet"
    )


def test_exclusive_resolver_with_no_files_stops_chain(monkeypatch):
    class Empty(Resolver):
        name = "empty"

        def matches(self, url):
            return True

        def resolve(self, url):
            return iter(())

    monkeypatch.setattr(
        resolve_links, "RESOLVERS", [Empty(), resolve_links.GenericHtmlResolver()]
    )
    d = resolve_links.dispatch("https://x/")
    assert (d.status, d.resolver, d.candidates, d.error) == (
        "no_files",
        "empty",
        [],
        "resolver empty returned no files",
    )


def test_resolver_exception_is_recorded(monkeypatch):
    class Boom(Resolver):
        name = "boom"

        def matches(self, url):
            return True

        def resolve(self, url):
            raise RuntimeError("HTTP 403")
            yield

    monkeypatch.setattr(resolve_links, "RESOLVERS", [Boom()])
    d = resolve_links.dispatch("https://x/")
    assert (d.status, d.resolver, d.candidates, d.error) == (
        "unreachable",
        "boom",
        [],
        "RuntimeError: HTTP 403",
    )


# --- canonicalize --------------------------------------------------------------


def test_no_redirects_stops_at_registered_url(fake_http):
    registered = "https://maps.example.org/pubs/id/29718"
    s = fake_http(
        {("GET", "https://doi.org/api/handles/10.99999/29718"): handle_api(registered)}
    )
    url, chain = resolve_links.canonicalize(
        "https://doi.org/10.99999/29718", redirects=False
    )
    assert url == registered
    assert chain == [{"step": "doi", "url": registered}]
    assert [c[1] for c in s.calls] == [
        "https://doi.org/api/handles/10.99999/29718"
    ]  # publisher never contacted


def test_claimed_doi_is_not_followed(fake_http):
    # DGGS DOIs (10.14509) are handled by DggsResolver directly.
    s = fake_http({})
    url = "https://doi.org/10.14509/29718"
    assert resolve_links.claims_identifier(url)
    assert resolve_links.canonicalize(url) == (url, [])
    assert s.calls == []


# --- shared session ------------------------------------------------------------


class RecordingAdapter(requests.adapters.BaseAdapter):
    """Transport for a real requests.Session: answers 404 to everything and
    keeps each PreparedRequest, so tests see the headers sent on the wire."""

    def __init__(self):
        super().__init__()
        self.sent = []

    def send(self, request, **kwargs):
        self.sent.append(request)
        r = requests.Response()
        r.status_code = 404
        r.url = request.url
        r.request = request
        r._content = b""
        return r

    def close(self):
        pass


# One HTTP call per resolver that used to call requests.get/head directly
# and so sent python-requests' User-Agent (#113).
SESSION_CALLS = {
    "arcgis_export": lambda: arcgis_export._get_json(
        "https://services.arcgis.com/x/arcgis/rest/services/Geology/FeatureServer",
        {"f": "json"},
    ),
    "arcgis_item": lambda: arcgis_item.fetch_item("36f69dfe9e364c8b99b025cbfbef9a3d"),
    "azlibrary": lambda: list(
        azlibrary.AZLibraryResolver().resolve(
            "https://library.azgs.arizona.edu/item/ofr-21-01"
        )
    ),
    "beg_store": lambda: beg_store.fetch_product(
        "https://store.beg.utexas.edu/geologic-atlas-of-texas/123-ga0001.html"
    ),
    "cgs_get": lambda: cgs._get("https://www.conservation.ca.gov/cgs/rgm/preliminary"),
    "cgs_head": lambda: cgs.CGSDocumentResolver()._status(
        "https://www.conservation.ca.gov/cgs/Documents/Publications/PGM/PGM-08-01.zip"
    ),
    "colorado_gs": lambda: colorado_gs.fetch_publication(
        "https://coloradogeologicalsurvey.org/publications/geologic-map-windsor-quadrangle-larimer-weld-colorado/"
    ),
    "dggs": lambda: list(
        dggs.DggsResolver().resolve("https://dggs.alaska.gov/pubs/id/22081")
    ),
    "dogami": lambda: list(
        dogami.DogamiResolver().resolve(
            "https://pubs.oregon.gov/dogami/gms/GMS-120.zip"
        )
    ),
    "dspace7": lambda: dspace7.DSpace7Resolver()._get_json(
        "https://repository.arizona.edu/server/api/core/items/x", "item lookup"
    ),
    "esploro": lambda: list(
        esploro.EsploroResolver().resolve(
            "https://iro.uiowa.edu/esploro/outputs/report/9983557488102771"
        )
    ),
    "fgs": lambda: fgs.FgsCatalog().listing("MS/"),
    "gsa_alabama": lambda: gsa_alabama.fetch_catalog(),
    "igs": lambda: list(
        igs.IdahoResolver().resolve("https://www.idahogeology.org/product/DWM-200")
    ),
    "indiana_dnr": lambda: indiana_dnr.fetch_catalog(),
    "isgs": lambda: isgs.file_exists(
        "https://chf.isgs.illinois.edu/maps/quad/foo-sg.zip"
    ),
    "kgs": lambda: kgs._get("https://www.kgs.ku.edu/General/Geology/County/abc/"),
    "mgs": lambda: mgs.MGSQuadrangleCatalogResolver().fetch_entries(
        "http://www.mgs.md.gov/publications/data_pages/quadrangle_geo.html"
    ),
    "mn_dnr_cga": lambda: mn_dnr_cga._get(
        "https://files.dnr.state.mn.us/lands_minerals/cga/metadata.html"
    ),
    "nbmg": lambda: nbmg._free_file_exists(
        "https://data.nbmg.unr.edu/public/freedownloads/m/m077.zip"
    ),
    "nebraska_csd_get": lambda: nebraska_csd.fetch_catalog(),
    "nebraska_csd_head": lambda: nebraska_csd.file_exists(
        nebraska_csd.CLEANED_TREE + "Mead/Mead_Quad.pdf"
    ),
    "nmbgmr": lambda: list(
        nmbgmr.NmbgmrResolver().resolve(
            "https://geoinfo.nmt.edu/publications/maps/geologic/ofgm/details.cfml?volume=268"
        )
    ),
    "nps_datastore": lambda: nps_datastore.NpsDataStoreResolver()._get_json(
        "Reference/2170563"
    ),
    "ogs": lambda: ogs._fetch_entries(),
    "ojs": lambda: list(
        ojs.OjsResolver().resolve(
            "https://scholarworks.iu.edu/journals/index.php/ifs/article/view/12345"
        )
    ),
    "pa_dcnr": lambda: list(
        pa_dcnr.PaDcnrResolver().resolve(
            "https://elibrary.dcnr.pa.gov/GetDocument?docId=1752503"
        )
    ),
    "scgs": lambda: scgs.SCGSPublicationsCatalogResolver().fetch_entries(
        "https://www.dnr.sc.gov/geology/publications.html"
    ),
    "sciencebase": lambda: list(
        sciencebase.ScienceBaseResolver().resolve(
            "https://www.sciencebase.gov/catalog/item/5a1b2c3d4e5f6a7b8c9d0e1f"
        )
    ),
    "sdgs": lambda: sdgs.SdgsResolver()._listing("pdf"),
    "ugs": lambda: ugs.UgsPubsResolver().fetch("OFR-586dm"),
    "usgs_pubs_get": lambda: usgs_pubs.UsgsPubsResolver().fetch_record("sim3500"),
    "usgs_pubs_head": lambda: usgs_pubs.UsgsPubsResolver().exists(
        "https://pubs.usgs.gov/sim/3500/sim3500.pdf"
    ),
    "vermont": lambda: list(
        vermont.VermontResolver().resolve(
            "https://dec.vermont.gov/geological-survey/publication-gis/vgs"
        )
    ),
    "wgnhs": lambda: wgnhs.WgnhsResolver()._package("m001"),
    "wsgs": lambda: wsgs.fetch_sheet(),
}


@pytest.mark.parametrize("call", SESSION_CALLS.values(), ids=SESSION_CALLS.keys())
def test_resolver_requests_carry_crawler_user_agent(monkeypatch, call):
    monkeypatch.setattr(http, "_session", None)
    adapter = RecordingAdapter()
    s = http.session()
    s.mount("http://", adapter)
    s.mount("https://", adapter)

    try:
        call()
    except Exception:
        pass  # the adapter answers an empty 404; only the request matters here

    assert adapter.sent
    assert {r.headers["User-Agent"] for r in adapter.sent} == {USER_AGENT}


# Resolvers that can't share http.session(): per-product ASP.NET cookies
# (va_energy_store), a retrying adapter (mbmg), an injectable session (mdeq).
@pytest.mark.parametrize(
    "make",
    [
        mbmg.make_session,
        lambda: mdeq.MDEQResolver().session,
        va_energy_store._new_session,
    ],
    ids=["mbmg", "mdeq", "va_energy_store"],
)
def test_own_sessions_carry_crawler_user_agent(make):
    s = make()
    assert s is not http.session()
    assert s.headers["User-Agent"] == USER_AGENT


def test_mbmg_session_keeps_its_retries():
    retries = mbmg.make_session().get_adapter("https://mbmg.mtech.edu/").max_retries
    assert (retries.total, retries.connect, retries.status) == (4, 4, 2)
    assert 503 in retries.status_forcelist


# --- catalog.match_seeds, catalog.FetchedCatalogResolver ---------------------


def test_match_seeds_gives_every_seed_a_row_and_each_file_once():
    from rocktalk.resolvers.catalog import (
        CatalogMatch,
        SeedRecord,
        candidates_for,
        match_seeds,
    )

    files = {
        "A": [("zip", "https://x/a.zip"), ("pdf", "https://x/shared.pdf")],
        "B": [("pdf", "https://x/shared.pdf"), ("pdf", "https://x/b.pdf")],
    }

    def one(seed):
        key = seed.title
        if key not in files:
            # files given with an unmatched row are not emitted
            stray = candidates_for("Z", [("pdf", "https://x/stray.pdf")], "r")
            return CatalogMatch(seed.seed_page_id, None, reason="no entry"), stray
        return (
            CatalogMatch(seed.seed_page_id, key, method="title"),
            candidates_for(key, files[key], "r"),
        )

    seeds = [SeedRecord(str(i), t, None, None) for i, t in enumerate("A?BA")]
    got = match_seeds(seeds, one)
    assert [(m.seed_page_id, m.status, m.catalog_key) for m in got.matches] == [
        ("0", "matched", "A"),
        ("1", "unmatched", None),
        ("2", "matched", "B"),
        ("3", "matched", "A"),
    ]
    # In seed order; a file two entries list goes to the first.
    assert [(c.url, c.catalog_key) for c in got.candidates] == [
        ("https://x/a.zip", "A"),
        ("https://x/shared.pdf", "A"),
        ("https://x/b.pdf", "B"),
    ]


def test_fetched_catalog_resolver_fetches_once():
    from rocktalk.resolvers.catalog import FetchedCatalogResolver

    calls = []
    r = FetchedCatalogResolver(lambda: calls.append(1) or {"k": "v"})
    assert calls == []
    assert r.catalog() == {"k": "v"} and r.catalog() is r.catalog()
    assert calls == [1]


# --- direct_file.raw_extension, url_extension --------------------------------


@pytest.mark.parametrize(
    "name,want",
    [
        ("Map.PDF", "pdf"),
        ("ofr_2019.gdb.zip", "zip"),
        ("what is this?.e00", "e00"),  # a name is not a URL: nothing is cut
        ("dir.v2/readme", None),
        ("readme", None),
        ("trailing.", None),
        ("", None),
        (None, None),
        ("a." + "x" * 40, "x" * 32),
    ],
)
def test_raw_extension(name, want):
    from rocktalk.resolvers.direct_file import raw_extension

    assert raw_extension(name) == want


@pytest.mark.parametrize(
    "url,want",
    [
        ("https://x.org/pubs/Map.E00?download=1#top", "e00"),
        ("https://x.org/pubs.v2/map", None),
        ("https://x.org/get?file=map.zip", None),
        ("https://x.org/", None),
        (None, None),
    ],
)
def test_url_extension_reads_the_path_only(url, want):
    from rocktalk.resolvers.direct_file import url_extension

    assert url_extension(url) == want


# --- http.file_exists, http.head_or_get --------------------------------------


class _HeadThenGet:
    """Answers HEAD and GET differently, and records which were asked."""

    def __init__(self, head, get=None):
        self.answers = {"HEAD": head, "GET": get}
        self.asked = []

    def head(self, url, **kw):
        self.asked.append("HEAD")
        return self.answers["HEAD"]

    def get(self, url, **kw):
        assert kw.get("stream"), "a probe doesn't read the body"
        self.asked.append("GET")
        return self.answers["GET"]


def _zip(status_code=200):
    return FakeResponse(
        "https://x/a.zip", status_code=status_code, content_type="application/zip"
    )


@pytest.mark.parametrize(
    "head, get, want, asked",
    [
        (_zip(), None, True, ["HEAD"]),
        (FakeResponse(), None, True, ["HEAD"]),  # no Content-Type given
        # A site's error page, served with 200.
        (FakeResponse(content_type="text/html; charset=utf-8"), None, False, ["HEAD"]),
        (FakeResponse(content_type="application/xhtml+xml"), None, False, ["HEAD"]),
        (_zip(404), None, False, ["HEAD"]),
        (_zip(403), None, False, ["HEAD"]),
        (_zip(500), None, False, ["HEAD"]),
        # HEAD refused: ask with GET.
        (_zip(405), _zip(), True, ["HEAD", "GET"]),
        (_zip(405), _zip(404), False, ["HEAD", "GET"]),
        (_zip(405), FakeResponse(content_type="text/html"), False, ["HEAD", "GET"]),
    ],
)
def test_file_exists(monkeypatch, head, get, want, asked):
    s = _HeadThenGet(head, get)
    monkeypatch.setattr(http, "_session", s)
    assert http.file_exists("https://x/a.zip") is want
    assert s.asked == asked and (get is None or get.closed)


def test_file_exists_raises_a_network_error(monkeypatch):
    def head(url, **kw):
        raise requests.ConnectionError("no route")

    monkeypatch.setattr(http, "_session", SimpleNamespace(head=head))
    with pytest.raises(requests.ConnectionError):
        http.file_exists("https://x/a.zip")


def test_head_or_get_asks_again_with_get_on_any_error(monkeypatch):
    landed = FakeResponse("https://x/landing")
    s = _HeadThenGet(FakeResponse("https://x/doi", status_code=403), landed)
    monkeypatch.setattr(http, "_session", s)
    assert http.head_or_get("https://x/doi") is landed and landed.closed
    assert s.asked == ["HEAD", "GET"]

    s = _HeadThenGet(landed)
    monkeypatch.setattr(http, "_session", s)
    assert http.head_or_get("https://x/doi") is landed and s.asked == ["HEAD"]

    # Still an error after the GET: the caller decides what that means.
    gone = FakeResponse("https://x/gone", status_code=404)
    s = _HeadThenGet(FakeResponse(status_code=404), gone)
    monkeypatch.setattr(http, "_session", s)
    assert http.head_or_get("https://x/doi").status_code == 404


# --- parsers.links.page_links -------------------------------------------------


def test_page_links_gives_each_link_absolute_with_its_text():
    from bs4 import BeautifulSoup

    from rocktalk.parsers.links import page_links

    soup = BeautifulSoup(
        """
        <p><a href=" maps/a.zip ">Map <b>A</b>
           data</a> <a href="#top">top</a> <a href="">empty</a>
        <a href="mailto:x@example.org">write</a> <a name="here">no href</a>
        <a href="JavaScript:void(0)">menu</a> <a href="javascript:go()">go</a></p>
        <div id="files"><a href="/b.pdf">B</a> <a href="?sort=name">sorted</a>
        <a href="https://other.example/c.zip#frag"></a> <a href="/b.pdf">B again</a></div>
        """,
        "html.parser",
    )
    base = "https://x.example/pubs/index.html"
    assert list(page_links(soup, base)) == [
        ("https://x.example/pubs/maps/a.zip", "Map A data"),
        ("https://x.example/b.pdf", "B"),
        ("https://x.example/pubs/index.html?sort=name", "sorted"),
        ("https://other.example/c.zip#frag", ""),
        ("https://x.example/b.pdf", "B again"),  # repeats are the caller's to drop
    ]
    files = soup.find(id="files")
    assert [u for u, _ in page_links(files, base, skip=("?",))] == [
        "https://x.example/b.pdf",
        "https://other.example/c.zip#frag",
        "https://x.example/b.pdf",
    ]


# --- on_domain ---------------------------------------------------------------


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://usgs.gov/x", True),
        ("https://pubs.usgs.gov/x", True),
        ("https://PUBS.USGS.GOV:443/x", True),
        ("https://evilusgs.gov/x", False),
        ("https://usgs.gov.example.com/x", False),
        ("https://example.com/usgs.gov", False),
        ("not a url", False),
    ],
)
def test_on_domain_matches_the_host_and_its_subdomains_only(url, expected):
    from rocktalk.resolvers.base import on_domain

    assert on_domain(url, "usgs.gov") is expected


def test_resolvers_reject_lookalike_hosts():
    from rocktalk.resolvers import kgs, wrappers

    item = "0123456789abcdef0123456789abcdef"
    assert arcgis_item.item_id_from_url(
        f"https://www.arcgis.com/home/item.html?id={item}"
    )
    assert not arcgis_item.item_id_from_url(
        f"https://notarcgis.com/home/item.html?id={item}"
    )
    assert kgs.KgsResolver().matches("https://www.kgs.ku.edu/General/Geology/x.html")
    assert not kgs.KgsResolver().matches(
        "https://fakekgs.ku.edu/General/Geology/x.html"
    )
    wrapped = "/ngm-bin/count_pub_refs.pl?url=https://example.org/a.pdf"
    assert wrappers.unwrap_ngmdb_wrapper("https://ngmdb.usgs.gov" + wrapped)
    assert wrappers.unwrap_ngmdb_wrapper("https://xngmdb.usgs.gov" + wrapped) is None
