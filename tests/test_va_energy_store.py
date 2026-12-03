"""Tests for the Virginia Energy store resolver (issue #36).

Fixtures in tests/fixtures/va_energy are saved product pages from
www.energy.virginia.gov/commerce (2026-11-17). The Free Download postback
and the file download are played by FakeStore, using the responses seen
live on 2026-11-19: a 302 to `/commerce/frmDownload.aspx?f=`, then an
`application/octet-stream` attachment.
"""

from pathlib import Path

import pytest
from requests.structures import CaseInsensitiveDict

from rocktalk.resolvers import va_energy_store
from rocktalk.resolvers.base import Unobtainable
from rocktalk.resolvers.va_energy_store import (
    VaEnergyStoreResolver,
    free_download_form,
    free_download_url,
    is_free_download_url,
    open_free_download,
    parse_product_page,
    product_id,
)
from rocktalk.triage import classify_exception

FIXTURES = Path(__file__).parent / "fixtures" / "va_energy"
STORE = "https://www.energy.virginia.gov/commerce/"
DOWNLOAD = "/commerce/frmDownload.aspx?f="


def attachment(name):
    return {
        "Content-Type": "application/octet-stream",
        "Content-Disposition": f'attachment; filename="{name}"',
    }


class FakeResponse:
    def __init__(self, url, text="", status_code=200, headers=None):
        self.url = url
        self.text = text
        self.status_code = status_code
        self.headers = CaseInsensitiveDict(headers or {})
        self.closed = False

    @property
    def is_redirect(self):
        return "Location" in self.headers and self.status_code in (
            301,
            302,
            303,
            307,
            308,
        )

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def close(self):
        self.closed = True


class FakeStore:
    """One store session: product page, Free Download postback, file."""

    def __init__(self, html, final_url=None, location=DOWNLOAD, download=None):
        self.html = html
        self.final_url = final_url
        self.location = location
        self.download_headers = (
            download if download is not None else attachment("RI_40.pdf")
        )
        self.posts = []
        self.downloads = []

    def get(self, url, timeout=None, allow_redirects=True, stream=False, headers=None):
        if "frmdownload.aspx" in url.lower():
            assert stream, "the file must be streamed"
            r = FakeResponse(url, headers=self.download_headers)
            self.downloads.append(r)
            return r
        return FakeResponse(self.final_url or url, text=self.html)

    def post(self, url, data=None, headers=None, timeout=None, allow_redirects=True):
        assert allow_redirects is False
        self.posts.append((url, data))
        if self.location is None:
            return FakeResponse(url, text=self.html)  # postback re-renders the page
        return FakeResponse(url, status_code=302, headers={"Location": self.location})


def fixture(name):
    return (FIXTURES / name).read_text()


def use_store(monkeypatch, store):
    monkeypatch.setattr(va_energy_store, "_new_session", lambda: store)
    return store


def resolve(url):
    return list(VaEnergyStoreResolver().resolve(url))


@pytest.mark.parametrize(
    "url, ok",
    [
        (STORE + "ProductDetails.aspx?productID=2387", True),
        (
            "http://energy.virginia.gov/commerce/ProductDetails.aspx?ProductID=3085",
            True,
        ),
        (STORE + "ProductDetails.aspx", False),
        (STORE + "productslist.aspx?CategoryID=32", False),
        ("https://www.energy.virginia.gov/geology/geology.shtml", False),
        ("https://example.com/commerce/ProductDetails.aspx?productID=2387", False),
    ],
)
def test_matches(url, ok):
    assert VaEnergyStoreResolver().matches(url) is ok


def test_product_id_case_insensitive():
    assert product_id(STORE + "ProductDetails.aspx?ProductID=2189") == 2189


def test_free_download_url_round_trip():
    url = free_download_url(2619)
    assert url == STORE + "ProductDetails.aspx?productID=2619#free-download"
    assert is_free_download_url(url)
    assert product_id(url) == 2619
    assert not is_free_download_url(STORE + "ProductDetails.aspx?productID=2619")
    assert not is_free_download_url(
        "https://example.com/commerce/ProductDetails.aspx?productID=1#free-download"
    )


def test_parse_priced_item():
    p = parse_product_page(fixture("product_2387.html"))
    assert p["title"].startswith("Report of Investigations 040")
    assert p["price"] == "$3.00"
    assert p["add_to_cart"] is True
    assert p["free_download_button"] is True
    assert p["data_on_request"] is False


def test_parse_free_item():
    p = parse_product_page(fixture("product_3085.html"))
    assert p["title"].startswith("Open File Report 2022-01")
    assert p["price"] == "$0.00"
    assert p["add_to_cart"] is False
    assert p["data_on_request"] is True  # GeMS gdb "available upon request"


def test_free_download_form_clicks_the_button():
    form = free_download_form(fixture("product_3085.html"))
    assert form["__VIEWSTATE"]
    assert form["__EVENTVALIDATION"]
    assert form["cmdFreeDownload.x"] and form["cmdFreeDownload.y"]


