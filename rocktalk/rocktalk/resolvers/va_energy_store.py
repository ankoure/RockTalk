"""Resolver for the Virginia Energy online store (issue #36).

Virginia DGMR publications are linked from NGMDB as store product pages:
    https://www.energy.virginia.gov/commerce/ProductDetails.aspx?productID=<id>

A product page has no file links. It shows a title (`#ModelName`), a
price (`#UnitCost`, e.g. "$3.00" or "$0.00"), an "Add to Cart" link for
priced items, a description (`#desc`), and a "Free Download" image
button (`cmdFreeDownload`). The button is an ASP.NET form postback.
Posting it redirects to `frmDownload.aspx?f=` (the `f` is always empty),
and that page streams the file with
`Content-Disposition: attachment; filename="OFR_09_01.pdf"`. The
ASP.NET session decides which file comes back. A new session gets an
empty "Dm Internet Download" page from the same URL. On 2026-11-19
this was checked on all 24 products NGMDB links to, and every one
returned a file. That includes RI 40, priced at $3.00 (the price is for
a printed copy).

So the file has no URL of its own. For each product the resolver yields
one candidate:
    https://www.energy.virginia.gov/commerce/ProductDetails.aspx?productID=<id>#free-download
download_worker fetches URLs with that fragment through
`open_free_download()` (GET the page, POST the button, GET the file,
all in a single session) instead of a plain GET. The resolver posts the
button once as well, to check that a file comes back and to read its
name for `file_type`. It closes that stream without reading the body.

Otherwise it raises `Unobtainable`:
- `paywalled`, when the page has no Free Download button or the
  postback returns no file. The reason gives the price, the title, and
  whether the description says the data is "available upon request".
- `dead_link`, when the store redirects to `UnavailablePage.aspx`, which
  it does for unknown or withdrawn product ids.
"""

import re
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver, Unobtainable
from rocktalk.resolvers.http import TIMEOUT
from rocktalk.resolvers.sniff import classify_response
from rocktalk.settings import USER_AGENT


_HOST = "energy.virginia.gov"
STORE = "https://www.energy.virginia.gov/commerce/"
# URL fragment marking a candidate that download_worker must fetch
# through the postback (requests never sends fragments to the server).
FREE_DOWNLOAD = "free-download"
_PATH_RE = re.compile(r"/commerce/ProductDetails\.aspx$", re.IGNORECASE)
_DOWNLOAD_PATH_RE = re.compile(r"/commerce/frmDownload\.aspx$", re.IGNORECASE)
_ON_REQUEST_RE = re.compile(r"available\s+(?:up)?on\s+request", re.IGNORECASE)


def product_id(url: str):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not (host == _HOST or host.endswith("." + _HOST)):
        return None
    if not _PATH_RE.search(parsed.path):
        return None
    # The store uses both productID and ProductID.
    for key, values in parse_qs(parsed.query).items():
        if key.lower() == "productid" and values and values[0].isdigit():
            return int(values[0])
    return None


def product_url(pid: int) -> str:
    return f"{STORE}ProductDetails.aspx?productID={pid}"


def free_download_url(pid: int) -> str:
    """The candidate URL for a product's free download."""
    return f"{product_url(pid)}#{FREE_DOWNLOAD}"


def is_free_download_url(url: str) -> bool:
    return urlparse(url).fragment == FREE_DOWNLOAD and product_id(url) is not None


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
        "free_download_button": soup.find(attrs={"name": "cmdFreeDownload"})
        is not None,
        "data_on_request": bool(_ON_REQUEST_RE.search(desc)),
        "description": desc or None,
    }


def free_download_form(html: str):
    """Form fields that click the Free Download button, or None if there's no button."""
    soup = BeautifulSoup(html, "html.parser")
    if soup.find("input", attrs={"name": "cmdFreeDownload"}) is None:
        return None
    # __VIEWSTATE, __VIEWSTATEGENERATOR, __EVENTVALIDATION.
    fields = {
        i["name"]: i.get("value", "")
        for i in soup.find_all("input", attrs={"type": "hidden", "name": True})
    }
    # An <input type="image"> submits the click position as name.x / name.y.
    fields["cmdFreeDownload.x"] = "1"
    fields["cmdFreeDownload.y"] = "1"
    return fields


