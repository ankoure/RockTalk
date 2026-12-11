"""Tests for the Colorado Geological Survey resolver (issue #20).

Fixtures in tests/fixtures/colorado_gs are the <main> of real publication pages
(scripts/svg stripped), fetched 2026-11-17, and WordPress media API answers
(trimmed to the fields used), fetched 2026-11-21.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from sqlalchemy import create_engine, text

from fakes import FakeResponse
from rocktalk.resolvers import http
from rocktalk.resolvers.catalog import SeedRecord
from rocktalk.resolvers.colorado_gs import (
    ColoradoPublicationResolver,
    CgsPublicationUnavailable,
    Publication,
    extract_downloads,
    fetch_publication,
    match_seed,
    media_files,
    ngmdb_series,
    place,
    title_series,
)

FIXTURES = Path(__file__).parent / "fixtures" / "colorado_gs"
BASE = "https://coloradogeologicalsurvey.org/publications"
UPLOADS = "https://coloradogeologicalsurvey.org/wp-content/uploads"

WINDSOR = f"{BASE}/geologic-map-windsor-quadrangle-larimer-weld-colorado/"
DIVIDE = f"{BASE}/geologic-map-divide-quadrangle-teller-colorado/"
MANITOU = f"{BASE}/geologic-map-manitou-springs-quadrangle-el-paso-teller-colorado/"
MONTEZUMA = (
    f"{BASE}/geologic-map-montezuma-quadrangle-summit-clear-creek-park-colorado/"
)
RULES_HILL = f"{BASE}/geologic-map-rules-hill-quadrangle-la-plata-colorado/"
GEORGETOWN = f"{BASE}/geologic-map-georgetown-quadrangle-clear-creek-colorado/"


def page(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def media(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "url, ok",
    [
        (WINDSOR, True),
        ("http://www.coloradogeologicalsurvey.org/publications/foo/", True),
        ("https://doi.org/10.58783/cgs.of2208.lfhf7370", True),
        ("https://dx.doi.org/10.58783/cgs.of2309/jjry6780", True),
        ("https://doi.org/10.3133/ofr20221234", False),
        (f"{UPLOADS}/2025/04/OF-22-08.zip", False),
        ("https://coloradogeologicalsurvey.org/energy/", False),
        ("https://notcoloradogeologicalsurvey.org/publications/foo/", False),
    ],
)
def test_matches(url, ok):
    assert ColoradoPublicationResolver().matches(url) is ok


# --- download button ------------------------------------------------------------


@pytest.mark.parametrize(
    "fixture, url, expected",
    [
        # Recent upload, GeMS zip (the issue's probe sample).
        ("windsor_of2208.html", WINDSOR, (f"{UPLOADS}/2025/04/OF-22-08.zip", "zip")),
        # Legacy /Docs/Pubs/ location: not under wp-content/uploads.
        (
            "divide_of0902.html",
            DIVIDE,
            ("https://coloradogeologicalsurvey.org/Docs/Pubs/OF-09-02.zip", "zip"),
        ),
        # PDF-only publication.
        (
            "manitou_of0319.html",
            MANITOU,
            (f"{UPLOADS}/woocommerce_uploads/OF-03-19.pdf", "pdf"),
        ),
    ],
)
def test_extract_download_button_only(fixture, url, expected):
    # The pages also link cover images, favicons and other publications;
    # only the download button should come back.
    assert extract_downloads(page(fixture), url) == [expected]


def test_no_button_is_unavailable_with_title():
    with pytest.raises(
        CgsPublicationUnavailable, match="OF-23-09 Geologic Map of the Montezuma"
    ):
        extract_downloads(page("montezuma_of2309.html"), MONTEZUMA)


def test_relative_href_is_absolutized():
    html = '<a id="download-publication" href="/Docs/Pubs/OF-12-04.zip">Download</a>'
    assert extract_downloads(html, DIVIDE) == [
        ("https://coloradogeologicalsurvey.org/Docs/Pubs/OF-12-04.zip", "zip")
    ]


# --- media library fallback -------------------------------------------------------


def test_media_files_takes_the_series_file_not_the_cover():
    assert media_files("OF-23-09", media("media_of_23_09.json")) == [
        (f"{UPLOADS}/2026/06/OF-23-09.zip", "zip")
    ]
    assert media_files("OF-25-08", media("media_of_25_08.json")) == [
        (f"{UPLOADS}/2026/10/OF-25-08.zip", "zip")
    ]


def test_media_files_filters_and_orders():
    items = [
        {
            "date": "2026-01-01T00:00:00",
            "source_url": f"{UPLOADS}/2026/01/OF-23-09.pdf",
        },
        {
            "date": "2025-01-01T00:00:00",
            "source_url": f"{UPLOADS}/2025/01/OF-23-09.zip",
        },
        {
            "date": "2026-02-01T00:00:00",
            "source_url": f"{UPLOADS}/2026/02/OF-23-09.zip",
        },
        # another publication whose number starts the same
        {
            "date": "2026-03-01T00:00:00",
            "source_url": f"{UPLOADS}/2026/03/OF-23-09D-plate.zip",
        },
        {
            "date": "2026-03-01T00:00:00",
            "source_url": "https://example.com/OF-23-09.zip",
        },
        {
            "date": "2026-03-01T00:00:00",
            "source_url": f"{UPLOADS}/2026/03/OF-23-09.webp",
        },
        None,
    ]
    # newest zip, then the PDF; one of each
    assert media_files("of-23-09", items) == [
        (f"{UPLOADS}/2026/02/OF-23-09.zip", "zip"),
        (f"{UPLOADS}/2026/01/OF-23-09.pdf", "pdf"),
    ]
    assert media_files("OF-23-09", {"code": "rest_no_route"}) == []


# --- series and place ------------------------------------------------------------


@pytest.mark.parametrize(
    "title, expected",
    [
        ("OF-22-08 Geologic Map of the Windsor Quadrangle", "OF-22-08"),
        ("OF-22-13D Digital Compilation of Surficial and Bedrock Geology", "OF-22-13D"),
        ("RS-42 Geology and Mineral Resources of Lake County, Colorado", "RS-42"),
        ("MS-04 Geologic Hazards Map, Dolores", "MS-4"),
        ("HAZUS: HA-43 Montezuma County Earthquake Event Reports", None),
        ("404 Page Not Found", None),
        (None, None),
    ],
)
def test_title_series(title, expected):
    assert title_series(title) == expected


@pytest.mark.parametrize(
    "series, expected",
    [
        ("Open-File Report OF-96-01", "OF-96-01"),
        ("Open-File Report 22-07", "OF-22-07"),
        ("Open-File Report 22-13D", "OF-22-13D"),
        ("Open-File Map OF-19-02", "OF-19-02"),
        ("Resource Series RS-37", "RS-37"),
        ("Map Series 4", "MS-4"),
        ("Bulletin 52", None),
        (None, None),
    ],
)
def test_ngmdb_series(series, expected):
    assert ngmdb_series(series) == expected


@pytest.mark.parametrize(
    "title, expected",
    [
        (
            "Geologic map of the Georgetown quadrangle, Clear Creek County, Colorado",
            "georgetown",
        ),
        (
            "OF-01-05 Geologic Map of the Georgetown Quadrangle, Clear Creek County",
            "georgetown",
        ),
        (
            "Geologic Map of the Pikeview 7.5 Minute Quadrangle, El Paso County",
            "pikeview",
        ),
        (
            "OF-22-11 Geologic Map of the Mount Blue Sky (formerly Mount Evans) Quadrangle",
            "mount blue sky",
        ),
        (
            "Digital Compilation of Surficial and Bedrock Geology of the Montrose 30' x 60' "
            "Quadrangle",
            "montrose",
        ),
        (
            "Digital Compilation of Surficial Geology of the Craig 30′ x 60′ Quadrangle",
            "craig",
        ),
        ("OF-10-03 Geologic Map of the Severy Creek Watershed, Teller", "severy creek"),
        (
            "Geologic map of the Cattle Creek quadrangle, Garfield County, Colorado [superseded "
            "by Kirkham and others, 2014, Colorado Geological Survey Open-File Report OF-14-14, "
            "Geologic map of the Cattle Creek quadrangle]",
            "cattle creek",
        ),
        ("OF-14-10 Center Mountain Quadrangle Geologic Map, Garfield County", None),
        ("Geology and mineral resources of Gunnison County, Colorado", None),
    ],
)
def test_place(title, expected):
    assert place(title) == expected


# --- matching records to the page --------------------------------------------------


def seed(sid, series, title):
    return SeedRecord(seed_page_id=sid, title=title, series=series, year=None)


RULES_HILL_PUB = Publication(
    RULES_HILL,
    "OF-14-11 Geologic Map of the Rules Hill Quadrangle, La Plata County, Colorado",
    [(f"{UPLOADS}/woocommerce_uploads/OF-14-11.zip", "zip")],
)


def test_ngmdb_link_to_another_publication_is_unmatched():
    # NGMDB 41277 (OF-96-01, Cattle Creek) links the Rules Hill page.
    m = match_seed(
        seed(
            "s41277",
            "Open-File Report OF-96-01",
            "Geologic map of the Cattle Creek quadrangle, Garfield County, Colorado "
            "[superseded by Kirkham and others, 2014]",
        ),
        RULES_HILL_PUB,
    )
    assert m.status == "unmatched" and m.catalog_key is None
    assert (
        "OF-96-01 (cattle creek)" in m.reason
        and "OF-14-11 Geologic Map of the Rules Hill" in m.reason
    )


def test_series_match():
    m = match_seed(
        seed(
            "s101354",
            "Open-File Report OF-14-11",
            "Geologic map of the Rules Hill quadrangle, La Plata County, Colorado",
        ),
        RULES_HILL_PUB,
    )
    assert (m.catalog_key, m.method) == (
        "geologic-map-rules-hill-quadrangle-la-plata-colorado",
        "series",
    )


def test_place_match_covers_ngmdb_series_typo():
    # NGMDB 76317 says OF-01-03 (Pikeview's number); the page is OF-01-05.
    pub = Publication(
        GEORGETOWN,
        "OF-01-05 Geologic Map of the Georgetown Quadrangle, Clear Creek County, Colorado",
        [(f"{UPLOADS}/woocommerce_uploads/OF-01-05.zip", "zip")],
    )
    m = match_seed(
        seed(
            "s76317",
            "Open-File Report OF-01-03",
            "Geologic map of the Georgetown quadrangle, Clear Creek County, Colorado",
        ),
        pub,
    )
    assert (m.status, m.method) == ("matched", "place")


def test_2014_update_matches_the_report_it_takes_its_dmu_from():
    # Curated: OF-14-11 Rules Hill is a digital update of OF-97-01, whose
    # booklet holds the descriptions its plate leaves out (#20). The series
    # differ; the quadrangle is the same.
    pub = Publication(
        f"{BASE}/geologic-map-rules-hill-quadrangle-la-plata-colorado-2/",
        "OF-97-01 Geologic Map of the Rules Hill Quadrangle, La Plata County, Colorado",
        [(f"{UPLOADS}/woocommerce_uploads/OF-97-01.pdf", "pdf")],
    )
    m = match_seed(
        seed(
            "s101354",
            "Open-File Report OF-14-11",
            "Geologic Map of the Rules Hill quadrangle, La Plata County, Colorado",
        ),
        pub,
    )
    assert (m.status, m.method, m.catalog_key) == (
        "matched",
        "place",
        "geologic-map-rules-hill-quadrangle-la-plata-colorado-2",
    )


def test_curated_dmu_links_name_their_report():
    from links import add_curated_links

    rows = {
        r["ngmdb_id"]: r
        for r in add_curated_links.load_rows(names=["colorado_gs.csv"])
        if r["ngmdb_id"] in (101352, 101353, 101354)
    }
    for ngmdb_id, series, slug in [
        (101352, "OF-96-01", "cattle-creek-quadrangle-garfield-colorado-2"),
        (101353, "OF-96-02", "center-mountain-quadrangle-garfield-colorado-3"),
        (101354, "OF-97-01", "rules-hill-quadrangle-la-plata-colorado-2"),
    ]:
        assert rows[ngmdb_id]["url"] == f"{BASE}/geologic-map-{slug}/"
        assert rows[ngmdb_id]["anchor_text"] == f"Description of map units ({series})"


def test_nothing_to_compare_keeps_the_link():
    m = match_seed(seed("s1", None, "Some map"), RULES_HILL_PUB)
    assert (m.status, m.method) == ("matched", "link")
    pub = Publication(f"{BASE}/some-page/", "Untitled page", [])
    m = match_seed(seed("s2", "Open-File Report OF-96-01", "Some map"), pub)
    assert (m.status, m.method) == ("matched", "link")


def test_match_publication_tags_files_with_the_page_key():
    seeds = [
        seed(
            "s41277",
            "Open-File Report OF-96-01",
            "Geologic map of the Cattle Creek quadrangle",
        ),
        seed(
            "s101354",
            "Open-File Report OF-14-11",
            "Geologic map of the Rules Hill quadrangle",
        ),
    ]
    res = ColoradoPublicationResolver().match_publication(RULES_HILL_PUB, seeds)
    assert [(m.seed_page_id, m.status) for m in res.matches] == [
        ("s41277", "unmatched"),
        ("s101354", "matched"),
    ]
    assert [
        (c.url, c.file_type, c.resolver, c.catalog_key) for c in res.candidates
    ] == [
        (
            f"{UPLOADS}/woocommerce_uploads/OF-14-11.zip",
            "zip",
            "colorado_gs",
            "geologic-map-rules-hill-quadrangle-la-plata-colorado",
        )
    ]


def test_no_matched_record_no_files():
    seeds = [
        seed(
            "s41277",
            "Open-File Report OF-96-01",
            "Geologic map of the Cattle Creek quadrangle",
        )
    ]
    res = ColoradoPublicationResolver().match_publication(RULES_HILL_PUB, seeds)
    assert res.candidates == [] and res.matches[0].status == "unmatched"


# --- fetching ------------------------------------------------------------------------


def fake_session(monkeypatch, routes):
    """routes: {requested url: (final url, body, status)}; records each call."""
    calls = []

    def get(url, params=None, **kwargs):
        calls.append((url, params))
        final, body, status = routes[url]
        return FakeResponse(final, body, status)

    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    return calls


def test_fetch_follows_doi_to_publication_page(monkeypatch):
    doi = "https://doi.org/10.58783/cgs.of2208.lfhf7370"
    calls = fake_session(
        monkeypatch, {doi: (WINDSOR, page("windsor_of2208.html"), 200)}
    )
    pub = fetch_publication(doi)
    assert [u for u, _ in calls] == [doi]
    assert (pub.url, pub.key, pub.series, pub.place) == (
        WINDSOR,
        "geologic-map-windsor-quadrangle-larimer-weld-colorado",
        "OF-22-08",
        "windsor",
    )
    assert pub.files == [(f"{UPLOADS}/2025/04/OF-22-08.zip", "zip")]


def test_fetch_no_button_falls_back_to_media_library(monkeypatch):
    from rocktalk.resolvers.colorado_gs import MEDIA_API

    calls = fake_session(
        monkeypatch,
        {
            MONTEZUMA: (MONTEZUMA, page("montezuma_of2309.html"), 200),
            MEDIA_API: (MEDIA_API, json.dumps(media("media_of_23_09.json")), 200),
        },
    )
    pub = fetch_publication(MONTEZUMA)
    assert calls[1] == (MEDIA_API, {"search": "OF-23-09", "per_page": 100})
    assert pub.files == [(f"{UPLOADS}/2026/06/OF-23-09.zip", "zip")]


@pytest.mark.parametrize("answer", [("[]", 200), ("<html>busy</html>", 200), ("", 503)])
def test_fetch_no_button_and_no_media_file_is_unavailable(monkeypatch, answer):
    from rocktalk.resolvers.colorado_gs import MEDIA_API

    fake_session(
        monkeypatch,
        {
            MONTEZUMA: (MONTEZUMA, page("montezuma_of2309.html"), 200),
            MEDIA_API: (MEDIA_API, *answer),
        },
    )
    with pytest.raises(
        CgsPublicationUnavailable,
        match="no OF-23-09 file in its media library: OF-23-09 Geologic Map",
    ):
        fetch_publication(MONTEZUMA)


def test_fetch_doi_to_unexpected_page_raises(monkeypatch):
    doi = "https://doi.org/10.58783/cgs.xyz"
    fake_session(
        monkeypatch,
        {
            doi: (
                "https://coloradogeologicalsurvey.org/maps/",
                page("windsor_of2208.html"),
                200,
            )
        },
    )
    with pytest.raises(CgsPublicationUnavailable, match="non-publication page"):
        fetch_publication(doi)


def test_fetch_http_error_propagates(monkeypatch):
    fake_session(monkeypatch, {WINDSOR: (WINDSOR, "", 404)})
    with pytest.raises(requests.HTTPError, match="404"):
        fetch_publication(WINDSOR)


def test_resolve_catalog_end_to_end(monkeypatch):
    doi = "https://doi.org/10.58783/cgs.of2208.lfhf7370"
    fake_session(monkeypatch, {doi: (WINDSOR, page("windsor_of2208.html"), 200)})
    res = ColoradoPublicationResolver().resolve_catalog(
        doi,
        [
            seed(
                "s116252",
                "Open-File Report 22-08",
                "OF-22-08 Geologic Map of the Windsor Quadrangle, Larimer and Weld Counties",
            )
        ],
    )
    assert [(m.status, m.method) for m in res.matches] == [("matched", "series")]
    assert [(c.url, c.catalog_key) for c in res.candidates] == [
        (
            f"{UPLOADS}/2025/04/OF-22-08.zip",
            "geologic-map-windsor-quadrangle-larimer-weld-colorado",
        )
    ]


# --- registration and the resolve_links plumbing --------------------------------------


def test_registered_as_catalog_resolver():
    from links.resolve_links import CATALOG_RESOLVERS, RESOLVERS, claims_identifier

    assert "colorado_gs" in [c.name for c in CATALOG_RESOLVERS]
    assert "colorado_gs" not in [r.name for r in RESOLVERS]
    # CGS DOIs are fetched by the resolver, not followed by canonicalize().
    assert claims_identifier("https://doi.org/10.58783/cgs.of2208.lfhf7370")


def test_rerun_resolver_accepts_catalog_names():
    from links.resolve_links import PageRow, wanted_for_rerun

    fields = dict.fromkeys(PageRow._fields)
    row = PageRow(
        **{
            **fields,
            "id": "p",
            "url": MONTEZUMA,
            "n_records": 1,
            "rerun_only": True,
            "has_rerun_files": False,
        }
    )
    assert wanted_for_rerun(row, "colorado_gs")
    other = row._replace(url="https://example.com/x/")
    assert not wanted_for_rerun(other, "colorado_gs")


def _file_tables(conn):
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


def test_catalog_candidate_tags_the_row_its_resolver_made_before(tmp_path):
    """A file colorado_gs inserted per page (no catalog_key) gets the key when
    the catalog resolver re-resolves it; other resolvers' rows are left alone."""
    from links.resolve_links import insert_file_reference
    from rocktalk.resolvers.base import FileCandidate

    zip_url = f"{UPLOADS}/woocommerce_uploads/OF-14-11.zip"
    other_url = "https://example.com/shared.zip"
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    with engine.begin() as conn:
        _file_tables(conn)
        insert_file_reference(
            conn, "rules", FileCandidate(zip_url, "zip", "colorado_gs")
        )
        insert_file_reference(conn, "x", FileCandidate(other_url, "zip", "direct_file"))
        key = "geologic-map-rules-hill-quadrangle-la-plata-colorado"
        insert_file_reference(
            conn, "rules", FileCandidate(zip_url, "zip", "colorado_gs", catalog_key=key)
        )
        insert_file_reference(
            conn,
            "rules",
            FileCandidate(other_url, "zip", "colorado_gs", catalog_key=key),
        )
        # a later key never replaces the first
        insert_file_reference(
            conn,
            "rules",
            FileCandidate(zip_url, "zip", "colorado_gs", catalog_key="other"),
        )
        rows = dict(
            conn.execute(text("SELECT url, catalog_key FROM filereference")).all()
        )
        n = conn.execute(text("SELECT count(*) FROM filereference")).scalar()
    assert n == 2
    assert rows == {zip_url: key, other_url: None}
