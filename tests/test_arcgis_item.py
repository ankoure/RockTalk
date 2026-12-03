"""ArcGIS Online items, Hub pages, apps and service layers (#10).

Offline. Fixtures in tests/fixtures/arcgis are trimmed from the live
sharing API and REST services (2026-11-17):
  lgs_app_*        LGS "Louisiana 24K Surface Geology Map Viewer" Instant app
  lgs_webmap_*     its web map (operational layers + LGS_24k_geology_links table)
  usgs_national_*  USGS 118545 "Earth's Surface Geology (v.2, 2026)" service
  vt_pico_peak_*   VT Hub document `surficial-geologic-map-of-the-pico-peak-...`
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from ingest import download_worker
from rocktalk import arcgis_export
from rocktalk.resolvers import arcgis_item, http
from rocktalk.resolvers.arcgis_item import (
    ArcGISItemError,
    ArcGISItemResolver,
    candidates_for_item,
    hub_slug_from_url,
    item_id_from_url,
    match_hub_slug,
    referenced_item_ids,
    slugify,
)
from rocktalk.resolvers.arcgis_rest import ArcGISRestResolver
from rocktalk.resolvers.base import FollowUrl
from rocktalk.triage import Unresolvable

FIXTURES = Path(__file__).parent / "fixtures" / "arcgis"
ITEMS = "https://www.arcgis.com/sharing/rest/content/items"

LGS_APP = "df773a80b627495392971ad67d6112dc"
LGS_WEBMAP = "5a18a570db834ae0be90b3b9c4b219a9"
USGS_SURFACE = "8323586344b747c6b44731d399ec1307"
LGS_HOST = "https://services2.arcgis.com/njxlOVQKvDzk10uN/arcgis/rest/services"
LGS_LINKS_TABLE = f"{LGS_HOST}/LGS_24k_geology_links/FeatureServer/0"
USGS_SERVICE = (
    "https://services.arcgis.com/v01gqwM5QqNysAAi/arcgis/rest/services/"
    "National_Earth_Surface_v2/FeatureServer"
)
PICO_PEAK_HUB = (
    "https://gis-vtanr.hub.arcgis.com/documents/"
    "surficial-geologic-map-of-the-pico-peak-quadrangle-vermont/about"
)


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


class FakeResponse:
    def __init__(self, body, status_code=200):
        self.body = body
        self.status_code = status_code

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=None)


@pytest.fixture
def web(monkeypatch):
    """Serve {url: body}; anything else is a 404. Returns the routes and calls."""
    routes = {
        f"{ITEMS}/{LGS_APP}": fixture("lgs_app_item.json"),
        f"{ITEMS}/{LGS_APP}/data": fixture("lgs_app_data.json"),
        f"{ITEMS}/{LGS_WEBMAP}": fixture("lgs_webmap_item.json"),
        f"{ITEMS}/{LGS_WEBMAP}/data": fixture("lgs_webmap_data.json"),
        f"{ITEMS}/{USGS_SURFACE}": fixture("usgs_national_surface_item.json"),
        USGS_SERVICE: fixture("usgs_national_surface_service.json"),
        "https://vtanr.maps.arcgis.com/sharing/rest/portals/self": {
            "id": "Uzks6LSde6r23wwG"
        },
        "https://www.arcgis.com/sharing/rest/search": fixture(
            "vt_pico_peak_search.json"
        ),
        f"{ITEMS}/36f69dfe9e364c8b99b025cbfbef9a3d": fixture("vt_pico_peak_item.json"),
    }
    calls = []

    def get(url, params=None, timeout=None, **kw):
        calls.append((url, params))
        if url in routes:
            return FakeResponse(routes[url])
        return FakeResponse({}, 404)

    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    return routes, calls


# --- URL matching -------------------------------------------------------------


@pytest.mark.parametrize(
    "url, item_id",
    [
        (
            "https://experience.arcgis.com/experience/9cbdcc9d316d462cbc6c8c6714c8570d",
            "9cbdcc9d316d462cbc6c8c6714c8570d",
        ),
        (
            f"https://lsu-its.maps.arcgis.com/apps/instant/sidebar/index.html?appid={LGS_APP}",
            LGS_APP,
        ),
        (
            "https://usgs.maps.arcgis.com/home/item.html?id=8323586344b747c6b44731d399ec1307",
            USGS_SURFACE,
        ),
        (
            f"https://x.maps.arcgis.com/home/webmap/viewer.html?webmap={LGS_WEBMAP}",
            LGS_WEBMAP,
        ),
        (
            "https://hub.example.hub.arcgis.com/datasets/ca581c3623f04f13bc28142fcef22a40_0/about",
            "ca581c3623f04f13bc28142fcef22a40",
        ),
        (f"{LGS_LINKS_TABLE}?f=json", None),
    ],
)
def test_item_urls(url, item_id):
    assert item_id_from_url(url) == item_id


@pytest.mark.parametrize(
    "url, expected",
    [
        (
            PICO_PEAK_HUB,
            (
                "gis-vtanr.hub.arcgis.com",
                "surficial-geologic-map-of-the-pico-peak-quadrangle-vermont",
            ),
        ),
        (
            "https://gis-vtanr.hub.arcgis.com/datasets/vtanrgis::pico-peak",
            ("gis-vtanr.hub.arcgis.com", "vtanrgis::pico-peak"),
        ),
        # An id, not a slug (matched by item_id_from_url); not Hub; not a page.
        (
            "https://x.hub.arcgis.com/documents/596ede4737d3487a8008fd5d1e227ada/about",
            None,
        ),
        ("https://geodata.example.org/documents/pico-peak/about", None),
        ("https://gis-vtanr.hub.arcgis.com/search?q=geology", None),
    ],
)
def test_hub_slug_urls(url, expected):
    assert hub_slug_from_url(url) == expected
    by_id = item_id_from_url(url) is not None
    assert ArcGISItemResolver().matches(url) == (expected is not None or by_id)


def test_item_resolver_runs_before_generic_resolvers():
    from links.resolve_links import RESOLVERS

    names = [r.name for r in RESOLVERS]
    assert names.index("arcgis_item") < names.index("generic_html")
    url = f"https://lsu-its.maps.arcgis.com/apps/instant/sidebar/index.html?appid={LGS_APP}"
    assert next(r for r in RESOLVERS if r.matches(url)).name == "arcgis_item"


# --- REST URLs -------------------------------------------------------------------


@pytest.mark.parametrize(
    "url, expected",
    [
        (
            f"{LGS_HOST}/LA 24k Surface Geology Quadrangles/FeatureServer/0",
            f"{LGS_HOST}/LA%2024k%20Surface%20Geology%20Quadrangles/FeatureServer/0",
        ),
        (f"{LGS_LINKS_TABLE}/query?where=1%3D1&f=json", LGS_LINKS_TABLE),
        (f"{USGS_SERVICE}/", USGS_SERVICE),
        (
            "https://x.org/arcgis/rest/services/Geo/MapServer/export?bbox=1",
            "https://x.org/arcgis/rest/services/Geo/MapServer",
        ),
        ("https://x.org/arcgis/rest/services/Geo", None),
    ],
)
def test_normalize_service_url(url, expected):
    assert arcgis_export.normalize_service_url(url) == expected


def test_service_json_lists_layers_and_tables_but_not_groups():
    meta = {
        "layers": [
            {"id": 0, "name": "Geology", "subLayerIds": [1, 2], "type": "Group Layer"},
            {"id": 1, "name": "Contacts", "subLayerIds": None, "type": "Feature Layer"},
            {"id": 2, "name": "Scan", "type": "Raster Layer"},
            {"id": 3, "name": "Units"},
        ],
        "tables": [{"id": 4, "name": "DescriptionOfMapUnits"}],
    }
    assert arcgis_export.layers_from_service_json("https://s/FeatureServer", meta) == [
        "https://s/FeatureServer/1",
        "https://s/FeatureServer/3",
        "https://s/FeatureServer/4",
    ]


def test_service_error_body_is_classified(monkeypatch):
    monkeypatch.setattr(
        http,
        "_session",
        SimpleNamespace(
            get=lambda *a, **k: FakeResponse(
                {"error": {"code": 499, "message": "Token Required"}}
            )
        ),
    )
    with pytest.raises(Unresolvable) as e:
        arcgis_export.service_layer_urls(USGS_SERVICE)
    assert e.value.status == "login_required"


def test_query_rows_pages_until_transfer_limit_clears(monkeypatch):
    pages = [
        {
            "features": [{"attributes": {"quadrangle": "Ball"}}],
            "exceededTransferLimit": True,
        },
        {"features": [{"attributes": {"quadrangle": "Hammond"}}]},
    ]
    offsets = []

    def get(url, params=None, timeout=None):
        assert url == f"{LGS_LINKS_TABLE}/query"
        offsets.append(params["resultOffset"])
        return FakeResponse(pages[len(offsets) - 1])

    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    assert [r["quadrangle"] for r in arcgis_export.query_rows(LGS_LINKS_TABLE)] == [
        "Ball",
        "Hammond",
    ]
    assert offsets == [0, 1]


# --- Items ------------------------------------------------------------------------


def test_lgs_instant_app_reaches_links_table(web):
    url = f"https://lsu-its.maps.arcgis.com/apps/instant/sidebar/index.html?appid={LGS_APP}"
    cands = list(ArcGISItemResolver().resolve(url))
    assert [c.url for c in cands] == [
        f"{LGS_HOST}/tl_2025_us_county/FeatureServer/0",
        f"{LGS_HOST}/LA%2024k%20Surface%20Geology%20Quadrangles/FeatureServer/0",
        LGS_LINKS_TABLE,
    ]
    assert {(c.file_type, c.status, c.resolver) for c in cands} == {
        ("arcgis_service", "pending", "arcgis_item")
    }
    # Layer URLs in a web map need no service fetch.
    assert not any("/rest/services/" in u for u, _ in web[1])


def test_national_compilation_is_out_of_scope(web):
    url = "https://usgs.maps.arcgis.com/home/item.html?id=8323586344b747c6b44731d399ec1307"
    [c] = ArcGISItemResolver().resolve(url)
    assert (c.url, c.status) == (USGS_SERVICE, "skipped")
    assert c.reason.startswith("out_of_scope: ") and "5.8 GB" in c.reason


def test_small_feature_service_is_enumerated(web, monkeypatch):
    monkeypatch.setattr(arcgis_item, "SERVICE_MAX_BYTES", 10 * 1024**3)
    cands = list(
        ArcGISItemResolver().resolve(
            f"https://www.arcgis.com/home/item.html?id={USGS_SURFACE}"
        )
    )
    # Layers 1-6 and tables 7-13 (DescriptionOfMapUnits, ...).
    assert [c.url for c in cands] == [f"{USGS_SERVICE}/{i}" for i in range(1, 14)]
    assert all(c.status == "pending" for c in cands)


def test_vt_hub_slug_resolves_to_document_link(web):
    [c] = ArcGISItemResolver().resolve(PICO_PEAK_HUB)
    assert (c.url, c.file_type) == (
        "https://anrmaps.vermont.gov/websites/geology/PicoPeak_Quad_Surficial.zip",
        "zip",
    )
    search = next(p for u, p in web[1] if u.endswith("/search"))
    assert "orgid:Uzks6LSde6r23wwG" in search["q"]


def test_unknown_hub_slug_is_dead_link(web):
    web[0]["https://www.arcgis.com/sharing/rest/search"] = {"total": 0, "results": []}
    with pytest.raises(Unresolvable) as e:
        list(ArcGISItemResolver().resolve(PICO_PEAK_HUB))
    assert e.value.status == "dead_link"


def test_hub_slug_matching():
    a = {
        "id": "a" * 32,
        "title": "Surficial Geologic Map of the Pico Peak Quadrangle, Vermont",
        "orgId": "VT",
    }
    b = {
        "id": "b" * 32,
        "title": "Bedrock Geologic Map of the Pico Peak Quadrangle, Vermont",
        "orgId": "VT",
    }
    slug = "surficial-geologic-map-of-the-pico-peak-quadrangle-vermont"
    assert slugify(a["title"]) == slug
    assert match_hub_slug([b, a], slug) is a
    # Hub de-duplicates slugs with a numeric suffix.
    assert match_hub_slug([b, a], slug + "-1") is a
    # Same title in another org loses to the site's org.
    other = dict(a, id="c" * 32, orgId="XX")
    assert match_hub_slug([other, a], slug, org_id="VT") is a
    with pytest.raises(ArcGISItemError):
        match_hub_slug([other, a], slug)
    assert match_hub_slug([b], slug) is None


def test_document_link_to_page_is_handed_back():
    item = {
        "id": "5e6c443b" + "0" * 24,
        "type": "Document Link",
        "url": "https://www.nj.gov/dep/njgs/geodata/dgs99-3.htm",
    }
    with pytest.raises(FollowUrl) as e:
        candidates_for_item(item, "arcgis_item")
    assert e.value.url == item["url"]


def test_web_map_without_services_is_webmap_only(monkeypatch):
    monkeypatch.setattr(
        arcgis_item,
        "fetch_item_data",
        lambda item_id: {
            "operationalLayers": [
                {"layerType": "WMS", "url": "https://x.org/wms"},
                {"layerType": "ArcGISFeatureLayer", "featureCollection": {}},
            ]
        },
    )
    with pytest.raises(Unresolvable) as e:
        candidates_for_item({"id": "a" * 32, "type": "Web Map"}, "arcgis_item")
    assert e.value.status == "webmap_only"


def test_broken_item_in_app_is_skipped_not_fatal(monkeypatch):
    dead, pdf = "d" * 32, "e" * 32
    monkeypatch.setattr(
        arcgis_item,
        "fetch_item_data",
        lambda item_id: {"dataSources": {"a": {"itemId": dead}, "b": {"itemId": pdf}}},
    )

    def fetch(item_id):
        if item_id == dead:
            raise Unresolvable(
                arcgis_item.classify_arcgis_item_json(
                    dead,
                    {
                        "error": {
                            "code": 400,
                            "message": "Item does not exist or is inaccessible.",
                        }
                    },
                )
            )
        return {"id": pdf, "type": "PDF", "name": "Map.pdf"}

    monkeypatch.setattr(arcgis_item, "fetch_item", fetch)
    [c] = candidates_for_item({"id": "f" * 32, "type": "Web Experience"}, "arcgis_item")
    assert c.url == arcgis_item.data_url(pdf)


def test_referenced_item_ids():
    data = {
        "map": {"itemId": "A" * 32},  # Web AppBuilder
        "values": {
            "webmap": "b" * 32,
            "mapItemCollection": ["c" * 32, "b" * 32],
        },  # Instant
        "dataSources": {"ds": {"type": "WEB_MAP", "itemId": "d" * 32}},  # Experience
        "source": "e" * 32,  # the app template, not content
        "widgets": [{"itemId": "not-an-id"}],
    }
    assert referenced_item_ids(data) == ["a" * 32, "b" * 32, "c" * 32, "d" * 32]


def test_app_reference_cycle_terminates(monkeypatch):
    a, b = "a" * 32, "b" * 32
    monkeypatch.setattr(
        arcgis_item,
        "fetch_item_data",
        lambda item_id: {"itemId": b if item_id == a else a},
    )
    monkeypatch.setattr(
        arcgis_item, "fetch_item", lambda item_id: {"id": item_id, "type": "Dashboard"}
    )
    with pytest.raises(Unresolvable):
        candidates_for_item({"id": a, "type": "Dashboard"}, "arcgis_item")


# --- REST service URLs ---------------------------------------------------------------


def test_rest_service_url_is_expanded_to_layers(web):
    cands = list(ArcGISRestResolver().resolve(f"{USGS_SERVICE}?f=json"))
    assert [c.url for c in cands] == [f"{USGS_SERVICE}/{i}" for i in range(1, 14)]


def test_rest_layer_url_needs_no_fetch(web):
    [c] = ArcGISRestResolver().resolve(f"{LGS_LINKS_TABLE}/query?where=1=1")
    assert c.url == LGS_LINKS_TABLE
    assert web[1] == []


def test_rest_image_service_is_skipped():
    [c] = ArcGISRestResolver().resolve(
        "https://x.org/arcgis/rest/services/DEM/ImageServer"
    )
    assert c.status == "skipped" and c.reason.startswith("webmap_only:")


# --- Downloader: legacy service-level rows ------------------------------------------------


class FakeConn:
    def __init__(self, log):
        self.log = log

    def execute(self, stmt, params=None):
        self.log.append((" ".join(str(stmt).split()), params))


class FakeEngine:
    def __init__(self):
        self.log = []

    def begin(self):
        engine = self

        class Ctx:
            def __enter__(self):
                return FakeConn(engine.log)

            def __exit__(self, *a):
                return False

        return Ctx()


def test_worker_expands_service_row_into_layer_rows(monkeypatch):
    monkeypatch.setattr(
        download_worker, "service_layer_urls", lambda url: [f"{url}/0", f"{url}/1"]
    )
    engine = FakeEngine()
    download_worker._handle_arcgis(
        engine, None, "bucket", "row-1", USGS_SERVICE, "page-1", 1
    )
    inserted = [
        p["url"] for sql, p in engine.log if sql.startswith("INSERT INTO filereference")
    ]
    linked = [
        p["url"]
        for sql, p in engine.log
        if sql.startswith("INSERT INTO page_filereference")
    ]
    assert inserted == linked == [f"{USGS_SERVICE}/0", f"{USGS_SERVICE}/1"]
    [(sql, params)] = [(s, p) for s, p in engine.log if "status = 'skipped'" in s]
    assert params == {"id": "row-1", "err": "expanded: 2 layer row(s) queued"}


def test_worker_retries_failed_enumeration(monkeypatch):
    def boom(url):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(download_worker, "service_layer_urls", boom)
    engine = FakeEngine()
    download_worker._handle_arcgis(
        engine, None, "bucket", "row-1", USGS_SERVICE, "page-1", 1
    )
    [(sql, params)] = engine.log
    assert params["status"] == "pending" and params["failure_status"] == "unreachable"
