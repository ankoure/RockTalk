"""Tests for the LGS 24k index resolver and Box shared links (issue #22).

Fixtures in tests/fixtures/lgs (2026-11-17):
- index.json: LGS_24k_geology_links/FeatureServer/0/query, all 92 rows
- box_*.html: lsu.box.com shared-link pages, trimmed to the
  `Box.postStreamData` script the parser reads
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from links import add_curated_links
from rocktalk.resolvers import box, http, lgs_index
from rocktalk.resolvers.box import (
    BoxItemUnavailable,
    BoxSharedLinkResolver,
    parse_shared_page,
)
from rocktalk.resolvers.direct_file import DirectFileResolver
from rocktalk.resolvers.lgs_index import LgsIndexResolver, LgsLinkUnavailable, quad_key

FIXTURES = Path(__file__).parent / "fixtures" / "lgs"

BALL_MAP = "https://lsu.box.com/s/33xqxjhss2z8mjukxveksvygrpostqyw"
BALL_SHP = "https://lsu.box.com/s/tk61ho1ucq69ydga8u2j3esys1fb477g"
CHIPOLA_MAP = "https://lsu.box.com/s/gq20ueovz9welfxef3d658eumgh6r101"
CHIPOLA_PAMPHLET = "https://lsu.box.com/s/hncvndp8x4bu9k4wxbjomkbmtnfix023"


def download_url(token, file_id):
    return (
        "https://lsu.app.box.com/index.php?rm=box_download_shared_file"
        f"&shared_name={token}&file_id=f_{file_id}"
    )


class FakeResponse:
    def __init__(self, status_code, text, url=None):
        self.status_code = status_code
        self.text = text
        self.url = url

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def fake_get(box_pages, index="index.json"):
    """box_pages: {shared url: fixture name | (status, text, final url)}."""
    calls = []

    def get(url, params=None, headers=None, timeout=None, allow_redirects=True):
        calls.append(url)
        if url == lgs_index.INDEX_URL:
            return FakeResponse(200, (FIXTURES / index).read_text())
        entry = box_pages.get(url)
        if entry is None:
            return FakeResponse(404, "")
        if isinstance(entry, tuple):
            return FakeResponse(*entry)
        final = url.replace("lsu.box.com", "lsu.app.box.com")
        return FakeResponse(200, (FIXTURES / entry).read_text(), final)

    return get, calls


@pytest.fixture
def patch_get(monkeypatch):
    def install(box_pages, **kw):
        get, calls = fake_get(box_pages, **kw)
        monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
        monkeypatch.setattr(box.requests, "get", get)
        return calls

    return install


# --- quad_key ---------------------------------------------------------------


@pytest.mark.parametrize(
    "url, key",
    [
        (
            "https://www.lsu.edu/lgs/maps/24k-Geology/batonrougewestsurfacegeology.pdf",
            "batonrougewest",
        ),
        (
            "https://www.lsu.edu/lgs/maps/24k-Geology/3009139_baton_rouge_west_surface_geology.zip",
            "batonrougewest",
        ),
        (
            "https://www.lsu.edu/lgs/maps/24k-Geology/updates/ballsurfacegeology.pdf",
            "ball",
        ),
        (
            "https://www.lsu.edu/lgs/maps/3109238_green_gables_surface_geology.zip",
            "greengables",
        ),
        (
            "https://www.lsu.edu/lgs/maps/24k-Geology/waldheimsurfacegeology2.pdf",
            "waldheim",
        ),
        ("https://www.lsu.edu/lgs/maps/24k-Geology/hammond.zip", "hammond"),
        ("https://www.lsu.edu/lgs/maps/24k-Geology/frost_surface_geology.pdf", "frost"),
        # NGMDB misspellings -> index spelling
        (
            "https://www.lsu.edu/lgs/maps/24k-Geology/3008941_lacomb_surface_geology.zip",
            "lacombe",
        ),
        (
            "https://www.lsu.edu/lgs/maps/24k-Geology/3009346_buehler_surface_geology.zip",
            "buhler",
        ),
        (
            "https://www.lsu.edu/lgs/maps/24k-Geology/3209339_freyburg_surface_geology.zip",
            "fryeburg",
        ),
        ("https://www.lsu.edu/lgs/maps/pontchatoula.zip", "ponchatoula"),
        (
            "https://www.lsu.edu/lgs/maps/24k-Geology/pontchatoula_ne_surface_geology_shapefile.zip",
            "ponchatoulane",
        ),
        ("https://www.lsu.edu/lgs/maps/24k-Geology.php", None),
    ],
)
def test_quad_key(url, key):
    assert quad_key(url) == key


def test_every_alias_targets_an_index_row():
    rows = json.loads((FIXTURES / "index.json").read_text())["features"]
    keys = {lgs_index._norm(f["attributes"]["quadrangle"]) for f in rows}
    assert set(lgs_index._ALIASES.values()) <= keys


# --- matching / routing -------------------------------------------------------


def test_matches_dead_lsu_files_only():
    r = LgsIndexResolver()
    assert r.matches("https://www.lsu.edu/lgs/maps/24k-Geology/ballsurfacegeology.pdf")
    assert r.matches(
        "https://www.lsu.edu/lgs/maps/3109238_green_gables_surface_geology.ZIP"
    )
    assert not r.matches("https://www.lsu.edu/lgs/maps/24k-Geology.php")
    assert not r.matches("https://www.lsu.edu/lgs/publications/Digital-catalog.php")
    assert not r.matches("https://example.org/lgs/maps/ball.pdf")


def test_registered_before_direct_file():
    from links.resolve_links import RESOLVERS

    names = [r.name for r in RESOLVERS]
    assert names.index("lgs_index") < names.index("direct_file")
    assert names.index("box_shared_link") < names.index("direct_file")
    url = "https://www.lsu.edu/lgs/maps/24k-Geology/ballsurfacegeology.pdf"
    assert next(r for r in RESOLVERS if r.matches(url)).name == "lgs_index"
    assert DirectFileResolver().matches(url)  # would otherwise win


# --- resolve ------------------------------------------------------------------


def test_pdf_link_resolves_to_map(patch_get):
    patch_get({BALL_MAP: "box_ball_map.html"})
    out = list(
        LgsIndexResolver().resolve(
            "https://www.lsu.edu/lgs/maps/24k-Geology/updates/ballsurfacegeology.pdf"
        )
    )
    assert [(c.url, c.file_type, c.resolver) for c in out] == [
        (
            download_url("33xqxjhss2z8mjukxveksvygrpostqyw", 2125712593448),
            "pdf",
            "lgs_index",
        ),
    ]


def test_zip_link_resolves_to_shapefile(patch_get):
    patch_get({BALL_SHP: "box_ball_shapefile.html"})
    out = list(
        LgsIndexResolver().resolve(
            "https://www.lsu.edu/lgs/maps/24k-Geology/3109237_ball_surface_geology.zip"
        )
    )
    assert [(c.url, c.file_type) for c in out] == [
        (download_url("tk61ho1ucq69ydga8u2j3esys1fb477g", 2125717538028), "zip"),
    ]


def test_pdf_link_also_yields_pamphlet(patch_get):
    # Chipola's map page is not saved; reuse the Ball page body for it.
    patch_get(
        {
            CHIPOLA_MAP: "box_ball_map.html",
            CHIPOLA_PAMPHLET: "box_chipola_pamphlet.html",
        }
    )
    out = list(
        LgsIndexResolver().resolve(
            "https://www.lsu.edu/lgs/maps/24k-Geology/chipolasurfacegeology.pdf"
        )
    )
    assert len(out) == 2
    assert out[1].url == download_url("hncvndp8x4bu9k4wxbjomkbmtnfix023", 2125715058267)
    assert out[1].file_type == "pdf"


def test_index_is_fetched_once(patch_get):
    calls = patch_get(
        {BALL_MAP: "box_ball_map.html", BALL_SHP: "box_ball_shapefile.html"}
    )
    r = LgsIndexResolver()
    list(
        r.resolve(
            "https://www.lsu.edu/lgs/maps/24k-Geology/updates/ballsurfacegeology.pdf"
        )
    )
    list(
        r.resolve(
            "https://www.lsu.edu/lgs/maps/24k-Geology/3109237_ball_surface_geology.zip"
        )
    )
    assert calls.count(lgs_index.INDEX_URL) == 1


def test_unknown_quad_raises(patch_get):
    patch_get({})
    with pytest.raises(LgsLinkUnavailable, match="'mandeville'"):
        list(
            LgsIndexResolver().resolve(
                "https://www.lsu.edu/lgs/maps/24k-Geology/mandevillesurfacegeology.pdf"
            )
        )


def test_missing_shapefile_raises_with_index_note(patch_get):
    patch_get({})
    with pytest.raises(
        LgsLinkUnavailable,
        match="no shapefile for Holden: Open File - Shapefiles not yet available",
    ):
        list(
            LgsIndexResolver().resolve(
                "https://www.lsu.edu/lgs/maps/24k-Geology/1234567_holden_surface_geology.zip"
            )
        )


def test_missing_shapefile_without_note(patch_get):
    patch_get({})
    with pytest.raises(LgsLinkUnavailable, match=r"no shapefile for Ponchatoula NE$"):
        list(
            LgsIndexResolver().resolve(
                "https://www.lsu.edu/lgs/maps/24k-Geology/pontchatoula_ne_surface_geology_shapefile.zip"
            )
        )


# --- Box ----------------------------------------------------------------------


def test_box_resolver_matches_shared_links_only():
    r = BoxSharedLinkResolver()
    assert r.matches(BALL_MAP)
    assert r.matches("https://app.box.com/s/abc123")
    assert not r.matches("https://lsu.box.com/shared/static/abc123")
    assert not r.matches("https://lsu.box.com/s/")
    assert not r.matches("https://notbox.com/s/abc123")


def test_box_resolver(patch_get):
    patch_get({BALL_SHP: "box_ball_shapefile.html"})
    [c] = BoxSharedLinkResolver().resolve(BALL_SHP)
    assert c.url == download_url("tk61ho1ucq69ydga8u2j3esys1fb477g", 2125717538028)
    assert (c.file_type, c.resolver) == ("zip", "box_shared_link")


def test_box_login_wall(patch_get):
    patch_get(
        {
            BALL_SHP: (
                200,
                "<html><title>Box</title></html>",
                "https://lsu.app.box.com/login?redirect_url=%2Fs%2Ftk61",
            )
        }
    )
    with pytest.raises(BoxItemUnavailable, match="requires a Box login"):
        box.resolve_shared_link(BALL_SHP)


def test_box_404(patch_get):
    patch_get({})
    with pytest.raises(BoxItemUnavailable, match="HTTP 404"):
        box.resolve_shared_link(BALL_SHP)


def _page(data):
    return f"<script> Box.postStreamData = {json.dumps(data)};</script>"


def test_box_folder_rejected():
    html = _page(
        {"/app-api/enduserapp/shared-item": {"itemID": 5, "itemType": "folder"}}
    )
    with pytest.raises(BoxItemUnavailable, match="is a folder"):
        parse_shared_page(html, "lsu.app.box.com", "tok")


def test_box_download_disabled():
    html = _page(
        {
            "/app-api/enduserapp/shared-item": {"itemID": 5, "itemType": "file"},
            "/app-api/enduserapp/item/f_5": {
                "items": [{"id": 5, "name": "a.pdf", "canDownload": False}]
            },
        }
    )
    with pytest.raises(BoxItemUnavailable, match="download disabled"):
        parse_shared_page(html, "lsu.app.box.com", "tok")


# --- Curated links (records NGMDB gives no link for) ---------------------------


def test_curated_lgs_links_are_index_box_links():
    rows = [
        r for r in add_curated_links.load_rows() if r["source"] == "louisiana_gs.csv"
    ]
    index = {
        f["attributes"]["quadrangle"]: f["attributes"]
        for f in json.loads((FIXTURES / "index.json").read_text())["features"]
    }
    by_record = {}
    for r in rows:
        by_record.setdefault(r["ngmdb_id"], set()).add(r["url"])
    industrial, pine_grove = index["Industrial"], index["Pine Grove"]
    assert by_record == {
        119013: {industrial["map_url"], industrial["shapefile_url"]},  # no NGMDB link
        108738: {
            pine_grove["map_url"],
            pine_grove["pamphlet_url"],
        },  # dead landing page
    }
    resolver = BoxSharedLinkResolver()
    assert all(resolver.matches(r["url"]) for r in rows)
    assert not any(LgsIndexResolver().matches(r["url"]) for r in rows)