def test_free_download_form_none_without_button():
    html = fixture("product_3085.html").replace(
        'name="cmdFreeDownload"', 'name="other"'
    )
    assert free_download_form(html) is None


def test_free_item_yields_free_download_candidate(monkeypatch):
    store = use_store(
        monkeypatch,
        FakeStore(fixture("product_3085.html"), download=attachment("OFR_2022_01.zip")),
    )
    url = STORE + "ProductDetails.aspx?productID=3085"
    [c] = resolve(url)
    assert c.url == url + "#free-download"
    assert c.file_type == "zip"
    assert c.resolver == "va_energy_store"
    assert c.status == "pending"
    [(post_url, data)] = store.posts
    assert post_url == url and "cmdFreeDownload.x" in data
    assert store.downloads[0].closed  # only the headers were read


def test_priced_item_with_free_download_yields_file(monkeypatch):
    # RI 40 is $3.00 in print, but its Free Download button returns the PDF.
    use_store(monkeypatch, FakeStore(fixture("product_2387.html")))
    [c] = resolve(
        "http://energy.virginia.gov/commerce/ProductDetails.aspx?ProductID=2387"
    )
    assert c.url == STORE + "ProductDetails.aspx?productID=2387#free-download"
    assert c.file_type == "pdf"


def test_postback_without_redirect_is_paywalled(monkeypatch):
    use_store(monkeypatch, FakeStore(fixture("product_2387.html"), location=None))
    url = STORE + "ProductDetails.aspx?productID=2387"
    with pytest.raises(Unobtainable) as exc:
        resolve(url)
    e = exc.value
    assert e.status == "paywalled"
    assert "$3.00" in e.reason
    assert "add-to-cart" in e.reason
    assert "returned no file" in e.reason
    assert e.evidence_url == url


def test_redirect_elsewhere_is_paywalled(monkeypatch):
    store = use_store(
        monkeypatch,
        FakeStore(fixture("product_2387.html"), location="/commerce/ShoppingCart.aspx"),
    )
    with pytest.raises(Unobtainable) as exc:
        resolve(STORE + "ProductDetails.aspx?productID=2387")
    assert exc.value.status == "paywalled"
    assert store.downloads == []


def test_download_page_without_file_is_paywalled(monkeypatch):
    # What frmDownload.aspx serves when the session has no product.
    store = use_store(
        monkeypatch,
        FakeStore(
            fixture("product_3085.html"),
            download={"Content-Type": "text/html; charset=utf-8"},
        ),
    )
    with pytest.raises(Unobtainable) as exc:
        resolve(STORE + "ProductDetails.aspx?productID=3085")
    assert exc.value.status == "paywalled"
    assert "$0.00" in exc.value.reason
    assert "upon request" in exc.value.reason
    assert store.downloads[0].closed


def test_no_button_is_paywalled(monkeypatch):
    html = fixture("product_2387.html").replace(
        'name="cmdFreeDownload"', 'name="other"'
    )
    store = use_store(monkeypatch, FakeStore(html))
    with pytest.raises(Unobtainable) as exc:
        resolve(STORE + "ProductDetails.aspx?productID=2387")
    assert exc.value.status == "paywalled"
    assert "no 'Free Download' button" in exc.value.reason
    assert store.posts == []


def test_unknown_product_is_dead_link(monkeypatch):
    store = use_store(
        monkeypatch,
        FakeStore(
            fixture("unavailable.html"), final_url=STORE + "UnavailablePage.aspx"
        ),
    )
    with pytest.raises(Unobtainable) as exc:
        resolve(STORE + "ProductDetails.aspx?productID=9999999")
    assert exc.value.status == "dead_link"
    assert "9999999" in exc.value.reason
    assert store.posts == []


def test_unknown_layout_raises_plain_error(monkeypatch):
    use_store(monkeypatch, FakeStore("<html><body>maintenance</body></html>"))
    with pytest.raises(RuntimeError):
        resolve(STORE + "ProductDetails.aspx?productID=1")


def test_open_free_download_returns_the_file_stream(monkeypatch):
    store = use_store(
        monkeypatch,
        FakeStore(fixture("product_3085.html"), download=attachment("OFR_2022_01.zip")),
    )
    r = open_free_download(free_download_url(3085))
    assert r is store.downloads[0]
    assert not r.closed
    assert 'filename="OFR_2022_01.zip"' in r.headers["content-disposition"]


def test_open_free_download_without_file_is_classified_paywalled(monkeypatch):
    use_store(monkeypatch, FakeStore(fixture("product_3085.html"), location=None))
    url = free_download_url(3085)
    with pytest.raises(Unobtainable) as exc:
        open_free_download(url)
    # download_worker stores this as filereference.failure_status.
    assert classify_exception(exc.value, url).status == "paywalled"


def test_open_free_download_rejects_other_urls():
    with pytest.raises(ValueError):
        open_free_download(STORE + "ProductDetails.aspx?productID=3085")
