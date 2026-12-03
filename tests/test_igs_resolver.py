"""Idaho Geological Survey product-page parser and resolver (issue #38).

Fixtures are saved copies of live product pages (2026-11-17):
- DWM-186: older layout, zip under GIS_data/ with a ReadMe link
- DWM-227: newer "GIS package" layout, map PDF + zip only
- DGM-7: statewide database, two zips, no map PDF
"""

from pathlib import Path

import pytest

from rocktalk.parsers.igs import extract_igs_product
from rocktalk.resolvers.igs import IdahoResolver, NoFreeDownloads

FIXTURES = Path(__file__).parent / "fixtures"
BASE = "https://www.idahogeology.org"


def page(product):
    return (FIXTURES / f"igs_product_{product}.html").read_text()


def candidates(product, page_url=None):
    url = page_url or f"{BASE}/product/{product}"
    return list(IdahoResolver().candidates_from_html(page(product), url))


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://www.idahogeology.org/product/dwm-186", True),
        ("https://www.idahogeology.org/Product/DGM-7", True),
        ("https://idahogeology.org/product/DWM-208", True),
        ("http://www.idahogeology.org/PRODUCT/DWM-180", True),
        ("https://www.idahogeology.org/products", False),
        (
            "https://www.idahogeology.org/pub/Digital_Data/Digital_Web_Maps/DWM-208.pdf",
            False,
        ),
        ("https://evil-idahogeology.org/product/DWM-1", False),
        ("https://www.idahogeology.org.example.com/product/DWM-1", False),
    ],
)
def test_matches(url, expected):
    assert IdahoResolver().matches(url) is expected


def test_dwm186_downloads_and_readme():
    got = {(c.url, c.file_type) for c in candidates("DWM-186")}
    gis = f"{BASE}/pub/Digital_Data/Digital_Web_Maps/GIS_data"
    assert got == {
        (f"{BASE}/pub/Digital_Data/Digital_Web_Maps/HawleyGulch_DWM-186_m.pdf", "pdf"),
        (f"{gis}/HawleyGulch_DWM-186_Metadata.pdf", "pdf"),
        (f"{gis}/HawleyGulch_DWM-186.zip", "zip"),
        (f"{gis}/HawleyGulch_DWM-186-IGS_readme.pdf", "pdf"),
    }


def test_site_chrome_links_are_ignored():
    # The landslide brochure is in the nav of every page.
    assert "landSld_bro_final.pdf" in page("DWM-186")
    for product in ("DWM-186", "DWM-227", "DGM-7"):
        urls = [c.url for c in candidates(product)]
        assert all("/pub/Digital_Data/" in u for u in urls), urls


def test_dwm227_newer_layout():
    got = sorted((c.url, c.file_type) for c in candidates("DWM-227"))
    assert got == [
        (f"{BASE}/pub/Digital_Data/Digital_Web_Maps/IGS-DWM-227-Dingle.pdf", "pdf"),
        (f"{BASE}/pub/Digital_Data/Digital_Web_Maps/IGS-DWM-227-Dingle.zip", "zip"),
    ]


def test_dgm7_two_zips():
    zips = sorted(
        c.url.rsplit("/", 1)[1] for c in candidates("DGM-7") if c.file_type == "zip"
    )
    assert zips == ["NorthIdahoGeologicMapDatabase_DGM-7.zip", "swgmgdb_id_igs.zip"]


def test_candidates_are_tagged_and_absolute():
    # Bare-host page URL: hrefs resolve against whatever host served the page.
    cs = candidates("DWM-186", page_url="https://idahogeology.org/product/dwm-186")
    assert cs and all(c.resolver == "igs" for c in cs)
    assert all(c.url.startswith("https://idahogeology.org/pub/") for c in cs)


def test_parser_metadata():
    p = extract_igs_product(page("DWM-186"))
    assert p["catalog"] == "Digital Web Maps (DWM): DWM-186"
    assert p["title"].startswith("Geologic Map of the Hawley Gulch Quadrangle")
    zip_row = next(d for d in p["downloads"] if d["href"].endswith(".zip"))
    assert zip_row == {
        "href": "/pub/Digital_Data/Digital_Web_Maps/GIS_data/HawleyGulch_DWM-186.zip",
        "kind": "download",
        "row": 2,
        "label": "GIS Data",
        "format": "zip",
        "size_kb": 16514,
        "data_formats": "ESRI File GeoDatabase, ESRI Personal Geodatabase, Shapefiles, MS Access",
    }
    readme = next(d for d in p["downloads"] if d["kind"] == "readme")
    assert readme["row"] == 2


def test_page_without_download_card_raises():
    html = "<html><body><h3><span id='ContentPlaceHolder1_PubCatInfo'>Map (M): M-1</span></h3></body></html>"
    with pytest.raises(NoFreeDownloads, match="M-1"):
        list(IdahoResolver().candidates_from_html(html, f"{BASE}/product/M-1"))
