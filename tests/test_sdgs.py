"""Tests for the SDGS dead-host relocation resolver (issue #34), and for
reading the SDGS GIS archives.

Fixtures in tests/fixtures/sdgs are the sddenr.net directory listings
saved on 2026-11-17. OLD_URLS is every www.sdgs.usd.edu link on the
South Dakota NGMDB fact pages on that date.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from rocktalk.resolvers import http
from rocktalk.resolvers.sdgs import (
    SdgsFileUnavailable,
    SdgsResolver,
    parse_index,
    pick,
    publication_id,
)

FIXTURES = Path(__file__).parent / "fixtures" / "sdgs"
OLD = "http://www.sdgs.usd.edu/pubs/"
NEW_PDF = "https://sddenr.net/pubs/pdf/"
NEW_ZIP = "https://sddenr.net/pubs/gisfiles/"

# old URL -> expected sddenr.net URL
EXPECTED = {
    "other/Blackhawk.zip": "GQ24K-05_2005.zip",
    "other/Custer.zip": "GQ24K-04_2007.zip",
    "other/Deadman_Mountain.zip": "GQ24K-36_2022.zip",
    "other/Deadwood_South.zip": "GQ24K-13_2021.zip",
    "other/Deerfield.zip": "GQ24K-33_2022.zip",
    "other/Fourmile.zip": "GQ24K-32_2021.zip",
    "other/Hermosa.zip": "GQ24K-17_2013.zip",
    "other/Jewel_Cave.zip": "GQ24K-09_2010.zip",
    "other/MINNESOTA_RIDGE.ZIP": "GQ24K-35_2020.zip",
    "other/Martin_250K.zip": "GQ250K-2_2020.zip",
    "other/Maurice.zip": "GQ24K-07_2007.zip",
    "other/McCook_Aquifer_Materials.zip": "AM-37_2019.zip",
    "other/McIntosh_250K.zip": "GQ250K-3_2022.zip",
    "other/Nahant.zip": "GQ24K-34_2022.zip",
    "other/Nemo.zip": "GQ24K-31_2020.zip",
    "other/Pactola_Dam.zip": "GQ24K-08_2008.zip",
    "other/Piedmont.zip": "GQ24K-10_2018.zip",
    "other/Pringle.zip": "GQ24K-30_2019.zip",
    "other/Rapid_City_East.zip": "GQ24K-28_2018.zip",
    "other/Rapid_City_West.zip": "GQ24K-01_2006.zip",
    "other/Rockerville.zip": "GQ24K-03_2016.zip",
    "other/Signal_Hill.zip": "GQ24K-29_2018.zip",
    "other/Spearfish.zip": "GQ24K-21_2020.zip",
    "other/Tilford.zip": "GQ24K-22_2014.zip",
    "other/UR-92-GIS.zip": "UR-92.zip",
    "pdf/AM-37_2019.pdf": "AM-37_2019.pdf",
    "pdf/GQ24K-01_20060814.pdf": "GQ24K-01_2006.pdf",
    "pdf/GQ24K-03_2016.pdf": "GQ24K-03_2016.pdf",
    "pdf/GQ24K-04_20070628.pdf": "GQ24K-04_2007.pdf",
    "pdf/GQ24K-05_20050629.pdf": "GQ24K-05_2005.pdf",
    "pdf/GQ24K-07_20070629.pdf": "GQ24K-07_2007.pdf",
    "pdf/GQ24K-08_20080630.pdf": "GQ24K-08_2008.pdf",
    "pdf/GQ24K-09_20100225.pdf": "GQ24K-09_2010.pdf",
    "pdf/GQ24K-10_2018.pdf": "GQ24K-10_2018.pdf",
    "pdf/GQ24K-13_2021.pdf": "GQ24K-13_2021.pdf",
    "pdf/GQ24K-17_20131114.pdf": "GQ24K-17_2013.pdf",
    "pdf/GQ24K-21_2020.pdf": "GQ24K-21_2020.pdf",
    "pdf/GQ24K-22_2014.pdf": "GQ24K-22_2014.pdf",
    "pdf/GQ24K-28_2018.pdf": "GQ24K-28_2018.pdf",
    "pdf/GQ24K-29_2018.pdf": "GQ24K-29_2018.pdf",
    "pdf/GQ24K-30_2019.pdf": "GQ24K-30_2019.pdf",
    "pdf/GQ24K-31_2020.pdf": "GQ24K-31_2020.pdf",
    "pdf/GQ24K-32_2021.pdf": "GQ24K-32_2021.pdf",
    "pdf/GQ24K-33_2022.PDF": "GQ24K-33_2022.pdf",
    "pdf/GQ24K-34_2022.pdf": "GQ24K-34_2022.pdf",
    "pdf/GQ24K-35_2022.pdf": "GQ24K-35_2022.pdf",
    "pdf/GQ24K-36_2022.PDF": "GQ24K-36_2022.pdf",
    "pdf/GQ250K-2.pdf": "GQ250K-2_2020.pdf",
    "pdf/GQ250K-3_2022.pdf": "GQ250K-3_2022.pdf",
    "pdf/UR-92.pdf": "UR-92.pdf",
}


class FakeResponse:
    def __init__(self, text):
        self.text = text
        self.status_code = 200

    def raise_for_status(self):
        pass


@pytest.fixture
def resolver(monkeypatch):
    pages = {
        NEW_PDF: (FIXTURES / "index_pdf.html").read_text(),
        NEW_ZIP: (FIXTURES / "index_gisfiles.html").read_text(),
    }
    calls = []

    def get(url, timeout=None):
        calls.append(url)
        return FakeResponse(pages[url])

    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    r = SdgsResolver()
    r.calls = calls
    return r


@pytest.mark.parametrize("old,new", sorted(EXPECTED.items()))
def test_relocates_every_known_link(resolver, old, new):
    [c] = list(resolver.resolve(OLD + old))
    base = NEW_PDF if new.endswith(".pdf") else NEW_ZIP
    assert c.url == base + new
    assert c.file_type == new.rsplit(".", 1)[-1]
    assert c.resolver == "sdgs"


def test_listings_fetched_once(resolver):
    for old in EXPECTED:
        list(resolver.resolve(OLD + old))
    assert sorted(resolver.calls) == [NEW_ZIP, NEW_PDF]


def test_plates_pdf_is_unavailable_with_reason(resolver):
    with pytest.raises(SdgsFileUnavailable, match="UR-92-Plates.pdf"):
        list(resolver.resolve(OLD + "pdf/UR-92-Plates.pdf"))


def test_unknown_quad_zip_is_unavailable(resolver):
    with pytest.raises(SdgsFileUnavailable, match="no known sddenr.net publication ID"):
        list(resolver.resolve(OLD + "other/Nowhere.zip"))


def test_id_missing_from_listing_is_unavailable(resolver):
    # GQ24K-11 is not in the listing (gaps at 02, 11, 12, 14, 18).
    with pytest.raises(SdgsFileUnavailable, match="GQ24K-11 not listed"):
        list(resolver.resolve(OLD + "pdf/GQ24K-11_2009.pdf"))


def test_matches_only_dead_host():
    r = SdgsResolver()
    assert r.matches("http://www.sdgs.usd.edu/pubs/other/Nemo.zip")
    assert r.matches("http://sdgs.usd.edu/pubs/pdf/GQ24K-31_2020.pdf")
    # Live host links are plain direct files.
    assert not r.matches("https://sddenr.net/pubs/pdf/GQ24K-38_2024.pdf")


def test_publication_id():
    assert publication_id(OLD + "pdf/GQ24K-01_20060814.pdf") == ("GQ24K-01", "pdf")
    assert publication_id(OLD + "pdf/gq24k-33_2022.PDF") == ("GQ24K-33", "pdf")
    assert publication_id(OLD + "pdf/UR-92-Plates.pdf") == (None, "pdf")
    assert publication_id(OLD + "other/Rapid_City_West.zip") == ("GQ24K-01", "zip")
    assert publication_id(OLD + "index.html") == (None, None)


def test_pick_skips_old_copy_and_ignores_year():
    listing = parse_index((FIXTURES / "index_pdf.html").read_text(), NEW_PDF)
    # Both GQ24K-38_2024.pdf and GQ24K-38_2024old.pdf are listed.
    assert pick(listing, "GQ24K-38", "pdf") == NEW_PDF + "GQ24K-38_2024.pdf"
    # GQ24K-3 must not match GQ24K-30.._39.
    assert pick(listing, "GQ24K-3", "pdf") is None


def test_parse_index_drops_parent_and_subdirs():
    listing = parse_index((FIXTURES / "index_gisfiles.html").read_text(), NEW_ZIP)
    assert NEW_ZIP + "GQ24K-38_2024.zip" in listing
    assert all(not u.endswith("/") for u in listing)
    assert "https://sddenr.net/pubs/" not in listing


def test_gdb_folder_that_also_holds_shapefiles(tmp_path):
    # GQ250K-4_2023.zip: RapidCity_250k.gdb holds the geodatabase and two
    # road shapefiles. GDAL opened it as a shapefile folder, so the roads
    # were the only layers and RapidCity_Geology was never seen.
    import geopandas as gpd
    import pyogrio
    from shapely.geometry import LineString, box

    from ingest import detect_schema as ds
    from ingest import ingest_features as ing

    root = tmp_path / "GQ250K-4_2023"
    root.mkdir()
    gdb = root / "RapidCity_250k.gdb"
    geology = gpd.GeoDataFrame(
        {"Formation_Symbol": ["Qal", "Kp"]},
        geometry=[box(-103, 44, -102.9, 44.1), box(-102.9, 44, -102.8, 44.1)],
        crs=4269,
    )
    pyogrio.write_dataframe(
        geology, gdb, layer="RapidCity_Geology", driver="OpenFileGDB"
    )
    roads = gpd.GeoDataFrame(
        {"NAME": ["a"]}, geometry=[LineString([(-103, 44), (-102.9, 44.1)])], crs=4269
    )
    pyogrio.write_dataframe(roads, gdb / "Local_Roads.shp")
    work = tmp_path / "work"
    work.mkdir()

    sel = ds.select(ds.inventory(root, work))
    assert (sel.family.name, sel.polygon.name, sel.polygon.feature_count) == (
        "sdgs",
        "RapidCity_Geology",
        2,
    )
    assert work in sel.polygon.path.parents  # linked outside the archive
    gdf, _ = ing.read_layer(sel.polygon, root)
    assert sorted(gdf["Formation_Symbol"]) == ["Kp", "Qal"]
    assert sorted(p.name for p in root.rglob("*") if p.parent == root) == [
        "RapidCity_250k.gdb"
    ]
