"""Tests for the issue #42 resolvers (long tail A).

Fixtures saved 2026-11-17:

- pa_dcnr/: gis.dcnr.pa.gov publication 1004 (Map 23-02.0, geodatabase zip),
  maps.dcnr.pa.gov publication 41 (Atlas 174c), and the elibrary.dcnr.pa.gov
  GetDocument page for docId 5086262
- ojs/: IU ScholarWorks IJES articles 36220 (PDF + 4 remote GIS galleys)
  and 29173 (PDF only)
- esploro/: iro.uiowa.edu fullAssetPage JSON for mmsId 9984438814902771
  (DOI 10.25820/map.006647, Benton County surficial map)
"""

import json
from pathlib import Path

import pytest

from links import resolve_links
from rocktalk.resolvers import esploro, ojs, pa_dcnr
from rocktalk.resolvers.esploro import (
    EsploroAssetUnavailable,
    EsploroResolver,
    files_from_asset,
)
from rocktalk.resolvers.ojs import (
    OjsGalleysUnavailable,
    OjsResolver,
    parse_article_url,
    parse_galleys,
)
from rocktalk.resolvers.pa_dcnr import (
    PaDcnrFileUnavailable,
    PaDcnrResolver,
    download_link,
    publication_id,
    stream_file_type,
    stream_link,
)
from rocktalk.resolvers.sniff import looks_like_download
from rocktalk.triage import classify_exception

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(path):
    return (FIXTURES / path).read_text()


class FakeResponse:
    def __init__(self, url, text="", status_code=200, payload=None):
        self.url = url
        self.text = text
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return json.loads(json.dumps(self._payload))

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if url not in self.routes:
            raise AssertionError(f"unexpected GET {url}")
        return self.routes[url]


def use_session(monkeypatch, module, routes):
    fake = FakeSession(routes)
    monkeypatch.setattr(module, "session", lambda: fake)
    return fake


# --------------------------------------------------------------------------
# Pennsylvania DCNR
# --------------------------------------------------------------------------

PA_1004 = "https://gis.dcnr.pa.gov/publications/Default.aspx?id=1004"
PA_DOC = "https://elibrary.dcnr.pa.gov/GetDocument?docId=5086262&DocName=Map23-02_SurfGeo_MzBasinBucksCo"
PA_STREAM = (
    "https://elibrary.dcnr.pa.gov/PDFProvider.ashx?action=PDFStream&docID=5086262&chksum="
    "&revision=1&docName=Map23-02_SurfGeo_MzBasinBucksCo&nativeExt=zip&PromptToSave=True"
    "&Size=35104159&ViewerMode=1&overlay=0"
)


@pytest.mark.parametrize(
    "url, expected",
    [
        (PA_1004, 1004),
        ("https://maps.dcnr.pa.gov/publications/Default.aspx?id=41", 41),
        ("http://maps.dcnr.pa.gov/publications/default.aspx?ID=575", 575),
        ("https://maps.dcnr.pa.gov/publications/Default.aspx", None),
        (
            "https://www.dcnr.pa.gov/Geology/PublicationsAnddata/Pages/default.aspx",
            None,
        ),
        ("https://elibrary.dcnr.pa.gov/GetDocument?docId=1", None),
    ],
)
def test_pa_publication_id(url, expected):
    assert publication_id(url) == expected
    assert PaDcnrResolver().matches(url) is (expected is not None)


def test_pa_download_link_upgrades_http():
    assert download_link(fixture("pa_dcnr/pub_1004.html"), PA_1004) == PA_DOC
    # Older pages link the library over http; it 301s to https.
    url = download_link(
        fixture("pa_dcnr/pub_41.html"),
        "https://maps.dcnr.pa.gov/publications/Default.aspx?id=41",
    )
    assert (
        url
        == "https://elibrary.dcnr.pa.gov/GetDocument?docId=1751029&DocName=A174c_Geo-MinRes_BerwickQuad"
    )


def test_pa_stream_link():
    url = stream_link(fixture("pa_dcnr/getdocument_5086262.html"), PA_DOC)
    assert url == PA_STREAM
    assert stream_file_type(url) == "zip"


