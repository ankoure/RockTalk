"""Tests for the Montana BMG catalog resolver (issue #26).

Fixtures in tests/fixtures/mbmg are saved ListCitation.asp pages
(2026-11-17). FileDirector redirects and HEAD results are faked, using
values observed live the same day.
"""

from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from rocktalk.resolvers.mbmg import (
    MbmgNoDownloads,
    MbmgResolver,
    classify,
    parse_citation,
)

FIXTURES = Path(__file__).parent / "fixtures" / "mbmg"
CAT = "https://www.mbmg.mtech.edu/mbmgcat/public/ListCitation.asp?pub_id={}&"
FD = "https://mbmg.mtech.edu/mbmgcat/public/FileDirector.asp?fn={}&"
ZIP = "application/x-zip-compressed"
PDF = "application/pdf"
SOFT_404 = (200, "text/html")  # MBMG's missing-file page


def page(pub_id):
    return (FIXTURES / f"ListCitation_{pub_id}.html").read_text()


class FakeResponse:
    def __init__(self, url, status=200, headers=None, text=""):
        self.url = url
        self.status_code = status
        self.headers = headers or {}
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    """pages: {url: (final url, html)}; redirects: {fn: Location};
    heads: {file url: (status, content type)}."""

    def __init__(self, pages=None, redirects=None, heads=None):
        self.pages = pages or {}
        self.redirects = redirects or {}
        self.heads = heads or {}
        self.calls = []

    def get(self, url, timeout=None, allow_redirects=True):
        self.calls.append(("GET", url))
        if "FileDirector.asp" in url:
            fn = int(url.split("fn=")[1].rstrip("&"))
            loc = self.redirects.get(fn, "Missing.asp")
            return FakeResponse(url, 302, {"Location": loc})
        final, html = self.pages[url]
        return FakeResponse(final, 200, {"Content-Type": "text/html"}, html)

    def head(self, url, timeout=None, allow_redirects=True):
        self.calls.append(("HEAD", url))
        status, ctype = self.heads.get(url, (404, "text/html"))
        return FakeResponse(url, status, {"Content-Type": ctype})


def resolve(url, **kw):
    s = FakeSession(**kw)
    return [(c.file_type, c.url) for c in MbmgResolver(session=s).resolve(url)], s


@pytest.mark.parametrize(
    "url, ok",
    [
        (
            "http://www.mbmg.mtech.edu/mbmgcat/public/ListCitation.asp?pub_id=11323&",
            True,
        ),
        ("https://mbmg.mtech.edu/mbmgcat/public/ListCitation.asp?pub_id=11323", True),
        ("https://doi.org/10.59691/YCPK3112", True),
        ("https://doi.org/10.3133/sim3500", False),
        ("https://mbmg.mtech.edu/mbmgcat/public/FileDirector.asp?fn=262&", False),
        ("https://mbmg.mtech.edu/mbmgcat/public/ListCitation.asp", False),
        ("https://notmbmg.mtech.edu/mbmgcat/public/ListCitation.asp?pub_id=1", False),
    ],
)
def test_matches(url, ok):
    assert MbmgResolver(session=FakeSession()).matches(url) is ok


@pytest.mark.parametrize(
    "text, role",
    [
        ("Download GIS Data Bundle", "gis_bundle"),
        ("Download ArcInfo Digital Data", "arcinfo"),
        ("Download ArcGIS Map Package", "map_package"),
        ("Download georeferenced tif", "raster"),
        ("Download Georeferenced TIFF (Geotiff)", "raster"),
        ("Download Google Earth KMZ File", "kmz"),
        ("View the Interactive Geologic Map of Montana web application", "web_app"),
        ("Download appendix A, LA-ICPMS data (Excel file)", "data"),
        ("Download Appendix B data", "data"),
        ("Download Report", "report"),
        ("Downloard Report", "report"),
        ("Download report and map", "report"),
        ("Report and Map", "report"),
        ("Download text explanation", "report"),
        ("Download pamphlet with additional data and information", "report"),
        ("Download information and background about DM 2", "report"),
        ("Download Map", "map"),
        ("Download map B", "map"),
        ("Download Map (Untiled)", "map"),
        ("Download plate 3: Arlee", "map"),
        ("Download Map (tiled)", "map_tiled"),
        ("Download Map-tiled", "map_tiled"),
        ("Download tiled version map and report", "map_tiled"),
        ("", "other"),
    ],
)
def test_classify(text, role):
    assert classify(text) == role


