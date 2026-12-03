"""Issue #43 sources: BEG store, Wyoming SGS, Alabama GSA, Minnesota DNR.

Fixtures (fetched 2026-11-17):
- long_tail_b/ngmdb_records.json: the 52 NGMDB records in the issue
  (id, publisher, series, title, links from the fact page)
- beg_store/ofm0272.html, ofm0297.html: BEG store product pages
- wsgs/sheet_subset.csv: the WSGS publication sheet rows for our records
- wsgs/sales_wsgs-2021-ofr-03.html: a sales.wsgs.wyo.gov store item
- gsa_alabama/geo_maps.json: the GSA quadrangle catalog
- mn_dnr/county-geo-atlas.html, c11b_met.html: MN DNR atlas index and
  the C-11 Part B GIS metadata page
"""

import json
from pathlib import Path

import pytest
import requests

from links import resolve_links
from rocktalk.resolvers.base import Unobtainable
from rocktalk.resolvers.beg_store import (
    BegStoreCatalogResolver,
    BegStoreResolver,
    is_product_url,
    is_store_root,
    ofm_number,
    parse_product,
)
from rocktalk.resolvers.catalog import SeedRecord
from rocktalk.resolvers.gsa_alabama import (
    GsaAlabamaCatalogResolver,
    match_record as al_match,
    parse_catalog as al_parse,
    pub_id_from_series,
)
from rocktalk.resolvers.mn_dnr_cga import (
    MnDnrCgaCatalogResolver,
    match_record as mn_match,
    parse_catalog as mn_parse,
    parse_gis_page,
)
from rocktalk.resolvers.wsgs import (
    Sheet,
    WsgsPubUnavailable,
    WsgsResolver,
    parse_sales_item,
    pub_id_from_url,
)

FIX = Path(__file__).parent / "fixtures"
BEG = "https://store.beg.utexas.edu"


@pytest.fixture(scope="module")
def records():
    return {
        r["ngmdb_id"]: r
        for r in json.loads((FIX / "long_tail_b/ngmdb_records.json").read_text())
    }


def seeds_for(records, url):
    return [
        SeedRecord(
            seed_page_id=str(r["ngmdb_id"]),
            title=r["title"],
            series=r["series"],
            year=r["year"],
        )
        for r in records.values()
        if url in r["links"]
    ]


def http_error(code):
    resp = requests.Response()
    resp.status_code = code
    return requests.HTTPError(f"HTTP {code}", response=resp)


# --------------------------------------------------------------------------
# BEG store
# --------------------------------------------------------------------------


def _beg_fixture(name):
    html = (FIX / "beg_store" / name).read_text()
    return parse_product(html, f"{BEG}/publications/open-file-map/{name[:-5]}")


@pytest.mark.parametrize(
    "url, product, root",
    [
        (f"{BEG}/publications/open-file-map/ofm0284", True, False),
        (f"{BEG}/publications/open-file-map/OFM0297", True, False),
        (f"{BEG}/product/3980", True, False),
        (f"{BEG}/", False, True),
        (BEG, False, True),
        (f"{BEG}/publications/open-file-map", False, False),  # series listing
        (f"{BEG}/files/BEG-OFM0272D.pdf", False, False),
        ("https://www.beg.utexas.edu/publications/open-file-map/ofm0284", False, False),
    ],
)
def test_beg_url_kinds(url, product, root):
    assert is_product_url(url) is product
    assert is_store_root(url) is root


@pytest.mark.parametrize(
    "series, n",
    [
        ("Open-File Map No. 266", 266),
        ("Open-File Map 284", 284),
        ("Open File Map no 7", 7),
        ("Geologic Quadrangle Map 23", None),
        (None, None),
    ],
)
def test_ofm_number(series, n):
    assert ofm_number(series) == n


def test_beg_product_free_downloads_only():
    title, files, purchase = _beg_fixture("ofm0297.html")
    assert title.startswith("Geologic map of the Cove and Umbrella Point")
    assert [u for _, u in files] == [
        f"{BEG}/files/OFM/OFM0297_QAf547_Cove-Umbrella-Point-Map.pdf",
        f"{BEG}/files/OFM/TX_2024_Cove%26UmbrellaPoint_1-2_begStore.zip",
    ]
    assert purchase
    _, files, _ = _beg_fixture("ofm0272.html")
    assert [u for _, u in files] == [f"{BEG}/files/BEG-OFM0272D.pdf"]


