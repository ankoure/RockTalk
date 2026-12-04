"""Tests for the USGS Publications Warehouse resolver (issue #14).

Fixtures in tests/fixtures/usgs_pubs are saved responses (2026-11-17) from
pubs.usgs.gov/pubs-services/publication/<indexId> (`api_*.json`) and the
static series index pages (`index_*.html`).
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

import requests

from rocktalk.resolvers import http, usgs_pubs
from rocktalk.resolvers.base import FileCandidate, FollowUrl, Unobtainable
from rocktalk.resolvers.usgs_pubs import (
    UsgsPubsNoFiles,
    UsgsPubsResolver,
    candidate_index_ids,
    drop_tar_twins,
    file_extension,
    index_id_from_url,
    parse_page,
)
from rocktalk.triage import classify_exception

FIXTURES = Path(__file__).parent / "fixtures" / "usgs_pubs"
API = "https://pubs.usgs.gov/pubs-services/publication/"


class FakeRaw:
    def __init__(self, body):
        self.body = body

    def read(self, n, decode_content=False):
        return self.body[:n]


class FakeResponse:
    def __init__(self, url, status_code, body, ctype):
        self.url = url
        self.status_code = status_code
        self.body = body
        self.headers = {"Content-Type": ctype}
        self.raw = FakeRaw(body)

    def json(self):
        import json

        return json.loads(self.body)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def close(self):
        pass


class FakeHTTPErrorResponse(FakeResponse):
    def raise_for_status(self):
        raise requests.HTTPError(f"{self.status_code} Client Error", response=self)


def fake_web(routes):
    """routes: {url: fixture filename, or (status, final_url) for an error
    reached after redirecting}. Anything else is a 404."""
    calls = []

    def get(url, timeout=None, stream=False, allow_redirects=True):
        url = url.replace("%28", "(").replace("%29", ")")
        calls.append(url)
        name = routes.get(url)
        if name is None:
            return FakeResponse(url, 404, b"not found", "text/html")
        if isinstance(name, tuple):
            status, final = name
            return FakeHTTPErrorResponse(final, status, b"", "text/html")
        body = (FIXTURES / name).read_bytes()
        ctype = (
            "application/json" if name.endswith(".json") else "text/html; charset=utf-8"
        )
        return FakeResponse(url, 200, body, ctype)

    return get, calls


class FakeScienceBase:
    def __init__(self, files=None):
        self.files = files or {}
        self.calls = []

    def matches(self, url):
        return "sciencebase.gov/catalog/item/" in url

    def resolve(self, url):
        self.calls.append(url)
        if url not in self.files:
            raise RuntimeError("404 Client Error")
        for f in self.files[url]:
            yield FileCandidate(
                url=f, file_type=file_extension(f), resolver="sciencebase"
            )


def run(monkeypatch, url, routes, sciencebase=None, dois=None):
    get, calls = fake_web(routes)
    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    resolver = UsgsPubsResolver(sciencebase=sciencebase or FakeScienceBase())
    monkeypatch.setattr(resolver, "follow_doi", lambda u: (dois or {})[u])
    return list(resolver.resolve(url)), calls


def urls(cands):
    return [c.url for c in cands]


@pytest.mark.parametrize(
    "url, ok",
    [
        ("https://pubs.usgs.gov/sim/3062/", True),
        ("https://pubs.usgs.gov/of/1997/0097/", True),
        ("https://pubs.usgs.gov/imap/i-1420/nk-14/", True),
        ("https://pubs.usgs.gov/mf/2000/2345/index.html", True),
        ("https://pubs.usgs.gov/publication/ofr9797", True),
        ("http://pubs.er.usgs.gov/publication/sim3062", True),
        ("https://doi.org/10.3133/i819", True),
        # Files under a series dir belong to DirectFileResolver.
        ("https://pubs.usgs.gov/sim/3062/sim3062_map.pdf", False),
        ("https://pubs.usgs.gov/of/1997/0097/al_q1.tar.Z", False),
        ("https://doi.org/10.5066/P9338VHZ", False),
        ("https://ngmdb.usgs.gov/docs/gis/NGMDB_78354_gdb.zip", False),
        ("https://pubs.usgs.gov/", False),
        ("https://www.usgs.gov/sim/3062/", False),
    ],
)
def test_matches(url, ok):
    assert UsgsPubsResolver(sciencebase=FakeScienceBase()).matches(url) is ok


@pytest.mark.parametrize(
    "url, index_id",
    [
        ("https://pubs.usgs.gov/publication/ofr9797", "ofr9797"),
        ("https://pubs.er.usgs.gov/publication/sim3062/", "sim3062"),
        ("https://pubs.usgs.gov/publication/sim3524/full", "sim3524"),
        ("https://doi.org/10.3133/i819", "i819"),
        ("https://dx.doi.org/10.3133/i1420(NK14)", "i1420(NK14)"),
        ("https://doi.org/10.5066/P9338VHZ", None),
        ("https://pubs.usgs.gov/sim/3062/", None),
    ],
)
def test_index_id_from_url(url, index_id):
    assert index_id_from_url(url) == index_id


@pytest.mark.parametrize(
    "path, expected",
    [
        ("sim/3062/", ["sim3062"]),
        ("sim/2004/2847/", ["sim2847"]),
        ("of/1997/0097/", ["ofr9797"]),
        ("of/2006/1276/", ["ofr20061276"]),
        ("of/2002/of02-370/", ["ofr20020370", "ofr02370"]),
        ("mf/2000/mf-2345/", ["mf2345"]),
        ("mf/2000/2345/index.html", ["mf2345"]),
        ("imap/i-1420/nk-14/", ["i1420(NK14)", "i1420"]),
        ("imap/i2600/", ["i2600"]),
        ("ds/2006/123/", ["ds123"]),
        ("ds/123/", ["ds123"]),
    ],
)
def test_candidate_index_ids(path, expected):
    assert candidate_index_ids("https://pubs.usgs.gov/" + path) == expected


@pytest.mark.parametrize(
    "url, ext",
    [
        ("https://pubs.usgs.gov/of/1997/0097/al_q1.tar.Z", "tar.z"),
        ("https://pubs.usgs.gov/sim/3480/sim3480_gis1.zip.001", "zip"),
        ("https://pubs.usgs.gov/of/2006/1276/of06_1276_2b.mdb", "mdb"),
        ("https://pubs.usgs.gov/mf/2000/2345/mbgeolse.e00.zip", "zip"),
        ("https://pubs.usgs.gov/sim/3062/", None),
        ("https://pubs.usgs.gov/sim/3062/index.html", None),
    ],
)
def test_file_extension(url, ext):
    assert file_extension(url) == ext


def test_series_page_api_lacks_files_uses_index_html(monkeypatch):
    # NGMDB 86429. The API lists only Thumbnail / NGMDB Index Page / Index Page.
    cands, calls = run(
        monkeypatch,
        "https://pubs.usgs.gov/sim/3062/",
        {
            API + "sim3062": "api_sim3062.json",
            "https://pubs.usgs.gov/sim/3062/": "index_sim_3062.html",
        },
    )
    assert calls == [API + "sim3062", "https://pubs.usgs.gov/sim/3062/"]
    assert urls(cands) == [
        "https://pubs.usgs.gov/sim/3062/sim3062_map.pdf",
        "https://pubs.usgs.gov/sim/3062/sim3062_pamphlet.pdf",
        "https://pubs.usgs.gov/sim/3062/needles_readme.txt",
        "https://pubs.usgs.gov/sim/3062/needles24_meta.txt",
        "https://pubs.usgs.gov/sim/3062/needles_db.zip",
        "https://pubs.usgs.gov/sim/3062/needles_shape.zip",
    ]
    # version_history.txt and the screenshot JPG are dropped.
    assert {c.resolver for c in cands} == {"usgs_pubs"}


def test_publication_url_merges_api_and_index_page(monkeypatch):
    # NGMDB 18708: API has Plate / Additional Report Piece / Companion Files
    # (.tar.Z) / Read Me / Document; the index page lists the same files.
    cands, calls = run(
        monkeypatch,
        "https://pubs.usgs.gov/publication/ofr9797",
        {
            API + "ofr9797": "api_ofr9797.json",
            "https://pubs.usgs.gov/of/1997/0097/": "index_of_1997_0097.html",
        },
    )
    assert calls == [API + "ofr9797", "https://pubs.usgs.gov/of/1997/0097/"]
    assert sorted(urls(cands)) == sorted(
        "https://pubs.usgs.gov/of/1997/0097/" + p
        for p in [
            "al_q1_readme.txt",
            "pdf/alqmap.pdf",
            "pdf/alqexpl.pdf",
            "pdf/alqgeo.pdf",
            "pdf/of97-97.pdf",
            "alqps.tar.Z",
            "al_q1.tar.Z",
        ]
    )
    by_url = {c.url: c.file_type for c in cands}
    assert by_url["https://pubs.usgs.gov/of/1997/0097/al_q1.tar.Z"] == "tar.z"


def test_imap_sheet_guess_verified_against_index_page(monkeypatch):
    # NGMDB 9216: I-1420 sheet NK-14; files sit in downloads/.
    cands, calls = run(
        monkeypatch,
        "https://pubs.usgs.gov/imap/i-1420/nk-14/",
        {
            API + "i1420(NK14)": "api_i1420(NK14).json",
            "https://pubs.usgs.gov/imap/i-1420/nk-14/": "index_imap_i-1420_nk-14.html",
        },
    )
    assert calls[0] == API + "i1420(NK14)"
    found = urls(cands)
    base = "https://pubs.usgs.gov/imap/i-1420/nk-14/downloads/"
    for name in [
        "I-1420_nk-14_textonly.pdf",
        "platAV.zip",
        "platGIS.zip",
        "platte.txt",
    ]:
        assert base + name in found
    assert len(found) == len(set(found))


def test_wrong_guess_is_rejected(monkeypatch):
    # The guess resolves to a record whose Index Page is a different
    # publication: don't take its files, fall back to the HTML alone.
    cands, calls = run(
        monkeypatch,
        "https://pubs.usgs.gov/sim/3062/",
        {
            API + "sim3062": "api_ofr9797.json",
            "https://pubs.usgs.gov/sim/3062/": "index_sim_3062.html",
        },
    )
    assert not any("/of/1997/" in u for u in urls(cands))
    assert len(cands) == 6


def test_record_without_files_raises_and_skips_ngmdb_index_page(monkeypatch):
    # 10.3133/i819: the only "Index Page" is the NGMDB fact page (our seed).
    sb = FakeScienceBase()
    with pytest.raises(UsgsPubsNoFiles, match="indexId i819"):
        run(
            monkeypatch,
            "https://doi.org/10.3133/i819",
            {API + "i819": "api_i819.json"},
            sciencebase=sb,
        )
    # scienceBaseUri was tried as a last resort; it 404s for legacy records.
    assert sb.calls == [
        "https://www.sciencebase.gov/catalog/item/4f4e4a5fe4b07f02db63449e"
    ]


def test_data_release_goes_to_sciencebase(monkeypatch):
    item = "https://www.sciencebase.gov/catalog/item/5d0a0e1fe4b0e3d311556b11"
    sb = FakeScienceBase(
        {item: ["https://www.sciencebase.gov/catalog/file/get/x?name=gems.zip"]}
    )
    cands, _ = run(
        monkeypatch,
        "https://pubs.usgs.gov/publication/sim3480",
        {API + "sim3480": "api_sim3480.json"},
        sciencebase=sb,
        dois={"https://doi.org/10.5066/P9338VHZ": item},
    )
    assert sb.calls == [item]
    assert (
        "https://www.sciencebase.gov/catalog/file/get/x?name=gems.zip",
        "sciencebase",
    ) in [(c.url, c.resolver) for c in cands]
    found = urls(cands)
    assert "https://pubs.usgs.gov/sim/3480/sim3480_gis1.zip.001" in found
    assert "https://pubs.usgs.gov/sim/3480/sim3480_pamphlet.pdf" in found
    assert not any(u.endswith(".jpg") for u in found)


def test_data_release_off_sciencebase_is_ignored(monkeypatch):
    # sim3480's DOI really lands on an ArcGIS web app.
    sb = FakeScienceBase()
    cands, _ = run(
        monkeypatch,
        "https://pubs.usgs.gov/publication/sim3480",
        {API + "sim3480": "api_sim3480.json"},
        sciencebase=sb,
        dois={
            "https://doi.org/10.5066/P9338VHZ": "https://usgs.maps.arcgis.com/apps/webappviewer/index.html"
        },
    )
    assert sb.calls == []
    assert len(cands) == 7


def test_series_page_without_record_uses_html(monkeypatch):
    # OFR 2006-1276 lists a personal geodatabase (.mdb) only on its index page.
    cands, calls = run(
        monkeypatch,
        "https://pubs.usgs.gov/of/2006/1276/",
        {"https://pubs.usgs.gov/of/2006/1276/": "index_of_2006_1276.html"},
    )
    assert calls == [API + "ofr20061276", "https://pubs.usgs.gov/of/2006/1276/"]
    found = urls(cands)
    assert "https://pubs.usgs.gov/of/2006/1276/of06_1276_2b.mdb" in found
    assert "https://pubs.usgs.gov/of/2006/1276/of06_1276_pamphlet.pdf" in found
    assert not any(u.endswith((".mxd", ".style")) for u in found)
    # The "Open-File Reports for 2006" link leaves the directory.
    assert all(u.startswith("https://pubs.usgs.gov/of/2006/1276/") for u in found)


# ---------------------------------------------------------------------------
# Sub-pages, catalogs and dead ends (fixtures saved 2026-11-19)
# ---------------------------------------------------------------------------

NM13 = "https://pubs.usgs.gov/imap/i-1420/nm-13/"


def test_downloads_directory_is_opened_when_index_has_no_gis(monkeypatch):
    # NGMDB 82583: the index page links the map PDFs, the metadata and a
    # "Downloads Directory" (an Apache listing) that holds the GIS archives.
    cands, calls = run(
        monkeypatch,
        NM13,
        {
            API + "i1420(NM13)": "api_i1420(NM13).json",
            NM13: "index_imap_i-1420_nm-13.html",
            NM13 + "downloads/": "listing_imap_i-1420_nm-13_downloads.html",
        },
    )
    found = urls(cands)
    assert NM13 + "downloads/1420.zip" in found
    # Same archive as a tarball: only the zip is kept.
    assert NM13 + "downloads/1420.tar.gz" not in found
    assert NM13 + "downloads/1420_meta.txt" in found
    # The listing's pdf/ directory and its sort links aren't opened.
    assert not any("downloads/pdf/" in c or "?C=" in c for c in calls)
    assert len(found) == len(set(found))


def test_subpages_not_opened_when_index_lists_gis(monkeypatch):
    # SIM 3062's index page links its database zips directly.
    cands, calls = run(
        monkeypatch,
        "https://pubs.usgs.gov/sim/3062/",
        {
            API + "sim3062": "api_sim3062.json",
            "https://pubs.usgs.gov/sim/3062/": "index_sim_3062.html",
        },
    )
    assert calls == [API + "sim3062", "https://pubs.usgs.gov/sim/3062/"]


OF1199 = "https://pubs.usgs.gov/of/2006/1199/"


def test_document_link_is_index_page_and_catalog_page_is_followed(monkeypatch):
    # NGMDB 80461: the API files the index page under "Document"; the GIS
    # is listed on html/catalog.html, as ../data/... links.
    cands, calls = run(
        monkeypatch,
        OF1199 + "index.html",
        {
            API + "ofr20061199": "api_ofr20061199.json",
            OF1199 + "index.html": "index_of_2006_1199.html",
            OF1199 + "html/catalog.html": "page_of_2006_1199_html_catalog.html",
            OF1199 + "html/data.html": "page_of_2006_1199_html_data.html",
        },
    )
    found = urls(cands)
    assert OF1199 + "data/interpretation/mosaicinterp/mosaicinterp.zip" in found
    assert OF1199 + "data/interpretation/sedenviron/sedenviron.zip" in found
    # Base maps and bathymetry grids are never map units.
    assert not any("/basemaps/" in u or "/bathymetry/" in u for u in found)
    assert all(u.startswith(OF1199) for u in found)


def test_data_catalog_outside_publication_directory(monkeypatch):
    # NGMDB 100528, SIM 3302: PDFs only; the GIS is on the DS 781
    # "Data Catalog—Offshore of Coal Oil Point" page.
    catalog = "http://pubs.usgs.gov/ds/781/OffshoreCoalOilPoint/data_catalog_OffshoreCoalOilPoint.html"
    cands, calls = run(
        monkeypatch,
        "https://pubs.usgs.gov/sim/3302/",
        {
            API + "sim3302": "api_sim3302.json",
            "https://pubs.usgs.gov/sim/3302/": "index_sim_3302.html",
            catalog: "page_ds_781_coal_oil_point_catalog.html",
        },
    )
    found = urls(cands)
    data = "http://pubs.usgs.gov/ds/781/OffshoreCoalOilPoint/data/"
    assert data + "Geology_OffshoreCoalOilPoint.zip" in found
    assert not any(
        n in u for u in found for n in ("Bathymetry", "Backscatter", ".mxd.zip")
    )
    # Other SIMs of the series are linked but not opened.
    assert not any("/sim/3225/" in c for c in calls)


def test_series_wide_data_catalog_is_not_opened(monkeypatch):
    # NGMDB 98784, DS 781 itself: its index lists ~20 per-block catalogs,
    # each the data of its own SIM/OFR (and NGMDB record).
    with pytest.raises(UsgsPubsNoFiles, match="data catalogs of a map series") as e:
        run(
            monkeypatch,
            "https://doi.org/10.3133/ds781",
            {
                API + "ds781": "api_ds781.json",
                "https://pubs.usgs.gov/ds/781/": "index_ds_781.html",
            },
        )
    assert (
        classify_exception(e.value, "https://doi.org/10.3133/ds781").status
        == "no_files"
    )


def test_superseded_publication_is_followed():
    links = parse_page(
        "https://pubs.usgs.gov/dds/dds38/",
        (FIXTURES / "index_dds_dds38.html").read_bytes(),
    )
    assert links.files == []
    assert links.superseded_by == "https://pubs.usgs.gov/ds/656/"


def test_superseded_page_hands_back_a_follow(monkeypatch):
    # NGMDB 18910: "This report has been superseded by Data Series 656."
    with pytest.raises(FollowUrl) as e:
        run(
            monkeypatch,
            "https://pubs.usgs.gov/dds/dds38/",
            {"https://pubs.usgs.gov/dds/dds38/": "index_dds_dds38.html"},
        )
    assert (e.value.url, e.value.step) == (
        "https://pubs.usgs.gov/ds/656/",
        "superseded",
    )


def test_retired_external_index_page_is_a_dead_link(monkeypatch):
    # NGMDB 40012: the record's only Index Page is ok.water.usgs.gov, which
    # now redirects to the science center's home page (HTTP 403 there).
    center = "https://www.usgs.gov/centers/oklahoma-texas-water-science-center"
    with pytest.raises(Unobtainable) as e:
        run(
            monkeypatch,
            "https://pubs.usgs.gov/publication/ofr96374",
            {
                API + "ofr96374": "api_ofr96374.json",
                "https://ok.water.usgs.gov/gis/geology/": (403, center),
            },
        )
    assert not isinstance(e.value, UsgsPubsNoFiles)
    outcome = classify_exception(e.value, "https://pubs.usgs.gov/publication/ofr96374")
    assert outcome.status == "dead_link"
    assert "ok.water.usgs.gov" in outcome.reason and center in outcome.reason


def test_no_files_is_a_no_files_status(monkeypatch):
    sb = FakeScienceBase()
    with pytest.raises(UsgsPubsNoFiles) as e:
        run(
            monkeypatch,
            "https://doi.org/10.3133/i819",
            {API + "i819": "api_i819.json"},
            sciencebase=sb,
        )
    assert (
        classify_exception(e.value, "https://doi.org/10.3133/i819").status == "no_files"
    )


def test_drop_tar_twins():
    base = "https://pubs.usgs.gov/sim/2004/2836/"
    got = drop_tar_twins(
        [
            base + "2836.tar.gz",
            base + "2836.zip",
            base + "other.tar.Z",
            base + "x/2836.tgz",
        ]
    )
    assert got == [base + "2836.zip", base + "other.tar.Z", base + "x/2836.tgz"]


@pytest.mark.parametrize(
    "url, skipped",
    [
        ("https://pubs.usgs.gov/sim/2004/2836/2836_bases.zip", True),
        (
            "https://pubs.usgs.gov/of/2006/1199/data/basemaps/coastline/coastline.zip",
            True,
        ),
        ("http://pubs.usgs.gov/ds/781/X/data/Bathymetry_X.zip", True),
        ("http://pubs.usgs.gov/ds/781/X/data/XGIS.mxd.zip", True),
        ("https://pubs.usgs.gov/of/2008/1366/downloads/OF08-1366Map.pdf.md5", True),
        ("https://pubs.usgs.gov/imap/i-1420/nk-16/downloads/chicagoIMG.zip", True),
        ("https://pubs.usgs.gov/of/2006/1260/E/GIS/24k_basemaps/chatham.tif", True),
        ("https://pubs.usgs.gov/of/2006/1260/A/clinton.tif.zip", True),
        ("https://pubs.usgs.gov/of/2011/1121/Basemap.zip", True),
        ("https://pubs.usgs.gov/sim/3069/3069_TopoBase.zip", True),
        ("https://pubs.usgs.gov/sim/3312/Appendix_Photographs.zip", True),
        ("https://pubs.usgs.gov/imap/i-1420/nk-16/downloads/chicagoAV.zip", False),
        ("https://pubs.usgs.gov/sim/2004/2836/2836.zip", False),
        ("https://pubs.usgs.gov/of/2006/1276/database.zip", False),
        ("https://pubs.usgs.gov/sim/2004/2822/downloads/2822.met", False),
    ],
)
def test_skip_names(url, skipped):
    assert bool(usgs_pubs._SKIP_NAMES_RE.search(url)) is skipped
    if not skipped:
        assert file_extension(url)


def test_loose_shapefile_dbf_in_listing_is_dropped():
    html = b"""<html><head><title>Index of /sim/3260/data</title></head><body>
    <a href="?C=N;O=D">Name</a> <a href="/sim/3260/">Parent Directory</a>
    <a href="units.dbf">units.dbf</a> <a href="geology.dbf">geology.dbf</a>
    <a href="geology.shp">geology.shp</a> <a href="geology.shx">geology.shx</a>
    <a href="SIM3260_GISdata.zip">SIM3260_GISdata.zip</a></body></html>"""
    links = parse_page(
        "https://pubs.usgs.gov/sim/3260/data/", html, scope="pubs.usgs.gov/sim/3260"
    )
    names = [u.rsplit("/", 1)[-1] for u in links.files]
    # geology.dbf is a part of geology.shp; units.dbf is a table on its own.
    assert names == ["units.dbf", "SIM3260_GISdata.zip"]


def test_data_release_hosted_by_ngmdb_is_blocked(monkeypatch):
    # I-1125 (NGMDB 64): the record's only file link is a 10.5066 "Dataset"
    # DOI, which since 2025 lands on an NGMDB fact page; its GeMS download
    # is a form behind a Cloudflare Turnstile challenge.
    record = {
        "indexId": "i1125",
        "links": [
            {"type": {"text": "Dataset"}, "url": "https://doi.org/10.5066/P98R9JM3"},
            {
                "type": {"text": "NGMDB Index Page"},
                "url": "https://ngmdb.usgs.gov/Prodesc/proddesc_64.htm",
            },
        ],
    }
    resolver = UsgsPubsResolver(sciencebase=FakeScienceBase())
    monkeypatch.setattr(resolver, "fetch_record", lambda i: record)
    monkeypatch.setattr(
        resolver,
        "follow_doi",
        lambda u: "https://ngmdb.usgs.gov/Prodesc/proddesc_116182.htm",
    )
    with pytest.raises(Unobtainable) as e:
        list(resolver.resolve("https://pubs.usgs.gov/publication/i1125"))
    assert e.value.status == "blocked" and "Turnstile" in e.value.reason


@pytest.mark.parametrize(
    "series, index_id",
    [
        ("Miscellaneous Field Studies Map MF-2354", "mf2354"),
        ("Open-File Report OF-98-38", "ofr9838"),
        ("Open-File Report OF-2006-1276", "ofr20061276"),
        ("Miscellaneous Investigations Series Map I-1420(NG-14)", "i1420(NG14)"),
        ("Miscellaneous Investigations Series Map I-856-H", "i856H"),
        ("Scientific Investigations Map SIM-2899", "sim2899"),
        ("Geologic Investigations Series Map I-2545", "i2545"),
        ("Data Release ", None),
        ("", None),
    ],
)
def test_index_id_from_series(series, index_id):
    assert usgs_pubs.index_id_from_series(series) == index_id


@pytest.mark.parametrize(
    "ngmdb, pubs, same",
    [
        (
            "Quaternary geologic map of the Monterrey 4 degrees x 6 degrees quadrangle, United States",
            "Quaternary geologic map of the Austin 4° x 6° quadrangle, United States",
            False,
        ),
        (
            "Quaternary geologic map of the White Lake 4 degrees x 6 degrees quadrangle, United States",
            "Quaternary geologic map of the White Lake 4° x 6° quadrangle, United States",
            True,
        ),
        (
            "Geologic map of the Vidal, California, and Parker SW, California-Arizona quadrangles [GIS data]",
            "Geologic map of the Vidal, California, and Parker SW, California-Arizona quadrangles",
            True,
        ),
        (
            "Geologic map of the Chewelah 30' X 60' quadrangle, Washington and Idaho",
            "Geologic map of the Chewelah 30' x 60' Quadrangle, Washington and Idaho",
            True,
        ),
    ],
)
def test_titles_match(ngmdb, pubs, same):
    assert usgs_pubs.titles_match(ngmdb, pubs) is same


def test_rerun_resolver_selection():
    from links import resolve_links as rl

    row = rl.PageRow
    # Pages picked up anyway (no files, never resolved) always go.
    assert rl.wanted_for_rerun(row("a", "https://example.org/x", 1), "usgs_pubs")
    # Pages usgs_pubs took files from go again.
    assert rl.wanted_for_rerun(
        row("b", "https://pubs.usgs.gov/sim/3062/", 1, None, True, True), "usgs_pubs"
    )
    # Pages without files go only if usgs_pubs claims their URL now
    # (DDS-38 used to fall through to generic_html).
    assert rl.wanted_for_rerun(
        row("c", "https://pubs.usgs.gov/dds/dds38/", 1, None, True, False), "usgs_pubs"
    )
    assert not rl.wanted_for_rerun(
        row("d", "https://www.dggs.alaska.gov/pubs/id/1", 1, None, True, False),
        "usgs_pubs",
    )


def test_data_release_landing_on_usgs_data_catalog(monkeypatch):
    # OFR 2016-1025 (Offshore of Aptos): the data release DOI lands on a
    # cmgds.marine.usgs.gov data catalog shaped like DS 781's.
    catalog = "https://cmgds.marine.usgs.gov/data/csmp/OffshoreAptos/data_catalog_OffshoreAptos.html"
    record = {
        "indexId": "ofr20161025",
        "links": [
            {
                "type": {"text": "Data Release"},
                "url": "https://doi.org/10.5066/F7K35RQB",
            },
        ],
    }
    get, _ = fake_web({catalog: "page_cmgds_offshore_aptos_catalog.html"})
    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    resolver = UsgsPubsResolver(sciencebase=FakeScienceBase())
    monkeypatch.setattr(resolver, "fetch_record", lambda i: record)
    monkeypatch.setattr(resolver, "follow_doi", lambda u: catalog)
    found = urls(resolver.resolve("https://pubs.usgs.gov/publication/ofr20161025"))
    base = "https://cmgds.marine.usgs.gov/data/csmp/OffshoreAptos/"
    assert base + "data/Geology_OffshoreAptos.zip" in found
    # Rasters and the ArcMap project are skipped; other blocks' files too.
    assert not any(
        "Bathymetry" in u or "Backscatter" in u or ".mxd" in u for u in found
    )
    assert all(u.startswith(base) for u in found)


def test_dataset_link_to_data_catalog_from_a_bare_listing(monkeypatch):
    # NGMDB 102290, OFR 2015-1140 (Offshore of Bodega Head): the directory is
    # an Apache listing of sheet PDFs, and the record has no Pubs Index Page
    # link. Its own sheets confirm the guessed indexId, and the API's
    # "Dataset" link is the DS 781 data catalog.
    catalog = "https://pubs.usgs.gov/ds/781/OffshoreBodegaHead/data_catalog_OffshoreBodegaHead.html"
    cands, calls = run(
        monkeypatch,
        "https://pubs.usgs.gov/of/2015/1140/",
        {
            API + "ofr20151140": "api_ofr20151140.json",
            "https://pubs.usgs.gov/of/2015/1140/": "listing_of_2015_1140.html",
            catalog: "page_ds_781_bodega_head_catalog.html",
        },
    )
    found = urls(cands)
    data = "https://pubs.usgs.gov/ds/781/OffshoreBodegaHead/data/"
    assert data + "Geology_OffshoreBodegaHead.zip" in found
    assert not any(
        n in u for u in found for n in ("Bathymetry", "Backscatter", ".mxd.zip")
    )
    assert catalog in calls


def test_archive_named_only_in_the_readme(monkeypatch):
    # NGMDB 59090, OF 03-367: the index page links the PDFs, an EPS and
    # readme.txt; the readme names of367.tar.gz (the .e00 coverages), which
    # is on the server but linked nowhere. The .e00 names inside it are not.
    base = "https://pubs.usgs.gov/of/2003/0367/"
    get, _ = fake_web(
        {
            API + "ofr03367": "api_ofr03367.json",
            base: "index_of_2003_0367.html",
            base + "readme.txt": "readme_of_2003_0367.txt",
        }
    )
    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    resolver = UsgsPubsResolver(sciencebase=FakeScienceBase())
    probed = []
    monkeypatch.setattr(
        resolver, "exists", lambda u: probed.append(u) or u == base + "of367.tar.gz"
    )
    found = urls(resolver.resolve("https://doi.org/10.3133/ofr03367"))
    assert base + "of367.tar.gz" in found
    assert base + "noatakgeol.e00" in probed and base + "noatakgeol.e00" not in found
    assert len(probed) <= usgs_pubs.MAX_README_PROBES


def test_readme_is_not_read_when_gis_is_linked(monkeypatch):
    resolver = UsgsPubsResolver(sciencebase=FakeScienceBase())
    monkeypatch.setattr(resolver, "fetch_text", lambda u: pytest.fail("readme read"))
    monkeypatch.setattr(
        resolver,
        "fetch_record",
        lambda i: {
            "indexId": i,
            "links": [
                {
                    "type": {"text": "Read Me"},
                    "url": "https://pubs.usgs.gov/of/2003/0367/readme.txt",
                },
                {
                    "type": {"text": "Plate"},
                    "url": "https://pubs.usgs.gov/of/2003/0367/geo.zip",
                },
            ],
        },
    )
    monkeypatch.setattr(
        resolver, "crawl", lambda pages, follow_subpages=True: usgs_pubs.CrawlResult()
    )
    assert "https://pubs.usgs.gov/of/2003/0367/geo.zip" in urls(
        resolver.resolve("https://pubs.usgs.gov/publication/ofr03367")
    )


@pytest.mark.parametrize(
    "text, names",
    [
        ("of367.tar.gz   Tarred and compressed file", ["of367.tar.gz"]),
        (
            "The following ARC/INFO files are included in shelbyGIS.zip:",
            ["shelbyGIS.zip"],
        ),
        ("see https://pubs.usgs.gov/of/x/data.zip or ../up/one.zip", []),
        (
            "geology.e00 and points.E00.gz; db.mdb",
            ["geology.e00", "points.E00.gz", "db.mdb"],
        ),
        ("noatakmap.pdf and noatakmap.eps", []),
    ],
)
def test_named_archive_pattern(text, names):
    assert [m.group(1) for m in usgs_pubs._NAMED_ARCHIVE_RE.finditer(text)] == names


def test_database_link_to_a_directory_is_scraped():
    # NGMDB 110666, SIM 3443: no Index Page link; the GIS is under the
    # "Database" link, a directory (an Apache listing of zips).
    record = {
        "indexId": "sim3443",
        "links": [
            {
                "type": {"text": "Sheet"},
                "url": "https://pubs.usgs.gov/sim/3443/sim3443_sheet1.pdf",
            },
            {
                "type": {"text": "Database"},
                "url": "https://pubs.usgs.gov/sim/3443/database",
            },
            {
                "type": {"text": "Thumbnail"},
                "url": "https://pubs.usgs.gov/sim/3443/covrthb.jpg",
            },
        ],
    }
    assert usgs_pubs.index_page_urls(record) == [
        "https://pubs.usgs.gov/sim/3443/database"
    ]