def test_pa_resolve(monkeypatch):
    use_session(
        monkeypatch,
        pa_dcnr,
        {
            PA_1004: FakeResponse(PA_1004, fixture("pa_dcnr/pub_1004.html")),
            PA_DOC: FakeResponse(PA_DOC, fixture("pa_dcnr/getdocument_5086262.html")),
        },
    )
    [c] = list(PaDcnrResolver().resolve(PA_1004))
    assert (c.url, c.file_type, c.resolver) == (PA_STREAM, "zip", "pa_dcnr")


def test_pa_page_without_button_is_no_files(monkeypatch):
    use_session(
        monkeypatch,
        pa_dcnr,
        {PA_1004: FakeResponse(PA_1004, "<html><body>gone</body></html>")},
    )
    with pytest.raises(PaDcnrFileUnavailable) as exc:
        list(PaDcnrResolver().resolve(PA_1004))
    assert classify_exception(exc.value, PA_1004).status == "no_files"


# --------------------------------------------------------------------------
# OJS (Indiana Journal of Earth Sciences)
# --------------------------------------------------------------------------

IJES = "https://scholarworks.iu.edu/journals/index.php/IJES/article"


@pytest.mark.parametrize(
    "url, expected",
    [
        (f"{IJES}/view/36220", ("/journals/index.php/IJES/article", "36220", None)),
        (
            f"{IJES}/view/36220/39581",
            ("/journals/index.php/IJES/article", "36220", "39581"),
        ),
        (
            f"{IJES}/download/36220/39581",
            ("/journals/index.php/IJES/article", "36220", "39581"),
        ),
        ("https://scholarworks.iu.edu/journals/index.php/IJES/issue/view/2282", None),
        ("https://example.org/index.php/J/article/view/1", None),  # host not listed
    ],
)
def test_ojs_parse_article_url(url, expected):
    assert parse_article_url(url) == expected


def test_ojs_parse_galleys():
    galleys = parse_galleys(fixture("ojs/ijes_36220.html"), f"{IJES}/view/36220")
    assert galleys == [
        ("39585", "PDF", "pdf"),
        ("39581", "Database", None),
        ("39582", "Open access", None),
        ("39583", "Metadata", None),
        ("39584", "Readme", None),
    ]


def test_ojs_resolve_emits_download_urls(monkeypatch):
    url = f"{IJES}/view/36220"
    use_session(
        monkeypatch, ojs, {url: FakeResponse(url, fixture("ojs/ijes_36220.html"))}
    )
    cands = list(OjsResolver().resolve(url))
    assert [c.url for c in cands] == [
        f"{IJES}/download/36220/{g}"
        for g in ("39585", "39581", "39582", "39583", "39584")
    ]
    assert {c.resolver for c in cands} == {"ojs"}


def test_ojs_pdf_only_article(monkeypatch):
    url = f"{IJES}/view/29173"
    use_session(
        monkeypatch, ojs, {url: FakeResponse(url, fixture("ojs/ijes_29173.html"))}
    )
    [c] = list(OjsResolver().resolve(url))
    assert (c.url, c.file_type) == (f"{IJES}/download/29173/34699", "pdf")


def test_ojs_galley_link_needs_no_fetch(monkeypatch):
    use_session(monkeypatch, ojs, {})
    [c] = list(OjsResolver().resolve(f"{IJES}/view/36220/39581"))
    assert c.url == f"{IJES}/download/36220/39581"


def test_ojs_no_galleys(monkeypatch):
    url = f"{IJES}/view/1"
    use_session(monkeypatch, ojs, {url: FakeResponse(url, "<html></html>")})
    with pytest.raises(OjsGalleysUnavailable):
        list(OjsResolver().resolve(url))


# --------------------------------------------------------------------------
# Esploro (Iowa Research Online)
# --------------------------------------------------------------------------

MMS = "9984438814902771"
ASSET_PAGE = f"https://iro.uiowa.edu/esploro/outputs/map/{MMS}"
API = f"https://iro.uiowa.edu/esplorows/rest/research/fullAssetPage/assets/{MMS}"
DELIVERY = "https://iro.uiowa.edu/view/delivery/01IOWA_INST/12889550610002771/13889561670002771"


def asset():
    return json.loads(fixture(f"esploro/iro_asset_{MMS}.json"))