def test_parse_citation_belt():
    links, info = parse_citation(page(11323), CAT.format(11323))
    assert [(r, u.split("fn=")[1]) for r, _, u in links] == [
        ("report", "262&"),
        ("map_tiled", "263&"),
        ("map", "264&"),
        ("arcinfo", "265&"),
        ("raster", "1025&"),
        ("gis_bundle", "3848&"),
    ]
    assert info["status"] == "Print on Demand"


def test_parse_citation_empty_link_text():
    links, _ = parse_citation(page(11352), CAT.format(11352))
    assert [r for r, _, _ in links].count("other") == 1


def test_resolve_belt_prefers_bundle_and_report():
    got, s = resolve(
        CAT.format(11323),
        pages={CAT.format(11323): (CAT.format(11323), page(11323))},
        redirects={
            262: "https://mbmg.mtech.edu/pdf_100k/belt-text.pdf",
            263: "https://mbmg.mtech.edu/pdf_100k/Belt-tiled.pdf",
            264: "https://mbmg.mtech.edu/pdf_100k/Belt.pdf",
            265: "https://mbmg.mtech.edu/FileShare/geology/belt_100k.zip",
            1025: "https://mbmg.mtech.edu/FileShare/geology/geotiff/belt_r_100k.zip",
            3848: "https://mbmg.mtech.edu/FileShare/Geology/GeoMap100k/MBMG450_Belt.zip",
        },
        heads={
            "https://mbmg.mtech.edu/pdf_100k/belt-text.pdf": (200, PDF),
            "https://mbmg.mtech.edu/FileShare/Geology/GeoMap100k/MBMG450_Belt.zip": (
                200,
                ZIP,
            ),
        },
    )
    assert got == [
        ("zip", "https://mbmg.mtech.edu/FileShare/Geology/GeoMap100k/MBMG450_Belt.zip"),
        ("pdf", "https://mbmg.mtech.edu/pdf_100k/belt-text.pdf"),
    ]
    # Lower-priority links are never followed once a better one is live.
    followed = {u for m, u in s.calls if m == "GET" and "fn=" in u}
    assert followed == {FD.format(3848), FD.format(262)}


def test_resolve_falls_back_when_bundle_is_soft_404():
    got, _ = resolve(
        CAT.format(11323),
        pages={CAT.format(11323): (CAT.format(11323), page(11323))},
        redirects={
            262: "https://mbmg.mtech.edu/pdf_100k/belt-text.pdf",
            265: "https://mbmg.mtech.edu/FileShare/geology/belt_100k.zip",
            3848: "https://mbmg.mtech.edu/FileShare/Geology/GeoMap100k/MBMG450_Belt.zip",
        },
        heads={
            "https://mbmg.mtech.edu/pdf_100k/belt-text.pdf": (200, PDF),
            "https://mbmg.mtech.edu/FileShare/geology/belt_100k.zip": (200, ZIP),
            "https://mbmg.mtech.edu/FileShare/Geology/GeoMap100k/MBMG450_Belt.zip": SOFT_404,
        },
    )
    assert [u.rsplit("/", 1)[1] for _, u in got] == ["belt_100k.zip", "belt-text.pdf"]


