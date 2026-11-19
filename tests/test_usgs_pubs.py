"""Tests for the USGS Publications Warehouse resolver (issue #14).

Fixtures in tests/fixtures/usgs_pubs are saved responses (2026-11-17) from
pubs.usgs.gov/pubs-services/publication/<indexId> (`api_*.json`) and the
static series index pages (`index_*.html`).
"""

from pathlib import Path

import pytest

from rocktalk.resolvers import usgs_pubs
from rocktalk.resolvers.base import FileCandidate
from rocktalk.resolvers.usgs_pubs import (
    UsgsPubsNoFiles,
    UsgsPubsResolver,
    candidate_index_ids,
    file_extension,
    index_id_from_url,
)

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


def fake_web(routes):
    """routes: {url: fixture filename}. Anything else is a 404."""
    calls = []

    def get(url, timeout=None, stream=False, allow_redirects=True):
        url = url.replace("%28", "(").replace("%29", ")")
        calls.append(url)
        name = routes.get(url)
        if name is None:
            return FakeResponse(url, 404, b"not found", "text/html")
        body = (FIXTURES / name).read_bytes()
        ctype = "application/json" if name.endswith(".json") else "text/html; charset=utf-8"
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
            yield FileCandidate(url=f, file_type=file_extension(f), resolver="sciencebase")


def run(monkeypatch, url, routes, sciencebase=None, dois=None):
    get, calls = fake_web(routes)
    monkeypatch.setattr(usgs_pubs.requests, "get", get)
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
    for name in ["I-1420_nk-14_textonly.pdf", "platAV.zip", "platGIS.zip", "platte.txt"]:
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
    assert sb.calls == ["https://www.sciencebase.gov/catalog/item/4f4e4a5fe4b07f02db63449e"]


def test_data_release_goes_to_sciencebase(monkeypatch):
    item = "https://www.sciencebase.gov/catalog/item/5d0a0e1fe4b0e3d311556b11"
    sb = FakeScienceBase({item: ["https://www.sciencebase.gov/catalog/file/get/x?name=gems.zip"]})
    cands, _ = run(
        monkeypatch,
        "https://pubs.usgs.gov/publication/sim3480",
        {API + "sim3480": "api_sim3480.json"},
        sciencebase=sb,
        dois={"https://doi.org/10.5066/P9338VHZ": item},
    )
    assert sb.calls == [item]
    assert ("https://www.sciencebase.gov/catalog/file/get/x?name=gems.zip", "sciencebase") in [
        (c.url, c.resolver) for c in cands
    ]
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
        dois={"https://doi.org/10.5066/P9338VHZ": "https://usgs.maps.arcgis.com/apps/webappviewer/index.html"},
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
