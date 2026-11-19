"""Resolver for the Virginia Energy online store (issue #36).

Virginia DGMR publications are linked from NGMDB as store product pages:
    https://www.energy.virginia.gov/commerce/ProductDetails.aspx?productID=<id>

These pages have no file links. Each one shows a title (`#ModelName`), a
price (`#UnitCost`, e.g. "$3.00" or "$0.00"), an "Add to Cart" link for
priced items, and a description (`#desc`). Every page also has a
"Free Download" image button (`cmdFreeDownload`), which is an ASP.NET
form postback rather than a link. We don't submit it: it goes through
the store's session and cart, and the issue leaves checking it as
manual work done outside this pipeline.

So the resolver yields no files. It raises `Unobtainable`:
- `paywalled`, with the price, title, and whether the free-download
  button and a "available upon request" note are present
- `dead_link`, when the store redirects to `UnavailablePage.aspx`
  (what it does for unknown or withdrawn product ids)

Claiming these URLs also stops `generic_html` from treating the store as
an ordinary page that silently yields nothing.
"""

import re
from urllib.parse import parse_qs, urlparse

import requests
from bs4 import BeautifulSoup

from rocktalk.resolvers.base import Resolver, Unobtainable


_HOST = "energy.virginia.gov"
_PATH_RE = re.compile(r"/commerce/ProductDetails\.aspx$", re.IGNORECASE)
_TIMEOUT = (10, 60)
_ON_REQUEST_RE = re.compile(r"available\s+(?:up)?on\s+request", re.IGNORECASE)


def product_id(url: str):
    parsed = urlparse(url)
    if not _PATH_RE.search(parsed.path):
        return None
    # The store uses both productID and ProductID.
    for key, values in parse_qs(parsed.query).items():
        if key.lower() == "productid" and values and values[0].isdigit():
            return int(values[0])
    return None


def _text(soup, element_id):
    el = soup.find(id=element_id)
    if el is None:
        return None
    return " ".join(el.get_text(" ", strip=True).split()) or None


def parse_product_page(html: str) -> dict:
    """Pull the store fields we report as evidence out of a product page."""
    soup = BeautifulSoup(html, "html.parser")
    desc = _text(soup, "desc") or ""
    return {
        "title": _text(soup, "ModelName"),
        "price": _text(soup, "UnitCost"),
        "stock": _text(soup, "lblStock"),
        "add_to_cart": soup.find(id="addToCart") is not None,
        "free_download_button": soup.find(attrs={"name": "cmdFreeDownload"}) is not None,
        "data_on_request": bool(_ON_REQUEST_RE.search(desc)),
        "description": desc or None,
    }


def describe(product: dict) -> str:
    """One-line reason string for an unobtainable store item."""
    parts = [f"store price {product['price'] or 'unknown'}"]
    if product["title"]:
        parts.append(f"title {product['title']!r}")
    if product["add_to_cart"]:
        parts.append("add-to-cart")
    if product["free_download_button"]:
        parts.append("'Free Download' form postback (not followed)")
    if product["data_on_request"]:
        parts.append("description says data available upon request")
    return "; ".join(parts)


class VaEnergyStoreResolver(Resolver):
    name = "va_energy_store"

    def matches(self, url: str) -> bool:
        host = urlparse(url).netloc.lower()
        return (host == _HOST or host.endswith("." + _HOST)) and product_id(url) is not None

    def resolve(self, url: str):
        r = requests.get(url, timeout=_TIMEOUT, allow_redirects=True)
        r.raise_for_status()
        if "unavailablepage.aspx" in urlparse(r.url).path.lower():
            raise Unobtainable(
                "dead_link",
                f"store product {product_id(url)} redirects to UnavailablePage.aspx",
                evidence_url=url,
            )

        product = parse_product_page(r.text)
        if product["price"] is None and product["title"] is None:
            # Not the page layout we know; fail loudly rather than mislabel it.
            raise RuntimeError(f"unrecognised store page layout at {r.url}")

        raise Unobtainable("paywalled", describe(product), evidence_url=url)
        yield  # pragma: no cover  (makes this a generator like other resolvers)
