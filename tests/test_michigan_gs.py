"""Michigan Geological Survey source (#39): resolvers, downloader naming
and the curated-links file. All offline; item JSON is trimmed from
www.arcgis.com/sharing/rest/content/items/<id>?f=json (2026-11-17)."""

from urllib.parse import urlparse

import pytest

from links import add_curated_links
from ingest.download_worker import _pick_basename
from rocktalk.resolvers.arcgis_item import (
    ArcGISItemResolver,
    candidates_for_item,
    data_url,
    item_id_from_url,
)
from rocktalk.resolvers.direct_file import DirectFileResolver
from rocktalk.resolvers.unobtainable import UnobtainableResolver
from rocktalk.triage import Unresolvable

MUSKEGON = "9f3936163d444d79aad732ccb6f7300c"


# --- ArcGIS item URLs -------------------------------------------------------


@pytest.mark.parametrize(
    "url, expected",
    [
        # Every ArcGIS form NGMDB uses for Michigan records.
        (
            f"https://wmugeography.maps.arcgis.com/sharing/rest/content/items/{MUSKEGON}/data",
            MUSKEGON,
        ),
        (
            "https://wmugeography.maps.arcgis.com/home/item.html?id=080d58b6fad64bef960cbac3a35d9a47",
            "080d58b6fad64bef960cbac3a35d9a47",
        ),
        (
            "https://michigan-geological-survey-hub-wmugeography.hub.arcgis.com/documents/"
            "596ede4737d3487a8008fd5d1e227ada/about",
            "596ede4737d3487a8008fd5d1e227ada",
        ),
        (
            f"https://www.arcgis.com/sharing/rest/content/items/{MUSKEGON.upper()}",
            MUSKEGON,
        ),
        # Not item URLs (a Hub slug is matched, but via hub_slug_from_url).
        ("https://wmugeography.maps.arcgis.com/home/item.html?id=nope", None),
        (
            "https://services.arcgis.com/x/arcgis/rest/services/Geo/FeatureServer/0",
            None,
        ),
        (f"https://example.com/sharing/rest/content/items/{MUSKEGON}/data", None),
    ],
)
def test_item_id_from_url(url, expected):
    assert item_id_from_url(url) == expected
    assert ArcGISItemResolver().matches(url) == (expected is not None)


def test_pdf_item_resolves_to_canonical_data_url():
    item = {"id": MUSKEGON, "type": "PDF", "name": "MuskegonSG.pdf", "size": 54138727}
    [c] = candidates_for_item(item, "arcgis_item")
    assert c.url == f"https://www.arcgis.com/sharing/rest/content/items/{MUSKEGON}/data"
    assert (c.file_type, c.status) == ("pdf", "pending")


@pytest.mark.parametrize(
    "item_type, name, file_type",
    [
        ("File Geodatabase", "MI_2024_Cass_County_1-submittal.zip", "zip"),
        ("Shapefile", "MI_2021_Allegan_County_1-submittal.zip", "zip"),
        ("File Geodatabase", "", "zip"),  # no name: fall back on the type
    ],
)
def test_gis_items_are_zip_files(item_type, name, file_type):
    item = {"id": "7205fa18fbe0427c8444bd88c5d090fb", "type": item_type, "name": name}
    [c] = candidates_for_item(item, "arcgis_item")
    assert c.file_type == file_type
    assert c.url == data_url(item["id"])


def test_document_link_follows_file_url():
    item = {
        "id": "87b001bf" + "0" * 24,
        "type": "Document Link",
        "url": "https://www.nj.gov/dep/njgs/geodata/dgs99-3.zip",
    }
    [c] = candidates_for_item(item, "arcgis_item")
    assert (c.url, c.file_type) == (item["url"], "zip")


def test_unsupported_item_type_raises():
    with pytest.raises(Unresolvable, match="Notebook") as e:
        candidates_for_item({"id": "b" * 32, "type": "Notebook"}, "arcgis_item")
    assert e.value.status == "no_files"


# --- Known dead ends ------------------------------------------------------