def describe(product: dict) -> str:
    """One-line reason string for an unobtainable store item."""
    parts = [f"store price {product['price'] or 'unknown'}"]
    if product["title"]:
        parts.append(f"title {product['title']!r}")
    if product["add_to_cart"]:
        parts.append("add-to-cart")
    if product["free_download_button"]:
        parts.append("'Free Download' postback returned no file")
    else:
        parts.append("no 'Free Download' button")
    if product["data_on_request"]:
        parts.append("description says data available upon request")
    return "; ".join(parts)


def _new_session() -> requests.Session:
    # The file is picked by the ASP.NET session cookie, so every product
    # gets its own session. Sharing http.session() would let two products
    # overwrite each other's choice.
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    return s


def _get_product(s, pid):
    """(product page URL, HTML). Raises Unobtainable(dead_link) for withdrawn ids."""
    url = product_url(pid)
    r = s.get(url, timeout=TIMEOUT, allow_redirects=True)
    r.raise_for_status()
    if "unavailablepage.aspx" in urlparse(r.url).path.lower():
        raise Unobtainable(
            "dead_link",
            f"store product {pid} redirects to UnavailablePage.aspx",
            evidence_url=url,
        )
    return url, r.text


def _post_free_download(s, page_url, html, timeout=TIMEOUT):
    """Click Free Download and open the file stream.

    Returns (streamed response, file_type, filename), or None if there is
    no button or no file comes back. The caller closes the response.
    """
    form = free_download_form(html)
    if form is None:
        return None
    r = s.post(
        page_url,
        data=form,
        headers={"Referer": page_url},
        timeout=timeout,
        allow_redirects=False,
    )
    r.close()
    target = urljoin(page_url, r.headers.get("Location", ""))
    if not r.is_redirect or not _DOWNLOAD_PATH_RE.search(urlparse(target).path):
        return None
    d = s.get(
        target,
        stream=True,
        timeout=timeout,
        allow_redirects=False,
        headers={"Referer": page_url},
    )
    is_file, file_type, filename = classify_response(d.headers, target)
    if d.status_code != 200 or not is_file or not filename:
        d.close()
        return None
    return d, file_type, filename


def open_free_download(url: str, timeout=TIMEOUT) -> requests.Response:
    """Streamed response for a `#free-download` candidate (used by download_worker).

    Raises Unobtainable (dead_link, or paywalled when no file comes back)
    so the downloader records a classified failure.
    """
    pid = product_id(url)
    if pid is None or not is_free_download_url(url):
        raise ValueError(f"not a Virginia Energy free-download URL: {url}")
    s = _new_session()
    page_url, html = _get_product(s, pid)
    opened = _post_free_download(s, page_url, html, timeout=timeout)
    if opened is None:
        raise Unobtainable(
            "paywalled", describe(parse_product_page(html)), evidence_url=page_url
        )
    return opened[0]


class VaEnergyStoreResolver(Resolver):
    name = "va_energy_store"

    def matches(self, url: str) -> bool:
        return product_id(url) is not None

    def resolve(self, url: str):
        pid = product_id(url)
        s = _new_session()
        page_url, html = _get_product(s, pid)

        product = parse_product_page(html)
        if product["price"] is None and product["title"] is None:
            # Not the page layout we know; fail loudly rather than mislabel it.
            raise RuntimeError(f"unrecognised store page layout at {page_url}")

        opened = _post_free_download(s, page_url, html)
        if opened is None:
            raise Unobtainable("paywalled", describe(product), evidence_url=url)
        response, file_type, _filename = opened
        response.close()  # the downloader fetches the body
        yield FileCandidate(
            url=free_download_url(pid), file_type=file_type, resolver=self.name
        )