def test_resolve_rewrites_dead_ftp_mirror():
    # 11121: ArcInfo -> ftp://sun2.mtech.edu (gone); MPK is a soft 404.
    got, _ = resolve(
        CAT.format(11121),
        pages={CAT.format(11121): (CAT.format(11121), page(11121))},
        redirects=_redirects_11121(),
        heads={
            "https://mbmg.mtech.edu/FileShare/geology/deer_lodge_48k.zip": (200, ZIP),
            "https://mbmg.mtech.edu/pdf-open-files/MBMG271.pdf": (200, PDF),
            "https://mbmg.mtech.edu/FileShare/geology/MPK/deer_lodge_48k.mpk": SOFT_404,
        },
    )
    assert got == [
        ("zip", "https://mbmg.mtech.edu/FileShare/geology/deer_lodge_48k.zip"),
        ("pdf", "https://mbmg.mtech.edu/pdf-open-files/MBMG271.pdf"),
    ]


def _redirects_11121():
    links, _ = parse_citation(page(11121), CAT.format(11121))
    targets = {
        "report": "https://mbmg.mtech.edu/pdf-open-files/MBMG271.pdf",
        "arcinfo": "ftp://sun2.mtech.edu/pub/geology/deer_lodge_48k.zip",
        "map_package": "https://mbmg.mtech.edu/FileShare/geology/MPK/deer_lodge_48k.mpk",
    }
    return {
        int(u.split("fn=")[1].rstrip("&")): targets[role]
        for role, _, u in links
        if role in targets
    }


def test_resolve_map_only_when_package_missing():
    # 32090: only "Download Map" + a dead map package.
    links, _ = parse_citation(page(32090), CAT.format(32090))
    fns = {r: int(u.split("fn=")[1].rstrip("&")) for r, _, u in links}
    got, _ = resolve(
        CAT.format(32090),
        pages={CAT.format(32090): (CAT.format(32090), page(32090))},
        redirects={
            fns["map"]: "https://mbmg.mtech.edu/pdf-publications/gm72.pdf",
            fns[
                "map_package"
            ]: "https://mbmg.mtech.edu/FileShare/geology/MPK/ramsay_24k.mpk",
        },
        heads={
            "https://mbmg.mtech.edu/pdf-publications/gm72.pdf": (200, PDF),
            "https://mbmg.mtech.edu/FileShare/geology/MPK/ramsay_24k.mpk": SOFT_404,
        },
    )
    assert got == [("pdf", "https://mbmg.mtech.edu/pdf-publications/gm72.pdf")]


def test_resolve_report_beats_plates():
    # 11368: four plate PDFs and a text report, no GIS data.
    links, _ = parse_citation(page(11368), CAT.format(11368))
    redirects, heads = {}, {}
    for role, _label, u in links:
        target = f"https://mbmg.mtech.edu/pdf-open-files/{role}_{len(redirects)}.pdf"
        redirects[int(u.split("fn=")[1].rstrip("&"))] = target
        heads[target] = (200, PDF)
    got, _ = resolve(
        CAT.format(11368),
        pages={CAT.format(11368): (CAT.format(11368), page(11368))},
        redirects=redirects,
        heads=heads,
    )
    assert [u.rsplit("/", 1)[1] for _, u in got] == ["report_4.pdf"]


def test_resolve_skips_missing_redirect():
    # Every FileDirector link 302s to Missing.asp (FakeSession default).
    with pytest.raises(MbmgNoDownloads, match="none of 6 FileDirector links") as e:
        resolve(
            CAT.format(11323),
            pages={CAT.format(11323): (CAT.format(11323), page(11323))},
        )
    assert e.value.status == "dead_link"
    assert e.value.evidence_url == CAT.format(11323)


def test_resolve_superseded_without_files():
    with pytest.raises(MbmgNoDownloads) as e:
        resolve(
            CAT.format(11340),
            pages={CAT.format(11340): (CAT.format(11340), page(11340))},
        )
    assert e.value.status == "no_files"
    assert "no files listed" in str(e.value)
    assert "Superseded by MBMG 648" in str(e.value)


