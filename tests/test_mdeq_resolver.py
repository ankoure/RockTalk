"""Tests for the Mississippi DEQ resolver and catalog matcher (issue #37).

Fixtures in tests/fixtures/mdeq are saved copies of live pages (2026-11-17).
Network access is replaced by a fake session that serves those files.
"""

from pathlib import Path

import pytest

from rocktalk.resolvers.direct_file import DirectFileResolver
from rocktalk.resolvers.mdeq import (
    MDEQResolver,
    extract_upload_links,
    find_catalog_entries,
    is_category_page,
    of_number_from_series,
    parse_catalog_page,
    parse_redirect_stub,
)

FIXTURES = Path(__file__).parent / "fixtures" / "mdeq"

PUB = "https://www.mdeq.ms.gov/geology/work-areas/publications-and-map-sales/categories/open-file-reports/"
CATEGORY = "https://www.mdeq.ms.gov/geology_publication_categories/open-file-reports/"
UPLOADS = "https://www.mdeq.ms.gov/wp-content/uploads/"

OF148 = (
    PUB
    + "of-148-geologic-map-of-the-madison-quadrangle-madison-rankin-and-hinds-counties-mississippi-53517/"
)
OF326 = (
    PUB
    + "of-326-geologic-map-of-the-cranfield-quadrangle-adams-franklin-and-jefferson-counties-mississippi-83673/"
)
OF320 = (
    PUB
    + "of-320-yazoo-city-geologic-map-of-the-yazoo-city-quadrangle-yazoo-county-mississippi-66448/"
)
OF323 = PUB + (
    "of-323-geologic-map-of-the-1100000-greenwood-quadrangle-bolivar-sunflower-tallahatchie-"
    "leflore-carroll-grenada-washington-and-coahoma-counties-mississippi-69066/"
)


def fixture(name):
    return (FIXTURES / name).read_text()


class FakeResponse:
    def __init__(self, url, text):
        self.url = url
        self.text = text

    def raise_for_status(self):
        pass


class FakeSession:
    """Serves fixtures by URL; `default` (if given) answers any other URL."""

    def __init__(self, pages, default=None):
        self.pages = pages
        self.default = default
        self.requested = []

    def get(self, url, **kwargs):
        self.requested.append(url)
        if url in self.pages:
            return FakeResponse(url, self.pages[url])
        if self.default is not None:
            return FakeResponse(url, self.default)
        raise AssertionError(f"unexpected fetch: {url}")


# --- matching -------------------------------------------------------------


@pytest.mark.parametrize(
    "url, expected",
    [
        (OF148, True),
        (CATEGORY, True),
        ("https://mdeq.ms.gov/geology/foo/", True),
        (
            UPLOADS + "2019/08/MS_2019_Madison_109553.zip",
            False,
        ),  # DirectFileResolver's job
        ("https://geology.deq.ms.gov/Publications/OFR/326/x.zip", False),
        ("https://evil-mdeq.ms.gov.example.com/", False),
    ],
)
def test_matches(url, expected):
    assert MDEQResolver().matches(url) is expected


def test_category_page_detection():
    assert is_category_page(CATEGORY)
    assert is_category_page(CATEGORY + "page/5/")
    assert not is_category_page(OF148)


# --- publication pages ----------------------------------------------------


def test_upload_links_skip_thumbnails_and_chrome():
    links = extract_upload_links(fixture("pub_of326_cranfield.html"), OF326)
    assert [link.url for link in links] == [
        UPLOADS + "2022/06/OF326_Cranfield_31091E2.pdf",
        UPLOADS + "2022/06/MS_2022_Cranfield_113489.html",
    ]
    assert links[1].is_stub
    assert "GeMS Level 3 Database" in links[1].anchor_text


@pytest.mark.parametrize(
    "name, expected",
    [
        (
            "stub_of326_cranfield.html",
            "https://geology.deq.ms.gov/Publications/OFR/326/MS_2022_Cranfield_113489.zip",
        ),
        # Malformed: the first <meta content="0;url=..."> holds a pasted HTML document.
        (
            "stub_of323_sheet1.html",
            "https://geology.deq.ms.gov/surface/files/OF323/OF323_Greenwood_100K_33090_Sheet1.pdf",
        ),
    ],
)
def test_parse_redirect_stub(name, expected):
    assert parse_redirect_stub(fixture(name)) == expected


def test_parse_redirect_stub_none():
    assert parse_redirect_stub("<html><body>nothing here</body></html>") is None