def test_beg_resolver_yields_pdf_and_gems_zip():
    r = BegStoreResolver(fetch=lambda url: _beg_fixture("ofm0297.html"))
    out = list(r.resolve(f"{BEG}/publications/open-file-map/ofm0297"))
    assert [c.file_type for c in out] == ["pdf", "zip"]
    assert all(c.resolver == "beg_store" and c.status == "pending" for c in out)


def test_beg_product_without_free_download_is_paywalled():
    r = BegStoreResolver(fetch=lambda url: ("Some map", [], True))
    with pytest.raises(Unobtainable) as e:
        list(r.resolve(f"{BEG}/publications/geologic-quadrangle-map/gq0001"))
    assert e.value.status == "paywalled" and "print version for sale" in e.value.reason


def test_beg_catalog_matches_root_linked_records_by_ofm(records):
    root = f"{BEG}/"
    seeds = seeds_for(records, root)
    assert len(seeds) == 8

    def fetch(url):
        if url.endswith("/ofm0272"):
            return _beg_fixture("ofm0272.html")
        raise http_error(404)

    # Pretend OFM 266 were the 272 page to exercise the matched path too.
    def fetch_one_live(url):
        return fetch(url.replace("ofm0266", "ofm0272"))

    result = BegStoreCatalogResolver(fetch=fetch_one_live).resolve_catalog(root, seeds)
    by_seed = {m.seed_page_id: m for m in result.matches}
    assert by_seed["115862"].catalog_key == "OFM0266"
    assert by_seed["115862"].method == "ofm_number"
    assert [c.url for c in result.candidates] == [f"{BEG}/files/BEG-OFM0272D.pdf"]
    assert all(c.catalog_key == "OFM0266" for c in result.candidates)
    unmatched = [m for m in result.matches if m.catalog_key is None]
    assert len(unmatched) == 7
    assert by_seed["115875"].reason == (
        f"OFM 280 has no BEG store page ({BEG}/publications/open-file-map/ofm0280 -> HTTP 404)"
    )


def test_beg_catalog_propagates_server_errors(records):
    def fetch(url):
        raise http_error(503)

    with pytest.raises(requests.HTTPError):
        BegStoreCatalogResolver(fetch=fetch).resolve_catalog(
            f"{BEG}/", seeds_for(records, f"{BEG}/")
        )


def test_beg_doi_is_followed_not_claimed():
    # 10.23867 DOIs go through doi.org to the product page, which BegStoreResolver handles.
    assert not resolve_links.claims_identifier("https://doi.org/10.23867/OFM0297")


# --------------------------------------------------------------------------
# Wyoming SGS
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def sheet():
    return Sheet.from_csv((FIX / "wsgs/sheet_subset.csv").read_text())


def wsgs(sheet, item=None):
    def no_fetch(url):
        raise AssertionError("store page should not be fetched")

    return WsgsResolver(fetch_sheet=lambda: sheet, fetch_item=item or no_fetch)


@pytest.mark.parametrize(
    "url, pub",
    [
        (
            "https://www.wsgs.wyo.gov/pubs-maps/publication-search.aspx?PubID=MS-110",
            "MS-110",
        ),
        (
            "https://www.wsgs.wyo.gov/pubs-maps/publication-search.aspx?pubid=OFR-2024-1",
            "OFR-2024-1",
        ),
        ("https://www.wsgs.wyo.gov/pubs-maps/publication-search.aspx", None),
        ("https://www.wsgs.wyo.gov/products/wsgs-2025-ms-110.pdf", None),
    ],
)
def test_wsgs_pub_id(url, pub):
    assert pub_id_from_url(url) == pub


def test_wsgs_matches_both_link_kinds(sheet, records):
    r = wsgs(sheet)
    wy = [r_ for r_ in records.values() if r_["publisher"].startswith("Wyoming")]
    links = [u for rec in wy for u in rec["links"]]
    assert len(links) == 8 and all(r.matches(u) for u in links)
    assert not r.matches("https://sales.wsgs.wyo.gov/")
    assert not r.matches("https://www.wsgs.wyo.gov/products/wsgs-2025-ms-110.pdf")