def _page_with_links(*texts):
    links = "".join(
        f'<a class="mlnk" href="FileDirector.asp?fn={i}&">{t}</a><br>'
        for i, t in enumerate(texts, 1)
    )
    return (
        f"<table><tr><th>Document Status</th><td>Out of Print</td></tr></table>{links}"
    )


@pytest.mark.parametrize(
    "texts, status",
    [
        (
            ["View the Interactive Geologic Map of Montana web application"],
            "webmap_only",
        ),
        (
            ["Download georeferenced tif", "Download Google Earth KMZ File"],
            "raster_only",
        ),
        (["Download Appendix B data"], "no_files"),
    ],
)
def test_resolve_status_when_only_skipped_roles(texts, status):
    url = CAT.format(1)
    with pytest.raises(MbmgNoDownloads) as e:
        resolve(url, pages={url: (url, _page_with_links(*texts))})
    assert e.value.status == status
    assert "Out of Print" in e.value.reason


def test_triage_takes_the_resolver_status():
    # Before #26 these fell through to 'unreachable' ("may be transient").
    from rocktalk.triage import classify_exception

    url = CAT.format(31187)
    exc = MbmgNoDownloads(
        "dead_link",
        "none of 1 FileDirector links are live "
        "(status: Superseded; description: Superceded by MBMG 632 and MBMG 633)",
        url,
    )
    out = classify_exception(exc, url)
    assert (out.status, out.evidence_url) == ("dead_link", url)
    assert "Superceded by MBMG 632" in out.reason


def test_resolve_doi():
    doi = "https://doi.org/10.59691/YCPK3112"
    final = "https://www.mbmg.mtech.edu/mbmgcat/public/ListCitation.asp?pub_id=32851&#gsc.tab=0"
    got, _ = resolve(
        doi,
        pages={doi: (final, page(32851))},
        redirects={
            14193: "https://mbmg.mtech.edu/FileShare/Geology/GeoMap24k/DM2_QgFY23FY24_100k_DataBundle.zip",
            14202: "https://mbmg.mtech.edu/pdf-publications/DM2_Information.pdf",
            14203: "https://gis-data-hub-mbmg.hub.arcgis.com/apps/771cb17c1cf642128d3a3c8bfbdc2cfa/explore/",
        },
        heads={
            "https://mbmg.mtech.edu/FileShare/Geology/GeoMap24k/DM2_QgFY23FY24_100k_DataBundle.zip": (
                200,
                ZIP,
            ),
            "https://mbmg.mtech.edu/pdf-publications/DM2_Information.pdf": (200, PDF),
        },
    )
    assert [u.rsplit("/", 1)[1] for _, u in got] == [
        "DM2_QgFY23FY24_100k_DataBundle.zip",
        "DM2_Information.pdf",
    ]


def test_shared_file_links_every_page(tmp_path):
    """OF-441 maps A/B/C are three pages resolving to one zip; each page
    must get a page_filereference row even though the URL is stored once."""
    from links.resolve_links import insert_file_reference
    from rocktalk.resolvers.base import FileCandidate

    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    with engine.begin() as conn:
        conn.execute(
            text("""
            CREATE TABLE filereference (
                id TEXT PRIMARY KEY, url TEXT UNIQUE, source_page_id TEXT,
                file_type TEXT, resolver TEXT, catalog_key TEXT,
                status TEXT, last_error TEXT)
        """)
        )
        conn.execute(
            text("""
            CREATE TABLE page_filereference (
                page_id TEXT, filereference_id TEXT,
                PRIMARY KEY (page_id, filereference_id))
        """)
        )
        c = FileCandidate(
            "https://mbmg.mtech.edu/FileShare/geology/bitterroot_48k.zip", "zip", "mbmg"
        )
        for page_id in ("a", "b", "c", "a"):
            insert_file_reference(conn, page_id, c)
        assert conn.execute(text("SELECT count(*) FROM filereference")).scalar() == 1
        pages = (
            conn.execute(text("SELECT page_id FROM page_filereference ORDER BY 1"))
            .scalars()
            .all()
        )
    assert pages == ["a", "b", "c"]
