"""Resolver for Nevada Bureau of Mines and Geology store pages (issue #35).

NGMDB links NBMG publications as Volusion store product pages:

    pubs.nbmg.unr.edu/CDP-Geol-Yerington-district-p/m077z.htm
    pubs.nbmg.unr.edu/ProductDetails.asp?ProductCode=OF1998-07z
    pubs.nbmg.unr.edu/Geol-Gordon-Creek-quad-p/m188.htm

The last path segment (or `ProductCode`) is the product code: a series
prefix (`m`, `b`, `fs`, `of`, ...), a number, and an optional variant
suffix. `z` is the "Complete Digital Product with GIS" and `y` the
software/digital edition. Both are paid store items. The free download
for the base code is a zip of the plate and text PDFs (no GIS):

    data.nbmg.unr.edu/public/freedownloads/<series>/<code>.zip

Steps:

1. Derive `<series>/<code>.zip` from the URL and HEAD it. This covers
   most records without touching the store at all.
2. If it 404s, read the store page and the base (non-`z`) product page it
   links, and take any `data.nbmg.unr.edu/public/freedownloads/` links.
3. If neither has a free file, raise `NbmgPaywalled` with the price and
   title. It is an `Unobtainable('paywalled')`, so the page gets
   `resolve_status = 'paywalled'` and the record rolls up to it (#9).
   Bulletins B109 and B111 are like this.

The GIS itself is never free, so a record resolved through a CDP page gets
the PDFs only. The store's robots.txt asks for a 2 s crawl delay, which
we apply to store page fetches. Since 2026-11 the store answers
`ProductDetails.asp` with a 307 to `ProductDetails.php`; requests follows
it, and the product code is read from the query either way.
"""

import logging
import re
import threading
import time
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver, Unobtainable
from rocktalk.settings import USER_AGENT


log = logging.getLogger(__name__)

_STORE_HOST = "pubs.nbmg.unr.edu"
_FREE_BASE = "https://data.nbmg.unr.edu/public/freedownloads/"
_TIMEOUT = (10, 60)
_HEADERS = {"User-Agent": USER_AGENT}
_CRAWL_DELAY = 2.0

# series letters, number (with optional -NN part), optional variant letter
_CODE_RE = re.compile(r"^([a-z]+)(\d+(?:-\d+)?)([a-z]?)$")
# Paid digital editions of a base product.
_DIGITAL_SUFFIXES = {
    "z": "complete digital product with GIS",
    "y": "digital/software edition",
}

_last_store_fetch = 0.0
_store_lock = threading.Lock()


class NbmgPaywalled(Unobtainable):
    """No free download exists; the publication is only sold in the store."""

    def __init__(self, reason: str, evidence_url: str | None = None):
        super().__init__("paywalled", reason, evidence_url)


class NbmgUnrecognizedUrl(Exception):
    """The store URL carries no recognisable product code."""


def parse_product_code(url: str):
    """Return (series, base_code, variant) or None.

    `variant` is the suffix letter ('z', 'y', or '' for the base product).
    Letters other than z/y are kept as part of the base code.
    """
    parsed = urlparse(url)
    raw = None
    qs = {k.lower(): v for k, v in parse_qs(parsed.query).items()}
    if qs.get("productcode"):
        raw = qs["productcode"][0]
    else:
        last = parsed.path.rstrip("/").rsplit("/", 1)[-1]
        if last.lower().endswith(".htm"):
            raw = last[: -len(".htm")]
    if not raw:
        return None
    m = _CODE_RE.match(raw.strip().lower())
    if not m:
        return None
    series, number, suffix = m.groups()
    if suffix in _DIGITAL_SUFFIXES:
        return series, f"{series}{number}", suffix
    return series, f"{series}{number}{suffix}", ""


def free_download_url(series: str, code: str) -> str:
    return f"{_FREE_BASE}{series}/{code}.zip"


def _file_type(url):
    path = urlparse(url).path.lower()
    return path.rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else None


def scan_store_page(html: str, base_url: str, code: str):
    """Pull what we need out of a Volusion product page.

    Returns dict with:
      free: list of freedownloads URLs (zip/pdf), in page order, deduped
      base_page: absolute URL of the `<code>.htm` product page, if linked
      title: product title, price: listed price string (or None)
    """
    soup = BeautifulSoup(html, "html.parser")
    free, base_page = [], None
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"].strip())
        if href.startswith("http://data."):
            href = "https://" + href[len("http://") :]
        if href.startswith(_FREE_BASE) and _file_type(href) in ("zip", "pdf"):
            if href not in free:
                free.append(href)
        elif base_page is None and urlparse(href).netloc.lower() == _STORE_HOST:
            if urlparse(href).path.lower().endswith(f"/{code}.htm"):
                base_page = href
    title = soup.title.get_text(strip=True) if soup.title else None
    price_tag = soup.find(attrs={"itemprop": "price"})
    price = price_tag.get("content") if price_tag else None
    return {"free": free, "base_page": base_page, "title": title, "price": price}


def _get_store_page(url):
    global _last_store_fetch
    with _store_lock:
        wait = _CRAWL_DELAY - (time.monotonic() - _last_store_fetch)
        if wait > 0:
            time.sleep(wait)
        try:
            r = requests.get(
                url, headers=_HEADERS, timeout=_TIMEOUT, allow_redirects=True
            )
        finally:
            _last_store_fetch = time.monotonic()
    r.raise_for_status()
    return r


def _free_file_exists(url) -> bool:
    r = requests.head(url, headers=_HEADERS, timeout=_TIMEOUT, allow_redirects=True)
    if r.status_code in (403, 404):
        return False
    r.raise_for_status()
    # IIS serves its error pages as HTML; a real file is never text/html.
    return "text/html" not in r.headers.get("Content-Type", "").lower()


class NbmgResolver(Resolver):
    name = "nbmg"

    def matches(self, url: str) -> bool:
        return (
            urlparse(url).netloc.lower() == _STORE_HOST
            and parse_product_code(url) is not None
        )

    def resolve(self, url: str):
        parsed = parse_product_code(url)
        if parsed is None:
            raise NbmgUnrecognizedUrl(f"no NBMG product code in {url}")
        series, code, variant = parsed

        zip_url = free_download_url(series, code)
        if _free_file_exists(zip_url):
            if variant:
                log.info(
                    "nbmg %s: %s%s (%s) is paid; using free PDFs %s",
                    url,
                    code.upper(),
                    variant,
                    _DIGITAL_SUFFIXES[variant],
                    zip_url,
                )
            yield FileCandidate(url=zip_url, file_type="zip", resolver=self.name)
            return

        # Naming didn't match: look for freedownloads links on the store pages.
        r = _get_store_page(url)
        page = scan_store_page(r.text, r.url, code)
        free = page["free"]
        prices = [page["price"]] if page["price"] else []
        if not free and page["base_page"]:
            base_r = _get_store_page(page["base_page"])
            base = scan_store_page(base_r.text, base_r.url, code)
            free = base["free"]
            if base["price"]:
                prices.append(base["price"])

        if free:
            for f in free:
                yield FileCandidate(url=f, file_type=_file_type(f), resolver=self.name)
            return

        price_note = f" (store price ${' / $'.join(prices)})" if prices else ""
        raise NbmgPaywalled(
            f"{code.upper()}: no free download ({zip_url} is 404 and the store pages "
            f"link none); sold as '{page['title']}'{price_note}",
            evidence_url=r.url,
        )