def test_wsgs_pub_id_resolves_gis_and_pdf(sheet):
    out = list(
        wsgs(sheet).resolve(
            "https://www.wsgs.wyo.gov/pubs-maps/publication-search.aspx?PubID=MS-110"
        )
    )
    pending = [(c.file_type, c.url) for c in out if c.status == "pending"]
    assert pending == [
        ("zip", "https://www.wsgs.wyo.gov/products/wsgs-2025-ms-110-gdb.zip"),
        ("zip", "https://www.wsgs.wyo.gov/products/wsgs-2025-ms-110-shp.zip"),
        ("pdf", "https://www.wsgs.wyo.gov/products/wsgs-2025-ms-110.pdf"),
    ]
    skipped = {c.url.rsplit(".", 1)[-1]: c.reason for c in out if c.status == "skipped"}
    assert set(skipped) == {"tif", "kmz"}
    assert all(r.startswith("raster_only:") for r in skipped.values())


def test_wsgs_store_url_resolves_via_sheet(sheet):
    url = (
        "https://sales.wsgs.wyo.gov/preliminary-surficial-geologic-map-of-the-west-half-of-the-"
        "jackson-lake-30-x-60-quadrangle-teton-county-wyoming-2021/"
    )
    out = list(wsgs(sheet).resolve(url))
    assert "https://www.wsgs.wyo.gov/products/wsgs-2021-ofr-03-gdb.zip" in [
        c.url for c in out
    ]


def test_wsgs_unknown_store_url_falls_back_to_item_page(sheet):
    html = (FIX / "wsgs/sales_wsgs-2021-ofr-03.html").read_text()
    item = parse_sales_item(html)
    assert item == {
        "sku": "wsgs-2021-ofr-03",
        "pub_id": "OFR-2021-3",
        "price": "$25.00",
    }
    r = wsgs(sheet, item=lambda url: item)
    out = list(r.resolve("https://sales.wsgs.wyo.gov/renamed-slug/"))
    assert "https://www.wsgs.wyo.gov/products/wsgs-2021-ofr-03.pdf" in [
        c.url for c in out
    ]


def test_wsgs_store_item_missing_from_sheet_is_paywalled(sheet):
    r = wsgs(
        sheet,
        item=lambda url: {"sku": "wsgs-1900-x", "pub_id": None, "price": "$25.00"},
    )
    with pytest.raises(Unobtainable) as e:
        list(r.resolve("https://sales.wsgs.wyo.gov/something-else/"))
    assert e.value.status == "paywalled" and "$25.00" in e.value.reason


def test_wsgs_unknown_pub_id(sheet):
    with pytest.raises(WsgsPubUnavailable):
        list(
            wsgs(sheet).resolve(
                "https://www.wsgs.wyo.gov/pubs-maps/publication-search.aspx?PubID=MS-9999"
            )
        )


def test_wsgs_registered_before_generic():
    names = [r.name for r in resolve_links.RESOLVERS]
    assert names.index("wsgs") < names.index("generic_html")
    assert names.index("beg_store") < names.index("direct_file")


# --------------------------------------------------------------------------
# Alabama GSA
# --------------------------------------------------------------------------

AL_OGB = "https://www.ogb.state.al.us/gsa/geologic/mapping"
AL_GSA = "https://www.gsa.state.al.us/gsa/geologic/mapping"


@pytest.fixture(scope="module")
def al_catalog():
    return al_parse(
        json.loads((FIX / "gsa_alabama/geo_maps.json").read_text(encoding="utf-8-sig"))
    )


@pytest.mark.parametrize(
    "series, pub",
    [
        ("Quadrangle Series 46", "QS46"),
        ("Quadrangle Map Series 70", "QS70"),
        ("Bulletin 3", None),
    ],
)
def test_al_pub_id(series, pub):
    assert pub_id_from_series(series) == pub


def test_al_catalog_skips_placeholders(al_catalog):
    assert len(al_catalog) == 90
    qs46 = al_catalog["QS46"]
    assert [r for r, _ in qs46.files] == [
        "geodb",
        "shapefiles",
        "map",
        "explanation",
        "metadata",
        "readme",
    ]
    assert (
        qs46.files[2][1]
        == "https://www.gsa.state.al.us/img/Geological/Quads/QS46/QS46_Plate%201.pdf"
    )
    # GIS "under construction": only the plate PDF.
    assert [r for r, _ in al_catalog["QS66"].files] == ["map"]
    # explanation == map: emitted once.
    assert [r for r, _ in al_catalog["QS53"].files].count("map") == 1
    assert "explanation" not in [r for r, _ in al_catalog["QS53"].files]


