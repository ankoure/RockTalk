"""Tests for the Virginia Energy store resolver (issue #36).

Fixtures in tests/fixtures/va_energy are saved product pages from
www.energy.virginia.gov/commerce (2026-11-17).
"""

from pathlib import Path

import pytest

from rocktalk.resolvers import va_energy_store
from rocktalk.resolvers.base import Unobtainable
from rocktalk.resolvers.va_energy_store import (
    VaEnergyStoreResolver,
    parse_product_page,
    product_id,
)

FIXTURES = Path(__file__).parent / "fixtures" / "va_energy"
STORE = "https://www.energy.virginia.gov/commerce/"


class FakeResponse:
    def __init__(self, url, text, status_code=200):
        self.url = url
        self.text = text
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def run(monkeypatch, url, final_url, fixture):
    def get(u, timeout=None, allow_redirects=True):
        assert u == url
        return FakeResponse(final_url, (FIXTURES / fixture).read_text())

    monkeypatch.setattr(va_energy_store.requests, "get", get)
    with pytest.raises(Unobtainable) as exc:
        list(VaEnergyStoreResolver().resolve(url))
    return exc.value


@pytest.mark.parametrize(
    "url, ok",
    [
        (STORE + "ProductDetails.aspx?productID=2387", True),
        ("http://energy.virginia.gov/commerce/ProductDetails.aspx?ProductID=3085", True),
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


def test_parse_priced_item():
    p = parse_product_page((FIXTURES / "product_2387.html").read_text())
    assert p["title"].startswith("Report of Investigations 040")
    assert p["price"] == "$3.00"
    assert p["add_to_cart"] is True
    assert p["free_download_button"] is True
    assert p["data_on_request"] is False


def test_parse_free_item():
    p = parse_product_page((FIXTURES / "product_3085.html").read_text())
    assert p["title"].startswith("Open File Report 2022-01")
    assert p["price"] == "$0.00"
    assert p["add_to_cart"] is False
    assert p["data_on_request"] is True  # GeMS gdb "available upon request"


def test_priced_item_is_paywalled(monkeypatch):
    url = STORE + "ProductDetails.aspx?productID=2387"
    e = run(monkeypatch, url, url, "product_2387.html")
    assert e.status == "paywalled"
    assert "$3.00" in e.reason
    assert "add-to-cart" in e.reason
    assert e.evidence_url == url


def test_zero_price_item_is_still_paywalled(monkeypatch):
    url = STORE + "ProductDetails.aspx?productID=3085"
    e = run(monkeypatch, url, url, "product_3085.html")
    assert e.status == "paywalled"
    assert "$0.00" in e.reason
    assert "upon request" in e.reason


def test_unknown_product_is_dead_link(monkeypatch):
    url = STORE + "ProductDetails.aspx?productID=9999999"
    e = run(monkeypatch, url, STORE + "UnavailablePage.aspx", "unavailable.html")
    assert e.status == "dead_link"
    assert "9999999" in e.reason


def test_unknown_layout_raises_plain_error(monkeypatch):
    url = STORE + "ProductDetails.aspx?productID=1"
    monkeypatch.setattr(
        va_energy_store.requests,
        "get",
        lambda u, timeout=None, allow_redirects=True: FakeResponse(u, "<html><body>maintenance</body></html>"),
    )
    with pytest.raises(RuntimeError):
        list(VaEnergyStoreResolver().resolve(url))