@pytest.mark.parametrize(
    "url, ok",
    [
        (ASSET_PAGE, True),
        (
            f"https://iro.uiowa.edu/esploro/outputs/map/Surficial-Geologic-Map-of-Benton-County/{MMS}",
            True,
        ),
        ("https://doi.org/10.25820/map.006647", True),
        ("https://doi.org/10.25820/006293", True),
        ("https://doi.org/10.14434/ijes.v2i0.29173", False),
        ("https://iro.uiowa.edu/esploro/", False),
    ],
)
def test_esploro_matches(url, ok):
    assert EsploroResolver().matches(url) is ok


def test_esploro_claims_its_dois():
    # canonicalize() must not follow 10.25820 DOIs to the 403ing SPA.
    assert resolve_links.claims_identifier("https://doi.org/10.25820/map.006647")
    assert not resolve_links.claims_identifier(
        "https://doi.org/10.14434/ijes.v2i0.29173"
    )


def test_esploro_files_from_asset():
    [c] = files_from_asset(asset(), "iro.uiowa.edu")
    assert (c.url, c.file_type, c.resolver) == (DELIVERY, "pdf", "esploro")


def test_esploro_skips_embargoed_and_offline_files():
    from datetime import date

    payload = asset()
    meta = payload["esploroAssetForPortalFullAssetPage"]["filesMetadata"]
    meta[0]["esploroFileModel"]["fileEmbargoExpiryDateEsploro"] = "2030-01-01"
    assert files_from_asset(payload, "iro.uiowa.edu", today=date(2026, 11, 17)) == []
    assert len(files_from_asset(payload, "iro.uiowa.edu", today=date(2031, 1, 1))) == 1
    meta[0]["esploroFileModel"]["fileEmbargoExpiryDateEsploro"] = ""
    meta[0]["esploroFileModel"]["inStorage"] = False
    assert files_from_asset(payload, "iro.uiowa.edu") == []


def test_esploro_falls_back_to_download_url():
    payload = asset()
    model = payload["esploroAssetForPortalFullAssetPage"]["filesMetadata"][0][
        "esploroFileModel"
    ]
    del model["repId"]
    [c] = files_from_asset(payload, "iro.uiowa.edu")
    assert c.url.startswith("https://iro.uiowa.edu/view/pdfCoverPage?")


def test_esploro_resolve_doi(monkeypatch):
    looked_up = []

    def lookup(proxy, handle):
        looked_up.append((proxy, handle))
        return ASSET_PAGE

    monkeypatch.setattr(esploro, "lookup_handle", lookup)
    fake = use_session(monkeypatch, esploro, {API: FakeResponse(API, payload=asset())})
    [c] = list(EsploroResolver().resolve("https://doi.org/10.25820/map.006647"))
    assert looked_up == [("doi.org", "10.25820/map.006647")]
    assert c.url == DELIVERY
    assert fake.calls[0][1]["params"]["institution"] == "01IOWA_INST"


def test_esploro_asset_without_files(monkeypatch):
    payload = asset()
    payload["esploroAssetForPortalFullAssetPage"]["filesMetadata"] = []
    use_session(monkeypatch, esploro, {API: FakeResponse(API, payload=payload)})
    with pytest.raises(EsploroAssetUnavailable) as exc:
        list(EsploroResolver().resolve(ASSET_PAGE))
    assert classify_exception(exc.value, ASSET_PAGE).status == "no_files"


# --------------------------------------------------------------------------
# Routing and the Hyrax sniff pattern
# --------------------------------------------------------------------------


def test_hyrax_download_with_locale_query_is_a_download():
    assert looks_like_download("https://datacore.iu.edu/downloads/c821gj78w?locale=en")
    assert looks_like_download("https://datacore.iu.edu/downloads/c821gj78w")
    assert not looks_like_download("https://datacore.iu.edu/downloads/c821gj78w/extra")


def test_pa_landing_page_is_generic():
    url = "https://www.dcnr.pa.gov/Geology/PublicationsAnddata/Pages/default.aspx"
    assert resolve_links.is_shared_page(url, 1)


@pytest.mark.parametrize(
    "url, name",
    [
        (PA_1004, "pa_dcnr"),
        (f"{IJES}/view/36220", "ojs"),
        (ASSET_PAGE, "esploro"),
        ("https://doi.org/10.25820/map.006647", "esploro"),
    ],
)
def test_routing(url, name):
    first = next(r for r in resolve_links.RESOLVERS if r.matches(url))
    assert first.name == name
