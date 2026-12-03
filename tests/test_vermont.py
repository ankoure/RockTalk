"""Tests for the Vermont GS resolvers and catalog matcher (issue #30).

Fixtures in tests/fixtures/vermont are pages saved on 2026-11-17:
- open_file_reports.html: dec.vermont.gov/geological-survey/publications-gis/
  open-file-reports (the `publication-gis/ofr` path serves the same bytes)
- anrmaps_geology_index.html: anrmaps.vermont.gov/websites/geology/
- town_gw_brandon.html: dec.vermont.gov/geological-survey/groundwater/town-gw/brandon
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from links import resolve_links
from rocktalk.resolvers import http
from rocktalk.resolvers import vermont as cat
from rocktalk.resolvers.catalog import SeedRecord
from rocktalk.resolvers.vermont import VermontCatalogResolver, VermontResolver

FIXTURES = Path(__file__).parent / "fixtures" / "vermont"
OFR = "https://dec.vermont.gov/geological-survey/publications-gis/open-file-reports"


@pytest.fixture(scope="module")
def entries():
    return cat.parse_ofr_catalog((FIXTURES / "open_file_reports.html").read_text())


@pytest.fixture(scope="module")
def zips():
    return cat.parse_directory_index(
        (FIXTURES / "anrmaps_geology_index.html").read_text()
    )


# The 17 VGS records whose only link is the OFR list page (titles from
# ngmdb_item / the NGMDB fact pages) and the entry each should match.
OFR_ONLY_RECORDS = [
    (
        111822,
        "Surficial Geologic Map of the Roxbury 7 1/2 Minute Quadrangle, Vermont",
        "VG2021-3",
    ),
    (
        111823,
        "Surficial Geologic Map of the East Corinth 7 1/2 Minute Quadrangle, Vermont",
        "VG2021-4",
    ),
    (
        113298,
        "Surficial Geologic Map of the Brookfield 7.5 Minute Quadrangle, Vermont",
        "VG2022-1",
    ),
    (
        113299,
        "Surficial Geologic Map of the Mount Ellen 7.5 Minute Quadrangle, Vermont",
        "VG2022-2",
    ),
    (
        113300,
        "Surficial Geologic Map of the Lincoln 7.5 Minute Quadrangle, Vermont",
        "VG2022-3",
    ),
    (
        113301,
        "Surficial Geologic Map of the Barnet 7.5 Minute Quadrangle, Vermont",
        "VG2022-4",
    ),
    (
        113302,
        "Surficial Geologic Map of the Woodsville 7.5 Minute Quadrangle, Vermont",
        "VG2022-5",
    ),
    (
        116196,
        "Surficial Geologic Map of the Warren 7.5 Minute Quadrangle, Vermont",
        "VG2023-3",
    ),
    (
        116197,
        "Surficial Geologic Map of the Waterbury 7.5 Minute Quadrangle, Vermont",
        "VG2023-1",
    ),
    (
        116198,
        "Surficial Geologic Map of the Middlesex 7.5 Minute Quadrangle, Vermont",
        "VG2023-2",
    ),
    (
        116199,
        "Surficial Geologic Map of the Mount Worcester 7.5 Minute Quadrangle, Vermont",
        "VG2023-4",
    ),
    (
        116200,
        "Surficial Geologic Map of the Peacham 7.5 Minute Quadrangle, Vermont",
        "VG2023-5",
    ),
    (
        117026,
        "The Surficial Geology of the Montpelier 1:100,000 Quadrangle, Vermont",
        "VG2024-1",
    ),
    (
        118552,
        "Surficial Geologic Map and Cross-Sections of the Newport 7.5 Minute Quadrangle, Vermont",
        "VG2025-1",
    ),
    (
        118553,
        "Surficial Geologic Map and Cross-Sections of the Newport Center 7.5 Minute Quadrangle, Vermont",
        "VG2025-2",
    ),
    (
        118554,
        "Surficial Geologic Map and Cross-Sections of the Sutton 7.5 Minute Quadrangle, Vermont",
        "VG2025-3",
    ),
    (
        118556,
        "Surficial Geologic Map of the Newport and Newport Center Quadrangles, Vermont",
        "VG2025-2B",
    ),
]


@pytest.mark.parametrize("ngmdb_id, title, series", OFR_ONLY_RECORDS)
def test_every_ofr_only_record_matches_one_entry(entries, ngmdb_id, title, series):
    entry = cat.match_ofr(title, entries)
    assert entry is not None, ngmdb_id
    assert entry.series == series
    assert entry.files, f"{series} has no file links"


def test_parses_whole_catalog(entries):
    series = [e.series for e in entries]
    assert len(entries) > 150
    assert series[0] == "VG2025-1"
    # The page reuses one label for two different maps, which is why
    # matching goes by title.
    assert [s for s in set(series) if series.count(s) > 1] == ["VG98-335A"]


def test_entry_files_are_scoped_to_their_entry(entries):
    by_series = {e.series: e for e in entries}

    newport = by_series["VG2025-1"]
    assert (
        newport.title
        == "Surficial Geologic Map and Cross-Sections of the Newport 7.5 Minute Quadrangle, Vermont"
    )
    assert [a for a, _ in newport.files] == [
        "Report",
        "Surficial Geologic Map plus 4 cross-sections",
        "GIS data",
    ]
    assert (
        newport.files[-1][1]
        == "https://dec.vermont.gov/sites/dec/files/geo/OpenFile/VT_NewportQuad_Surficial_1-1.zip"
    )

    # Relative hrefs are made absolute.
    waterbury = by_series["VG2023-1"]
    assert (
        "GIS data",
        "https://dec.vermont.gov/sites/dec/files/geo/OpenFile/VT_2022_WaterburyQuadSurficial_1-1.zip",
    ) in waterbury.files


def test_continuation_paragraphs_join_their_entry(entries):
    # VG2024-1's four plates are in the <p> blocks after the one with the
    # series number; its GIS zip is in the first one.
    montpelier = next(e for e in entries if e.series == "VG2024-1")
    urls = [u for _, u in montpelier.files]
    assert urls[0].endswith("VT_2022_Montpelier100kSurficial_1-1.zip")
    for n in (1, 2, 3, 4):
        assert any(f"VG2024-1_Plate-{n}_" in u for u in urls), n
    assert (
        montpelier.title
        == "The Surficial Geology of the Montpelier 1:100,000 Quadrangle, Vermont"
    )
    # The web map is kept, but not as a file.
    assert any("arcgis.com" in u for _, u in montpelier.other_links)


def test_hub_gis_links_are_not_files(entries):
    # Brookfield's GIS data is an ArcGIS Hub document (#10); its zip is
    # only reachable through the anrmaps index.
    brookfield = next(e for e in entries if e.series == "VG2022-1")
    assert all(u.endswith(".pdf") for _, u in brookfield.files)
    assert any("geodata.vermont.gov/documents/" in u for _, u in brookfield.other_links)


def test_normalize_title():
    assert cat.normalize_title(
        "Map of the Roxbury 7 1/2 Minute Quadrangle, Vermont"
    ) == cat.normalize_title("Map of the Roxbury 7.5 Minute Quadrangle, Vermont")
    assert (
        cat.normalize_title("The Montpelier 1:100,000 Quadrangle")
        == "the montpelier 1 100 000 quadrangle"
    )


def test_newport_and_newport_center_are_distinct(entries):
    a = cat.match_ofr(
        "Surficial Geologic Map and Cross-Sections of the Newport 7.5 Minute Quadrangle, Vermont",
        entries,
    )
    b = cat.match_ofr(
        "Surficial Geologic Map and Cross-Sections of the Newport Center 7.5 Minute Quadrangle, Vermont",
        entries,
    )
    assert (a.series, b.series) == ("VG2025-1", "VG2025-2")


def test_unknown_title_does_not_match(entries):
    assert cat.match_ofr("Surficial Geologic Map of Nowhere, Vermont", entries) is None


def test_directory_index(zips):
    assert len(zips) > 50
    assert all(
        u.startswith("https://anrmaps.vermont.gov/websites/geology/")
        and u.endswith(".zip")
        for u in zips
    )


@pytest.mark.parametrize(
    "title, expected",
    [
        # The two records that link the index next to their PDFs.
        (
            "Geology and hydrogeology of the Town of Calais, Vermont",
            "CalaisTownHydroGeo.zip",
        ),
        (
            "Surficial geology of the Cabot 7 1/2 minute quadrangle, Vermont",
            "CabotQuadrangleSurficial.zip",
        ),
        # Hub-only GIS on the OFR page; the zip is in the index.
        (
            "Surficial Geologic Map of the Brookfield 7.5 Minute Quadrangle, Vermont",
            "BrookfieldQuad_Surficial.zip",
        ),
        (
            "Surficial Geologic Map of the Mount Worcester 7.5 Minute Quadrangle, Vermont",
            "VT_2023_MountWorcesterQuadSurficial.zip",
        ),
        # Surficial is preferred over the town's rock zip...
        (
            "Surficial geology of the town of Woodstock, Vermont",
            "Woodstock_Town_Surficial.zip",
        ),
        # ...unless the title asks for bedrock.
        (
            "Bedrock geology of the town of Woodstock, Vermont",
            "Woodstock_Town_Rock.zip",
        ),
        ("Surficial geology of the town of Nowhere, Vermont", None),
    ],
)
def test_match_index_zip(zips, title, expected):
    got = cat.match_index_zip(title, zips)
    assert (got.rsplit("/", 1)[-1] if got else None) == expected


@pytest.mark.parametrize("ngmdb_id, title, series", OFR_ONLY_RECORDS)
def test_files_for_record(entries, zips, ngmdb_id, title, series):
    key, files, method = cat.files_for_record(title, OFR, entries, zips)
    assert (key, method) == (series, "ofr_title")
    exts = {u.rsplit(".", 1)[-1] for _, u in files}
    assert "pdf" in exts
    # Every OFR-only record gets a GIS zip, from the page or the index,
    # except VG2025-2B, a combined map of two quads whose zips belong to
    # VG2025-1 and VG2025-2.
    assert ("zip" in exts) is (series != "VG2025-2B")


def test_files_for_record_adds_index_zip_for_hub_entries(entries, zips):
    _, files, _ = cat.files_for_record(
        "Surficial Geologic Map of the Barnet 7.5 Minute Quadrangle, Vermont",
        OFR,
        entries,
        zips,
    )
    assert files[-1] == (
        "GIS data (anrmaps index)",
        "https://anrmaps.vermont.gov/websites/geology/BarnetQuadSurficial.zip",
    )


def test_files_for_record_index_and_unrelated(entries, zips):
    title = "Geology and hydrogeology of the Town of Calais, Vermont"
    assert cat.files_for_record(
        title, "http://anrmaps.vermont.gov/websites/geology/", entries, zips
    ) == (
        "index:CalaisTownHydroGeo.zip",
        [
            (
                "GIS data",
                "https://anrmaps.vermont.gov/websites/geology/CalaisTownHydroGeo.zip",
            )
        ],
        "index_place_name",
    )
    key, files, reason = cat.files_for_record(
        title, "https://example.org/", entries, zips
    )
    assert (key, files) == (None, [])
    assert reason.startswith("not a VGS catalog page")


def test_duplicate_series_labels_get_distinct_keys(entries):
    keys = [e.key for e in entries]
    assert len(keys) == len(set(keys))
    assert [k for k in keys if k.startswith("VG98-335A")] == [
        "VG98-335A#1",
        "VG98-335A#2",
    ]
    assert next(e for e in entries if e.series == "VG2025-1").key == "VG2025-1"


# --- resolver -------------------------------------------------------------


@pytest.mark.parametrize(
    "url, expected",
    [
        # The shared catalogs belong to VermontCatalogResolver.
        (OFR, False),
        ("https://dec.vermont.gov/geological-survey/publication-gis/ofr", False),
        ("http://anrmaps.vermont.gov/websites/geology/", False),
        ("https://dec.vermont.gov/geological-survey/groundwater/town-gw/brandon", True),
        # Files go to direct_file.
        (
            "http://anrmaps.vermont.gov/websites/geology/Wallingford_Town_Surficial.zip",
            False,
        ),
        (
            "https://anrweb.vt.gov/PubDocs/DEC/GEO/OpenFileReps/VG2006Wallingford.pdf",
            False,
        ),
        (
            "https://dec.vermont.gov/sites/dec/files/geo/OpenFile/Rutland%20Final%20Report%202009.pdf",
            False,
        ),
        # The Hub document belongs to the ArcGIS item resolver (#10).
        (
            "https://gis-vtanr.hub.arcgis.com/documents/surficial-geologic-map-of-the-pico-peak-quadrangle-vermont/about",
            False,
        ),
    ],
)
def test_matches(url, expected):
    assert VermontResolver().matches(url) is expected


# --- catalog resolver -------------------------------------------------------

CATALOG_URLS = [
    OFR,
    "https://dec.vermont.gov/geological-survey/publication-gis/ofr",
    "https://www.dec.vermont.gov/geological-survey/publication-gis/ofr/",
    "http://anrmaps.vermont.gov/websites/geology/",
    "https://anrmaps.vermont.gov/websites/geology",
]


@pytest.mark.parametrize("url", CATALOG_URLS)
def test_catalog_resolver_claims_the_shared_pages(url):
    assert VermontCatalogResolver().matches(url)
    # resolve_links checks CATALOG_RESOLVERS first, so these never reach
    # generic_html.
    assert isinstance(
        next(c for c in resolve_links.CATALOG_RESOLVERS if c.matches(url)),
        VermontCatalogResolver,
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://dec.vermont.gov/geological-survey/groundwater/town-gw/brandon",
        "http://anrmaps.vermont.gov/websites/geology/Wallingford_Town_Surficial.zip",
        "https://dec.vermont.gov/geological-survey/publications-gis",
    ],
)
def test_catalog_resolver_leaves_other_pages(url):
    assert not VermontCatalogResolver().matches(url)


def _fixture_fetch(url):
    if url == cat.INDEX_URL:
        return (FIXTURES / "anrmaps_geology_index.html").read_text()
    assert url == cat.OFR_URLS[0], url
    return (FIXTURES / "open_file_reports.html").read_text()


def _seed(i, title):
    return SeedRecord(seed_page_id=f"seed-{i}", title=title, series=None, year=None)


def test_catalog_resolver_matches_every_ofr_only_record():
    seeds = [_seed(i, t) for i, t, _ in OFR_ONLY_RECORDS]
    seeds.append(_seed(0, "Surficial Geologic Map of Nowhere, Vermont"))
    res = VermontCatalogResolver(fetch=_fixture_fetch).resolve_catalog(OFR, seeds)

    by_seed = {m.seed_page_id: m for m in res.matches}
    for i, _, series in OFR_ONLY_RECORDS:
        m = by_seed[f"seed-{i}"]
        assert (m.status, m.catalog_key, m.method) == ("matched", series, "ofr_title")
    nowhere = by_seed["seed-0"]
    assert nowhere.status == "unmatched"
    assert nowhere.reason.startswith("no Open File Report entry has the title")

    # Every file is tagged with its entry, once, under the catalog's name.
    urls = [c.url for c in res.candidates]
    assert len(urls) == len(set(urls))
    assert {c.resolver for c in res.candidates} == {"vermont_vgs"}
    assert {c.catalog_key for c in res.candidates} == {
        s for _, _, s in OFR_ONLY_RECORDS
    }
    barnet = [c for c in res.candidates if c.catalog_key == "VG2022-4"]
    assert (
        "https://anrmaps.vermont.gov/websites/geology/BarnetQuadSurficial.zip",
        "zip",
    ) in {(c.url, c.file_type) for c in barnet}
    assert all(c.file_type == "pdf" for c in barnet if not c.url.endswith(".zip"))


def test_catalog_resolver_index_only_fetches_the_index():
    fetched = []

    def fetch(url):
        fetched.append(url)
        return _fixture_fetch(url)

    seeds = [
        _seed(1, "Geology and hydrogeology of the Town of Calais, Vermont"),
        _seed(2, "Surficial geology of the Cabot 7 1/2 minute quadrangle, Vermont"),
    ]
    res = VermontCatalogResolver(fetch=fetch).resolve_catalog(
        "http://anrmaps.vermont.gov/websites/geology/", seeds
    )
    assert fetched == [cat.INDEX_URL]
    assert [(m.catalog_key, m.method) for m in res.matches] == [
        ("index:CalaisTownHydroGeo.zip", "index_place_name"),
        ("index:CabotQuadrangleSurficial.zip", "index_place_name"),
    ]
    assert [(c.url.rsplit("/", 1)[-1], c.catalog_key) for c in res.candidates] == [
        ("CalaisTownHydroGeo.zip", "index:CalaisTownHydroGeo.zip"),
        ("CabotQuadrangleSurficial.zip", "index:CabotQuadrangleSurficial.zip"),
    ]


class FakeResponse:
    def __init__(self, url, text):
        self.url = url
        self.text = text

    def raise_for_status(self):
        pass


def test_town_page_harvests_body_files_only(monkeypatch):
    url = "https://dec.vermont.gov/geological-survey/groundwater/town-gw/brandon"
    html = (FIXTURES / "town_gw_brandon.html").read_text()
    monkeypatch.setattr(
        http, "_session", SimpleNamespace(get=lambda u, **kw: FakeResponse(u, html))
    )

    got = list(VermontResolver().resolve(url))
    urls = [c.url for c in got]
    assert (
        "https://dec.vermont.gov/sites/dec/files/geo/GWTowns/BrandonSurfMap10_08.pdf"
        in urls
    )
    assert all(
        u.startswith("https://dec.vermont.gov/sites/dec/files/geo/") for u in urls
    )
    assert len(urls) == len(set(urls))
    assert {c.resolver for c in got} == {"vermont"}
    # Scanned-map images count as files since direct_file learned .png/.jpg (#8).
    assert {c.file_type for c in got} == {"pdf", "png"}
