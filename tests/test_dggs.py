"""Tests for the Alaska DGGS publication-page resolver (issue #17).

Fixtures in tests/fixtures/dggs are saved publication pages from
dggs.alaska.gov (2026-11-17), named by DGGS publication id.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from rocktalk.resolvers import dggs, http
from rocktalk.triage import classify_exception
from rocktalk.resolvers.dggs import (
    DataProduct,
    DggsNoFiles,
    DggsResolver,
    gems_variant,
    parse_publication,
    select_data,
)

FIXTURES = Path(__file__).parent / "fixtures" / "dggs"
PUB = "https://dggs.alaska.gov/pubs/id/{}"


class FakeResponse:
    def __init__(self, url, text, status_code=200):
        self.url = url
        self.text = text
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def fixture(pub_id):
    return (FIXTURES / f"{pub_id}.html").read_text(encoding="latin-1")


def fake_get(routes):
    """routes: {requested url: (final url, fixture id)}; anything else 404s."""
    calls = []

    def get(url, timeout=None, allow_redirects=True):
        calls.append(url)
        if url not in routes:
            return FakeResponse(url, "", 404)
        final, pub_id = routes[url]
        return FakeResponse(final, fixture(pub_id))

    return get, calls


def resolve(monkeypatch, url, routes):
    get, calls = fake_get(routes)
    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    return [c.url for c in DggsResolver().resolve(url)], calls


def names(urls):
    return [u.rsplit("/", 1)[-1] for u in urls]


@pytest.mark.parametrize(
    "url, ok",
    [
        ("https://dggs.alaska.gov/pubs/id/22081", True),
        ("https://dggs.alaska.gov/pubs/pubs?reqtype=citation&ID=731", True),
        ("http://doi.org/10.14509/29718", True),
        ("https://dx.doi.org/10.14509/29718", True),
        ("https://doi.org/10.3133/sim3340", False),
        ("https://dggs.alaska.gov/webpubs/data/pr123_kasatochi_gems_db_pkg.zip", False),
        ("https://elevation.alaska.gov/", False),
    ],
)
def test_matches(url, ok):
    assert DggsResolver().matches(url) is ok


@pytest.mark.parametrize(
    "url, pub_id",
    [
        # DDS 24's product_info cites maps both ways (#157).
        ("https://dggs.alaska.gov/pubs/id/10960", "10960"),
        ("http://dggs.alaska.gov/pubs/id/30036/", "30036"),
        ("https://doi.org/10.14509/30676", "30676"),
        ("https://dx.doi.org/10.14509/29718", "29718"),
        ("https://dggs.alaska.gov/pubs/pubs?reqtype=citation&ID=731", "731"),
        ("https://www.dggs.alaska.gov/pubs/pubs?ID=731&reqtype=Citation", "731"),
        ("https://dggs.alaska.gov/pubs/pubs?reqtype=browse&ID=731", None),
        ("https://doi.org/10.3133/sim3340", None),
        ("https://dggs.alaska.gov/webpubs/data/pr123_kasatochi_gems_db_pkg.zip", None),
        ("", None),
        (None, None),
    ],
)
def test_publication_id(url, pub_id):
    assert dggs.publication_id(url) == pub_id


@pytest.mark.parametrize(
    "name, rank",
    [
        ("pir2002_001c_eagle_a1_surficial_geo_fed_gems.zip", dggs._GEMS_FED),
        ("pr123_kasatochi_gems_db_pkg.zip", dggs._GEMS_FED),
        ("mp029_steese_white_mountains_gems.zip", dggs._GEMS_FED),
        ("ri2024_006_casadepaga_surf_gems_db_pkg_gems.zip", dggs._GEMS_FED),
        ("ri2017_005_shaktoolik_surficial_gems_geopackage.zip", dggs._GEMS_GPKG),
        ("pir2002_001c_eagle_a1_surficial_geo_fed_gems_shp.zip", dggs._GEMS_SHP),
        ("pr115_upper_chena_river_fed_gems_shapefile_pkg.zip", dggs._GEMS_SHP),
        ("ri2024_006_casadepaga_surf_gems_db_pkg_shp.zip", dggs._GEMS_SHP),
        ("pir2002_001c_eagle_a1_surficial_geo_ak_gems.zip", dggs._GEMS_AK),
        ("ri2024_006_casadepaga_surf_gems_db_pkg_ak_gems.zip", dggs._GEMS_AK),
        # Federal package published empty: AK GeMS first.
        ("pir2025_005_rooftop_ridge_ak_gems_db.zip", dggs._GEMS_AK_FIRST),
        ("pir2025_005_rooftop_ridge_gems_db.zip", dggs._GEMS_FED),
        ("ri2002_002_bigdelta_a4_geology.zip", None),
    ],
)
def test_gems_variant(name, rank):
    assert gems_variant(name) == rank


def test_parse_pir2002_1c():
    page = parse_publication(fixture(22081), PUB.format(22081))
    assert names(p.url for p in page.data) == [
        "pir2002_001c_eagle_a1_surficial_geo_ak_gems.zip",
        "pir2002_001c_eagle_a1_surficial_geo_fed_gems.zip",
        "pir2002_001c_eagle_a1_surficial_geo_fed_gems_shp.zip",
    ]
    assert page.data[0].url == (
        "https://dggs.alaska.gov/webpubs/data/pir2002_001c_eagle_a1_surficial_geo_ak_gems.zip"
    )
    assert page.data[0].format == "Vector data"
    assert page.pdfs == [
        "https://dggs.alaska.gov/webpubs/dggs/pir/oversized/pir2002_001c_sh001.pdf"
    ]
    assert page.see_also is None


def test_select_skips_supplements_and_keeps_one_gems():
    page = parse_publication(fixture(29718), PUB.format(29718))
    assert len(page.data) == 10  # 7 E-supplements + 3 GeMS variants
    chosen, note = select_data(page.data)
    assert names(p.url for p in chosen) == ["pr123_kasatochi_gems_db_pkg.zip"]
    assert note is None


def test_select_non_gems_vector():
    products = [
        DataProduct("https://x/webpubs/data/a_geology.zip", "Shapefile"),
        DataProduct("https://x/webpubs/data/a_dtm.zip", "Georeferenced raster files"),
        DataProduct("https://x/webpubs/data/a_Appendix_A_ages.zip", "Shapefile"),
    ]
    chosen, note = select_data(products)
    assert names(p.url for p in chosen) == ["a_geology.zip"]
    assert note is None


@pytest.mark.parametrize(
    "fmt, status",
    [("LAS files", "out_of_scope"), ("Georeferenced raster files", "raster_only")],
)
def test_select_reports_why_nothing_chosen(fmt, status):
    chosen, skip = select_data(
        [DataProduct("https://x/webpubs/data/a_points.zip", fmt)]
    )
    assert chosen == []
    assert skip[0] == status
    assert fmt in skip[1]


@pytest.mark.parametrize(
    "requested, final, pub_id, expected",
    [
        (
            "https://dggs.alaska.gov/pubs/id/22081",
            "https://dggs.alaska.gov/pubs/id/22081",
            22081,
            [
                "pir2002_001c_eagle_a1_surficial_geo_fed_gems.zip",
                "pir2002_001c_sh001.pdf",
            ],
        ),
        (
            # DOI redirects to the publication page.
            "http://doi.org/10.14509/29718",
            "https://dggs.alaska.gov/pubs/id/29718",
            29718,
            ["pr123_kasatochi_gems_db_pkg.zip", "pr123_sh001.pdf", "pr123.pdf"],
        ),
        (
            # Old citation URL; 13 plates plus the report text.
            "https://dggs.alaska.gov/pubs/pubs?reqtype=citation&ID=731",
            "https://dggs.alaska.gov/pubs/pubs?reqtype=citation&ID=731",
            731,
            ["mp029_steese_white_mountains_gems.zip"]
            + [f"mp029_sh{n:03d}.pdf" for n in range(1, 14)]
            + ["mp029.pdf"],
        ),
        (
            "https://dggs.alaska.gov/pubs/id/31054",
            "https://dggs.alaska.gov/pubs/id/31054",
            31054,
            ["ri2024_006_casadepaga_surf_gems_db_pkg_gems.zip"],
        ),
        (
            "https://dggs.alaska.gov/pubs/id/29723",
            "https://dggs.alaska.gov/pubs/id/29723",
            29723,
            ["ri2017_005_shaktoolik_surficial_gems_db.zip"],
        ),
        (
            "https://dggs.alaska.gov/pubs/pubs?reqtype=citation&ID=2315",
            "https://dggs.alaska.gov/pubs/pubs?reqtype=citation&ID=2315",
            2315,
            ["pr115_upper_chena_river_fed_gems_db_pkg.zip"],
        ),
        (
            # Pre-GeMS map: two shapefile zips, no variants to choose from.
            "https://dggs.alaska.gov/pubs/pubs?reqtype=citation&ID=19361",
            "https://dggs.alaska.gov/pubs/pubs?reqtype=citation&ID=19361",
            19361,
            [
                "ri2009_003_kavik_river_surficial_geologic_map.zip",
                "ri2009_003_kavik_river_topography.zip",
            ],
        ),
        (
            # PIR 2025-5: the federal gdb and geopackage are empty, so the
            # AK GeMS gdb is taken.
            "https://doi.org/10.14509/31722",
            "https://dggs.alaska.gov/pubs/id/31722",
            31722,
            ["pir2025_005_rooftop_ridge_ak_gems_db.zip", "pir2025_005_sh001.pdf"],
        ),
        (
            # Bathymetry/sonar RDF: only rasters, LAS, hypack -> report PDF only.
            "https://dggs.alaska.gov/pubs/id/30954",
            "https://dggs.alaska.gov/pubs/id/30954",
            30954,
            ["rdf2023_001.pdf"],
        ),
    ],
)
def test_resolve(monkeypatch, requested, final, pub_id, expected):
    urls, calls = resolve(monkeypatch, requested, {requested: (final, pub_id)})
    data = [u for u in urls if u.endswith(".zip")]
    assert names(data) == [e for e in expected if e.endswith(".zip")]
    for e in expected:
        assert e in names(urls)
    assert calls == [requested]


def test_resolve_file_types(monkeypatch):
    url = PUB.format(22081)
    get, _ = fake_get({url: (url, 22081)})
    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    cands = list(DggsResolver().resolve(url))
    assert [(c.file_type, c.resolver) for c in cands] == [
        ("zip", "dggs"),
        ("pdf", "dggs"),
    ]


def test_resolve_follows_superseded(monkeypatch):
    # MP 133 v. 2 has no files; it is superseded by MP 133 v. 6.
    old, new = PUB.format(20181), PUB.format(31086)
    urls, calls = resolve(monkeypatch, old, {old: (old, 20181), new: (new, 31086)})
    assert calls == [old, new]
    # v6's only zip is an ASCII table of volcanoes, so just the plates.
    assert names(urls) == ["mp133v6_sh001.pdf", "mp133v6_sh002.pdf"]


def test_resolve_follows_larger_work(monkeypatch):
    # RDF 2019-10A is a stub pointing at RDF 2019-10 (report PDF only).
    part, whole = PUB.format(30271), PUB.format(30270)
    urls, calls = resolve(
        monkeypatch, part, {part: (part, 30271), whole: (whole, 30270)}
    )
    assert calls == [part, whole]
    assert names(urls) == ["rdf2019_010.pdf"]


def test_resolve_data_catalog_is_out_of_scope(monkeypatch):
    # DDS 21: dozens of tsunami-model shapefiles and no report PDF.
    url = PUB.format(30953)
    with pytest.raises(DggsNoFiles, match="data catalog") as exc:
        resolve(monkeypatch, url, {url: (url, 30953)})
    assert exc.value.status == "out_of_scope"
    outcome = classify_exception(exc.value, url)
    assert (outcome.status, outcome.evidence_url) == ("out_of_scope", url)


def test_resolve_empty_publication_page_is_no_files(monkeypatch):
    # MP 180 (2026): the "Publication Products" section is empty.
    url = PUB.format(32144)
    with pytest.raises(DggsNoFiles, match="no data files or report PDFs") as exc:
        resolve(monkeypatch, url, {url: (url, 32144)})
    assert exc.value.status == "no_files"
    assert classify_exception(exc.value, url).status == "no_files"


def test_resolve_http_error(monkeypatch):
    url = PUB.format(99999999)
    with pytest.raises(RuntimeError, match="404"):
        resolve(monkeypatch, url, {})