def test_resolve_direct_zip():
    session = FakeSession({OF148: fixture("pub_of148_madison.html")})
    got = list(MDEQResolver(session).resolve(OF148))
    assert [(c.url, c.file_type, c.resolver) for c in got] == [
        (UPLOADS + "2019/08/OF148_32090d1_Madison.pdf", "pdf", "mdeq"),
        (UPLOADS + "2019/08/MS_2019_Madison_109553.zip", "zip", "mdeq"),
    ]


def test_resolve_follows_redirect_stub_to_gems_zip():
    session = FakeSession(
        {
            OF326: fixture("pub_of326_cranfield.html"),
            UPLOADS + "2022/06/MS_2022_Cranfield_113489.html": fixture(
                "stub_of326_cranfield.html"
            ),
        }
    )
    got = list(MDEQResolver(session).resolve(OF326))
    assert [(c.url, c.file_type) for c in got] == [
        (UPLOADS + "2022/06/OF326_Cranfield_31091E2.pdf", "pdf"),
        (
            "https://geology.deq.ms.gov/Publications/OFR/326/MS_2022_Cranfield_113489.zip",
            "zip",
        ),
    ]


def test_resolve_of323_sheets():
    html = fixture("pub_of323_greenwood.html")
    stubs = [link.url for link in extract_upload_links(html, OF323)]
    assert len(stubs) == 35 and all(u.endswith(".html") for u in stubs)
    pages = {OF323: html}
    for u in stubs:
        name = u.rsplit("/", 1)[1].replace(".html", ".pdf")
        pages[u] = (
            f'<meta http-equiv="REFRESH" content="0;url=https://geology.deq.ms.gov/surface/files/OF323/{name}">'
        )
    got = list(MDEQResolver(FakeSession(pages)).resolve(OF323))
    assert len(got) == 35
    assert all(
        c.file_type == "pdf" and c.url.startswith("https://geology.deq.ms.gov/")
        for c in got
    )


def test_resolve_pdf_only_page():
    session = FakeSession({OF320: fixture("pub_of320_yazoo_city.html")})
    got = list(MDEQResolver(session).resolve(OF320))
    assert [c.url for c in got] == [UPLOADS + "2021/03/of320_YazooCity_32090G4.pdf"]


def test_category_page_emits_nothing_and_fetches_nothing():
    session = FakeSession({})
    assert list(MDEQResolver(session).resolve(CATEGORY)) == []
    assert session.requested == []


def test_direct_upload_urls_still_resolve_via_direct_file():
    url = UPLOADS + "2019/08/MS_2019_Madison_109553.zip"
    assert DirectFileResolver().matches(url)


# --- catalog matching -----------------------------------------------------


@pytest.mark.parametrize(
    "series, expected",
    [
        ("Open-File Report 320", 320),
        ("Open-File Report OF-148", 148),
        ("Open-File Report", None),
        (None, None),
    ],
)
def test_of_number_from_series(series, expected):
    assert of_number_from_series(series) == expected


def test_parse_catalog_page():
    entries, next_url = parse_catalog_page(fixture("catalog_page1.html"), CATEGORY)
    assert next_url == CATEGORY + "page/2/"
    assert [e.of_number for e in entries] == list(range(366, 356, -1))
    assert entries[0].url.endswith(
        "of-366-geologic-map-of-the-sparta-quadrangle-chickasaw-and-clay-counties-mississippi-105379/"
    )


def test_parse_last_catalog_page_has_no_next():
    entries, next_url = parse_catalog_page(
        fixture("catalog_page32.html"), CATEGORY + "page/32/"
    )
    assert next_url is None
    assert {e.of_number for e in entries} >= {1, 2, 3, 8}


def test_find_catalog_entries_for_generic_records():
    # Page 1 links straight to page 5 (pages 2-4 hold no OF-32x either); after
    # page 5 the listing "ends" with an empty page. OF-321 is on page 6 live.
    session = FakeSession(
        {
            CATEGORY: fixture("catalog_page1.html").replace("/page/2/", "/page/5/"),
            CATEGORY + "page/5/": fixture("catalog_page5.html"),
        },
        default="<html></html>",
    )
    found = find_catalog_entries(
        CATEGORY, {320, 321, 322, 323}, session=session, delay_s=0
    )
    assert set(found) == {320, 322, 323}
    assert found[320].url == OF320
    assert found[323].url == OF323
    assert session.requested == [CATEGORY, CATEGORY + "page/5/", CATEGORY + "page/6/"]


def test_find_catalog_entries_stops_when_all_found():
    session = FakeSession({CATEGORY: fixture("catalog_page1.html")})
    found = find_catalog_entries(CATEGORY, {366, 357}, session=session, delay_s=0)
    assert set(found) == {366, 357}
    assert session.requested == [CATEGORY]