@pytest.mark.parametrize(
    "url, reason_prefix",
    [
        (
            "https://secure.touchnet.net/C21782_ustores/web/product_detail.jsp?PRODUCTID=1979&SINGLESTORE=true",
            "paywalled:",
        ),
        (
            "https://secure.touchnet.net/C21782_ustores/web/product_detail.jsp?PRODUCTID=3926&SINGLESTORE=true",
            "paywalled:",
        ),
        # The store's current host.
        (
            "https://secure.touchnet.com/C21782_ustores/web/product_detail.jsp?PRODUCTID=2569&SINGLESTORE=true",
            "paywalled:",
        ),
        ("https://wmich.edu/geologysurvey", "needs_catalog_match:"),
    ],
)
def test_unobtainable_links_are_recorded_as_skipped(url, reason_prefix):
    r = UnobtainableResolver()
    assert r.matches(url)
    [c] = r.resolve(url)
    assert (c.url, c.status) == (url, "skipped")
    assert c.reason.startswith(reason_prefix)


@pytest.mark.parametrize(
    "url",
    [
        "https://wmich.edu/geologysurvey/products/map.pdf",
        "https://secure.touchnet.net/somewhere/else.pdf",
        "https://www.esrs.wmich.edu/mgs/products/quad/ColonQuad.pdf",
    ],
)
def test_unobtainable_rules_stay_narrow(url):
    assert not UnobtainableResolver().matches(url)


def test_wmu_quad_pdfs_are_direct_files():
    url = "https://www.esrs.wmich.edu/mgs/products/quad/EDWARDSBURG_GLGMC_SGM20-03R.pdf"
    [c] = DirectFileResolver().resolve(url)
    assert c.file_type == "pdf"


# --- Downloader object names -------------------------------------------------


def test_basename_prefers_content_disposition():
    disposition = (
        'attachment; filename="MI_2021_Allegan_County_1-submittal.zip"; size=90884008'
    )
    assert (
        _pick_basename(data_url("b" * 32), "zip", disposition)
        == "MI_2021_Allegan_County_1-submittal.zip"
    )


def test_basename_appends_file_type_to_extensionless_url():
    assert _pick_basename(data_url(MUSKEGON), "pdf") == "data.pdf"
    assert _pick_basename(data_url(MUSKEGON), "arcgis_service") == "data"


def test_basename_keeps_url_name_with_extension():
    assert _pick_basename("https://x.org/a/ColonQuad.pdf", "pdf") == "ColonQuad.pdf"


# --- Curated links -------------------------------------------------------------


def test_curated_links_are_valid_and_resolvable():
    rows = list(add_curated_links.load_rows())
    assert rows, "no curated rows found"
    # A page may be linked from two records (Colorado GS OF-96-01's page from
    # its own record and from OF-14-14, whose DMU it holds), not twice from one.
    links = [(r["ngmdb_id"], r["url"]) for r in rows]
    assert len(links) == len(set(links)), "duplicate curated link"
    for row in rows:
        # Every curated Michigan link is an ArcGIS item the new resolver
        # handles, or a WMU esrs PDF or GIS zip (a direct file).
        if row["source"] == "michigan_gs.csv":
            if urlparse(row["url"]).netloc == "www.esrs.wmich.edu":
                [c] = DirectFileResolver().resolve(row["url"])
                assert c.file_type in ("pdf", "zip"), row["url"]
                continue
            assert item_id_from_url(row["url"]), row["url"]
            assert urlparse(row["url"]).netloc == "www.arcgis.com"


def test_curated_links_cover_michigan_records_without_usable_links():
    ids = {
        r["ngmdb_id"]
        for r in add_curated_links.load_rows()
        if r["source"] == "michigan_gs.csv"
    }
    # Allegan and Cass (no NGMDB link), St. Joseph (homepage link only),
    # Kent County 2000 (store link only; a free PDF on esrs).
    assert {115256, 118093, 116276, 109558} <= ids
    # GIS packages for the nine quads NGMDB links only as PDFs.
    assert {
        117210,
        117225,
        117226,
        117227,
        117236,
        117237,
        117238,
        117239,
        117317,
    } <= ids