def test_al_matches_both_hosts():
    r = GsaAlabamaCatalogResolver(fetch=dict)
    assert r.matches(AL_OGB) and r.matches(AL_GSA + "/")
    assert not r.matches("https://www.gsa.state.al.us/gsa/geologic")


def test_al_all_linked_records_match(records, al_catalog):
    r = GsaAlabamaCatalogResolver(fetch=lambda: al_catalog)
    for url, n in ((AL_OGB, 8), (AL_GSA, 2)):
        seeds = seeds_for(records, url)
        assert len(seeds) == n
        result = r.resolve_catalog(url, seeds)
        assert all(
            m.status == "matched" and m.reason is None for m in result.matches
        ), result.matches
        keys = {c.catalog_key for c in result.candidates}
        assert keys == {m.catalog_key for m in result.matches}
    # The two no-link records (attached via curated_links) are in the catalog too.
    for ngmdb_id in (108995, 110530):
        rec = records[ngmdb_id]
        entry, _, reason = al_match(rec["series"], rec["title"], al_catalog)
        assert entry is not None and reason is None


def test_al_title_mismatch_is_noted(al_catalog):
    entry, method, reason = al_match(
        "Quadrangle Series 46", "Geology of the Moontown quadrangle", al_catalog
    )
    assert entry.pub_id == "QS46" and "Cottondale" in reason


def test_al_hand_listed_generic_pattern_removed():
    assert not resolve_links.is_shared_page(AL_GSA, 1)


# --------------------------------------------------------------------------
# Minnesota DNR County Geologic Atlas, Part B
# --------------------------------------------------------------------------

MN = "https://www.dnr.state.mn.us/waters/groundwater_section/mapping/county-geo-atlas.html"


@pytest.fixture(scope="module")
def mn_catalog():
    return mn_parse((FIX / "mn_dnr/county-geo-atlas.html").read_text())


def test_mn_parse_part_b(mn_catalog):
    mower = mn_catalog[11]
    assert mower.county == "Mower"
    assert [u.rsplit("/", 1)[1] for _, u in mower.pdfs] == [
        "plate07.pdf",
        "plate08.pdf",
        "plate09.pdf",
        "plate10.pdf",
        "mower_techapp.pdf",
    ]
    assert mower.gis_page.endswith("/c11_mower/c11b_met.html")
    assert len(mn_catalog[14].pdfs) == 3 and len(mn_catalog[15].pdfs) == 4


def test_mn_gis_page_links_shapefile_zip():
    html = (FIX / "mn_dnr/c11b_met.html").read_bytes()  # UTF-16 with BOM
    base = "https://files.dnr.state.mn.us/waters/groundwater_section/mapping/cga/c11_mower/c11b_met.html"
    assert parse_gis_page(html, base) == [
        "https://files.dnr.state.mn.us/waters/groundwater_section/mapping/cga/c11_mower/c11b_shape.zip"
    ]


def test_mn_records_match(records, mn_catalog):
    seeds = seeds_for(records, MN)
    assert len(seeds) == 3
    gis = {}

    def fetch_gis(page):
        gis[page] = True
        return [page.replace("_met.html", "_shape.zip")]

    result = MnDnrCgaCatalogResolver(
        fetch=lambda: mn_catalog, fetch_gis=fetch_gis
    ).resolve_catalog(MN, seeds)
    assert sorted(m.catalog_key for m in result.matches) == ["C-11B", "C-14B", "C-15B"]
    assert len(gis) == 3
    zips = [c for c in result.candidates if c.file_type == "zip"]
    assert len(zips) == 3 and len(result.candidates) == 3 + 5 + 3 + 4


def test_mn_part_a_and_wrong_county_unmatched(mn_catalog):
    entry, reason = mn_match(
        "County Atlas Series C-11",
        "Geologic atlas of Mower County, Minnesota",
        mn_catalog,
    )
    assert entry is None and "Part B" in reason
    entry, reason = mn_match(
        "County Atlas Series C-11 [Part B]",
        "Geologic atlas of Pope County, Minnesota [Part B]",
        mn_catalog,
    )
    assert entry is None and "disagrees" in reason


def test_new_catalog_resolvers_registered():
    names = {c.name for c in resolve_links.CATALOG_RESOLVERS}
    assert {"beg_store_ofm", "gsa_alabama_quads", "mn_dnr_cga"} <= names
